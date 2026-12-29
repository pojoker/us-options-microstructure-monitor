import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from data_engine.options_bs import MIN_T, aggregate_chains, greeks, select_expirations
from data_engine.scoring import INDICATORS, compute_stress_index, detect_regime
from data_engine.service import DashboardService, compute_darkpool_breakdown, empty_record, merge_daily
from data_engine.sources import (
    CBOE_SERIES, DARKPOOL_TICKERS, LIVE_TICKERS, PublicSources, cboe_history,
    parse_finra_regsho, parse_squawk_payload, provenance, squeeze_history,
)
from data_engine.storage import Storage

NOW = datetime(2026, 11, 24, 16, 15, tzinfo=UTC)
TODAY = "2026-11-24"
PRIOR = "2026-11-23"
PREVIOUS = "2026-11-20"
CHAIN = {
    "bs_dealer_gamma_b": -5.2, "bs_notional_gex_b": -52, "bs_net_delta_index": -28,
    "live_spx_pcr": 1.4, "bs_net_delta_flow_m": -132, "contracts": 300,
    "requested_expirations": [TODAY], "used_expirations": [TODAY], "failed_expirations": {},
    "as_of": NOW.isoformat(),
}


class FakeSources:
    def __init__(self):
        self.quote_calls = 0
        self.series_calls = 0
        self.pcr_calls = 0
        self.trading_today = False

    def daily_series(self, start, end):
        self.series_calls += 1
        day = TODAY if self.trading_today and end >= TODAY else PRIOR
        official = provenance("CBOE", "eod_official", None)
        close = provenance("Yahoo Finance", "eod_vendor", None)
        raw = dict(vix=26, vvix=118, vix3m=25, vix9d=27, skew=140, dspx=42, vixeq=49)
        series = {key: ({day: value}, official) for key, value in raw.items()}
        series["spx"] = ({PREVIOUS: 7000, PRIOR: 7100, day: 7200}, close)
        series["nvda"] = ({day: 170}, close)
        for sym in DARKPOOL_TICKERS:
            if sym != "NVDA":
                series[f"dp_{sym.lower()}"] = ({day: 200.0}, close)
        series["squeeze"] = ({day: dict(gex=1_230_000_000, dix=.42, price=7200,
                                        gex_pct15y=35.0, gex_min15y_b=-7.5, gex_obs15y=3930)}, {})
        return series, {"daily.vix": {"status": "ok"}}

    def put_call(self, dates, now):
        self.pcr_calls += 1
        return {day: dict(pcEquity=.55, pcTotal=.95, pcIndex=1.15) for day in dates}, {}

    def squawk_gex(self, dates, now):
        return {
            day: dict(net_gex_b=-88.4, net_gex_raw=-88_400_000_000.0, oi_settle_date=PRIOR,
                      gamma_flip=7300.0, call_wall=7600.0, put_wall=6900.0, contracts=22500)
            for day in dates
        }, {"daily.squawk_gex": {"status": "ok"}}

    def finra_darkpool(self, dates, now):
        sample = {sym: {"short_vol": 4_500_000.0 if sym in ("SPY", "QQQ") else 3_000_000.0,
                        "total_vol": 10_000_000.0} for sym in DARKPOOL_TICKERS}
        return {day: sample for day in dates}, {"daily.finra_darkpool": {"status": "ok"}}

    def quotes(self):
        self.quote_calls += 1
        values = dict(vix=27, vvix=119, vix3m=26, vix9d=28, dspx=41, vixeq=48, nvda=171, spx=7140)
        for sym in DARKPOOL_TICKERS:
            if sym != "NVDA":
                values[f"dp_{sym.lower()}"] = 201.0
        meta = provenance("Yahoo", "live_intraday", NOW.isoformat())
        return {key: {"value": values[key], **meta} for key in LIVE_TICKERS}, {}


class ScoringTests(unittest.TestCase):
    def test_all_reference_presets(self):
        monitor_js = (Path(__file__).resolve().parents[1] / "web" / "monitor.js").read_text(encoding="utf-8")
        presets = monitor_js.split("const SCENARIOS = {", 1)[1].split("const INDICATOR_GROUPS", 1)[0]
        extracted = re.findall(r"values:\s*\{([^}]+)\}", presets)
        self.assertEqual(len(extracted), 5)
        for contents, expected in zip(extracted, ((71, 3, False), (1, 1, False), (26, 2, False),
                                                  (99, 3, True), (38, 4, False))):
            values = {key: float(value) for key, value in re.findall(r"(\w+):\s*(-?[\d.]+)", contents)}
            regime = detect_regime(values)
            self.assertEqual((compute_stress_index(values), regime["stage"], regime["macroDefense"]), expected)
            self.assertEqual(set(values), set(INDICATORS))

    def test_partial_regime_respects_priority(self):
        crisis = detect_regime(dict(vix=27, vvix=112))
        self.assertEqual(crisis["stage"], 3)
        self.assertIsNone(crisis["macroDefense"])
        self.assertTrue(detect_regime(dict(dealerGamma=-9, spxGex=-60))["macroDefense"])
        stable = dict(vix=15, dealerGamma=2, spxGex=26)
        self.assertIsNone(detect_regime(stable))
        self.assertEqual(detect_regime(dict(stable, skew=150))["stage"], 1)
        self.assertEqual(detect_regime(dict(stable, skew=160))["stage"], 2)
        self.assertIsNone(compute_stress_index(stable))
        self.assertIsNone(detect_regime(dict(vix=30, spxGex=40)))

    def test_missing_and_finra_darkpool_breakdown(self):
        self.assertIsNone(compute_stress_index({}))
        self.assertIsNone(detect_regime(dict(vix=30)))
        raw_txt = "\n".join(
            ["Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"]
            + [f"20261216|{sym}|{'5000000' if sym in ('SPY', 'QQQ') else '2500000'}|0|10000000|B,Q,N"
               for sym in DARKPOOL_TICKERS]
        )
        parsed = parse_finra_regsho(raw_txt, "2026-12-16")
        self.assertEqual(len(parsed), 9)
        breakdown = compute_darkpool_breakdown("2026-12-16", parsed, {sym: 100.0 for sym in DARKPOOL_TICKERS})
        self.assertEqual(breakdown["etf"]["buy_pct"], 50.0)
        self.assertEqual(breakdown["mag7"]["buy_pct"], 25.0)
        self.assertEqual(breakdown["spread_vs_spy_pct"], -25.0)
        self.assertEqual(breakdown["core9_total_usd_b"], 9.0)


class OptionsTests(unittest.TestCase):
    def test_put_call_delta_and_zero_dte_floor(self):
        gamma, call = greeks(100, 100, .2, 0)
        put_gamma, put_delta = greeks(100, 100, .2, MIN_T, is_put=True)
        self.assertEqual(gamma, put_gamma)
        self.assertAlmostEqual(call - put_delta, 1)
        self.assertAlmostEqual(call, .503204, places=5)
        self.assertGreater(gamma, 0)

    def test_expiration_sample_covers_near_and_far_tenors(self):
        day = date.fromisoformat(TODAY)
        dates = [(day + timedelta(days=i)).isoformat() for i in range(-1, 51)]
        result = select_expirations(dates, day)
        self.assertEqual(len(result), 8)
        self.assertEqual(result[:4], dates[1:5])
        self.assertEqual((date.fromisoformat(result[-1]) - day).days, 45)

    def test_signed_gex_volume_fallback_and_delta_normalization(self):
        def book(*rows):
            return SimpleNamespace(itertuples=lambda index: [
                SimpleNamespace(strike=k, openInterest=oi, volume=vol, impliedVolatility=iv)
                for k, oi, vol, iv in rows
            ])
        chain = SimpleNamespace(calls=book((7100, 200, 50, .20), (7100, 500, 1000, .01)),
                                puts=book((7100, 0, 100, .20), (7000, 0, 0, .3)))
        result = aggregate_chains(7100, [(TODAY, chain, None), ("2026-12-01", None, "offline")],
                                  [TODAY, "2026-12-01"], NOW)
        self.assertEqual(result["contracts"], 2)
        self.assertEqual(result["oi_contracts"], 1)
        self.assertEqual(result["volume_fallback_contracts"], 1)
        self.assertEqual(result["live_spx_pcr"], 2)
        self.assertGreater(result["bs_dealer_gamma_b"], 0)
        self.assertAlmostEqual(result["bs_dealer_gamma_b"], result["bs_0dte_gex_b"], places=3)
        self.assertLess(result["bs_net_delta_flow_m"], 0)
        self.assertTrue(-150 <= result["bs_net_delta_index"] < 0)
        self.assertEqual(result["failed_expirations"], {"2026-12-01": "offline"})


class SourceTests(unittest.TestCase):
    @patch("data_engine.sources.fetch_text", return_value="DATE,CLOSE\n11/24/2026,25.12\n11/25/2026,\n")
    def test_cboe_dates_and_blank_close(self, fetch):
        self.assertEqual(cboe_history("VIX", "CLOSE"), {TODAY: 25.12})
        self.assertIn("VIX_History.csv", fetch.call_args.args[0])

    @patch("data_engine.sources.fetch_text")
    @patch("data_engine.sources.yahoo_history")
    def test_csv_failure_falls_back_to_yahoo_with_vendor_provenance(self, yahoo, fetch):
        fetch.side_effect = OSError("feed unavailable")
        yahoo.return_value = {PRIOR: 27.2}
        with tempfile.TemporaryDirectory() as folder:
            series, report = PublicSources(Storage(folder)).daily_series(PRIOR, TODAY)
        for key in CBOE_SERIES:
            self.assertEqual(report[f"daily.{key}"]["status"], "fallback")
            self.assertEqual(series[key][1]["cadence"], "eod_vendor")
        self.assertEqual(report["daily.squeeze"]["status"], "unavailable")

    @patch("data_engine.sources.fetch_text")
    def test_ratio_names_cached_and_403_rechecked(self, fetch):
        data = json.dumps({"ratios": [
            {"name": name, "value": str(value)} for name, value in [
                ("INDEX PUT/CALL RATIO", 1.24), ("EQUITY PUT/CALL RATIO", .65),
                ("TOTAL PUT/CALL RATIO", 1.02), ("SPX + SPXW + SPXO PUT/CALL RATIO", 1.31),
            ]
        ]})

        def reply(url):
            if TODAY in url:
                raise HTTPError(url, 403, "Not published", None, None)
            return data

        fetch.side_effect = reply
        with tempfile.TemporaryDirectory() as folder:
            source = PublicSources(Storage(folder))
            values, status = source.put_call([PRIOR, TODAY], NOW)
            self.assertEqual(values[PRIOR]["official_spx_pcr"], 1.31)
            self.assertEqual(values[PRIOR]["pcTotal"], 1.02)
            self.assertEqual(status["daily.put_call"]["status"], "partial")
            self.assertEqual(source.storage.pcr_cache()[TODAY]["status"], "not_published")
            source.put_call([PRIOR, TODAY], NOW + timedelta(seconds=5))
            self.assertEqual(fetch.call_count, 2)
            source.put_call([PRIOR, TODAY], NOW + timedelta(hours=1))
            self.assertEqual(fetch.call_count, 3)

    def test_squawk_payload_and_squeeze_15y_percentile(self):
        live_obj = {
            "success": True,
            "data": {
                "asOfDate": "2026-12-16", "oiSettleDate": "2026-12-15",
                "netGex": -98_293_512_627.13, "inputsStale": False,
                "gexFlipPrice": 7292.58, "callWall": 7600.0, "putWall": 6800.0,
                "contractsAnalyzed": 23272, "levelsAsOf": "2026-12-16T08:15:01-05:00",
            },
        }
        parsed = parse_squawk_payload(live_obj, "2026-12-16")
        self.assertEqual(parsed["net_gex_b"], -98.29)
        self.assertEqual(parsed["contracts"], 23272)
        archive_obj = {
            "date": "2026-11-18", "net_gex_dollars": -104_279_100_000.0,
            "zero_gamma_flip": 7400.0, "call_wall": 7700.0, "put_wall": 7000.0,
            "oi_settle_date": "2026-11-17", "contracts_analyzed": 21000,
        }
        self.assertEqual(parse_squawk_payload(archive_obj, "2026-11-18")["net_gex_b"], -104.28)
        with self.assertRaises(ValueError):
            parse_squawk_payload({"success": True, "data": {"asOfDate": "2026-12-16", "inputsStale": True, "netGex": -1}}, "2026-12-16")

        csv_body = "date,price,dix,gex\n2022-01-20,4482,.41,-7500000000\n2026-11-23,7200,.42,-1170000000\n2026-11-24,7210,.45,2500000000\n2026-11-25,7220,.46,5000000000\n"
        with patch("data_engine.sources.fetch_text", return_value=csv_body):
            rows = squeeze_history("2026-11-23", "2026-11-24")
        self.assertEqual(rows["2026-11-23"]["gex_min15y_b"], -7.5)
        self.assertEqual(rows["2026-11-23"]["gex_pct15y"], 50.0)
        self.assertEqual(rows["2026-11-24"]["gex_pct15y"], 75.0)

    @patch("data_engine.sources.fetch_text")
    def test_squawk_archive_404_falls_back_to_historical_api(self, fetch):
        day = "2026-12-10"
        hist_payload = json.dumps({
            "success": True,
            "data": {
                "asOfDate": day, "oiSettleDate": "2026-12-09",
                "netGex": -42_000_000_000.0, "inputsStale": False,
                "gexFlipPrice": 7250.0, "callWall": 7500.0, "putWall": 6900.0,
                "contractsAnalyzed": 21500, "levelsAsOf": f"{day}T08:15:00-05:00",
            },
        })

        def reply(url):
            if "raw.githubusercontent.com" in url:
                raise HTTPError(url, 404, "Not Found", None, None)
            if f"historical?date={day}" in url:
                return hist_payload
            raise AssertionError(f"Unexpected URL: {url}")

        fetch.side_effect = reply
        with tempfile.TemporaryDirectory() as folder:
            values, status = PublicSources(Storage(folder)).squawk_gex([day], NOW)
        self.assertEqual(values[day]["net_gex_b"], -42.0)
        self.assertEqual(values[day]["source_kind"], "squawkflow_api")
        self.assertEqual(status["daily.squawk_gex"]["status"], "ok")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.storage = Storage(self.folder.name)
        self.source = FakeSources()
        self.now = NOW
        self.chain_calls = 0

        def fetch_chain(spot, now):
            self.chain_calls += 1
            return dict(CHAIN, spot=spot, as_of=now.isoformat())

        self.service = DashboardService(self.storage, self.source, fetch_chain, lambda: self.now)

    def test_warming_is_partial_without_synthetic_values(self):
        payload = self.service.dashboard()
        self.assertEqual(set(payload["live"]["values"]), set(INDICATORS))
        self.assertTrue(all(v is None for v in payload["live"]["values"].values()))
        self.assertIsNone(payload["live"]["regime"])
        self.assertEqual(self.service.health()["status"], "warming")

    def test_daily_is_idempotent_and_uses_same_date(self):
        first = self.service.sync_history()
        file_bytes = self.storage.history_file.read_bytes()
        self.assertEqual(first, self.service.sync_history())
        self.assertEqual(self.storage.history_file.read_bytes(), file_bytes)
        row, = first
        self.assertEqual(self.storage.snapshot(PRIOR), row)
        self.assertIsNone(row["aux"]["bs_raw"])
        self.assertEqual(row["values"]["dealerGamma"], 1.23)
        self.assertEqual(row["values"]["spxGex"], -88.4)
        self.assertEqual(row["values"]["dixPct"], 42.0)
        self.assertEqual(row["provenance"]["spxGex"]["cadence"], "eod_official")
        self.assertEqual(row["provenance"]["dixPct"]["cadence"], "eod_official")
        self.assertEqual(row["aux"]["finra_darkpool"]["spread_vs_spy_pct"], -15.0)
        self.assertEqual(row["values"]["vixVxv"], 26 / 25)

    def test_intraday_overlay_and_ttl(self):
        self.service.sync_history()
        for _ in range(2):
            self.service.refresh_quotes()
            self.service.refresh_chain()
        live = self.service.dashboard()["live"]
        self.assertEqual(self.source.quote_calls, 1)
        self.assertEqual(self.chain_calls, 1)
        self.assertEqual(live["trading_date"], TODAY)
        self.assertEqual(live["provenance"]["vix"]["cadence"], "live_intraday")
        self.assertEqual(live["provenance"]["vixVxv"]["cadence"], "live_intraday")
        self.assertEqual(live["provenance"]["pcIndex"]["as_of"], PRIOR)
        # Core exposure fields stay on consistent EOD/SquawkFlow rulers instead of bs_chain_live overwrite!
        self.assertEqual(live["provenance"]["dealerGamma"]["cadence"], "eod_official")
        self.assertEqual(live["values"]["dealerGamma"], 1.23)
        self.assertEqual(live["values"]["spxGex"], -88.4)
        self.assertEqual(live["aux"]["live_spx_pcr"], 1.4)
        self.assertEqual(live["aux"]["bs_raw"]["bs_dealer_gamma_b"], -5.2)
        self.assertFalse(self.storage.snapshot(TODAY)["finalized"])

    def test_mixed_quote_dates_preserve_published_ratio(self):
        self.service.sync_history()
        quotes, _ = self.source.quotes()
        quotes["vix3m"]["as_of"] = "2026-11-23T20:55:00+00:00"
        with patch.object(self.source, "quotes", return_value=(quotes, {})):
            self.service.refresh_quotes()
        live = self.service.dashboard()["live"]
        self.assertEqual(live["values"]["vix"], 27)
        self.assertEqual(live["values"]["vixVxv"], 26 / 25)
        self.assertEqual(live["provenance"]["vixVxv"]["as_of"], PRIOR)

    def test_finalization_preserves_chain_and_public_raw_exposure(self):
        self.service.sync_history()
        self.service.refresh_quotes()
        self.service.refresh_chain()
        self.now = NOW.replace(hour=22)
        self.source.trading_today = True
        final = self.service.sync_history()[-1]
        self.assertEqual(final["date"], TODAY)
        self.assertTrue(final["finalized"])
        self.assertEqual(final["values"]["dealerGamma"], 1.23)
        self.assertEqual(final["values"]["spxGex"], -88.4)
        self.assertEqual(final["aux"]["bs_raw"]["bs_dealer_gamma_b"], -5.2)
        self.assertEqual(final["aux"]["squeezemetrics_gex"], 1_230_000_000)
        self.assertEqual(final["aux"]["squeezemetrics_dix"], .42)
        self.assertEqual(self.service.dashboard()["live"]["provenance"]["vix"]["as_of"], TODAY)
        self.now += timedelta(hours=12)
        live = self.service.dashboard()["live"]
        self.assertEqual(live["values"]["dealerGamma"], 1.23)
        self.assertEqual(live["provenance"]["dealerGamma"]["cadence"], "eod_official")

    def test_chain_failure_uses_public_fallback(self):
        self.service.sync_history()
        self.service.refresh_quotes()
        self.service.chain_fetch = lambda *args: (_ for _ in ()).throw(ValueError("offline"))
        self.service.refresh_chain()
        live = self.service.dashboard()["live"]
        self.assertEqual(live["values"]["dealerGamma"], 1.23)
        self.assertEqual(live["provenance"]["dealerGamma"]["as_of"], PRIOR)
        self.assertEqual(self.service.health()["sources"]["options.^SPX"]["status"], "unavailable")

    def test_day_specific_overrides_preserve_raw_history(self):
        self.service.sync_history()
        self.service.refresh_quotes()
        payload = self.service.override({"date": "live", "values": {"dealerGamma": -8.9}})
        self.assertEqual(payload["overrides"], {TODAY: {"dealerGamma": -8.9}})
        self.assertEqual(payload["live"]["provenance"]["dealerGamma"]["cadence"], "manual")
        self.assertEqual(payload["history"][-1]["values"]["dealerGamma"], 1.23)
        self.service.override({"date": PRIOR, "values": {"dealerGamma": -7, "dixPct": 41.5}})
        result = self.service.override({"date": PRIOR, "values": {"dealerGamma": None}})
        self.assertEqual(result["history"][-1]["values"]["dealerGamma"], 1.23)
        self.assertTrue(result["history"][-1]["has_override"])
        result = self.service.override({"date": PRIOR, "clear": True})
        self.assertFalse(result["history"][-1]["has_override"])

    def test_process_style_transactions_preserve_parallel_updates(self):
        def save(index):
            independent = Storage(self.folder.name)
            day = date(2026, 10, index).isoformat()
            independent.upsert([dict(empty_record(day), finalized=True)], merge_daily)
            independent.change_override(day, {"vix": 20 + index})

        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(save, range(1, 13)))
        self.assertEqual(len(self.storage.history()), 12)
        self.assertEqual(len(self.storage.overrides()), 12)
        self.assertEqual(len(list(self.storage.snapshots.glob("*.json"))), 12)

    def test_holiday_vix_only_date_excluded_from_history(self):
        holiday = "2026-11-26"

        def daily_with_holiday(start, end):
            series, report = FakeSources.daily_series(self.source, start, end)
            series["vix"][0][holiday] = 26.8
            return series, report

        with patch.object(self.source, "daily_series", side_effect=daily_with_holiday):
            rows = self.service.sync_history()
        self.assertNotIn(holiday, [row["date"] for row in rows])
        self.assertEqual(self.storage.snapshot(holiday), {})

    def test_live_close_does_not_carry_forward_yesterdays_pcr(self):
        self.service.sync_history()
        self.now = NOW.replace(hour=22)
        self.source.trading_today = True
        with patch.object(self.source, "put_call", return_value=({}, {})):
            self.service.sync_history()
        live = self.service.dashboard()["live"]
        self.assertIsNone(live["values"]["pcIndex"])
        self.assertIsNone(live["stress_score"])

    def test_incomplete_session_visible_then_finalized(self):
        with patch.object(self.source, "put_call", return_value=({}, {})):
            row = self.service.sync_history()[-1]
        self.assertTrue(row["session_closed"])
        self.assertFalse(row["fields_complete"])
        self.assertFalse(row["finalized"])
        self.assertIsNone(row["stress_score"])
        self.assertEqual(self.storage.history()[-1], row)
        updated = self.service.sync_history()[-1]
        self.assertTrue(updated["finalized"])
        self.assertIsNotNone(updated["stress_score"])

    def test_partial_cboe_falls_back_to_yahoo_and_upgrades_on_official(self):
        self.now = NOW.replace(hour=22)

        def partial_cboe(url):
            if url.endswith("/VIX_History.csv"):
                return "DATE,CLOSE\n11/23/2026,26.00\n"
            if "VVIX_History.csv" in url:
                return "DATE,VVIX\n11/23/2026,118.00\n11/24/2026,115.00\n"
            if "VIX3M_History.csv" in url:
                return "DATE,CLOSE\n11/23/2026,25.00\n11/24/2026,24.50\n"
            if "VIX9D_History.csv" in url:
                return "DATE,CLOSE\n11/23/2026,27.00\n11/24/2026,25.50\n"
            if "SKEW_History.csv" in url:
                return "DATE,SKEW\n11/23/2026,140.00\n"
            if "DSPX_History.csv" in url:
                return "DATE,DSPX\n11/23/2026,42.00\n11/24/2026,41.00\n"
            if "VIXEQ_History.csv" in url:
                return "DATE,VIXEQ\n11/23/2026,49.00\n11/24/2026,48.00\n"
            if "DIX.csv" in url:
                return (
                    "date,price,dix,gex\n"
                    "2026-11-23,7100,.42,1230000000\n"
                    "2026-11-24,7200,.43,1450000000\n"
                )
            raise HTTPError(url, 404, "Not Found", None, None)

        def yahoo_mock(ticker, start, end):
            if ticker == "^SKEW":
                return {TODAY: 142.0}
            if ticker == "^VIX":
                return {PRIOR: 26.0, TODAY: 24.8}
            if ticker == "^GSPC":
                return {PREVIOUS: 7000.0, PRIOR: 7100.0, TODAY: 7200.0}
            if ticker == "NVDA":
                return {PRIOR: 170.0, TODAY: 172.5}
            return {}

        pub = PublicSources(self.storage)
        with (
            patch.object(pub, "put_call", side_effect=self.source.put_call),
            patch.object(pub, "squawk_gex", side_effect=self.source.squawk_gex),
            patch.object(pub, "finra_darkpool", side_effect=self.source.finra_darkpool),
            patch("data_engine.sources.fetch_text", side_effect=partial_cboe),
            patch("data_engine.sources.yahoo_history", side_effect=yahoo_mock),
        ):
            svc = DashboardService(self.storage, pub, lambda *_: dict(CHAIN), lambda: self.now)
            rows = svc.sync_history()
            by_date = {r["date"]: r for r in rows}
            self.assertEqual(by_date[TODAY]["values"]["vix"], 24.8)
            self.assertEqual(by_date[TODAY]["provenance"]["vix"]["cadence"], "eod_vendor")
            self.assertEqual(by_date[TODAY]["values"]["vixVxv"], 24.8 / 24.5)

            self.assertEqual(by_date[TODAY]["values"]["skew"], 142)
            self.assertEqual(by_date[TODAY]["provenance"]["skew"]["cadence"], "eod_vendor")
            self.assertTrue(by_date[TODAY]["fields_complete"], by_date[TODAY]["values"])
            self.assertFalse(by_date[TODAY]["official_complete"])
            self.assertFalse(by_date[TODAY]["finalized"])

            def full_cboe(url):
                if "SKEW_History.csv" in url:
                    return "DATE,SKEW\n11/23/2026,140.00\n11/24/2026,141.00\n"
                if url.endswith("/VIX_History.csv"):
                    return "DATE,CLOSE\n11/23/2026,26.00\n11/24/2026,24.75\n"
                return partial_cboe(url)

            with patch("data_engine.sources.fetch_text", side_effect=full_cboe):
                rows = svc.sync_history()
            by_date = {r["date"]: r for r in rows}
            self.assertEqual(by_date[TODAY]["values"]["skew"], 141)
            self.assertTrue(by_date[TODAY]["official_complete"])
            self.assertTrue(by_date[TODAY]["finalized"])
            self.assertEqual(by_date[TODAY]["values"]["vix"], 24.75)
            self.assertEqual(by_date[TODAY]["provenance"]["vix"]["cadence"], "eod_official")
            self.assertEqual(by_date[TODAY]["values"]["vixVxv"], 24.75 / 24.5)


if __name__ == "__main__":
    unittest.main()

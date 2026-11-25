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
from data_engine.service import DashboardService, empty_record, merge_daily, historical_delta
from data_engine.sources import CBOE_SERIES, LIVE_TICKERS, PublicSources, cboe_history, provenance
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
        series["squeeze"] = ({day: dict(gex=1_230_000_000, dix=.42, price=7200)}, {})
        return series, {"daily.vix": {"status": "ok"}}

    def put_call(self, dates, now):
        self.pcr_calls += 1
        return {day: dict(pcEquity=.55, pcTotal=.95, pcIndex=1.15) for day in dates}, {}

    def quotes(self):
        self.quote_calls += 1
        values = dict(vix=27, vvix=119, vix3m=26, vix9d=28, dspx=41, vixeq=48, nvda=171, spx=7140)
        meta = provenance("Yahoo", "live_intraday", NOW.isoformat())
        return {key: {"value": values[key], **meta} for key in LIVE_TICKERS}, {}


class ScoringTests(unittest.TestCase):
    def test_all_reference_presets(self):
        reference = (Path(__file__).resolve().parents[1] / "reference" / "original_dashboard.html").read_text()
        presets = reference.split("const SCENARIOS = {", 1)[1].split("const INDICATOR_GROUPS", 1)[0]
        extracted = re.findall(r"values:\s*\{([^}]+)\}", presets)
        self.assertEqual(len(extracted), 5)
        for contents, expected in zip(extracted, ((71, 3, False), (1, 1, False), (26, 2, False),
                                                  (99, 3, True), (38, 4, False))):
            values = {key: float(value) for key, value in re.findall(r"(\w+):\s*(-?[\d.]+)", contents)}
            regime = detect_regime(values)
            self.assertEqual((compute_stress_index(values), regime["stage"], regime["macroDefense"]), expected)
            self.assertEqual(set(values), set(INDICATORS))

    def test_missing_and_reference_thresholds(self):
        self.assertIsNone(compute_stress_index({}))
        self.assertIsNone(detect_regime(dict(vix=30)))
        self.assertEqual(historical_delta(.45, 0, 0, 1.15, .65), 0)
        self.assertEqual(historical_delta(.7, 20, 4, .5, .5), 150)
        self.assertEqual(historical_delta(.2, -20, -4, 1.9, 1.2), -150)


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
        self.assertEqual(result["volume_fallback_contracts"], 1)
        self.assertEqual(result["live_spx_pcr"], 2)
        self.assertGreater(result["bs_dealer_gamma_b"], 0)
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
        self.assertEqual(row["values"]["spxGex"], 12.3)
        self.assertEqual(row["provenance"]["netDelta"]["cadence"], "model_proxy")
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
        self.assertEqual(live["provenance"]["dealerGamma"]["cadence"], "bs_chain_live")
        self.assertEqual(live["aux"]["live_spx_pcr"], 1.4)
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
        self.assertEqual(final["values"]["dealerGamma"], -5.2)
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
        self.service.override({"date": PRIOR, "values": {"dealerGamma": -7, "netDelta": -20}})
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


if __name__ == "__main__":
    unittest.main()

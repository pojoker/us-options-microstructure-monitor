"""Daily observations, live overlays, and the cache-backed dashboard view."""
import logging
import math
import time
from copy import deepcopy
from datetime import UTC, date, datetime, time as clock_time, timedelta
from threading import Event, Lock, Thread

from .options_bs import NOTE as CHAIN_NOTE
from .options_bs import fetch_chain
from .scoring import INDICATORS, assess, clamp
from .sources import (
    CBOE_PCR, CBOE_SERIES, PCR_REQUIRED, DARKPOOL_ETFS, DARKPOOL_MAG7, DARKPOOL_TICKERS, ET, FINRA_DOCS,
    SQUAWK_DOCS, SQUEEZE_CSV, PublicSources, provenance, source_status,
)
from .storage import date_key

QUOTE_TTL = 60
CHAIN_TTL = 300
HISTORY_TTL = 1800
BACKFILL_DAYS = 45
RATIO_INPUTS = {"vixVxv": ("vix", "vix3m"), "vix9dVix": ("vix9d", "vix"),
                "vixeqVix": ("vixeq", "vix")}
CHAIN_FIELDS = ("dealerGamma", "spxGex", "dixPct")
AUX_FIELDS = ("spx", "dix", "vix9d", "vix3m", "vixeq", "live_spx_pcr", "bs_raw",
              "squeezemetrics_gex", "squeezemetrics_dix", "squeezemetrics_gex_pct15y",
              "squeezemetrics_gex_min15y_b", "squawkflow_gex", "finra_darkpool",
              "official_spx_pcr", "spx_return_pct")
LOG = logging.getLogger(__name__)


def now_utc():
    return datetime.now(UTC)


def empty_record(day):
    return {
        "date": day, "values": dict.fromkeys(INDICATORS), "aux": dict.fromkeys(AUX_FIELDS),
        "provenance": {key: provenance("暂无数据", "unavailable", None, "等待公开数据源") for key in INDICATORS},
        "aux_provenance": {},
    }


def daily_complete(row):
    return (row.get("finalized") and row.get("official_complete")
            and all(row["values"].get(key) is not None for key in INDICATORS)
            and all(row["aux"].get(key) is not None for key in (
                "spx", "dix", "vix9d", "vix3m", "vixeq", "squeezemetrics_gex", "squeezemetrics_dix")))


def put(record, key, value, meta):
    if value is not None:
        if key in INDICATORS:
            record["values"][key] = value
            record["provenance"][key] = dict(meta)
        else:
            record["aux"][key] = value
            record["aux_provenance"][key] = dict(meta)


def observation(record, key):
    if key in INDICATORS:
        return record["values"].get(key), record["provenance"].get(key)
    return record["aux"].get(key), record["aux_provenance"].get(key)


def ratio(record, output, lhs, rhs):
    numerator, left = observation(record, lhs)
    denominator, right = observation(record, rhs)
    if numerator is None or denominator is None or denominator <= 0 or not left or not right:
        return
    a, b = left["as_of"], right["as_of"]
    if a[:10] != b[:10] or (len(a) > 10) != (len(b) > 10):
        return
    if len(a) > 10 and abs(datetime.fromisoformat(a) - datetime.fromisoformat(b)) > timedelta(minutes=20):
        return
    cadence = left["cadence"] if left["cadence"] == right["cadence"] else "eod_vendor"
    put(record, output, numerator / denominator,
        provenance(f'{left["source"]} ÷ {right["source"]}', cadence, min(a, b),
                   f'分子 {numerator:g} @ {a}；分母 {denominator:g} @ {b}，时标取较早者。'))


def compute_darkpool_breakdown(day, tickers, prices):
    if not tickers:
        return None
    items = {}
    for sym in DARKPOOL_TICKERS:
        raw = tickers.get(sym)
        if not raw or not raw.get("total_vol"):
            continue
        sv, tv = raw["short_vol"], raw["total_vol"]
        price = prices.get(sym)
        buy_pct = round(100 * sv / tv, 2)
        total_b = round(tv * price / 1e9, 3) if price else None
        buy_b = round(sv * price / 1e9, 3) if price else None
        items[sym] = {
            "symbol": sym,
            "group": "etf" if sym in DARKPOOL_ETFS else "mag7",
            "price": round(price, 2) if price else None,
            "short_vol": sv,
            "total_vol": tv,
            "buy_pct": buy_pct,
            "total_usd_b": total_b,
            "buy_usd_b": buy_b,
        }
    if not items:
        return None

    def summarize(group_syms):
        rows = [items[s] for s in group_syms if s in items]
        if not rows:
            return None
        if all(r["total_usd_b"] is not None for r in rows):
            tot_b = sum(r["total_usd_b"] for r in rows)
            buy_b = sum(r["buy_usd_b"] for r in rows)
            pct = round(100 * buy_b / tot_b, 2) if tot_b > 0 else None
            return {"total_usd_b": round(tot_b, 2), "buy_usd_b": round(buy_b, 2), "buy_pct": pct, "weighted": "usd"}
        tot_v = sum(r["total_vol"] for r in rows)
        buy_v = sum(r["short_vol"] for r in rows)
        return {"total_usd_b": None, "buy_usd_b": None, "buy_pct": round(100 * buy_v / tot_v, 2) if tot_v else None, "weighted": "shares"}

    etf_agg = summarize(DARKPOOL_ETFS)
    mag7_agg = summarize(DARKPOOL_MAG7)
    spy_pct = items.get("SPY", {}).get("buy_pct")
    mag7_pct = mag7_agg["buy_pct"] if mag7_agg else None
    spread = round(mag7_pct - spy_pct, 2) if mag7_pct is not None and spy_pct is not None else None
    core_tot = (round((etf_agg["total_usd_b"] or 0) + (mag7_agg["total_usd_b"] or 0), 2)
                if etf_agg and mag7_agg and etf_agg["total_usd_b"] is not None and mag7_agg["total_usd_b"] is not None
                else None)
    core_buy = (round((etf_agg["buy_usd_b"] or 0) + (mag7_agg["buy_usd_b"] or 0), 2)
                if etf_agg and mag7_agg and etf_agg["buy_usd_b"] is not None and mag7_agg["buy_usd_b"] is not None
                else None)
    return {
        "as_of": day,
        "core9_total_usd_b": core_tot,
        "core9_buy_usd_b": core_buy,
        "etf": etf_agg,
        "mag7": mag7_agg,
        "spy_buy_pct": spy_pct,
        "qqq_buy_pct": items.get("QQQ", {}).get("buy_pct"),
        "nvda_buy_pct": items.get("NVDA", {}).get("buy_pct"),
        "spread_vs_spy_pct": spread,
        "tickers": items,
    }


def finra_darkpool_meta(day, dp):
    tot = dp.get("core9_total_usd_b")
    mag7 = (dp.get("mag7") or {}).get("buy_pct")
    spy = dp.get("spy_buy_pct")
    extra = f"核心9标的暗池成交 ${tot:.1f}B · SPY {spy:.1f}% vs 七巨头 {mag7:.1f}%" if tot and mag7 and spy else f"交易日 {day}"
    return provenance(
        "FINRA Reg SHO · 官方每日场外/暗池成交账本",
        "eod_official",
        day,
        f"美国金融业监管局 CNMS 每日真实暗池卖空发货股数 × 收盘价（{extra}）。",
        FINRA_DOCS,
    )


def squawk_exposure_meta(day, sq):
    settle = sq.get("oi_settle_date") or day
    contracts = sq.get("contracts")
    flip = sq.get("gamma_flip")
    cw, pw = sq.get("call_wall"), sq.get("put_wall")
    extras = []
    if contracts:
        extras.append(f"{contracts:,} 合约全链结算 OI ({settle})")
    if flip:
        extras.append(f"Flip {flip:.0f}")
    if pw and cw:
        extras.append(f"Put/Call Wall {pw:.0f}/{cw:.0f}")
    detail = " · ".join(extras) if extras else f"结算 OI {settle}"
    return provenance(
        "SquawkFlow · SPX 全链结算 GEX (CC BY-NC 4.0)",
        "eod_official",
        day,
        f"每 1% SPX 波动全链名义 GEX（{detail}；非商业署名源）。",
        SQUAWK_DOCS,
    )


def public_exposure(record):
    result = {}
    raw = record["aux"].get("squeezemetrics_gex")
    day = record["date"]
    gamma = round(raw / 1e9, 2) if raw is not None else None
    if gamma is not None:
        meta = record["aux_provenance"]["squeezemetrics_gex"]
        pct = record["aux"].get("squeezemetrics_gex_pct15y")
        min15 = record["aux"].get("squeezemetrics_gex_min15y_b")
        pct_note = f"；2011 年以来 15 年历史低尾分位 {pct:.2f}%（15 年极值 {min15:.2f} $B）" if pct is not None and min15 is not None else ""
        result["dealerGamma"] = (gamma, {**meta, "note": f"SqueezeMetrics DDOI 做市商方向调整净敞口（原始 GEX ÷ 1e9，$B / 1% SPX{pct_note}）"})

    sq = record["aux"].get("squawkflow_gex")
    if isinstance(sq, dict) and sq.get("net_gex_b") is not None:
        result["spxGex"] = (sq["net_gex_b"], squawk_exposure_meta(day, sq))
    elif gamma is not None:
        result["spxGex"] = (round(gamma * 10, 1), provenance(
            "SqueezeMetrics 换算估算 (Fallback)", "model_proxy", day,
            "SquawkFlow 缺失时的回退估算：每 1% Gamma 的 10 倍线性敞口。", SQUEEZE_CSV))

    dix = record["aux"].get("squeezemetrics_dix")
    if dix is not None:
        dix_meta = record["aux_provenance"].get("squeezemetrics_dix") or provenance(
            "SqueezeMetrics · DIX", "eod_official", day, "公开日频序列", SQUEEZE_CSV)
        dp = record["aux"].get("finra_darkpool") or {}
        dp_note = (f"；同日 FINRA 核心池（SPY+QQQ+七巨头）真实暗池成交 ${dp['core9_total_usd_b']:.1f}B"
                   if dp.get("core9_total_usd_b") is not None else "")
        result["dixPct"] = (round(dix * 100, 2), {
            **dix_meta,
            "note": f"SqueezeMetrics 官方标普500美元加权暗池机构买盘占比（100% 监管成交聚合，中枢 ~44–45%{dp_note}）。",
        })
    return result


def build_daily(series, pcr, dates, squawk=None, finra=None):
    squawk = squawk or {}
    finra = finra or {}
    spx, _ = series["spx"]
    squeeze_rows = series["squeeze"][0]
    combined_spx = {d: row["price"] for d, row in squeeze_rows.items() if row.get("price") is not None} | dict(spx)
    spx_dates = sorted(combined_spx)
    previous = {day: combined_spx[prior] for prior, day in zip(spx_dates, spx_dates[1:])}
    records = []
    for day in dates:
        record = empty_record(day)
        record["session_closed"] = True
        for key, (rows, meta) in series.items():
            if key not in ("squeeze", "_fallbacks") and not key.startswith("dp_") and day in rows:
                put(record, key, rows[day], {**meta, "as_of": day})
        for key, (fb_rows, fb_meta) in series.get("_fallbacks", ({}, {}))[0].items():
            if day in fb_rows and observation(record, key)[0] is None:
                put(record, key, fb_rows[day], {**fb_meta, "as_of": day})
        for name, value in pcr.get(day, {}).items():
            put(record, name, value, provenance("CBOE EOD官方 · Daily Options Market Statistics",
                                                "eod_official", day, "每日成交量 Put/Call 比", CBOE_PCR.format(day)))
        squeeze = squeeze_rows.get(day, {})
        gex, dix = squeeze.get("gex"), squeeze.get("dix")
        squeeze_meta = provenance("SqueezeMetrics · DIX/GEX", "eod_official", day,
                                  "公开日频序列", SQUEEZE_CSV)
        put(record, "dix", dix, squeeze_meta)
        put(record, "squeezemetrics_dix", dix, squeeze_meta)
        put(record, "squeezemetrics_gex", gex, squeeze_meta)
        put(record, "squeezemetrics_gex_pct15y", squeeze.get("gex_pct15y"), squeeze_meta)
        put(record, "squeezemetrics_gex_min15y_b", squeeze.get("gex_min15y_b"), squeeze_meta)
        if day in squawk:
            put(record, "squawkflow_gex", squawk[day], squawk_exposure_meta(day, squawk[day]))
        if day in finra:
            day_prices = {"NVDA": series.get("nvda", ({},))[0].get(day)}
            for sym in DARKPOOL_TICKERS:
                if sym != "NVDA":
                    day_prices[sym] = series.get(f"dp_{sym.lower()}", ({},))[0].get(day)
            dp_breakdown = compute_darkpool_breakdown(day, finra[day], day_prices)
            if dp_breakdown:
                put(record, "finra_darkpool", dp_breakdown, finra_darkpool_meta(day, dp_breakdown))
        if observation(record, "spx")[0] is None and squeeze.get("price") is not None:
            put(record, "spx", squeeze["price"],
                provenance("SqueezeMetrics · SPX 收盘 (Fallback)", "eod_vendor", day,
                           "Yahoo 日线暂缺时回退至 SqueezeMetrics 同日 SPX 收盘价", SQUEEZE_CSV))
        spx_close, _ = observation(record, "spx")
        if spx_close is not None and day in previous:
            spx_return = 100 * (spx_close / previous[day] - 1)
            put(record, "spx_return_pct", spx_return, record["aux_provenance"]["spx"])
        for key, (value, meta) in public_exposure(record).items():
            put(record, key, value, meta)
        for key, (lhs, rhs) in RATIO_INPUTS.items():
            ratio(record, key, lhs, rhs)
        records.append(record)
    return records


def apply_chain(record, chain):
    """Attach intraday Yahoo ^SPX option-chain diagnostics to aux ONLY (never overwrites core exposure gauges)."""
    meta = provenance("Yahoo Finance ^SPX · Black–Scholes (盘中辅助)", "bs_chain_live", chain["as_of"],
                      CHAIN_NOTE, "https://finance.yahoo.com/quote/%5ESPX/options/")
    put(record, "bs_raw", chain, meta)
    put(record, "live_spx_pcr", chain.get("live_spx_pcr"), meta)


def merge_daily(old, new):
    record = deepcopy(old) if old else empty_record(new["date"])
    # Legacy snapshots used finalized solely to identify a historical session.
    record["session_closed"] = any(
        row.get("session_closed", row.get("finalized", False)) for row in (record, new)
    )
    chain = new["aux"].get("bs_raw")
    stored_chain = record["aux"].get("bs_raw")
    # Clean any legacy bs_chain_live overwrites on core CHAIN_FIELDS so historical rulers stay 100% consistent.
    # Purge retired synthetic netDelta key from stored snapshots on upgrade.
    record["values"].pop("netDelta", None)
    record["provenance"].pop("netDelta", None)
    for key in INDICATORS:
        record["values"].setdefault(key, None)
        record["provenance"].setdefault(key, provenance("暂无数据", "unavailable", None, "等待公开数据源"))
    for key in CHAIN_FIELDS:
        if record["provenance"].get(key, {}).get("cadence") == "bs_chain_live":
            record["values"][key] = None
            record["provenance"][key] = provenance("暂无数据", "unavailable", None, "等待公开数据源")
    for key in (*INDICATORS, *AUX_FIELDS):
        if key in ("bs_raw", "live_spx_pcr"):
            continue
        value, meta = observation(new, key)
        current, current_meta = observation(record, key)
        if value is None or not meta or meta["cadence"] == "bs_chain_live":
            continue
        if current is not None and current_meta and current_meta["cadence"] == "eod_official" and meta["cadence"] in ("eod_vendor", "model_proxy"):
            continue
        put(record, key, value, meta)
    for key, (value, meta) in public_exposure(record).items():
        put(record, key, value, meta)
    if stored_chain and (not chain or stored_chain["as_of"] >= chain["as_of"]):
        chain = stored_chain
    if chain:
        record["aux"]["live_spx_pcr"] = None
        record["aux_provenance"].pop("live_spx_pcr", None)
        apply_chain(record, chain)
    for key, (lhs, rhs) in RATIO_INPUTS.items():
        ratio(record, key, lhs, rhs)
    record["provenance_summary"] = {key: meta["cadence"] for key, meta in record["provenance"].items()}
    record["has_override"] = False
    record["fields_complete"] = all(record["values"].get(k) is not None for k in INDICATORS)
    # Official confirmation covers the Cboe inputs, not vendor-only instruments.
    record["official_complete"] = record["fields_complete"] and all(
        value is not None and meta and meta.get("cadence") == "eod_official"
        and meta.get("as_of") == record["date"]
        for value, meta in (observation(record, k) for k in CBOE_SERIES.keys() | PCR_REQUIRED)
    )
    record["finalized"] = record["session_closed"] and record["official_complete"]
    return assess(record)


def apply_override(record, overrides):
    changes = overrides.get(record["date"], {})
    result = deepcopy(record)
    for key, value in changes.items():
        put(result, key, value, provenance("用户手动校准", "manual", record["date"], "已保存的日度覆盖值"))
    result["has_override"] = bool(changes)
    result["provenance_summary"] = {key: meta["cadence"] for key, meta in result["provenance"].items()}
    return assess(result)


class DashboardService:
    def __init__(self, storage, sources=None, chain_fetch=fetch_chain, clock=now_utc):
        self.storage = storage
        self.sources = sources if sources is not None else PublicSources(storage)
        self.chain_fetch = chain_fetch
        self.clock = clock
        self.state_lock = Lock()
        self.locks = {key: Lock() for key in ("quotes", "chain", "history")}
        self.checked = {}
        self.cache_times = {}
        self.health_sources = {}
        self.quotes = {}
        self.chain = None
        self.stop = Event()

    def _checked(self, key, ttl):
        return time.monotonic() - self.checked.get(key, -math.inf) < ttl

    def _update_status(self, key, updates):
        with self.state_lock:
            self.cache_times[key] = self.clock().isoformat()
            self.health_sources.update(updates)

    def sync_history(self, days=8, scheduled=False, force=True):
        with self.locks["history"]:
            if not force and self._checked("history", HISTORY_TTL):
                return self.storage.history()
            now = self.clock()
            et = now.astimezone(ET)
            if scheduled and (et.weekday() >= 5 or et.hour < 16):
                return self.storage.history()
            if scheduled and daily_complete(self.storage.snapshot(et.date().isoformat())):
                return self.storage.history()
            end = (et.date() - timedelta(days=int(et.hour < 16))).isoformat()
            start = (date.fromisoformat(end) - timedelta(days=max(21, 2 * days))).isoformat()
            series, report = self.sources.daily_series(start, end)
            spx_days = set(series["spx"][0])
            squeeze_days = set(series["squeeze"][0])
            vix_days = set(series["vix"][0])
            anchors = squeeze_days | (vix_days & spx_days)
            dates = sorted(anchors or (vix_days | spx_days))[-days:]
            pcr, pcr_report = self.sources.put_call(dates, now)
            squawk_fn = getattr(self.sources, "squawk_gex", None)
            today_iso = et.date().isoformat()
            squawk_dates = sorted(set(dates) | ({today_iso} if et.weekday() < 5 else set()))
            squawk, squawk_report = squawk_fn(squawk_dates, now) if squawk_fn else ({}, {})
            finra_fn = getattr(self.sources, "finra_darkpool", None)
            finra_dates = sorted(set(dates) | ({today_iso} if et.weekday() < 5 else set()))
            finra, finra_report = finra_fn(finra_dates, now) if finra_fn else ({}, {})
            rows = self.storage.upsert(build_daily(series, pcr, dates, squawk, finra), merge_daily)
            if (today_iso in squawk or today_iso in finra) and today_iso not in dates:
                today_rec = empty_record(today_iso)
                if today_iso in squawk:
                    put(today_rec, "squawkflow_gex", squawk[today_iso], squawk_exposure_meta(today_iso, squawk[today_iso]))
                    put(today_rec, "spxGex", squawk[today_iso]["net_gex_b"], squawk_exposure_meta(today_iso, squawk[today_iso]))
                if today_iso in finra:
                    with self.state_lock:
                        q_map = self.quotes.copy()
                    today_prices = {"NVDA": q_map.get("nvda", {}).get("value") or series.get("nvda", ({},))[0].get(today_iso)}
                    for sym in DARKPOOL_TICKERS:
                        if sym != "NVDA":
                            q_key = f"dp_{sym.lower()}"
                            today_prices[sym] = q_map.get(q_key, {}).get("value") or series.get(q_key, ({},))[0].get(today_iso)
                    dp_today = compute_darkpool_breakdown(today_iso, finra[today_iso], today_prices)
                    if dp_today:
                        put(today_rec, "finra_darkpool", dp_today, finra_darkpool_meta(today_iso, dp_today))
                self.storage.upsert([today_rec], merge_daily)
            self.checked["history"] = time.monotonic()
            self._update_status("history", report | pcr_report | squawk_report | finra_report)
            return rows

    def refresh_quotes(self, force=False):
        with self.locks["quotes"]:
            if not force and self._checked("quotes", QUOTE_TTL):
                return
            quotes, report = self.sources.quotes()
            with self.state_lock:
                self.quotes.update({key: quote for key, quote in quotes.items()
                                    if quote["as_of"] >= self.quotes.get(key, {}).get("as_of", "")})
            self.checked["quotes"] = time.monotonic()
            self._update_status("quotes", report)

    def refresh_chain(self, force=False):
        with self.locks["chain"]:
            if not force and self._checked("chain", CHAIN_TTL):
                return
            now = self.clock()
            et = now.astimezone(ET)
            day = et.date().isoformat()
            with self.state_lock:
                spot = self.quotes.get("spx")
            recent = spot and datetime.fromisoformat(spot["as_of"]).astimezone(ET).date() == et.date()
            if et.weekday() >= 5 or not (clock_time(9, 30) <= et.time() <= clock_time(16, 5)) or not recent:
                with self.state_lock:
                    self.health_sources["options.^SPX"] = source_status("awaiting_session")
                # The next quote refresh can make the chain eligible before its normal TTL.
                return
            try:
                chain = self.chain_fetch(spot["value"], now)
                chain["spot_as_of"] = spot["as_of"]
                candidate = empty_record(day)
                apply_chain(candidate, chain)
                self.storage.upsert([candidate], merge_daily)
            except Exception as exc:
                report = source_status("unavailable", detail=str(exc))
            else:
                with self.state_lock:
                    self.chain = chain
                status = "partial" if chain.get("failed_expirations") else "ok"
                report = source_status(status, chain["as_of"], f'{chain["contracts"]} contracts')
            self.checked["chain"] = time.monotonic()
            self._update_status("chain", {"options.^SPX": report})

    def refresh(self, include_chain=False, sync_history=False):
        self.refresh_quotes(force=True)
        if include_chain:
            self.refresh_chain(force=True)
        if sync_history:
            self.sync_history()
        return self.dashboard()

    def start_background(self):
        def repeat(key, interval, action, initial_delay=0):
            if initial_delay and self.stop.wait(initial_delay):
                return
            while not self.stop.is_set():
                try:
                    action()
                except Exception as exc:
                    LOG.warning("%s refresh failed: %s", key, exc)
                    self._update_status(key, {key: source_status("unavailable", detail=str(exc))})
                self.stop.wait(interval)

        workers = (
            ("quotes", QUOTE_TTL, self.refresh_quotes, 0),
            ("chain", 20, self.refresh_chain, 2),
            ("history", HISTORY_TTL, lambda: self.sync_history(
                days=BACKFILL_DAYS if len(self.storage.history()) < 35 else 8, force=False), 0),
        )
        for args in workers:
            Thread(target=repeat, args=args, daemon=True, name=f"refresh-{args[0]}").start()

    def _live_record(self, history, now):
        et = now.astimezone(ET)
        today = et.date().isoformat()
        with self.state_lock:
            quotes, chain = self.quotes.copy(), self.chain
            source_state = self.health_sources.copy()
        usable = {key: quote for key, quote in quotes.items()
                  if datetime.fromisoformat(quote["as_of"]).astimezone(ET).date() == et.date()}
        day = today if usable and et.time() >= clock_time(9, 30) else history[-1]["date"] if history else None
        record = empty_record(day)
        # Carry forward each last published measurement independently.
        for row in history:
            for key in (*INDICATORS, *AUX_FIELDS):
                value, meta = observation(row, key)
                if value is None or not meta:
                    continue
                if (key in (*CHAIN_FIELDS, "bs_raw", "live_spx_pcr")
                        and meta["cadence"] == "bs_chain_live" and row["date"] != today):
                    continue
                put(record, key, value, meta)
        # A historical snapshot may have BS fields in place of the public close.
        remaining = set(CHAIN_FIELDS)
        for row in reversed(history):
            for key, (value, meta) in public_exposure(row).items():
                if key in remaining:
                    if (record["provenance"][key]["as_of"] or "") < row["date"]:
                        put(record, key, value, meta)
                    remaining.remove(key)
            if not remaining:
                break

        if et.weekday() < 5 and clock_time(9, 30) <= et.time() < clock_time(16):
            for key, quote in usable.items():
                if key.startswith("dp_") or now - datetime.fromisoformat(quote["as_of"]) > timedelta(minutes=35):
                    continue
                put(record, key, quote["value"], {k: v for k, v in quote.items() if k != "value"})
            for key, (lhs, rhs) in RATIO_INPUTS.items():
                ratio(record, key, lhs, rhs)
        elif et.weekday() < 5 and et.time() >= clock_time(16):
            updated_close = False
            for key, quote in usable.items():
                if key.startswith("dp_"):
                    continue
                _, current_meta = observation(record, key)
                if ((current_meta or {}).get("as_of") or "")[:10] < today:
                    put(record, key, quote["value"], {k: v for k, v in quote.items() if k != "value"})
                    updated_close = True
            if updated_close:
                for key, (lhs, rhs) in RATIO_INPUTS.items():
                    ratio(record, key, lhs, rhs)

        if day == today:
            today_snap = self.storage.snapshot(day)
            sq_today = today_snap.get("aux", {}).get("squawkflow_gex")
            if isinstance(sq_today, dict) and sq_today.get("net_gex_b") is not None:
                sq_meta = squawk_exposure_meta(day, sq_today)
                put(record, "squawkflow_gex", sq_today, sq_meta)
                put(record, "spxGex", sq_today["net_gex_b"], sq_meta)
            dp_today = today_snap.get("aux", {}).get("finra_darkpool")
            if isinstance(dp_today, dict) and dp_today.get("tickers"):
                put(record, "finra_darkpool", dp_today, finra_darkpool_meta(day, dp_today))
            if not chain:
                chain = today_snap.get("aux", {}).get("bs_raw")
            if chain and datetime.fromisoformat(chain["as_of"]).astimezone(ET).date() == et.date():
                apply_chain(record, chain)
        # Once the close is in history, never turn yesterday's missing inputs
        # into a seemingly complete live score. Keep the intraday overlay intact.
        if history and day == history[-1]["date"] and (day != today or et.time() >= clock_time(16)):
            for key in INDICATORS:
                if history[-1]["values"].get(key) is None:
                    record["values"][key] = None
                    record["provenance"][key] = history[-1]["provenance"][key]
        warnings = []
        if not history:
            warnings.append("正在加载日频数据。")
        missing = [key for key, value in record["values"].items() if value is None]
        if missing:
            warnings.append("暂无指标：" + "、".join(missing))
        if record["aux"]["bs_raw"] is None:
            warnings.append("当前交易日暂未采集盘中期权链辅助样本；核心敞口采用 SqueezeMetrics / SquawkFlow 同口径日频序列。")
        elif record["aux"]["bs_raw"].get("failed_expirations"):
            warnings.append("SPX 期权链部分期限缺失。详见溯源。")
        elif now - datetime.fromisoformat(record["aux"]["bs_raw"]["as_of"]) > timedelta(seconds=2 * CHAIN_TTL):
            warnings.append("正在使用本交易日最近一次取得的 SPX 期权链。")
        delayed = sum(quote["status"] != "ok" for key, quote in source_state.items() if key.startswith("quote."))
        if delayed:
            warnings.append(f"{delayed} 路 Yahoo 盘中报价暂不可用，已保留最近可用数值。")
        if usable and et.time() < clock_time(16):
            warnings.append("SKEW 与 CBOE P/C 为日终发布。盘中报价可能延迟。")
        return record, warnings

    def dashboard(self):
        history, overrides = self.storage.history(), self.storage.overrides()
        now = self.clock()
        record, warnings = self._live_record(history, now)
        live = apply_override(record, overrides)
        with self.state_lock:
            latest_update = max(self.cache_times.values(), default=None)
        if latest_update:
            updated = datetime.fromisoformat(latest_update)
        elif history:
            updated = datetime.fromtimestamp(self.storage.history_file.stat().st_mtime, UTC)
        else:
            updated = now
        live.update({
            "trading_date": live.pop("date"),
            "as_of_utc": updated.astimezone(UTC).isoformat(), "as_of_et": updated.astimezone(ET).isoformat(),
            "as_of_local": updated.astimezone().isoformat(), "warnings": warnings,
        })
        return {"live": live,
                "history": [apply_override(row, overrides) for row in history[-BACKFILL_DAYS:]],
                "overrides": overrides}

    def health(self):
        history = self.storage.history()
        with self.state_lock:
            return {
                "status": "ok" if history else "warming",
                "cache_timestamps": {key: self.cache_times.get(key) for key in self.locks},
                "cache_ttl_seconds": {"quotes": QUOTE_TTL, "chain": CHAIN_TTL, "history": HISTORY_TTL},
                "history": {"count": len(history), "start": history[0]["date"] if history else None,
                            "end": history[-1]["date"] if history else None,
                            "complete_days": sum(all(v is not None for v in row["values"].values()) for row in history)},
                "sources": self.health_sources.copy(),
            }

    def override(self, payload):
        if not isinstance(payload, dict) or "date" not in payload:
            raise ValueError("An override requires a date or 'live'")
        day = payload["date"]
        if day == "live":
            day = self._live_record(self.storage.history(), self.clock())[0]["date"]
            if day is None:
                raise ValueError("A trading date is not available yet")
        date_key(day)
        if payload.get("clear") is True:
            values = None
        else:
            values = payload.get("values")
            if not isinstance(values, dict) or not values:
                raise ValueError("Provide a values object or clear=true")
            for key, value in values.items():
                if key not in INDICATORS:
                    raise ValueError(f"Unknown indicator: {key}")
                if value is None:
                    continue
                if type(value) not in (float, int) or abs(value) > 1e9 or not math.isfinite(value):
                    raise ValueError(f"Expected a finite numeric value for {key}")
                if key not in CHAIN_FIELDS and value < 0 or key in ("vix", *RATIO_INPUTS) and value <= 0:
                    raise ValueError(f"Out-of-range value for {key}")
                if key == "dixPct" and not (0 <= value <= 100):
                    raise ValueError("dixPct must be between 0 and 100")
        self.storage.change_override(day, values)
        return self.dashboard()

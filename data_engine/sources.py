"""Adapters for the public feeds. Each adapter retains the date of observation."""
import csv
import io
import json
import logging
import math
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import yfinance as yf

ET = ZoneInfo("America/New_York")
CBOE_CSV = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv"
CBOE_PCR = "https://cdn.cboe.com/data/us/options/market_statistics/daily/{}_daily_options"
SQUEEZE_CSV = "https://squeezemetrics.com/monitor/static/DIX.csv"
SQUAWK_CURRENT = "https://api.squawkflow.com/api/v1/gex/spx"
SQUAWK_HISTORICAL = "https://api.squawkflow.com/api/v1/gex/spx/historical?date={}"
SQUAWK_ARCHIVE = "https://raw.githubusercontent.com/dhawalc/spx-gamma-levels/main/data/daily/{}.json"
SQUAWK_ARCHIVE_END = "2026-12-11"
SQUAWK_DOCS = "https://squawkflow.com/docs"
FINRA_REGSHO = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{}.txt"
FINRA_DOCS = "https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data/daily-short-sale-volume-files"
DARKPOOL_ETFS = ("SPY", "QQQ")
DARKPOOL_MAG7 = ("NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "TSLA")
DARKPOOL_TICKERS = DARKPOOL_ETFS + DARKPOOL_MAG7
CBOE_SERIES = {
    "vix": ("VIX", "CLOSE"), "vvix": ("VVIX", "VVIX"),
    "vix3m": ("VIX3M", "CLOSE"), "vix9d": ("VIX9D", "CLOSE"),
    "skew": ("SKEW", "SKEW"), "dspx": ("DSPX", "DSPX"),
    "vixeq": ("VIXEQ", "VIXEQ"),
}
PRICE_TICKERS = {"nvda": "NVDA", "spx": "^GSPC"} | {
    f"dp_{sym.lower()}": sym for sym in DARKPOOL_TICKERS if sym != "NVDA"
}
LIVE_TICKERS = (
    {key: "^" + value[0] for key, value in CBOE_SERIES.items() if key != "skew"}
    | {"nvda": "NVDA", "spx": "^GSPC"}
    | {f"dp_{sym.lower()}": sym for sym in DARKPOOL_TICKERS if sym != "NVDA"}
)
PCR_NAMES = {
    "EQUITY PUT/CALL RATIO": "pcEquity",
    "TOTAL PUT/CALL RATIO": "pcTotal",
    "INDEX PUT/CALL RATIO": "pcIndex",
    "SPX + SPXW + SPXO PUT/CALL RATIO": "official_spx_pcr",
}
PCR_REQUIRED = {"pcEquity", "pcTotal", "pcIndex"}
LOG = logging.getLogger(__name__)


def number(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def provenance(source, cadence, as_of, note="", url=None):
    result = {"source": source, "cadence": cadence, "as_of": as_of, "note": note}
    if url:
        result["url"] = url
    return result


def fetch_text(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; LocalOptionsMonitor/1.0)"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=10) as response:
                return response.read().decode("utf-8-sig")
        except HTTPError as exc:
            if attempt or exc.code not in {429, 500, 502, 503, 504}:
                raise
        except (URLError, OSError):
            if attempt:
                raise


def cboe_history(symbol, column):
    url = CBOE_CSV.format(symbol)
    reader = csv.DictReader(io.StringIO(fetch_text(url)))
    rows = {}
    for row in reader:
        value = number(row[column])
        if value is not None and value > 0:
            day = datetime.strptime(row["DATE"], "%m/%d/%Y").date().isoformat()
            rows[day] = value
    if not rows:
        raise ValueError("empty CBOE series")
    return rows


def squeeze_history(start, end):
    parsed = []
    for row in csv.DictReader(io.StringIO(fetch_text(SQUEEZE_CSV))):
        day = date.fromisoformat(row["date"]).isoformat()
        parsed.append((day, {key: number(row[key]) for key in ("gex", "dix", "price")}))
    all_gex = sorted(item["gex"] for _, item in parsed if item["gex"] is not None)
    min_gex_b = round(all_gex[0] / 1e9, 2) if all_gex else None
    total_obs = len(all_gex)
    rows = {}
    for day, item in parsed:
        if start <= day <= end:
            pct = (round(100 * bisect_right(all_gex, item["gex"]) / total_obs, 2)
                   if item["gex"] is not None and total_obs else None)
            rows[day] = {**item, "gex_pct15y": pct, "gex_min15y_b": min_gex_b, "gex_obs15y": total_obs}
    if not rows:
        raise ValueError("empty SqueezeMetrics series in requested range")
    return rows


def parse_squawk_payload(payload, expected_day):
    if isinstance(payload, dict) and "data" in payload:
        if not payload.get("success"):
            raise ValueError("SquawkFlow returned success=false")
        data = payload["data"] or {}
        if data.get("inputsStale"):
            raise ValueError(data.get("staleReason") or "SquawkFlow inputsStale=true")
        as_of = data.get("asOfDate")
        if expected_day and as_of != expected_day:
            raise ValueError(f"SquawkFlow asOfDate {as_of} != {expected_day}")
        net_gex = number(data.get("netGex"))
        if net_gex is None:
            raise ValueError("SquawkFlow missing netGex")
        return {
            "net_gex_b": round(net_gex / 1e9, 2),
            "net_gex_raw": net_gex,
            "oi_settle_date": data.get("oiSettleDate"),
            "gamma_flip": number(data.get("gexFlipPrice")),
            "call_wall": number(data.get("callWall")),
            "put_wall": number(data.get("putWall")),
            "contracts": int(data["contractsAnalyzed"]) if number(data.get("contractsAnalyzed")) else None,
            "levels_as_of": data.get("levelsAsOf") or as_of,
            "source_kind": "squawkflow_api",
        }
    if isinstance(payload, dict) and "net_gex_dollars" in payload:
        as_of = payload.get("date")
        if expected_day and as_of != expected_day:
            raise ValueError(f"Archive date {as_of} != {expected_day}")
        net_gex = number(payload.get("net_gex_dollars"))
        if net_gex is None:
            raise ValueError("Archive missing net_gex_dollars")
        return {
            "net_gex_b": round(net_gex / 1e9, 2),
            "net_gex_raw": net_gex,
            "oi_settle_date": payload.get("oi_settle_date"),
            "gamma_flip": number(payload.get("zero_gamma_flip")),
            "call_wall": number(payload.get("call_wall")),
            "put_wall": number(payload.get("put_wall")),
            "contracts": int(payload["contracts_analyzed"]) if number(payload.get("contracts_analyzed")) else None,
            "levels_as_of": as_of,
            "source_kind": "squawkflow_archive",
        }
    raise ValueError("unrecognized SquawkFlow payload")


def parse_finra_regsho(text, expected_day):
    compact_day = expected_day.replace("-", "")
    tracked = set(DARKPOOL_TICKERS)
    tickers = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) < 5 or parts[0] != compact_day:
            continue
        sym = parts[1].strip()
        if sym not in tracked:
            continue
        sv = number(parts[2])
        tv = number(parts[4])
        if sv is not None and tv is not None and tv > 0 and sv >= 0:
            tickers[sym] = {"short_vol": round(sv, 2), "total_vol": round(tv, 2)}
    if len(tickers) < 5:
        raise ValueError(f"FINRA RegSHO missing core tickers for {expected_day} (found {len(tickers)})")
    return tickers


def yahoo_closes(ticker, **parameters):
    last_error = None
    for _ in range(2):
        try:
            closes = yf.Ticker(ticker).history(auto_adjust=False, **parameters)["Close"]
            if not closes.dropna().empty:
                return closes
            last_error = ValueError("Yahoo returned no usable closes")
        except Exception as exc:
            last_error = exc
    raise last_error


def yahoo_history(ticker, start, end):
    closes = yahoo_closes(ticker,
        start=start, end=(date.fromisoformat(end) + timedelta(days=2)).isoformat(),
        timeout=10,
    )
    return {day: close for timestamp, raw in closes.items()
            if start <= (day := timestamp.date().isoformat()) <= end
            and (close := number(raw)) is not None and close > 0}


def yahoo_quote(ticker):
    closes = yahoo_closes(ticker, period="5d", interval="5m", prepost=False, timeout=8)
    for timestamp, raw in reversed(list(closes.items())):
        close = number(raw)
        if close is not None and close > 0:
            return {
                "value": close,
                **provenance(f"Yahoo Finance {ticker}", "live_intraday",
                             timestamp.tz_convert(UTC).isoformat(),
                             "5 分钟栏起始时间（行情可能延迟）",
                             f"https://finance.yahoo.com/quote/{ticker.replace('^', '%5E')}/"),
            }
    raise ValueError("no intraday close")


def source_status(status, as_of=None, detail=None):
    return {"status": status, "as_of": as_of, "detail": detail}


class PublicSources:
    def __init__(self, storage):
        self.storage = storage
        yf.set_tz_cache_location(str(storage.directory / ".yfinance"))

    def daily_series(self, start, end):
        def index(key, symbol, column):
            try:
                raw = cboe_history(symbol, column)
                rows = {day: v for day, v in raw.items() if start <= day <= end}
                if not rows:
                    raise ValueError("no CBOE closes in requested range")
            except Exception as exc:
                LOG.info("CBOE %s unavailable, trying Yahoo: %s", symbol, exc)
                return yahoo(key, "^" + symbol)
            meta = provenance(f"CBOE EOD官方 · {symbol}", "eod_official", None, "官方指数收盘", CBOE_CSV.format(symbol))
            latest_cboe = max(rows)
            if latest_cboe < end:
                try:
                    y_rows = yahoo_history("^" + symbol, latest_cboe, end)
                    extra = {d: v for d, v in y_rows.items() if d > latest_cboe}
                except Exception as exc:
                    LOG.info("Yahoo trailing fallback for ^%s failed: %s", symbol, exc)
                    extra = {}
                if extra:
                    yahoo_meta = provenance(
                        f"Yahoo Finance ^{symbol} (EOD 暂补)",
                        "eod_vendor",
                        None,
                        "CBOE 官方日线尚未发布时的 Yahoo 收盘暂补，官方发布后自动覆盖",
                        f"https://finance.yahoo.com/quote/%5E{symbol}/history/",
                    )
                    status = source_status(
                        "partial",
                        max(extra),
                        f"CBOE as_of {latest_cboe}; Yahoo fallback for {', '.join(sorted(extra))}",
                    )
                    return key, rows, meta, status, (extra, yahoo_meta)
            return key, rows, meta, source_status("ok", latest_cboe), None

        def yahoo(key, ticker):
            try:
                rows = yahoo_history(ticker, start, end)
                if not rows:
                    raise ValueError("empty daily close series")
            except Exception as exc:
                return key, {}, {}, source_status("unavailable", detail=str(exc)), None
            meta = provenance(f"Yahoo Finance {ticker}", "eod_vendor", None, "日线收盘（未后复权）",
                              f"https://finance.yahoo.com/quote/{ticker.replace('^', '%5E')}/history/")
            status = "fallback" if key in CBOE_SERIES else "ok"
            return key, rows, meta, source_status(status, max(rows)), None

        def squeeze():
            try:
                rows = squeeze_history(start, end)
            except Exception as exc:
                return "squeeze", {}, {}, source_status("unavailable", detail=str(exc)), None
            return "squeeze", rows, {}, source_status("ok", max(rows)), None

        with ThreadPoolExecutor(max_workers=8) as executor:
            tasks = [executor.submit(index, key, *spec) for key, spec in CBOE_SERIES.items()]
            tasks += [executor.submit(yahoo, key, ticker) for key, ticker in PRICE_TICKERS.items()]
            tasks.append(executor.submit(squeeze))
            results = [task.result() for task in tasks]
        series = {key: (rows, meta) for key, rows, meta, _, _ in results}
        # Compare against actual trading dates, not a weekend/holiday end date.
        anchors = set(series["squeeze"][0]) | (set(series["spx"][0]) & set(series["vix"][0]))
        report = {f"daily.{key}": status for key, _, _, status, _ in results}
        for key in CBOE_SERIES:
            if anchors and series[key][0] and max(series[key][0]) < max(anchors):
                report[f"daily.{key}"] = source_status(
                    "partial", max(series[key][0]), f"Missing close for {max(anchors)}")
        fallbacks = {key: fb for key, _, _, _, fb in results if fb}
        if fallbacks:
            series["_fallbacks"] = (fallbacks, {})
        return (
            series,
            report,
        )

    def put_call(self, dates, now):
        cache = self.storage.pcr_cache()
        today = now.astimezone(ET).date()

        def needs_fetch(day):
            entry = cache.get(day, {})
            if entry.get("values"):
                return False
            attempted = entry.get("checked_at")
            if not attempted:
                return True
            if entry.get("status") == "unavailable":
                cooldown = timedelta(minutes=1)
            else:
                cooldown = timedelta(days=1) if (today - date.fromisoformat(day)).days > 3 else timedelta(minutes=30)
            return now - datetime.fromisoformat(attempted) >= cooldown

        def fetch(day):
            try:
                payload = json.loads(fetch_text(CBOE_PCR.format(day)))
                values = {PCR_NAMES[row["name"]]: value for row in payload["ratios"]
                          if row["name"] in PCR_NAMES
                          and (value := number(row["value"])) is not None and value >= 0}
                if not PCR_REQUIRED <= values.keys():
                    raise ValueError("incomplete CBOE ratio rows")
                return day, {"values": values, "status": "ok"}
            except HTTPError as exc:
                return day, {"status": "not_published" if exc.code in {403, 404} else "unavailable",
                             "detail": f"HTTP {exc.code}"}
            except Exception as exc:
                return day, {"status": "unavailable", "detail": str(exc)}

        with ThreadPoolExecutor(max_workers=8) as executor:
            entries = dict(executor.map(fetch, (day for day in dates if needs_fetch(day))))
        for entry in entries.values():
            entry["checked_at"] = now.isoformat()
        self.storage.update_pcr_cache(entries)
        cache.update(entries)
        available = {day: cache[day]["values"] for day in dates if cache.get(day, {}).get("values")}
        failed = [day for day in dates if day not in available]
        status = source_status("partial" if failed else "ok", max(available, default=None),
                               f"{len(available)}/{len(dates)} dates" + (f"; missing: {', '.join(failed)}" if failed else ""))
        return available, {"daily.put_call": status}

    def squawk_gex(self, dates, now):
        cache = self.storage.squawk_cache()
        et_now = now.astimezone(ET)
        today_iso = et_now.date().isoformat()

        def needs_fetch(day):
            entry = cache.get(day, {})
            if entry.get("values"):
                return False
            if day == today_iso and (et_now.hour, et_now.minute) < (8, 20):
                return False
            attempted = entry.get("checked_at")
            if not attempted:
                return True
            st = entry.get("status")
            if st == "rate_limited":
                cooldown = timedelta(hours=3)
            elif st == "not_published":
                cooldown = timedelta(days=2) if (et_now.date() - date.fromisoformat(day)).days > 5 else timedelta(hours=1)
            else:
                cooldown = timedelta(minutes=45)
            return now - datetime.fromisoformat(attempted) >= cooldown

        pending = [day for day in sorted(set(dates)) if needs_fetch(day)]
        entries = {}
        api_budget = 6
        for day in pending:
            use_archive = day <= SQUAWK_ARCHIVE_END
            if not use_archive and api_budget <= 0:
                break
            url = SQUAWK_ARCHIVE.format(day) if use_archive else (
                SQUAWK_CURRENT if day == today_iso else SQUAWK_HISTORICAL.format(day)
            )
            if not use_archive:
                api_budget -= 1
            try:
                try:
                    payload = json.loads(fetch_text(url))
                except HTTPError as exc:
                    if use_archive and exc.code == 404 and api_budget > 0:
                        api_budget -= 1
                        payload = json.loads(fetch_text(SQUAWK_HISTORICAL.format(day)))
                    else:
                        raise
                parsed = parse_squawk_payload(payload, day)
                entries[day] = {"values": parsed, "status": "ok", "checked_at": now.isoformat()}
            except HTTPError as exc:
                st = ("rate_limited" if exc.code == 429
                      else "not_published" if exc.code in {403, 404}
                      else "unavailable")
                entries[day] = {"status": st, "detail": f"HTTP {exc.code}", "checked_at": now.isoformat()}
                if exc.code == 429:
                    break
            except Exception as exc:
                entries[day] = {"status": "unavailable", "detail": str(exc), "checked_at": now.isoformat()}

        self.storage.update_squawk_cache(entries)
        cache.update(entries)
        available = {day: cache[day]["values"] for day in dates if cache.get(day, {}).get("values")}
        failed = [day for day in dates if day not in available]
        status = source_status("partial" if failed else "ok", max(available, default=None),
                               f"{len(available)}/{len(dates)} dates" + (f"; missing: {', '.join(failed)}" if failed else ""))
        return available, {"daily.squawk_gex": status}

    def finra_darkpool(self, dates, now):
        cache = self.storage.finra_cache()
        et_now = now.astimezone(ET)
        today_iso = et_now.date().isoformat()

        def needs_fetch(day):
            entry = cache.get(day, {})
            if entry.get("tickers"):
                return False
            if day == today_iso and et_now.hour < 17:
                return False
            attempted = entry.get("checked_at")
            if not attempted:
                return True
            cooldown = (timedelta(days=2)
                        if entry.get("status") == "not_published" and (et_now.date() - date.fromisoformat(day)).days > 4
                        else timedelta(minutes=30))
            return now - datetime.fromisoformat(attempted) >= cooldown

        pending = [day for day in sorted(set(dates)) if needs_fetch(day)]

        def fetch(day):
            url = FINRA_REGSHO.format(day.replace("-", ""))
            try:
                tickers = parse_finra_regsho(fetch_text(url), day)
                return day, {"tickers": tickers, "status": "ok", "checked_at": now.isoformat()}
            except HTTPError as exc:
                st = "not_published" if exc.code in {403, 404} else "unavailable"
                return day, {"status": st, "detail": f"HTTP {exc.code}", "checked_at": now.isoformat()}
            except Exception as exc:
                return day, {"status": "unavailable", "detail": str(exc), "checked_at": now.isoformat()}

        if pending:
            with ThreadPoolExecutor(max_workers=8) as executor:
                entries = dict(executor.map(fetch, pending))
            self.storage.update_finra_cache(entries)
            cache.update(entries)
        available = {day: cache[day]["tickers"] for day in dates if cache.get(day, {}).get("tickers")}
        failed = [day for day in dates if day not in available]
        status = source_status("partial" if failed else "ok", max(available, default=None),
                               f"{len(available)}/{len(dates)} dates" + (f"; missing: {', '.join(failed)}" if failed else ""))
        return available, {"daily.finra_darkpool": status}

    def quotes(self):
        def fetch(key, ticker):
            try:
                quote = yahoo_quote(ticker)
                return key, quote, source_status("ok", quote["as_of"])
            except Exception as exc:
                return key, None, source_status("unavailable", detail=str(exc))

        with ThreadPoolExecutor(max_workers=8) as executor:
            tasks = [executor.submit(fetch, key, ticker) for key, ticker in LIVE_TICKERS.items()]
            results = [task.result() for task in tasks]
        return (
            {key: quote for key, quote, _ in results if quote},
            {f"quote.{key}": status for key, _, status in results},
        )

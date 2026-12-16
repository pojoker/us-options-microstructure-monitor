"""Adapters for the public feeds. Each adapter retains the date of observation."""
import csv
import io
import json
import logging
import math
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
CBOE_SERIES = {
    "vix": ("VIX", "CLOSE"), "vvix": ("VVIX", "VVIX"),
    "vix3m": ("VIX3M", "CLOSE"), "vix9d": ("VIX9D", "CLOSE"),
    "skew": ("SKEW", "SKEW"), "dspx": ("DSPX", "DSPX"),
    "vixeq": ("VIXEQ", "VIXEQ"),
}
PRICE_TICKERS = {"nvda": "NVDA", "spx": "^GSPC"}
LIVE_TICKERS = {key: "^" + value[0] for key, value in CBOE_SERIES.items() if key != "skew"} | PRICE_TICKERS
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
    rows = {}
    for row in csv.DictReader(io.StringIO(fetch_text(SQUEEZE_CSV))):
        day = date.fromisoformat(row["date"]).isoformat()
        if start <= day <= end:
            rows[day] = {key: number(row[key]) for key in ("gex", "dix", "price")}
    if not rows:
        raise ValueError("empty SqueezeMetrics series in requested range")
    return rows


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
            return key, rows, meta, source_status("ok", max(rows))

        def yahoo(key, ticker):
            try:
                rows = yahoo_history(ticker, start, end)
                if not rows:
                    raise ValueError("empty daily close series")
            except Exception as exc:
                return key, {}, {}, source_status("unavailable", detail=str(exc))
            meta = provenance(f"Yahoo Finance {ticker}", "eod_vendor", None, "日线收盘（未后复权）",
                              f"https://finance.yahoo.com/quote/{ticker.replace('^', '%5E')}/history/")
            status = "fallback" if key in CBOE_SERIES else "ok"
            return key, rows, meta, source_status(status, max(rows))

        def squeeze():
            try:
                rows = squeeze_history(start, end)
            except Exception as exc:
                return "squeeze", {}, {}, source_status("unavailable", detail=str(exc))
            return "squeeze", rows, {}, source_status("ok", max(rows))

        with ThreadPoolExecutor(max_workers=8) as executor:
            tasks = [executor.submit(index, key, *spec) for key, spec in CBOE_SERIES.items()]
            tasks += [executor.submit(yahoo, key, ticker) for key, ticker in PRICE_TICKERS.items()]
            tasks.append(executor.submit(squeeze))
            results = [task.result() for task in tasks]
        return (
            {key: (rows, meta) for key, rows, meta, _ in results},
            {f"daily.{key}": status for key, _, _, status in results},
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

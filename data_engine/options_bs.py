"""Black–Scholes exposure over a documented sample of Yahoo SPX expirations."""
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import yfinance as yf

from .scoring import clamp
from .sources import number

ET = ZoneInfo("America/New_York")
RATE = .045
MIN_T = 1 / 252 / 6.5
GEX_SCALE = 10.0
NOTE = ("Yahoo ^SPX 代表性期限；Call 正 Gamma、Put 负 Gamma。"
        "以 OI 加权，OI 缺失时用成交量替代；Net Delta 使用成交量和理论 Delta，"
        "成交方向未知；GEX 为每 1% Gamma 的 10 倍线性换算。")


def greeks(spot, strike, volatility, years, is_put=False):
    years = max(years, MIN_T)
    width = volatility * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RATE + .5 * volatility ** 2) * years) / width
    gamma = math.exp(-.5 * d1 ** 2) / (math.sqrt(2 * math.pi) * spot * width)
    delta = .5 * (1 + math.erf(d1 / math.sqrt(2))) - int(is_put)
    return gamma, delta


def select_expirations(expirations, trading_day):
    # Keep the first four listed dates, then sample the remaining tenor range.
    horizon = sorted({key for key in expirations if 0 <= (date.fromisoformat(key) - trading_day).days <= 45})
    if len(horizon) <= 8:
        return horizon
    selected = set(horizon[:4])
    for dte in (14, 21, 35, 45):
        remaining = [key for key in horizon if key not in selected]
        selected.add(min(remaining, key=lambda key: abs((date.fromisoformat(key) - trading_day).days - dte)))
    return sorted(selected)


def aggregate_chains(spot, chains, expirations, now):
    gex = delta_flow = gross_delta = call_volume = put_volume = 0.0
    valid = traded = volume_fallback = 0
    used = []
    failed = {}
    for expiry, chain, error in chains:
        if error:
            failed[expiry] = error
            continue
        expiry_at = datetime.combine(date.fromisoformat(expiry), time(16), ET)
        years = (expiry_at - now).total_seconds() / (365 * 86400)
        before = valid
        for is_put, contracts in ((False, chain.calls), (True, chain.puts)):
            for contract in contracts.itertuples(index=False):
                strike = number(contract.strike)
                open_interest = max(0, number(contract.openInterest) or 0)
                volume = max(0, number(contract.volume) or 0)
                iv = number(contract.impliedVolatility)
                if not strike or strike <= 0 or not iv or iv <= .01 or not (open_interest or volume):
                    continue
                gamma, delta = greeks(spot, strike, iv, years, is_put)
                gex += (-1 if is_put else 1) * gamma * (open_interest or volume) * 100 * spot ** 2 * .01
                flow = delta * volume * 100 * spot
                gross_delta += abs(flow)
                delta_flow += flow
                if is_put:
                    put_volume += volume
                else:
                    call_volume += volume
                traded += bool(volume)
                valid += 1
                volume_fallback += not open_interest
        if valid > before:
            used.append(expiry)
        else:
            failed[expiry] = "no eligible contracts"

    if not valid:
        raise ValueError("no eligible ^SPX contracts: " + str(failed))
    gamma_b = gex / 1e9
    return {
        "bs_dealer_gamma_b": round(gamma_b, 4),
        "bs_notional_gex_b": round(gamma_b * GEX_SCALE, 3),
        "bs_net_delta_index": round(clamp(150 * delta_flow / gross_delta, -150, 150), 2) if gross_delta else None,
        "bs_net_delta_flow_m": round(delta_flow / 1e6, 3),
        "bs_gross_delta_flow_m": round(gross_delta / 1e6, 3),
        "live_spx_pcr": round(put_volume / call_volume, 4) if call_volume else None,
        "contracts": valid, "traded_contracts": traded, "volume_fallback_contracts": volume_fallback,
        "call_volume": int(call_volume), "put_volume": int(put_volume), "spot": spot,
        "requested_expirations": expirations, "used_expirations": used, "failed_expirations": failed,
        "as_of": now.astimezone(UTC).isoformat(), "note": NOTE,
    }


def fetch_chain(spot, now):
    ticker = yf.Ticker("^SPX")
    expirations = select_expirations(ticker.options, now.astimezone(ET).date())
    if not expirations:
        raise ValueError("Yahoo ^SPX returned no eligible expiration dates")

    def get(expiry):
        try:
            option = ticker.option_chain(expiry)
            if option.calls is None or option.puts is None:
                raise ValueError("empty Yahoo option chain")
            return expiry, option, None
        except Exception as exc:
            return expiry, None, str(exc)

    with ThreadPoolExecutor(max_workers=4) as executor:
        chains = list(executor.map(get, expirations))
    return aggregate_chains(spot, chains, expirations, now)

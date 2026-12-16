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
NOTE = ("Yahoo ^SPX 代表性期限盘中期权链诊断（仅作辅助透视，不覆盖主评分与日线历史）；"
        "仅计入 OI > 0 的有效未平仓合约，按到期日拆分为当日 0DTE、近端交割与远端期限。")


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
    valid = traded = oi_contracts = volume_only = 0
    used = []
    failed = {}
    by_expiry = {}
    today_et = now.astimezone(ET).date()
    for expiry, chain, error in chains:
        if error:
            failed[expiry] = error
            continue
        exp_date = date.fromisoformat(expiry)
        expiry_at = datetime.combine(exp_date, time(16), ET)
        years = (expiry_at - now).total_seconds() / (365 * 86400)
        before = valid
        exp_gex = 0.0
        for is_put, contracts in ((False, chain.calls), (True, chain.puts)):
            for contract in contracts.itertuples(index=False):
                strike = number(contract.strike)
                open_interest = max(0, number(contract.openInterest) or 0)
                volume = max(0, number(contract.volume) or 0)
                iv = number(contract.impliedVolatility)
                if not strike or strike <= 0 or not iv or iv <= .01 or not (open_interest or volume):
                    continue
                gamma, delta = greeks(spot, strike, iv, years, is_put)
                if open_interest > 0:
                    contrib = (-1 if is_put else 1) * gamma * open_interest * 100 * spot ** 2 * .01
                    gex += contrib
                    exp_gex += contrib
                    oi_contracts += 1
                else:
                    volume_only += 1
                flow = delta * volume * 100 * spot
                gross_delta += abs(flow)
                delta_flow += flow
                if is_put:
                    put_volume += volume
                else:
                    call_volume += volume
                traded += bool(volume)
                valid += 1
        if valid > before:
            used.append(expiry)
            by_expiry[expiry] = round(exp_gex / 1e9, 3)
        else:
            failed[expiry] = "no eligible contracts"

    if not valid:
        raise ValueError("no eligible ^SPX contracts: " + str(failed))
    gamma_b = gex / 1e9
    dte0_b = sum(val for exp, val in by_expiry.items() if (date.fromisoformat(exp) - today_et).days == 0)
    near_b = sum(val for exp, val in by_expiry.items() if 1 <= (date.fromisoformat(exp) - today_et).days <= 7)
    far_b = sum(val for exp, val in by_expiry.items() if (date.fromisoformat(exp) - today_et).days > 7)
    return {
        "bs_dealer_gamma_b": round(gamma_b, 4),
        "bs_notional_gex_b": round(gamma_b * GEX_SCALE, 3),
        "bs_0dte_gex_b": round(dte0_b, 3),
        "bs_near_7d_gex_b": round(near_b, 3),
        "bs_far_gex_b": round(far_b, 3),
        "bs_by_expiry_gex_b": by_expiry,
        "bs_net_delta_index": round(clamp(150 * delta_flow / gross_delta, -150, 150), 2) if gross_delta else None,
        "bs_net_delta_flow_m": round(delta_flow / 1e6, 3),
        "bs_gross_delta_flow_m": round(gross_delta / 1e6, 3),
        "live_spx_pcr": round(put_volume / call_volume, 4) if call_volume else None,
        "contracts": valid, "oi_contracts": oi_contracts, "traded_contracts": traded,
        "volume_fallback_contracts": volume_only,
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

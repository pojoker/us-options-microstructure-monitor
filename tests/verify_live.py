"""Run against a warmed local server with real public data."""
import argparse
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

from data_engine.scoring import INDICATORS


def load(url, endpoint):
    with urlopen(urljoin(url, endpoint), timeout=10) as response:
        assert response.status == 200
        assert response.headers.get_content_type() == "application/json"
        return json.load(response)


def verify(url, data_dir):
    health = load(url, "/api/health")
    payload = load(url, "/api/dashboard")
    assert health["status"] == "ok"
    assert health["cache_timestamps"]["history"] and health["cache_timestamps"]["quotes"], health
    if not health["cache_timestamps"]["chain"]:
        assert health["sources"]["options.^SPX"]["status"] == "awaiting_session", health
    assert health["cache_ttl_seconds"]["quotes"] == 60
    assert health["cache_ttl_seconds"]["chain"] == 300
    live, rows = payload["live"], payload["history"]
    assert set(payload) == {"live", "history", "overrides"}
    assert len(rows) >= 35 and len(rows) <= health["history"]["count"]
    dates = [row["date"] for row in rows]
    assert dates == sorted(set(dates))
    assert health["history"]["end"] == dates[-1]
    assert all(datetime.fromisoformat(day).weekday() < 5 for day in dates)
    keys = set(INDICATORS)
    assert set(live["values"]) == keys and set(live["provenance"]) == keys
    assert all(math.isfinite(v) for v in live["values"].values()), live["values"]
    for meta in live["provenance"].values():
        assert all(meta.get(key) is not None for key in ("source", "cadence", "as_of", "note"))
    times = [datetime.fromisoformat(live[f"as_of_{zone}"]) for zone in ("utc", "et", "local")]
    assert all(ts.tzinfo and ts == times[0] for ts in times)
    required_aux = {"spx", "dix", "vix9d", "vix3m", "vixeq"}
    assert required_aux | {"live_spx_pcr", "bs_raw"} <= live["aux"].keys()

    records = [json.loads(line) for line in (data_dir / "history.jsonl").read_text().splitlines()]
    assert len(records) == health["history"]["count"]
    complete = 0
    for row in records:
        assert set(row["values"]) == keys
        assert required_aux <= row["aux"].keys()
        assert json.loads((data_dir / "snapshots" / f'{row["date"]}.json').read_text()) == row
        if all(value is not None and math.isfinite(value) for value in row["values"].values()):
            assert 0 <= row["stress_score"] <= 100 and 1 <= row["regime"]["stage"] <= 4
            complete += 1
    assert complete >= 35 and complete == health["history"]["complete_days"]
    chain = live["aux"]["bs_raw"]
    if chain:
        assert 0 < len(chain["used_expirations"]) <= 8
        assert chain["contracts"] > 0 and chain["live_spx_pcr"] == live["aux"]["live_spx_pcr"]
        assert chain["bs_net_delta_index"] is None or -150 <= chain["bs_net_delta_index"] <= 150
        snapshot = json.loads((data_dir / "snapshots" / f'{live["trading_date"]}.json').read_text())
        assert snapshot["aux"]["bs_raw"]["as_of"] == chain["as_of"]

    result = {
        "health": health["history"],
        "as_of_et": live["as_of_et"],
        "as_of_local": live["as_of_local"],
        "trading_date": live["trading_date"],
        "live_cadences": Counter(meta["cadence"] for meta in live["provenance"].values()),
        "latest_eod": {"date": dates[-1], "spx": rows[-1]["aux"]["spx"],
                       "dealer_gamma_b": rows[-1]["values"]["dealerGamma"]},
        "live_vix": live["values"]["vix"],
        "live_spx": live["aux"]["spx"],
        "stress_score": live["stress_score"],
        "regime": live["regime"],
        "live_pcr": live["aux"]["live_spx_pcr"],
        "chain": {key: chain[key] for key in (
            "contracts", "used_expirations", "as_of", "bs_dealer_gamma_b", "bs_notional_gex_b",
            "bs_net_delta_index", "bs_net_delta_flow_m",
        )} if chain else None,
        "warnings": live["warnings"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8788")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    verify(args.url, args.data_dir)

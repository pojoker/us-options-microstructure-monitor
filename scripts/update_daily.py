#!/Users/jowang/miniconda3/bin/python3
"""Fetch public daily history. Run without arguments for the latest sessions."""
import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_engine.service import DashboardService, daily_complete
from data_engine.sources import ET
from data_engine.storage import Storage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill-days", type=int, metavar="SESSIONS")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--scheduled", action="store_true", help="Only run after the US close")
    args = parser.parse_args()
    if args.backfill_days is not None and args.backfill_days < 1:
        parser.error("--backfill-days must be positive")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    service = DashboardService(Storage(args.data_dir))
    now_et = service.clock().astimezone(ET)
    if args.scheduled and (now_et.weekday() >= 5 or now_et.hour < 16):
        return 0
    if args.scheduled:
        existing = service.storage.snapshot(now_et.date().isoformat())
        if daily_complete(existing) and existing["aux"].get("bs_raw"):
            return 0
    if args.backfill_days is None:
        service.refresh_quotes()
        service.refresh_chain()
    service.sync_history(days=args.backfill_days or 8, scheduled=args.scheduled)
    health = service.health()
    print(json.dumps(health, ensure_ascii=False, indent=2))
    if args.backfill_days is not None and health["history"]["complete_days"] < min(args.backfill_days, 35):
        return 1
    return int(not health["history"]["count"])


if __name__ == "__main__":
    sys.exit(main())

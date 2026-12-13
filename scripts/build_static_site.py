#!/Users/jowang/miniconda3/bin/python3
"""Build static Firebase Hosting bundle under public/ with fresh live + historical JSON."""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_engine.service import DashboardService
from data_engine.storage import Storage

WEB_DIR = ROOT / "web"
STATIC_FILES = [
    "app.js",
    "monitor.js",
    "styles.css",
    "vendor/chart.umd.min.js",
    "vendor/inter.woff2",
    "vendor/noto-sans-sc.woff2",
]


def build_static_site(data_dir: Path, out_dir: Path, sync_days: int = 8, include_chain: bool = True) -> dict:
    service = DashboardService(Storage(data_dir))
    service.refresh_quotes()
    if include_chain:
        service.refresh_chain()
    service.sync_history(days=sync_days, scheduled=False)

    payload = service.dashboard()
    health = service.health()

    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "data").mkdir(parents=True, exist_ok=True)
    (out_dir / "vendor").mkdir(parents=True, exist_ok=True)

    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    if 'data-static-api=' not in index_html:
        index_html = index_html.replace(
            '<html lang="zh-CN">',
            '<html lang="zh-CN" data-static-api="./data/dashboard.json">',
            1,
        )
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    for rel in STATIC_FILES:
        src = WEB_DIR / rel
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    (out_dir / "data" / "dashboard.json").write_text(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf-8",
    )
    (out_dir / "data" / "health.json").write_text(
        json.dumps(health, ensure_ascii=False, allow_nan=False, indent=2),
        encoding="utf-8",
    )
    return health


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "public")
    parser.add_argument("--sync-days", type=int, default=8)
    parser.add_argument("--skip-chain", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    health = build_static_site(
        data_dir=args.data_dir,
        out_dir=args.out_dir,
        sync_days=args.sync_days,
        include_chain=not args.skip_chain,
    )
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return int(not health["history"]["count"])


if __name__ == "__main__":
    raise SystemExit(main())

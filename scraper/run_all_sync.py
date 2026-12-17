"""
run_all_sync.py - Unified 3-way sync runner (OMSGuru + Amazon SC + Flipkart).
Intended for Windows Task Scheduler / cron-job / local background runs every 5 minutes:
  - 9:00 AM - 1:00 AM IST: runs every invocation (5-minute cadence).
  - 1:00 AM - 9:00 AM IST (with --respect-schedule): runs only at :00 of even hours (1, 3, 5, 7 AM).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SCRAPER_DIR = Path(__file__).resolve().parent


def should_run_now(respect_schedule: bool) -> tuple[bool, int]:
    now = datetime.now(IST)
    if 1 <= now.hour < 9:
        if respect_schedule and not (now.hour in {1, 3, 5, 7} and now.minute < 10):
            return False, 7
        return True, 7
    return True, 1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--respect-schedule", action="store_true")
    args = parser.parse_args()

    ok, days = should_run_now(args.respect_schedule)
    if not ok:
        print(f"[{datetime.now(IST):%H:%M IST}] Nighttime off-cycle; skipping.")
        return

    py = sys.executable
    steps = [
        ("OMSGuru", [py, str(SCRAPER_DIR / "sync_oms.py"), "--days", str(days)]),
        ("Amazon SC", [py, str(SCRAPER_DIR / "sync_amazon_sc.py"), "--days", "3", "--max-orders", "500"]),
        ("Flipkart", [py, str(SCRAPER_DIR / "sync_flipkart.py")]),
    ]
    for label, cmd in steps:
        print(f"\n=== Running {label} ===")
        proc = subprocess.run(cmd, cwd=str(SCRAPER_DIR.parent))
        if proc.returncode != 0:
            print(f"[WARN] {label} exited with code {proc.returncode}")


if __name__ == "__main__":
    main()

"""Official Amazon Ads API entrypoint (replaces legacy Playwright browser bot).

Delegates to `scraper/ads_bot_api.py` with:
  --mode auto --profile both --ad-types all --max-daily-budget 5000

Safety:
  - DRY-RUN by default locally. Pass --apply explicitly for live PUT updates.
  - Reads ADS_* credentials from process environment variables first, with an
    optional --env-file fallback for local manual testing.
  - Never reads, prints, or logs secrets.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import ads_bot_api


DEFAULT_MAX_DAILY_BUDGET = "5000"


def build_delegated_args(argv: Optional[List[str]] = None) -> List[str]:
    """Translate legacy ads_budget_bot CLI flags to ads_bot_api CLI flags."""
    parser = argparse.ArgumentParser(
        description="Amazon Ads Budget Manager entrypoint (delegates to official Ads API engine)."
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "boost", "reset", "portfolio"),
        default="auto",
        help="auto (default), boost, reset, or portfolio (+INR 300 OOB check).",
    )
    parser.add_argument(
        "--profile",
        choices=("both", "seller", "vendor"),
        default="both",
        help="Target profile(s): both (default), seller, or vendor.",
    )
    parser.add_argument(
        "--ad-types",
        default="all",
        help="all (default) or comma-separated subset: sp,sb,sd,portfolios",
    )
    parser.add_argument(
        "--max-daily-budget",
        default=DEFAULT_MAX_DAILY_BUDGET,
        help=f"Hard daily budget ceiling in INR (default: {DEFAULT_MAX_DAILY_BUDGET}).",
    )
    parser.add_argument(
        "--reset-amount",
        default=None,
        help="Legacy alias setting both seller and vendor reset budgets in INR.",
    )
    parser.add_argument(
        "--seller-reset-budget",
        default=None,
        help="Midnight reset budget in INR for Seller profile (default: 100.00).",
    )
    parser.add_argument(
        "--vendor-reset-budget",
        default=None,
        help="Midnight reset budget in INR for Vendor profile (default: 100.00).",
    )
    parser.add_argument("--env-file", default="", help="Optional local .env fallback path.")
    parser.add_argument("--force-reset", action="store_true", help="Allow reset outside 00:00-00:45 IST.")
    parser.add_argument("--ignore-cooldown", action="store_true", help="Bypass 25-min per-profile cooldown.")
    parser.add_argument("--dry-run", action="store_true", help="Force dry-run (already the default).")
    parser.add_argument("--apply", action="store_true", help="Explicitly execute live PUT mutations.")
    parser.add_argument("--record-log", action="store_true", help="Also log dry-run summary to Supabase.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    # Accepted for backwards compatibility with legacy callers; ignored by API engine.
    parser.add_argument("--with-portfolio-if-due", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--boost-pct", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--portfolio-inc", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--headed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--session-file", default=None, help=argparse.SUPPRESS)

    args = parser.parse_args(argv)

    mode = args.mode
    ad_types = args.ad_types
    if mode == "portfolio":
        mode = "boost"
        ad_types = "portfolios"

    api_args: List[str] = [
        "--mode", mode,
        "--profile", args.profile,
        "--ad-types", ad_types,
        "--max-daily-budget", str(args.max_daily_budget),
    ]

    seller_reset = args.seller_reset_budget or args.reset_amount
    vendor_reset = args.vendor_reset_budget or args.reset_amount
    if seller_reset is not None:
        api_args.extend(["--seller-reset-budget", str(seller_reset)])
    if vendor_reset is not None:
        api_args.extend(["--vendor-reset-budget", str(vendor_reset)])
    if args.env_file:
        api_args.extend(["--env-file", args.env_file])
    if args.force_reset:
        api_args.append("--force-reset")
    if args.ignore_cooldown:
        api_args.append("--ignore-cooldown")
    if args.record_log:
        api_args.append("--record-log")
    if args.json:
        api_args.append("--json")
    # Strict dry-run default: pass --apply only when explicitly requested and not --dry-run.
    if args.apply and not args.dry_run:
        api_args.append("--apply")

    return api_args


def main(argv: Optional[List[str]] = None) -> int:
    return ads_bot_api.main(build_delegated_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())

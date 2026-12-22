"""
portal_canary.py - Lightweight 07:30 AM IST dry-run canary for portal sessions & storage health.

Checks (read-only, zero browser mutations):
  1. Required session slim JSON files exist in Supabase `bot-sessions/` and are reasonably fresh.
  2. `TO_PRINT` root on Google Drive is reachable and writable-directory-present.
  3. Sends a single deduped `ntfy` card ONLY when a warning/failure is detected (or when --notify-ok is passed).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import BUCKET_NAME, _get_supabase_client
from print_queue import DAILY_SLIPS_ROOT

IST = timezone(timedelta(hours=5, minutes=30))

REQUIRED_SESSIONS = (
    ("oms_session_slim.json", 36),
    ("sellerflex_session_slim.json", 36),
    ("flipkart_session_slim.json", 72),
    ("amazon_ads_sc_session_slim.json", 72),
)


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None


def run_portal_canary(*, notify: bool = True, notify_ok: bool = False) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    issues: list[str] = []
    checked: dict[str, Any] = {}

    if not (DAILY_SLIPS_ROOT.exists() and DAILY_SLIPS_ROOT.is_dir()):
        issues.append(f"Drive root unreachable: {DAILY_SLIPS_ROOT}")
    checked["drive_root_ok"] = DAILY_SLIPS_ROOT.exists() and DAILY_SLIPS_ROOT.is_dir()

    client = _get_supabase_client()
    if client is None:
        issues.append("Supabase client unavailable (check .env)")
    else:
        try:
            objects = client.storage.from_(BUCKET_NAME).list() or []
            by_name = {str(o.get("name") or ""): o for o in objects if isinstance(o, dict)}
        except Exception as exc:
            by_name = {}
            issues.append(f"Storage list failed: {exc}")

        for fname, max_age_hours in REQUIRED_SESSIONS:
            obj = by_name.get(fname)
            if not obj:
                issues.append(f"Missing session: {fname}")
                checked[fname] = "missing"
                continue
            updated = _parse_iso(str(obj.get("updated_at") or obj.get("created_at") or ""))
            if updated is None:
                checked[fname] = "present"
                continue
            age_h = round((now - updated).total_seconds() / 3600.0, 1)
            checked[fname] = f"{age_h}h"
            if age_h > max_age_hours:
                issues.append(f"Stale session: {fname} ({age_h}h > {max_age_hours}h)")

    result = {
        "ok": len(issues) == 0,
        "checked_at_ist": datetime.now(IST).isoformat(timespec="seconds"),
        "issues": issues,
        "checked": checked,
    }

    if notify and (issues or notify_ok):
        try:
            from notify_ntfy import send_ntfy_card
            if issues:
                send_ntfy_card(
                    title="07:30 Portal Canary Warnings",
                    subtitle="; ".join(issues)[:240],
                    status="warning",
                    level="alert",
                    priority="high",
                    dedupe_key=f"canary|{datetime.now(IST).strftime('%Y-%m-%d')}",
                    dedupe_sec=3600,
                )
            else:
                send_ntfy_card(
                    title="07:30 Portal Canary OK",
                    subtitle="All required sessions and Drive root are reachable.",
                    status="success",
                    level="ops",
                    priority="default",
                    dedupe_key=f"canary_ok|{datetime.now(IST).strftime('%Y-%m-%d')}",
                    dedupe_sec=3600,
                )
        except Exception as exc:
            print(f"[portal_canary] ntfy skipped ({exc})", flush=True)

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Dry-run portal session & Drive canary check.")
    parser.add_argument("--no-notify", action="store_true", help="Do not send ntfy alerts.")
    parser.add_argument("--notify-ok", action="store_true", help="Also notify when healthy.")
    args = parser.parse_args()
    res = run_portal_canary(notify=not args.no_notify, notify_ok=args.notify_ok)
    print(json.dumps(res, indent=2), flush=True)
    raise SystemExit(0 if res["ok"] else 2)


if __name__ == "__main__":
    main()

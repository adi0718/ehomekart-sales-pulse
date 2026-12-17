"""
migrate_schedules_to_ops.py - Idempotently copy time_slots & date_filter from
`bot-sessions/order_schedules.json` into `public.ops_schedule`, explicitly forcing
`enabled = False` so all channels remain paused until toggled on in the UI.

Usage:
  python scraper/migrate_schedules_to_ops.py
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import load_office_env, read_order_config
from ops_journal import _get_client


def migrate() -> int:
    load_office_env(ROOT_DIR / ".env")
    client = _get_client()
    if client is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 2

    cfg = read_order_config()
    channels = cfg.get("channels") or {}
    now_iso = datetime.now(timezone.utc).isoformat()
    updated_by = str(cfg.get("updated_by") or "migrate_schedules_to_ops").strip()

    rows: list[dict[str, Any]] = []
    for ch_key in ("flex", "df", "fc", "flipkart"):
        ch = channels.get(ch_key) or {}
        times = sorted({str(t).strip() for t in (ch.get("times") or []) if str(t).strip()})
        dates = ch.get("dates") if isinstance(ch.get("dates"), dict) else {}
        date_filter = {
            "today": bool(dates.get("today", True)),
            "tomorrow": bool(dates.get("tomorrow", ch_key != "flex")),
            "future": bool(dates.get("future", False)),
            "future_date": str(dates.get("future_date") or "").strip(),
        }
        rows.append(
            {
                "channel": ch_key,
                "enabled": False,  # Always preserve paused state during migration
                "time_slots": times,
                "date_filter": date_filter,
                "updated_by": updated_by,
                "updated_at": now_iso,
            }
        )

    client.table("ops_schedule").upsert(rows, on_conflict="channel").execute()
    print(f"Migrated {len(rows)} channel schedules into public.ops_schedule (all enabled=False):")
    for r in rows:
        print(f"  - {r['channel']}: enabled={r['enabled']}, times={r['time_slots']}, dates={r['date_filter']}")
    return 0


if __name__ == "__main__":
    sys.exit(migrate())

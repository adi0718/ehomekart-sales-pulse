"""
sla_monitor.py - Exact CPT/SLA tracker, Urgent (<10m / <15m) ntfy alarms, and All-Orders CPT feed.

Stores a lightweight JSON snapshot in Supabase Storage (`bot-sessions/all_orders_cpt.json`)
so the portal's "All Orders (CPT)" tab and "Urgent SLA" banner update cleanly with zero
schema migrations.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import BUCKET_NAME, _get_supabase_client
from notify_ntfy import send_ntfy_card

IST = timezone(timedelta(hours=5, minutes=30))
CPT_FEED_OBJECT = "all_orders_cpt.json"
PRINT_SCHED_OBJECT = "print_schedule.json"


def _now_ist() -> datetime:
    return datetime.now(IST)


def _norm_channel(name: str) -> str:
    low = (name or "").lower()
    if "flex" in low:
        return "FLEX"
    if "direct" in low or re.search(r"\bdf\b", low):
        return "DF"
    if "firstcry" in low or re.search(r"\bfc\b", low):
        return "FC"
    if "flipkart" in low or re.search(r"\bfk\b", low):
        return "FK"
    return "OTHER"


def parse_cpt_datetime(text: str) -> datetime | None:
    """Parse timestamps like 'December 22, 2026 02:00:00 PM' or ISO strings into IST datetime."""
    raw = (text or "").strip()
    if not raw:
        return None
    # Remove trailing "in 41 minutes" / relative notes
    cleaned = re.split(r"\s+in\s+\d+", raw, maxsplit=1)[0].strip()
    for fmt in (
        "%B %d, %Y %I:%M:%S %p",
        "%B %d, %Y %I:%M %p",
        "%b %d, %Y %I:%M:%S %p",
        "%b %d, %Y %I:%M %p",
        "%d/%b/%Y %I:%M %p",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    ):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=IST)
        except Exception:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(IST)
    except Exception:
        return None


def sync_all_orders_cpt_feed(*, fire_alarms: bool = True) -> dict[str, Any]:
    """Build active-orders CPT feed from Supabase `oms_orders` and fire <15m / <10m ntfy alarms."""
    sb = _get_supabase_client()
    if sb is None:
        return {"ok": False, "reason": "no_supabase_client", "orders": []}

    now = _now_ist()
    since_iso = (now - timedelta(days=3)).astimezone(timezone.utc).isoformat()
    try:
        res = (
            sb.table("oms_orders")
            .select(
                "channel_order_id,channel_sub_order_id,channel_name,listing_sku_code,product_sku_code,"
                "channel_sku_raw,qty,order_status,order_date,sla_date,total,invoice_number,shipment_tracker"
            )
            .gte("order_date", since_iso)
            .order("order_date", desc=True)
            .limit(400)
            .execute()
        )
        rows = res.data or []
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:200], "orders": []}

    # Build real live platform_status map from AMZSC_/FKSC_ rows
    portal_status_by_oid: dict[str, str] = {}
    for r in rows:
        sub_id = str(r.get("channel_sub_order_id") or "")
        oid_k = str(r.get("channel_order_id") or "").strip()
        if oid_k and (sub_id.startswith("AMZSC_") or sub_id.startswith("FKSC_")):
            prefix = "SC" if sub_id.startswith("AMZSC_") else "FK"
            portal_status_by_oid[oid_k] = f"{prefix}: {str(r.get('order_status') or 'Pending').strip()}"

    # Build real picklist/batch map from recent ops_runs progress_json (order_ids -> batch_id)
    picklist_by_oid: dict[str, str] = {}
    try:
        pr_res = (
            sb.table("ops_runs")
            .select("progress_json")
            .in_("job_type", ["pick", "process"])
            .order("id", desc=True)
            .limit(40)
            .execute()
        )
        for pr in pr_res.data or []:
            pj = pr.get("progress_json") if isinstance(pr.get("progress_json"), dict) else {}
            bid = str(pj.get("batch_id") or pj.get("picklist_id") or "").strip()
            if not bid:
                continue
            for oid_val in pj.get("order_ids") or []:
                ok_oid = str(oid_val or "").strip()
                if ok_oid and ok_oid not in picklist_by_oid:
                    picklist_by_oid[ok_oid] = bid
    except Exception:
        pass

    items: list[dict[str, Any]] = []
    urgent_10m: list[dict[str, Any]] = []
    warn_15m: list[dict[str, Any]] = []

    done_tokens = (
        "ship", "deliver", "cancel", "rto", "return", "complete", "dispatch",
        "transit", "manifest", "handover", "ready to ship", "rts", "packed", "picked",
    )
    for r in rows:
        status = str(r.get("order_status") or "").strip()
        if any(t in status.lower() for t in done_tokens):
            continue
        ch = _norm_channel(str(r.get("channel_name") or ""))
        oid = str(r.get("channel_order_id") or r.get("channel_sub_order_id") or "").strip()
        if not oid:
            continue
        odt = parse_cpt_datetime(str(r.get("order_date") or ""))
        sla_dt = parse_cpt_datetime(str(r.get("sla_date") or ""))
        # Prefer explicit `sla_date` from OMSGuru/platform when present; otherwise use CPT heuristic.
        cpt_at = sla_dt
        mins_left: int | None = None
        if cpt_at is None and odt is not None:
            if ch == "FLEX" and odt.date() == now.date():
                # Round up next standard CPT cutoff (14:00, 15:00, 16:00, 16:30)
                for hh, mm in ((14, 0), (15, 0), (16, 0), (16, 30)):
                    cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    if cand >= odt:
                        cpt_at = cand
                        break
            elif ch in ("DF", "FC", "FK") and odt.date() == now.date():
                cpt_at = now.replace(hour=17, minute=0, second=0, microsecond=0)
        if cpt_at is not None:
            mins_left = int((cpt_at - now).total_seconds() // 60)

        is_actionable = status.lower() in ("new", "pending", "upcoming", "unprocessed", "")
        sub_id = str(r.get("channel_sub_order_id") or "")
        is_portal_row = sub_id.startswith("AMZSC_") or sub_id.startswith("FKSC_")
        plat_status = portal_status_by_oid.get(oid) or (
            ("SC: " if sub_id.startswith("AMZSC_") else "FK: ") + (status or "Pending")
            if is_portal_row
            else "OMS only"
        )
        item = {
            "order_id": oid,
            "sub_order_id": sub_id,
            "channel": ch,
            "channel_name": str(r.get("channel_name") or ""),
            "sku": str(r.get("product_sku_code") or r.get("listing_sku_code") or r.get("channel_sku_raw") or ""),
            "qty": int(r.get("qty") or 1),
            "oms_status": "Not in OMS" if is_portal_row else (status or "New"),
            "platform_status": plat_status,
            "picklist_id": picklist_by_oid.get(oid, ""),
            "invoice_number": str(r.get("invoice_number") or ""),
            "order_date": odt.isoformat() if odt else "",
            "cpt_at": cpt_at.isoformat() if cpt_at else "",
            "mins_left": mins_left,
            "urgent": is_actionable and mins_left is not None and mins_left <= 10,
            "warning": is_actionable and mins_left is not None and 10 < mins_left <= 15,
        }
        items.append(item)
        if fire_alarms and is_actionable:
            if mins_left is not None and mins_left <= 10:
                urgent_10m.append(item)
            elif mins_left is not None and 10 < mins_left <= 15:
                warn_15m.append(item)

    items.sort(key=lambda x: (x["mins_left"] is None, x["mins_left"] if x["mins_left"] is not None else 99999, x["channel"]))

    payload = {
        "updated_at": now.isoformat(),
        "total": len(items),
        "urgent_count": len(urgent_10m),
        "warning_count": len(warn_15m),
        "orders": items[:250],
    }

    try:
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sb.storage.from_(BUCKET_NAME).upload(
            CPT_FEED_OBJECT,
            raw_bytes,
            {"content-type": "application/json", "upsert": "true"},
        )
    except Exception:
        pass

    if fire_alarms and urgent_10m:
        sample = [(o["channel"], o["order_id"], f"{o['mins_left']}m left") for o in urgent_10m[:5]]
        send_ntfy_card(
            title=f"URGENT SLA: {len(urgent_10m)} order(s) <= 10 min!",
            subtitle="Immediate action required to avoid SLA breach.",
            status="error",
            level="urgent",
            priority="max",
            metrics=[("Urgent", str(len(urgent_10m))), ("Next CPT", f"{urgent_10m[0]['mins_left']}m")],
            rows=sample,
            footer="Open Sales Pulse -> Urgent SLA tab immediately.",
            dedupe_key=f"sla10|{now.strftime('%Y-%m-%d|%H')}|{urgent_10m[0]['order_id']}",
            dedupe_sec=600,
        )
    elif fire_alarms and warn_15m:
        sample = [(o["channel"], o["order_id"], f"{o['mins_left']}m left") for o in warn_15m[:5]]
        send_ntfy_card(
            title=f"SLA Warning: {len(warn_15m)} order(s) <= 15 min",
            subtitle="Prepare to process / print soon.",
            status="warning",
            level="alert",
            priority="high",
            metrics=[("Warning", str(len(warn_15m))), ("Next CPT", f"{warn_15m[0]['mins_left']}m")],
            rows=sample,
            dedupe_key=f"sla15|{now.strftime('%Y-%m-%d|%H')}|{warn_15m[0]['order_id']}",
            dedupe_sec=600,
        )

    return {"ok": True, **payload}


def load_print_schedule() -> dict[str, Any]:
    """Load `bot-sessions/print_schedule.json` for scheduled printer spooler audits."""
    default_sched = {
        "enabled": True,
        "times": ["09:15", "11:15", "13:45", "16:05"],
        "alert_on_mismatch": True,
    }
    sb = _get_supabase_client()
    if sb is None:
        return default_sched
    try:
        raw = sb.storage.from_(BUCKET_NAME).download(PRINT_SCHED_OBJECT)
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, dict):
            return {**default_sched, **parsed}
    except Exception:
        pass
    return default_sched


if __name__ == "__main__":
    from amazon_session_store import load_office_env

    load_office_env(SCRAPER_DIR.parent / ".env")
    print(json.dumps(sync_all_orders_cpt_feed(fire_alarms=False), indent=2, ensure_ascii=False)[:2000])

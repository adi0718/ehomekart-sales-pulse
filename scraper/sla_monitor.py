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
CPT_SUMMARY_OBJECT = "all_orders_cpt_summary.json"
PRINT_SCHED_OBJECT = "print_schedule.json"


def _now_ist() -> datetime:
    return datetime.now(IST)


def _short_hex(text: str) -> str:
    """Deterministic 4-char uppercase hex digest (FNV-1a 32-bit) matching frontend JS exactly."""
    h = 0x811C9DC5
    for ch in text.encode("utf-8"):
        h ^= ch
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:08X}"[:4]


def _fmt_ist_compact_ts(ts_iso: str) -> str:
    """Format an ISO timestamp as YYMMDD_HHMMSS in IST (matching frontend JS exactly)."""
    dt = parse_cpt_datetime(ts_iso or "")
    if dt is None:
        return "000000_000000"
    return dt.astimezone(IST).strftime("%y%m%d_%H%M%S")


def make_pulse_id(run_id: int | str, ts_iso: str, order_id: str) -> str:
    t_part = _fmt_ist_compact_ts(ts_iso)
    return f"EHK-P-{t_part}-{_short_hex(f'proc|{run_id}|{order_id.strip().upper()}')}"


def make_print_id(log_id: str, ts_iso: str, order_id: str) -> str:
    t_part = _fmt_ist_compact_ts(ts_iso)
    return f"EHK-PRN-{t_part}-{_short_hex(f'print|{log_id}|{order_id.strip().upper()}')}"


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
    sla_since_iso = (now - timedelta(days=2)).astimezone(timezone.utc).isoformat()
    try:
        cols = (
            "channel_order_id,channel_sub_order_id,channel_name,listing_sku_code,product_sku_code,"
            "channel_sku_raw,product_name,qty,selling_price_per_item,order_type,order_status,"
            "order_date,sla_date,synced_at,total,invoice_number,shipment_tracker,buyer_city,buyer_state"
        )
        # Fetch both recent orders (last 3 days) AND older open orders whose CPT/SLA is still active
        res_recent = (
            sb.table("oms_orders")
            .select(cols)
            .gte("order_date", since_iso)
            .order("order_date", desc=True)
            .limit(1000)
            .execute()
        )
        res_sla = (
            sb.table("oms_orders")
            .select(cols)
            .gte("sla_date", sla_since_iso)
            .lt("order_date", since_iso)
            .order("sla_date", desc=False)
            .limit(500)
            .execute()
        )
        seen_sub: set[str] = set()
        rows = []
        for r in (res_sla.data or []) + (res_recent.data or []):
            sid = str(r.get("channel_sub_order_id") or r.get("channel_order_id") or "")
            if sid and sid in seen_sub:
                continue
            if sid:
                seen_sub.add(sid)
            rows.append(r)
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

    # Overlay actual per-order portal statuses from portal_oms_audit.json (FK/DF/Flex; leaves FC as OMS only)
    try:
        raw_aud = sb.storage.from_("bot-sessions").download("portal_oms_audit.json")
        aud_data = json.loads(raw_aud.decode("utf-8")) or {}
        aud_portals = aud_data.get("portals") or {}
        for ch_key in ("flipkart", "df", "flex"):
            smap = (aud_portals.get(ch_key) or {}).get("order_status_map") or {}
            if isinstance(smap, dict):
                for oid_k, st_val in smap.items():
                    ok_oid = str(oid_k or "").strip()
                    st_str = str(st_val or "").strip()
                    if ok_oid and st_str:
                        portal_status_by_oid[ok_oid] = st_str
                        portal_status_by_oid[ok_oid.upper()] = st_str
    except Exception:
        pass

    # Build real picklist/batch map + EHK-PULSE processing ID map from recent ops_runs + shipment_docs
    picklist_by_oid: dict[str, str] = {}
    pulse_id_by_oid: dict[str, str] = {}
    pulse_id_by_sid: dict[str, str] = {}
    _re_any_oid = re.compile(r"\b(\d{3}-\d{7}-\d{7}|OD\d{14,22})\b", re.I)
    try:
        pr_res = (
            sb.table("ops_runs")
            .select("id,job_type,status,finished_at,started_at,progress_json,log_tail")
            .in_("job_type", ["pick", "process"])
            .order("id", desc=True)
            .limit(150)
            .execute()
        )
        for pr in pr_res.data or []:
            rid = pr.get("id")
            jtype = str(pr.get("job_type") or "")
            st = str(pr.get("status") or "").lower()
            run_ts = str(pr.get("finished_at") or pr.get("started_at") or "")
            pj = pr.get("progress_json") if isinstance(pr.get("progress_json"), dict) else {}
            bid = str(pj.get("batch_id") or pj.get("picklist_id") or "").strip()
            oids_all: list[str] = []
            for key_oids in ("order_ids", "expected_order_ids", "packed_order_ids"):
                vals = pj.get(key_oids)
                if isinstance(vals, list):
                    oids_all.extend(str(v or "").strip() for v in vals if str(v or "").strip())
            # Note: in multi-batch Flex runs, progress_json.batches is an int count, not always a list.
            raw_batches = pj.get("batches")
            if isinstance(raw_batches, list):
                for b_item in raw_batches:
                    if not isinstance(b_item, dict):
                        continue
                    b_bid = str(b_item.get("batch_id") or b_item.get("picklist_id") or bid).strip()
                    for key_oids in ("order_ids", "expected_order_ids", "packed_order_ids"):
                        vals = b_item.get(key_oids)
                        if isinstance(vals, list):
                            for v in vals:
                                ok_v = str(v or "").strip()
                                if not ok_v:
                                    continue
                                oids_all.append(ok_v)
                                if b_bid and ok_v not in picklist_by_oid:
                                    picklist_by_oid[ok_v] = b_bid
            # Also extract any Order IDs printed in ops_runs.log_tail (covers multi-batch Flex runs!)
            lt = str(pr.get("log_tail") or "")
            if lt:
                for m_oid in _re_any_oid.findall(lt):
                    oids_all.append(m_oid)
            for ok_oid in oids_all:
                if bid and ok_oid not in picklist_by_oid:
                    picklist_by_oid[ok_oid] = bid
                if jtype == "process" and st in ("ok", "partial") and rid and ok_oid not in pulse_id_by_oid:
                    pid = make_pulse_id(rid, run_ts, ok_oid)
                    pulse_id_by_oid[ok_oid] = pid
                    pulse_id_by_oid[ok_oid.upper()] = pid
    except Exception:
        pass

    # Overlay public.shipment_docs (every Flex/DF/FK shipment processed by oms_process_orders.py)
    try:
        sd_res = (
            sb.table("shipment_docs")
            .select("shipment_id,batch_id,source,status,updated_at")
            .eq("status", "saved")
            .order("updated_at", desc=True)
            .limit(800)
            .execute()
        )
        for sd in sd_res.data or []:
            sid = str(sd.get("shipment_id") or "").strip()
            bid = str(sd.get("batch_id") or "").strip()
            upd = str(sd.get("updated_at") or "")
            if not sid:
                continue
            if sid not in pulse_id_by_sid:
                pulse_id_by_sid[sid] = make_pulse_id(bid or "doc", upd, sid)
            if sid.upper() not in pulse_id_by_sid:
                pulse_id_by_sid[sid.upper()] = pulse_id_by_sid[sid]
            if bid and sid not in picklist_by_oid:
                picklist_by_oid[sid] = bid
    except Exception:
        pass

    # Build unique EHK-PRN print ID map from last 4 days of Print Tab logs (print_logs_<date>.json)
    print_id_by_oid: dict[str, str] = {}
    try:
        for d_off in range(4):
            d_str = (now - timedelta(days=d_off)).strftime("%Y-%m-%d")
            try:
                raw_pl = sb.storage.from_(BUCKET_NAME).download(f"print_logs_{d_str}.json")
                pl_entries = json.loads(raw_pl.decode("utf-8"))
                if not isinstance(pl_entries, list):
                    continue
                for entry in pl_entries:
                    if not isinstance(entry, dict) or str(entry.get("action") or "").lower() != "print":
                        continue
                    lid = str(entry.get("id") or "")
                    ts_s = str(entry.get("ts") or d_str)
                    if not lid:
                        continue
                    for oid_val in entry.get("order_ids") or []:
                        ok_oid = str(oid_val or "").strip()
                        if ok_oid and ok_oid not in print_id_by_oid:
                            prn_id = make_print_id(lid, ts_s, ok_oid)
                            print_id_by_oid[ok_oid] = prn_id
                            print_id_by_oid[ok_oid.upper()] = prn_id
            except Exception:
                continue
    except Exception:
        pass

    portal_urls = {
        "FLEX": "https://sellerflex.amazon.in/fulfillment/orders",
        "DF": "https://sellercentral.amazon.in/orders-v3/fba/pending",
        "FC": "https://vendor.firstcry.com/",
        "FK": "https://seller.flipkart.com/index.html#dashboard/active-orders",
    }
    items_by_oid: dict[str, dict[str, Any]] = {}
    recent_by_oid: dict[str, dict[str, Any]] = {}
    urgent_10m: list[dict[str, Any]] = []
    warn_15m: list[dict[str, Any]] = []
    recent_cutoff = now - timedelta(days=3)

    done_tokens = (
        "ship", "deliver", "cancel", "rto", "return", "complete", "dispatch",
        "transit", "manifest", "handover", "ready to ship", "rts", "packed", "picked",
    )
    # Track newest synced_at per channel so older frozen 'New' snapshots (>90m stale,
    # e.g. 16-20 Dec orders already packed & moved to PRINTED) never fire false CPT alarms.
    stale_cutoff_sec = 90 * 60
    latest_sync_by_ch: dict[str, datetime] = {}
    for r in rows:
        ch_s = _norm_channel(str(r.get("channel_name") or ""))
        sy_raw = str(r.get("synced_at") or "").strip()
        if not sy_raw:
            continue
        sy_dt = parse_cpt_datetime(sy_raw)
        if sy_dt is None:
            continue
        prev_sy = latest_sync_by_ch.get(ch_s)
        if prev_sy is None or sy_dt > prev_sy:
            latest_sync_by_ch[ch_s] = sy_dt

    for r in rows:
        status = str(r.get("order_status") or "").strip()
        st_low = status.lower()
        is_done = any(t in st_low for t in done_tokens)
        ch = _norm_channel(str(r.get("channel_name") or ""))
        if not is_done and st_low in ("new", "pending", "unfulfillable") and ch in latest_sync_by_ch:
            sy_raw = str(r.get("synced_at") or "").strip()
            sy_dt = parse_cpt_datetime(sy_raw) if sy_raw else None
            if sy_dt is None or (latest_sync_by_ch[ch] - sy_dt).total_seconds() > stale_cutoff_sec:
                continue
        oid = str(r.get("channel_order_id") or r.get("channel_sub_order_id") or "").strip()
        if not oid:
            continue
        odt = parse_cpt_datetime(str(r.get("order_date") or ""))
        sla_dt = parse_cpt_datetime(str(r.get("sla_date") or ""))
        sy_dt_any = parse_cpt_datetime(str(r.get("synced_at") or ""))
        if is_done:
            ref_dt = sla_dt or odt or sy_dt_any
            if ref_dt is None or ref_dt < recent_cutoff:
                continue
            sub_id = str(r.get("channel_sub_order_id") or "")
            is_portal_row = sub_id.startswith("AMZSC_") or sub_id.startswith("FKSC_")
            plat_done = portal_status_by_oid.get(oid) or (
                status if is_portal_row else "OMS only"
            )
            sku_val = str(r.get("product_sku_code") or r.get("listing_sku_code") or r.get("channel_sku_raw") or "")
            qty_val = int(r.get("qty") or 1)
            line_total = float(r.get("total") or 0.0)
            cpt_slot_key = sla_dt.strftime("%Y-%m-%dT%H:%M") if sla_dt else "done"
            cpt_slot_label = sla_dt.strftime("%d %b · %I:%M %p").lstrip("0").replace(" 0", " ") if sla_dt else "Processed"
            line_entry = {
                "sub_order_id": sub_id,
                "sku": sku_val,
                "product_name": str(r.get("product_name") or "")[:120],
                "qty": qty_val,
                "unit_price": float(r.get("selling_price_per_item") or 0.0),
                "total": line_total,
                "status": status or "Processed",
            }
            if oid in recent_by_oid:
                grp = recent_by_oid[oid]
                if not any(ln["sub_order_id"] == sub_id for ln in grp["lines"]):
                    grp["lines"].append(line_entry)
                    grp["line_count"] = len(grp["lines"])
                    grp["qty"] = sum(int(ln["qty"] or 0) for ln in grp["lines"])
                    grp["order_total"] = round(sum(float(ln["total"] or 0.0) for ln in grp["lines"]), 2)
                if portal_status_by_oid.get(oid):
                    grp["platform_status"] = portal_status_by_oid[oid]
                if not is_portal_row and status:
                    grp["oms_status"] = status
                if not grp.get("invoice_number") and r.get("invoice_number"):
                    grp["invoice_number"] = str(r.get("invoice_number") or "")
                continue
            recent_by_oid[oid] = {
                "order_id": oid,
                "sub_order_id": sub_id,
                "channel": ch,
                "channel_name": str(r.get("channel_name") or ""),
                "sku": sku_val,
                "qty": qty_val,
                "line_count": 1,
                "order_total": round(line_total, 2),
                "order_type": str(r.get("order_type") or ""),
                "buyer_city": str(r.get("buyer_city") or ""),
                "buyer_state": str(r.get("buyer_state") or ""),
                "shipment_tracker": str(r.get("shipment_tracker") or ""),
                "portal_url": portal_urls.get(ch, ""),
                "lines": [line_entry],
                "oms_status": status or "Processed",
                "platform_status": plat_done,
                "pulse_id": (
                    pulse_id_by_oid.get(oid)
                    or pulse_id_by_oid.get(oid.upper())
                    or pulse_id_by_sid.get(sub_id.split("_")[-1].strip())
                    or pulse_id_by_sid.get(sub_id.split("_")[-1].strip().upper())
                    or ""
                ),
                "print_id": print_id_by_oid.get(oid) or print_id_by_oid.get(oid.upper()) or "",
                "picklist_id": picklist_by_oid.get(oid, ""),
                "invoice_number": str(r.get("invoice_number") or ""),
                "order_date": odt.isoformat() if odt else "",
                "cpt_at": sla_dt.isoformat() if sla_dt else "",
                "cpt_slot_key": cpt_slot_key,
                "cpt_slot_label": cpt_slot_label,
                "mins_left": None,
                "sla_pending": sla_dt is None,
                "urgent": False,
                "warning": False,
                "is_completed": True,
            }
            continue
        sub_id = str(r.get("channel_sub_order_id") or "")
        is_portal_row = sub_id.startswith("AMZSC_") or sub_id.startswith("FKSC_")
        # Use ONLY real `sla_date` from OMSGuru / platform — never fabricate a fake CPT
        # for brand-new Amazon SC / Flipkart orders that haven't entered Flex / OMS yet.
        cpt_at = None if is_portal_row else sla_dt
        mins_left: int | None = None
        cpt_slot_key = "pending"
        cpt_slot_label = "Pending SLA"
        if cpt_at is not None:
            mins_left = int((cpt_at - now).total_seconds() // 60)
            cpt_slot_key = cpt_at.strftime("%Y-%m-%dT%H:%M")
            cpt_slot_label = cpt_at.strftime("%d %b · %I:%M %p").lstrip("0").replace(" 0", " ")

        is_actionable = status.lower() in ("new", "pending", "upcoming", "unprocessed", "")
        plat_status = portal_status_by_oid.get(oid) or (
            ("SC: " if sub_id.startswith("AMZSC_") else "FK: ") + (status or "Pending")
            if is_portal_row
            else "OMS only"
        )
        is_urgent = is_actionable and mins_left is not None and -60 <= mins_left <= 10
        is_warning = is_actionable and mins_left is not None and 10 < mins_left <= 15

        sku_val = str(r.get("product_sku_code") or r.get("listing_sku_code") or r.get("channel_sku_raw") or "")
        qty_val = int(r.get("qty") or 1)
        line_total = float(r.get("total") or 0.0)
        line_entry = {
            "sub_order_id": sub_id,
            "sku": sku_val,
            "product_name": str(r.get("product_name") or "")[:120],
            "qty": qty_val,
            "unit_price": float(r.get("selling_price_per_item") or 0.0),
            "total": line_total,
            "status": status or "Pending",
        }

        if oid in items_by_oid:
            grp = items_by_oid[oid]
            # Avoid adding duplicate placeholder + OMS rows for same sub_order_id
            if not any(ln["sub_order_id"] == sub_id for ln in grp["lines"]):
                grp["lines"].append(line_entry)
                grp["line_count"] = len(grp["lines"])
                grp["qty"] = sum(int(ln["qty"] or 0) for ln in grp["lines"])
                grp["order_total"] = round(sum(float(ln["total"] or 0.0) for ln in grp["lines"]), 2)
            if grp.get("sla_pending") and cpt_at is not None:
                grp["cpt_at"] = cpt_at.isoformat()
                grp["cpt_slot_key"] = cpt_slot_key
                grp["cpt_slot_label"] = cpt_slot_label
                grp["mins_left"] = mins_left
                grp["sla_pending"] = False
                grp["urgent"] = is_urgent
                grp["warning"] = is_warning
            if not grp.get("oms_status") or grp.get("oms_status") == "Pending":
                if not is_portal_row:
                    grp["oms_status"] = status or "New"
            if not grp.get("invoice_number") and r.get("invoice_number"):
                grp["invoice_number"] = str(r.get("invoice_number") or "")
            if not grp.get("shipment_tracker") and r.get("shipment_tracker"):
                grp["shipment_tracker"] = str(r.get("shipment_tracker") or "")
            continue

        item = {
            "order_id": oid,
            "sub_order_id": sub_id,
            "channel": ch,
            "channel_name": str(r.get("channel_name") or ""),
            "sku": sku_val,
            "qty": qty_val,
            "line_count": 1,
            "order_total": round(line_total, 2),
            "order_type": str(r.get("order_type") or ""),
            "buyer_city": str(r.get("buyer_city") or ""),
            "buyer_state": str(r.get("buyer_state") or ""),
            "shipment_tracker": str(r.get("shipment_tracker") or ""),
            "portal_url": portal_urls.get(ch, ""),
            "lines": [line_entry],
            "oms_status": "Pending" if is_portal_row else (status or "New"),
            "platform_status": plat_status,
            "pulse_id": (
                pulse_id_by_oid.get(oid)
                or pulse_id_by_oid.get(oid.upper())
                or pulse_id_by_sid.get(sub_id.split("_")[-1].strip())
                or pulse_id_by_sid.get(sub_id.split("_")[-1].strip().upper())
                or ""
            ),
            "print_id": print_id_by_oid.get(oid) or print_id_by_oid.get(oid.upper()) or "",
            "picklist_id": picklist_by_oid.get(oid, ""),
            "invoice_number": str(r.get("invoice_number") or ""),
            "order_date": odt.isoformat() if odt else "",
            "cpt_at": cpt_at.isoformat() if cpt_at else "",
            "cpt_slot_key": cpt_slot_key,
            "cpt_slot_label": cpt_slot_label,
            "mins_left": mins_left,
            "sla_pending": cpt_at is None,
            "urgent": is_urgent,
            "warning": is_warning,
        }
        items_by_oid[oid] = item

    items = list(items_by_oid.values())
    for item in items:
        has_invoice = bool(str(item.get("invoice_number") or "").strip())
        if (
            fire_alarms
            and not has_invoice
            and str(item.get("oms_status") or "").lower() in ("new", "pending", "upcoming", "unprocessed", "")
        ):
            if item.get("urgent"):
                urgent_10m.append(item)
            elif item.get("warning"):
                warn_15m.append(item)

    items.sort(key=lambda x: (x["mins_left"] is None, x["mins_left"] if x["mins_left"] is not None else 99999, x["channel"]))
    recent_items = [v for k, v in recent_by_oid.items() if k not in items_by_oid]
    recent_items.sort(key=lambda x: x.get("cpt_at") or x.get("order_date") or "", reverse=True)

    payload = {
        "updated_at": now.isoformat(),
        "total": len(items),
        "urgent_count": len(urgent_10m),
        "warning_count": len(warn_15m),
        "orders": items[:250],
        "recent_orders": [{k: v for k, v in r.items() if k != "portal_url"} for r in recent_items[:120]],
    }

    try:
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sb.storage.from_(BUCKET_NAME).upload(
            CPT_FEED_OBJECT,
            raw_bytes,
            {"content-type": "application/json", "upsert": "true"},
        )
        urgent_ids = [
            str(o.get("order_id") or "")
            for o in items
            if o.get("urgent") and o.get("order_id")
        ][:15]
        summary_payload = {
            "updated_at": payload["updated_at"],
            "total": payload["total"],
            "urgent_count": len(urgent_ids),
            "warning_count": payload["warning_count"],
            "urgent_order_ids": urgent_ids,
        }
        sb.storage.from_(BUCKET_NAME).upload(
            CPT_SUMMARY_OBJECT,
            json.dumps(summary_payload, separators=(",", ":")).encode("utf-8"),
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

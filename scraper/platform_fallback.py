"""
platform_fallback.py - Tier 2/3 auto-diagnose & direct platform fallback when OMSGuru is stuck.

Tier 1: Normal OMSGuru Pack -> Sync -> Dispatch -> Download
Tier 2: Read-only platform diagnosis (classify Cancelled / Hazmat / Missing Dims / OMS Lag)
Tier 3: Direct Seller Flex document pull (reuses `sellerflex_docs.py`) + urgent escalation
        for channels requiring manual action (DF / FirstCry / Flipkart OTP/CAPTCHA).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from notify_ntfy import send_ntfy_card
from ops_journal import record_attention
from print_queue import format_clean_packet_name, sync_print_queue_manifest, DAILY_SLIPS_ROOT

IST = timezone(timedelta(hours=5, minutes=30))


def classify_stuck_reason(error_text: str) -> str:
    """Classify why an OMSGuru order failed to pack/dispatch."""
    low = (error_text or "").lower()
    if any(t in low for t in ("cancel", "cancelled", "canceled")):
        return "cancelled_on_platform"
    if any(t in low for t in ("hazmat", "dangerous", "restricted")):
        return "hazmat_blocked"
    if any(t in low for t in ("dimension", "weight", "length", "width", "height", "sku details")):
        return "missing_dimensions"
    if any(t in low for t in ("session", "login", "sign in", "otp", "captcha")):
        return "session_expired"
    if any(t in low for t in ("already packed", "ready to ship", "dispatched")):
        return "already_packed_on_platform"
    return "oms_sync_lag"


def run_platform_fallback(
    *,
    channel: str,
    batch_name: str = "",
    order_ids: list[str] | None = None,
    error_reason: str = "",
    date_str: str | None = None,
) -> dict[str, Any]:
    """
    Attempt Tier 2 diagnosis + Tier 3 Seller Flex fallback docs recovery.
    Never double-packs; tags any recovered PDF with `FALLBACK_` prefix in `TO_PRINT/`.
    """
    ch_low = (channel or "").strip().lower()
    ch_code = "FLEX" if "flex" in ch_low else ("DF" if "df" in ch_low else ("FC" if "fc" in ch_low or "firstcry" in ch_low else "FK"))
    d = (date_str or datetime.now(IST).strftime("%Y-%m-%d")).strip()
    reason = classify_stuck_reason(error_reason)
    oids = [str(x).strip() for x in (order_ids or []) if str(x).strip()]

    result: dict[str, Any] = {
        "channel": ch_code,
        "batch_name": batch_name,
        "order_ids": oids,
        "diagnosed_reason": reason,
        "recovered_files": [],
        "escalated": False,
    }

    if ch_code == "FLEX" and batch_name and reason not in ("cancelled_on_platform", "hazmat_blocked"):
        try:
            from sellerflex_docs import fetch_missing_sellerflex_docs
            saved = fetch_missing_sellerflex_docs(
                batch_name=batch_name,
                date_ist=d,
                target_shipments=oids or None,
            )
            tp_dir = DAILY_SLIPS_ROOT / d / "TO_PRINT"
            tp_dir.mkdir(parents=True, exist_ok=True)
            hhmm = datetime.now(IST).strftime("%H%M")
            out_files: list[str] = []
            for p in saved or []:
                src = Path(p)
                if not src.exists():
                    continue
                kind = "Labels" if "label" in src.name.lower() else "Invoices"
                clean = "FALLBACK_" + format_clean_packet_name(ch_code, kind, 1, batch_name, hhmm=hhmm, dest_dir=tp_dir)
                dest = tp_dir / clean
                dest.write_bytes(src.read_bytes())
                out_files.append(dest.name)
            if out_files:
                result["recovered_files"] = out_files
                sync_print_queue_manifest(d, force=True)
                return result
        except Exception as exc:
            result["fallback_error"] = str(exc)[:240]

    # Escalate clearly via Urgent ntfy + ops_attention so staff can handle directly on portal
    result["escalated"] = True
    summary = (
        f"Fallback needed: {ch_code} {batch_name or ''} ({len(oids)} order(s)) — {reason.replace('_', ' ')}"
    ).strip()
    record_attention(
        "worker_error",
        channel=ch_code.lower(),
        batch_id=batch_name,
        summary=summary[:300],
        details={"reason": reason, "order_ids": oids[:20], "raw_error": (error_reason or "")[:300]},
    )
    send_ntfy_card(
        title=f"Fallback Needed: {ch_code}",
        subtitle=summary,
        status="error",
        level="urgent",
        priority="max",
        metrics=[("Channel", ch_code), ("Orders", str(len(oids) or 1)), ("Cause", reason)],
        rows=[(ch_code, oid, "Check platform") for oid in oids[:5]],
        dedupe_key=f"fallback|{ch_code}|{batch_name}|{reason}",
        dedupe_sec=900,
    )
    return result

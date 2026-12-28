"""
platform_fallback.py - Tier 2/3 auto-diagnose & direct platform fallback when OMSGuru is stuck.

Tier 1: Normal OMSGuru Pack -> Sync -> Dispatch -> Download
Tier 2: Read-only platform diagnosis (classify Cancelled / Hazmat / Missing Dims / OMS Lag)
Tier 3: Direct Seller Flex document pull (reuses `sellerflex_docs.py`) + urgent escalation
        for channels requiring manual action (DF / FirstCry / Flipkart OTP/CAPTCHA).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import _get_supabase_client
from notify_ntfy import send_ntfy_card
from ops_journal import record_attention
from print_queue import (
    DAILY_SLIPS_ROOT,
    claim_shipment_doc,
    format_clean_packet_name,
    mark_shipment_doc_saved,
    sync_print_queue_manifest,
)

PORTAL_URLS = {
    "FLEX": "https://sellerflex.amazon.in/fulfillment/orders",
    "DF": "https://sellercentral.amazon.in/orders-v3/fba/pending",
    "FC": "https://vendor.firstcry.com/",
    "FK": "https://seller.flipkart.com/index.html#dashboard/active-orders",
}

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


_RE_SF_SID = re.compile(r"_SellerFlex_([A-Za-z0-9]{6,16})_", re.I)
_RE_AWB = re.compile(r"\b(?:AWB|Tracking\s*(?:ID|No\.?)|Waybill)\s*[:#-]?\s*([A-Z0-9]{8,20})\b", re.I)


def _extract_awb_from_pdf(pdf_path: Path) -> str:
    """Best-effort AWB/tracking extraction from a downloaded label PDF."""
    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf":
        return ""
    text = ""
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        try:
            text = "\n".join(pg.get_text("text") or "" for pg in doc)
        finally:
            doc.close()
    except Exception:
        try:
            from pypdf import PdfReader  # type: ignore
            text = "\n".join(pg.extract_text() or "" for pg in PdfReader(str(pdf_path)).pages)
        except Exception:
            return ""
    m = _RE_AWB.search(text or "")
    return m.group(1).strip().upper() if m else ""


def _atomic_copy_to_to_print(src: Path, dest: Path) -> None:
    """Write via a sibling temp file and atomically move into TO_PRINT/."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_bytes(src.read_bytes())
        os.replace(tmp_path, dest)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise


def run_platform_fallback(
    *,
    channel: str,
    batch_name: str = "",
    order_ids: list[str] | None = None,
    error_reason: str = "",
    date_str: str | None = None,
    missing_count: int | None = None,
) -> dict[str, Any]:
    """
    Attempt Tier 2 diagnosis + Phase 1 read-only Seller Flex fallback docs recovery.
    Zero pack clicks; routes every PDF through shipment_docs ledger (claim -> temp ->
    atomic move to TO_PRINT/ -> mark_saved with AWB) and escalates immediately on AWB mismatch.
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
        "portal_url": PORTAL_URLS.get(ch_code, ""),
        "recovered_files": [],
        "skipped_duplicate_docs": [],
        "awb_mismatches": [],
        "already_resolved_orders": [],
        "escalated": False,
    }

    # Read-only OMS/Supabase status pre-check (never escalate already cancelled/packed orders)
    resolved_trackers: list[str] = []
    if oids:
        try:
            sb = _get_supabase_client()
            if sb is not None:
                res = (
                    sb.table("oms_orders")
                    .select("channel_order_id,order_status,shipment_tracker")
                    .in_("channel_order_id", oids[:40])
                    .execute()
                )
                done_toks = ("cancel", "packed", "ready to ship", "rts", "dispatch", "ship", "deliver")
                for row in res.data or []:
                    st = str(row.get("order_status") or "").lower()
                    oid_r = str(row.get("channel_order_id") or "").strip()
                    trk = str(row.get("shipment_tracker") or "").strip()
                    if trk and trk not in resolved_trackers:
                        resolved_trackers.append(trk)
                    if oid_r and any(t in st for t in done_toks):
                        if oid_r not in result["already_resolved_orders"]:
                            result["already_resolved_orders"].append(oid_r)
        except Exception:
            pass

    if oids and len(result["already_resolved_orders"]) >= len(set(oids)):
        result["diagnosed_reason"] = "already_resolved_in_oms"
        return result

    if ch_code == "FLEX" and (batch_name or resolved_trackers or oids) and reason not in ("cancelled_on_platform", "hazmat_blocked"):
        try:
            from sellerflex_docs import fetch_missing_sellerflex_docs
            hhmm = datetime.now(IST).strftime("%H%M")
            target_sids = set(resolved_trackers or oids)
            fetch_res = fetch_missing_sellerflex_docs(
                picklist_name=batch_name or f"FALLBACK_{d}",
                oms_shipment_ids=set(),
                oms_label_pages=0,
                oms_invoice_pages=0,
                channel_label="Amazon Flex",
                run_tag=hhmm,
                date_ist=d,
                direct_missing_sids=target_sids or None,
            )
            saved_paths = (fetch_res.get("saved_paths") or []) if isinstance(fetch_res, dict) else (fetch_res or [])
            tp_dir = DAILY_SLIPS_ROOT / d / "TO_PRINT"
            tp_dir.mkdir(parents=True, exist_ok=True)
            out_files: list[str] = []
            for p in saved_paths:
                src = Path(p)
                if not src.exists() or src.suffix.lower() != ".pdf":
                    continue
                kind = "Labels" if "label" in src.name.lower() else "Invoices"
                doc_type = "label" if kind == "Labels" else "invoice"
                sid_m = _RE_SF_SID.search(src.name)
                sid = sid_m.group(1).strip() if sid_m else (resolved_trackers[0] if len(resolved_trackers) == 1 else (batch_name or src.stem))
                awb = _extract_awb_from_pdf(src) if doc_type == "label" else ""

                claimed = claim_shipment_doc(sid, doc_type, source="platform_fallback", batch_id=batch_name)
                if not claimed:
                    # Already claimed/saved earlier — still check for AWB mismatch before skipping
                    chk = mark_shipment_doc_saved(sid, doc_type, file_name=src.name, awb=awb)
                    if chk.get("awb_mismatch"):
                        msg = str(chk.get("message") or f"DO NOT SHIP OLD LABEL for {sid}")
                        result["awb_mismatches"].append(chk)
                        result["escalated"] = True
                        record_attention(
                            "label_mismatch",
                            channel="flex",
                            batch_id=batch_name,
                            shipment_id=sid,
                            summary=msg[:450],
                            details={
                                "awb_mismatch": True,
                                "old_awb": chk.get("old_awb"),
                                "new_awb": chk.get("new_awb"),
                                "do_not_ship_order_ids": [sid],
                                "portal_url": result["portal_url"],
                            },
                            status="open",
                        )
                        send_ntfy_card(
                            title=f"DO NOT SHIP OLD LABEL: {sid}",
                            subtitle=msg[:240],
                            status="error",
                            level="urgent",
                            priority="max",
                            metrics=[
                                ("Old AWB", str(chk.get("old_awb") or "?")),
                                ("New AWB", str(chk.get("new_awb") or "?")),
                            ],
                            rows=[("Action", "Hold parcel", f"Reprint new label for {sid}")],
                            click_url=result["portal_url"],
                            dedupe_key=f"awb_mismatch|{sid}|{chk.get('new_awb')}",
                            dedupe_sec=3600,
                        )
                    else:
                        result["skipped_duplicate_docs"].append(f"{sid}:{doc_type}")
                    continue

                clean = "FALLBACK_" + format_clean_packet_name(ch_code, kind, 1, batch_name, hhmm=hhmm, dest_dir=tp_dir)
                dest = tp_dir / clean
                _atomic_copy_to_to_print(src, dest)
                saved_chk = mark_shipment_doc_saved(sid, doc_type, file_name=dest.name, awb=awb)
                if saved_chk.get("awb_mismatch"):
                    msg = str(saved_chk.get("message") or f"DO NOT SHIP OLD LABEL for {sid}")
                    result["awb_mismatches"].append(saved_chk)
                    result["escalated"] = True
                    record_attention(
                        "label_mismatch",
                        channel="flex",
                        batch_id=batch_name,
                        shipment_id=sid,
                        summary=msg[:450],
                        details={
                            "awb_mismatch": True,
                            "old_awb": saved_chk.get("old_awb"),
                            "new_awb": saved_chk.get("new_awb"),
                            "do_not_ship_order_ids": [sid],
                            "portal_url": result["portal_url"],
                        },
                        status="open",
                    )
                    send_ntfy_card(
                        title=f"DO NOT SHIP OLD LABEL: {sid}",
                        subtitle=msg[:240],
                        status="error",
                        level="urgent",
                        priority="max",
                        metrics=[
                            ("Old AWB", str(saved_chk.get("old_awb") or "?")),
                            ("New AWB", str(saved_chk.get("new_awb") or "?")),
                        ],
                        rows=[("Action", "Hold parcel", f"Reprint new label for {sid}")],
                        click_url=result["portal_url"],
                        dedupe_key=f"awb_mismatch|{sid}|{saved_chk.get('new_awb')}",
                        dedupe_sec=3600,
                    )
                out_files.append(dest.name)
            if out_files:
                result["recovered_files"] = out_files
                sync_print_queue_manifest(d, force=True)
                if not result["awb_mismatches"]:
                    return result
        except Exception as exc:
            result["fallback_error"] = str(exc)[:240]

    if result["awb_mismatches"]:
        return result

    if ch_code == "FC" and reason not in ("cancelled_on_platform", "hazmat_blocked"):
        try:
            from firstcry_b2b_processor import (
                count_covered_fc_b2b_orders_for_batch,
                process_pending_firstcry_b2b_orders,
            )

            eff_missing = max(1, int(missing_count)) if missing_count is not None else max(1, len(oids) or 1)
            covered_before = count_covered_fc_b2b_orders_for_batch(batch_name, oids)
            if covered_before >= eff_missing and covered_before > 0:
                print(
                    f"[FC_B2B_COVERED] Batch {batch_name}: {covered_before}/{eff_missing} missing order(s) "
                    f"already covered by FirstCry B2B direct processing; suppressing Fallback Needed alert.",
                    flush=True,
                )
                result["already_covered"] = True
                result["covered_count"] = covered_before
                result["status"] = "ok"
                result["escalated"] = False
                return result

            b2b_res = process_pending_firstcry_b2b_orders(target_order_ids=oids or None)
            result["firstcry_b2b"] = b2b_res
            if b2b_res.get("saved_paths"):
                result["recovered_files"] = list(b2b_res.get("saved_paths") or [])
                result["saved_paths"] = list(b2b_res.get("saved_paths") or [])
            if (b2b_res.get("processed") or b2b_res.get("resumed")) and not b2b_res.get("failed"):
                result["escalated"] = bool(b2b_res.get("notified_multi"))
                return result
            if b2b_res.get("notified_multi") and not b2b_res.get("failed"):
                result["escalated"] = True
                return result
            if not b2b_res.get("failed"):
                covered_after = count_covered_fc_b2b_orders_for_batch(batch_name, oids)
                if covered_after >= eff_missing and covered_after > 0:
                    print(
                        f"[FC_B2B_COVERED] Batch {batch_name}: {covered_after}/{eff_missing} covered post-check; "
                        f"suppressing Fallback Needed alert.",
                        flush=True,
                    )
                    result["already_covered"] = True
                    result["covered_count"] = covered_after
                    result["status"] = "ok"
                    result["escalated"] = False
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
        details={
            "reason": reason,
            "order_ids": oids[:20],
            "portal_url": result["portal_url"],
            "raw_error": (error_reason or "")[:300],
        },
    )
    send_ntfy_card(
        title=f"Fallback Needed: {ch_code}",
        subtitle=summary,
        status="error",
        level="urgent",
        priority="max",
        metrics=[("Channel", ch_code), ("Orders", str(len(oids) or 1)), ("Cause", reason)],
        rows=[(ch_code, oid, "Check platform") for oid in oids[:5]],
        click_url=result["portal_url"],
        dedupe_key=f"fallback|{ch_code}|{batch_name}|{reason}",
        dedupe_sec=900,
    )
    return result


def extract_missing_pages_from_oms_zip(
    zip_bytes: bytes,
    missing_order_ids: list[str] | set[str],
    dest_dir: str | Path,
    batch_id: str,
    *,
    channel_prefix: str = "FK",
    hhmm: str | None = None,
) -> dict[str, Any]:
    """Extract ONLY missing orders' label & invoice pages from an OMSGuru packing ZIP into dest_dir."""
    import io
    import zipfile

    try:
        import pymupdf as fitz  # type: ignore
    except Exception:
        import fitz  # type: ignore

    wanted = {str(x).strip().upper() for x in (missing_order_ids or []) if str(x).strip()}
    if not zip_bytes or not wanted:
        return {"ok": False, "saved_paths": [], "extracted_oids": [], "reason": "empty_input"}

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = re.sub(r"[^0-9]", "", hhmm or "")[:4] or datetime.now(IST).strftime("%H%M")
    bid = re.sub(r"[^A-Za-z0-9_-]+", "", str(batch_id or "batch")) or "batch"

    saved_paths: list[str] = []
    extracted_oids: set[str] = set()
    oid_re = re.compile(r"(?:OD\d{14,22}|\d{3}-\d{7}-\d{7})", re.I)

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for entry, kind in (("ShippingLabels.pdf", "Labels"), ("Invoices.pdf", "Invoices")):
            if entry not in zf.namelist():
                continue
            src = fitz.open(stream=zf.read(entry), filetype="pdf")
            dst = fitz.open()
            try:
                for i in range(len(src)):
                    found = {m.upper() for m in oid_re.findall(src[i].get_text() or "")}
                    matched = found & wanted
                    if matched:
                        dst.insert_pdf(src, from_page=i, to_page=i)
                        extracted_oids.update(matched)
                if len(dst) > 0:
                    out_path = out_dir / f"{channel_prefix}_{ts}_{kind}{len(dst)}_{bid}.pdf"
                    dst.save(str(out_path))
                    if out_path.exists() and out_path.stat().st_size > 0:
                        saved_paths.append(str(out_path))
            finally:
                src.close()
                dst.close()

    return {
        "ok": bool(saved_paths),
        "saved_paths": saved_paths,
        "extracted_oids": sorted(extracted_oids),
        "still_missing": sorted(wanted - extracted_oids),
    }


def ensure_fk_order_id_view(pg: Any, target_oids: list[str] | None = None) -> bool:
    """Switch Flipkart Active Orders out of collapsed 'Smart Groups' (plural) view into 'Order ID' view."""
    switched = False
    for sel in (
        "button:has-text('Order ID'), [role='button']:has-text('Order ID'), [role='tab']:has-text('Order ID'), span:has-text('Order ID')",
        "button:has-text('Smart Groups'), [role='button']:has-text('Smart Groups'), button:has-text('Expand All')",
    ):
        try:
            loc = pg.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(force=True, timeout=4000)
                pg.wait_for_timeout(2500)
                switched = True
                break
        except Exception:
            continue
    # Fallback: search by first target OD... Order ID if still collapsed
    if target_oids and not switched:
        try:
            body = (pg.evaluate("() => (document.body?.innerText || '')") or "").upper()
            if not any(oid.upper() in body for oid in target_oids):
                srch = pg.locator(
                    "input[placeholder*='Order' i], input[placeholder*='Search' i], input[type='search']"
                ).first
                if srch.count() > 0 and srch.is_visible():
                    srch.fill(target_oids[0])
                    srch.press("Enter")
                    pg.wait_for_timeout(3000)
                    switched = True
        except Exception:
            pass
    return switched


def filter_rtd_targets_by_sla(
    order_ids: list[str],
    *,
    order_sla_dates: dict[str, str] | None = None,
    today_ist: str | None = None,
    force_future_sla: bool = False,
) -> tuple[list[str], list[str]]:
    """Split RTD target Order IDs into (actionable_today, skipped_future_sla)."""
    targets = sorted({str(x).strip().upper() for x in (order_ids or []) if str(x).strip()})
    if force_future_sla or not order_sla_dates:
        return targets, []
    today_s = (today_ist or datetime.now(IST).strftime("%Y-%m-%d")).strip()
    sla_norm = {str(k).strip().upper(): str(v).strip()[:10] for k, v in order_sla_dates.items() if k and v}
    actionable: list[str] = []
    skipped_future: list[str] = []
    for oid in targets:
        sla_d = sla_norm.get(oid, "")
        if sla_d and sla_d > today_s:
            skipped_future.append(oid)
        else:
            actionable.append(oid)
    return actionable, skipped_future


def flipkart_mark_rtd_for_orders(
    order_ids: list[str],
    *,
    headless: bool = True,
    order_sla_dates: dict[str, str] | None = None,
    today_ist: str | None = None,
    force_future_sla: bool = False,
) -> dict[str, Any]:
    """
    Open Flipkart Seller Hub -> Active Orders -> To Pack / Pending RTD and Mark RTD
    for the specified Order IDs (handles Large/E2E orders excluded from OMSGuru dispatchOrders).
    Skips orders whose dispatch SLA is after today IST unless force_future_sla=True.
    """
    from urllib.parse import quote
    from playwright.sync_api import sync_playwright
    from amazon_session_store import FLIPKART_OBJECT_NAME, close_portal_context, open_portal_context

    raw_targets = sorted({str(x).strip().upper() for x in (order_ids or []) if str(x).strip()})
    if not raw_targets:
        return {"ok": True, "marked": [], "failed": [], "skipped_future_sla": [], "blockers": [], "note": "no_orders"}

    targets, skipped_future = filter_rtd_targets_by_sla(
        raw_targets,
        order_sla_dates=order_sla_dates,
        today_ist=today_ist,
        force_future_sla=force_future_sla,
    )
    if not targets:
        return {
            "ok": True,
            "targets": [],
            "marked": [],
            "failed": [],
            "skipped_future_sla": skipped_future,
            "blockers": [],
            "note": "skipped_future_sla",
        }

    result: dict[str, Any] = {
        "ok": False,
        "targets": targets,
        "marked": [],
        "failed": [],
        "skipped_future_sla": skipped_future,
        "blockers": [],
        "note": "",
    }

    with sync_playwright() as p:
        b, c, _, pdir = open_portal_context(
            p,
            profile_name="flipkart",
            cloud_object_name=FLIPKART_OBJECT_NAME,
            env_keys=("FLIPKART_SESSION_JSON",),
            local_fallbacks=[SCRAPER_DIR / "flipkart_session.json"],
            tmp_out=SCRAPER_DIR / "_tmp_fk_rtd.json",
            domain_filter="flipkart",
            headless=headless,
            ephemeral=(os.name != "nt"),
        )
        try:
            pg = c.pages[0] if c.pages else c.new_page()
            pg.set_viewport_size({"width": 1366, "height": 950})
            q_enc = quote('{"activeShipmentTile":"pendingToDispatch"}')
            url = f"https://seller.flipkart.com/index.html#dashboard/active-orders?query={q_enc}"
            pg.goto(url, wait_until="domcontentloaded", timeout=35000)
            pg.wait_for_timeout(5500)

            # Also check To Pack if orders aren't in To Dispatch / Pending RTD
            found_any = False
            for tile_key in ("pendingToPack", "pendingToDispatch"):
                q_enc = quote(f'{{"activeShipmentTile":"{tile_key}"}}')
                pg.goto(
                    f"https://seller.flipkart.com/index.html#dashboard/active-orders?query={q_enc}",
                    wait_until="domcontentloaded",
                    timeout=35000,
                )
                pg.wait_for_timeout(5000)
                # Switch out of collapsed Smart Group view so OD... Order IDs become visible & selectable
                ensure_fk_order_id_view(pg, targets)
                body = pg.evaluate("() => (document.body?.innerText || '')") or ""
                if any(oid in body.upper() for oid in targets):
                    found_any = True
                    # Select checkbox for each matching Order ID row
                    for oid in targets:
                        try:
                            row = pg.locator(f"tr:has-text('{oid}'), [role='row']:has-text('{oid}')").first
                            if row.count() > 0:
                                cb = row.locator("input[type='checkbox']").first
                                if cb.count() > 0 and not cb.is_checked():
                                    cb.click(force=True, timeout=4000)
                        except Exception:
                            continue
                    pg.wait_for_timeout(600)
                    rtd_btn = pg.locator(
                        "button:has-text('Mark RTD'), button:has-text('Ready to Dispatch'), button:has-text('Mark Ready')"
                    ).first
                    if rtd_btn.count() > 0 and rtd_btn.is_visible() and rtd_btn.is_enabled():
                        rtd_btn.click(force=True, timeout=5000)
                        pg.wait_for_timeout(1500)
                        # Confirm Large/E2E modal if present
                        for conf_txt in ("Confirm", "Proceed", "Yes", "Submit", "Mark RTD"):
                            cbtn = pg.locator(
                                f"[role='dialog'] button:has-text('{conf_txt}'), .modal button:has-text('{conf_txt}')"
                            ).first
                            if cbtn.count() > 0 and cbtn.is_visible():
                                cbtn.click(force=True, timeout=4000)
                                pg.wait_for_timeout(2000)
                                break
                        # Check for visible modal/toast blocker message
                        dlg = pg.locator("[role='dialog'], .modal, [role='alert']").first
                        if dlg.count() > 0 and dlg.is_visible():
                            dtxt = (dlg.inner_text() or "").strip().replace("\n", " ")[:240]
                            if dtxt:
                                result["blockers"].append(dtxt)
                        after_body = (pg.evaluate("() => (document.body?.innerText || '')") or "").upper()
                        for oid in targets:
                            if oid not in after_body:
                                result["marked"].append(oid)
                            elif oid not in result["failed"]:
                                result["failed"].append(oid)
                    else:
                        result["blockers"].append(f"Mark RTD button not visible/enabled on tile={tile_key}")
                    break

            if not found_any:
                result["note"] = "target_orders_not_visible_on_pendingToDispatch_or_pendingToPack"
            result["ok"] = bool(result["marked"]) and not result["failed"] and not result["blockers"]
        except Exception as exc:
            result["note"] = str(exc)[:240]
        finally:
            close_portal_context(b, c, profile_dir=pdir, persist_cloud=False)
    return result

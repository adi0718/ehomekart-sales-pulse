"""
oms_process_orders.py - Process New orders in OMSGuru (Amazon Flex Picklists, Amazon DF, FirstCry),
download generated Packing Documents/Invoices, save per-channel into Google Drive DAILY_PACKING_SLIPS,
and push PNG status alerts via ntfy.

Usage:
  python scraper/oms_process_orders.py --batch-id 24625001 --dry-run
  python scraper/oms_process_orders.py --batch-id 24625001
  python scraper/oms_process_orders.py --channel flex
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import (
    OMS_OBJECT_NAME,
    close_portal_context,
    load_office_env,
    mark_batch_cooldown,
    open_portal_context,
    read_stuck_batches,
    save_cloud_session,
    update_order_kpi_snapshot,
)
from auto_relogin import try_auto_relogin


def _resolve_oms_identity(channel_key_or_label: str) -> dict[str, Any]:
    """Return isolated OMSGuru profile/session/relogin settings for a channel (User 2 vs User 1)."""
    raw = str(channel_key_or_label or "").strip().lower()
    if "direct fulfillment" in raw or raw == "df":
        ch = "df"
    elif "firstcry" in raw or "first cry" in raw or raw == "fc":
        ch = "fc"
    elif "flipkart" in raw or raw == "fk":
        ch = "flipkart"
    elif "flex" in raw:
        ch = "flex"
    else:
        ch = raw
    try:
        from traffic_controller import resolve_oms_lock_for_channel, resolve_oms_session_object_for_channel
        slot = resolve_oms_lock_for_channel(ch)
        obj = resolve_oms_session_object_for_channel(ch, default_object=OMS_OBJECT_NAME)
    except Exception:
        slot = "oms_1"
        obj = OMS_OBJECT_NAME
    if slot == "oms_2":
        return {
            "slot": "oms_2",
            "profile_name": "omsguru_2",
            "cloud_object_name": obj,
            "env_keys": ("OMS_USER2_SESSION_JSON",),
            "local_fallbacks": [SCRAPER_DIR / "oms_user2_session.json"],
            "tmp_out": SCRAPER_DIR / "_tmp_oms_user2_session.json",
            "relogin_portal": "omsguru_2",
        }
    return {
        "slot": "oms_1",
        "profile_name": "omsguru",
        "cloud_object_name": OMS_OBJECT_NAME,
        "env_keys": ("OMS_SESSION_JSON",),
        "local_fallbacks": [SCRAPER_DIR / "oms_session.json"],
        "tmp_out": SCRAPER_DIR / "_tmp_oms_process_session.json",
        "relogin_portal": "omsguru",
    }
from drive_docs import (
    emit_delta_print_packet,
    ensure_day_layout,
    get_channel_dir,
    is_cloud_drive_mounted,
    make_run_timestamp,
    save_channel_doc,
)
from ops_journal import OpsRunJournal, finish_run, heartbeat, record_attention, resolve_attention, start_run, step
from pdf_utils import compact_orphan_invoice_pages, filter_firstcry_invoices
from print_queue import (
    claim_shipment_doc,
    format_clean_packet_name,
    has_already_dispatched_artifact,
    mark_shipment_doc_saved,
    sync_print_queue_manifest,
)
from profile_lock import ProfileLock
from sellerflex_docs import count_saved_docs, fetch_missing_sellerflex_docs

IST = timezone(timedelta(hours=5, minutes=30))
OMS_BASE = "https://client.omsguru.com"

OMSGURU_CHANNELS: dict[str, dict[str, Any]] = {
    "flex": {"id": "48991", "label": "Amazon Flex", "pack_via": "batch", "keywords": ["Amazon Flex"]},
    "df": {"id": "48998", "label": "Amazon DF", "pack_via": "new_orders", "keywords": ["Direct Fulfillment", "Amazon DF"]},
    "fc": {"id": "49022", "label": "FirstCry", "pack_via": "new_orders", "keywords": ["FirstCry"]},
    "flipkart": {"id": "48992", "label": "Flipkart", "pack_via": "new_orders", "keywords": ["Flipkart"]},
}


def now_ist() -> datetime:
    return datetime.now(IST)


def _ensure_warehouse_and_reload(page: Page) -> bool:
    wh_changed = page.evaluate(
        """() => {
          const sel = document.getElementById('warehouseSelector');
          if (!sel || sel.value !== '-1') return false;
          const opt = Array.from(sel.options).find(o => o.value && o.value !== '-1');
          if (!opt) return false;
          if (window.jQuery) window.jQuery('#warehouseSelector').val(opt.value).trigger('change');
          else { sel.value = opt.value; sel.dispatchEvent(new Event('change', { bubbles: true })); }
          return true;
        }"""
    )
    if wh_changed:
        page.wait_for_timeout(3000)
        return True
    return False


def _inspect_failed_pack_reason(page: Page, batch_name: str, order_ids: list[str] | None = None) -> str:
    """Scrape OMSGuru /invoice_failed_logs for recent failure reasons matching this batch or orders."""
    try:
        page.goto(f"{OMS_BASE}/invoice_failed_logs", wait_until="domcontentloaded", timeout=25000)
        page.wait_for_timeout(1200)
        rows = page.evaluate(
            """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 20).map(tr =>
              (tr.innerText || '').replace(/\\s+/g, ' ').trim()
            ).filter(Boolean)"""
        )
        needles = [batch_name.lower()] + [str(o).lower() for o in (order_ids or [])[:8] if o]
        matched = [r for r in rows if any(n in r.lower() for n in needles)]
        return matched[0][:220] if matched else ""
    except Exception:
        return ""


def _read_batch_details(page: Page, batch_id: str) -> dict[str, Any]:
    """Read batch name, Short X count, and Ready vs New OMSGuru Shipment IDs from a batch view page."""
    page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1200)
    return page.evaluate(
        """() => {
          const textAll = (document.body?.innerText || '');
          const rows = Array.from(document.querySelectorAll('table tr'));
          let bName = '';
          for (const tr of rows) {
            const tds = tr.querySelectorAll('td, th');
            if (tds.length >= 2 && /^(Batch ID|Name)$/i.test((tds[0].innerText || '').trim())) {
              bName = (tds[1].innerText || '').trim();
              break;
            }
          }
          if (!bName) {
            const m = textAll.match(/\\b(P\\d{10,})\\b/);
            if (m) bName = m[1];
          }
          const shortMatch = textAll.match(/\\(\\s*Short\\s*(\\d+)\\s*\\)/i);
          const shortCount = shortMatch ? parseInt(shortMatch[1], 10) : 0;

          const shipmentIds = new Set();
          const readyShipmentIds = new Set();
          const newShipmentIds = new Set();
          const sidToOrderId = {};
          for (const tr of document.querySelectorAll('table tbody tr')) {
            const t = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
            const m = t.match(/SubOrderID\\s+[A-Za-z0-9]+_([A-Za-z0-9]{6,15})/);
            if (!m) continue;
            const sid = m[1];
            shipmentIds.add(sid);
            const oidMatch = t.match(/\\b(\\d{3}-\\d{7}-\\d{7})\\b/);
            if (oidMatch) {
              sidToOrderId[sid] = oidMatch[1];
            }
            if (/\\b(Ready to ship|Packed|Shipped|Dispatched)\\b/i.test(t)) {
              readyShipmentIds.add(sid);
            } else {
              newShipmentIds.add(sid);
            }
          }
          for (const m of textAll.matchAll(/SubOrderID\\s+[A-Za-z0-9]+_([A-Za-z0-9]{6,15})/g)) {
            shipmentIds.add(m[1]);
          }
          const stMatches = textAll.match(/(Ready to ship\\s*:\\s*\\d+|Packed\\s*:\\s*\\d+|New\\s*:\\s*\\d+|Failed\\s*:\\s*\\d+)/ig);
          return {
            batchName: bName,
            shortCount,
            shipmentIds: Array.from(shipmentIds),
            readyShipmentIds: Array.from(readyShipmentIds),
            newShipmentIds: Array.from(newShipmentIds),
            sidToOrderId,
            statusLine: stMatches ? stMatches.join(', ') : '',
          };
        }"""
    )


def _extract_status_count(status_text: str, fallback: int) -> int:
    """Parse unique Ready-to-ship + Packed + New count from OMSGuru status text without pass double-counting."""
    if not status_text:
        return fallback
    total = 0
    for m in re.finditer(r"\b(?:Ready to ship|Packed|New)\s*:\s*(\d+)", status_text, re.I):
        total += int(m.group(1))
    return total if total > 0 else fallback


def _isolate_stuck_subset(
    page: Page,
    list_url: str,
    action_value: str,
    batch_id: str,
    batch_name: str,
    ids_list: list[str],
    skipped_bad: list[str],
    depth: int = 0,
) -> int:
    """
    Binary-split fallback when a picklist/batch rejects all selected orders together.
    Removes any 1 poison order cleanly and processes the remaining orders.
    """
    if not ids_list or depth > 6:
        return 0
    if len(ids_list) == 1:
        bad_id = ids_list[0]
        row_desc = bad_id
        try:
            page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(900)
            desc = page.evaluate(
                """(bid) => {
                  const cb = Array.from(document.querySelectorAll('input.orders_cb_select')).find(e => (e.value||'').trim() === bid);
                  const tr = cb?.closest('tr');
                  return tr ? (tr.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 120) : '';
                }""",
                bad_id,
            )
            if desc:
                row_desc = f"{bad_id} ({desc})"
        except Exception:
            pass
        print(f"[ISOLATED_BAD_ORDER] {batch_name}: isolated failing order {row_desc}; skipping it.")
        skipped_bad.append(row_desc)
        return 0

    mid = len(ids_list) // 2
    moved_total = 0
    zero_move_halves = 0
    for chunk in (ids_list[:mid], ids_list[mid:]):
        if not chunk:
            continue
        page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(900)
        _maximize_page_size(page)
        before_set = set(
            page.evaluate(
                """() => Array.from(document.querySelectorAll('input.orders_cb_select'))
                  .map(el => (el.value || '').trim()).filter(Boolean)"""
            )
        )
        chunk_present = [x for x in chunk if x in before_set]
        if not chunk_present:
            continue
        submitted = _select_specific_ids_and_submit(page, set(chunk_present), action_value, skipped_out=skipped_bad)
        if submitted == 0:
            zero_move_halves += 1
            continue
        page.wait_for_timeout(4500)
        page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(900)
        after_set = set(
            page.evaluate(
                """() => Array.from(document.querySelectorAll('input.orders_cb_select'))
                  .map(el => (el.value || '').trim()).filter(Boolean)"""
            )
        )
        moved = len(set(chunk_present) - after_set)
        if moved > 0:
            moved_total += moved
            still_stuck = [x for x in chunk_present if x in after_set]
            if still_stuck:
                moved_total += _isolate_stuck_subset(
                    page, list_url, action_value, batch_id, batch_name, still_stuck, skipped_bad, depth + 1
                )
        else:
            zero_move_halves += 1
            # Systemic failure circuit breaker: if BOTH halves at depth 0 moved 0 orders
            # (or 4+ orders are already isolated with 0 progress), abort immediately so
            # remaining healthy batches don't get starved into a 15m rc=124 timeout.
            if depth == 0 and zero_move_halves >= 2:
                print(
                    f"[ISOLATE_ABORT] {batch_name}: 0 orders moved across both halves "
                    f"(likely systemic OMSGuru/channel failure on {len(ids_list)} order(s)); "
                    "aborting isolation so remaining batches can run.",
                    flush=True,
                )
                return moved_total
            if depth > 0 and len(skipped_bad) >= 4 and moved_total == 0:
                print(
                    f"[ISOLATE_ABORT] {batch_name}: {len(skipped_bad)} order(s) isolated with 0 moved at depth {depth}; "
                    "aborting further binary splits in this branch.",
                    flush=True,
                )
                return moved_total
            moved_total += _isolate_stuck_subset(
                page, list_url, action_value, batch_id, batch_name, chunk_present, skipped_bad, depth + 1
            )
    return moved_total


def _sync_selected_orders_and_recheck(
    page: Page,
    batch_id: str,
    batch_name: str,
    list_url: str,
    max_attempts: int = 2,
) -> dict[str, Any]:
    """Run bounded 'Sync Selected Orders' attempts for stuck New orders and re-check batch status."""
    latest_det: dict[str, Any] = {}
    latest_stat = ""
    for attempt in range(1, max(1, max_attempts) + 1):
        try:
            page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(800)
            sync_cnt = _select_rows_and_bulk_action(page, "Sync Selected Orders")
            if sync_cnt > 0:
                wait_ms = (10 + attempt * 5) * 1000
                print(
                    f"[SYNC_RECOVERY] Attempt {attempt}/{max_attempts}: "
                    f"Submitted 'Sync Selected Orders' for {sync_cnt} order(s) in {batch_name}; polling {wait_ms // 1000}s..."
                )
                page.wait_for_timeout(wait_ms)
        except Exception as sync_exc:
            print(f"[SYNC_RECOVERY] Attempt {attempt}/{max_attempts} skipped ({sync_exc})")
        try:
            latest_det = _read_batch_details(page, batch_id)
        except Exception:
            latest_det = {}
        try:
            latest_stat = _read_batch_status(page, batch_id)
        except Exception:
            latest_stat = ""
        rem_new = set(latest_det.get("newShipmentIds") or [])
        if not rem_new and re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", latest_stat, re.I):
            return {"reconciled": True, "details": latest_det, "status": latest_stat, "attempts": attempt}
    return {"reconciled": False, "details": latest_det, "status": latest_stat, "attempts": max_attempts}


def _bulk_submit_until_settled(
    page: Page,
    list_url: str,
    action_value: str,
    batch_id: str,
    batch_name: str,
    stop_no_pending_regex: str,
    max_wait_sec: int = 22,
    skipped_out: list[str] | None = None,
) -> tuple[int, str]:
    """Run bulk action across pages, isolating bad orders if a whole picklist stalls."""
    submitted_ids: set[str] = set()
    latest_status = ""
    prev_ids: set[str] | None = None
    skipped_bad: list[str] = skipped_out if skipped_out is not None else []

    for _pass in range(10):
        page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(1200)
        _maximize_page_size(page)
        cur_ids = set(
            page.evaluate(
                """() => Array.from(document.querySelectorAll('input.orders_cb_select'))
                  .map(el => (el.value || '').trim()).filter(Boolean)"""
            )
        )
        if not cur_ids:
            break
        if prev_ids is not None and cur_ids == prev_ids:
            print(f"Stopping '{action_value}' for {batch_name}: same {len(cur_ids)} order(s) stayed stuck.")
            break
        prev_ids = cur_ids

        cnt = _select_rows_and_bulk_action(page, action_value, skipped_out=skipped_bad)
        if cnt == 0:
            break
        submitted_ids.update(cur_ids)
        print(f"Submitted '{action_value}' for {cnt} order(s) in batch {batch_name} (pass {_pass + 1}); polling...")

        deadline = time.time() + max_wait_sec
        proc_deadline = time.time() + max(max_wait_sec, 180)
        settled = False
        while time.time() < proc_deadline:
            page.wait_for_timeout(1500)
            latest_status = _read_batch_status(page, batch_id)
            if not re.search(stop_no_pending_regex, latest_status, re.I):
                settled = True
                break
            is_actively_processing = bool(re.search(r"\b(?:Processing|In Progress)\s*:\s*[1-9]", latest_status, re.I))
            if not is_actively_processing and time.time() >= deadline:
                break
        if not settled:
            # Avoid burning minutes retrying orders that OMSGuru cannot move on pass 1
            page.goto(list_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(800)
            after_ids = set(
                page.evaluate(
                    """() => Array.from(document.querySelectorAll('input.orders_cb_select'))
                      .map(el => (el.value || '').trim()).filter(Boolean)"""
                )
            )
            if not (cur_ids - after_ids):
                if action_value == "Pack Orders":
                    rec = _sync_selected_orders_and_recheck(page, batch_id, batch_name, list_url, max_attempts=2)
                    if rec.get("status"):
                        latest_status = rec["status"]
                    if rec.get("reconciled"):
                        print(f"[SYNC_RECOVERY] {batch_name} reconciled via Sync Selected Orders; skipping retry.")
                        break
                # If >=2 orders all failed together, binary-split to isolate and skip any 1 poison order
                if len(cur_ids) >= 2:
                    print(f"[RECOVERY] 0/{len(cur_ids)} moved for '{action_value}' in {batch_name}; isolating bad order(s)...")
                    moved_via_split = _isolate_stuck_subset(
                        page, list_url, action_value, batch_id, batch_name, sorted(cur_ids), skipped_bad
                    )
                    if moved_via_split > 0:
                        latest_status = _read_batch_status(page, batch_id)
                        continue
                print(f"Orders unchanged after '{action_value}' in {batch_name} — proceeding without retry loop.")
                break

    if not latest_status:
        latest_status = _read_batch_status(page, batch_id)
    return len(submitted_ids), latest_status


def _extract_ids_in_pdf(
    pdf_path: Path,
    candidate_sids: set[str],
    sid_to_order_id: dict[str, str] | None = None,
) -> tuple[bool, set[str], set[str]]:
    """Return (has_searchable_text, matched_sids_or_order_ids, pure_sid_matches) for a saved PDF."""
    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf" or not candidate_sids:
        return False, set(), set()
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(pdf_path.read_bytes()))
        full_txt = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        if not full_txt.strip():
            return False, set(), set()
        pure_sids = {sid for sid in candidate_sids if sid in full_txt}
        found = set(pure_sids)
        if sid_to_order_id:
            for sid in candidate_sids:
                oid = sid_to_order_id.get(sid, "")
                if oid and oid in full_txt:
                    found.add(sid)
        return True, found, pure_sids
    except Exception:
        return False, set(), set()


_INVOICE_NUM_RE = re.compile(
    r"\bInvoice\s*(?:Number|No\.?)\s*[:#-]?\s*([A-Z0-9][A-Z0-9\-/]{4,})",
    re.I,
)
_ORDER_NUM_RE = re.compile(
    r"\bOrder\s*(?:Number|No\.?|ID)\s*[:#-]?\s*(\d{3}-\d{7}-\d{7}|[A-Z0-9][A-Z0-9\-/]{6,})",
    re.I,
)


def extract_unique_doc_ids(texts: list[str], *, kind: str = "invoice") -> set[str]:
    """Extract unique Invoice Number (or Order Number) IDs across pages without double-counting overflow headers."""
    pat = _INVOICE_NUM_RE if kind == "invoice" else _ORDER_NUM_RE
    found: set[str] = set()
    for txt in texts or []:
        if not txt:
            continue
        for m in pat.finditer(txt):
            val = m.group(1).strip().strip(":#-").upper()
            if val and val not in ("NUMBER", "DATE", "DETAILS", "VALUE", "AMOUNT", "NO"):
                found.add(val)
    return found


def verify_label_invoice_id_match(
    *,
    label_texts: list[str],
    invoice_texts: list[str],
    expected_orders: int,
    label_pages: int,
    invoice_pages: int,
) -> dict[str, Any]:
    """Multi-page-safe label vs invoice verification using Invoice Number -> Order Number -> floor page fallback."""
    exp = max(1, int(expected_orders or 0))
    lbl_pg = int(label_pages or 0)
    inv_pg = int(invoice_pages or 0)

    if lbl_pg < exp:
        return {
            "ok": False,
            "mode": "page_floor",
            "missing_ids": [],
            "matched_count": 0,
            "label_ids": [],
            "invoice_ids": [],
            "summary": f"MISMATCH: {lbl_pg} lbl < expected {exp} ({inv_pg} inv pg)",
        }
    if inv_pg < exp:
        return {
            "ok": False,
            "mode": "page_floor",
            "missing_ids": [],
            "matched_count": 0,
            "label_ids": [],
            "invoice_ids": [],
            "summary": f"MISMATCH: {inv_pg} inv pg < expected {exp} ({lbl_pg} lbl)",
        }

    lbl_inv_ids = extract_unique_doc_ids(label_texts, kind="invoice")
    inv_inv_ids = extract_unique_doc_ids(invoice_texts, kind="invoice")
    if lbl_inv_ids and inv_inv_ids:
        missing = sorted(lbl_inv_ids - inv_inv_ids)
        matched = sorted(lbl_inv_ids & inv_inv_ids)
        ok = (not missing) and (len(matched) >= exp)
        summary = (
            f"{lbl_pg} lbl, {len(matched)} inv docs ({inv_pg} pg)"
            if ok
            else f"MISMATCH: missing Invoice Number(s) {missing} (matched {len(matched)}/{exp}, {inv_pg} inv pg)"
        )
        return {
            "ok": ok,
            "mode": "invoice_number",
            "missing_ids": missing,
            "matched_count": len(matched),
            "label_ids": sorted(lbl_inv_ids),
            "invoice_ids": sorted(inv_inv_ids),
            "summary": summary,
        }

    lbl_ord_ids = extract_unique_doc_ids(label_texts, kind="order")
    inv_ord_ids = extract_unique_doc_ids(invoice_texts, kind="order")
    if lbl_ord_ids and inv_ord_ids:
        missing = sorted(lbl_ord_ids - inv_ord_ids)
        matched = sorted(lbl_ord_ids & inv_ord_ids)
        ok = (not missing) and (len(matched) >= exp)
        summary = (
            f"{lbl_pg} lbl, {len(matched)} inv docs ({inv_pg} pg)"
            if ok
            else f"MISMATCH: missing Order Number(s) {missing} (matched {len(matched)}/{exp}, {inv_pg} inv pg)"
        )
        return {
            "ok": ok,
            "mode": "order_number",
            "missing_ids": missing,
            "matched_count": len(matched),
            "label_ids": sorted(lbl_ord_ids),
            "invoice_ids": sorted(inv_ord_ids),
            "summary": summary,
        }

    # Unparseable / scanned PDF fallback: floor page counts (already verified >= exp above)
    return {
        "ok": True,
        "mode": "page_floor_fallback",
        "missing_ids": [],
        "matched_count": exp,
        "label_ids": [],
        "invoice_ids": [],
        "summary": f"{lbl_pg} lbl, {inv_pg} inv pg (floor fallback OK)",
    }


def run_flipkart_split_fallback(
    order_id: str,
    target_shipment_ids: list[str],
    *,
    session_path: Path | None = None,
    download_dir: Path | None = None,
    client: Any = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run safe Flipkart Direct fallback strictly scoped to unaccepted split shipmentIds."""
    from fk_split_handler import process_flipkart_split_shipments

    sess = session_path or (SCRAPER_DIR / "flipkart_session_slim.json")
    dl = download_dir or (ROOT_DIR / "Data_and_CSVs" / "TO_PRINT")
    return process_flipkart_split_shipments(
        order_id,
        target_shipment_ids,
        session_path=sess,
        download_dir=dl,
        client=client,
        dry_run=dry_run,
    )


def batch_alias_tokens(batch_id: str = "", batch_display: str = "") -> set[str]:
    """Return normalized match tokens for a batch (numeric id, full name, and short B<N> alias)."""
    tokens: set[str] = set()
    bid = str(batch_id or "").strip().lower()
    bdisp = str(batch_display or "").strip().lower()
    if bid:
        tokens.add(bid)
    if bdisp:
        tokens.add(bdisp)
        m_num = re.search(r"-(\d+)$", bdisp)
        if m_num:
            tokens.add(f"b{m_num.group(1)}")
        m_b = re.fullmatch(r"b(\d+)", bdisp)
        if m_b:
            tokens.add(f"b{m_b.group(1)}")
    return tokens


def should_trigger_channel_fallback(
    *,
    expected_orders: int,
    label_pages: int,
    invoice_pages: int,
    missing_order_ids: list[str] | set[str] | None = None,
) -> bool:
    """Trigger channel fallback on any partial mismatch (saved_pages < expected_orders) or missing IDs."""
    exp = max(0, int(expected_orders or 0))
    if missing_order_ids:
        return True
    if exp > 0 and (int(label_pages or 0) < exp or int(invoice_pages or 0) < exp):
        return True
    return False


def dispatch_partial_mismatch_fallback(
    *,
    channel_label: str,
    batch_name: str,
    expected_orders: int,
    label_pages: int,
    invoice_pages: int,
    missing_order_ids: list[str],
    fallback_fn: Any = None,
) -> dict[str, Any]:
    """Invoke channel fallback for non-Flex partial mismatches (e.g., Flipkart 1/3 -> fetch remaining 2)."""
    missing = sorted({str(x).strip() for x in (missing_order_ids or []) if str(x).strip()})
    if not should_trigger_channel_fallback(
        expected_orders=expected_orders,
        label_pages=label_pages,
        invoice_pages=invoice_pages,
        missing_order_ids=missing,
    ):
        return {"triggered": False, "saved_paths": [], "missing_order_ids": []}
    print(
        f"[CHANNEL_FALLBACK] {channel_label} batch {batch_name}: "
        f"saved {label_pages} lbl / {invoice_pages} inv vs {expected_orders} expected; "
        f"triggering fallback for missing IDs={missing}",
        flush=True,
    )
    fn = fallback_fn
    if fn is None:
        try:
            from platform_fallback import run_platform_fallback
            fn = run_platform_fallback
        except Exception as imp_exc:
            return {"triggered": True, "saved_paths": [], "missing_order_ids": missing, "error": str(imp_exc)}
    ch_key = (
        "FK" if "flipkart" in channel_label.lower()
        else ("DF" if "df" in channel_label.lower()
              else ("FC" if "firstcry" in channel_label.lower() or channel_label.lower() == "fc" else channel_label))
    )
    try:
        res = fn(
            channel=ch_key,
            order_ids=missing,
            batch_name=batch_name,
            error_reason=f"partial_mismatch:{label_pages}lbl_{invoice_pages}inv_of_{expected_orders}",
            missing_count=max(int(expected_orders or 0) - int(label_pages or 0), 1),
        )
        if not isinstance(res, dict):
            res = {}
        return {
            "triggered": True,
            "saved_paths": list(res.get("saved_paths") or res.get("recovered_files") or []),
            "missing_order_ids": missing,
            "result": res,
        }
    except Exception as exc:
        print(f"[WARN] Channel fallback failed on {channel_label} {batch_name}: {exc}", flush=True)
        return {"triggered": True, "saved_paths": [], "missing_order_ids": missing, "error": str(exc)}


def should_emit_error_ntfy(
    *,
    is_ok: bool,
    silent_retry: bool = False,
    auto_reconciled: bool = False,
    invoice_only_missing_label: bool = False,
    auth_or_captcha: bool = False,
    awb_mismatch: bool = False,
    zero_docs_post_reconcile: bool = False,
) -> bool:
    """Gate ntfy error notifications on final settled state; always alert on real failures."""
    if is_ok:
        return False
    if invoice_only_missing_label or auth_or_captcha or awb_mismatch or zero_docs_post_reconcile:
        return True
    if silent_retry or auto_reconciled:
        return False
    return True


def _read_doc_texts_safe(paths: list[Path]) -> list[str]:
    """Best-effort text extraction for PDFs and HTML/ZPL label files; empty strings on unreadable/binary stubs."""
    texts: list[str] = []
    for p in paths:
        try:
            suf = p.suffix.lower()
            if suf == ".pdf":
                from pypdf import PdfReader  # type: ignore

                reader = PdfReader(io.BytesIO(p.read_bytes()))
                for pg in reader.pages:
                    texts.append(pg.extract_text() or "")
            elif suf in (".html", ".htm", ".txt", ".zpl"):
                texts.append(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            texts.append("")
    return texts


def verify_invoice_and_label_files(
    saved_files: list[Path],
    expected_count: int,
    *,
    label_pages: int = 0,
    invoice_pages: int = 0,
) -> dict[str, Any]:
    """Strict doc verification gate: never allow invoice-only (0 labels) to pass or auto-resolve."""
    nonempty_lbl_files = []
    nonempty_inv_files = []
    lbl_paths: list[Path] = []
    inv_paths: list[Path] = []
    for fpath in saved_files or []:
        try:
            p = Path(fpath)
            if not p.exists() or p.stat().st_size <= 0:
                continue
        except OSError:
            continue
        nm = p.name.lower()
        if "packing_slip" in nm:
            # Merged 1-PDF packing slip packs both label + invoice per shipment
            nonempty_lbl_files.append(p.name)
            nonempty_inv_files.append(p.name)
            lbl_paths.append(p)
            inv_paths.append(p)
        elif "label" in nm or "shippingzpl" in nm:
            nonempty_lbl_files.append(p.name)
            lbl_paths.append(p)
        elif "invoice" in nm:
            nonempty_inv_files.append(p.name)
            inv_paths.append(p)
    expected_min = max(1, int(expected_count or 0))
    lbl_ok = bool(nonempty_lbl_files) and int(label_pages or 0) >= expected_min
    inv_ok = bool(nonempty_inv_files) and int(invoice_pages or 0) >= expected_min
    # Multi-page invoices (1 order = 2 invoice pages) make invoice_pages > label_pages;
    # only flag invoice_only_missing_label when labels are actually short of expected_count (or missing/0).
    labels_short = (
        not nonempty_lbl_files
        or int(label_pages or 0) == 0
    )
    invoice_only_missing_label = (
        (bool(nonempty_inv_files) or int(invoice_pages or 0) >= 1)
        and labels_short
    )
    id_match: dict[str, Any] = {"ok": True, "mode": "skipped", "missing_ids": [], "summary": ""}
    if lbl_ok and inv_ok and not invoice_only_missing_label:
        id_match = verify_label_invoice_id_match(
            label_texts=_read_doc_texts_safe(lbl_paths),
            invoice_texts=_read_doc_texts_safe(inv_paths),
            expected_orders=expected_min,
            label_pages=int(label_pages or 0),
            invoice_pages=int(invoice_pages or 0),
        )
    return {
        "ok": lbl_ok and inv_ok and not invoice_only_missing_label and bool(id_match.get("ok", True)),
        "label_files": nonempty_lbl_files,
        "invoice_files": nonempty_inv_files,
        "label_pages": int(label_pages or 0),
        "invoice_pages": int(invoice_pages or 0),
        "invoice_only_missing_label": invoice_only_missing_label,
        "id_match": id_match,
    }


def _audit_and_recover_docs(
    *,
    channel_label: str,
    batch_name: str,
    expected_orders: int,
    saved_files: list[Path],
    oms_short: int,
    oms_shipment_ids: set[str],
    run_tag: str,
    date_ist: str,
    target_drive_dir: Path,
    oms_new_shipment_ids: set[str] | None = None,
    oms_sid_to_order_id: dict[str, str] | None = None,
    emit_packet: bool = True,
) -> dict[str, Any]:
    """Verify saved label/invoice docs per Shipment ID, fallback to Seller Flex if short, and emit immutable TO_PRINT delta packets."""
    counts = count_saved_docs(saved_files)
    lbl_pg = counts["label_pages"]
    inv_pg = counts["invoice_pages"]
    sf_note = ""
    sf_errors: list[str] = []
    new_sids = set(oms_new_shipment_ids or set())
    sid_oid_map = dict(oms_sid_to_order_id or {})
    final_expected = expected_orders + oms_short

    # Exact per-SID inspection on searchable PDFs so multi-box (2 pages for 1 order) cannot mask missing orders,
    # and 1 missing label does NOT trigger redundant downloads of all 25 shipments.
    found_lbl_sids: set[str] = set()
    found_inv_sids: set[str] = set()
    pure_inv_sids: set[str] = set()
    lbl_text_ok = False
    inv_text_ok = False
    if oms_shipment_ids:
        for fpath in saved_files:
            nm = fpath.name.lower()
            is_inv_doc = "invoice" in nm and "label" not in nm
            is_pack_slip = "packing_slip" in nm
            has_txt, sids_in_f, pure_in_f = _extract_ids_in_pdf(
                fpath,
                oms_shipment_ids,
                sid_to_order_id=(sid_oid_map if (is_inv_doc or is_pack_slip) else None),
            )
            if not has_txt:
                continue
            if "shippinglabel" in nm or ("label" in nm and "invoice" not in nm):
                lbl_text_ok = True
                found_lbl_sids |= sids_in_f
            elif is_inv_doc:
                inv_text_ok = True
                found_inv_sids |= sids_in_f
                pure_inv_sids |= pure_in_f
            elif is_pack_slip:
                lbl_text_ok = True
                inv_text_ok = True
                found_lbl_sids |= sids_in_f
                found_inv_sids |= sids_in_f
                pure_inv_sids |= pure_in_f

    missing_lbl_sids: set[str] = (
        (oms_shipment_ids - found_lbl_sids)
        if (lbl_text_ok and oms_shipment_ids and found_lbl_sids)
        else (set(oms_shipment_ids) if (oms_shipment_ids and lbl_pg < max(1, final_expected)) else set())
    )
    if (
        inv_pg >= max(1, final_expected)
        and oms_shipment_ids
        and (
            not sid_oid_map
            or (len(pure_inv_sids) < 0.25 * len(oms_shipment_ids) and len(found_inv_sids) < 0.25 * len(oms_shipment_ids))
        )
    ):
        # Flex bulk Invoices.pdf often omits Shipment IDs; avoid incidental pure-SID matches forcing Seller Flex invoice recovery
        missing_inv_sids = set()
    else:
        missing_inv_sids = (
            (oms_shipment_ids - found_inv_sids)
            if (inv_text_ok and oms_shipment_ids and found_inv_sids)
            else (set(oms_shipment_ids) if (oms_shipment_ids and inv_pg < max(1, final_expected)) else set())
        )

    is_flex = "flex" in channel_label.lower()
    # Multi-page invoices can make inv_pg > lbl_pg even when every order has a label.
    invoice_only_gap = inv_pg >= 1 and (
        lbl_pg == 0 or (final_expected > 0 and lbl_pg < final_expected) or (final_expected <= 0 and lbl_pg < inv_pg)
    )
    needs_sf_fallback = is_flex and (
        invoice_only_gap
        or (
            batch_name.upper().startswith("P")
            and (
                oms_short > 0
                or bool(new_sids)
                or bool(missing_lbl_sids)
                or bool(missing_inv_sids)
                or lbl_pg < max(1, final_expected)
                or inv_pg < max(1, final_expected)
            )
        )
    )
    if needs_sf_fallback:
        print(
            f"Audit detected mismatch/Short/New on {batch_name}: oms_orders={expected_orders}, oms_short={oms_short}, "
            f"new_sids={sorted(new_sids)}, missing_lbl={sorted(missing_lbl_sids)}, missing_inv={sorted(missing_inv_sids)}, "
            f"labels={lbl_pg}, invoices={inv_pg}. Fetching missing docs from Seller Flex..."
        )
        sf_kwargs = dict(
            picklist_name=batch_name,
            oms_shipment_ids=oms_shipment_ids,
            oms_label_pages=lbl_pg,
            oms_invoice_pages=inv_pg,
            channel_label=channel_label,
            run_tag=run_tag,
            date_ist=date_ist,
            direct_missing_sids=new_sids,
            missing_label_sids=missing_lbl_sids if (lbl_text_ok or inv_text_ok or not oms_shipment_ids) else None,
            missing_invoice_sids=missing_inv_sids if (lbl_text_ok or inv_text_ok or not oms_shipment_ids) else None,
        )
        sf_res: dict[str, Any] = {}
        try:
            import asyncio
            import concurrent.futures

            in_running_loop = False
            try:
                asyncio.get_running_loop()
                in_running_loop = True
            except RuntimeError:
                in_running_loop = False

            if in_running_loop:
                # Avoid "Playwright Sync API inside the asyncio loop" when OMSGuru shared_ctx is still open
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as _ex:
                    sf_res = _ex.submit(fetch_missing_sellerflex_docs, **sf_kwargs).result()
            else:
                sf_res = fetch_missing_sellerflex_docs(**sf_kwargs)
        except Exception as sf_exc:
            print(f"[WARN] Seller Flex fallback failed on {batch_name} ({sf_exc}); continuing with OMSGuru docs.")
            sf_res = {"errors": [str(sf_exc)]}
        if sf_res.get("sf_total", 0) > 0:
            final_expected = max(final_expected, int(sf_res["sf_total"]))
        if sf_res.get("saved_paths"):
            saved_files.extend(sf_res["saved_paths"])
            counts = count_saved_docs(saved_files)
            lbl_pg = counts["label_pages"]
            inv_pg = counts["invoice_pages"]
            sf_note = (
                f" Seller Flex fallback fetched +{sf_res.get('fetched_labels', 0)} label(s)/"
                f"+{sf_res.get('fetched_invoices', 0)} invoice(s)."
            )
        sf_errors = list(sf_res.get("errors") or [])
    elif not is_flex and should_trigger_channel_fallback(
        expected_orders=final_expected,
        label_pages=lbl_pg,
        invoice_pages=inv_pg,
        missing_order_ids=sorted(missing_lbl_sids | missing_inv_sids),
    ):
        fb_missing = sorted(
            {sid_oid_map.get(s, s) for s in (missing_lbl_sids | missing_inv_sids)}
        )
        fb_res = dispatch_partial_mismatch_fallback(
            channel_label=channel_label,
            batch_name=batch_name,
            expected_orders=final_expected,
            label_pages=lbl_pg,
            invoice_pages=inv_pg,
            missing_order_ids=fb_missing,
        )
        if fb_res.get("saved_paths"):
            saved_files.extend(Path(p) for p in fb_res["saved_paths"])
            counts = count_saved_docs(saved_files)
            lbl_pg = counts["label_pages"]
            inv_pg = counts["invoice_pages"]

    # Compact trailing single-footer orphan pages on Tax Invoices before emitting to TO_PRINT/
    _t_comp = time.time()
    compacted_total = 0
    for fpath in saved_files:
        nm = fpath.name.lower()
        if fpath.suffix.lower() == ".pdf" and ("invoice" in nm or "packing_slip" in nm) and "label" not in nm:
            comp_res = compact_orphan_invoice_pages(fpath)
            compacted_total += int(comp_res.get("compacted_pairs") or 0)
    print(f"[TIMING] compact_orphan_invoice_pages({batch_name}) took {time.time() - _t_comp:.1f}s (compacted={compacted_total})")
    if compacted_total > 0:
        counts = count_saved_docs(saved_files)
        lbl_pg = counts["label_pages"]
        inv_pg = counts["invoice_pages"]

    delta_info: dict[str, Any] = {}
    delta_note = ""
    delta_err = ""
    if emit_packet:
        _t_emit = time.time()
        try:
            delta_info = emit_delta_print_packet(
                channel_name=channel_label,
                raw_paths=saved_files,
                date_ist=date_ist,
                run_tag=run_tag,
            )
            print(f"[TIMING] emit_delta_print_packet({batch_name}) took {time.time() - _t_emit:.1f}s")
            em_paths = list(delta_info.get("emitted_files") or [])
            to_print_dir = Path(delta_info.get("to_print_dir") or (target_drive_dir.parent.parent / "TO_PRINT"))
            if em_paths:
                _t_m = time.time()
                to_print_dir.mkdir(parents=True, exist_ok=True)
                # Option D: save immutable per-picklist/batch PDFs directly into TO_PRINT/ (zero auto re-merge)
                hhmm_now = datetime.now(IST).strftime("%H%M")
                moved_paths: list[Path] = []
                for em_p in em_paths:
                    em_low = em_p.name.lower()
                    if "firstcry" in channel_label.lower() and "invoice" in em_low:
                        filter_firstcry_invoices(em_p)
                    if ("invoice" in em_low or "packing_slip" in em_low) and "label" not in em_low:
                        compact_orphan_invoice_pages(em_p)
                    pg_cnt = 0
                    try:
                        import pymupdf as _fitz  # type: ignore
                        _d = _fitz.open(str(em_p))
                        pg_cnt = len(_d)
                        _d.close()
                    except Exception:
                        pg_cnt = int(delta_info.get("label_pages" if "label" in em_low else "invoice_pages") or 0)
                    kind_tok = "Labels" if "label" in em_low else "Invoices"
                    clean_name = format_clean_packet_name(
                        channel_name=channel_label,
                        kind=kind_tok,
                        pages=pg_cnt,
                        batch_name=batch_name or "",
                        hhmm=hhmm_now,
                        dest_dir=to_print_dir,
                    )
                    dest_p = to_print_dir / clean_name
                    os.replace(str(em_p), str(dest_p))
                    moved_paths.append(dest_p)
                delta_info["emitted_files"] = moved_paths
                try:
                    sync_print_queue_manifest(date_ist, force=True)
                except Exception as pq_exc:
                    print(f"[WARN] print_queue manifest sync skipped ({pq_exc})")
                print(f"[TIMING] post_emit_compact_and_save_picklist({batch_name}) took {time.time() - _t_m:.1f}s")
            em_names = [p.name for p in (delta_info.get("emitted_files") or [])]
            skip_n = int(delta_info.get("skipped_duplicate_pages") or 0)
            if em_names:
                delta_note = (
                    f" TO_PRINT (+{delta_info.get('label_pages', 0)} lbl/+{delta_info.get('invoice_pages', 0)} inv"
                    + (f", skipped {skip_n} dup" if skip_n else "")
                    + f"): {', '.join(em_names)}."
                )
            else:
                delta_note = f" TO_PRINT: 0 new docs (skipped {skip_n} already emitted)."
            print(delta_note.strip())
        except Exception as emit_exc:
            delta_err = str(emit_exc)
            delta_note = f" TO_PRINT ERROR: {delta_err}"
            print(f"ERROR: delta TO_PRINT packet failed ({emit_exc})")

    drive_mounted = is_cloud_drive_mounted()
    drive_warn = "" if drive_mounted else " WARNING: Google Drive unmounted — saved locally only!"

    doc_gate = verify_invoice_and_label_files(
        saved_files,
        final_expected,
        label_pages=lbl_pg,
        invoice_pages=inv_pg,
    )
    invoice_only_missing_label = bool(doc_gate["invoice_only_missing_label"])
    docs_ok = (
        final_expected > 0
        and len(saved_files) > 0
        and bool(doc_gate["ok"])
        and lbl_pg >= final_expected
        and inv_pg >= final_expected
        and not sf_errors
        and not delta_err
        and not (missing_lbl_sids and not sf_res.get("saved_paths") if needs_sf_fallback and lbl_text_ok and found_lbl_sids else False)
    )
    audit_summary = (
        f"Verified {lbl_pg}/{final_expected} label(s), {inv_pg} invoice pg(s)."
        if docs_ok
        else (
            f"invoice_only_missing_label: {inv_pg} inv / {lbl_pg} lbl (expected {final_expected})"
            if invoice_only_missing_label
            else f"MISMATCH: Expected {final_expected} order(s), saved {lbl_pg} label pg(s) & {inv_pg} invoice pg(s)!"
        )
    )
    if sf_errors:
        audit_summary += f" Errors: {'; '.join(sf_errors[:2])}"
    return {
        "ok": docs_ok and drive_mounted,
        "expected": final_expected,
        "label_pages": lbl_pg,
        "invoice_pages": inv_pg,
        "invoice_only_missing_label": invoice_only_missing_label,
        "summary": audit_summary + sf_note + delta_note + drive_warn,
        "saved_files": saved_files,
        "target_drive_dir": target_drive_dir,
        "drive_mounted": drive_mounted,
        "delta": delta_info,
    }


def _get_notification_links(page: Page) -> list[dict[str, str]]:
    page.goto(f"{OMS_BASE}/notifications", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('table tbody tr, .list-group-item')).slice(0, 20).map(row => {
          const a = row.querySelector('a[href*="/orders/download/"]');
          return {
            txt: (row.innerText || '').replace(/\\s+/g, ' ').trim(),
            href: a ? (a.getAttribute('href') || '') : ''
          };
        }).filter(x => x.href)"""
    )


BATCH_STATE_OBJECT_NAME = "oms_batch_state.json"
S3_RETRY_DELAYS: tuple[int, ...] = (2, 5, 10, 20, 30)
PER_BATCH_TIMEOUT_SEC = 300.0
_BATCH_STATE_CACHE: dict[str, dict[str, Any]] = {}


def is_transient_download_error(exc_or_msg: Exception | str) -> bool:
    """Return True for retryable DNS/TCP/S3/socket blips (ENOTFOUND, WinError 10054, TimeoutError, etc.)."""
    msg = str(exc_or_msg or "").lower()
    return any(
        tok in msg
        for tok in (
            "enotfound",
            "getaddrinfo",
            "10054",
            "forcibly closed",
            "econnreset",
            "econnaborted",
            "etimedout",
            "timeouterror",
            "timeout",
            "network_changed",
            "connection reset",
            "server disconnected",
            "eof",
        )
    )


def _retry_with_backoff(
    fn: Any,
    *,
    delays: tuple[int, ...] = S3_RETRY_DELAYS,
    label: str = "download",
    sleep_fn: Any = time.sleep,
) -> Any:
    """Execute `fn()` with up to `len(delays)` attempts (exponential backoff on transient errors)."""
    last_exc: Exception | None = None
    total = len(delays)
    for idx in range(total):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if not is_transient_download_error(exc) or idx + 1 >= total:
                raise
            wait_s = delays[idx]
            print(
                f"[WARN] Transient {label} error on attempt {idx + 1}/{total} "
                f"({str(exc)[:140]}); retrying in {wait_s}s...",
                flush=True,
            )
            sleep_fn(wait_s)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"{label} failed after {total} attempts")


def _goto_queue_doc_download(page: Page, url: str, *, delays: tuple[int, ...] = S3_RETRY_DELAYS) -> None:
    """Navigate to OMSGuru queueDocumentDownload URL with 5-attempt backoff."""
    _retry_with_backoff(
        lambda: page.goto(url, wait_until="domcontentloaded", timeout=35000),
        delays=delays,
        label="queueDocumentDownload",
    )


def load_batch_state(client: Any = None) -> dict[str, dict[str, Any]]:
    """Load persisted per-batch phase state from `bot-sessions/oms_batch_state.json`."""
    try:
        from amazon_session_store import BUCKET_NAME, _get_supabase_client

        sb = client or _get_supabase_client()
        if sb is None:
            return dict(_BATCH_STATE_CACHE)
        raw = sb.storage.from_(BUCKET_NAME).download(BATCH_STATE_OBJECT_NAME)
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            _BATCH_STATE_CACHE.clear()
            for k, v in data.items():
                if isinstance(v, dict):
                    _BATCH_STATE_CACHE[str(k)] = v
    except Exception:
        pass
    return dict(_BATCH_STATE_CACHE)


def save_batch_state(state: dict[str, dict[str, Any]], client: Any = None) -> None:
    """Persist per-batch phase state to `bot-sessions/oms_batch_state.json` (trimmed to last 200 entries)."""
    items = sorted(
        state.items(),
        key=lambda kv: str((kv[1] or {}).get("updated_at") or ""),
        reverse=True,
    )[:200]
    trimmed = dict(items)
    _BATCH_STATE_CACHE.clear()
    _BATCH_STATE_CACHE.update(trimmed)
    try:
        from amazon_session_store import BUCKET_NAME, _get_supabase_client

        sb = client or _get_supabase_client()
        if sb is None:
            return
        sb.storage.from_(BUCKET_NAME).upload(
            BATCH_STATE_OBJECT_NAME,
            json.dumps(trimmed).encode("utf-8"),
            {"content-type": "application/json", "upsert": "true"},
        )
    except Exception as exc:
        print(f"[WARN] Could not persist oms_batch_state.json: {type(exc).__name__}: {exc}", flush=True)


def get_batch_phase(batch_id: str, client: Any = None) -> str:
    bid = str(batch_id or "").strip()
    if not bid:
        return ""
    state = load_batch_state(client=client)
    return str((state.get(bid) or {}).get("phase") or "").strip().lower()


def set_batch_phase(
    batch_id: str,
    phase: str,
    *,
    batch_name: str = "",
    channel: str = "",
    client: Any = None,
) -> None:
    bid = str(batch_id or "").strip()
    if not bid:
        return
    state = load_batch_state(client=client)
    state[bid] = {
        "phase": str(phase or "").strip().lower(),
        "batch_name": batch_name or (state.get(bid) or {}).get("batch_name") or "",
        "channel": channel or (state.get(bid) or {}).get("channel") or "",
        "updated_at": now_ist().isoformat(),
    }
    save_batch_state(state, client=client)


def _start_heartbeat_ticker(jr: Any, interval_sec: float = 30.0) -> tuple[Any, Any]:
    """Start a daemon thread emitting `heartbeat(jr)` every `interval_sec` during multi-batch runs."""
    import threading

    stop_ev = threading.Event()

    def _run() -> None:
        while not stop_ev.wait(interval_sec):
            try:
                heartbeat(jr)
            except Exception:
                pass

    t = threading.Thread(target=_run, daemon=True, name="oms-hb-ticker")
    t.start()
    return stop_ev, t


def _download_packing_docs(
    ctx: Any,
    page: Page,
    prev_hrefs: set[str],
    channel_label: str,
    batch_name: str,
    run_tag: str,
    wait_sec: int = 45,
    channel_keywords: list[str] | None = None,
    sids: list[str] | None = None,
) -> list[Path]:
    saved_paths: list[Path] = []
    deadline = time.time() + wait_sec
    target_href = ""
    fallback_href = ""
    kw_list = [k.lower() for k in (channel_keywords or []) if k]

    while time.time() < deadline:
        links = _get_notification_links(page)
        for item in links:
            href = item["href"]
            txt = item["txt"].lower()
            if (
                href not in prev_hrefs
                and "exported orders" not in txt
                and "manifest" not in txt
                and "failed" not in txt
                and ("packing document" in txt or "packing doc" in txt or "label" in txt or "invoice" in txt)
            ):
                if batch_name.lower() in txt or (kw_list and any(kw in txt for kw in kw_list)):
                    target_href = href
                    break
                if not fallback_href:
                    fallback_href = href
        if target_href:
            break
        if fallback_href and time.time() > deadline - max(10, wait_sec // 3):
            target_href = fallback_href
            break
        page.wait_for_timeout(3000)

    if not target_href:
        target_href = fallback_href
    if not target_href:
        return saved_paths

    if target_href.startswith("/"):
        target_href = OMS_BASE + target_href

    resp = None
    body = b""
    last_dl_exc: Exception | None = None
    total_attempts = len(S3_RETRY_DELAYS)
    for dl_attempt in range(1, total_attempts + 1):
        try:
            resp = ctx.request.get(target_href, timeout=45000)
            if resp.status in (502, 503, 504) and dl_attempt < total_attempts:
                wait_s = S3_RETRY_DELAYS[dl_attempt - 1]
                print(
                    f"[WARN] Download HTTP {resp.status} for {target_href} "
                    f"(attempt {dl_attempt}/{total_attempts}); retrying in {wait_s}s...",
                    flush=True,
                )
                time.sleep(wait_s)
                continue
            if not resp.ok:
                raise RuntimeError(f"Download failed HTTP {resp.status} for {target_href}")
            body = resp.body()
            last_dl_exc = None
            break
        except Exception as exc:
            if not is_transient_download_error(exc) or dl_attempt >= total_attempts:
                raise
            last_dl_exc = exc
            wait_s = S3_RETRY_DELAYS[dl_attempt - 1]
            print(
                f"[WARN] Transient download error on attempt {dl_attempt}/{total_attempts} "
                f"({str(exc)[:140]}); retrying in {wait_s}s...",
                flush=True,
            )
            time.sleep(wait_s)
    if resp is None or last_dl_exc is not None:
        raise RuntimeError(f"Download failed after {total_attempts} attempts for {target_href}: {last_dl_exc}")
    cd = resp.headers.get("content-disposition", "") or ""
    m = re.search(r'filename="?([^";]+)"?', cd, re.I)
    raw_name = m.group(1).strip() if m else f"{batch_name}_packing_docs.pdf"
    day_str = now_ist().strftime("%Y-%m-%d")

    if raw_name.lower().endswith(".zip") or body[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            pdf_count = 0
            for member in zf.namelist():
                if member.endswith("/"):
                    continue
                inner_name = f"{batch_name}_{Path(member).name}"
                saved_paths.append(
                    save_channel_doc(
                        channel_label,
                        inner_name,
                        zf.read(member),
                        date_ist=day_str,
                        run_tag=run_tag,
                        batch_id=batch_name,
                        source="omsguru",
                        sids=sids,
                    )
                )
                pdf_count += 1
            if pdf_count == 0:
                saved_paths.append(
                    save_channel_doc(
                        channel_label,
                        f"{batch_name}_{raw_name}",
                        body,
                        date_ist=day_str,
                        run_tag=run_tag,
                        batch_id=batch_name,
                        source="omsguru",
                        sids=sids,
                    )
                )
    else:
        ext = Path(raw_name).suffix or ".pdf"
        clean_name = f"{batch_name}_packing_slip{ext}"
        saved_paths.append(
            save_channel_doc(
                channel_label,
                clean_name,
                body,
                date_ist=day_str,
                run_tag=run_tag,
                batch_id=batch_name,
                source="omsguru",
                sids=sids,
            )
        )

    return saved_paths


def _maximize_page_size(page: Page) -> None:
    """If OMSGuru renders a per-page limit selector, pick its largest option (e.g. 100/200) for bulk selection."""
    try:
        changed = page.evaluate(
            """() => {
              const selects = Array.from(document.querySelectorAll('select'));
              for (const sel of selects) {
                const name = (sel.name || sel.id || '').toLowerCase();
                if (!/length|limit|per_page|page_size|show/.test(name)) continue;
                const opts = Array.from(sel.options).map(o => ({ v: o.value, n: parseInt(o.value || o.text, 10) || 0 }));
                const best = opts.filter(o => o.n > 0).sort((a, b) => b.n - a.n)[0];
                if (best && sel.value !== best.v) {
                  sel.value = best.v;
                  sel.dispatchEvent(new Event('change', { bubbles: true }));
                  return true;
                }
              }
              return false;
            }"""
        )
        if changed:
            page.wait_for_timeout(1800)
    except Exception:
        pass


def _read_batch_status(page: Page, batch_id: str) -> str:
    page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1000)
    return page.evaluate(
        """() => {
          const t = (document.body?.innerText || '');
          const m = t.match(/(Ready to ship\\s*:\\s*\\d+|Packed\\s*:\\s*\\d+|Processing\\s*:\\s*\\d+|In Progress\\s*:\\s*\\d+|Cancel Init\\s*:\\s*\\d+|New\\s*:\\s*\\d+|Failed\\s*:\\s*\\d+)/ig);
          return m ? m.join(', ') : '';
        }"""
    )


def _click_bulk_action_and_confirm(
    page: Page,
    action_value: str,
    wait_ajax_sec: int = 45,
    skipped_out: list[str] | None = None,
    _allow_skip_retry: bool = True,
) -> str:
    """Click a bulk action button, confirm its NiftyModal, and wait cleanly for OMSGuru's AJAX/rwtYet completion."""
    btn = page.locator(f'input.bulkordersSelectButton[value="{action_value}"]:visible').first
    if btn.count() == 0:
        all_btns = page.locator(f'input.bulkordersSelectButton[value="{action_value}"]')
        picked = None
        for bi in range(all_btns.count()):
            cand = all_btns.nth(bi)
            try:
                if cand.is_visible():
                    picked = cand
                    break
            except Exception:
                continue
        if picked is None:
            return f"ERROR: visible bulk action button '{action_value}' not found"
        btn = picked
    modal_id = (btn.get_attribute("data-modal") or "ordersModel1").strip()
    btn.scroll_into_view_if_needed()
    btn.click(timeout=10000)
    page.wait_for_timeout(800)

    confirm_btn = page.locator(f"#{modal_id} button#confirm").first
    if confirm_btn.count() > 0:
        clicked_confirm = False
        try:
            confirm_btn.wait_for(state="visible", timeout=4000)
            confirm_btn.click(timeout=10000)
            clicked_confirm = True
        except Exception as exc:
            print(f"[WARN] Normal click on #{modal_id} button#confirm failed ({exc}); retrying force click...")
            try:
                confirm_btn.click(force=True, timeout=5000)
                clicked_confirm = True
            except Exception as exc2:
                print(f"[ERROR] Force click on #{modal_id} button#confirm also failed ({exc2})")
        if not clicked_confirm:
            return "ERROR: could not click modal confirm button"

        # Wait for OMSGuru's ShowProgress $.post + rwtYet polling (or location.reload()) so goto never aborts it
        has_progress = page.locator(f"input#ShowProgress{modal_id}").count() > 0
        if has_progress and wait_ajax_sec > 0:
            modal_msg = ""
            start_url = page.url
            ajax_deadline = time.time() + wait_ajax_sec
            saw_processing = False
            confirmed_extra = False
            while time.time() < ajax_deadline:
                page.wait_for_timeout(1200)
                try:
                    st = page.evaluate(
                        """(mid) => {
                          const m = document.getElementById(mid);
                          if (!m) return { gone: true };
                          const cls = m.className || '';
                          const title = (m.querySelector('h4.modal-title')?.innerText || '').trim();
                          const body = (m.querySelector('div.modal-body')?.innerText || '').replace(/\\s+/g, ' ').trim();
                          const closeTxt = (m.querySelector('button.md-close')?.innerText || '').trim();
                          const extForm = m.querySelector('#OrderExtraSkuDetailsForm');
                          const hasExtForm = Boolean(extForm);
                          let extReady = false;
                          let badRows = [];
                          if (extForm) {
                            const trs = Array.from(extForm.querySelectorAll('table tbody tr'));
                            for (const tr of trs) {
                              const invId = (tr.querySelector('input[name*="[id]"]')?.value || tr.id.replace('row', '') || '').trim();
                              const nums = Array.from(tr.querySelectorAll('input[type="number"]'));
                              const isBad = nums.some(n => !(parseFloat(n.value || '0') > 0));
                              if (isBad && invId) {
                                const ordTxt = (tr.querySelector('a')?.innerText || '').trim();
                                badRows.push({ invId, desc: ordTxt || invId });
                              }
                            }
                            const allNums = Array.from(extForm.querySelectorAll('input[type="number"]'));
                            extReady = allNums.length > 0 && badRows.length === 0;
                          }
                          return { gone: false, shown: cls.includes('md-show'), title, body, closeTxt, hasExtForm, extReady, badRows };
                        }""",
                        modal_id,
                    )
                except Exception:
                    print(f"[OMSGuru] {action_value} triggered page reload (completed).")
                    return "reloaded"
                if st.get("gone"):
                    return "reloaded"
                if st.get("hasExtForm") and not confirmed_extra:
                    if st.get("extReady"):
                        print(f"[OMSGuru] Auto-confirming pre-filled shipping dimensions/weight in OrderExtraSkuDetailsForm ({action_value})...")
                        ext_btn = page.locator(f"#{modal_id} #OrderExtraSkuDetailsForm button[type='submit']").first
                        ext_btn.scroll_into_view_if_needed()
                        ext_btn.click(timeout=10000)
                        confirmed_extra = True
                        saw_processing = True
                        ajax_deadline = max(ajax_deadline, time.time() + wait_ajax_sec)
                        continue
                    bad_rows = st.get("badRows") or []
                    bad_ids = [str(r.get("invId") or "").strip() for r in bad_rows if r.get("invId")]
                    if _allow_skip_retry and bad_ids:
                        if skipped_out is not None:
                            for r in bad_rows:
                                skipped_out.append(str(r.get("desc") or r.get("invId")))
                        print(f"[SKIP_BAD_ORDER] Removing {len(bad_ids)} order(s) missing dimensions/weight: {bad_rows}; retrying remaining orders...")
                        # Close modal, uncheck bad IDs, restore table visibility, and retry remaining orders
                        page.evaluate(
                            """({mid, badIds}) => {
                              const closeBtn = document.querySelector('#' + mid + ' button.md-close');
                              if (closeBtn) closeBtn.click();
                              const m = document.getElementById(mid);
                              if (m) m.classList.remove('md-show');
                              if (window.jQuery) {
                                jQuery('table#order-table').show();
                                jQuery('input.bulkordersSelectButton').prop('disabled', false);
                              }
                              for (const cb of document.querySelectorAll('input.orders_cb_select')) {
                                cb.style.display = '';
                                if (badIds.includes((cb.value || '').trim())) cb.checked = false;
                              }
                            }""",
                            {"mid": modal_id, "badIds": bad_ids},
                        )
                        page.wait_for_timeout(600)
                        rem_checked = page.locator("input.orders_cb_select:checked").count()
                        if rem_checked > 0:
                            return _click_bulk_action_and_confirm(
                                page,
                                action_value,
                                wait_ajax_sec=wait_ajax_sec,
                                skipped_out=skipped_out,
                                _allow_skip_retry=False,
                            )
                        print("[WARN] 0 orders left after removing missing-dimension order(s).")
                        return f"SKIPPED_ALL_MISSING_DIMS: {bad_ids}"
                    print(f"[WARN] OrderExtraSkuDetailsForm has blank/zero fields ({len(bad_ids)} row(s)); cannot auto-pack.")
                    return f"MISSING_DIMENSIONS: {st.get('body', '')[:200]}"
                body_l = (st.get("body") or "").lower()
                if "please wait" in body_l or "processing your request" in body_l:
                    saw_processing = True
                    continue
                if st.get("closeTxt", "").lower() == "close" or (saw_processing and (not st.get("shown") or body_l)):
                    modal_msg = f"{st.get('title', '')}: {st.get('body', '')}".strip(": ")
                    print(f"[OMSGuru {action_value} modal]: {modal_msg[:220]}")
                    close_btn = page.locator(f"#{modal_id} button.md-close").first
                    if st.get("shown") and close_btn.count() > 0:
                        try:
                            close_btn.click(timeout=3000)
                        except Exception:
                            pass
                    return modal_msg
                if page.url != start_url:
                    return "navigated"
            if modal_msg:
                return modal_msg
    return ""


def _select_rows_and_bulk_action(
    page: Page,
    action_value: str,
    skipped_out: list[str] | None = None,
) -> int:
    _maximize_page_size(page)
    cbs = page.locator("input.orders_cb_select")
    count = cbs.count()
    if count == 0:
        return 0
    selected_count = 0
    for idx in range(count):
        cb = cbs.nth(idx)
        val = (cb.get_attribute("value") or "").strip()
        try:
            if cb.is_disabled():
                print(f"[WARN] Skipping disabled checkbox value={val or idx}")
                continue
            if cb.is_checked():
                selected_count += 1
                continue
            cb.check(force=True)
            selected_count += 1
        except Exception as exc:
            print(f"[WARN] Checkbox value={val or idx} could not be checked ({exc}); skipping")
    if selected_count == 0:
        print(f"[INFO] 0 selectable orders left for action={action_value}; continuing to next step.")
        return 0
    page.wait_for_timeout(400)
    _click_bulk_action_and_confirm(page, action_value, skipped_out=skipped_out)
    return selected_count


def _parse_sla_date(sla_text: str) -> date | None:
    raw = (sla_text or "").strip()
    if not raw:
        return None
    for pat, fmt in (
        (r"\b([A-Za-z]{4,}\s+\d{1,2},\s+\d{4})\b", "%B %d, %Y"),
        (r"\b([A-Za-z]{3}\s+\d{1,2},\s+\d{4})\b", "%b %d, %Y"),
        (r"\b(\d{4}-\d{2}-\d{2})\b", "%Y-%m-%d"),
        (r"\b(\d{2}-\d{2}-\d{4})\b", "%d-%m-%Y"),
        (r"\b(\d{2}/\d{2}/\d{4})\b", "%d/%m/%Y"),
    ):
        m = re.search(pat, raw)
        if m:
            try:
                return datetime.strptime(m.group(1), fmt).date()
            except Exception:
                continue
    return None


def _matches_date_selection(sla_text: str, selected_dates: set[str], future_date: str = "") -> bool:
    today_d = now_ist().date()
    tmr_d = today_d + timedelta(days=1)
    sla_d = _parse_sla_date(sla_text)
    if sla_d is None:
        if (sla_text or "").strip():
            print(f"[WARN] Unparseable OMSGuru SLA date '{sla_text}'; treating as Today fallback.")
        return "today" in selected_dates
    if "today" in selected_dates and sla_d <= today_d:
        return True
    if "tomorrow" in selected_dates and sla_d == tmr_d:
        return True
    if "future" in selected_dates:
        if future_date:
            try:
                target_fd = datetime.strptime(future_date.strip(), "%Y-%m-%d").date()
                return sla_d == target_fd
            except Exception:
                pass
        return sla_d > tmr_d
    return False


def _extract_oms_row_qty(row: dict[str, str]) -> int:
    """Extract total ordered unit qty from an OMSGuru orders table row (conservative: defaults to 1)."""
    for field in ("skuCell", "qtyCell", "rowText"):
        txt = str(row.get(field) or "").strip()
        if not txt:
            continue
        matches = re.findall(r"\b(?:Qty|Quantity)\s*[:=\-]?\s*(\d+)\b", txt, re.I)
        if matches:
            total = sum(int(m) for m in matches)
            if total > 0:
                return total
    qty_cell = str(row.get("qtyCell") or "").strip()
    if re.fullmatch(r"\d+", qty_cell):
        val = int(qty_cell)
        if val > 0:
            return val
    return 1


def _channel_filter_qs(channel_id: str) -> str:
    return urllib.parse.quote(json.dumps({"channel_company_id": {"0": channel_id}}, separators=(",", ":")))


def _scan_channel_rows(page: Page, endpoint: str, channel_id: str) -> list[dict[str, str]]:
    url = f"{OMS_BASE}/orders/{endpoint}?filter={_channel_filter_qs(channel_id)}"
    page.goto(url, wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)
    if _ensure_warehouse_and_reload(page):
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(1500)
    _maximize_page_size(page)

    all_rows: list[dict[str, str]] = []
    seen_cbs: set[str] = set()
    for _pg in range(10):
        page_rows = page.evaluate(
            """() => Array.from(document.querySelectorAll('table tbody tr')).map(tr => {
              const cb = tr.querySelector('input.orders_cb_select');
              if (!cb) return null;
              const tds = Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim());
              const skuCell = tds[4] || '';
              const qtyCell = tds[5] || '';
              const trText = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
              const skuCount = (trText.match(/\\bSkuCode\\b/gi) || []).length;
              return {
                cb: cb.value || '',
                orderCell: tds[1] || '',
                dateCell: tds[2] || '',
                skuCell,
                qtyCell,
                rowText: trText,
                skuCount: String(skuCount),
                slaCell: tds[6] || ''
              };
            }).filter(Boolean)"""
        )
        for r in page_rows:
            cb_val = r.get("cb") or ""
            if cb_val and cb_val not in seen_cbs:
                seen_cbs.add(cb_val)
                all_rows.append(r)

        nxt = page.locator("li.next:not(.disabled) a, a[rel='next']:not(.disabled), button:has-text('Next'):not([disabled])").first
        if nxt.count() > 0:
            try:
                nxt.click(timeout=4000)
                page.wait_for_timeout(1500)
                continue
            except Exception:
                break
        break
    return all_rows


def scan_all_channel_counts(page: Page) -> dict[str, dict[str, int]]:
    """Scan New Orders per channel (DF, FirstCry, Flipkart, Flex) broken down by Today/Tomorrow/Future SLA."""
    today_d = now_ist().date()
    tmr_d = today_d + timedelta(days=1)
    summary: dict[str, dict[str, int]] = {}
    for ch_key, cfg in OMSGURU_CHANNELS.items():
        if ch_key == "flex":
            batches = _find_pending_flex_batches(page)
            pending_cnt = 0
            for b in batches:
                pending_cnt += sum(
                    int(x) for x in re.findall(r"\b(?:New|Packed)\s+(\d+)", b.get("summary", ""), re.I)
                )
            summary["flex"] = {"total": pending_cnt, "today": pending_cnt, "tomorrow": 0, "future": 0, "batches": len(batches)}
            continue

        rows = _scan_channel_rows(page, "newOrders", cfg["id"])
        t_cnt = m_cnt = f_cnt = 0
        for r in rows:
            sd = _parse_sla_date(r.get("slaCell", ""))
            if sd is None or sd <= today_d:
                t_cnt += 1
            elif sd == tmr_d:
                m_cnt += 1
            else:
                f_cnt += 1
        summary[ch_key] = {"total": len(rows), "today": t_cnt, "tomorrow": m_cnt, "future": f_cnt}
    update_order_kpi_snapshot("oms_new", summary)
    return summary


def _status_failed_count(post_status: str) -> int:
    return sum(int(x) for x in re.findall(r"\bFailed\s*:\s*(\d+)", post_status or "", re.I))


def _select_specific_ids_and_submit(
    page: Page,
    target_ids: set[str],
    action_value: str,
    skipped_out: list[str] | None = None,
    modal_msg_out: list[str] | None = None,
) -> int:
    remaining = set(target_ids)
    total_checked = 0
    no_progress = 0

    for _ in range(20):
        if not remaining:
            break
        _maximize_page_size(page)
        submitted_this_pass: set[str] = set()
        cbs = page.locator("input.orders_cb_select")
        for idx in range(cbs.count()):
            cb = cbs.nth(idx)
            val = (cb.get_attribute("value") or "").strip()
            if val in remaining:
                try:
                    if cb.is_disabled():
                        print(f"[WARN] Skipping disabled checkbox value={val or idx}")
                        continue
                    if not cb.is_checked():
                        cb.check(force=True)
                    submitted_this_pass.add(val)
                except Exception as exc:
                    print(f"[WARN] Checkbox value={val or idx} could not be checked ({exc}); skipping")

        if not submitted_this_pass:
            no_progress += 1
            if no_progress >= 2:
                break
            next_btn = page.locator(
                "li.next:not(.disabled) a, a[rel='next']:not(.disabled), .pagination a:has-text('Next'):not(.disabled)"
            ).first
            if next_btn.count() > 0 and next_btn.is_visible():
                try:
                    next_btn.click(timeout=8000)
                    page.wait_for_timeout(1200)
                    continue
                except Exception:
                    break
            break

        no_progress = 0
        page.wait_for_timeout(400)
        msg = _click_bulk_action_and_confirm(page, action_value, skipped_out=skipped_out)
        if modal_msg_out is not None and msg:
            modal_msg_out.append(msg)
        if msg.startswith(("MISSING_DIMENSIONS:", "ERROR:", "SKIPPED_ALL_MISSING_DIMS:")):
            return total_checked
        total_checked += len(submitted_this_pass)
        remaining -= submitted_this_pass
        if "/orders/neworders" not in (page.url or "").lower():
            break
    return total_checked


def verify_dispatch_id_sets(
    *,
    expected_ids: set[str],
    cancelled_ids: set[str] | None = None,
    label_ids: set[str] | None = None,
    invoice_ids: set[str] | None = None,
    awb_to_order_id: dict[str, str] | None = None,
    dispatch_pending: bool = False,
    oms_ready_to_ship: bool = True,
) -> dict[str, Any]:
    """Exact ID-set verification (normalizing AWBs -> order_id) before any auto-resolve."""
    exp = {str(x).strip() for x in (expected_ids or set()) if str(x).strip()}
    can = {str(x).strip() for x in (cancelled_ids or set()) if str(x).strip()}
    awb_map = {str(k).strip().upper(): str(v).strip() for k, v in (awb_to_order_id or {}).items() if k and v}

    def _norm(raw_ids: set[str] | None) -> set[str]:
        out: set[str] = set()
        for tok in (raw_ids or set()):
            t = str(tok).strip()
            if not t:
                continue
            out.add(awb_map.get(t.upper(), t))
        return out

    lbl = _norm(label_ids)
    inv = _norm(invoice_ids)
    need = exp - can
    covered = lbl & inv
    missing = need - covered
    do_not_ship = can & lbl
    ready_ok = (not dispatch_pending) or bool(oms_ready_to_ship)
    can_auto_resolve = bool(exp) and (not missing) and (not do_not_ship) and ready_ok
    return {
        "can_auto_resolve": can_auto_resolve,
        "need": sorted(need),
        "missing": sorted(missing),
        "covered": sorted(covered),
        "do_not_ship_order_ids": sorted(do_not_ship),
        "ready_ok": ready_ok,
    }


def compute_outage_deferral(batches: list[dict[str, Any]], failed_clean_at_idx: int) -> dict[str, Any]:
    """When 2 consecutive clean batches move 0 orders, defer both failed batches + all untested batches."""
    start = max(0, int(failed_clean_at_idx) - 1)
    deferred = list(batches[start:])
    return {
        "reason": "oms_systemic",
        "deferred_batches": deferred,
        "retry_offsets_min": [5, 15, 30, 60],
    }


_BAD_ORDER_TOKENS = {"invoice", "order", "orderid", "suborderid", "sku", "skucode", "awb", "new", "packed"}
_RE_AMZ_OID = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
_RE_FK_OID = re.compile(r"\b(OD\d{14,22})\b", re.I)
_RE_LABEL_OID = re.compile(r"\bOrder\s*(?:ID|No\.?|Number)\s*[:#]?\s*([A-Za-z0-9\-_]{6,32})\b", re.I)


def _extract_order_ids_from_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Extract clean unique order IDs (no 50-item cap; never returns literal words like 'Invoice')."""
    out: list[str] = []
    seen: set[str] = set()
    for r in rows or []:
        cell = str(r.get("orderCell") or "").strip()
        if not cell:
            continue
        oid = ""
        for rx in (_RE_AMZ_OID, _RE_FK_OID, _RE_LABEL_OID):
            m = rx.search(cell)
            if m:
                cand = m.group(1).strip()
                if cand.lower() not in _BAD_ORDER_TOKENS:
                    oid = cand
                    break
        if not oid:
            # Scan tokens containing at least one digit and length >= 6
            for tok in re.findall(r"[A-Za-z0-9\-_]{6,32}", cell):
                if any(ch.isdigit() for ch in tok) and tok.lower() not in _BAD_ORDER_TOKENS:
                    oid = tok
                    break
        if oid and oid not in seen:
            seen.add(oid)
            out.append(oid)
    return out


def _extract_doc_id_sets(
    saved_files: list[Path],
    candidate_ids: set[str],
    awb_to_order_id: dict[str, str] | None = None,
) -> tuple[bool, bool, set[str], set[str]]:
    """Scan saved label/invoice PDFs for matching order IDs or AWBs. Returns (lbl_txt_ok, inv_txt_ok, lbl_ids, inv_ids)."""
    lbl_txt_ok = False
    inv_txt_ok = False
    lbl_ids: set[str] = set()
    inv_ids: set[str] = set()
    lookup_tokens = set(candidate_ids or set()) | set((awb_to_order_id or {}).keys())
    if not lookup_tokens:
        return False, False, lbl_ids, inv_ids
    for fpath in saved_files or []:
        if not fpath.exists() or fpath.suffix.lower() != ".pdf":
            continue
        nm = fpath.name.lower()
        is_lbl = "shippinglabel" in nm or ("label" in nm and "invoice" not in nm)
        is_inv = "invoice" in nm and "label" not in nm
        is_slip = "packing_slip" in nm
        if not (is_lbl or is_inv or is_slip):
            continue
        has_txt, hits, _ = _extract_ids_in_pdf(fpath, lookup_tokens, sid_to_order_id=None)
        if not has_txt:
            continue
        if is_lbl or is_slip:
            lbl_txt_ok = True
            lbl_ids |= hits
        if is_inv or is_slip:
            inv_txt_ok = True
            inv_ids |= hits
    return lbl_txt_ok, inv_txt_ok, lbl_ids, inv_ids


def _minutes_to_nearest_cpt(channel_key: str) -> float | None:
    """Best-effort minutes until the nearest open CPT cutoff for `channel_key` (None if unknown)."""
    try:
        from amazon_session_store import _get_supabase_client
        from sla_monitor import parse_cpt_datetime

        sb = _get_supabase_client()
        if sb is None:
            return None
        ch_low = (channel_key or "").lower()
        kw = "Flex" if "flex" in ch_low else ("Direct" if "df" in ch_low else ("FirstCry" if "fc" in ch_low else "Flipkart"))
        since_iso = (now_ist() - timedelta(days=2)).astimezone(timezone.utc).isoformat()
        res = (
            sb.table("oms_orders")
            .select("order_status,sla_date")
            .ilike("channel_name", f"%{kw}%")
            .gte("order_date", since_iso)
            .limit(120)
            .execute()
        )
        done_toks = ("ship", "deliver", "cancel", "rto", "return", "dispatch", "ready to ship", "rts")
        now_dt = now_ist()
        best: float | None = None
        for r in res.data or []:
            st = str(r.get("order_status") or "").lower()
            if any(t in st for t in done_toks):
                continue
            sla = parse_cpt_datetime(str(r.get("sla_date") or ""))
            if sla is None:
                continue
            mins = (sla - now_dt).total_seconds() / 60.0
            if best is None or mins < best:
                best = mins
        return best
    except Exception:
        return None


def _should_silent_retry(
    channel_key: str,
    *,
    do_not_ship_ids: list[str] | None = None,
    awb_mismatch: bool = False,
) -> bool:
    """Return True if Attempt 1 should stay status='retrying' with ntfy suppressed."""
    if do_not_ship_ids or awb_mismatch:
        return False
    raw_retry = os.getenv("EHK_AUTO_RETRY_COUNT", "0").strip()
    try:
        retry_cnt = int(raw_retry or "0")
    except Exception:
        retry_cnt = 0
    if retry_cnt >= 1:
        return False
    mins_cpt = _minutes_to_nearest_cpt(channel_key)
    if mins_cpt is not None and mins_cpt <= 30.0:
        return False
    return True


def resolve_target_date_ist(explicit_date: str = "", dt: datetime | None = None) -> str:
    """Resolve target print/processing date in IST; rolls to tomorrow at/after 16:00 IST unless overridden."""
    s = str(explicit_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    cur = dt or now_ist()
    if cur.hour >= 16:
        return (cur + timedelta(days=1)).strftime("%Y-%m-%d")
    return cur.strftime("%Y-%m-%d")


def process_channel_orders(
    channel_key: str,
    *,
    selected_dates: set[str] | None = None,
    future_date: str = "",
    dry_run: bool = False,
    run_tag: str | None = None,
    target_date: str = "",
) -> int:
    cfg = OMSGURU_CHANNELS[channel_key]
    dates_set = set(selected_dates or {"today", "tomorrow"})
    with start_run(
        "scan" if dry_run else "process",
        channel=cfg["label"],
        initial_step="queued",
        progress={"dry_run": dry_run, "dates": sorted(dates_set)},
    ) as jr:
        return _process_channel_orders_impl(
            channel_key,
            selected_dates=selected_dates,
            future_date=future_date,
            dry_run=dry_run,
            run_tag=run_tag,
            target_date=target_date,
            jr=jr,
        )


def _trigger_fetch_new_orders(page: Page, channel_id: str | None = None, *, wait_sec: int = 10) -> bool:
    """Click OMSGuru's 'Fetch New Orders' button (supports <input>, <button>, <a>) and wait for ingest."""
    try:
        if channel_id:
            url = f"{OMS_BASE}/orders/newOrders?filter={_channel_filter_qs(channel_id)}"
        else:
            url = f"{OMS_BASE}/orders/newOrders"
        if "/orders/neworders" not in (page.url or "").lower():
            page.goto(url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
        btn = page.locator(
            'input.bulkordersSelectButton[value="Fetch New Orders"]:visible, '
            'input[value*="Fetch New Orders" i]:visible, '
            'button:has-text("Fetch New Orders"):visible, '
            'a:has-text("Fetch New Orders"):visible'
        ).first
        if btn.count() == 0:
            print("[FETCH_NEW] 'Fetch New Orders' button not visible on newOrders page.")
            return False
        btn.scroll_into_view_if_needed(timeout=4000)
        btn.click(timeout=8000)
        # Some OMSGuru views open a confirmation modal ("Submit" / "Yes" / "Fetch" / "OK")
        page.wait_for_timeout(1200)
        confirm = page.locator(
            '.modal.in button:has-text("Submit"):visible, '
            '.modal.show button:has-text("Submit"):visible, '
            '.modal.in button:has-text("Yes"):visible, '
            '.modal.show button:has-text("Yes"):visible, '
            '.modal.in button:has-text("Fetch"):visible, '
            '.modal.show button:has-text("Fetch"):visible, '
            '.modal.in input[type="submit"]:visible, '
            '.modal.show input[type="submit"]:visible'
        ).first
        if confirm.count() > 0:
            try:
                confirm.click(timeout=5000)
            except Exception:
                pass
        print(f"[FETCH_NEW] Clicked 'Fetch New Orders' (channel={channel_id or 'all'}); waiting {wait_sec}s for OMSGuru ingest...")
        page.wait_for_timeout(max(3, int(wait_sec)) * 1000)
        return True
    except Exception as exc:
        print(f"[FETCH_NEW] Warning: could not trigger 'Fetch New Orders' ({exc})")
        return False


def _process_channel_orders_impl(
    channel_key: str,
    *,
    selected_dates: set[str] | None = None,
    future_date: str = "",
    dry_run: bool = False,
    run_tag: str | None = None,
    target_date: str = "",
    jr: OpsRunJournal | None = None,
) -> int:
    cfg = OMSGURU_CHANNELS[channel_key]
    channel_label = cfg["label"]
    channel_id = cfg["id"]
    dates_set = set(selected_dates or {"today", "tomorrow"})
    run_dt = now_ist()
    day_str = resolve_target_date_ist(target_date, run_dt)
    effective_tag = run_tag or make_run_timestamp(run_dt)
    target_drive_dir = get_channel_dir(channel_label, date_ist=day_str, run_tag=effective_tag, create=False)
    saved_files: list[Path] = []
    matched_ids: list[str] = []
    recover_ids: list[str] = []
    batch_name = f"{cfg['label'].replace(' ', '_')}_{effective_tag}"
    post_status = ""

    oms_id = _resolve_oms_identity(channel_label)
    print(
        f"[OMS_IDENTITY] channel={channel_key} slot={oms_id['slot']} "
        f"profile={oms_id['profile_name']} cloud={oms_id['cloud_object_name']}",
        flush=True,
    )
    with sync_playwright() as p:
        browser, ctx, source, profile_dir = open_portal_context(
            p,
            profile_name=oms_id["profile_name"],
            cloud_object_name=oms_id["cloud_object_name"],
            env_keys=oms_id["env_keys"],
            local_fallbacks=oms_id["local_fallbacks"],
            tmp_out=oms_id["tmp_out"],
            domain_filter="omsguru",
            headless=True,
            viewport={"width": 1440, "height": 900},
            accept_downloads=True,
            ephemeral=(dry_run and os.name != "nt"),
        )
        print(f"Loaded OMSGuru session from {source}")
        try:
            from playwright_utils import attach_fast_asset_blocking
            attach_fast_asset_blocking(ctx, allow_visuals=False)
        except Exception:
            pass
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", lambda d: d.accept())
        logged_in_ok = True

        try:
            # Always pull latest channel orders via 'Fetch New Orders' on live runs BEFORE scanning newOrders
            if not dry_run:
                step(jr, "fetching new orders from channel")
                _trigger_fetch_new_orders(page, channel_id=channel_id, wait_sec=10)
            rows = _scan_channel_rows(page, "newOrders", channel_id)
            if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                relogin_ok, _ = try_auto_relogin(page, oms_id["relogin_portal"])
                if relogin_ok:
                    if not dry_run:
                        _trigger_fetch_new_orders(page, channel_id=channel_id, wait_sec=10)
                    rows = _scan_channel_rows(page, "newOrders", channel_id)
            if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                logged_in_ok = False
                _log_process_run(
                    channel_label=channel_label,
                    action="Session Expired",
                    count=0,
                    status="error",
                    message=f"OMSGuru session expired before {channel_label} check.",
                    dry_run=dry_run,
                )
                record_attention(
                    "session_expired",
                    channel="omsguru",
                    summary=f"OMSGuru session expired before {channel_label} check.",
                    run_id=jr.run_id if jr else None,
                )
                finish_run(jr, status="error", current_step="session expired", error_summary=f"OMSGuru session expired before {channel_label} check.")
                return 2

            matched_rows = [
                r for r in rows if _matches_date_selection(r.get("slaCell", ""), dates_set, future_date=future_date)
            ]
            # FirstCry multi-SKU AND single-SKU multi-qty (qty > 1) orders MUST be split & processed
            # manually on the FirstCry portal (never touch in OMSGuru). FirstCry ONLY.
            skipped_multi_sku: list[dict[str, str]] = []
            skipped_multi_qty: list[dict[str, str]] = []
            if channel_key == "fc" and matched_rows:
                def _fc_oid(row: dict[str, str]) -> str:
                    txt = row.get("orderCell", "")
                    m = re.search(r"OrderID\s*[: ]?\s*([A-Za-z0-9_-]{6,})", txt, re.I)
                    return m.group(1).strip() if m else (txt.split()[0].strip() if txt.strip() else "")

                oid_counts: dict[str, int] = {}
                for r in matched_rows:
                    oid = _fc_oid(r)
                    if oid:
                        oid_counts[oid] = oid_counts.get(oid, 0) + 1

                def _load_fc_split_decisions() -> dict[str, str]:
                    try:
                        sb_url = os.getenv("SUPABASE_URL", "").strip()
                        sb_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
                        if not sb_url or not sb_key:
                            return {}
                        from supabase import create_client
                        raw = create_client(sb_url, sb_key).storage.from_("bot-sessions").download("fc_split_decisions.json")
                        parsed = json.loads(raw.decode("utf-8")) if raw else {}
                        if not isinstance(parsed, dict):
                            return {}
                        out: dict[str, str] = {}
                        for k, v in parsed.items():
                            dec = str(v.get("decision") if isinstance(v, dict) else v or "").strip().lower()
                            if dec in ("skip", "process"):
                                out[str(k).strip().upper()] = dec
                        return out
                    except Exception:
                        return {}

                fc_decisions = _load_fc_split_decisions()
                confirmed_skip_rows: list[dict[str, str]] = []
                b2b_detected_rows: list[dict[str, str]] = []
                single_ok_rows: list[dict[str, str]] = []
                try:
                    from firstcry_b2b_processor import is_fc_b2b_oms_row
                except Exception:
                    is_fc_b2b_oms_row = lambda _t: bool(re.search(r"firstcry\s+b2b|\bb2b\s+order\b", str(_t or ""), re.I))
                for r in matched_rows:
                    oid = _fc_oid(r)
                    oid_up = oid.upper()
                    row_txt_all = f"{r.get('txt', '')} {r.get('text', '')} {r.get('skuCell', '')}"
                    if is_fc_b2b_oms_row(row_txt_all):
                        print(f"[FC_B2B_PRE_DETECT] Routing FirstCry B2B order {oid or r.get('cb')} directly to FC panel (skipping OMSGuru Pack Orders).")
                        b2b_detected_rows.append(r)
                        continue
                    try:
                        sc = int(r.get("skuCount") or 0)
                    except Exception:
                        sc = 0
                    if sc <= 0:
                        sc = len(re.findall(r"\bSkuCode\b", r.get("skuCell", ""), re.I))
                    is_multi_sku = sc > 1 or (bool(oid) and oid_counts.get(oid, 0) > 1)
                    qty_val = _extract_oms_row_qty(r)
                    is_multi_qty = qty_val > 1
                    if is_multi_sku or is_multi_qty:
                        dec = fc_decisions.get(oid_up, "")
                        if dec == "process":
                            print(f"[FC_OVERRIDE_PROCESS] Processing order {oid} per panel decision")
                            single_ok_rows.append(r)
                        elif dec == "skip":
                            print(f"[FC_CONFIRMED_SKIP] Skipping order {oid} per panel decision (no alert)")
                            confirmed_skip_rows.append(r)
                        elif is_multi_sku:
                            skipped_multi_sku.append(r)
                        else:
                            skipped_multi_qty.append(r)
                    else:
                        single_ok_rows.append(r)

                skipped_manual_fc = skipped_multi_sku + skipped_multi_qty
                if b2b_detected_rows and not dry_run:
                    b2b_oids = sorted({(_fc_oid(r) or r.get("cb") or "").strip() for r in b2b_detected_rows if (_fc_oid(r) or r.get("cb") or "").strip()})
                    try:
                        from firstcry_b2b_processor import process_pending_firstcry_b2b_orders
                        print(f"[FC_B2B_DIRECT] Processing {len(b2b_oids)} FirstCry B2B order(s) directly on Vcom: {b2b_oids}")
                        b2b_res = process_pending_firstcry_b2b_orders(target_order_ids=b2b_oids)
                        print(f"[FC_B2B_DIRECT] Result: processed={len(b2b_res.get('processed') or [])} skipped={len(b2b_res.get('skipped') or [])} failed={len(b2b_res.get('failed') or [])}")
                    except Exception as b2b_exc:
                        print(f"[WARN] FirstCry B2B direct pre-processing failed: {b2b_exc}")
                if skipped_manual_fc:
                    multi_sku_oids = sorted({(_fc_oid(r) or r.get("cb") or "unknown") for r in skipped_multi_sku})
                    multi_qty_oids = sorted({(_fc_oid(r) or r.get("cb") or "unknown") for r in skipped_multi_qty})
                    all_skipped_oids = sorted(set(multi_sku_oids + multi_qty_oids))
                    if skipped_multi_sku:
                        print(
                            f"[FC_SKIP_MULTI_SKU] Skipping {len(skipped_multi_sku)} FirstCry multi-SKU row(s) "
                            f"for manual split on FirstCry portal: {multi_sku_oids}"
                        )
                    if skipped_multi_qty:
                        print(
                            f"[FC_SKIP_MULTI_QTY] Skipping {len(skipped_multi_qty)} FirstCry multi-qty (qty>1) row(s) "
                            f"for manual split on FirstCry portal: {multi_qty_oids}"
                        )
                    if not dry_run:
                        reasons: list[str] = []
                        if multi_sku_oids:
                            reasons.append("multi-SKU")
                        if multi_qty_oids:
                            reasons.append("multi-qty")
                        fc_item_map: dict[str, dict[str, object]] = {}
                        for r_sk in skipped_manual_fc:
                            oid_sk = (_fc_oid(r_sk) or r_sk.get("cb") or "unknown").strip()
                            sku_cell = str(r_sk.get("skuCell") or "")
                            found_skus = [
                                s.strip()
                                for s in re.findall(r"SkuCode\s*[: ]?\s*([A-Za-z0-9_|./-]+)", sku_cell, re.I)
                                if s.strip()
                            ]
                            if not found_skus and sku_cell.strip():
                                found_skus = [sku_cell.strip().splitlines()[0][:40]]
                            qty_sk = _extract_oms_row_qty(r_sk)
                            ent = fc_item_map.setdefault(oid_sk, {"order_id": oid_sk, "skus": [], "sku_qty": {}, "qty": 0, "reasons": set()})
                            row_qty_int = max(1, int(qty_sk or 1))
                            if found_skus:
                                per_sku_q = row_qty_int if len(found_skus) == 1 else max(1, row_qty_int // len(found_skus))
                                for fs in found_skus:
                                    if fs not in ent["skus"]:
                                        ent["skus"].append(fs)
                                    ent["sku_qty"][fs] = int(ent["sku_qty"].get(fs, 0)) + per_sku_q
                            ent["qty"] = int(ent["qty"]) + row_qty_int
                            if r_sk in skipped_multi_sku:
                                ent["reasons"].add("multi-SKU")
                            if r_sk in skipped_multi_qty:
                                ent["reasons"].add("multi-qty")
                        fc_items_payload = [
                            {
                                "order_id": v["order_id"],
                                "skus": list(v["skus"])[:5],
                                "sku_lines": [{"sku": s, "qty": int(q)} for s, q in list(v["sku_qty"].items())[:8]],
                                "qty": int(v["qty"]),
                                "reason": " & ".join(sorted(v["reasons"])),
                            }
                            for v in list(fc_item_map.values())[:50]
                        ]
                        summary_lines = [
                            f"{it['order_id']} — {', '.join(it['skus']) or 'SKU'} × {it['qty']} ({it['reason']})"
                            for it in fc_items_payload[:6]
                        ]
                        record_attention(
                            "pack_failed",
                            channel="fc",
                            summary=f"FirstCry split decision needed ({len(fc_items_payload)} order(s)):\n" + "\n".join(summary_lines),
                            details={
                                "reason": "multi_sku_or_qty_manual_fc",
                                "order_ids": all_skipped_oids[:50],
                                "multi_sku_order_ids": multi_sku_oids[:50],
                                "multi_qty_order_ids": multi_qty_oids[:50],
                                "items": fc_items_payload,
                            },
                            run_id=jr.run_id if jr else None,
                        )
                        try:
                            from notify_ntfy import send_ntfy_card

                            send_ntfy_card(
                                title=f"FirstCry Split Required ({len(all_skipped_oids)})",
                                subtitle=f"Skipped during run ({' & '.join(reasons)}) — split on FC portal",
                                status="warning",
                                metrics=[("Channel", "FirstCry"), ("Skipped", str(len(all_skipped_oids)))],
                                rows=[(oid, "FirstCry", "Manual split") for oid in all_skipped_oids[:6]],
                                footer="Logged to Needs Attention in Sales Pulse",
                                click_url="https://ehomekart-sales-pulse.vercel.app/",
                                priority="high",
                                level="alert",
                                dedupe_key=f"fc_manual_split|{','.join(all_skipped_oids)}",
                                dedupe_sec=21600,
                            )
                        except Exception as ntfy_exc:
                            print(f"[FC_SKIP] ntfy push skipped ({ntfy_exc})")
                    matched_rows = single_ok_rows

            skipped_manual_count = len(skipped_multi_sku) + len(skipped_multi_qty)
            matched_ids = [r["cb"] for r in matched_rows if r.get("cb")]
            step(
                jr,
                "opened OMSGuru",
                {
                    "new": len(matched_ids),
                    "scanned_total": len(rows),
                    "multi_sku_skipped": len(skipped_multi_sku),
                    "multi_qty_skipped": len(skipped_multi_qty),
                },
            )
            dates_desc = "+".join(sorted(dates_set)) + (f" ({future_date})" if future_date else "")
            print(f"{channel_label}: {len(matched_ids)} of {len(rows)} New order(s) match [{dates_desc}]")
            for r in matched_rows[:10]:
                print("  *", r["orderCell"], "|", r["slaCell"])

            if not matched_ids and skipped_manual_count > 0:
                all_skipped_rows = skipped_multi_sku + skipped_multi_qty
                multi_oids = sorted({(re.search(r"OrderID\s*[: ]?\s*([A-Za-z0-9_-]{6,})", r.get("orderCell", ""), re.I).group(1).strip() if re.search(r"OrderID\s*[: ]?\s*([A-Za-z0-9_-]{6,})", r.get("orderCell", ""), re.I) else r.get("cb") or "unknown") for r in all_skipped_rows})
                finish_run(
                    jr,
                    status="partial" if not dry_run else "ok",
                    current_step="multi-SKU/qty skipped (manual FC)",
                    progress={
                        "new": len(multi_oids),
                        "multi_sku_skipped": len(skipped_multi_sku),
                        "multi_qty_skipped": len(skipped_multi_qty),
                    },
                )
                return 0

            if not matched_ids:
                # Check if any batch created TODAY for this channel is still waiting in 'Packed' (needs Dispatch + Slip download)
                if not dry_run:
                    page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1200)
                    today_dt = now_ist()
                    today_labels = {
                        today_dt.strftime("%B %d, %Y").replace(" 0", " "),
                        today_dt.strftime("%B %d, %Y"),
                        today_dt.strftime("%b %d, %Y").replace(" 0", " "),
                        today_dt.strftime("%b %d, %Y"),
                        today_dt.strftime("%d %b %Y"),
                        today_dt.strftime("%Y-%m-%d"),
                    }
                    packed_today = page.evaluate(
                        """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 20).map(tr => {
                          const a = tr.querySelector('a[href*="/invoice_pack_logs/view/"]');
                          const id = a ? ((a.getAttribute('href').match(/\\/view\\/(\\d+)/)||[])[1]||'') : '';
                          return { id, txt: (tr.innerText || '').replace(/\\s+/g, ' ').trim() };
                        }).filter(x => x.id)"""
                    )
                    recover_ids = [
                        x["id"]
                        for x in packed_today
                        if any(tl in x["txt"] for tl in today_labels)
                        and any(k.lower() in x["txt"].lower() for k in cfg["keywords"])
                        and re.search(r"\bPacked\s+[1-9]\d*", x["txt"])
                    ]
                    try:
                        # Union target_date + today so post-18:00 rollover to tomorrow never
                        # re-downloads already-printed today batches (e.g. B2/B6/B8/B11/B13).
                        fetched_batches: set[str] = set()
                        today_iso = run_dt.strftime("%Y-%m-%d")
                        check_dates = list(dict.fromkeys([day_str, today_iso]))
                        for d_chk in check_dates:
                            chk_layout = ensure_day_layout(date_ist=d_chk, create=False)
                            raw_dir = chk_layout["raw_batches"]
                            idx_path = raw_dir / "_index.json"
                            if idx_path.exists():
                                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                                for meta in (idx_data.get("files") or {}).values():
                                    bid_val = str((meta or {}).get("batch_id") or "").strip()
                                    bname_val = str((meta or {}).get("batch_name") or "").strip()
                                    fetched_batches.update(batch_alias_tokens(bid_val, bname_val))
                            # Also recognize already-emitted/printed short-code PDFs (e.g. FC_0927_Labels1_B10.pdf)
                            for folder_key in ("to_print", "printed"):
                                fdir = chk_layout.get(folder_key)
                                if not fdir or not Path(fdir).exists():
                                    continue
                                for pdf_p in Path(fdir).glob("*.pdf"):
                                    for m_tok in re.findall(r"(?:^|[_-])(B\d+)(?:$|[_\-.])", pdf_p.stem, re.I):
                                        fetched_batches.add(m_tok.lower())
                                    for m_id in re.findall(r"(?:^|[_-])(\d{7,10})(?:$|[_\-.])", pdf_p.stem):
                                        fetched_batches.add(m_id.lower())
                        for x in packed_today:
                            if x["id"] in recover_ids:
                                continue
                            if not any(tl in x["txt"] for tl in today_labels):
                                continue
                            if not any(k.lower() in x["txt"].lower() for k in cfg["keywords"]):
                                continue
                            if not re.search(r"\bReady to ship\s+[1-9]\d*", x["txt"], re.I):
                                continue
                            bm = re.match(r"^([A-Za-z0-9_-]+)", x["txt"])
                            bdisp = bm.group(1) if bm else ""
                            aliases = batch_alias_tokens(x["id"], bdisp)
                            if not (aliases & fetched_batches):
                                recover_ids.append(x["id"])
                                print(
                                    f"[RECOVERY] Found un-fetched Ready-to-ship {channel_label} batch "
                                    f"{bdisp or x['id']} ({x['id']}) missing from _index.json."
                                )
                    except Exception as rts_exc:
                        print(f"[WARN] Ready-to-ship recovery check skipped ({rts_exc})")

                if not recover_ids:
                    _log_process_run(
                        channel_label=channel_label,
                        action=f"0 orders [{dates_desc}]",
                        count=0,
                        status="no_action",
                        message=f"{channel_label}: {len(rows)} New total, 0 matching [{dates_desc}].",
                        dry_run=dry_run,
                    )
                    finish_run(jr, status="ok", current_step="0 orders due", progress={"new": 0})
                    return 0

            if recover_ids:
                print(f"Found {len(recover_ids)} today Packed {channel_label} batch(es) to finish Dispatch & Slip save: {recover_ids}")
            elif dry_run:
                _log_process_run(
                    channel_label=channel_label,
                    action=f"Dry Run: {len(matched_ids)} ready",
                    count=len(matched_ids),
                    status="dry_run",
                    message=f"Would pack & dispatch {len(matched_ids)} {channel_label} order(s) [{dates_desc}] -> {target_drive_dir}.",
                    dry_run=True,
                )
                finish_run(jr, status="ok", current_step="dry run done", progress={"ready": len(matched_ids)})
                return 0
            else:
                # Snapshot existing Pack Logs + Notifications so we capture the auto-created batch + ZIP cleanly
                page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1200)
                prev_batch_ids = set(
                    page.evaluate(
                        """() => Array.from(document.querySelectorAll('table tbody tr a[href*="/invoice_pack_logs/view/"]'))
                          .map(a => (a.getAttribute('href').match(/\\/view\\/(\\d+)/)||[])[1]).filter(Boolean)"""
                    )
                )
                prev_links = {x["href"] for x in _get_notification_links(page)}

                # 1) Pack matched IDs on New Orders
                new_url = f"{OMS_BASE}/orders/newOrders?filter={_channel_filter_qs(channel_id)}"
                page.goto(new_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                target_set = set(matched_ids)
                skipped_ch_orders: list[str] = []
                pack_msgs: list[str] = []
                packed_cnt = _select_specific_ids_and_submit(
                    page,
                    target_set,
                    "Pack Orders",
                    skipped_out=skipped_ch_orders,
                    modal_msg_out=pack_msgs,
                )
                pack_err = next(
                    (m for m in pack_msgs if m.startswith(("MISSING_DIMENSIONS:", "ERROR:", "SKIPPED_ALL_MISSING_DIMS:"))),
                    "",
                )
                if pack_err or packed_cnt <= 0:
                    err_detail = pack_err or "Pack Orders did not submit any matched rows."
                    print(f"[FAST_FAIL] {channel_label} Pack Orders aborted: {err_detail}")
                    _log_process_run(
                        channel_label=channel_label,
                        action="Pack Failed",
                        count=0,
                        status="error",
                        message=f"{channel_label} [{dates_desc}]: {err_detail}"[:450],
                        dry_run=dry_run,
                    )
                    finish_run(jr, status="error", current_step="pack failed", error_summary=err_detail[:400])
                    return 1
                if pack_msgs:
                    print(f"[OMSGuru Pack modal details]: {' | '.join(pack_msgs)[:300]}")
                print(f"Submitted Pack Orders for {packed_cnt} {channel_label} order(s); waiting for Pack/Batch sync...")

                pack_order_needles: list[str] = []
                for mr in matched_rows[:12]:
                    for tok in re.findall(r"\b([A-Za-z0-9]{10,25})\b", mr.get("orderCell") or ""):
                        if tok not in pack_order_needles:
                            pack_order_needles.append(tok)

                new_batch_id = ""
                pack_done = False
                pack_failed_msg = ""
                start_pack_ts = time.time()
                last_hb_ts = time.time()
                last_fail_probe_ts = 0.0
                deadline = time.time() + 240
                while time.time() < deadline:
                    page.wait_for_timeout(4000)
                    if not new_batch_id:
                        page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1000)
                        found_batches = page.evaluate(
                            """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 20).map(tr => {
                              const a = tr.querySelector('a[href*="/invoice_pack_logs/view/"]');
                              const id = a ? ((a.getAttribute('href').match(/\\/view\\/(\\d+)/)||[])[1]||'') : '';
                              const txt = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
                              return { id, txt };
                            }).filter(x => x.id)"""
                        )
                        for fb in found_batches:
                            if fb["id"] not in prev_batch_ids and any(k.lower() in fb["txt"].lower() for k in cfg["keywords"]):
                                new_batch_id = fb["id"]
                                nm = re.match(r"^([A-Za-z0-9_-]+)", fb["txt"])
                                if nm:
                                    batch_name = nm.group(1)
                                break

                    if new_batch_id:
                        bstat = _read_batch_status(page, new_batch_id)
                        if bstat:
                            post_status = bstat
                        print(f"Batch {batch_name} ({new_batch_id}) pack poll: {bstat}")
                        if time.time() - last_hb_ts >= 20:
                            last_hb_ts = time.time()
                            step(jr, "waiting pack sync", {"batch_name": batch_name, "status": bstat[:80]})
                        has_proc = bool(re.search(r"\b(?:Processing|In Progress)\s*:\s*[1-9]", bstat, re.I))
                        has_packed_or_rts = bool(re.search(r"\b(?:Packed|Ready to ship)\s*:\s*[1-9]", bstat, re.I))
                        has_new_or_fail = bool(re.search(r"\b(?:New|Failed)\s*:\s*[1-9]", bstat, re.I))
                        if has_packed_or_rts and not (has_proc or has_new_or_fail):
                            pack_done = True
                            break
                        if not has_proc and has_new_or_fail and not has_packed_or_rts:
                            pack_failed_msg = _inspect_failed_pack_reason(page, batch_name, pack_order_needles) or f"OMSGuru returned orders to New/Failed ({bstat})"
                            break
                    else:
                        if time.time() - last_hb_ts >= 20:
                            last_hb_ts = time.time()
                            step(jr, "waiting pack sync", {"batch_name": batch_name, "status": "checking invoice_pack_logs"})
                        if time.time() - start_pack_ts >= 45 and time.time() - last_fail_probe_ts >= 25:
                            last_fail_probe_ts = time.time()
                            fail_txt = _inspect_failed_pack_reason(page, channel_label, pack_order_needles)
                            if fail_txt:
                                pack_failed_msg = fail_txt
                                break
                            page.goto(new_url, wait_until="domcontentloaded", timeout=35000)
                            page.wait_for_timeout(1000)
                            still_new = page.evaluate(
                                """(ids) => Array.from(document.querySelectorAll('input.orders_cb_select'))
                                  .filter(el => ids.includes((el.value || '').trim())).length""",
                                matched_ids,
                            )
                            if still_new >= len(matched_ids):
                                pack_failed_msg = "OMSGuru kept all submitted order(s) in New with no active batch."
                                break

                if pack_failed_msg and not re.search(r"\b(?:Packed|Ready to ship)\s*:\s*[1-9]", post_status, re.I):
                    err_detail = f"OMSGuru Pack Failed: {pack_failed_msg}"
                    print(f"[FAST_FAIL] {channel_label} {err_detail}")
                    _log_process_run(
                        channel_label=channel_label,
                        action="Pack Failed",
                        count=0,
                        status="error",
                        message=f"{channel_label} [{dates_desc}] Batch {batch_name}: {err_detail}"[:450],
                        dry_run=False,
                    )
                    record_attention(
                        "pack_failed",
                        channel=channel_key,
                        batch_id=batch_name,
                        summary=f"{channel_label}: {err_detail}"[:450],
                        details={"oms_batch_id": new_batch_id, "reason": pack_failed_msg[:300]},
                        run_id=jr.run_id if jr else None,
                    )
                    finish_run(jr, status="error", current_step="pack failed", error_summary=err_detail[:400])
                    return 1

                step(jr, "packed", {"packed": packed_cnt, "batch_id": new_batch_id, "batch_name": batch_name})

                # 2) Dispatch ONLY this batch/matched IDs in packOrders -> moves Packed -> Ready to ship
                pack_filter_qs = (
                    urllib.parse.quote(json.dumps({"invoice_pack_log": {"0": new_batch_id}}, separators=(",", ":")))
                    if new_batch_id
                    else _channel_filter_qs(channel_id)
                )
                pack_url = f"{OMS_BASE}/orders/packOrders?filter={pack_filter_qs}"
                page.goto(pack_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                disp_msgs: list[str] = []
                disp_cnt = _select_specific_ids_and_submit(
                    page, target_set, "Dispatch Orders", modal_msg_out=disp_msgs
                )
                disp_err = next((m for m in disp_msgs if m.startswith(("MISSING_DIMENSIONS:", "ERROR:"))), "")
                if disp_cnt == 0 and not disp_err and re.search(r"\bPacked\s*:\s*[1-9]", post_status, re.I):
                    page.wait_for_timeout(3000)
                    page.goto(pack_url, wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1200)
                    disp_cnt = _select_specific_ids_and_submit(
                        page, target_set, "Dispatch Orders", modal_msg_out=disp_msgs
                    )
                    disp_err = next((m for m in disp_msgs if m.startswith(("MISSING_DIMENSIONS:", "ERROR:"))), "")
                if disp_err:
                    print(f"[FAST_FAIL] {channel_label} Dispatch Orders error: {disp_err}")
                if disp_cnt > 0 and not disp_err:
                    print(f"Submitted Dispatch Orders for {disp_cnt} {channel_label} order(s) (pack_done={pack_done})...")
                    deadline_d = time.time() + 75
                    while time.time() < deadline_d:
                        page.wait_for_timeout(3000)
                        if new_batch_id:
                            dstat = _read_batch_status(page, new_batch_id)
                            if dstat:
                                post_status = dstat
                            if "ready to ship" in post_status.lower() and not re.search(
                                r"\bPacked\s*:\s*[1-9]", post_status, re.I
                            ):
                                break
                        else:
                            page.goto(pack_url, wait_until="domcontentloaded", timeout=35000)
                            page.wait_for_timeout(1000)
                            remaining = page.evaluate(
                                """(ids) => Array.from(document.querySelectorAll('input.orders_cb_select'))
                                  .filter(el => ids.includes(el.value)).length""",
                                matched_ids,
                            )
                            if remaining == 0:
                                post_status = f"Ready to ship : {disp_cnt}"
                                break

                # 3) Queue bulk ZIP download & capture notification atomically across concurrent channel runs
                step(jr, "dispatched", {"ready": disp_cnt})
                doc_lock = ProfileLock("omsguru_docs", timeout_sec=60.0)
                doc_lock.acquire()
                try:
                    prev_links = {x["href"] for x in _get_notification_links(page)}
                    if new_batch_id:
                        if not re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I):
                            refreshed = _read_batch_status(page, new_batch_id)
                            if refreshed:
                                post_status = refreshed
                        doc_stage = "Ready to ship" if "ready to ship" in post_status.lower() or disp_cnt > 0 else "Packed"
                        page.goto(
                            f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{new_batch_id}/{doc_stage}",
                            wait_until="domcontentloaded",
                            timeout=35000,
                        )
                        page.wait_for_timeout(2000)
                    else:
                        disp_url = f"{OMS_BASE}/orders/dispatchOrders?filter={_channel_filter_qs(channel_id)}"
                        page.goto(disp_url, wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1500)
                        _select_specific_ids_and_submit(page, target_set, "Download Documents")
                        page.wait_for_timeout(2000)

                    oms_batch_short = 0
                    oms_sids: set[str] = set()
                    if new_batch_id:
                        try:
                            bdet = _read_batch_details(page, new_batch_id)
                            oms_batch_short = int(bdet.get("shortCount") or 0)
                            oms_sids = set(bdet.get("shipmentIds") or [])
                        except Exception:
                            pass

                    saved_files = _download_packing_docs(
                        ctx,
                        page,
                        prev_links,
                        channel_label=channel_label,
                        batch_name=batch_name,
                        run_tag=effective_tag,
                        wait_sec=90,
                        channel_keywords=cfg["keywords"],
                        sids=sorted(oms_sids) if oms_sids else None,
                    )
                finally:
                    doc_lock.release()
                print(f"Saved {len(saved_files)} {channel_label} doc(s):", [str(x) for x in saved_files])
                step(jr, "docs downloaded", {"files": [p.name for p in saved_files]})

                if new_batch_id and not re.search(r"\bReady to ship\s*:\s*[1-9]", post_status, re.I):
                    try:
                        refreshed_post = _read_batch_status(page, new_batch_id)
                        if refreshed_post:
                            post_status = refreshed_post
                    except Exception:
                        pass

                # If OMSGuru split pre-existing batch orders out of new_batch_id (e.g. 6 submitted -> 1 new + 5 in earlier batch),
                # fetch any other today batch for this channel holding Packed/Ready-to-ship orders before auditing.
                submitted_expected = max(1, len(matched_ids) - len(skipped_ch_orders))
                batch_reported_cnt = _extract_status_count(post_status, submitted_expected)
                if batch_reported_cnt < submitted_expected and new_batch_id:
                    print(
                        f"[WARN] {channel_label} batch {batch_name} has {batch_reported_cnt}/{submitted_expected} order(s); "
                        "checking other today batches for split orders..."
                    )
                    try:
                        page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1200)
                        today_dt = now_ist()
                        t_labels = {
                            today_dt.strftime("%B %d, %Y").replace(" 0", " "),
                            today_dt.strftime("%B %d, %Y"),
                            today_dt.strftime("%Y-%m-%d"),
                        }
                        extra_rows = page.evaluate(
                            """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 15).map(tr => {
                              const a = tr.querySelector('a[href*="/invoice_pack_logs/view/"]');
                              const id = a ? ((a.getAttribute('href').match(/\\/view\\/(\\d+)/)||[])[1]||'') : '';
                              return { id, txt: (tr.innerText || '').replace(/\\s+/g, ' ').trim() };
                            }).filter(x => x.id)"""
                        )
                        extra_batches = [
                            x for x in extra_rows
                            if x["id"] != new_batch_id
                            and any(tl in x["txt"] for tl in t_labels)
                            and any(k.lower() in x["txt"].lower() for k in cfg["keywords"])
                            and re.search(r"\b(?:Ready to ship|Packed)\s+[1-9]\d*", x["txt"], re.I)
                        ]
                        if extra_batches:
                            doc_lock.acquire()
                            try:
                                for eb in extra_batches[:2]:
                                    eb_id = eb["id"]
                                    eb_stat = _read_batch_status(page, eb_id)
                                    eb_stage = "Ready to ship" if "ready to ship" in eb_stat.lower() else "Packed"
                                    eb_prev = {x["href"] for x in _get_notification_links(page)}
                                    page.goto(
                                        f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{eb_id}/{eb_stage}",
                                        wait_until="domcontentloaded",
                                        timeout=35000,
                                    )
                                    page.wait_for_timeout(2000)
                                    try:
                                        eb_det = _read_batch_details(page, eb_id)
                                        oms_sids.update(eb_det.get("shipmentIds") or [])
                                    except Exception:
                                        pass
                                    eb_files = _download_packing_docs(
                                        ctx,
                                        page,
                                        eb_prev,
                                        channel_label=channel_label,
                                        batch_name=f"{batch_name}_{eb_id}",
                                        run_tag=effective_tag,
                                        wait_sec=75,
                                        channel_keywords=cfg["keywords"],
                                        sids=sorted(oms_sids) if oms_sids else None,
                                    )
                                    saved_files.extend(eb_files)
                                    print(f"[RECOVERY] Split batch {eb_id} fetched {len(eb_files)} doc(s).")
                            finally:
                                doc_lock.release()
                    except Exception as split_exc:
                        print(f"[WARN] Split batch check skipped ({split_exc})")

                # Refresh OMS KPI counts right after processing
                try:
                    scan_all_channel_counts(page)
                except Exception:
                    pass

                need_channel_audit = True
                cancel_init_m = re.search(r"\bCancel Init\s*:\s*(\d+)", post_status, re.I)
                cancel_init_cnt = int(cancel_init_m.group(1)) if cancel_init_m else 0
                adj_submitted = max(0, submitted_expected - cancel_init_cnt) if cancel_init_cnt > 0 else submitted_expected
                if cancel_init_cnt > 0 and adj_submitted < submitted_expected:
                    print(
                        f"[AUDIT] {channel_label} {batch_name}: excluding {cancel_init_cnt} 'Cancel Init' order(s) "
                        f"from expected count ({submitted_expected} -> {adj_submitted}).",
                        flush=True,
                    )
                expected_unique = max(adj_submitted, batch_reported_cnt)
                ch_ready_ok = bool(re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I))
        finally:
            close_portal_context(
                browser,
                ctx,
                cloud_object_name=oms_id["cloud_object_name"],
                domain_filter="omsguru",
                profile_dir=profile_dir,
                persist_cloud=(logged_in_ok and not dry_run and not bool(recover_ids)),
            )

    if recover_ids:
        finish_run(jr, status="ok", current_step="handing off packed batch", progress={"recover_ids": recover_ids})
        rc_rec = 0
        for idx, rid in enumerate(recover_ids):
            rtag = effective_tag if idx == 0 else f"{effective_tag}_{idx + 1}"
            rc_rec = max(
                rc_rec,
                process_batch_id(rid, channel_label=channel_label, dry_run=False, run_tag=rtag, target_date=day_str),
            )
        return rc_rec

    if locals().get("need_channel_audit"):
        dates_desc = "+".join(sorted(dates_set)) + (f" ({future_date})" if future_date else "")
        audit = _audit_and_recover_docs(
            channel_label=channel_label,
            batch_name=batch_name,
            expected_orders=expected_unique,
            saved_files=saved_files,
            oms_short=oms_batch_short,
            oms_shipment_ids=oms_sids,
            run_tag=effective_tag,
            date_ist=day_str,
            target_drive_dir=target_drive_dir,
        )
        saved_files = audit["saved_files"]
        docs_saved_ok = bool(audit["ok"])
        ok_flag = docs_saved_ok and ch_ready_ok
        emitted_names = [p.name for p in (audit.get("delta", {}).get("emitted_files") or [])]
        ch_failed_cnt = _status_failed_count(post_status)
        has_ch_partial = bool(skipped_ch_orders) or ch_failed_cnt > 0
        ch_status = ("partial" if has_ch_partial else "ok") if ok_flag else "error"
        packed_order_ids = _extract_order_ids_from_rows(matched_rows)
        step(
            jr,
            "audited",
            {
                "expected": audit["expected"],
                "label_pages": audit["label_pages"],
                "invoice_pages": audit["invoice_pages"],
                "new": len(skipped_ch_orders) if has_ch_partial else 0,
                "skipped": len(skipped_ch_orders),
                "order_ids": packed_order_ids,
                "expected_order_ids": packed_order_ids,
            },
        )
        try:
            from datetime import datetime, timedelta, timezone
            from print_queue import backfill_missing_df_mrp_in_to_print
            _now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
            for _d in (0, 1):
                backfill_missing_df_mrp_in_to_print((_now + timedelta(days=_d)).strftime('%Y-%m-%d'))
        except Exception as mrp_bf_exc:
            print(f"[WARN] DF MRP backfill skipped: {mrp_bf_exc}", flush=True)
        step(
            jr,
            "saved to Drive",
            {
                "drive_folder": str(target_drive_dir),
                "files": [p.name for p in saved_files],
                "emitted_files": emitted_names,
            },
        )
        skip_note = f" Skipped {len(skipped_ch_orders)} bad order(s): {', '.join(skipped_ch_orders[:3])}." if skipped_ch_orders else ""
        _log_process_run(
            channel_label=channel_label,
            action=f"Packed & Dispatched {audit['expected']} order(s)" if ok_flag else (f"Dispatch Pending ({audit['label_pages']}/{audit['expected']} docs saved)" if docs_saved_ok else f"Label Mismatch: {audit['label_pages']}/{audit['expected']}"),
            count=audit["expected"],
            status="success" if ok_flag else "error",
            message=f"{channel_label} [{dates_desc}] Batch {batch_name}: {post_status or 'Dispatched'}.{skip_note} {audit['summary']} ({len(saved_files)} file(s) in {target_drive_dir}).",
            dry_run=False,
        )
        ch_lbl_txt_ok, ch_inv_txt_ok, ch_lbl_ids, ch_inv_ids = _extract_doc_id_sets(
            saved_files, set(packed_order_ids)
        )
        ch_ver = verify_dispatch_id_sets(
            expected_ids=set(packed_order_ids),
            cancelled_ids=set(),
            label_ids=ch_lbl_ids,
            invoice_ids=ch_inv_ids,
            dispatch_pending=(not ch_ready_ok),
            oms_ready_to_ship=ch_ready_ok,
        )
        ch_inv_only = bool(audit.get("invoice_only_missing_label"))
        ch_can_auto_resolve = ok_flag and not ch_inv_only and (
            ch_ver["can_auto_resolve"]
            or (
                (not ch_lbl_txt_ok or not ch_inv_txt_ok)
                and not ch_ver["do_not_ship_order_ids"]
                and not has_ch_partial
                and audit["label_pages"] >= audit["expected"]
                and audit["invoice_pages"] >= audit["expected"]
            )
        )
        suppress_ch_ntfy = False
        if ch_failed_cnt > 0:
            record_attention(
                "pack_failed",
                channel=channel_key,
                batch_id=batch_name,
                summary=f"{channel_label} {batch_name}: {ch_failed_cnt} order(s) Failed in OMSGuru",
                details={"oms_batch_id": new_batch_id, "failed_count": ch_failed_cnt, "order_ids": packed_order_ids},
                run_id=jr.run_id if jr else None,
            )
        if ch_can_auto_resolve:
            resolve_attention(
                channel=channel_key,
                kinds=("missed_slot", "worker_error"),
                resolved_by="auto_resolved",
            )
            if packed_order_ids:
                resolve_attention(
                    channel=channel_key,
                    kinds=("label_mismatch", "dispatch_pending"),
                    order_ids=packed_order_ids,
                    resolved_by="auto_resolved",
                )
            resolve_attention(channel="omsguru", kinds=("session_expired",), resolved_by="auto_resolved")
        elif not ok_flag:
            if docs_saved_ok and not ch_inv_only and packed_order_ids and not ch_ver["do_not_ship_order_ids"]:
                resolve_attention(
                    channel=channel_key,
                    kinds=("label_mismatch",),
                    order_ids=packed_order_ids,
                    resolved_by="auto_resolved",
                )
            silent_ch = (not ch_inv_only) and _should_silent_retry(
                channel_key,
                do_not_ship_ids=ch_ver["do_not_ship_order_ids"],
                awb_mismatch=False,
            )
            suppress_ch_ntfy = silent_ch
            record_attention(
                "dispatch_pending" if (docs_saved_ok and not ch_inv_only) else "label_mismatch",
                channel=channel_key,
                batch_id=batch_name,
                summary=f"{channel_label} {batch_name}: {audit['summary']}"[:450],
                details={
                    "oms_batch_id": new_batch_id,
                    "expected": audit["expected"],
                    "label_pages": audit["label_pages"],
                    "invoice_pages": audit["invoice_pages"],
                    "invoice_only_missing_label": ch_inv_only,
                    "order_ids": packed_order_ids,
                    "missing_order_ids": ch_ver["missing"],
                    "do_not_ship_order_ids": ch_ver["do_not_ship_order_ids"],
                },
                run_id=jr.run_id if jr else None,
                status="retrying" if silent_ch else "open",
            )
        finish_run(
            jr,
            status=ch_status,
            current_step="saved to Drive" if ok_flag else "label mismatch",
            error_summary="" if ok_flag else audit["summary"][:400],
        )

    try:
        from notify_ntfy import send_ntfy_card

        ch_ok = locals().get("audit", {}).get("ok", bool(saved_files))
        if not ch_ok and not locals().get("suppress_ch_ntfy", False):
            send_ntfy_card(
                title=f"{'OMSGuru Dispatched' if ch_ok else 'Label Mismatch'}: {channel_label}",
                subtitle=f"Batch {batch_name} • {len(matched_ids)} Order(s)",
                status="success" if ch_ok else "error",
                metrics=[
                    ("Orders", str(len(matched_ids))),
                    ("Docs Saved", str(len(saved_files))),
                    ("Channel", channel_label.replace("Amazon ", "")),
                ],
                rows=[
                    ("Batch", channel_label, batch_name),
                    ("Date Filter", "SLA", ", ".join(sorted(dates_set))),
                    ("Audit", "OMSGuru", locals().get("audit", {}).get("summary") or post_status or "Ready to ship"),
                ],
                footer=f"Folder: {target_drive_dir}",
                click_url="https://ehomekart-sales-pulse.vercel.app/",
                priority="default" if ch_ok else "high",
            )
    except Exception as exc:
        print(f"Note: ntfy card skipped ({exc})")

    return 0 if locals().get("ok_flag", True) else 1


def _find_pending_flex_batches(
    page: Page,
    ignore_cooldown: bool = False,
    skipped_out: list[str] | None = None,
) -> list[dict[str, str]]:
    page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)
    if _ensure_warehouse_and_reload(page):
        page.reload(wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(1500)

    rows = page.evaluate(
        """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 20).map(tr => {
          const link = tr.querySelector('a[href*="/invoice_pack_logs/view/"]');
          const txt = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
          const m = link ? link.getAttribute('href').match(/\\/view\\/(\\d+)/) : null;
          return {
            batchId: m ? m[1] : '',
            txt
          };
        })"""
    )
    out: list[dict[str, str]] = []
    today_dt = now_ist()
    today_labels = {
        today_dt.strftime("%B %d, %Y").replace(" 0", " "),
        today_dt.strftime("%B %d, %Y"),
    }
    stuck_map = {} if ignore_cooldown else read_stuck_batches()
    now_ts = time.time()
    for r in rows:
        txt = r.get("txt") or ""
        bid = r.get("batchId") or ""
        if not bid or "Amazon Flex" not in txt:
            continue
        is_today = any(tl in txt for tl in today_labels)
        has_new = bool(re.search(r"\bNew\s+[1-9]\d*", txt))
        has_packed = bool(re.search(r"\bPacked\s+[1-9]\d*", txt))
        if not (has_new or (is_today and has_packed)):
            continue
        if not ignore_cooldown and float(stuck_map.get(f"batch_{bid}") or 0.0) > now_ts:
            name_m = re.match(r"^([A-Za-z0-9_-]+)", txt)
            b_disp = name_m.group(1) if name_m else bid
            if skipped_out is not None and b_disp not in skipped_out:
                skipped_out.append(b_disp)
            print(f"Skipping cooled-down Flex batch {b_disp} (id={bid}, stuck New orders in 60m cooldown).")
            continue
        name_m = re.match(r"^([A-Za-z0-9_-]+)", txt)
        out.append({
            "batch_id": bid,
            "batch_name": name_m.group(1) if name_m else bid,
            "summary": txt[:140],
        })
    return out


def _log_process_run(*, channel_label: str, action: str, count: int, status: str, message: str, dry_run: bool) -> None:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return
    try:
        from supabase import create_client

        dt = now_ist()
        create_client(url, key).table("ads_budget_logs").insert(
            {
                "run_at": dt.astimezone(timezone.utc).isoformat(),
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": f"OMSGuru ({channel_label})",
                "mode": "oms_process",
                "rule_label": "OMSGuru Order Pack",
                "budget_action": action,
                "campaigns_count": count,
                "status": status,
                "message": message[:500],
                "dry_run": dry_run,
            }
        ).execute()
    except Exception as exc:
        print(f"Note: could not log oms_process run ({exc})")


def process_batch_id(
    batch_id: str,
    *,
    channel_label: str = "Amazon Flex",
    dry_run: bool = False,
    run_tag: str | None = None,
    target_date: str = "",
    shared_ctx: Any | None = None,
    shared_page: Any | None = None,
    skip_final_scan: bool = False,
    warehouse_verified: bool = False,
) -> int:
    with start_run(
        "scan" if dry_run else "process",
        channel=channel_label,
        initial_step="queued",
        progress={"batch_id": batch_id, "dry_run": dry_run, "target_date": resolve_target_date_ist(target_date)},
    ) as jr:
        return _process_batch_id_impl(
            batch_id,
            channel_label=channel_label,
            dry_run=dry_run,
            run_tag=run_tag,
            target_date=target_date,
            jr=jr,
            shared_ctx=shared_ctx,
            shared_page=shared_page,
            skip_final_scan=skip_final_scan,
            warehouse_verified=warehouse_verified,
        )


def _process_batch_id_impl(
    batch_id: str,
    *,
    channel_label: str = "Amazon Flex",
    dry_run: bool = False,
    run_tag: str | None = None,
    target_date: str = "",
    jr: OpsRunJournal | None = None,
    shared_ctx: Any | None = None,
    shared_page: Any | None = None,
    skip_final_scan: bool = False,
    warehouse_verified: bool = False,
) -> int:
    run_dt = now_ist()
    day_str = resolve_target_date_ist(target_date, run_dt)
    effective_tag = run_tag or make_run_timestamp(run_dt)
    target_drive_dir = get_channel_dir(channel_label, date_ist=day_str, run_tag=effective_tag, create=False)
    packed_orders = 0
    dispatched_orders = 0
    processed_orders = 0
    saved_files: list[Path] = []
    batch_name = batch_id
    try:
        existing_artifacts = has_already_dispatched_artifact(day_str, channel_label, batch_id)
        if existing_artifacts:
            print(
                f"[IDEMPOTENT_GUARD] {channel_label} batch {batch_id} already has non-empty artifact(s): "
                f"{', '.join(existing_artifacts[:5])} (continuing for partial/retry safety).",
                flush=True,
            )
    except Exception as ig_exc:
        print(f"[IDEMPOTENT_GUARD] check skipped for {batch_id} ({ig_exc})", flush=True)
    post_status = ""
    should_audit_batch = False
    is_dispatch_only = False
    batch_ready_ok = False
    oms_short = 0
    oms_shipment_ids: set[str] = set()
    audit_result: dict[str, Any] = {"ok": False, "expected": 0, "label_pages": 0, "invoice_pages": 0, "summary": ""}

    oms_id = _resolve_oms_identity(channel_label)
    owns_browser = shared_ctx is None
    with (sync_playwright() if owns_browser else contextlib.nullcontext()) as p:
        if owns_browser:
            browser, ctx, source, profile_dir = open_portal_context(
                p,
                profile_name=oms_id["profile_name"],
                cloud_object_name=oms_id["cloud_object_name"],
                env_keys=oms_id["env_keys"],
                local_fallbacks=oms_id["local_fallbacks"],
                tmp_out=oms_id["tmp_out"],
                domain_filter="omsguru",
                headless=True,
                viewport={"width": 1440, "height": 900},
                accept_downloads=True,
                ephemeral=(dry_run and os.name != "nt"),
            )
            print(f"Loaded OMSGuru session from {source}")
            try:
                from playwright_utils import attach_fast_asset_blocking
                attach_fast_asset_blocking(ctx, allow_visuals=False)
            except Exception:
                pass
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.on("dialog", lambda d: d.accept())
        else:
            browser = None
            ctx = shared_ctx
            profile_dir = None
            page = shared_page if shared_page is not None else (ctx.pages[0] if ctx.pages else ctx.new_page())
            print(f"Reusing open OMSGuru session for batch {batch_id}")
        logged_in_ok = True

        try:
            # 1) Inspect batch details first
            page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
            if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                relogin_ok, _ = try_auto_relogin(page, oms_id["relogin_portal"])
                if relogin_ok:
                    page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1500)
            if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                logged_in_ok = False
                print("SESSION_EXPIRED: OMSGuru redirected to login.")
                _log_process_run(
                    channel_label=channel_label,
                    action="Session Expired",
                    count=0,
                    status="error",
                    message="OMSGuru session expired before packing.",
                    dry_run=dry_run,
                )
                record_attention(
                    "session_expired",
                    channel="omsguru",
                    batch_id=batch_name,
                    summary="OMSGuru session expired before packing.",
                    details={"oms_batch_id": batch_id},
                    run_id=jr.run_id if jr else None,
                )
                finish_run(jr, status="error", current_step="session expired", error_summary="OMSGuru session expired before packing.")
                return 2

            if not warehouse_verified:
                _ensure_warehouse_and_reload(page)
            batch_meta = _read_batch_details(page, batch_id)
            if batch_meta.get("batchName"):
                batch_name = batch_meta["batchName"]
            oms_short = int(batch_meta.get("shortCount") or 0)
            oms_shipment_ids: set[str] = set(batch_meta.get("readyShipmentIds") or batch_meta.get("shipmentIds") or [])
            oms_new_shipment_ids: set[str] = set(batch_meta.get("newShipmentIds") or [])
            oms_sid_to_order_id: dict[str, str] = dict(batch_meta.get("sidToOrderId") or {})
            audit_result: dict[str, Any] = {"ok": False, "expected": 0, "label_pages": 0, "invoice_pages": 0, "summary": ""}
            step(
                jr,
                "opened OMSGuru",
                {
                    "batch_name": batch_name,
                    "ready": max(0, len(oms_shipment_ids) - len(oms_new_shipment_ids)),
                    "new": len(oms_new_shipment_ids),
                    "short": oms_short,
                },
            )

            # 2) Check New Orders & Packed Orders filtered by this batch
            filter_url = f"{OMS_BASE}/orders/newOrders?filter=%7B%22invoice_pack_log%22%3A%7B%220%22%3A%22{batch_id}%22%7D%7D"
            pack_orders_url = f"{OMS_BASE}/orders/packOrders?filter=%7B%22invoice_pack_log%22%3A%7B%220%22%3A%22{batch_id}%22%7D%7D"

            page.goto(filter_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1800)
            _maximize_page_size(page)

            row_info = page.evaluate(
                """() => Array.from(document.querySelectorAll('table tbody tr')).map(tr => ({
                  txt: (tr.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 180),
                  hasCb: !!tr.querySelector('input.orders_cb_select')
                })).filter(r => r.hasCb)"""
            )
            new_visible = len(row_info)
            print(f"Batch {batch_name} (id={batch_id}) -> {new_visible} New order(s) visible on page 1:")
            for r in row_info[:10]:
                print("  *", r["txt"])

            if new_visible == 0:
                page.goto(pack_orders_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                _maximize_page_size(page)
                packed_visible = page.locator("input.orders_cb_select").count()
                if packed_visible == 0:
                    pre_stat = _read_batch_status(page, batch_id)
                    saved_phase = get_batch_phase(batch_id)
                    if (saved_phase == "dispatched" or re.search(r"\bReady to ship\s*:\s*[1-9]", pre_stat, re.I)) and not dry_run:
                        post_status = pre_stat or "Ready to ship : 1"
                        processed_orders = _extract_status_count(pre_stat, max(1, len(oms_shipment_ids)))
                        print(f"Batch {batch_name} ({batch_id}) phase={saved_phase or 'ready'} ({pre_stat}); skipping dispatch and downloading docs...")
                        doc_lock = ProfileLock("omsguru_docs", timeout_sec=60.0)
                        doc_lock.acquire()
                        try:
                            prev_links = {x["href"] for x in _get_notification_links(page)}
                            _goto_queue_doc_download(
                                page,
                                f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{batch_id}/Ready to ship",
                            )
                            page.wait_for_timeout(1500)
                            saved_files = _download_packing_docs(
                                ctx,
                                page,
                                prev_links,
                                channel_label=channel_label,
                                batch_name=batch_name,
                                run_tag=effective_tag,
                                wait_sec=75,
                                channel_keywords=[channel_label],
                                sids=sorted(oms_shipment_ids) if oms_shipment_ids else None,
                            )
                            step(jr, "docs downloaded", {"files": [p.name for p in saved_files]})
                        finally:
                            doc_lock.release()
                        is_dispatch_only = True
                        should_audit_batch = True
                        batch_ready_ok = True
                    else:
                        _log_process_run(
                            channel_label=channel_label,
                            action="0 New/Packed orders",
                            count=0,
                            status="no_action",
                            message=f"Batch {batch_name} has 0 remaining New/Packed orders.",
                            dry_run=dry_run,
                        )
                        finish_run(jr, status="ok", current_step="0 orders remaining")
                        return 0
                elif dry_run:
                    _log_process_run(
                        channel_label=channel_label,
                        action=f"Dry Run: {packed_visible} packed ready",
                        count=packed_visible,
                        status="dry_run",
                        message=f"Would dispatch {packed_visible} packed order(s) in {batch_name} to {target_drive_dir}.",
                        dry_run=True,
                    )
                    finish_run(jr, status="ok", current_step="dry run done", progress={"packed": packed_visible})
                    return 0
                else:
                    doc_lock = ProfileLock("omsguru_docs", timeout_sec=60.0)
                    doc_lock.acquire()
                    try:
                        prev_links = {x["href"] for x in _get_notification_links(page)}
                        dispatched_orders, post_status = _bulk_submit_until_settled(
                            page,
                            pack_orders_url,
                            "Dispatch Orders",
                            batch_id,
                            batch_name,
                            r"\bPacked\s*:\s*[1-9]",
                            max_wait_sec=22,
                        )
                        processed_orders = _extract_status_count(post_status, packed_visible)
                        print("POST_DISPATCH_STATUS:", post_status)
                        set_batch_phase(batch_id, "dispatched", batch_name=batch_name, channel=channel_label)
                        step(jr, "dispatched", {"ready": processed_orders, "packed": packed_visible})
                        doc_stage = "Ready to ship" if "ready to ship" in post_status.lower() else "Packed"
                        _goto_queue_doc_download(page, f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{batch_id}/{doc_stage}")
                        page.wait_for_timeout(1500)
                        saved_files = _download_packing_docs(
                            ctx,
                            page,
                            prev_links,
                            channel_label=channel_label,
                            batch_name=batch_name,
                            run_tag=effective_tag,
                            wait_sec=75,
                            channel_keywords=[channel_label],
                            sids=sorted(oms_shipment_ids) if oms_shipment_ids else None,
                        )
                        if saved_files:
                            set_batch_phase(batch_id, "docs_downloaded", batch_name=batch_name, channel=channel_label)
                        step(jr, "docs downloaded", {"files": [p.name for p in saved_files]})
                        if not re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I):
                            refreshed_b = _read_batch_status(page, batch_id)
                            if refreshed_b:
                                post_status = refreshed_b
                    finally:
                        doc_lock.release()
                    if not skip_final_scan:
                        try:
                            scan_all_channel_counts(page)
                        except Exception:
                            pass
                    is_dispatch_only = True
                    should_audit_batch = True
                    batch_ready_ok = bool(re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I))
            else:
                if dry_run:
                    _log_process_run(
                        channel_label=channel_label,
                        action=f"Dry Run: {new_visible} ready",
                        count=new_visible,
                        status="dry_run",
                        message=f"Would pack & dispatch {new_visible}+ order(s) in {batch_name} -> {target_drive_dir}.",
                        dry_run=True,
                    )
                    finish_run(jr, status="ok", current_step="dry run done", progress={"new": new_visible})
                    return 0

                # 3) Run Pack -> Dispatch -> Bulk ZIP Download (document handshake protected across parallel runners)
                doc_lock = ProfileLock("omsguru_docs", timeout_sec=60.0)
                doc_lock.acquire()
                skipped_batch_orders: list[str] = []
                try:
                    prev_links = {x["href"] for x in _get_notification_links(page)}

                    packed_orders, post_status = _bulk_submit_until_settled(
                        page,
                        filter_url,
                        "Pack Orders",
                        batch_id,
                        batch_name,
                        r"\b(?:New|Processing|In Progress)\s*:\s*[1-9]",
                        max_wait_sec=65,
                        skipped_out=skipped_batch_orders,
                    )
                    print("POST_PACK_STATUS:", post_status or "(checking notifications)")
                    step(jr, "packed", {"packed": packed_orders})

                    dispatched_orders, post_status = _bulk_submit_until_settled(
                        page,
                        pack_orders_url,
                        "Dispatch Orders",
                        batch_id,
                        batch_name,
                        r"\bPacked\s*:\s*[1-9]",
                        max_wait_sec=22,
                        skipped_out=skipped_batch_orders,
                    )
                    print("POST_DISPATCH_STATUS:", post_status)

                    processed_orders = _extract_status_count(post_status, max(new_visible, len(oms_shipment_ids)))
                    set_batch_phase(batch_id, "dispatched", batch_name=batch_name, channel=channel_label)
                    step(jr, "dispatched", {"ready": processed_orders, "packed": packed_orders})
                    if skipped_batch_orders:
                        post_status = f"{post_status} | Skipped {len(skipped_batch_orders)} bad: {', '.join(skipped_batch_orders[:3])}"

                    # 4) Queue bulk Packing Document download for the entire batch directly from OMSGuru batch view
                    doc_stage = "Ready to ship" if "ready to ship" in post_status.lower() else "Packed"
                    _goto_queue_doc_download(page, f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{batch_id}/{doc_stage}")
                    page.wait_for_timeout(2000)

                    try:
                        post_det = _read_batch_details(page, batch_id)
                        oms_short = int(post_det.get("shortCount") or oms_short)
                        oms_shipment_ids = set(post_det.get("readyShipmentIds") or post_det.get("shipmentIds") or oms_shipment_ids)
                        oms_new_shipment_ids = set(post_det.get("newShipmentIds") or [])
                        if isinstance(post_det.get("sidToOrderId"), dict):
                            oms_sid_to_order_id.update(post_det["sidToOrderId"])
                    except Exception:
                        pass

                    saved_files = _download_packing_docs(
                        ctx,
                        page,
                        prev_links,
                        channel_label=channel_label,
                        batch_name=batch_name,
                        run_tag=effective_tag,
                        wait_sec=75,
                        channel_keywords=[channel_label],
                        sids=sorted(oms_shipment_ids) if oms_shipment_ids else None,
                    )
                    step(jr, "docs downloaded", {"files": [p.name for p in saved_files]})
                    if not re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I):
                        refreshed_b = _read_batch_status(page, batch_id)
                        if refreshed_b:
                            post_status = refreshed_b
                finally:
                    doc_lock.release()

                if oms_new_shipment_ids:
                    rec = _sync_selected_orders_and_recheck(page, batch_id, batch_name, filter_url, max_attempts=2)
                    if rec.get("reconciled"):
                        rec_det = rec.get("details") or {}
                        oms_new_shipment_ids = set(rec_det.get("newShipmentIds") or [])
                        oms_shipment_ids = set(rec_det.get("readyShipmentIds") or rec_det.get("shipmentIds") or oms_shipment_ids)
                        if isinstance(rec_det.get("sidToOrderId"), dict):
                            oms_sid_to_order_id.update(rec_det["sidToOrderId"])
                        if rec.get("status"):
                            post_status = rec["status"]
                        print(
                            f"[SYNC_RECOVERY] Reconciled {batch_name} via Sync Selected Orders "
                            f"({rec.get('attempts')} attempt(s)) -> {post_status}"
                        )
                        att_ch = "flex" if "flex" in channel_label.lower() else channel_label
                        resolve_attention(channel=att_ch, kinds=("stuck_new",), batch_id=batch_name, resolved_by="sync_selected_orders")

                if oms_new_shipment_ids:
                    failed_reason = _inspect_failed_pack_reason(page, batch_name, sorted(oms_new_shipment_ids))
                    if failed_reason:
                        post_status = f"{post_status} | Stuck reason: {failed_reason}"
                    att_ch = "flex" if "flex" in channel_label.lower() else channel_label
                    att_sids = sorted(oms_new_shipment_ids)
                    record_attention(
                        "stuck_new",
                        channel=att_ch,
                        batch_id=batch_name,
                        shipment_id=att_sids[0],
                        summary=(
                            f"{batch_name}: {len(att_sids)} order(s) stuck in New ({', '.join(att_sids[:3])})"
                            + (f" — {failed_reason}" if failed_reason else "")
                        ),
                        details={
                            "oms_batch_id": batch_id,
                            "new_sids": att_sids,
                            "reason": failed_reason,
                        },
                        run_id=jr.run_id if jr else None,
                    )
                if not skip_final_scan:
                    try:
                        scan_all_channel_counts(page)
                    except Exception:
                        pass
                should_audit_batch = True
                batch_ready_ok = bool(re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", post_status, re.I))
        finally:
            if owns_browser:
                close_portal_context(
                    browser,
                    ctx,
                    cloud_object_name=oms_id["cloud_object_name"],
                    domain_filter="omsguru",
                    profile_dir=profile_dir,
                    persist_cloud=(logged_in_ok and not dry_run),
                )

    if not should_audit_batch:
        finish_run(jr, status="ok", current_step="finished")
        return 0

    audit_result = _audit_and_recover_docs(
        channel_label=channel_label,
        batch_name=batch_name,
        expected_orders=processed_orders,
        saved_files=saved_files,
        oms_short=oms_short,
        oms_shipment_ids=oms_shipment_ids,
        run_tag=effective_tag,
        date_ist=day_str,
        target_drive_dir=target_drive_dir,
        oms_new_shipment_ids=oms_new_shipment_ids,
        oms_sid_to_order_id=oms_sid_to_order_id,
        emit_packet=True,
    )
    saved_files = audit_result["saved_files"]
    processed_orders = audit_result["expected"]
    # Stamp 60m cooldown ONLY AFTER recovery runs and ONLY if the batch still failed / has unrecovered New orders.
    if oms_new_shipment_ids and not audit_result.get("ok"):
        mark_batch_cooldown(f"batch_{batch_id}", cooldown_minutes=60)
    print(f"Saved {len(saved_files)} document(s) to Drive:", [str(p) for p in saved_files])

    emitted_names = [p.name for p in (audit_result.get("delta", {}).get("emitted_files") or [])]
    docs_batch_ok = bool(audit_result["ok"])
    ok_batch = docs_batch_ok and batch_ready_ok
    batch_failed_cnt = _status_failed_count(locals().get("post_status") or "")
    raw_skipped_batch = list(locals().get("skipped_batch_orders") or [])
    final_lbl_pages = int(audit_result.get("label_pages", 0) or 0)
    # If every order in the batch caught up to Ready/Packed & was emitted with 0 remaining New/Failed,
    # earlier binary-split errors were transient OMSGuru sync lag rather than genuinely skipped orders.
    if (
        raw_skipped_batch
        and ok_batch
        and not oms_new_shipment_ids
        and batch_failed_cnt == 0
        and final_lbl_pages >= processed_orders
        and len(oms_shipment_ids) <= final_lbl_pages
    ):
        print(
            f"[RECONCILED_SKIPPED] {batch_name}: {len(raw_skipped_batch)} isolated order(s) "
            f"caught up and emitted ({final_lbl_pages}/{processed_orders} labels); clearing false partial."
        )
        raw_skipped_batch = []
        if "post_status" in locals() and isinstance(post_status, str):
            post_status = re.sub(r"\s*\|\s*Skipped\s+\d+\s+bad:[^|]*", "", post_status).strip()
    has_partial = bool(oms_new_shipment_ids) or bool(raw_skipped_batch) or batch_failed_cnt > 0
    batch_run_status = ("partial" if has_partial else "ok") if ok_batch else "error"
    batch_order_ids = sorted({str(v).strip() for v in (oms_sid_to_order_id or {}).values() if str(v).strip()})
    expected_batch_ids = set(batch_order_ids) if batch_order_ids else set(oms_shipment_ids)
    # Build AWB/SID -> order_id map for exact ID-set verification
    awb_map_batch: dict[str, str] = {
        str(k).strip().upper(): str(v).strip()
        for k, v in (oms_sid_to_order_id or {}).items()
        if k and v
    }
    b_lbl_txt_ok, b_inv_txt_ok, b_lbl_ids, b_inv_ids = _extract_doc_id_sets(
        saved_files, expected_batch_ids, awb_to_order_id=awb_map_batch
    )
    b_ver = verify_dispatch_id_sets(
        expected_ids=expected_batch_ids,
        cancelled_ids=set(),
        label_ids=b_lbl_ids,
        invoice_ids=b_inv_ids,
        awb_to_order_id=awb_map_batch,
        dispatch_pending=(not batch_ready_ok),
        oms_ready_to_ship=batch_ready_ok,
    )
    # Record saved shipment_docs ledger entries (best-effort; flags AWB mismatch immediately)
    # Mark batch phase "docs_downloaded" ONLY after verification passes cleanly (never on label_pages=0 partial saves).
    if ok_batch and not has_partial and b_ver.get("ok", True) and saved_files:
        set_batch_phase(batch_id, "docs_downloaded", batch_name=batch_name, channel=channel_label)
    elif saved_files:
        set_batch_phase(batch_id, "partial_docs", batch_name=batch_name, channel=channel_label)
    batch_awb_mismatches: list[dict[str, Any]] = []
    if ok_batch and oms_shipment_ids and emitted_names:
        lbl_fname = next((n for n in emitted_names if "label" in n.lower()), emitted_names[0])
        inv_fname = next((n for n in emitted_names if "invoice" in n.lower()), "")
        for sid in sorted(oms_shipment_ids):
            claim_shipment_doc(sid, "label", source="oms_process", batch_id=batch_name)
            res_l = mark_shipment_doc_saved(sid, "label", file_name=lbl_fname)
            if res_l.get("awb_mismatch"):
                batch_awb_mismatches.append(res_l)
            if inv_fname:
                claim_shipment_doc(sid, "invoice", source="oms_process", batch_id=batch_name)
                mark_shipment_doc_saved(sid, "invoice", file_name=inv_fname)

    batch_can_auto_resolve = ok_batch and not batch_awb_mismatches and (
        b_ver["can_auto_resolve"]
        or (
            (not b_lbl_txt_ok or not b_inv_txt_ok)
            and not b_ver["do_not_ship_order_ids"]
            and not has_partial
            and final_lbl_pages >= processed_orders
            and int(audit_result.get("invoice_pages", 0) or 0) >= processed_orders
        )
    )
    step(
        jr,
        "audited",
        {
            "expected": processed_orders,
            "label_pages": final_lbl_pages,
            "invoice_pages": audit_result.get("invoice_pages", 0),
            "short": oms_short,
            "new": len(oms_new_shipment_ids),
            "skipped": len(raw_skipped_batch),
            "order_ids": batch_order_ids,
            "expected_order_ids": sorted(expected_batch_ids),
            "awb_to_order_id": awb_map_batch,
            "do_not_ship_order_ids": b_ver["do_not_ship_order_ids"],
        },
    )
    try:
        from datetime import datetime, timedelta, timezone
        from print_queue import backfill_missing_df_mrp_in_to_print
        _now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        for _d in (0, 1):
            backfill_missing_df_mrp_in_to_print((_now + timedelta(days=_d)).strftime('%Y-%m-%d'))
    except Exception as mrp_bf_exc:
        print(f"[WARN] DF MRP backfill skipped: {mrp_bf_exc}", flush=True)
    step(
        jr,
        "saved to Drive",
        {
            "drive_folder": str(target_drive_dir),
            "files": [p.name for p in saved_files],
            "emitted_files": emitted_names,
        },
    )

    att_ch = "flex" if "flex" in channel_label.lower() else channel_label
    suppress_batch_ntfy = False
    if batch_failed_cnt > 0:
        record_attention(
            "pack_failed",
            channel=att_ch,
            batch_id=batch_name,
            summary=f"{channel_label} {batch_name}: {batch_failed_cnt} order(s) Failed in OMSGuru",
            details={"oms_batch_id": batch_id, "failed_count": batch_failed_cnt, "order_ids": batch_order_ids},
            run_id=jr.run_id if jr else None,
        )
    if batch_awb_mismatches:
        record_attention(
            "label_mismatch",
            channel=att_ch,
            batch_id=batch_name,
            summary=str(batch_awb_mismatches[0].get("message") or f"DO NOT SHIP OLD LABEL ({batch_name})")[:450],
            details={
                "oms_batch_id": batch_id,
                "awb_mismatch": True,
                "do_not_ship_order_ids": [str(m.get("old_awb") or "") for m in batch_awb_mismatches if m.get("old_awb")],
            },
            run_id=jr.run_id if jr else None,
            status="open",
        )
    batch_inv_only = bool(audit_result.get("invoice_only_missing_label"))
    if batch_can_auto_resolve and not batch_inv_only:
        resolve_attention(channel=att_ch, kinds=("missed_slot", "worker_error"), resolved_by="auto_resolved")
        resolve_kinds: tuple[str, ...] = ("label_mismatch", "dispatch_pending", "pack_failed")
        if not has_partial:
            resolve_kinds = resolve_kinds + ("stuck_new",)
        resolve_attention(channel=att_ch, kinds=resolve_kinds, batch_id=batch_name, resolved_by="auto_reconciled")
        resolve_attention(channel="omsguru", kinds=("session_expired",), resolved_by="auto_resolved")
    elif not ok_batch or batch_inv_only:
        if docs_batch_ok and not batch_inv_only and not b_ver["do_not_ship_order_ids"] and not batch_awb_mismatches:
            resolve_attention(channel=att_ch, kinds=("label_mismatch",), batch_id=batch_name, resolved_by="auto_resolved")
        silent_batch = (not batch_inv_only) and _should_silent_retry(
            att_ch,
            do_not_ship_ids=b_ver["do_not_ship_order_ids"],
            awb_mismatch=bool(batch_awb_mismatches),
        )
        suppress_batch_ntfy = silent_batch
        record_attention(
            "dispatch_pending" if (docs_batch_ok and not batch_inv_only) else "label_mismatch",
            channel=att_ch,
            batch_id=batch_name,
            summary=f"{batch_name}: {audit_result.get('summary', 'Label mismatch')}"[:450],
            details={
                "oms_batch_id": batch_id,
                "expected": processed_orders,
                "label_pages": audit_result.get("label_pages", 0),
                "invoice_pages": audit_result.get("invoice_pages", 0),
                "invoice_only_missing_label": batch_inv_only,
                "order_ids": batch_order_ids,
                "missing_order_ids": b_ver["missing"],
                "do_not_ship_order_ids": b_ver["do_not_ship_order_ids"],
                "awb_mismatch": bool(batch_awb_mismatches),
            },
            run_id=jr.run_id if jr else None,
            status="retrying" if silent_batch else "open",
        )
    finish_run(
        jr,
        status=batch_run_status,
        current_step="saved to Drive" if ok_batch else "label mismatch",
        error_summary="" if ok_batch else audit_result.get("summary", "")[:400],
    )
    verb = "Dispatched" if is_dispatch_only else "Packed & Dispatched"
    _log_process_run(
        channel_label=channel_label,
        action=f"{verb} {processed_orders} order(s)" if ok_batch else f"Label Mismatch: {audit_result['label_pages']}/{processed_orders}",
        count=processed_orders,
        status="success" if ok_batch else "error",
        message=f"Batch {batch_name}: {post_status or 'Pack submitted'}. {audit_result['summary']} ({len(saved_files)} file(s) in {target_drive_dir}).",
        dry_run=False,
    )

    # Send crisp PNG summary card via ntfy outside Playwright loop (suppressed on silent Attempt-1 retry)
    try:
        from notify_ntfy import send_ntfy_card

        ntfy_ok = bool(audit_result.get("ok")) and not batch_awb_mismatches
        if (
            not ntfy_ok
            and not suppress_batch_ntfy
            and should_emit_error_ntfy(
                is_ok=False,
                silent_retry=suppress_batch_ntfy,
                auto_reconciled=bool(batch_can_auto_resolve and not batch_inv_only),
                invoice_only_missing_label=batch_inv_only,
                awb_mismatch=bool(batch_awb_mismatches),
                zero_docs_post_reconcile=(int(audit_result.get("label_pages", 0) or 0) == 0 and int(audit_result.get("invoice_pages", 0) or 0) == 0),
            )
        ):
            rows = [
                ("Batch ID", channel_label, batch_name),
                ("Post Status", "OMSGuru", post_status or "Submitted"),
                ("Label Audit", "Docs Check", audit_result.get("summary") or f"{len(saved_files)} file(s)"),
            ]
            send_ntfy_card(
                title=f"{'DO NOT SHIP OLD LABEL' if batch_awb_mismatches else 'Label Mismatch'}: {channel_label}",
                subtitle=f"Batch {batch_name} • Action Needed",
                status="error",
                metrics=[
                    ("Orders", str(processed_orders)),
                    ("Labels", f"{audit_result.get('label_pages', 0)}/{processed_orders}"),
                    ("Invoices", str(audit_result.get("invoice_pages", 0))),
                ],
                rows=rows,
                footer=f"Folder: {target_drive_dir}",
                click_url="https://ehomekart-sales-pulse.vercel.app/",
                priority="max" if batch_awb_mismatches else "high",
            )
    except Exception as exc:
        print(f"Note: ntfy card skipped ({exc})")

    return 0 if ok_batch else 1


def _should_yield_for_waiting_process_job(
    current_channel: str,
    *,
    min_wait_sec: float = 120.0,
    client: Any = None,
) -> dict[str, Any] | None:
    """Check ops_jobs for any queued `process` job on another channel waiting > min_wait_sec.

    Returns the waiting job row (so caller can log/yield cleanly and re-enqueue remaining batches),
    or None if no other channel is starving.
    """
    try:
        sb = client
        if sb is None:
            from amazon_session_store import _get_supabase_client

            sb = _get_supabase_client()
        if sb is None:
            return None
        cur_ch = str(current_channel or "").strip().lower()
        rows = (
            sb.table("ops_jobs")
            .select("id,channel,created_at,status,type")
            .eq("type", "process")
            .eq("status", "queued")
            .order("created_at", desc=False)
            .limit(10)
            .execute()
            .data
            or []
        )
        now_dt = datetime.now(timezone.utc)
        for row in rows:
            rch = str(row.get("channel") or "").strip().lower()
            if not rch or rch == cur_ch:
                continue
            ca = str(row.get("created_at") or "").strip()
            if not ca:
                continue
            if ca.endswith("Z"):
                ca = ca[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(ca)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                wait_sec = (now_dt - dt).total_seconds()
                if wait_sec > min_wait_sec:
                    return row
            except Exception:
                continue
    except Exception:
        return None
    return None


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-id", help="Explicit OMSGuru invoice_pack_log ID (e.g. 24625001)")
    parser.add_argument(
        "--channel",
        default="flex",
        help="Channel key: flex, df, fc (firstcry), flipkart, or comma-separated (or 'all')",
    )
    parser.add_argument("--dates", default="today,tomorrow", help="Comma-separated SLA filter: today,tomorrow,future")
    parser.add_argument("--future-date", default="", help="Optional specific YYYY-MM-DD future SLA date")
    parser.add_argument("--target-date", default="", help="Optional YYYY-MM-DD target print date (rolls to tomorrow >= 16:00 IST)")
    parser.add_argument("--scan-counts", action="store_true", help="Refresh pending New Orders KPI counts across all channels")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--wait-seconds", type=int, default=0, help="Wait up to N seconds for newly activated Flex batch")
    parser.add_argument("--refresh-sf", action="store_true", help="Hard-refresh Seller Flex /pick alongside OMSGuru while waiting")
    parser.add_argument(
        "--expect-batches",
        action="store_true",
        help="Exit 3 (PENDING_SYNC) if --channel flex finds 0 pending batches and none were cooled down",
    )
    args = parser.parse_args()

    batch_run_tag = make_run_timestamp(now_ist())
    effective_target_date = resolve_target_date_ist(args.target_date)
    selected_dates = {d.strip().lower() for d in (args.dates or "today").split(",") if d.strip()}
    raw_ch = (args.channel or "flex").strip().lower()
    if raw_ch == "all":
        ch_list = ["flex", "df", "fc", "flipkart"]
    else:
        alias = {"firstcry": "fc", "fk": "flipkart"}
        ch_list = [alias.get(c.strip(), c.strip()) for c in raw_ch.split(",") if c.strip()]

    overall_rc = 0
    try:
        if args.scan_counts:
            jr_scan = start_run("scan", channel="OMSGuru", initial_step="queued")
            try:
                with sync_playwright() as p:
                    browser, ctx, _, profile_dir = open_portal_context(
                        p,
                        profile_name="omsguru",
                        cloud_object_name=OMS_OBJECT_NAME,
                        env_keys=("OMS_SESSION_JSON",),
                        local_fallbacks=[SCRAPER_DIR / "oms_session.json"],
                        tmp_out=SCRAPER_DIR / "_tmp_oms_process_session.json",
                        domain_filter="omsguru",
                        headless=True,
                        ephemeral=(os.name != "nt"),
                    )
                    try:
                        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
                        pg.goto(f"{OMS_BASE}/orders/newOrders", wait_until="domcontentloaded", timeout=35000)
                        pg.wait_for_timeout(1200)
                        if "login" in pg.url.lower() or pg.locator("input[type='password']").count() > 0:
                            relogin_ok, _ = try_auto_relogin(pg, "omsguru")
                            if relogin_ok:
                                try:
                                    save_cloud_session(OMS_OBJECT_NAME, ctx.storage_state(), domain_filter="omsguru", source="runner_sync")
                                except Exception:
                                    pass
                        if "login" in pg.url.lower() or pg.locator("input[type='password']").count() > 0:
                            raise RuntimeError("OMSGuru session expired during KPI scan.")
                        step(jr_scan, "opened OMSGuru")
                        counts = scan_all_channel_counts(pg)
                        print("OMS_CHANNEL_COUNTS:", json.dumps(counts, indent=2))
                        finish_run(jr_scan, status="ok", current_step="scanned counts", progress={"counts": counts})
                    finally:
                        close_portal_context(browser, ctx, profile_dir=profile_dir, persist_cloud=False)
            except Exception as scan_exc:
                finish_run(jr_scan, status="error", current_step="scan failed", error_summary=str(scan_exc)[:400])
                raise
            return

        if args.batch_id and str(args.batch_id).strip().isdigit():
            ch_lbl = OMSGURU_CHANNELS.get(ch_list[0], {}).get("label", "Amazon Flex") if ch_list else "Amazon Flex"
            sys.exit(
                process_batch_id(
                    args.batch_id.strip(),
                    channel_label=ch_lbl,
                    dry_run=args.dry_run,
                    run_tag=batch_run_tag,
                    target_date=effective_target_date,
                )
            )
        elif args.batch_id:
            print(
                f"[ERROR] Refusing to fall back to full-channel processing for non-numeric --batch-id '{args.batch_id}'. "
                "Provide the numeric OMSGuru batch ID.",
                flush=True,
            )
            sys.exit(2)

        for ch_key in ch_list:
            if ch_key not in OMSGURU_CHANNELS:
                print(f"Unknown channel '{ch_key}', skipping.")
                continue
            if ch_key == "flex":
                batches: list[dict[str, str]] = []
                cooled_skipped: list[str] = []
                deadline = time.time() + max(0, int(args.wait_seconds or 0))
                attempt = 0
                auth_failed = False
                last_sf_refresh = 0.0

                jr_wait = (
                    start_run("scan", channel="Amazon Flex", initial_step="queued")
                    if (int(args.wait_seconds or 0) > 0 or os.getenv("EHK_OPS_RUN_ID", "").strip().isdigit())
                    else None
                )
                with sync_playwright() as p:
                    browser, ctx, _, profile_dir = open_portal_context(
                        p,
                        profile_name="omsguru",
                        cloud_object_name=OMS_OBJECT_NAME,
                        env_keys=("OMS_SESSION_JSON",),
                        local_fallbacks=[SCRAPER_DIR / "oms_session.json"],
                        tmp_out=SCRAPER_DIR / "_tmp_oms_process_session.json",
                        domain_filter="omsguru",
                        headless=True,
                        viewport={"width": 1440, "height": 900},
                        accept_downloads=True,
                        ephemeral=(os.name != "nt"),
                    )
                    try:
                        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
                        pg.on("dialog", lambda d: d.accept())
                        step(jr_wait, "waiting for Flex batch in OMSGuru")
                        while True:
                            attempt += 1
                            heartbeat(jr_wait, {"wait_attempt": attempt})
                            if args.refresh_sf and (time.time() - last_sf_refresh) >= 60.0:
                                last_sf_refresh = time.time()
                                try:
                                    from amazon_session_store import SELLERFLEX_OBJECT_NAME

                                    b_sf, c_sf, _, sf_dir = open_portal_context(
                                        p,
                                        profile_name="sellerflex",
                                        cloud_object_name=SELLERFLEX_OBJECT_NAME,
                                        env_keys=("SELLERFLEX_SESSION_JSON",),
                                        local_fallbacks=[SCRAPER_DIR / "sellerflex_session.json"],
                                        tmp_out=SCRAPER_DIR / "_tmp_sellerflex_refresh.json",
                                        domain_filter="amazon.",
                                        headless=True,
                                        ephemeral=(os.name != "nt"),
                                    )
                                    try:
                                        pg_sf = c_sf.pages[0] if c_sf.pages else c_sf.new_page()
                                        pg_sf.goto("https://sellerflex.amazon.in/pick", wait_until="domcontentloaded", timeout=35000)
                                        pg_sf.reload(wait_until="domcontentloaded", timeout=35000)
                                        pg_sf.wait_for_timeout(1500)
                                    finally:
                                        close_portal_context(b_sf, c_sf, profile_dir=sf_dir, persist_cloud=False)
                                except Exception as sf_exc:
                                    print(f"Note: Seller Flex hard-refresh skipped ({sf_exc})")
                                if int(args.wait_seconds or 0) <= 0:
                                    pg.wait_for_timeout(15000)

                            cooled_skipped.clear()
                            batches = _find_pending_flex_batches(pg, skipped_out=cooled_skipped)
                            if "login" in pg.url.lower() or pg.locator("input[type='password']").count() > 0:
                                relogin_ok, _ = try_auto_relogin(pg, "omsguru")
                                if relogin_ok:
                                    try:
                                        save_cloud_session(OMS_OBJECT_NAME, ctx.storage_state(), domain_filter="omsguru", source="runner_sync")
                                    except Exception:
                                        pass
                                    cooled_skipped.clear()
                                    batches = _find_pending_flex_batches(pg, skipped_out=cooled_skipped)
                            if "login" in pg.url.lower() or pg.locator("input[type='password']").count() > 0:
                                _log_process_run(
                                    channel_label="Amazon Flex",
                                    action="Session Expired",
                                    count=0,
                                    status="error",
                                    message="OMSGuru session expired while scanning Order Pack Logs. Open Portal Re-Login -> OMSGuru.",
                                    dry_run=args.dry_run,
                                )
                                record_attention(
                                    "session_expired",
                                    channel="omsguru",
                                    summary="OMSGuru session expired while scanning Order Pack Logs.",
                                    run_id=jr_wait.run_id if jr_wait else None,
                                )
                                finish_run(jr_wait, status="error", current_step="session expired", error_summary="OMSGuru session expired while scanning Order Pack Logs.")
                                auth_failed = True
                                overall_rc = 2
                                break
                            if batches or time.time() >= deadline:
                                if not batches and not args.expect_batches:
                                    try:
                                        scan_all_channel_counts(pg)
                                    except Exception:
                                        pass
                                break
                            print(f"[Wait loop attempt {attempt}] Flex picklist not yet on OMSGuru — polling again in 20s...")
                            pg.wait_for_timeout(20000)
                        if batches:
                            # Process clean batches first; defer Short/suspicious batches to the end so healthy orders never wait.
                            batches.sort(key=lambda b: (1 if re.search(r"\bShort\s+[1-9]\d*\b", str(b.get("summary") or ""), re.I) else 0, int(b.get("batch_id") or 0)))
                            print(f"Found {len(batches)} pending Amazon Flex batch(es) (clean first, Short last):", batches)
                            # Capture pre-pack manifest BEFORE packing starts so even an rc=124 timeout keeps all unfinished/untested picklists
                            prepack_manifest = [
                                {
                                    "batch_id": str(b.get("batch_id") or ""),
                                    "picklist_id": str(b.get("batch_name") or b.get("batch_id") or ""),
                                    "summary": str(b.get("summary") or "")[:160],
                                    "short": int((re.search(r"\bShort\s+(\d+)\b", str(b.get("summary") or ""), re.I).group(1)) if re.search(r"\bShort\s+(\d+)\b", str(b.get("summary") or ""), re.I) else 0),
                                    "pending": int((re.search(r"\bNew\s+(\d+)\b", str(b.get("summary") or ""), re.I).group(1)) if re.search(r"\bNew\s+(\d+)\b", str(b.get("summary") or ""), re.I) else 0),
                                }
                                for b in batches
                            ]
                            step(
                                jr_wait,
                                f"found {len(batches)} Flex batch(es)",
                                {"batches": len(batches), "pending_picklists": prepack_manifest},
                            )
                            worst_rc = 0
                            consecutive_clean_zero = 0
                            outage_deferral: dict[str, Any] | None = None
                            completed_batch_ids: list[str] = []
                            _hb_stop, _hb_thread = _start_heartbeat_ticker(jr_wait, interval_sec=30.0)
                            try:
                                for idx, b in enumerate(batches):
                                    is_short_b = bool(re.search(r"\bShort\s+[1-9]\d*\b", str(b.get("summary") or ""), re.I))
                                    _batch_start_ts = time.monotonic()
                                    rc = process_batch_id(
                                        b["batch_id"],
                                        channel_label="Amazon Flex",
                                        dry_run=args.dry_run,
                                        run_tag=batch_run_tag,
                                        target_date=effective_target_date,
                                        shared_ctx=ctx,
                                        shared_page=pg,
                                        skip_final_scan=(idx < len(batches) - 1),
                                        warehouse_verified=(idx > 0),
                                    )
                                    _batch_elapsed = time.monotonic() - _batch_start_ts
                                    if _batch_elapsed > PER_BATCH_TIMEOUT_SEC:
                                        print(
                                            f"[PER_BATCH_TIMEOUT] Batch {b.get('batch_id')} took {_batch_elapsed:.0f}s "
                                            f"(>{PER_BATCH_TIMEOUT_SEC:.0f}s cap); stopping wave so remaining batches can recover cleanly.",
                                            flush=True,
                                        )
                                        if rc == 0:
                                            completed_batch_ids.append(str(b.get("batch_id") or ""))
                                            if idx < len(batches) - 1:
                                                # Remaining batches were deferred due to per-batch timeout: exit partial (3), never silent ok (0)
                                                worst_rc = max(worst_rc, 3)
                                                overall_rc = max(overall_rc, 3)
                                        else:
                                            worst_rc = max(worst_rc, 124)
                                            overall_rc = max(overall_rc, 124)
                                        break
                                    if rc == 0:
                                        completed_batch_ids.append(str(b.get("batch_id") or ""))
                                        consecutive_clean_zero = 0
                                    else:
                                        worst_rc = max(worst_rc, rc)
                                        overall_rc = max(overall_rc, rc)
                                        if not is_short_b:
                                            recheck_st = ""
                                            try:
                                                recheck_st = _read_batch_status(pg, str(b.get("batch_id") or ""))
                                            except Exception:
                                                recheck_st = ""
                                            if re.search(r"\b(?:Ready to ship|Packed)\s*:\s*[1-9]", recheck_st, re.I):
                                                print(
                                                    f"[OUTAGE_BREAKER] Fresh re-check shows batch {b.get('batch_id')} progressed ({recheck_st}); not counting as 0-move.",
                                                    flush=True,
                                                )
                                                resolve_attention(
                                                    channel="flex",
                                                    kinds=("missed_slot", "worker_error", "label_mismatch", "dispatch_pending", "pack_failed"),
                                                    batch_id=str(b.get("batch_id") or ""),
                                                    resolved_by="auto_reconciled",
                                                )
                                                consecutive_clean_zero = 0
                                                continue
                                            consecutive_clean_zero += 1
                                            if consecutive_clean_zero >= 2:
                                                outage_deferral = compute_outage_deferral(prepack_manifest, idx)
                                                print(
                                                    f"[OUTAGE_BREAKER] 2 consecutive clean Flex batches moved 0 orders; "
                                                    f"deferring {len(outage_deferral['deferred_batches'])} batch(es) "
                                                    f"with offsets {outage_deferral['retry_offsets_min']}m.",
                                                    flush=True,
                                                )
                                                overall_rc = 3
                                                break
                            finally:
                                _hb_stop.set()
                                _hb_thread.join(timeout=2.0)
                            finish_prog: dict[str, Any] = {
                                "batches": len(batches),
                                "completed_batch_ids": completed_batch_ids,
                                "worst_rc": worst_rc,
                            }
                            if outage_deferral is not None:
                                finish_prog["outage_deferral"] = outage_deferral
                                finish_prog["deferred_picklists"] = outage_deferral["deferred_batches"]
                                finish_run(
                                    jr_wait,
                                    status="partial",
                                    current_step="oms_systemic deferred",
                                    progress=finish_prog,
                                    error_summary=f"OMSGuru outage breaker deferred {len(outage_deferral['deferred_batches'])} batch(es).",
                                )
                            else:
                                finish_run(
                                    jr_wait,
                                    status="ok" if worst_rc == 0 else "error",
                                    current_step="completed Flex batches" if worst_rc == 0 else "Flex batch error",
                                    progress=finish_prog,
                                )
                    finally:
                        close_portal_context(
                            browser,
                            ctx,
                            cloud_object_name=OMS_OBJECT_NAME,
                            domain_filter="omsguru",
                            profile_dir=profile_dir,
                            persist_cloud=(bool(batches) and not auth_failed and not args.dry_run),
                        )

                if auth_failed or batches:
                    continue

                batches.sort(key=lambda b: (1 if re.search(r"\bShort\s+[1-9]\d*\b", str(b.get("summary") or ""), re.I) else 0, int(b.get("batch_id") or 0)))
                print(f"Found {len(batches)} pending Amazon Flex batch(es) (clean first, Short last):", batches)
                if not batches:
                    skip_note = (
                        f" (skipped 60m cooldown batch(es): {', '.join(cooled_skipped)})"
                        if cooled_skipped
                        else ""
                    )
                    if args.expect_batches and not cooled_skipped:
                        print("PENDING_SYNC: Activated Flex picklist not yet visible in OMSGuru (exit 3).")
                        _log_process_run(
                            channel_label="Amazon Flex",
                            action="Pending OMSGuru Sync",
                            count=0,
                            status="no_action",
                            message="Checked OMSGuru Order Pack Logs — 0 pending Amazon Flex batches found yet (retrying bounded check).",
                            dry_run=args.dry_run,
                        )
                        finish_run(jr_wait, status="partial", current_step="pending OMSGuru sync")
                        overall_rc = 3
                    else:
                        _log_process_run(
                            channel_label="Amazon Flex",
                            action="0 pending batches",
                            count=0,
                            status="no_action",
                            message=f"Checked OMSGuru Order Pack Logs — 0 pending Amazon Flex batches found.{skip_note}",
                            dry_run=args.dry_run,
                        )
                        if not cooled_skipped:
                            for _ch in ("amazon_flex", "flex"):
                                resolve_attention(channel=_ch, kinds=("label_mismatch", "dispatch_pending"), resolved_by="auto_resolved")
                        finish_run(jr_wait, status="ok", current_step="0 pending batches")
            else:
                rc = process_channel_orders(
                    ch_key,
                    selected_dates=selected_dates,
                    future_date=args.future_date.strip(),
                    dry_run=args.dry_run,
                    run_tag=batch_run_tag,
                    target_date=effective_target_date,
                )
                if rc != 0:
                    overall_rc = rc
                # Update audit proof screenshot for THIS channel only after live processing (flex, flipkart, df, fc)
                if not args.dry_run and not getattr(args, "scan_only", False):
                    _ch_l = str(ch_key or "").strip().lower()
                    _pa_ch = (
                        "flex" if _ch_l in ("flex", "amazon_flex", "sellerflex")
                        else ("flipkart" if _ch_l in ("flipkart", "fk")
                        else ("df" if _ch_l in ("df", "amazon_df")
                        else ("fc" if _ch_l in ("fc", "firstcry") else "")))
                    )
                    _oms_only_on = str(os.getenv("EHK_OMS_ONLY_MODE", "1")).strip().lower() not in ("0", "false", "no", "off")
                    if _pa_ch and _oms_only_on:
                        print(f"[POST_PROCESS_AUDIT] {_pa_ch} skipped (EHK_OMS_ONLY_MODE=1).", flush=True)
                    elif _pa_ch:
                        try:
                            print(f"[POST_PROCESS_AUDIT] Updating audit screenshot for {_pa_ch} only...", flush=True)
                            from portal_oms_audit import run_portal_oms_audit
                            # Parent ops_worker:orders already holds this channel's portal lock.
                            os.environ["EHK_SKIP_PORTAL_LOCK"] = "1"
                            try:
                                _pa_res = run_portal_oms_audit(channels=[_pa_ch], notify=False, force_proof=True)
                            finally:
                                os.environ.pop("EHK_SKIP_PORTAL_LOCK", None)
                            print(
                                f"[POST_PROCESS_AUDIT] {_pa_ch} done: status={((_pa_res.get('portals') or {}).get(_pa_ch) or {}).get('status')}",
                                flush=True,
                            )
                            if _pa_ch == "flipkart":
                                for _mm in (_pa_res.get("mismatches") or []):
                                    if _mm.get("type") == "oms_blind_split" and _mm.get("missing_shipment_ids"):
                                        print(
                                            f"[FK_SPLIT_AUTO] Triggering fallback for {_mm['order_id']} "
                                            f"shipmentIds={_mm['missing_shipment_ids']}",
                                            flush=True,
                                        )
                                        os.environ["EHK_SKIP_PORTAL_LOCK"] = "1"
                                        try:
                                            run_flipkart_split_fallback(
                                                _mm["order_id"],
                                                _mm["missing_shipment_ids"],
                                            )
                                        finally:
                                            os.environ.pop("EHK_SKIP_PORTAL_LOCK", None)
                        except Exception as _pa_exc:
                            print(f"[POST_PROCESS_AUDIT] {_pa_ch} skipped ({_pa_exc})", flush=True)
    except Exception as exc:
        err_lbl = OMSGURU_CHANNELS.get(ch_list[0], {}).get("label", "OMSGuru") if ch_list else "OMSGuru"
        err_msg = f"{type(exc).__name__}: {str(exc)[:380]}"
        print(f"UNHANDLED_ERROR: {err_msg}")
        _log_process_run(
            channel_label=err_lbl,
            action="Run Error",
            count=0,
            status="error",
            message=err_msg,
            dry_run=args.dry_run,
        )
        try:
            err_ch = ch_list[0] if ch_list else "oms"
            err_bid = str(getattr(args, "batch_id", "") or "").strip()
            record_attention(
                "worker_error",
                channel=err_ch,
                batch_id=err_bid,
                summary=(
                    f"{err_lbl} crashed before saving PDFs"
                    + (f" (batch {err_bid})" if err_bid else "")
                    + f": {err_msg[:260]}"
                ),
                details={"batch_id": err_bid, "error": err_msg, "unhandled": True},
                status="open",
            )
        except Exception:
            pass
        try:
            from notify_ntfy import send_ntfy_card

            send_ntfy_card(
                title=f"Order Processing Error: {err_lbl}",
                subtitle="Unhandled bot exception",
                status="error",
                metrics=[("Channel", err_lbl), ("Status", "ERROR")],
                rows=[("Error", err_msg[:180], "Check UI")],
                footer="Inspect Order Processing tab for full log",
                click_url="https://ehomekart-sales-pulse.vercel.app/",
                priority="high",
            )
        except Exception:
            pass
        overall_rc = 1

    sys.exit(overall_rc)


if __name__ == "__main__":
    main()

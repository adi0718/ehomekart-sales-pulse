"""
fk_split_handler.py - Detection, idempotent state tracking, double-print guards,
and safe direct-portal fallback for Flipkart multi-shipment orders sharing one orderId
(where OMSGuru collapses or drops sibling shipments).

State ledger is stored in Supabase Storage `bot-sessions/fk_split_state.json` so no DB
schema migration is required.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

SPLIT_STATE_OBJECT = "fk_split_state.json"
BUCKET_NAME = "bot-sessions"

STATE_ORDER = (
    "to_accept",
    "accepted_on_portal",
    "label_downloaded",
    "tspl_queued",
    "printed",
)
STATE_RANK = {name: idx for idx, name in enumerate(STATE_ORDER)}
ALREADY_HANDLED_STATES = frozenset({"label_downloaded", "tspl_queued", "printed"})
TO_ACCEPT_STATUSES = frozenset({"to accept", "pending", "pendingtoaccept", "upcoming"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_split_state() -> dict[str, Any]:
    return {"shipments": {}, "updated_at": _now_iso()}


def load_split_state(client: Any) -> dict[str, Any]:
    if client is None:
        return default_split_state()
    try:
        raw = client.storage.from_(BUCKET_NAME).download(SPLIT_STATE_OBJECT)
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, dict) and isinstance(parsed.get("shipments"), dict):
            return parsed
    except Exception:
        pass
    return default_split_state()


def save_split_state(client: Any, state: dict[str, Any]) -> dict[str, Any]:
    state["updated_at"] = _now_iso()
    if client is not None:
        payload = json.dumps(state).encode("utf-8")
        client.storage.from_(BUCKET_NAME).upload(
            SPLIT_STATE_OBJECT,
            payload,
            {"content-type": "application/json", "x-upsert": "true"},
        )
    return state


def advance_shipment_state(
    state: dict[str, Any],
    shipment_id: str,
    new_state: str,
    *,
    order_id: str = "",
    tracking_id: str | None = None,
    label_path: str | None = None,
    invoice_source: str = "flipkart_direct",
    oms_reconciliation_required: bool = True,
    note: str = "",
) -> dict[str, Any]:
    """Monotonically advance a shipment's split-handler state so retries never regress or double-print."""
    sid = str(shipment_id or "").strip()
    if not sid:
        raise ValueError("shipment_id is required")
    if new_state not in STATE_RANK:
        raise ValueError(f"Unknown split state: {new_state}")
    shipments = state.setdefault("shipments", {})
    existing = dict(shipments.get(sid) or {})
    cur_state = str(existing.get("state") or "")
    cur_rank = STATE_RANK.get(cur_state, -1)
    if STATE_RANK[new_state] >= cur_rank:
        existing["state"] = new_state
    existing["shipment_id"] = sid
    if order_id:
        existing["order_id"] = str(order_id).strip()
    if tracking_id:
        existing["tracking_id"] = str(tracking_id).strip()
    if label_path:
        existing["label_path"] = str(label_path)
    existing["invoice_source"] = invoice_source
    existing["oms_reconciliation_required"] = bool(oms_reconciliation_required)
    if note:
        existing["note"] = note[:240]
    existing["updated_at"] = _now_iso()
    shipments[sid] = existing
    return existing


def _norm_status(raw: Any) -> str:
    return " ".join(str(raw or "").strip().lower().split())


def _extract_shipment_id(sh: dict[str, Any]) -> str:
    sid = str(sh.get("shipmentId") or "").strip()
    if sid:
        return sid
    items = sh.get("shipmentOrderItems") or []
    if items and isinstance(items[0], dict):
        iid = str(items[0].get("orderItemId") or "").strip()
        if iid:
            return iid
    return ""


def _extract_tracking_id(sh: dict[str, Any]) -> str:
    tracking = sh.get("tracking") or {}
    return str(tracking.get("trackingId") or sh.get("trackingId") or "").strip()


def select_oms_blind_split_shipments(
    fk_shipments: list[tuple[str, dict[str, Any]]],
    omsguru_rows: list[dict[str, Any]],
    split_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    Pure detection + double-print guard for Flipkart multi-shipment orders sharing one orderId.

    Returns one entry per orderId where Flipkart shows unaccepted shipments that OMSGuru dropped/collapsed.
    Strictly excludes:
      1. Any shipment whose trackingId matches an OMSGuru row's shipment_tracker / invoice_number link.
      2. Any shipment already in ('label_downloaded', 'tspl_queued', 'printed') in split_state.
      3. Any shipment NOT currently in a To Accept / Pending state.
    """
    state_map = (split_state or {}).get("shipments") or {}

    fk_by_oid: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for st_label, sh in fk_shipments:
        oid = str(sh.get("orderId") or "").strip()
        if oid:
            fk_by_oid[oid].append((st_label, sh))

    oms_by_oid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in omsguru_rows or []:
        sid = str(row.get("channel_sub_order_id") or "")
        if sid.startswith("FKSC_"):
            continue
        oid = str(row.get("channel_order_id") or "").strip()
        if oid:
            oms_by_oid[oid].append(row)

    results: list[dict[str, Any]] = []
    for oid, group in sorted(fk_by_oid.items()):
        oms_rows = oms_by_oid.get(oid) or []
        group_size = len(group)
        oms_count = len(oms_rows)
        # Only flag multi-shipment splits (or unaccepted excess beyond OMSGuru count)
        if group_size <= 1 and oms_count == 0:
            continue
        if oms_count >= group_size and group_size > 0:
            continue

        oms_trackers = {
            str(r.get("shipment_tracker") or "").strip().upper()
            for r in oms_rows
            if str(r.get("shipment_tracker") or "").strip()
        }
        oms_invoices = sorted(
            {
                str(r.get("invoice_number") or "").strip()
                for r in oms_rows
                if str(r.get("invoice_number") or "").strip()
            }
        )

        excluded_sids: list[str] = []
        skipped_idempotent: list[str] = []
        target_sids: list[str] = []
        target_shipments: list[dict[str, Any]] = []

        for st_label, sh in group:
            sid = _extract_shipment_id(sh)
            if not sid:
                continue
            tracker = _extract_tracking_id(sh).upper()
            status_norm = _norm_status(sh.get("shipmentStatus") or sh.get("status") or st_label)

            # Double-print guard 1: matched to an existing OMSGuru tracker/invoice
            if tracker and tracker in oms_trackers:
                excluded_sids.append(sid)
                continue

            # Double-print guard 2: already processed by our fallback state ledger
            st_entry = state_map.get(sid) or {}
            if str(st_entry.get("state") or "") in ALREADY_HANDLED_STATES:
                skipped_idempotent.append(sid)
                continue

            # Double-print guard 3: only act on unaccepted To Accept / Pending shipments
            if status_norm not in TO_ACCEPT_STATUSES:
                excluded_sids.append(sid)
                continue

            target_sids.append(sid)
            target_shipments.append(
                {
                    "shipment_id": sid,
                    "order_id": oid,
                    "tracking_id": _extract_tracking_id(sh) or None,
                    "status": st_label,
                    "dispatch_by_date": sh.get("dispatchByDate"),
                }
            )

        # If OMS has rows with no tracker match and we still have more targets than the excess,
        # keep at most (group_size - oms_count) targets? Only when trackers weren't matched.
        excess = max(0, group_size - oms_count)
        if not oms_trackers and oms_count > 0 and len(target_sids) > excess:
            # Cannot safely distinguish which shipment OMS already took -> exclude extra count to prevent double-accept
            for sid in target_sids[excess:]:
                excluded_sids.append(sid)
            target_sids = target_sids[:excess]
            target_shipments = target_shipments[:excess]

        if group_size > 1 and target_sids and oms_count > 0:
            results.append(
                {
                    "order_id": oid,
                    "split_group_size": group_size,
                    "omsguru_count": oms_count,
                    "excluded_shipment_ids": excluded_sids,
                    "excluded_invoices": oms_invoices,
                    "skipped_idempotent_ids": skipped_idempotent,
                    "target_shipment_ids": target_sids,
                    "target_shipments": target_shipments,
                }
            )
    return results


def detect_oms_blind_splits_for_audit(
    fk_shipments: list[tuple[str, dict[str, Any]]],
    omsguru_rows: list[dict[str, Any]],
    split_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return audit mismatch dicts of type `oms_blind_split` with exact unaccepted shipmentId whitelists."""
    detected = select_oms_blind_split_shipments(fk_shipments, omsguru_rows, split_state=split_state)
    out: list[dict[str, Any]] = []
    for entry in detected:
        oid = entry["order_id"]
        tids = entry["target_shipment_ids"]
        out.append(
            {
                "type": "oms_blind_split",
                "channel": "flipkart",
                "order_id": oid,
                "split_group_size": entry["split_group_size"],
                "omsguru_count": entry["omsguru_count"],
                "excluded_invoices": entry["excluded_invoices"],
                "excluded_shipment_ids": entry["excluded_shipment_ids"],
                "missing_shipment_ids": tids,
                "missing_order_ids": [oid],
                "note": (
                    f"{len(tids)} split shipment(s) of {oid} missing in OMSGuru "
                    f"(OMS covers {entry['omsguru_count']}/{entry['split_group_size']}; "
                    f"excluded={entry['excluded_invoices'] or entry['excluded_shipment_ids']})"
                ),
            }
        )
    return out


def compute_uncovered_fk_records(
    records: list[dict[str, Any]],
    omsguru_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    """
    Count- and tracker-aware coverage filter for sync_flipkart.py.

    Returns (records_to_upsert, covered_order_ids_fully_synced).
    Sibling FKSC_<shipmentId> rows are preserved whenever Flipkart has more shipments
    for an orderId than OMSGuru covers.
    """
    fk_by_oid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        oid = str(r.get("channel_order_id") or "").strip()
        if oid:
            fk_by_oid[oid].append(r)

    oms_by_oid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in omsguru_rows or []:
        sid = str(row.get("channel_sub_order_id") or "")
        if sid.startswith("FKSC_"):
            continue
        oid = str(row.get("channel_order_id") or "").strip()
        if oid:
            oms_by_oid[oid].append(row)

    to_upsert: list[dict[str, Any]] = []
    fully_covered_oids: set[str] = set()

    for oid, fk_rows in fk_by_oid.items():
        oms_rows = oms_by_oid.get(oid) or []
        if not oms_rows:
            to_upsert.extend(fk_rows)
            continue
        if len(oms_rows) >= len(fk_rows):
            fully_covered_oids.add(oid)
            continue

        # Partial coverage (oms_blind_split): exclude only tracker-matched rows, keep uncovered siblings!
        oms_trackers = {
            str(r.get("shipment_tracker") or "").strip().upper()
            for r in oms_rows
            if str(r.get("shipment_tracker") or "").strip()
        }
        uncovered: list[dict[str, Any]] = []
        matched = 0
        for r in fk_rows:
            trk = str(r.get("shipment_tracker") or "").strip().upper()
            if trk and trk in oms_trackers:
                matched += 1
                continue
            uncovered.append(r)
        # If trackers weren't populated yet, keep exact excess count (len(fk_rows) - len(oms_rows))
        if matched == 0 and len(uncovered) > (len(fk_rows) - len(oms_rows)):
            uncovered = uncovered[: len(fk_rows) - len(oms_rows)]
        to_upsert.extend(uncovered)

    return to_upsert, fully_covered_oids


def split_combined_fk_label_invoice_pdf(
    src_pdf: Path,
    out_lbl_pdf: Path,
    out_inv_pdf: Path,
) -> int:
    """Split a Flipkart combined A4 label+invoice PDF right above 'Tax Invoice'. Returns page count."""
    import pymupdf

    doc = pymupdf.open(str(src_pdf))
    lbl_doc = pymupdf.open()
    inv_doc = pymupdf.open()
    try:
        for i, pg in enumerate(doc):
            r = pg.rect
            hits = pg.search_for("Tax Invoice")
            split_y = (hits[0].y0 - 12) if hits else (r.height * 0.48)
            lbl_rect = pymupdf.Rect(0, 0, r.width, split_y)
            inv_rect = pymupdf.Rect(0, split_y, r.width, r.height)

            lp = lbl_doc.new_page(width=lbl_rect.width, height=lbl_rect.height)
            lp.show_pdf_page(lp.rect, doc, i, clip=lbl_rect)

            ip = inv_doc.new_page(width=r.width, height=r.height)
            dest_rect = pymupdf.Rect(0, 20, r.width, 20 + inv_rect.height)
            ip.show_pdf_page(dest_rect, doc, i, clip=inv_rect)

        out_lbl_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_inv_pdf.parent.mkdir(parents=True, exist_ok=True)
        lbl_doc.save(str(out_lbl_pdf))
        inv_doc.save(str(out_inv_pdf))
        return len(doc)
    finally:
        lbl_doc.close()
        inv_doc.close()
        doc.close()


def should_skip_for_idempotency(state: dict[str, Any], shipment_id: str) -> str | None:
    """
    Return the current state string if a shipment must be skipped:
      - 'tspl_queued' / 'printed' -> strict no-op (never re-queue or double-print)
      - 'accepted_on_portal' / 'label_downloaded' -> return state so caller resumes without re-accepting
      - None -> fresh shipment (needs to_accept -> accepted_on_portal -> ...)
    """
    entry = ((state or {}).get("shipments") or {}).get(str(shipment_id).strip()) or {}
    cur = str(entry.get("state") or "").strip()
    if cur in ("tspl_queued", "printed", "accepted_on_portal", "label_downloaded"):
        return cur
    return None


def process_flipkart_split_shipments(
    order_id: str,
    target_shipment_ids: list[str],
    *,
    session_path: Path,
    download_dir: Path,
    client: Any = None,
    dry_run: bool = False,
    enqueue_print: bool = True,
) -> dict[str, Any]:
    """
    End-to-end Flipkart Direct fallback strictly scoped to an explicit `shipmentId` whitelist:
      to_accept -> accepted_on_portal -> label_downloaded -> tspl_queued.
    Respects `EHK_SKIP_PORTAL_LOCK=1` when invoked from a parent holding the flipkart lock.
    """
    import contextlib
    import os
    from playwright.sync_api import sync_playwright
    from amazon_session_store import close_portal_context, open_portal_context
    from traffic_controller import acquire_job_locks
    import print_queue as pq
    import sync_flipkart as sf

    whitelist = [str(s).strip() for s in target_shipment_ids if str(s).strip()]
    if not whitelist:
        return {"ok": True, "order_id": order_id, "accepted": [], "skipped": [], "reason": "empty_whitelist"}

    state = load_split_state(client)
    accepted: list[str] = []
    resumed_download: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    downloaded_files: list[str] = []

    # Fast no-op check: skip shipments already in tspl_queued / printed before opening any browser!
    active_whitelist: list[str] = []
    for sid in whitelist:
        cur = should_skip_for_idempotency(state, sid)
        if cur in ("tspl_queued", "printed"):
            skipped.append(sid)
        elif cur in ("accepted_on_portal", "label_downloaded"):
            resumed_download.append(sid)
            active_whitelist.append(sid)
        else:
            active_whitelist.append(sid)

    if not active_whitelist:
        return {
            "ok": True,
            "order_id": order_id,
            "accepted": [],
            "resumed": [],
            "skipped": skipped,
            "downloaded_files": [],
            "errors": [],
            "reason": "all_already_queued_or_printed",
            "invoice_source": "flipkart_direct",
            "oms_reconciliation_required": True,
        }

    lock_ctx = (
        contextlib.nullcontext()
        if os.getenv("EHK_SKIP_PORTAL_LOCK") == "1"
        else acquire_job_locks({"type": "orders", "channel": "flipkart"})
    )
    with lock_ctx:
        live_items = sf.fetch_flipkart_shipments(session_path)
        live_for_oid = [
            (st, sh) for st, sh in live_items if str(sh.get("orderId") or "").strip() == str(order_id).strip()
        ]
        if not live_for_oid:
            return {
                "ok": False,
                "order_id": order_id,
                "accepted": [],
                "skipped": skipped + active_whitelist,
                "errors": ["No live shipments returned (check Flipkart login session)."],
            }

        eligible_accept: list[dict[str, Any]] = []
        for st_label, sh in live_for_oid:
            sid = _extract_shipment_id(sh)
            if sid not in active_whitelist:
                continue
            cur = should_skip_for_idempotency(state, sid)
            if cur in ("accepted_on_portal", "label_downloaded"):
                # Crash recovery: already accepted, never re-accept!
                continue
            status_norm = _norm_status(sh.get("shipmentStatus") or sh.get("status") or st_label)
            if status_norm not in TO_ACCEPT_STATUSES:
                skipped.append(sid)
                continue
            eligible_accept.append(sh)

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "order_id": order_id,
                "eligible_shipment_ids": [_extract_shipment_id(sh) for sh in eligible_accept],
                "resumed_shipment_ids": resumed_download,
                "skipped": skipped,
                "accepted": [],
            }

        download_dir.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            browser, context, _, _ = open_portal_context(
                p,
                profile_name="flipkart",
                cloud_object_name="flipkart_session_slim.json",
                env_keys=("FLIPKART_SESSION_JSON",),
                local_fallbacks=[session_path],
                tmp_out=session_path.parent / "_tmp_fk_split_session.json",
                domain_filter="flipkart.",
                headless=True,
                viewport={"width": 1440, "height": 900},
                accept_downloads=True,
            )
            page = context.pages[0] if context.pages else context.new_page()
            raw_pdfs: list[Path] = []

            def _on_dl(dl: Any) -> None:
                try:
                    fname = dl.suggested_filename or f"fk_split_{len(raw_pdfs) + 1}.pdf"
                    dest = download_dir / fname
                    dl.save_as(str(dest))
                    raw_pdfs.append(dest)
                except Exception as dl_exc:
                    errors.append(f"download save failed: {dl_exc}")

            page.on("download", _on_dl)
            try:
                page.goto("https://seller.flipkart.com/", wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(3000)
                page.locator(
                    'a:has-text("Orders"):visible, button:has-text("Orders"):visible, '
                    '[role="link"]:has-text("Orders"):visible, nav :text-is("Orders"):visible'
                ).first.click(timeout=10000)
                page.wait_for_timeout(3000)
                try:
                    skip_btn = page.get_by_role("button", name="Skip for Later").first
                    if skip_btn.count() > 0 and skip_btn.is_visible():
                        skip_btn.click(timeout=2000)
                        page.wait_for_timeout(400)
                except Exception:
                    pass

                # 1. Accept ONLY unaccepted whitelisted shipments (skip resumed ones!)
                for sh in eligible_accept:
                    sid = _extract_shipment_id(sh)
                    advance_shipment_state(
                        state,
                        sid,
                        "to_accept",
                        order_id=order_id,
                        tracking_id=_extract_tracking_id(sh) or None,
                    )
                    row = page.locator(f'[data-shipment-id="{sid}"], tr:has-text("{sid}"), div:has-text("{sid}")').last
                    accept_btn = row.get_by_role("button", name="Accept Order").first
                    if accept_btn.count() == 0:
                        errors.append(f"{sid}: Accept Order button not found in DOM")
                        continue
                    try:
                        with page.expect_response(lambda r: r.status == 200 and "accept" in r.url.lower(), timeout=15000):
                            accept_btn.click(timeout=8000)
                        advance_shipment_state(
                            state,
                            sid,
                            "accepted_on_portal",
                            order_id=order_id,
                            tracking_id=_extract_tracking_id(sh) or None,
                        )
                        accepted.append(sid)
                    except Exception as exc:
                        errors.append(f"{sid}: accept failed ({exc})")
                save_split_state(client, state)

                # 2. Download combined label+invoice PDF from To Pack, split & queue to TO_PRINT/
                needs_pdf = accepted + resumed_download
                if needs_pdf and enqueue_print:
                    try:
                        tp = page.get_by_text("To Pack", exact=False).first
                        if tp.count() > 0 and tp.is_visible():
                            tp.click(timeout=5000)
                            page.wait_for_timeout(3000)
                        print_btn = page.get_by_role("button", name="Print Labels").first
                        if print_btn.count() > 0 and print_btn.is_visible():
                            print_btn.click(timeout=8000)
                            page.wait_for_timeout(4000)
                    except Exception as dl_exc:
                        errors.append(f"To Pack label download failed ({dl_exc})")

                    if raw_pdfs:
                        date_ist = pq.today_ist_str()
                        to_print_dir, _, _ = pq._get_day_dirs(date_ist)
                        hhmm = datetime.now().strftime("%H%M")
                        out_lbl = to_print_dir / f"FK_{hhmm}_Labels{len(needs_pdf)}_SPLIT.pdf"
                        out_inv = to_print_dir / f"FK_{hhmm}_Invoices{len(needs_pdf)}_SPLIT.pdf"
                        try:
                            split_combined_fk_label_invoice_pdf(raw_pdfs[0], out_lbl, out_inv)
                            downloaded_files.extend([str(out_lbl), str(out_inv)])
                            for sid in needs_pdf:
                                advance_shipment_state(
                                    state,
                                    sid,
                                    "label_downloaded",
                                    order_id=order_id,
                                    label_path=str(out_lbl),
                                )
                            pq.sync_print_queue_manifest(date_ist, force=True)
                            for sid in needs_pdf:
                                advance_shipment_state(
                                    state,
                                    sid,
                                    "tspl_queued",
                                    order_id=order_id,
                                    label_path=str(out_lbl),
                                )
                        except Exception as sp_exc:
                            errors.append(f"split/queue failed ({sp_exc})")
                    save_split_state(client, state)
            finally:
                close_portal_context(browser, context)

    return {
        "ok": len(errors) == 0,
        "order_id": order_id,
        "accepted": accepted,
        "resumed": resumed_download,
        "skipped": skipped,
        "downloaded_files": downloaded_files,
        "errors": errors,
        "invoice_source": "flipkart_direct",
        "oms_reconciliation_required": True,
    }

"""
firstcry_b2b_processor.py - Hardened direct FirstCry Vcom B2B order processor.

OMSGuru cannot pack FirstCry B2B orders (they require a Confirmation Comment,
shipment creation, and weight/dimensions on in-vcom.brainbees.com).

Policy (explicitly requested by operations):
- Single-SKU, single-quantity B2B orders (total_items == 1 and total_qty == 1):
    Process automatically directly on FirstCry Vcom, verify AWB assignment via
    searchdetails (ignoring FirstCry's known false-negative SAVE modal), download
    Label/Invoice PDFs from Initiate Pickup List -> B2B, MANDATORILY scan the
    AWB in Initiate Pickup List -> B2B (`input[name="Awbno"]` -> POST `/scanAwb`),
    update Supabase oms_orders to Ready to ship, override OMSGuru Invoice Status
    to Ready to ship, and sync the Print tab manifest.
    Do NOT throw an ntfy notification when processed cleanly.
- Multi-SKU or multi-quantity B2B orders (total_items > 1 or total_qty > 1):
    Do NOT auto-process. Throw an urgent ntfy notification + ops_attention row.

Idempotency & Crash Recovery:
- Persists monotonic state in bot-sessions/fc_b2b_state.json:
    pending -> shipment_created -> pdfs_downloaded -> tspl_queued
- Pre-seeds/protects already-processed order 848826T5FC237D (AWB 111616776797)
  and detects existing *<ORDER_ID>*.pdf files in TO_PRINT/ or PRINTED/.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRAPER_DIR.parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import FIRSTCRY_OBJECT_NAME, _get_supabase_client, close_portal_context, open_portal_context
from notify_ntfy import send_ntfy_card
from ops_journal import record_attention
from print_queue import sync_print_queue_manifest

IST = timezone(timedelta(hours=5, minutes=30))
FC_PENDING_URL = "https://in-vcom.brainbees.com/#/ordermanagement/pendingorders"
FC_PICKUP_URL = "https://in-vcom.brainbees.com/#/ordermanagement/initiatepickuplist"
FC_SEARCH_URL = "https://in-vcom.brainbees.com/#/searchdetails?sk={order_id}&sv=orderid"
DAILY_SLIPS_ROOT = Path(r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS")
DEFAULT_STATE_PATH = REPO_ROOT / "bot-sessions" / "fc_b2b_state.json"
DEFAULT_WEIGHT_KG = 5.0
VOLUMETRIC_DIVISOR = 5000.0
MIN_PDF_BYTES = 1024
DEFAULT_SAVE_POLL_DELAYS = (2.0, 4.0, 7.0, 12.0)

STATE_RANK: dict[str, int] = {
    "pending": 1,
    "shipment_created": 2,
    "pdfs_downloaded": 3,
    "tspl_queued": 4,
}

# Pre-seeded already-processed FirstCry B2B orders so repeated runs are strict no-ops.
PROTECTED_SEED_ORDERS: dict[str, dict[str, Any]] = {
    "848826T5FC237D": {
        "order_id": "848826T5FC237D",
        "batch_name": "24816058",
        "state": "tspl_queued",
        "awb": "111616776797",
        "courier": "Xpressbees",
        "invoice_source": "firstcry_direct",
        "oms_reconciliation_required": True,
        "updated_at": "2026-12-28T21:31:18+05:30",
    }
}

_RE_PO_PREFIX = re.compile(r"^W([A-Z0-9]+?)(\d)$", re.I)


def normalize_fc_order_id(raw: str) -> str:
    """
    Normalize FirstCry B2B Order ID vs PO ID:
    - '848826T5FC237D'   -> '848826T5FC237D'
    - 'W848826T5FC237D1' -> '848826T5FC237D'
    - '848826T5FC237D1'  -> '848826T5FC237D'
    """
    s = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    if not s:
        return ""
    m = _RE_PO_PREFIX.match(s)
    if m and len(m.group(1)) >= 10:
        return m.group(1)
    # Handle bare sub-order ID with trailing single digit (15 chars -> 14 chars)
    if len(s) == 15 and s[-1].isdigit() and any(ch.isalpha() for ch in s):
        return s[:-1]
    return s


def should_notify_for_b2b_order(total_items: int, total_qty: int) -> bool:
    """Throw a notification ONLY for multi-SKU or multi-quantity FirstCry B2B orders."""
    return int(total_items or 0) > 1 or int(total_qty or 0) > 1


def is_fc_b2b_oms_row(row_text: str) -> bool:
    """Detect whether an OMSGuru New Orders row belongs to FirstCry B2B (cannot be packed via OMS)."""
    txt = str(row_text or "")
    return bool(re.search(r"firstcry\s+b2b|\bb2b\s+order\b|\bbusinesstype[\"']?\s*[:=]\s*[\"']?b2b", txt, re.I))


def get_b2b_status_summary(limit: int = 8, *, state_path: Path | None = None) -> list[dict[str, Any]]:
    """Return recent FirstCry B2B orders with their monotonic step status for UI display."""
    state = load_b2b_state(state_path)
    items = [dict(v) for v in state.values() if isinstance(v, dict)]
    items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    out: list[dict[str, Any]] = []
    for entry in items[: max(1, limit)]:
        out.append({
            "order_id": str(entry.get("order_id") or ""),
            "batch_name": str(entry.get("batch_name") or ""),
            "state": str(entry.get("state") or "pending"),
            "awb": str(entry.get("awb") or ""),
            "courier": str(entry.get("courier") or ""),
            "awb_scanned": bool(entry.get("awb_scanned", entry.get("state") == "tspl_queued")),
            "oms_overridden": bool(entry.get("oms_overridden", entry.get("state") == "tspl_queued")),
            "updated_at": str(entry.get("updated_at") or ""),
        })
    return out


def volumetric_dims_for_weight_kg(weight_kg: float | None) -> tuple[int, int, int]:
    """
    Compute clean integer box dimensions (L, B, H in cm) matching volumetric weight:
    L * B * H / 5000 ~= weight_kg.
    Handles weight <= 0 or None (defaults to 5.0 kg) and clamps all dims >= 5 cm.
    For 5.0 kg -> (50, 25, 20) == 25,000 cm^3 == 5.00 kg exact.
    """
    try:
        w = float(weight_kg) if weight_kg is not None else DEFAULT_WEIGHT_KG
    except (TypeError, ValueError):
        w = DEFAULT_WEIGHT_KG
    if w <= 0:
        w = DEFAULT_WEIGHT_KG
    if abs(w - 5.0) < 0.01:
        return (50, 25, 20)
    target_vol = w * VOLUMETRIC_DIVISOR
    h = max(5, round((target_vol / (2.5 * 1.25)) ** (1.0 / 3.0)))
    b = max(5, round(h * 1.25))
    l = max(5, round(target_vol / (b * h)))
    return (max(5, int(l)), max(5, int(b)), max(5, int(h)))


def is_valid_pdf_bytes(data: bytes | None, min_bytes: int = MIN_PDF_BYTES) -> bool:
    """Reject empty, truncated, or HTML/XML error payloads masquerading as PDFs."""
    if not data or len(data) <= min_bytes:
        return False
    return data.startswith(b"%PDF")


def match_packaging_option_value(options: list[dict[str, str]], target_label: str = "NonFCPackaging Material") -> str | None:
    """Match packaging dropdown option case-insensitively with whitespace stripped."""
    want = re.sub(r"\s+", " ", (target_label or "").strip()).lower()
    for opt in options or []:
        lbl = re.sub(r"\s+", " ", str(opt.get("label") or opt.get("text") or "").strip()).lower()
        if lbl == want:
            return str(opt.get("value") if opt.get("value") is not None else opt.get("label") or "")
    return None


def load_b2b_state(state_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load persisted FirstCry B2B state JSON merged with protected seed orders."""
    p = Path(state_path) if state_path else DEFAULT_STATE_PATH
    state: dict[str, dict[str, Any]] = {k: dict(v) for k, v in PROTECTED_SEED_ORDERS.items()}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    nk = normalize_fc_order_id(k)
                    if not nk or not isinstance(v, dict):
                        continue
                    cur = state.get(nk)
                    if cur and STATE_RANK.get(str(v.get("state") or ""), 0) < STATE_RANK.get(str(cur.get("state") or ""), 0):
                        continue
                    state[nk] = dict(v)
        except Exception:
            pass
    return state


def save_b2b_state(state: dict[str, dict[str, Any]], state_path: Path | None = None) -> None:
    """Atomically write FirstCry B2B state JSON."""
    p = Path(state_path) if state_path else DEFAULT_STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def update_b2b_state(
    state: dict[str, dict[str, Any]],
    order_id: str,
    new_state: str,
    *,
    batch_name: str = "",
    awb: str = "",
    courier: str = "",
    saved_paths: list[str] | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Monotonically advance an order's state (never downgrades)."""
    oid = normalize_fc_order_id(order_id)
    cur = dict(state.get(oid) or {"order_id": oid, "state": "pending"})
    cur_rank = STATE_RANK.get(str(cur.get("state") or "pending"), 0)
    new_rank = STATE_RANK.get(new_state, 0)
    if new_rank >= cur_rank:
        cur["state"] = new_state
    if batch_name:
        cur["batch_name"] = str(batch_name).strip()
    if awb:
        cur["awb"] = str(awb).strip()
    if courier:
        cur["courier"] = str(courier).strip()
    if saved_paths:
        cur["saved_paths"] = list(saved_paths)
    cur["invoice_source"] = "firstcry_direct"
    cur["oms_reconciliation_required"] = True
    cur["updated_at"] = datetime.now(IST).isoformat(timespec="seconds")
    state[oid] = cur
    if state_path is not None:
        save_b2b_state(state, state_path)
    return cur


def count_covered_fc_b2b_orders_for_batch(
    batch_name: str = "",
    order_ids: list[str] | None = None,
    *,
    state_path: Path | None = None,
    slips_root: Path | None = None,
) -> int:
    """
    Count how many FirstCry B2B orders belonging to `batch_name` (or `order_ids`)
    are already tspl_queued in fc_b2b_state.json / PROTECTED_SEED_ORDERS
    OR already have FC_*_<oid>*.pdf in TO_PRINT/ or PRINTED/.
    """
    state = load_b2b_state(state_path)
    bname = str(batch_name or "").strip()
    candidates: set[str] = {normalize_fc_order_id(x) for x in (order_ids or []) if normalize_fc_order_id(x)}

    if bname:
        for oid_s, entry in state.items():
            if str(entry.get("batch_name") or "").strip() == bname:
                candidates.add(normalize_fc_order_id(oid_s))

    covered = 0
    for oid in sorted(candidates):
        if not oid:
            continue
        entry = state.get(oid) or {}
        if str(entry.get("state") or "") == "tspl_queued":
            covered += 1
            continue
        if has_existing_b2b_pdfs(oid, slips_root=slips_root):
            covered += 1
    return covered


def has_existing_b2b_pdfs(order_id: str, *, slips_root: Path | None = None, days_back: int = 3) -> list[str]:
    """Check TO_PRINT/ and PRINTED/ across recent day folders for already-downloaded PDFs."""
    oid = normalize_fc_order_id(order_id)
    root = Path(slips_root) if slips_root else DAILY_SLIPS_ROOT
    if not oid or not root.exists():
        return []
    found: list[str] = []
    try:
        day_dirs = sorted([d for d in root.iterdir() if d.is_dir()], reverse=True)[: max(1, days_back)]
        for day_dir in day_dirs:
            for sub in ("TO_PRINT", "PRINTED"):
                sd = day_dir / sub
                if not sd.exists():
                    continue
                for f in sd.glob(f"*{oid}*.pdf"):
                    if f.is_file() and f.stat().st_size > MIN_PDF_BYTES:
                        found.append(str(f))
    except Exception:
        pass
    return sorted(found)


def _lookup_last_weight_kg(sku_code: str) -> float:
    """Best-effort lookup of last shipped weight for a FirstCry SKU from archived labels."""
    sku = (sku_code or "").split("-")[0].strip().upper()
    if not sku or not DAILY_SLIPS_ROOT.exists():
        return DEFAULT_WEIGHT_KG
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
        for day_dir in sorted(DAILY_SLIPS_ROOT.iterdir(), reverse=True)[:30]:
            if not day_dir.is_dir():
                continue
            for pdf_path in day_dir.rglob("*FirstCry*ShippingLabels*.pdf"):
                try:
                    doc = fitz.open(str(pdf_path))
                    try:
                        for page in doc:
                            txt = page.get_text() or ""
                            if sku in txt.upper():
                                m = re.search(r"Weight\s*[:\-]?\s*(\d+(?:\.\d+)?)\s*Kg", txt, re.I)
                                if m:
                                    val = float(m.group(1))
                                    if 0.1 <= val <= 100.0:
                                        return val
                    finally:
                        doc.close()
                except Exception:
                    continue
    except Exception:
        pass
    return DEFAULT_WEIGHT_KG


def _acquire_fc_lock(owner: str) -> contextlib.AbstractContextManager[Any]:
    if os.getenv("EHK_SKIP_PORTAL_LOCK", "").strip() == "1":
        return contextlib.nullcontext()
    try:
        from traffic_controller import acquire_portal_lock
        return acquire_portal_lock("firstcry", owner=owner, timeout_sec=120.0)
    except Exception:
        return contextlib.nullcontext()


def _dismiss_modal(pg: Any, max_clicks: int = 5) -> None:
    for _ in range(max_clicks):
        clicked = pg.evaluate(
            """() => {
                const modal = document.querySelector('div.dialog.modal.is-active, div.modal.is-active');
                if (!modal) return false;
                const btn = modal.querySelector('button.is-danger, button');
                if (btn) { btn.click(); return true; }
                return false;
            }"""
        )
        if not clicked:
            break
        pg.wait_for_timeout(700)


def _extract_b2b_rows(pg: Any) -> list[dict[str, Any]]:
    return pg.evaluate(
        """() => {
            const rows = [];
            for (const tr of document.querySelectorAll('table tbody tr')) {
                const tds = [...tr.querySelectorAll('td')];
                if (tds.length < 10) continue;
                const a = tr.querySelector('a[href*="b2bconfigureorder"]');
                const href = a ? (a.getAttribute('href') || '') : '';
                const oid = (tds[1]?.innerText || '').trim();
                const status = (tds[3]?.innerText || '').trim();
                const totalItems = parseInt((tds[8]?.innerText || '0').trim(), 10) || 0;
                const totalQty = parseInt((tds[9]?.innerText || '0').trim(), 10) || 0;
                if (oid) {
                    rows.push({ order_id: oid, status, total_items: totalItems, total_qty: totalQty, href });
                }
            }
            return rows;
        }"""
    ) or []


def _verify_order_awb(pg: Any, order_id: str) -> dict[str, str]:
    oid = normalize_fc_order_id(order_id)
    pg.goto(FC_SEARCH_URL.format(order_id=oid), wait_until="domcontentloaded", timeout=35000)
    pg.wait_for_timeout(3500)
    _dismiss_modal(pg)
    row = pg.evaluate(
        """() => {
            const tr = document.querySelector('table tbody tr');
            if (!tr) return {};
            const tds = [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim());
            return {
                order_id: tds[0] || '',
                product_id: tds[1] || '',
                style_code: tds[2] || '',
                awb: tds[3] || '',
                order_date: tds[4] || '',
                shipping_date: tds[5] || '',
            };
        }"""
    ) or {}
    return row


def poll_searchdetails_for_awb(
    pg: Any,
    order_id: str,
    *,
    delays: tuple[float, ...] = DEFAULT_SAVE_POLL_DELAYS,
    verify_fn: Any = None,
    sleep_fn: Any = time.sleep,
) -> dict[str, str]:
    """
    Poll searchdetails with backoff after SAVE (handles FirstCry's false-negative
    'An Error occured,please contact system administrator' modal without double-saving).
    """
    checker = verify_fn or _verify_order_awb
    last: dict[str, str] = {}
    for delay in delays:
        if delay > 0:
            sleep_fn(delay)
        try:
            ver = checker(pg, order_id) or {}
            last = ver
            if str(ver.get("awb") or "").strip():
                return ver
        except Exception:
            continue
    return last


def _update_oms_orders_supabase(order_id: str, awb: str, courier: str = "Xpressbees", sb_client: Any = None) -> bool:
    """Immediately reflect verified FirstCry AWB in Supabase oms_orders."""
    oid = normalize_fc_order_id(order_id)
    if not oid or not awb:
        return False
    try:
        sb = sb_client if sb_client is not None else _get_supabase_client()
        if sb is None:
            return False
        payload = {
            "order_status": "Ready to ship",
            "shipment_tracker": str(awb).strip(),
        }
        if courier:
            payload["shipping_company"] = str(courier).strip()
        sb.table("oms_orders").update(payload).eq("channel_order_id", oid).execute()
        return True
    except Exception:
        return False


def override_oms_invoice_status_ready_to_ship(order_id: str, *, headless: bool = True) -> bool:
    """
    Open the order on OMSGuru and override Invoice Status to 'Ready to ship' (status_id=1)
    via /orders/changeInvoiceStatus/<invoice_id> so OMSGuru stops showing 'New'.
    """
    oid = normalize_fc_order_id(order_id)
    if not oid:
        return False
    try:
        from playwright.sync_api import sync_playwright
        from amazon_session_store import OMS_OBJECT_NAME

        with sync_playwright() as p:
            b, c, _, _ = open_portal_context(
                p,
                profile_name="omsguru",
                cloud_object_name=OMS_OBJECT_NAME,
                env_keys=("OMSGURU_SESSION_JSON",),
                local_fallbacks=[SCRAPER_DIR / "oms_session_slim.json"],
                tmp_out=SCRAPER_DIR / "_tmp_oms_override.json",
                domain_filter="omsguru",
                headless=headless,
                ephemeral=(os.name != "nt"),
            )
            try:
                pg = c.pages[0] if c.pages else c.new_page()
                pg.goto("https://client.omsguru.com/orders/newOrders", wait_until="domcontentloaded", timeout=35000)
                pg.wait_for_timeout(3000)
                srch = pg.locator("input[placeholder*='Search' i]").first
                if srch.count() > 0:
                    srch.fill(oid)
                    srch.press("Enter")
                    pg.wait_for_timeout(3500)
                href = pg.evaluate(
                    """(target) => {
                        const a = [...document.querySelectorAll('a')].find(x =>
                            (x.getAttribute('href') || '').includes('/orders/view/') &&
                            ((x.closest('tr')?.innerText || '').includes(target) || (x.innerText || '').includes(target))
                        );
                        return a ? (a.getAttribute('href') || '') : '';
                    }""",
                    oid,
                )
                if not href:
                    return False
                m = re.search(r"/orders/view/(\d+)", href)
                if not m:
                    return False
                inv_id = m.group(1)
                pg.goto(f"https://client.omsguru.com/orders/changeInvoiceStatus/{inv_id}", wait_until="domcontentloaded", timeout=35000)
                pg.wait_for_timeout(2500)
                ok = pg.evaluate(
                    """() => {
                        const s = document.querySelector('#InvoiceStatusId, select[name="data[Invoice][status_id]"]');
                        if (!s) return false;
                        s.value = '1';
                        s.dispatchEvent(new Event('change', { bubbles: true }));
                        return true;
                    }"""
                )
                if not ok:
                    return False
                pg.locator("button[type='submit']:not(:has-text('Search')), input[type='submit']").last.click(timeout=5000)
                pg.wait_for_timeout(3000)
                return True
            finally:
                close_portal_context(
                    b,
                    c,
                    cloud_object_name=OMS_OBJECT_NAME,
                    domain_filter="omsguru",
                    persist_cloud=False,
                )
    except Exception:
        return False


def _scan_awb_in_initiate_pickup(pg: Any, awb: str) -> bool:
    """
    Scan the assigned AWB in FirstCry Initiate Pickup List -> B2B (`input[name='Awbno']`).
    CRITICAL: Call this ONLY AFTER downloading Invoice & Address PDFs, because scanning
    the AWB moves the shipment out of Initiate Pickup Request List.
    """
    clean_awb = re.sub(r"[^A-Za-z0-9]", "", str(awb or "")).strip()
    if not clean_awb:
        return False
    scan_ok = {"done": False}

    def _on_scan_resp(resp: Any) -> None:
        if "scanAwb" in resp.url:
            try:
                j = resp.json()
                if j.get("status") is True:
                    scan_ok["done"] = True
            except Exception:
                pass

    pg.on("response", _on_scan_resp)
    try:
        if "initiatepickuplist" not in (pg.url or "").lower():
            pg.goto(FC_PICKUP_URL, wait_until="domcontentloaded", timeout=35000)
            pg.wait_for_timeout(4000)
            _dismiss_modal(pg)
            pg.evaluate(
                """() => {
                    const a = [...document.querySelectorAll('a, button')].find(el => (el.innerText || '').trim() === 'B2B');
                    if (a) a.click();
                }"""
            )
            pg.wait_for_timeout(3000)
            _dismiss_modal(pg)

        scan_input = pg.locator("input[name='Awbno']").first
        if scan_input.count() == 0 or not scan_input.is_visible():
            return False
        scan_input.click(timeout=4000)
        scan_input.fill(clean_awb)
        pg.wait_for_timeout(300)
        scan_input.press("Enter")
        pg.wait_for_timeout(4500)
        if not scan_ok["done"]:
            body = pg.evaluate("() => (document.body?.innerText || '')") or ""
            if "shipping type updated successfully" in body.lower():
                scan_ok["done"] = True
        _dismiss_modal(pg)
        return scan_ok["done"]
    except Exception:
        return False
    finally:
        try:
            pg.remove_listener("response", _on_scan_resp)
        except Exception:
            pass


def _download_b2b_docs_from_pickup(
    pg: Any,
    order_id: str,
    *,
    slips_root: Path | None = None,
) -> tuple[list[str], str]:
    """
    Open Initiate Pickup List -> B2B, capture getOrderInvoiceURL presigned S3 PDFs for
    'Print Invoice' and 'Print Address', validate %PDF & size > 1024 bytes, save into
    today's TO_PRINT folder, and return (saved_paths, courier).
    """
    oid_up = normalize_fc_order_id(order_id)
    now_ist = datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")
    hhmm = now_ist.strftime("%H%M")
    root = Path(slips_root) if slips_root else DAILY_SLIPS_ROOT
    to_print = root / today_str / "TO_PRINT"
    to_print.mkdir(parents=True, exist_ok=True)

    presigned: dict[str, str] = {}
    current = {"name": ""}
    courier = ""

    def _on_resp(resp: Any) -> None:
        nonlocal courier
        if "pickuplist" in resp.url:
            try:
                j = resp.json()
                for row in j.get("data") or []:
                    if normalize_fc_order_id(row.get("poid") or "") == oid_up:
                        c_name = str(row.get("shippingcompany") or "").strip()
                        if c_name:
                            courier = c_name
            except Exception:
                pass
        if "getOrderInvoiceURL" in resp.url:
            try:
                j = resp.json()
                data = j.get("data") or []
                if data and data[0].get("presignedurl"):
                    presigned[current["name"]] = str(data[0]["presignedurl"])
            except Exception:
                pass

    pg.on("response", _on_resp)
    saved_paths: list[str] = []
    try:
        pg.goto(FC_PICKUP_URL, wait_until="domcontentloaded", timeout=35000)
        pg.wait_for_timeout(4500)
        _dismiss_modal(pg)

        pg.evaluate(
            """() => {
                const a = [...document.querySelectorAll('a, button')].find(el => (el.innerText || '').trim() === 'B2B');
                if (a) a.click();
            }"""
        )
        pg.wait_for_timeout(3500)
        _dismiss_modal(pg)

        for item_text in ("Print Invoice", "Print Address"):
            current["name"] = item_text
            opened = pg.evaluate(
                """(oid) => {
                    const rows = [...document.querySelectorAll('table tbody tr')];
                    const tr = rows.find(r => (r.innerText || '').toUpperCase().includes(oid));
                    const burger = tr ? tr.querySelector('a.sales-burger') : null;
                    if (burger) { burger.click(); return true; }
                    return false;
                }""",
                oid_up,
            )
            if not opened:
                continue
            pg.wait_for_timeout(500)
            pg.evaluate(
                """(txt) => {
                    const items = [...document.querySelectorAll('a.sales-item')];
                    const el = items.find(a => (a.innerText || '').trim() === txt);
                    if (el) el.click();
                }""",
                item_text,
            )
            pg.wait_for_timeout(4000)
    finally:
        try:
            pg.remove_listener("response", _on_resp)
        except Exception:
            pass

    for name, url in presigned.items():
        kind = "Invoices" if name == "Print Invoice" else "Labels"
        out = to_print / f"FC_{hhmm}_{kind}1_{oid_up}.pdf"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            if is_valid_pdf_bytes(data):
                out.write_bytes(data)
                saved_paths.append(str(out))
        except Exception:
            pass

    return saved_paths, courier


def process_pending_firstcry_b2b_orders(
    *,
    target_order_ids: list[str] | None = None,
    headless: bool = True,
    dry_run: bool = False,
    state_path: Path | None = None,
    slips_root: Path | None = None,
) -> dict[str, Any]:
    """
    Scan FirstCry Vcom Pending Orders -> B2B tab with idempotent crash recovery.
    - Already queued/printed orders: strict no-op (never re-runs SAVE or double-prints).
    - shipment_created orders (or targets missing from Pending): resume PDF download
      directly from Initiate Pickup List -> B2B without re-running SAVE.
    - Single-SKU & single-qty orders: auto-process via Configure Order -> SAVE -> poll AWB
      -> update Supabase oms_orders -> download PDFs -> sync Print tab manifest.
    - Multi-SKU or multi-qty orders: skip auto-processing and emit urgent ntfy notification.
    """
    sp = Path(state_path) if state_path else DEFAULT_STATE_PATH
    state = load_b2b_state(sp)
    targets = {normalize_fc_order_id(x) for x in (target_order_ids or []) if normalize_fc_order_id(x)}

    result: dict[str, Any] = {
        "processed": [],
        "resumed": [],
        "notified_multi": [],
        "failed": [],
        "skipped": [],
        "saved_paths": [],
    }

    # Strict idempotency pre-check: if all requested target_order_ids are already queued/printed, no-op!
    if targets:
        remaining_targets: set[str] = set()
        for tid in sorted(targets):
            st_entry = state.get(tid) or {}
            st_name = str(st_entry.get("state") or "")
            existing_pdfs = has_existing_b2b_pdfs(tid, slips_root=slips_root)
            if st_name == "tspl_queued" or existing_pdfs:
                if existing_pdfs and st_name != "tspl_queued":
                    update_b2b_state(state, tid, "tspl_queued", saved_paths=existing_pdfs, state_path=sp)
                result["skipped"].append(f"{tid}:already_queued")
            else:
                remaining_targets.add(tid)
        if not remaining_targets:
            return result
        targets = remaining_targets

    from playwright.sync_api import sync_playwright

    with _acquire_fc_lock(owner="firstcry_b2b_processor"):
        with sync_playwright() as p:
            b, c, _, pdir = open_portal_context(
                p,
                profile_name="firstcry",
                cloud_object_name=FIRSTCRY_OBJECT_NAME,
                env_keys=("FIRSTCRY_SESSION_JSON",),
                local_fallbacks=[SCRAPER_DIR / "_tmp_audit_fc.json", SCRAPER_DIR / "firstcry_session.json"],
                tmp_out=SCRAPER_DIR / "_tmp_audit_fc.json",
                domain_filter="brainbees",
                headless=headless,
                ephemeral=(os.name != "nt"),
            )
            try:
                pg = c.pages[0] if c.pages else c.new_page()
                pg.set_viewport_size({"width": 1440, "height": 1100})
                pg.goto(FC_PENDING_URL, wait_until="domcontentloaded", timeout=35000)
                pg.wait_for_timeout(4500)
                _dismiss_modal(pg)

                pg.evaluate(
                    """() => {
                        const a = [...document.querySelectorAll('a')].find(el => (el.innerText || '').trim() === 'B2B');
                        if (a) a.click();
                    }"""
                )
                pg.wait_for_timeout(3500)
                _dismiss_modal(pg)

                rows = _extract_b2b_rows(pg)
                seen_oids: set[str] = set()

                for row in rows:
                    oid = normalize_fc_order_id(row.get("order_id") or "")
                    if not oid:
                        continue
                    seen_oids.add(oid)
                    if targets and oid not in targets:
                        result["skipped"].append(oid)
                        continue

                    st_entry = state.get(oid) or {}
                    existing_pdfs = has_existing_b2b_pdfs(oid, slips_root=slips_root)
                    if str(st_entry.get("state") or "") == "tspl_queued" or existing_pdfs:
                        result["skipped"].append(f"{oid}:already_queued")
                        continue

                    total_items = int(row.get("total_items") or 0)
                    total_qty = int(row.get("total_qty") or 0)
                    href = str(row.get("href") or "").strip()

                    if should_notify_for_b2b_order(total_items, total_qty):
                        msg = f"FirstCry B2B multi-SKU/multi-qty order {oid} (items={total_items}, qty={total_qty}) requires manual processing."
                        result["notified_multi"].append(oid)
                        record_attention(
                            "b2b_manual_required",
                            channel="fc",
                            summary=msg[:300],
                            details={"order_id": oid, "total_items": total_items, "total_qty": total_qty, "portal_url": FC_PENDING_URL},
                        )
                        send_ntfy_card(
                            title=f"FirstCry B2B Manual Needed: {oid}",
                            subtitle=msg,
                            status="warn",
                            level="urgent",
                            priority="max",
                            metrics=[("Order", oid), ("Items", str(total_items)), ("Qty", str(total_qty))],
                            rows=[("FC B2B", oid, "Process on panel")],
                            click_url=FC_PENDING_URL,
                            dedupe_key=f"fc_b2b_multi|{oid}",
                            dedupe_sec=3600,
                        )
                        continue

                    if dry_run:
                        result["skipped"].append(f"{oid}:dry_run")
                        continue

                    if not href:
                        result["failed"].append({"order_id": oid, "error": "missing_configure_href"})
                        continue

                    cfg_url = f"https://in-vcom.brainbees.com/{href.lstrip('/')}"
                    sku_code = ""

                    def _cap_cfg(resp: Any) -> None:
                        nonlocal sku_code
                        if "configuration_list" in resp.url:
                            try:
                                j = resp.json()
                                data = (j.get("data") or [{}])[0]
                                sku_code = str(data.get("stylecode") or "")
                            except Exception:
                                pass

                    pg.on("response", _cap_cfg)
                    try:
                        update_b2b_state(state, oid, "pending", state_path=sp)
                        pg.goto(cfg_url, wait_until="domcontentloaded", timeout=35000)
                        pg.wait_for_timeout(5000)
                        _dismiss_modal(pg)

                        # Step 1: Confirm with Comment
                        comment_in = pg.locator("input[name='Comment']")
                        if comment_in.count() > 0 and comment_in.first.is_visible():
                            comment_in.first.fill("Confirmed")
                            pg.wait_for_timeout(400)
                            pg.locator("#confirmButton").click(timeout=5000)
                            pg.wait_for_timeout(3000)

                        # Step 2: Check item & Create New Shipment
                        chk = pg.locator("#chkSelect").first
                        if chk.count() > 0 and not chk.is_checked():
                            chk.check()
                        pg.wait_for_timeout(300)
                        pg.locator("select[name='Shipment']").first.select_option(label="Create New Shipment")
                        pg.wait_for_timeout(1200)
                        pg.locator("button:has-text('Confirm')").first.click(timeout=5000)
                        pg.wait_for_timeout(2500)

                        # Step 3: Weight + matching volumetric dims + packaging option safety check
                        weight_kg = _lookup_last_weight_kg(sku_code)
                        if weight_kg <= 0:
                            weight_kg = DEFAULT_WEIGHT_KG
                        l_cm, b_cm, h_cm = volumetric_dims_for_weight_kg(weight_kg)
                        pg.locator("#Weight").fill(str(weight_kg).rstrip("0").rstrip("."))
                        pg.wait_for_timeout(300)

                        box_opts = pg.evaluate(
                            """() => {
                                const sel = document.querySelector('#boxselect');
                                if (!sel) return [];
                                return [...sel.options].map(o => ({ value: o.value, label: (o.text || '').trim() }));
                            }"""
                        ) or []
                        matched_val = match_packaging_option_value(box_opts, "NonFCPackaging Material")
                        if matched_val is None:
                            msg = f"FirstCry B2B {oid}: 'NonFCPackaging Material' option missing in #boxselect; aborted before SAVE."
                            record_attention(
                                "b2b_packaging_option_missing",
                                channel="fc",
                                summary=msg[:300],
                                details={"order_id": oid, "options_count": len(box_opts)},
                            )
                            send_ntfy_card(
                                title=f"FirstCry B2B Packaging Missing: {oid}",
                                subtitle=msg,
                                status="error",
                                level="urgent",
                                priority="max",
                                metrics=[("Order", oid), ("Options", str(len(box_opts)))],
                                rows=[("FC B2B", oid, "Select box manually")],
                                click_url=cfg_url,
                                dedupe_key=f"fc_b2b_pkg_missing|{oid}",
                                dedupe_sec=3600,
                            )
                            result["failed"].append({"order_id": oid, "error": "b2b_packaging_option_missing"})
                            continue

                        pg.locator("#boxselect").select_option(value=matched_val)
                        pg.wait_for_timeout(500)
                        pg.locator("input[name='Length']").fill(str(l_cm))
                        pg.locator("input[name='Breadth']").fill(str(b_cm))
                        nums = pg.locator("input[type='number']")
                        if nums.count() >= 4:
                            nums.nth(nums.count() - 1).fill(str(h_cm))
                        pg.wait_for_timeout(400)

                        # Step 4: Click SAVE ONCE (never double-save!)
                        pg.locator("button:has-text('SAVE')").first.click(timeout=5000)

                        # Step 5: Poll searchdetails with backoff for false-negative SAVE modal
                        ver = poll_searchdetails_for_awb(pg, oid)
                        awb = str(ver.get("awb") or "").strip()
                        if awb:
                            update_b2b_state(state, oid, "shipment_created", awb=awb, state_path=sp)
                            doc_paths, courier = _download_b2b_docs_from_pickup(pg, oid, slips_root=slips_root)
                            # CRITICAL: Always scan the AWB in Initiate Pickup List -> B2B AFTER PDFs are saved.
                            awb_scanned = _scan_awb_in_initiate_pickup(pg, awb) if doc_paths else False
                            eff_courier = courier or "Xpressbees"
                            _update_oms_orders_supabase(oid, awb, eff_courier)
                            override_oms_invoice_status_ready_to_ship(oid, headless=headless)
                            if doc_paths:
                                update_b2b_state(state, oid, "pdfs_downloaded", awb=awb, courier=eff_courier, saved_paths=doc_paths, state_path=sp)
                                state[oid]["awb_scanned"] = awb_scanned
                                save_b2b_state(state, sp)
                                result["saved_paths"].extend(doc_paths)
                            result["processed"].append({
                                "order_id": oid,
                                "sku": sku_code,
                                "awb": awb,
                                "awb_scanned": awb_scanned,
                                "courier": eff_courier,
                                "weight_kg": weight_kg,
                                "dims_cm": f"{l_cm}x{b_cm}x{h_cm}",
                                "shipping_date": ver.get("shipping_date", ""),
                                "saved_paths": doc_paths,
                            })
                        else:
                            result["failed"].append({"order_id": oid, "error": "no_awb_after_save", "verify": ver})
                    except Exception as exc:
                        result["failed"].append({"order_id": oid, "error": str(exc)[:240]})
                    finally:
                        try:
                            pg.remove_listener("response", _cap_cfg)
                        except Exception:
                            pass

                # Crash recovery: resume PDF download for shipment_created or missing target_order_ids
                resume_candidates: set[str] = set()
                for oid_s, entry in state.items():
                    if str(entry.get("state") or "") == "shipment_created" and oid_s not in seen_oids:
                        resume_candidates.add(oid_s)
                for tid in targets:
                    if tid not in seen_oids:
                        resume_candidates.add(tid)

                for oid_r in sorted(resume_candidates):
                    if dry_run:
                        result["skipped"].append(f"{oid_r}:resume_dry_run")
                        continue
                    existing_pdfs = has_existing_b2b_pdfs(oid_r, slips_root=slips_root)
                    if existing_pdfs:
                        update_b2b_state(state, oid_r, "tspl_queued", saved_paths=existing_pdfs, state_path=sp)
                        result["skipped"].append(f"{oid_r}:already_queued")
                        continue
                    doc_paths, courier = _download_b2b_docs_from_pickup(pg, oid_r, slips_root=slips_root)
                    if doc_paths:
                        eff_courier = courier or str((state.get(oid_r) or {}).get("courier") or "Xpressbees")
                        awb_r = str((state.get(oid_r) or {}).get("awb") or "")
                        awb_scanned_r = _scan_awb_in_initiate_pickup(pg, awb_r) if awb_r else False
                        if awb_r:
                            _update_oms_orders_supabase(oid_r, awb_r, eff_courier)
                        update_b2b_state(state, oid_r, "pdfs_downloaded", awb=awb_r, courier=eff_courier, saved_paths=doc_paths, state_path=sp)
                        state[oid_r]["awb_scanned"] = awb_scanned_r
                        save_b2b_state(state, sp)
                        result["saved_paths"].extend(doc_paths)
                        result["resumed"].append({"order_id": oid_r, "saved_paths": doc_paths, "courier": eff_courier, "awb_scanned": awb_scanned_r})
            finally:
                close_portal_context(
                    b,
                    c,
                    cloud_object_name=FIRSTCRY_OBJECT_NAME,
                    domain_filter="brainbees",
                    profile_dir=pdir,
                    persist_cloud=False,
                )

    if result["saved_paths"]:
        try:
            sync_print_queue_manifest(datetime.now(IST).strftime("%Y-%m-%d"), force=True)
            for item in result["processed"] + result["resumed"]:
                if item.get("saved_paths"):
                    update_b2b_state(state, item["order_id"], "tspl_queued", saved_paths=item["saved_paths"], state_path=sp)
        except Exception:
            pass

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Process single-SKU/single-qty FirstCry B2B orders directly on Vcom.")
    parser.add_argument("--order-id", action="append", default=[], help="Specific B2B Order ID(s) to process")
    parser.add_argument("--dry-run", action="store_true", help="Inspect only without clicking SAVE")
    args = parser.parse_args()
    res = process_pending_firstcry_b2b_orders(
        target_order_ids=args.order_id or None,
        dry_run=args.dry_run,
    )
    print(res)
    return 0 if not res["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

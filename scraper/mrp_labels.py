"""
mrp_labels.py - Amazon DF-only MRP / ASIN / MSKU / Title vector PDF label generator,
master Excel/Supabase lookup, safe Excel COM append, and missing-ASIN recovery.

NEVER generates labels for Flex, Flipkart, FirstCry, or any non-DF channel.

Formats (1:1 BarTender vector match via ReportLab + Code 128 barcodes):
  - Format A ("small"): 50.0 x 25.0 mm, 1-up, target `TSC DA310 (Copy 2)`
      * No outer border; crisp black horizontal lines spanning full width.
      * Top: centered Code 128 barcode encoding ASIN (no embedded barcode text).
      * Row 1 (no vertical divider): bold `ASIN` left, `<ASIN>` centered-right.
      * Row 2 (vertical divider): bold `MRP` | bold `Rs. <MRP>` + regular ` .00 (incl of all Taxes)`.
      * Row 3 (same vertical divider): bold `MSKU` | regular `<Merchant SKU>`.
      * Bottom: bold underlined `TITLE` header on its own line, wrapped regular title (<=3 lines, auto-sized).

  - Format B ("a5"): 210 x 148 mm A5 Landscape zone anchored at the top of an A4 Portrait
      (210 x 297 mm) canvas, 4 cols x 2 rows = 8 labels/sheet rotated 90 deg CCW.
      Each label is 67.5 x 47.75 mm (5 mm outer margins, 3 mm col/row gaps) so ALL 8 labels
      fit cleanly inside a single 210 x 148 mm A5 Landscape sheet with zero clipping.
      * Solid black outer border rectangle around each 67.5 x 47.75 mm label.
      * Top: centered Code 128 barcode encoding ASIN, bold `ASIN:` + regular ` <ASIN>` centered below.
      * Row 2 (no vertical divider): bold `MRP:` + bold `Rs.<MRP>` + regular ` .00 (incl of all Taxes)`.
      * Row 3 (no vertical divider): bold `MSKU:` + regular `<Merchant SKU>`.
      * Bottom: wrapped regular product title directly below MSKU line (NO `TITLE` heading).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from reportlab.graphics.barcode import code128
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas as rl_canvas

IST = timezone(timedelta(hours=5, minutes=30))
MRP_PRINTER_DEFAULT = "TSC DA310 (Copy 1)"

EXCEL_CANDIDATE_PATHS = (
    r"G:\My Drive\DOCUMENTS\DOCUMENTS\PARTIES\AMAZON - RETAIL\LABELS\deepak pc\RKW\LABEL SHEET - RKW.xls",
    r"H:\My Drive\DOCUMENTS\DOCUMENTS\PARTIES\AMAZON - RETAIL\LABELS\deepak pc\RKW\LABEL SHEET - RKW.xls",
)

# Regexes for DF invoice parsing
_ORDER_ID_RE = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
_ASIN_RE = re.compile(r"\b(B0[A-Z0-9]{8}|[A-Z0-9]{10})\b")
_DF_ASIN_LINE_RE = re.compile(r"\|\s*(B0[A-Z0-9]{8})\s*[\(\s]", re.I)


def _now_ist() -> datetime:
    return datetime.now(IST)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_excel_sheet_path() -> Path | None:
    """Resolve `LABEL SHEET - RKW.xls` via env override, office-pc G:\\, or Main PC H:\\ fallback."""
    env_p = os.getenv("MRP_LABEL_SHEET_PATH", "").strip()
    if env_p:
        p = Path(env_p)
        if p.exists():
            return p
    for cand in EXCEL_CANDIDATE_PATHS:
        p = Path(cand)
        if p.exists():
            return p
    return Path(env_p or EXCEL_CANDIDATE_PATHS[0])


def _normalize_mrp_int_str(mrp: Any) -> str:
    """Format MRP as clean integer string without trailing .0 (e.g. 2400.0 -> '2400')."""
    if mrp is None:
        return "0"
    s = str(mrp).strip().replace(",", "").replace("Rs.", "").replace("Rs", "").replace("₹", "").strip()
    try:
        val = float(s)
        if abs(val - round(val)) < 1e-6:
            return str(int(round(val)))
        return f"{val:.2f}"
    except Exception:
        return re.sub(r"\.00?$", "", s) or "0"


def _sanitize_label_text(text: str) -> str:
    """Strip any stray LaTeX/math markup (e.g. $31\\times35\\times39$ -> 31x35x39) and normalize whitespace."""
    s = str(text or "")
    s = s.replace("\\times", "x").replace("×", "x")
    s = re.sub(r"\$([^$]+)\$", r"\1", s)
    s = s.replace("$", "")
    return re.sub(r"\s+", " ", s).strip()


def _normalize_row(raw: dict[str, Any]) -> dict[str, Any]:
    asin = str(raw.get("asin") or raw.get("ASIN") or "").strip().upper()
    msku = _sanitize_label_text(str(raw.get("merchant_sku") or raw.get("Merchant SKU") or raw.get("msku") or ""))
    mrp_val = raw.get("mrp") if "mrp" in raw else raw.get("MRP")
    mrp_str = _normalize_mrp_int_str(mrp_val)
    try:
        mrp_num = float(mrp_str)
    except Exception:
        mrp_num = 0.0
    title = _sanitize_label_text(str(raw.get("title") or raw.get("TITLE") or ""))
    fnsku = str(raw.get("fnsku") or raw.get("FNSKU") or "").strip() or None
    return {
        "asin": asin,
        "merchant_sku": msku,
        "mrp": mrp_num,
        "mrp_str": mrp_str,
        "title": title,
        "fnsku": fnsku,
        "source": str(raw.get("source") or "excel"),
        "excel_sync_pending": bool(raw.get("excel_sync_pending", False)),
    }


def _read_excel_sheet_rows(excel_path: Path | None = None) -> list[dict[str, Any]]:
    """
    Read `Sheet1` from `LABEL SHEET - RKW.xls` via a read-only temp copy so reading
    NEVER locks the file for staff. Uses `xlrd` if installed, else Windows Excel COM.
    """
    path = excel_path or resolve_excel_sheet_path()
    if path is None or not path.exists():
        return []

    with tempfile.TemporaryDirectory(prefix="mrp_xls_") as td:
        tmp_copy = Path(td) / path.name
        shutil.copy2(str(path), str(tmp_copy))

        # Fast path: xlrd (if installed)
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(str(tmp_copy))
            sh = wb.sheet_by_name("Sheet1") if "Sheet1" in wb.sheet_names() else wb.sheet_by_index(0)
            if sh.nrows < 2:
                return []
            headers = [str(sh.cell_value(0, c)).strip() for c in range(sh.ncols)]
            out: list[dict[str, Any]] = []
            for r in range(1, sh.nrows):
                d = {headers[c]: sh.cell_value(r, c) for c in range(min(len(headers), sh.ncols))}
                norm = _normalize_row({**d, "source": "excel"})
                if norm["asin"]:
                    out.append(norm)
            return out
        except ImportError:
            pass
        except Exception:
            pass

        # Fallback: Windows Excel COM (ReadOnly=True on temp copy)
        if os.name == "nt":
            try:
                import pythoncom  # type: ignore
                import win32com.client  # type: ignore

                pythoncom.CoInitialize()
                excel = None
                wb = None
                try:
                    excel = win32com.client.DispatchEx("Excel.Application")
                    excel.Visible = False
                    excel.DisplayAlerts = False
                    wb = excel.Workbooks.Open(str(tmp_copy), ReadOnly=True)
                    sh = wb.Sheets("Sheet1")
                    used = sh.UsedRange
                    nrows = int(used.Rows.Count)
                    ncols = min(10, int(used.Columns.Count))
                    if nrows < 2 or ncols < 2:
                        return []
                    vals = sh.Range(sh.Cells(1, 1), sh.Cells(nrows, ncols)).Value
                    if not vals or len(vals) < 2:
                        return []
                    headers = [str(h or "").strip() for h in vals[0]]
                    out = []
                    for row in vals[1:]:
                        d = {headers[i]: row[i] for i in range(min(len(headers), len(row)))}
                        norm = _normalize_row({**d, "source": "excel"})
                        if norm["asin"]:
                            out.append(norm)
                    return out
                finally:
                    if wb is not None:
                        try:
                            wb.Close(False)
                        except Exception:
                            pass
                    if excel is not None:
                        try:
                            excel.Quit()
                        except Exception:
                            pass
                    try:
                        pythoncom.CoUninitialize()
                    except Exception:
                        pass
            except Exception as exc:
                print(f"[mrp_labels] Excel COM read failed ({exc})", flush=True)
                return []
    return []


def _read_supabase_master(client: Any = None) -> list[dict[str, Any]]:
    sb = client
    if sb is None:
        try:
            from amazon_session_store import _get_supabase_client

            sb = _get_supabase_client()
        except Exception:
            return []
    if sb is None:
        return []
    try:
        res = sb.table("mrp_label_master").select("asin,merchant_sku,mrp,title,fnsku,excel_sync_pending,source").execute()
        out: list[dict[str, Any]] = []
        for row in res.data or []:
            norm = _normalize_row({**row, "source": row.get("source") or "supabase"})
            if norm["asin"]:
                out.append(norm)
        return out
    except Exception as exc:
        print(f"[mrp_labels] Supabase mrp_label_master read skipped ({exc})", flush=True)
        return []


def load_mrp_master_map(
    *,
    excel_path: Path | None = None,
    supabase_client: Any = None,
    include_excel: bool = True,
    include_supabase: bool = True,
) -> dict[str, dict[str, Any]]:
    """Merge Excel `Sheet1` + Supabase `mrp_label_master` overrides (Supabase wins on conflict)."""
    merged: dict[str, dict[str, Any]] = {}
    if include_excel:
        for row in _read_excel_sheet_rows(excel_path):
            merged[row["asin"]] = row
    if include_supabase:
        for row in _read_supabase_master(supabase_client):
            merged[row["asin"]] = row
    return merged


def append_row_to_excel_com(
    entry: dict[str, Any],
    *,
    excel_path: Path | None = None,
) -> dict[str, Any]:
    """
    Append a new row to `Sheet1` of `LABEL SHEET - RKW.xls` via Windows Excel COM.
    Preserves `Sheet2` VLOOKUP formulas and BarTender compatibility (NEVER uses xlwt).
    Returns {"ok": True} or {"ok": False, "locked": bool, "error": str}.
    """
    if os.name != "nt":
        return {"ok": False, "locked": False, "error": "Excel COM requires Windows"}
    path = excel_path or resolve_excel_sheet_path()
    if path is None or not path.exists():
        return {"ok": False, "locked": False, "error": f"Excel file not found: {path}"}

    norm = _normalize_row(entry)
    if not norm["asin"]:
        return {"ok": False, "locked": False, "error": "Missing ASIN"}

    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore

        pythoncom.CoInitialize()
        excel = None
        wb = None
        try:
            excel = win32com.client.DispatchEx("Excel.Application")
            excel.Visible = False
            excel.DisplayAlerts = False
            wb = excel.Workbooks.Open(str(path), ReadOnly=False)
            if wb.ReadOnly:
                return {"ok": False, "locked": True, "error": "Workbook is open/locked by another user"}
            sh = wb.Sheets("Sheet1")
            used = sh.UsedRange
            last_row = int(used.Rows.Count) + int(used.Row) - 1
            # Check if ASIN already exists in column B
            for r in range(2, last_row + 1):
                existing = str(sh.Cells(r, 2).Value or "").strip().upper()
                if existing == norm["asin"]:
                    sh.Cells(r, 1).Value = norm["merchant_sku"]
                    sh.Cells(r, 2).Value = norm["asin"]
                    sh.Cells(r, 3).Value = norm["mrp"]
                    sh.Cells(r, 4).Value = norm["title"]
                    sh.Cells(r, 5).Value = norm["fnsku"] or ""
                    wb.Save()
                    return {"ok": True, "updated_row": r}
            new_row = last_row + 1
            sh.Cells(new_row, 1).Value = norm["merchant_sku"]
            sh.Cells(new_row, 2).Value = norm["asin"]
            sh.Cells(new_row, 3).Value = norm["mrp"]
            sh.Cells(new_row, 4).Value = norm["title"]
            sh.Cells(new_row, 5).Value = norm["fnsku"] or ""
            wb.Save()
            return {"ok": True, "appended_row": new_row}
        finally:
            if wb is not None:
                try:
                    wb.Close(False)
                except Exception:
                    pass
            if excel is not None:
                try:
                    excel.Quit()
                except Exception:
                    pass
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    except Exception as exc:
        msg = str(exc)
        locked = any(k in msg.lower() for k in ("lock", "used by another", "read-only", "cannot access", "permission"))
        return {"ok": False, "locked": locked, "error": msg}


def save_mrp_master_entry(
    entry: dict[str, Any],
    *,
    updated_by: str = "portal",
    supabase_client: Any = None,
    excel_path: Path | None = None,
    try_excel_now: bool = True,
) -> dict[str, Any]:
    """
    Upsert missing ASIN details into Supabase `mrp_label_master` immediately,
    then attempt Excel COM append (sets `excel_sync_pending=True` if locked).
    """
    norm = _normalize_row(entry)
    if not norm["asin"]:
        raise ValueError("ASIN is required")

    sb = supabase_client
    if sb is None:
        try:
            from amazon_session_store import _get_supabase_client

            sb = _get_supabase_client()
        except Exception:
            sb = None

    excel_res: dict[str, Any] = {"ok": False, "skipped": not try_excel_now}
    if try_excel_now:
        excel_res = append_row_to_excel_com(norm, excel_path=excel_path)

    excel_sync_pending = not bool(excel_res.get("ok"))
    payload = {
        "asin": norm["asin"],
        "merchant_sku": norm["merchant_sku"],
        "mrp": norm["mrp"],
        "title": norm["title"],
        "fnsku": norm["fnsku"],
        "excel_sync_pending": excel_sync_pending,
        "excel_synced_at": _now_iso() if not excel_sync_pending else None,
        "source": "panel",
        "updated_by": updated_by,
        "updated_at": _now_iso(),
    }
    sb_ok = False
    if sb is not None:
        try:
            sb.table("mrp_label_master").upsert(payload, on_conflict="asin").execute()
            sb_ok = True
        except Exception as exc:
            print(f"[mrp_labels] Supabase upsert failed ({exc})", flush=True)

    excel_ok = bool(excel_res.get("ok"))
    saved_ok = bool(sb_ok or excel_ok)
    res_out: dict[str, Any] = {
        "ok": saved_ok,
        "entry": norm,
        "supabase_saved": sb_ok,
        "excel_synced": excel_ok,
        "excel_sync_pending": excel_sync_pending,
        "excel_result": excel_res,
    }
    if not saved_ok:
        res_out["error"] = "Failed to save MRP master entry to both Supabase and Excel."
    return res_out


def retry_pending_excel_syncs(*, supabase_client: Any = None, excel_path: Path | None = None) -> dict[str, Any]:
    """Retry appending any `excel_sync_pending=true` rows from Supabase to `LABEL SHEET - RKW.xls`."""
    sb = supabase_client
    if sb is None:
        try:
            from amazon_session_store import _get_supabase_client

            sb = _get_supabase_client()
        except Exception:
            return {"ok": False, "synced": 0, "pending": 0}
    if sb is None:
        return {"ok": False, "synced": 0, "pending": 0}
    try:
        rows = (
            sb.table("mrp_label_master")
            .select("asin,merchant_sku,mrp,title,fnsku")
            .eq("excel_sync_pending", True)
            .limit(20)
            .execute()
            .data
            or []
        )
    except Exception:
        return {"ok": False, "synced": 0, "pending": 0}
    synced = 0
    for r in rows:
        res = append_row_to_excel_com(r, excel_path=excel_path)
        if res.get("ok"):
            synced += 1
            try:
                sb.table("mrp_label_master").update(
                    {"excel_sync_pending": False, "excel_synced_at": _now_iso()}
                ).eq("asin", r["asin"]).execute()
            except Exception:
                pass
    return {"ok": True, "synced": synced, "pending": len(rows) - synced}


# ---------------------------------------------------------------------------
# DF Invoice Parsing: (order_id, asin, qty)
# ---------------------------------------------------------------------------

def parse_df_invoice_items_from_text(text: str) -> list[dict[str, Any]]:
    """
    Parse (order_id, asin, qty) line items from an Amazon DF tax invoice page text.
    Preserves exact sequence in the invoice PDF.
    """
    items: list[dict[str, Any]] = []
    if not text:
        return items
    m_oid = _ORDER_ID_RE.search(text)
    order_id = m_oid.group(1) if m_oid else ""

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        # PDF text extraction may split the title, pipe and ASIN across lines.
        # Match explicit ASINs as well as the usual title | ASIN form.
        matches = list(re.finditer(r"\bB0[A-Z0-9]{8}\b", ln, re.I))
        if not matches:
            continue
        for m_asin in matches:
            asin = m_asin.group(0).upper()
            if any(item["asin"] == asin for item in items):
                continue
            window = " ".join(lines[i : min(len(lines), i + 5)])
            m_qty_word = re.search(r"\bqty[:\s]+(\d{1,3})\b", window, re.I)
            m_price_qty = re.search(r"(?:₹|Rs\.?)\s*[\d,]+\.\d{2}\s+(\d{1,3})\s+(?:₹|Rs\.?)\s*[\d,]+\.\d{2}", window)
            qty = max(1, int((m_qty_word or m_price_qty).group(1))) if (m_qty_word or m_price_qty) else 1
            items.append({"order_id": order_id, "asin": asin, "qty": qty})
    return items


def parse_df_invoice_pdf(pdf_path: str | Path) -> list[dict[str, Any]]:
    """Extract ordered list of `{order_id, asin, qty}` from a DF invoice PDF."""
    path = Path(pdf_path)
    if not path.exists():
        return []
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
        doc = fitz.open(str(path))
        out: list[dict[str, Any]] = []
        try:
            for page in doc:
                txt = page.get_text("text") or ""
                out.extend(parse_df_invoice_items_from_text(txt))
        finally:
            doc.close()
        return out
    except Exception as exc:
        print(f"[mrp_labels] Failed to parse DF invoice PDF {path}: {exc}", flush=True)
        return []


def resolve_batch_mrp_items(
    invoice_items: list[dict[str, Any]],
    master_map: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Expand `(order_id, asin, qty)` strictly in order into:
      - matched_labels: 1 entry per unit ordered (qty N -> N label dicts)
      - missing_items: list of `{order_id, asin, qty}` not found in master_map
    """
    matched: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for item in invoice_items:
        asin = str(item.get("asin") or "").strip().upper()
        oid = str(item.get("order_id") or "").strip()
        qty = max(1, int(item.get("qty") or 1))
        if not asin:
            continue
        meta = master_map.get(asin)
        if meta is None:
            missing.append({"order_id": oid, "asin": asin, "qty": qty})
            continue
        for _ in range(qty):
            matched.append({**meta, "order_id": oid})
    return matched, missing


# ---------------------------------------------------------------------------
# Vector Text Wrapping Helpers
# ---------------------------------------------------------------------------

def _wrap_text(text: str, font_name: str, font_size: float, max_width: float, max_lines: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if pdfmetrics.stringWidth(cand, font_name, font_size) <= max_width:
            cur = cand
        else:
            if cur:
                lines.append(cur)
                if len(lines) >= max_lines:
                    return lines
            cur = w
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines


def _fit_wrapped_text(
    text: str,
    font_name: str,
    max_width: float,
    max_height: float,
    *,
    max_lines: int = 3,
    start_size: float = 5.4,
    min_size: float = 3.2,
    leading_ratio: float = 1.18,
) -> tuple[list[str], float, float]:
    size = start_size
    while size >= min_size:
        leading = size * leading_ratio
        lines = _wrap_text(text, font_name, size, max_width, max_lines)
        total_words = len((text or "").split())
        shown_words = sum(len(ln.split()) for ln in lines)
        if len(lines) * leading <= max_height and (shown_words >= total_words or size <= min_size + 0.1):
            return lines, size, leading
        size -= 0.2
    leading = min_size * leading_ratio
    return _wrap_text(text, font_name, min_size, max_width, max_lines), min_size, leading


# ---------------------------------------------------------------------------
# Format A: Small Thermal (50.0 x 25.0 mm, 1-up, TSC DA310 (Copy 2))
# ---------------------------------------------------------------------------

def _fit_small_title(title: str, width: float, top: float) -> tuple[list[str], float, float]:
    """Fit the complete title above the bottom margin, using at most four lines."""
    words = (title or "").split()
    if not words:
        return [], 4.6, 0
    size = 4.6
    while True:
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}" if current else word
            if pdfmetrics.stringWidth(candidate, "Helvetica", size) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = ""
            # Split unusually long unbroken product codes without losing characters.
            for char in word:
                if current and pdfmetrics.stringWidth(current + char, "Helvetica", size) > width:
                    lines.append(current)
                    current = ""
                current += char
        if current:
            lines.append(current)
        leading = size * 1.15
        if len(lines) <= 4 and top - size * 0.8 - (len(lines) - 1) * leading >= 0.4 * mm:
            return lines, size, leading
        size *= 0.9


def _draw_small_label(c: rl_canvas.Canvas, label: dict[str, Any]) -> None:
    W = 50.0 * mm
    H = 25.0 * mm
    x0 = 0.8 * mm
    x1 = W - 0.8 * mm
    line_w = 0.55
    div_x = 11.2 * mm

    c.setStrokeColor(colors.black)
    c.setFillColor(colors.black)
    c.setLineWidth(line_w)

    # Top: Centered Code 128 barcode encoding ASIN (no embedded barcode text)
    asin = str(label.get("asin") or "").strip().upper()
    msku = str(label.get("merchant_sku") or "").strip()
    mrp_str = _normalize_mrp_int_str(label.get("mrp_str") or label.get("mrp"))
    title = str(label.get("title") or "").strip()

    bar_h = 6.2 * mm
    bar_y = H - 0.7 * mm - bar_h
    bc = code128.Code128(asin or "ASIN", barHeight=bar_h, barWidth=0.28 * mm, humanReadable=False)
    bc_x = (W - bc.width) / 2.0
    if bc.width > (W - 2 * mm):
        # Shrink barWidth slightly for very long strings
        scale = (W - 2 * mm) / bc.width
        bc = code128.Code128(asin or "ASIN", barHeight=bar_h, barWidth=0.28 * mm * scale, humanReadable=False)
        bc_x = (W - bc.width) / 2.0
    bc.drawOn(c, bc_x, bar_y)

    # Row boundaries from top down
    y_asin_bot = 15.0 * mm
    y_mrp_bot = 12.0 * mm
    y_msku_bot = 9.0 * mm

    # Horizontal dividers (no outer border)
    c.line(0, y_asin_bot, W, y_asin_bot)
    c.line(0, y_mrp_bot, W, y_mrp_bot)
    c.line(0, y_msku_bot, W, y_msku_bot)

    # Vertical divider aligned across Row 2 (MRP) and Row 3 (MSKU)
    c.line(div_x, y_msku_bot, div_x, y_asin_bot)

    # Row 1: ASIN (no vertical divider) — bold ASIN on left, <ASIN> centered-right
    c.setFont("Helvetica-Bold", 6.2)
    c.drawString(x0 + 0.4 * mm, y_asin_bot + 1.05 * mm, "ASIN")
    c.setFont("Helvetica", 6.6)
    asin_center_x = div_x + (x1 - div_x) / 2.0
    c.drawCentredString(asin_center_x, y_asin_bot + 1.05 * mm, asin)

    # Row 2: MRP | Rs. <MRP> .00 (incl of all Taxes)
    c.setFont("Helvetica-Bold", 6.2)
    c.drawString(x0 + 0.4 * mm, y_mrp_bot + 1.05 * mm, "MRP")
    tx = div_x + 1.1 * mm
    ty = y_mrp_bot + 1.05 * mm
    mrp_bold = f"Rs. {mrp_str}"
    mrp_reg = " .00 (incl of all Taxes)"
    c.setFont("Helvetica-Bold", 6.2)
    c.drawString(tx, ty, mrp_bold)
    bw = pdfmetrics.stringWidth(mrp_bold, "Helvetica-Bold", 6.2)
    c.setFont("Helvetica", 5.2)
    c.drawString(tx + bw, ty, mrp_reg)

    # Row 3: MSKU | <Merchant SKU>
    c.setFont("Helvetica-Bold", 6.0)
    c.drawString(x0 + 0.4 * mm, y_msku_bot + 1.05 * mm, "MSKU")
    msku_font_sz = 5.6
    max_msku_w = x1 - (div_x + 1.1 * mm)
    while msku_font_sz > 3.5 and pdfmetrics.stringWidth(msku, "Helvetica", msku_font_sz) > max_msku_w:
        msku_font_sz -= 0.2
    c.setFont("Helvetica", msku_font_sz)
    c.drawString(div_x + 1.1 * mm, y_msku_bot + 1.05 * mm, msku)

    # Reserve the remaining label height for the complete wrapped title.
    title_hdr_y = y_msku_bot - 1.2 * mm
    c.setFont("Helvetica-Bold", 5.0)
    c.drawString(x0 + 0.4 * mm, title_hdr_y, "TITLE")
    hdr_w = pdfmetrics.stringWidth("TITLE", "Helvetica-Bold", 5.0)
    c.setLineWidth(0.35)
    c.line(x0 + 0.4 * mm, title_hdr_y - 0.35 * mm, x0 + 0.4 * mm + hdr_w, title_hdr_y - 0.35 * mm)

    avail_w = (x1 - x0) - 0.8 * mm
    title_top = title_hdr_y - 0.9 * mm
    lines, fsize, leading = _fit_small_title(title, avail_w, title_top)
    c.setFont("Helvetica", fsize)
    cur_y = title_top - fsize * 0.8
    for ln in lines:
        c.drawString(x0 + 0.4 * mm, cur_y, ln)
        cur_y -= leading


# ---------------------------------------------------------------------------
# Format B: A5 Landscape (210 x 148 mm top zone, 4 cols x 2 rows = 8/sheet rotated 90 deg CCW)
# ---------------------------------------------------------------------------

def _draw_a5_cell(c: rl_canvas.Canvas, x: float, y: float, w: float, h: float, label: dict[str, Any]) -> None:
    asin = str(label.get("asin") or "").strip().upper()
    msku = str(label.get("merchant_sku") or "").strip()
    mrp_str = _normalize_mrp_int_str(label.get("mrp_str") or label.get("mrp"))
    title = str(label.get("title") or "").strip()

    c.setStrokeColor(colors.black)
    c.setFillColor(colors.black)
    c.setLineWidth(0.9)
    # Solid black outer border rectangle around each label cell
    c.rect(x, y, w, h, stroke=1, fill=0)

    pad_x = 2.6 * mm
    inner_w = w - 2 * pad_x

    # Top: centered Code 128 barcode + bold `ASIN:` + regular ` <ASIN>` centered directly beneath
    bar_h = 11.2 * mm
    bar_y = y + h - 2.0 * mm - bar_h
    bc = code128.Code128(asin or "ASIN", barHeight=bar_h, barWidth=0.45 * mm, humanReadable=False)
    if bc.width > inner_w:
        scale = inner_w / bc.width
        bc = code128.Code128(asin or "ASIN", barHeight=bar_h, barWidth=0.45 * mm * scale, humanReadable=False)
    bc.drawOn(c, x + (w - bc.width) / 2.0, bar_y)

    # ASIN: <ASIN> centered below barcode
    asin_lbl = "ASIN:"
    asin_val = f" {asin}"
    c.setFont("Helvetica-Bold", 8.5)
    lw = pdfmetrics.stringWidth(asin_lbl, "Helvetica-Bold", 8.5)
    c.setFont("Helvetica", 8.5)
    vw = pdfmetrics.stringWidth(asin_val, "Helvetica", 8.5)
    start_x = x + (w - (lw + vw)) / 2.0
    asin_text_y = bar_y - 3.3 * mm
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(start_x, asin_text_y, asin_lbl)
    c.setFont("Helvetica", 8.5)
    c.drawString(start_x + lw, asin_text_y, asin_val)

    # Full-width horizontal dividers (NO vertical dividers)
    y_div1 = asin_text_y - 1.6 * mm
    y_div2 = y_div1 - 7.0 * mm
    y_div3 = y_div2 - 6.8 * mm

    c.setLineWidth(0.7)
    c.line(x, y_div1, x + w, y_div1)
    c.line(x, y_div2, x + w, y_div2)
    c.line(x, y_div3, x + w, y_div3)

    # Row 2: bold `MRP:` + bold `Rs.<MRP>` + regular ` .00 (incl of all Taxes)`
    row2_y = y_div2 + 2.1 * mm
    tx = x + pad_x
    mrp_p1 = "MRP:   "
    mrp_p2 = f"Rs. {mrp_str}"
    mrp_p3 = " .00 (incl of all Taxes)"
    c.setFont("Helvetica-Bold", 9.0)
    c.drawString(tx, row2_y, mrp_p1)
    w1 = pdfmetrics.stringWidth(mrp_p1, "Helvetica-Bold", 9.0)
    c.drawString(tx + w1, row2_y, mrp_p2)
    w2 = pdfmetrics.stringWidth(mrp_p2, "Helvetica-Bold", 9.0)
    c.setFont("Helvetica", 8.0)
    c.drawString(tx + w1 + w2, row2_y, mrp_p3)

    # Row 3: bold `MSKU:` + regular `<Merchant SKU>`
    row3_y = y_div3 + 2.0 * mm
    msku_lbl = "MSKU: "
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(tx, row3_y, msku_lbl)
    mlw = pdfmetrics.stringWidth(msku_lbl, "Helvetica-Bold", 8.5)
    msku_sz = 8.5
    while msku_sz > 5.0 and pdfmetrics.stringWidth(msku, "Helvetica", msku_sz) > (inner_w - mlw):
        msku_sz -= 0.25
    c.setFont("Helvetica", msku_sz)
    c.drawString(tx + mlw, row3_y, msku)

    # Bottom block: wrapped regular product title directly below MSKU line (NO TITLE heading)
    avail_h = (y_div3 - y) - 2.2 * mm
    lines, fsize, leading = _fit_wrapped_text(
        title,
        "Helvetica",
        inner_w,
        max(5.0 * mm, avail_h),
        max_lines=3,
        start_size=7.4,
        min_size=5.0,
        leading_ratio=1.2,
    )
    c.setFont("Helvetica", fsize)
    cur_y = y_div3 - 1.8 * mm - fsize
    for ln in lines:
        if cur_y < y + 1.0 * mm:
            break
        c.drawString(tx, cur_y, ln)
        cur_y -= leading


def generate_mrp_labels_pdf(
    labels: list[dict[str, Any]],
    output_path: str | Path,
    *,
    fmt: str = "small",
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
) -> Path:
    """
    Generate a crisp vector PDF of MRP labels on a FULL A4 Portrait (210 x 297 mm) canvas,
    anchored strictly at the TOP-LEFT corner (matching BarTender exact output):
      - fmt="small": 50.0 x 25.0 mm 1-up label at top-left of A4 Portrait (rest blank).
      - fmt="a5":    4 cols x 2 rows = 8 labels/page rotated 90 deg CCW inside top
                     210 x 148 mm A5 Landscape zone (bottom 149 mm of A4 Portrait blank)
                     so all 8 full-size labels fit cleanly on 210 x 148 mm A5 paper.
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    mode = "a5" if str(fmt or "").strip().lower() in ("a5", "large", "a5_6up", "a5_8up") else "small"

    a4_w = 210.0 * mm
    a4_h = 297.0 * mm
    ox = float(offset_x_mm or 0.0) * mm
    oy = float(offset_y_mm or 0.0) * mm

    if mode == "small":
        small_w = 50.0 * mm
        small_h = 25.0 * mm
        c = rl_canvas.Canvas(str(out), pagesize=(small_w, small_h))
        for item in labels:
            c.saveState()
            c.translate(ox, -oy)
            _draw_small_label(c, item)
            c.restoreState()
            c.showPage()
        c.save()
        return out

    c = rl_canvas.Canvas(str(out), pagesize=(a4_w, a4_h))

    # Format B: Top A5 Landscape zone (210 x 148 mm) on full A4 Portrait (210 x 297 mm).
    # Rotate each 67.5 x 47.75 mm label 90 deg CCW into 4 cols x 2 rows = 8 labels/page:
    #   Width:  5 + 4*47.75 + 3*3 + 5 = 210.0 mm
    #   Height: 5 + 2*67.5  + 1*3 + 5 = 148.0 mm
    cell_w = 67.5 * mm
    cell_h = 47.75 * mm
    margin_x = 5.0 * mm
    margin_y = 5.0 * mm
    col_gap = 3.0 * mm
    row_gap = 3.0 * mm

    per_sheet = 8
    for idx, item in enumerate(labels):
        slot = idx % per_sheet
        col = slot % 4
        row = slot // 4  # 0=top, 1=bottom within top 210x148mm zone
        bx = ox + margin_x + col * (cell_h + col_gap)
        by = a4_h - oy - margin_y - (row + 1) * cell_w - row * row_gap
        c.saveState()
        c.translate(bx + cell_h, by)
        c.rotate(90)
        _draw_a5_cell(c, 0, 0, cell_w, cell_h, item)
        c.restoreState()
        if slot == per_sheet - 1 and idx < len(labels) - 1:
            c.showPage()
    c.save()
    return out


def format_mrp_pdf_filename(qty: int, batch_code: str, *, fmt: str = "small", hhmm: str | None = None) -> str:
    ts = re.sub(r"[^0-9]", "", hhmm or "")[:4] or _now_ist().strftime("%H%M")
    q = max(1, int(qty or 1))
    b = re.sub(r"[^A-Za-z0-9]+", "", str(batch_code or "1")) or "1"
    # Match Labels/Invoices naming: long numeric OMSGuru batch IDs (>=5 digits) have no leading 'B'.
    if re.fullmatch(r"B?(\d{5,})", b, re.I):
        b_tag = re.sub(r"^B", "", b, flags=re.I)
    elif re.fullmatch(r"B\d{1,4}", b, re.I):
        b_tag = f"B{b[1:]}"
    else:
        b_tag = f"B{b}"
    if str(fmt or "").strip().lower() in ("a5", "large", "a5_6up"):
        return f"DF_{ts}_MRPA5_{q}_{b_tag}.pdf"
    return f"DF_{ts}_MRP{q}_{b_tag}.pdf"


def write_df_bartender_csv(
    items: list[dict[str, Any]],
    dest_dir: str | Path,
    batch_code: str,
) -> Path | None:
    """
    Write clean UTF-8 BarTender CSV (`ASIN,SKU,QTY`) aggregated per (ASIN, SKU) for a DF batch.
    Filename: `DF_<batch_id>_BARTENDER_SMALL_MRP.csv` inside `dest_dir`.
    """
    import csv
    from collections import OrderedDict

    agg: OrderedDict[tuple[str, str], int] = OrderedDict()
    for it in items or []:
        asin = str(it.get("asin") or "").strip().upper()
        sku = str(it.get("merchant_sku") or it.get("sku") or "").strip()
        try:
            qty = int(it.get("qty") or 1)
        except Exception:
            qty = 1
        if not asin and not sku:
            continue
        if qty <= 0:
            qty = 1
        key = (asin, sku)
        agg[key] = agg.get(key, 0) + qty

    if not agg:
        return None

    b = re.sub(r"[^A-Za-z0-9_-]+", "", str(batch_code or "1")) or "1"
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"DF_{b}_BARTENDER_SMALL_MRP.csv"
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ASIN", "SKU", "QTY"])
        for (asin, sku), total_qty in agg.items():
            w.writerow([asin, sku, int(total_qty)])
    return out_path


def generate_df_mrp_for_invoice(
    invoice_pdf: str | Path,
    dest_dir: str | Path,
    *,
    channel: str,
    batch_code: str = "",
    fmt: str = "small",
    hhmm: str | None = None,
    master_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    DF-ONLY guard: returns skipped=True immediately for Flex, Flipkart, FirstCry, or any non-DF channel.
    Parses DF invoice `(order_id, asin, qty)`, generates vector PDF for all matched ASINs,
    and returns `{ok, skipped, pdf_path, file_name, matched_count, missing_items, batch_code}`.
    """
    ch_low = str(channel or "").strip().lower()
    if ch_low not in ("df", "amazon df", "direct fulfillment"):
        return {
            "ok": True,
            "skipped": True,
            "reason": f"non_df_channel:{channel}",
            "pdf_path": None,
            "file_name": "",
            "matched_count": 0,
            "missing_items": [],
        }

    inv_items = parse_df_invoice_pdf(invoice_pdf)
    if not inv_items:
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_asin_items_found",
            "pdf_path": None,
            "file_name": "",
            "matched_count": 0,
            "missing_items": [],
        }

    mmap = master_map if master_map is not None else load_mrp_master_map()
    matched, missing = resolve_batch_mrp_items(inv_items, mmap)
    out_path: Path | None = None
    fname = ""
    if matched:
        fname = format_mrp_pdf_filename(len(matched), batch_code or "1", fmt=fmt, hhmm=hhmm)
        out_path = generate_mrp_labels_pdf(matched, Path(dest_dir) / fname, fmt=fmt)

    # BarTender CSV export retired (MRP PDFs fixed); keep opt-in via EMIT_BARTENDER_CSV=1.
    csv_path: Path | None = None
    if os.getenv("EMIT_BARTENDER_CSV", "0").strip().lower() in ("1", "true", "yes"):
        try:
            csv_source = matched if matched else inv_items
            if csv_source:
                csv_rows: list[dict[str, Any]] = []
                if matched:
                    for m in matched:
                        csv_rows.append({"asin": m.get("asin") or "", "merchant_sku": m.get("merchant_sku") or m.get("sku") or "", "qty": 1})
                    for mi in missing:
                        csv_rows.append({"asin": mi.get("asin") or "", "merchant_sku": mi.get("merchant_sku") or mi.get("sku") or "", "qty": int(mi.get("qty") or 1)})
                else:
                    csv_rows = list(inv_items)
                csv_path = write_df_bartender_csv(csv_rows, dest_dir, batch_code or "1")
        except Exception as csv_exc:
            print(f"[mrp_labels] BarTender CSV export skipped ({csv_exc})", flush=True)

    return {
        "ok": True,
        "skipped": False,
        "pdf_path": str(out_path) if out_path else None,
        "file_name": fname,
        "bartender_csv_path": str(csv_path) if csv_path else None,
        "bartender_csv_name": csv_path.name if csv_path else "",
        "matched_count": len(matched),
        "missing_items": missing,
        "batch_code": batch_code,
        "format": "a5" if str(fmt or "").strip().lower() in ("a5", "large", "a5_6up") else "small",
    }


def _validate_alert_date(date_str: str) -> str:
    s = str(date_str or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError(f"Invalid date_str (expected YYYY-MM-DD): {date_str!r}")
    datetime.strptime(s, "%Y-%m-%d")
    return s


def save_missing_mrp_alerts(date_str: str, alerts: list[dict[str, Any]], root_dir: Path | None = None) -> None:
    """Persist open missing-ASIN alerts locally under `_archive/missing_mrp_alerts.json`."""
    safe_date = _validate_alert_date(date_str)
    base = (root_dir or Path(os.getenv("DAILY_PACKING_SLIPS_ROOT", r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS"))).resolve()
    p = (base / safe_date / "_archive" / "missing_mrp_alerts.json").resolve()
    if not p.is_relative_to(base):
        raise ValueError(f"Alert path escapes root: {date_str!r}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(alerts, ensure_ascii=False, indent=2), encoding="utf-8")


def load_missing_mrp_alerts(date_str: str, root_dir: Path | None = None) -> list[dict[str, Any]]:
    safe_date = _validate_alert_date(date_str)
    base = (root_dir or Path(os.getenv("DAILY_PACKING_SLIPS_ROOT", r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS"))).resolve()
    p = (base / safe_date / "_archive" / "missing_mrp_alerts.json").resolve()
    if not p.is_relative_to(base):
        raise ValueError(f"Alert path escapes root: {date_str!r}")
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def clear_missing_mrp_alert(
    date_str: str,
    *,
    asin: str,
    batch_id: str = "",
    order_id: str = "",
    invoice_number: str = "",
    root_dir: Path | None = None,
) -> list[dict[str, Any]]:
    target_asin = str(asin or "").strip().upper()
    target_batch = str(batch_id or "").strip()
    target_oid = str(order_id or "").strip().upper()
    target_inv = str(invoice_number or "").strip().upper()
    existing = load_missing_mrp_alerts(date_str, root_dir=root_dir)
    kept = [
        a
        for a in existing
        if not (
            str(a.get("asin") or "").strip().upper() == target_asin
            and (not target_batch or str(a.get("batch_id") or "").strip() == target_batch)
            and (not target_oid or str(a.get("order_id") or "").strip().upper() == target_oid)
            and (not target_inv or str(a.get("invoice_number") or a.get("awb") or "").strip().upper() == target_inv)
        )
    ]
    save_missing_mrp_alerts(date_str, kept, root_dir=root_dir)
    return kept

"""
drive_docs.py - Unified daily Google Drive storage for packing slips & invoices.

Stores per-batch raw downloads inside:
  <ROOT>\\YYYY-MM-DD\\_batches\\
and automatically merges all unique Shipping Labels and Invoices for the day into:
  <ROOT>\\YYYY-MM-DD\\ALL_ShippingLabels.pdf
  <ROOT>\\YYYY-MM-DD\\ALL_Invoices.pdf
"""

from __future__ import annotations

import io
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

IST = timezone(timedelta(hours=5, minutes=30))
LABELARY_PDF_URL = "https://api.labelary.com/v1/printers/12dpmm/labels/4x6/"
DEFAULT_CANDIDATES = (
    Path(r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
    Path(r"H:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
)


def normalize_channel_folder(channel_name: str) -> str:
    c = (channel_name or "").lower()
    if "flex" in c:
        return "Amazon_Flex"
    if "amazon" in c or "df" in c:
        return "Amazon_DF"
    if "firstcry" in c or "first cry" in c:
        return "FirstCry"
    if "flipkart" in c or "fk" in c:
        return "Flipkart"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (channel_name or "Other").strip()).strip("_")
    return clean or "Other"


def get_daily_slips_root() -> Path:
    env_dir = os.getenv("DAILY_SLIPS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    repo_marker_rel = Path(r"DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\COSTING_AGV\EHOMEKART_SALES_PULSE")
    for drive in ("H:", "G:", "D:", "E:", "F:"):
        my_drive = Path(f"{drive}\\My Drive")
        if (my_drive / "ORDERS" / "DAILY_PACKING_SLIPS").exists() or (my_drive / repo_marker_rel).exists():
            target = my_drive / "ORDERS" / "DAILY_PACKING_SLIPS"
            target.mkdir(parents=True, exist_ok=True)
            return target
    for cand in DEFAULT_CANDIDATES:
        if cand.parent.exists():
            cand.mkdir(parents=True, exist_ok=True)
            return cand
    fallback = Path(__file__).resolve().parent.parent / "Data_and_CSVs" / "DAILY_PACKING_SLIPS"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def make_run_timestamp(dt: datetime | None = None) -> str:
    ts = dt or datetime.now(IST)
    return ts.strftime("%H-%M")


def get_day_root(date_ist: str | None = None, create: bool = True) -> Path:
    day = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    folder = get_daily_slips_root() / day
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def get_channel_dir(
    channel_name: str,
    date_ist: str | None = None,
    run_tag: str | None = None,
    create: bool = True,
) -> Path:
    """Return the daily root (`YYYY-MM-DD/_batches` internally stores raw batch PDFs cleanly without folder sprawl)."""
    day_root = get_day_root(date_ist=date_ist, create=create)
    batches_dir = day_root / "_batches"
    if create:
        batches_dir.mkdir(parents=True, exist_ok=True)
    return day_root if run_tag is None else batches_dir


def save_channel_doc(
    channel_name: str,
    filename: str,
    data: bytes,
    date_ist: str | None = None,
    run_tag: str | None = None,
) -> Path:
    """Save a deduplicated batch document inside `YYYY-MM-DD/_batches/<Channel>__<filename>`."""
    ch_prefix = normalize_channel_folder(channel_name)
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", filename.strip())
    if not safe_name.startswith(f"{ch_prefix}__"):
        safe_name = f"{ch_prefix}__{safe_name}"
    batches_dir = get_day_root(date_ist=date_ist, create=True) / "_batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    dest = batches_dir / safe_name
    dest.write_bytes(data)
    return dest


def _zpl_html_to_pdf_bytes(html_path: Path) -> bytes | None:
    """Extract ZPL label sheet(s) from Amazon DF QZ HTML and render 12dpmm 4x6 PDF."""
    txt = html_path.read_text(encoding="utf-8", errors="ignore")
    # QZ HTML stores JS string array of lines joined cleanly inside `var data = [...]` or raw ^XA...^XZ blocks
    lines = re.findall(r"'([^']*)'", txt)
    zpl_raw = "".join(lines).replace("\\n", "\n") if lines else txt
    blocks = re.findall(r"(\^FX Start of a new label-sheet[\s\S]*?\^XZ(?:\s*\^XA[\s\S]*?\^XZ)?)", zpl_raw)
    if not blocks:
        if "^FO" in zpl_raw and "^XZ" in zpl_raw:
            blocks = [zpl_raw]
        else:
            return None
    merged_zpl = "\n".join(blocks)
    resp = requests.post(
        LABELARY_PDF_URL,
        headers={"Accept": "application/pdf"},
        data=merged_zpl.encode("utf-8"),
        timeout=30,
    )
    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
        return resp.content
    return None


def rebuild_daily_merged_pdfs(date_ist: str | None = None) -> dict[str, Path | int]:
    """
    Merge all unique Shipping Labels into `<DATE>/ALL_ShippingLabels.pdf`
    and all unique Invoices into `<DATE>/ALL_Invoices.pdf`.
    """
    from pypdf import PdfReader, PdfWriter  # type: ignore

    day_root = get_day_root(date_ist=date_ist, create=True)
    batches_dir = day_root / "_batches"
    if not batches_dir.exists():
        return {"label_pages": 0, "invoice_pages": 0}

    lbl_writer = PdfWriter()
    inv_writer = PdfWriter()
    lbl_pages = 0
    inv_pages = 0

    for p in sorted(batches_dir.iterdir()):
        if not p.is_file():
            continue
        nm = p.name.lower()
        if p.suffix.lower() == ".html" and "shippingzpl" in nm:
            pdf_out = p.with_name(p.stem + "_ShippingLabel.pdf")
            if not pdf_out.exists():
                try:
                    converted = _zpl_html_to_pdf_bytes(p)
                    if converted:
                        pdf_out.write_bytes(converted)
                except Exception as exc:
                    print(f"Note: ZPL HTML render failed for {p.name}: {exc}")

    for p in sorted(batches_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() != ".pdf":
            continue
        nm = p.name.lower()
        is_lbl = "shippinglabel" in nm
        is_inv = "_invoices.pdf" in nm or "_invoice.pdf" in nm
        if not (is_lbl or is_inv):
            continue
        try:
            rd = PdfReader(str(p))
            for pg in rd.pages:
                if is_lbl:
                    lbl_writer.add_page(pg)
                    lbl_pages += 1
                else:
                    inv_writer.add_page(pg)
                    inv_pages += 1
        except Exception as exc:
            print(f"Note: skipping unreadable PDF {p.name}: {exc}")

    out: dict[str, Path | int] = {"label_pages": lbl_pages, "invoice_pages": inv_pages}
    if lbl_pages > 0:
        lbl_dest = day_root / "ALL_ShippingLabels.pdf"
        buf = io.BytesIO()
        lbl_writer.write(buf)
        lbl_dest.write_bytes(buf.getvalue())
        out["labels_pdf"] = lbl_dest
    if inv_pages > 0:
        inv_dest = day_root / "ALL_Invoices.pdf"
        buf = io.BytesIO()
        inv_writer.write(buf)
        inv_dest.write_bytes(buf.getvalue())
        out["invoices_pdf"] = inv_dest
    return out

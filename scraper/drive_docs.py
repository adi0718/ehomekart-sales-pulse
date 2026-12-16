"""
drive_docs.py - Unified daily Google Drive storage for packing slips & invoices.

Stores per-batch raw downloads atomically inside:
  <ROOT>\\YYYY-MM-DD\\_batches\\
with a deterministic sidecar index `_index.json`, and merges documents STRICTLY
per platform channel (no cross-channel mixing) into:
  <ROOT>\\YYYY-MM-DD\\Amazon_Flex_ShippingLabels.pdf / Amazon_Flex_Invoices.pdf
  <ROOT>\\YYYY-MM-DD\\Amazon_DF_ShippingLabels.pdf   / Amazon_DF_Invoices.pdf
  <ROOT>\\YYYY-MM-DD\\FirstCry_ShippingLabels.pdf    / FirstCry_Invoices.pdf
  <ROOT>\\YYYY-MM-DD\\Flipkart_ShippingLabels.pdf    / Flipkart_Invoices.pdf
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from profile_lock import ProfileLock

IST = timezone(timedelta(hours=5, minutes=30))
LABELARY_PDF_URL = "https://api.labelary.com/v1/printers/12dpmm/labels/4x6/"
INDEX_FILENAME = "_index.json"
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
    print("WARNING: Google Drive My Drive mount not detected — falling back to local Data_and_CSVs/DAILY_PACKING_SLIPS!")
    fallback = Path(__file__).resolve().parent.parent / "Data_and_CSVs" / "DAILY_PACKING_SLIPS"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def is_cloud_drive_mounted() -> bool:
    root = get_daily_slips_root()
    return "my drive" in str(root).lower() or bool(os.getenv("DAILY_SLIPS_DIR", "").strip())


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


def atomic_write_bytes(dest: Path, data: bytes, retries: int = 5) -> Path:
    """Write via temp file + fsync + os.replace so Google Drive Desktop never syncs half-written PDFs."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            os.replace(tmp, dest)
            return dest
        except PermissionError as exc:
            last_exc = exc
            time.sleep(1.2 * (attempt + 1))
    fallback = dest.with_name(f"{dest.stem}_UPDATED_{make_run_timestamp()}{dest.suffix}")
    os.replace(tmp, fallback)
    raise PermissionError(f"{dest.name} locked by viewer/Drive; saved {fallback.name} ({last_exc})")


def _load_batch_index(batches_dir: Path, date_ist: str) -> dict[str, Any]:
    idx_path = batches_dir / INDEX_FILENAME
    if idx_path.exists():
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return data
        except Exception:
            pass
    return {"version": 1, "date_ist": date_ist, "files": {}}


def record_batch_artifact(
    batches_dir: Path,
    date_ist: str,
    filename: str,
    *,
    channel: str,
    kind: str,
    batch_id: str = "",
    source: str = "omsguru",
    sids: list[str] | None = None,
    page_count: int = 0,
) -> None:
    """Atomically record saved PDF metadata + Shipment IDs in YYYY-MM-DD/_batches/_index.json."""
    idx = _load_batch_index(batches_dir, date_ist)
    idx["files"][filename] = {
        "channel": channel,
        "kind": kind,
        "batch_id": batch_id,
        "source": source,
        "sids": sorted(set(sids or [])),
        "page_count": int(page_count),
        "created_at": datetime.now(IST).isoformat(),
    }
    atomic_write_bytes(batches_dir / INDEX_FILENAME, json.dumps(idx, indent=2).encode("utf-8"))


def save_channel_doc(
    channel_name: str,
    filename: str,
    data: bytes,
    date_ist: str | None = None,
    run_tag: str | None = None,
    *,
    batch_id: str = "",
    source: str = "omsguru",
    sids: list[str] | None = None,
) -> Path:
    """Atomically save a batch document inside `YYYY-MM-DD/_batches/<Channel>__<filename>` and index it."""
    ch_prefix = normalize_channel_folder(channel_name)
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", filename.strip())
    if not safe_name.startswith(f"{ch_prefix}__"):
        safe_name = f"{ch_prefix}__{safe_name}"
    day_str = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    batches_dir = get_day_root(date_ist=day_str, create=True) / "_batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    dest = batches_dir / safe_name
    atomic_write_bytes(dest, data)

    nm = safe_name.lower()
    if safe_name.endswith(".pdf"):
        kind = "label" if ("shippinglabel" in nm or "label" in nm) else ("invoice" if "invoice" in nm else "other")
        pg_cnt = 0
        try:
            from pypdf import PdfReader  # type: ignore

            pg_cnt = len(PdfReader(io.BytesIO(data)).pages)
        except Exception:
            pg_cnt = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data))
        if kind in ("label", "invoice"):
            with ProfileLock("drive_pdf_index", timeout_sec=30.0):
                record_batch_artifact(
                    batches_dir,
                    day_str,
                    safe_name,
                    channel=ch_prefix,
                    kind=kind,
                    batch_id=batch_id,
                    source=source,
                    sids=sids,
                    page_count=pg_cnt,
                )
    return dest


def zpl_blocks_to_pdf_bytes(blocks: list[str], chunk_size: int = 25) -> bytes:
    """Chunk ZPL labels <=25/req with backoff + optional LOCAL_ZPL_URL fallback."""
    from pypdf import PdfReader, PdfWriter  # type: ignore

    endpoints = [u for u in (os.getenv("LOCAL_ZPL_URL", "").strip(), LABELARY_PDF_URL) if u]
    writer = PdfWriter()
    for i in range(0, len(blocks), chunk_size):
        payload = "\n".join(blocks[i : i + chunk_size]).encode("utf-8")
        pdf_chunk: bytes | None = None
        last_err = ""
        for url in endpoints:
            for attempt in range(3):
                try:
                    resp = requests.post(url, headers={"Accept": "application/pdf"}, data=payload, timeout=30)
                    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                        pdf_chunk = resp.content
                        time.sleep(0.45)
                        break
                    last_err = f"{url} HTTP {resp.status_code}"
                    if resp.status_code in (429, 500, 502, 503, 504):
                        wait_s = float(resp.headers.get("Retry-After") or (2 ** (attempt + 1)))
                        time.sleep(min(wait_s, 15.0))
                        continue
                    break
                except Exception as exc:
                    last_err = f"{url} {exc}"
                    time.sleep(2 ** (attempt + 1))
            if pdf_chunk:
                break
        if not pdf_chunk:
            raise RuntimeError(f"ZPL->PDF failed on chunk {i // chunk_size + 1}: {last_err}")
        for pg in PdfReader(io.BytesIO(pdf_chunk)).pages:
            writer.add_page(pg)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _zpl_html_to_pdf_bytes(html_path: Path) -> bytes | None:
    txt = html_path.read_text(encoding="utf-8", errors="ignore")
    lines = re.findall(r"'([^']*)'", txt)
    zpl_raw = "".join(lines).replace("\\n", "\n") if lines else txt
    blocks = re.findall(r"(\^FX Start of a new label-sheet[\s\S]*?\^XZ(?:\s*\^XA[\s\S]*?\^XZ)?)", zpl_raw)
    if not blocks:
        blocks = re.findall(r"(\^XA[\s\S]*?\^XZ)", zpl_raw) or ([zpl_raw] if "^FO" in zpl_raw else [])
    if not blocks:
        return None
    return zpl_blocks_to_pdf_bytes(blocks)


def rebuild_daily_merged_pdfs(date_ist: str | None = None) -> dict[str, Path | int]:
    """
    Merge Shipping Labels and Invoices STRICTLY PER PLATFORM CHANNEL (never mixing channels)
    into `<DATE>/<Channel>_ShippingLabels.pdf` & `<DATE>/<Channel>_Invoices.pdf` using
    `_batches/_index.json` + SHA dedupe so OMSGuru bulk supersedes Seller Flex fallbacks.
    """
    from pypdf import PdfReader, PdfWriter  # type: ignore

    day_str = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    day_root = get_day_root(date_ist=day_str, create=True)
    for mixed_name in ("ALL_ShippingLabels.pdf", "ALL_Invoices.pdf"):
        mixed_path = day_root / mixed_name
        if mixed_path.exists():
            mixed_path.unlink()

    batches_dir = day_root / "_batches"
    if not batches_dir.exists():
        return {"label_pages": 0, "invoice_pages": 0}

    with ProfileLock("drive_pdf_merge", timeout_sec=60.0):
        for p in sorted(batches_dir.iterdir()):
            if p.is_file() and p.suffix.lower() == ".html" and "shippingzpl" in p.name.lower():
                pdf_out = p.with_name(p.stem + "_ShippingLabel.pdf")
                if not pdf_out.exists():
                    try:
                        converted = _zpl_html_to_pdf_bytes(p)
                        if converted:
                            atomic_write_bytes(pdf_out, converted)
                    except Exception as exc:
                        print(f"Note: ZPL HTML render failed for {p.name}: {exc}")

        idx_files = (_load_batch_index(batches_dir, day_str)).get("files") or {}

        # Sort OMSGuru bulk files BEFORE Seller Flex fallback files for clean deduping
        candidates: list[tuple[int, str, str, str, Path, list[str]]] = []
        for p in sorted(batches_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() != ".pdf":
                continue
            nm = p.name.lower()
            is_lbl = "shippinglabel" in nm or "label" in nm
            is_inv = "invoice" in nm  # Covers Invoices.pdf, RetailInvoices.pdf, SellerFlex_*_Invoice.pdf
            if not (is_lbl or is_inv):
                continue
            ch_name = p.name.split("__", 1)[0] if "__" in p.name else normalize_channel_folder(p.name)
            meta = idx_files.get(p.name) or {}
            source = str(meta.get("source") or ("sellerflex_fallback" if "_sellerflex_" in nm else "omsguru"))
            priority = 0 if source == "omsguru" else 1
            sids = [str(s) for s in (meta.get("sids") or []) if s]
            kind = "labels" if is_lbl else "invoices"
            candidates.append((priority, ch_name, kind, source, p, sids))

        candidates.sort(key=lambda x: (x[0], x[1], x[4].name))

        writers: dict[str, dict[str, PdfWriter]] = {}
        counts: dict[str, dict[str, int]] = {}
        seen_sids: set[tuple[str, str, str]] = set()
        seen_hashes: set[tuple[str, str, str]] = set()
        total_lbl = 0
        total_inv = 0

        for _prio, ch_name, kind, source, p, sids in candidates:
            file_bytes = p.read_bytes()
            fhash = hashlib.sha256(file_bytes).hexdigest()[:16]
            if (ch_name, kind, fhash) in seen_hashes:
                continue
            # If this is a Seller Flex fallback file and ALL of its SIDs were already covered by OMSGuru bulk, skip!
            if source == "sellerflex_fallback" and sids and all((ch_name, kind, sid) in seen_sids for sid in sids):
                continue

            writers.setdefault(ch_name, {"labels": PdfWriter(), "invoices": PdfWriter()})
            counts.setdefault(ch_name, {"labels": 0, "invoices": 0})
            try:
                rd = PdfReader(io.BytesIO(file_bytes))
                for pg in rd.pages:
                    writers[ch_name][kind].add_page(pg)
                    counts[ch_name][kind] += 1
                    if kind == "labels":
                        total_lbl += 1
                    else:
                        total_inv += 1
                seen_hashes.add((ch_name, kind, fhash))
                for sid in sids:
                    seen_sids.add((ch_name, kind, sid))
            except Exception as exc:
                print(f"Note: skipping unreadable PDF {p.name}: {exc}")

        out: dict[str, Path | int] = {"label_pages": total_lbl, "invoice_pages": total_inv}
        for ch_name, wrs in writers.items():
            if counts[ch_name]["labels"] > 0:
                dest = day_root / f"{ch_name}_ShippingLabels.pdf"
                buf = io.BytesIO()
                wrs["labels"].write(buf)
                atomic_write_bytes(dest, buf.getvalue())
                out[f"{ch_name}_labels_pdf"] = dest
            if counts[ch_name]["invoices"] > 0:
                dest = day_root / f"{ch_name}_Invoices.pdf"
                buf = io.BytesIO()
                wrs["invoices"].write(buf)
                atomic_write_bytes(dest, buf.getvalue())
                out[f"{ch_name}_invoices_pdf"] = dest
        return out

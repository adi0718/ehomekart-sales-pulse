"""
drive_docs.py - Delta print-packet Google Drive storage for packing slips & invoices.

Folder layout under <DAILY_SLIPS_ROOT>/YYYY-MM-DD/:
  TO_PRINT/                         <- Immutable timestamped delta PDFs (ONLY new orders)
      10-05_Amazon_Flex_14lbl_Labels.pdf
      10-05_Amazon_Flex_14inv_Invoices.pdf
  PRINTED/                          <- Staff drags printed files here
  _archive/
      _emitted.json                 <- Ledger of Shipment/Order IDs already emitted today
      raw_batches/                  <- Raw OMSGuru & Seller Flex files per batch (+ _index.json)
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import requests

IST = timezone(timedelta(hours=5, minutes=30))
LABELARY_PDF_URL = "https://api.labelary.com/v1/printers/12dpmm/labels/4x6/"
EMITTED_LEDGER_NAME = "_emitted.json"
INDEX_FILENAME = "_index.json"
LOCK_FILE_NAME = ".drive_docs.lock"

DEFAULT_CANDIDATES = (
    Path(r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
    Path(r"H:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
)

# Regex extractors for Shipment / Order / Tracking IDs from OMSGuru & Marketplace PDFs
_RE_SF_FILENAME_SID = re.compile(r"_SellerFlex_([A-Za-z0-9]{6,16})_", re.I)
_RE_SHIPMENT_ID = re.compile(r"\b(T(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{7,12})\b")
_RE_AMZ_ORDER_ID = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
_RE_FK_ORDER_ID = re.compile(r"\b(OD\d{15,}|FMPC\d{8,}|FMPP\d{8,})\b", re.I)
_RE_FC_SHIP_ID = re.compile(r"Shipment\s*ID\s*:\s*([A-Za-z0-9_-]{6,})", re.I)
_RE_GENERIC_ORD_ID = re.compile(r"Order\s*(?:No|Number|Id)\s*:\s*([A-Za-z0-9_-]{5,})", re.I)
_RE_FC_ORDER_ID = re.compile(r"\b(FC\d{6,})\b", re.I)


def now_ist() -> datetime:
    return datetime.now(IST)


def _ensure_pypdf() -> None:
    """Install pypdf automatically at runtime if missing on a self-hosted runner."""
    try:
        import pypdf  # noqa: F401
    except ImportError:
        print("[SETUP] Installing missing dependency 'pypdf>=4.0.0'...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "pypdf>=4.0.0"])


def normalize_channel_folder(channel_name: str) -> str:
    c = (channel_name or "").lower()
    if "flex" in c:
        return "Amazon_Flex"
    if "direct fulfillment" in c or "amazon df" in c or "rk world" in c or c in ("df", "amazon_df"):
        return "Amazon_DF"
    if "firstcry" in c or "first cry" in c or c == "fc":
        return "FirstCry"
    if "flipkart" in c or c == "fk":
        return "Flipkart"
    if "amazon" in c:
        return "Amazon_DF"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (channel_name or "Other").strip()).strip("_")
    return clean or "Other"


def get_daily_slips_root_with_status() -> tuple[Path, bool]:
    """Return (root_path, is_cloud_drive). Logs loudly if Google Drive is unmounted."""
    env_dir = os.getenv("DAILY_SLIPS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p, True

    repo_marker_rel = Path(
        r"DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\COSTING_AGV\EHOMEKART_SALES_PULSE"
    )
    for drive in ("H:", "G:", "D:", "E:", "F:"):
        my_drive = Path(f"{drive}\\My Drive")
        if (my_drive / "ORDERS" / "DAILY_PACKING_SLIPS").exists() or (my_drive / repo_marker_rel).exists():
            target = my_drive / "ORDERS" / "DAILY_PACKING_SLIPS"
            target.mkdir(parents=True, exist_ok=True)
            return target, True

    for cand in DEFAULT_CANDIDATES:
        if cand.parent.exists():
            cand.mkdir(parents=True, exist_ok=True)
            return cand, True

    fallback = Path(__file__).resolve().parent.parent / "Data_and_CSVs" / "DAILY_PACKING_SLIPS"
    fallback.mkdir(parents=True, exist_ok=True)
    print(f"[WARN] Google Drive mount not detected! Falling back to local disk: {fallback}")
    return fallback, False


def get_daily_slips_root() -> Path:
    root, _ = get_daily_slips_root_with_status()
    return root


def is_cloud_drive_mounted() -> bool:
    _, mounted = get_daily_slips_root_with_status()
    return mounted


def make_run_timestamp(dt: datetime | None = None) -> str:
    ts = dt or now_ist()
    return ts.strftime("%H-%M")


def get_day_root(date_ist: str | None = None, create: bool = True) -> Path:
    day = date_ist or now_ist().strftime("%Y-%m-%d")
    folder = get_daily_slips_root() / day
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def ensure_day_layout(date_ist: str | None = None, create: bool = True) -> dict[str, Path]:
    """Ensure (or inspect when create=False) TO_PRINT/, PRINTED/, and _archive/raw_batches/ for the IST day."""
    day_root = get_day_root(date_ist=date_ist, create=create)
    to_print = day_root / "TO_PRINT"
    printed = day_root / "PRINTED"
    archive = day_root / "_archive"
    raw_batches = archive / "raw_batches"
    if create:
        for d in (to_print, printed, archive, raw_batches):
            d.mkdir(parents=True, exist_ok=True)
    return {
        "day_root": day_root,
        "to_print": to_print,
        "printed": printed,
        "archive": archive,
        "raw_batches": raw_batches,
        "ledger": archive / EMITTED_LEDGER_NAME,
    }


def get_channel_dir(
    channel_name: str,
    date_ist: str | None = None,
    run_tag: str | None = None,
    create: bool = True,
) -> Path:
    """
    Return TO_PRINT/ for operator-facing display (ntfy / logs) so staff sees the exact print folder.
    Raw downloads always route into _archive/raw_batches/ via save_channel_doc().
    """
    if create:
        return ensure_day_layout(date_ist=date_ist)["to_print"]
    return get_day_root(date_ist=date_ist, create=False) / "TO_PRINT"


@contextmanager
def _day_archive_lock(archive_dir: Path, timeout_sec: float = 90.0) -> Iterator[None]:
    """Cross-process file lock protecting _emitted.json and TO_PRINT packet writes."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    lock_path = archive_dir / LOCK_FILE_NAME
    deadline = time.time() + timeout_sec
    fh = open(lock_path, "a+b")
    locked = False
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.time() >= deadline:
                    raise TimeoutError(f"Timed out after {timeout_sec:.0f}s waiting for {lock_path}")
                time.sleep(0.75)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass


def _unique_dest_path(folder: Path, stem: str, suffix: str) -> Path:
    """Return a non-colliding path inside TO_PRINT/ (never overwrites an unprinted packet)."""
    cand = folder / f"{stem}{suffix}"
    if not cand.exists():
        return cand
    for idx in range(2, 100):
        alt = folder / f"{stem}_v{idx}{suffix}"
        if not alt.exists():
            return alt
    return folder / f"{stem}_{int(time.time())}{suffix}"


def _atomic_write_bytes(dest: Path, data: bytes, retries: int = 5) -> Path:
    """Write via same-directory temp file + fsync + os.replace so Drive Desktop never syncs partial files."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{int(time.time() * 1000) % 100000}.tmp")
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
            time.sleep(1.0 * (attempt + 1))

    alt = _unique_dest_path(dest.parent, dest.stem, dest.suffix)
    try:
        os.replace(tmp, alt)
        print(f"[WARN] {dest.name} locked by another process ({last_exc}); saved as {alt.name}")
        return alt
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def atomic_write_bytes(dest: Path, data: bytes, retries: int = 5) -> Path:
    return _atomic_write_bytes(dest, data, retries=retries)


def _record_raw_index(
    raw_batches_dir: Path,
    date_ist: str,
    filename: str,
    *,
    channel: str,
    kind: str,
    batch_id: str,
    source: str,
    sids: list[str] | None,
    page_count: int,
) -> None:
    idx_path = raw_batches_dir / INDEX_FILENAME
    idx: dict[str, Any] = {"version": 1, "date_ist": date_ist, "files": {}}
    if idx_path.exists():
        try:
            loaded = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
                idx = loaded
        except Exception:
            pass
    idx["files"][filename] = {
        "channel": channel,
        "kind": kind,
        "batch_id": batch_id,
        "source": source,
        "sids": sorted(set(sids or [])),
        "page_count": int(page_count),
        "created_at": now_ist().isoformat(),
    }
    _atomic_write_bytes(idx_path, json.dumps(idx, indent=2).encode("utf-8"))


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
    """Atomically save a raw batch file into YYYY-MM-DD/_archive/raw_batches/<Channel>__<filename>."""
    ch_prefix = normalize_channel_folder(channel_name)
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", filename.strip())
    if not safe_name.startswith(f"{ch_prefix}__"):
        safe_name = f"{ch_prefix}__{safe_name}"
    day_str = date_ist or now_ist().strftime("%Y-%m-%d")
    layout = ensure_day_layout(date_ist=day_str)
    dest = layout["raw_batches"] / safe_name
    written = _atomic_write_bytes(dest, data)

    if safe_name.lower().endswith(".pdf"):
        kind = _classify_doc_kind(written)
        if kind:
            try:
                from pypdf import PdfReader  # type: ignore

                pg_cnt = len(PdfReader(io.BytesIO(data)).pages)
            except Exception:
                pg_cnt = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data))
            try:
                with _day_archive_lock(layout["archive"], timeout_sec=30.0):
                    _record_raw_index(
                        layout["raw_batches"],
                        day_str,
                        written.name,
                        channel=ch_prefix,
                        kind=kind,
                        batch_id=batch_id,
                        source=source,
                        sids=sids,
                        page_count=pg_cnt,
                    )
            except Exception:
                pass
    return written


def zpl_blocks_to_pdf_bytes(blocks: list[str], chunk_size: int = 25) -> bytes:
    """
    Convert ZPL label blocks to a 12dpmm 4x6 PDF with chunking (<=25/req),
    Labelary rate-limit pacing, exponential backoff retries, and optional LOCAL_ZPL_URL.
    """
    _ensure_pypdf()
    from pypdf import PdfReader, PdfWriter  # type: ignore

    clean_blocks = [b.strip() for b in blocks if b and b.strip()]
    if not clean_blocks:
        raise ValueError("No ZPL blocks provided")

    endpoints = [u for u in (os.getenv("LOCAL_ZPL_URL", "").strip(), LABELARY_PDF_URL) if u]
    writer = PdfWriter()

    for start in range(0, len(clean_blocks), chunk_size):
        chunk = clean_blocks[start : start + chunk_size]
        payload = "\n".join(chunk).encode("utf-8")
        pdf_chunk: bytes | None = None
        last_err = ""

        for url in endpoints:
            for attempt in range(3):
                try:
                    resp = requests.post(
                        url,
                        headers={"Accept": "application/pdf"},
                        data=payload,
                        timeout=30,
                    )
                    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                        pdf_chunk = resp.content
                        if "labelary.com" in url:
                            time.sleep(0.45)  # Stay safely under Labelary's 3 req/sec cap
                        break
                    last_err = f"{url} HTTP {resp.status_code}"
                    if resp.status_code in (429, 500, 502, 503, 504):
                        retry_after = resp.headers.get("Retry-After")
                        wait_s = float(retry_after) if retry_after and retry_after.isdigit() else float(2 ** (attempt + 1))
                        time.sleep(min(wait_s, 15.0))
                        continue
                    break
                except Exception as exc:
                    last_err = f"{url} {exc}"
                    time.sleep(float(2 ** (attempt + 1)))
            if pdf_chunk:
                break

        if not pdf_chunk:
            raise RuntimeError(f"ZPL->PDF conversion failed on chunk {start // chunk_size + 1}: {last_err}")

        for pg in PdfReader(io.BytesIO(pdf_chunk)).pages:
            writer.add_page(pg)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _zpl_html_to_pdf_bytes(html_path: Path) -> bytes | None:
    """Extract ZPL label sheet(s) from Amazon DF QZ HTML and render 12dpmm 4x6 PDF."""
    txt = html_path.read_text(encoding="utf-8", errors="ignore")
    lines = re.findall(r"'([^']*)'", txt)
    zpl_raw = "".join(lines).replace("\\n", "\n") if lines else txt
    blocks = re.findall(
        r"(\^FX Start of a new label-sheet[\s\S]*?\^XZ(?:\s*\^XA[\s\S]*?\^XZ)?)",
        zpl_raw,
    )
    if not blocks:
        blocks = re.findall(r"(\^XA[\s\S]*?\^XZ)", zpl_raw)
    if not blocks:
        if "^FO" in zpl_raw and "^XZ" in zpl_raw:
            blocks = [zpl_raw]
        else:
            return None
    return zpl_blocks_to_pdf_bytes(blocks)


def _classify_doc_kind(path: Path) -> str | None:
    """Classify a raw PDF as 'label', 'invoice', or 'packing_slip'."""
    if path.suffix.lower() != ".pdf":
        return None
    nm = path.name.lower()
    if "shippinglabel" in nm or ("label" in nm and "invoice" not in nm):
        return "label"
    # Catches Invoices.pdf, Invoice.pdf, RetailInvoices.pdf (FirstCry), SellerFlex_*_Invoice.pdf
    if "invoice" in nm:
        return "invoice"
    if "packing_slip" in nm or "packingslip" in nm:
        return "packing_slip"
    return None


def _extract_page_identities(page: Any, source_path: Path) -> set[str]:
    """
    Extract all deduplication identity keys for a single PDF page.
    Returning BOTH the filename <SID> (when Seller Flex fallback) AND parsed PDF text keys
    (e.g. `amz:171-...` or `sid:T...`) ensures:
      - If Seller Flex emits an invoice at 10:05 AM (`sid:T...` + `amz:171-...`),
        and OMSGuru bulk Invoices.pdf includes `amz:171-...` at 1:02 PM, OMSGuru skips it!
      - If a Labelary raster page has blank extracted text, filename `sid:<SID>` still catches it!
    """
    keys: set[str] = set()
    m_fn = _RE_SF_FILENAME_SID.search(source_path.name)
    if m_fn:
        keys.add(f"sid:{m_fn.group(1).upper()}")

    try:
        raw_txt = page.extract_text() or ""
    except Exception:
        raw_txt = ""
    norm_txt = re.sub(r"\s+", " ", raw_txt).strip()

    text_ids: set[str] = set()
    if norm_txt:
        m_sid = _RE_SHIPMENT_ID.search(norm_txt)
        if m_sid:
            text_ids.add(f"sid:{m_sid.group(1).upper()}")
        m_amz = _RE_AMZ_ORDER_ID.search(norm_txt)
        if m_amz:
            text_ids.add(f"amz:{m_amz.group(1)}")
        m_fk = _RE_FK_ORDER_ID.search(norm_txt)
        if m_fk:
            text_ids.add(f"fk:{m_fk.group(1).upper()}")
        m_fc_ship = _RE_FC_SHIP_ID.search(norm_txt)
        if m_fc_ship:
            text_ids.add(f"fcship:{m_fc_ship.group(1).upper()}")
        m_gen_ord = _RE_GENERIC_ORD_ID.search(norm_txt)
        if m_gen_ord:
            text_ids.add(f"ord:{m_gen_ord.group(1).upper()}")
        m_fc = _RE_FC_ORDER_ID.search(norm_txt)
        if m_fc:
            text_ids.add(f"fc:{m_fc.group(1).upper()}")

        if text_ids:
            keys.update(text_ids)
        elif not keys:
            keys.add("txt:" + hashlib.sha256(norm_txt.encode("utf-8", errors="ignore")).hexdigest()[:20])
        return keys

    if keys:
        return keys

    # Image-only rasterized PDF page without filename SID -> hash raw content stream
    try:
        contents = page.get_contents()
        raw_bytes = contents.get_data() if contents is not None else b""
    except Exception:
        raw_bytes = b""
    if raw_bytes:
        return {"img:" + hashlib.sha256(raw_bytes).hexdigest()[:20]}
    return {f"file:{source_path.name}"}


def _load_ledger(ledger_path: Path, date_ist: str) -> dict[str, Any]:
    if ledger_path.exists():
        try:
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("emitted"), dict):
                return data
        except Exception as exc:
            print(f"[WARN] Could not read {ledger_path.name}, starting fresh ledger ({exc})")
    return {
        "version": 1,
        "date_ist": date_ist,
        "emitted": {},  # "{Channel}:{kind}" -> list[str] of emitted page identity keys
        "packets": [],
    }


def _save_ledger(ledger_path: Path, ledger: dict[str, Any]) -> None:
    ledger["updated_at"] = now_ist().isoformat()
    _atomic_write_bytes(ledger_path, json.dumps(ledger, indent=2).encode("utf-8"))


def _prepare_raw_pdfs(raw_paths: list[Path]) -> list[Path]:
    """Convert any Amazon DF ShippingZpl.html files to PDF siblings and order OMSGuru before SellerFlex."""
    resolved: list[Path] = []
    for p in raw_paths:
        if not p.exists() or not p.is_file():
            continue
        nm = p.name.lower()
        if p.suffix.lower() == ".html" and "shippingzpl" in nm:
            pdf_out = p.with_name(p.stem + "_ShippingLabel.pdf")
            if not pdf_out.exists():
                try:
                    converted = _zpl_html_to_pdf_bytes(p)
                    if converted:
                        _atomic_write_bytes(pdf_out, converted)
                except Exception as exc:
                    print(f"[WARN] ZPL HTML render failed for {p.name}: {exc}")
            if pdf_out.exists():
                resolved.append(pdf_out)
        elif p.suffix.lower() == ".pdf":
            # Avoid double-processing HTML-derived PDF if HTML is also in raw_paths
            resolved.append(p)

    unique_paths = list(dict.fromkeys(resolved))
    unique_paths.sort(key=lambda x: (1 if "_sellerflex_" in x.name.lower() else 0, x.name.lower()))
    return unique_paths


def emit_delta_print_packet(
    *,
    channel_name: str,
    raw_paths: list[Path],
    date_ist: str | None = None,
    run_tag: str | None = None,
) -> dict[str, Any]:
    """
    Create immutable TO_PRINT/ delta PDFs containing ONLY Shipment/Order IDs not yet emitted today.
    - Preserves all pages of multi-box shipments (BOX 1 of 2, BOX 2 of 2) within the same PDF.
    - Skips any Shipment/Order ID already recorded in _archive/_emitted.json (zero reprints).
    - Writes nothing to TO_PRINT/ if 0 new pages remain.
    """
    _ensure_pypdf()
    from pypdf import PdfReader, PdfWriter  # type: ignore

    day_str = date_ist or now_ist().strftime("%Y-%m-%d")
    ts_tag = run_tag or make_run_timestamp()
    ch_norm = normalize_channel_folder(channel_name)
    layout = ensure_day_layout(date_ist=day_str)

    pdf_files = _prepare_raw_pdfs(raw_paths)
    result: dict[str, Any] = {
        "channel": ch_norm,
        "date_ist": day_str,
        "to_print_dir": layout["to_print"],
        "label_pages": 0,
        "invoice_pages": 0,
        "packing_slip_pages": 0,
        "skipped_duplicate_pages": 0,
        "emitted_files": [],
        "new_ids": [],
    }
    if not pdf_files:
        return result

    with _day_archive_lock(layout["archive"]):
        ledger = _load_ledger(layout["ledger"], day_str)
        emitted_map: dict[str, list[str]] = ledger.setdefault("emitted", {})

        writers: dict[str, PdfWriter] = {
            "label": PdfWriter(),
            "invoice": PdfWriter(),
            "packing_slip": PdfWriter(),
        }
        page_counts: dict[str, int] = {"label": 0, "invoice": 0, "packing_slip": 0}
        newly_added_ids: dict[str, set[str]] = {
            "label": set(),
            "invoice": set(),
            "retail_invoice": set(),
            "packing_slip": set(),
        }

        seen_before_file: dict[str, set[str]] = {
            bucket: set(emitted_map.get(f"{ch_norm}:{bucket}", []))
            for bucket in ("label", "invoice", "retail_invoice", "packing_slip")
        }

        for pdf_path in pdf_files:
            kind = _classify_doc_kind(pdf_path)
            if not kind:
                continue
            bucket = "retail_invoice" if (kind == "invoice" and "retailinvoice" in pdf_path.name.lower()) else kind
            try:
                reader = PdfReader(str(pdf_path))
            except Exception as exc:
                print(f"[WARN] Skipping unreadable PDF {pdf_path.name}: {exc}")
                continue

            file_new_keys: set[str] = set()
            last_inv_key: str | None = None
            for pg in reader.pages:
                if kind == "invoice":
                    _t = re.sub(r"\s+", " ", (pg.extract_text() or "")).strip()
                    _m_ord = _RE_AMZ_ORDER_ID.search(_t)
                    _m_awb = re.search(r"(?:AWB|Tracking\s*(?:ID|No\.?|Number))\s*[:#-]?\s*([A-Z0-9]{8,})", _t, re.I)
                    _m_inv = re.search(r"Invoice\s*(?:Number|No\.?)\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]{3,})", _t, re.I)
                    if _m_ord and _m_awb:
                        last_inv_key = f"ord_awb:{_m_ord.group(1)}_{_m_awb.group(1).upper()}"
                        keys = {last_inv_key}
                    elif _m_ord and _m_inv:
                        last_inv_key = f"ord_inv:{_m_ord.group(1)}_{_m_inv.group(1).upper()}"
                        keys = {last_inv_key}
                    elif _m_inv:
                        last_inv_key = f"invno:{_m_inv.group(1).upper()}"
                        keys = {last_inv_key}
                    elif last_inv_key:
                        keys = {last_inv_key}
                    else:
                        keys = _extract_page_identities(pg, pdf_path)
                else:
                    keys = _extract_page_identities(pg, pdf_path)
                if any(k in seen_before_file[bucket] for k in keys):
                    result["skipped_duplicate_pages"] += 1
                    continue
                writers[kind].add_page(pg)
                page_counts[kind] += 1
                file_new_keys.update(keys)

            # Commit this file's keys AFTER finishing all of its pages (multi-box safe)
            if file_new_keys:
                seen_before_file[bucket].update(file_new_keys)
                newly_added_ids[bucket].update(file_new_keys)

        file_specs = (
            ("label", ("label",), "lbl", "Labels"),
            ("invoice", ("invoice", "retail_invoice"), "inv", "Invoices"),
            ("packing_slip", ("packing_slip",), "pg", "PackingSlips"),
        )
        packet_record_files: list[str] = []

        for kind, buckets, unit_tag, suffix_label in file_specs:
            cnt = page_counts[kind]
            if cnt <= 0:
                continue
            stem = f"{ts_tag}_{ch_norm}_{cnt}{unit_tag}_{suffix_label}"
            dest = _unique_dest_path(layout["to_print"], stem, ".pdf")
            buf = io.BytesIO()
            writers[kind].write(buf)
            written = _atomic_write_bytes(dest, buf.getvalue())
            result["emitted_files"].append(written)
            packet_record_files.append(written.name)

            for bucket in buckets:
                if not newly_added_ids[bucket]:
                    continue
                ledger_key = f"{ch_norm}:{bucket}"
                existing = set(emitted_map.get(ledger_key, []))
                existing.update(newly_added_ids[bucket])
                emitted_map[ledger_key] = sorted(existing)

        result["label_pages"] = page_counts["label"]
        result["invoice_pages"] = page_counts["invoice"]
        result["packing_slip_pages"] = page_counts["packing_slip"]
        all_new = sorted(
            newly_added_ids["label"]
            | newly_added_ids["invoice"]
            | newly_added_ids["retail_invoice"]
            | newly_added_ids["packing_slip"]
        )
        result["new_ids"] = all_new

        if packet_record_files:
            ledger.setdefault("packets", []).append(
                {
                    "emitted_at": now_ist().isoformat(),
                    "channel": ch_norm,
                    "run_tag": ts_tag,
                    "files": packet_record_files,
                    "label_pages": page_counts["label"],
                    "invoice_pages": page_counts["invoice"],
                    "skipped_duplicates": result["skipped_duplicate_pages"],
                }
            )
            _save_ledger(layout["ledger"], ledger)

    return result


def rebuild_daily_merged_pdfs(date_ist: str | None = None, run_tag: str | None = None) -> dict[str, Any]:
    """
    Backward-compatible drop-in entrypoint for manual catch-up.
    Scans _archive/raw_batches/ (and any legacy _batches/) per channel and emits
    delta packets into TO_PRINT/ containing ONLY IDs not yet in _archive/_emitted.json.
    """
    day_str = date_ist or now_ist().strftime("%Y-%m-%d")
    ts_tag = run_tag or make_run_timestamp()
    layout = ensure_day_layout(date_ist=day_str)

    candidate_dirs = [layout["raw_batches"]]
    legacy_batches = layout["day_root"] / "_batches"
    if legacy_batches.exists():
        candidate_dirs.append(legacy_batches)

    by_channel: dict[str, list[Path]] = {}
    for src_dir in candidate_dirs:
        if not src_dir.exists():
            continue
        for p in sorted(src_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".pdf", ".html"):
                continue
            ch_name = p.name.split("__", 1)[0] if "__" in p.name else normalize_channel_folder(p.name)
            by_channel.setdefault(ch_name, []).append(p)

    total_lbl = 0
    total_inv = 0
    emitted_all: list[Path] = []
    out: dict[str, Any] = {"label_pages": 0, "invoice_pages": 0, "emitted_files": []}

    for ch_name, paths in by_channel.items():
        pkt = emit_delta_print_packet(
            channel_name=ch_name,
            raw_paths=paths,
            date_ist=day_str,
            run_tag=ts_tag,
        )
        total_lbl += pkt["label_pages"]
        total_inv += pkt["invoice_pages"]
        emitted_all.extend(pkt["emitted_files"])
        for fpath in pkt["emitted_files"]:
            if "labels" in fpath.name.lower():
                out[f"{ch_name}_labels_pdf"] = fpath
            elif "invoices" in fpath.name.lower():
                out[f"{ch_name}_invoices_pdf"] = fpath

    out["label_pages"] = total_lbl
    out["invoice_pages"] = total_inv
    out["emitted_files"] = emitted_all
    return out

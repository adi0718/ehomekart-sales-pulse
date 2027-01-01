"""
print_queue.py - Local TO_PRINT folder scanner, merger, printer, and Supabase manifest sync.

Provides Option D workflow for eHomeKart Sales Pulse:
  - Every picklist / batch saves as immutable, readable PDFs directly in `TO_PRINT/`:
        FLEX_1435_Labels3_P8596.pdf / FLEX_1435_Invoices3_P8596.pdf
        DF_1320_Labels4_B12.pdf     / DF_1320_Invoices4_B12.pdf
  - Periodically scans `TO_PRINT/` and `PRINTED/` (pure local filesystem, zero Chrome)
    and uploads a lightweight manifest JSON to Supabase Storage (`bot-sessions/print_queue_<date>.json`
    + `print_queue_latest.json`) so the portal detects manual deletes/moves within ~30s.
  - Supports actions: `scan`, `merge`, `mark_printed`, `delete`, `print`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import BUCKET_NAME, _get_supabase_client

IST = timezone(timedelta(hours=5, minutes=30))
DAILY_SLIPS_ROOT = Path(
    os.getenv("DAILY_PACKING_SLIPS_ROOT", r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS")
)
SAFE_PDF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.pdf$", re.I)

_CHANNEL_PREFIX = {
    "flex": "FLEX",
    "amazon flex": "FLEX",
    "df": "DF",
    "amazon df": "DF",
    "direct fulfillment": "DF",
    "fc": "FC",
    "firstcry": "FC",
    "fk": "FK",
    "flipkart": "FK",
}

_LAST_MANIFEST_HASH: dict[str, str] = {}
_LAST_MANIFEST_UPLOAD_TS: dict[str, float] = {}
_SUBPROC_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _now_ist() -> datetime:
    return datetime.now(IST)


def today_ist_str() -> str:
    return _now_ist().strftime("%Y-%m-%d")


def claim_shipment_doc(
    shipment_id: str,
    doc_type: str,
    *,
    source: str,
    batch_id: str = "",
    client: Any = None,
) -> bool:
    """Claim (shipment_id, doc_type) in public.shipment_docs to prevent double-printing."""
    sid = str(shipment_id or "").strip()
    dt = str(doc_type or "").strip().lower()
    if not sid or dt not in ("label", "invoice"):
        return False
    sb = client or _get_supabase_client()
    if sb is None:
        return True
    try:
        sb.table("shipment_docs").insert(
            {
                "shipment_id": sid,
                "doc_type": dt,
                "status": "claimed",
                "source": source,
                "batch_id": batch_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ).execute()
        return True
    except Exception:
        return False


def mark_shipment_doc_saved(
    shipment_id: str,
    doc_type: str,
    *,
    file_name: str,
    awb: str = "",
    client: Any = None,
) -> dict[str, Any]:
    """Mark doc saved in shipment_docs and flag AWB mismatch if a different AWB was already saved."""
    sid = str(shipment_id or "").strip()
    dt = str(doc_type or "").strip().lower()
    new_awb = str(awb or "").strip().upper()
    sb = client or _get_supabase_client()
    if sb is None or not sid or dt not in ("label", "invoice"):
        return {"ok": False, "awb_mismatch": False}
    try:
        existing = (
            sb.table("shipment_docs")
            .select("awb,file_name,status")
            .eq("shipment_id", sid)
            .eq("doc_type", dt)
            .limit(1)
            .execute()
            .data
            or []
        )
        old_awb = str((existing[0] or {}).get("awb") or "").strip().upper() if existing else ""
        if old_awb and new_awb and old_awb != new_awb:
            return {
                "ok": False,
                "awb_mismatch": True,
                "old_awb": old_awb,
                "new_awb": new_awb,
                "message": f"DO NOT SHIP OLD LABEL for {sid}: saved AWB {old_awb} != new AWB {new_awb}",
            }
        sb.table("shipment_docs").upsert(
            {
                "shipment_id": sid,
                "doc_type": dt,
                "status": "saved",
                "file_name": file_name,
                "awb": new_awb or old_awb or None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            on_conflict="shipment_id,doc_type",
        ).execute()
        return {"ok": True, "awb_mismatch": False}
    except Exception as exc:
        print(f"[shipment_docs] mark_saved skipped ({exc})", flush=True)
        return {"ok": False, "awb_mismatch": False}


def has_already_dispatched_artifact(
    date_str: str,
    channel: str,
    batch_or_picklist_id: str,
    *,
    root_dir: Path | None = None,
) -> list[str]:
    """Idempotent dispatch guard (#19): return matching PDF filenames already in TO_PRINT or PRINTED."""
    ch_code = channel_code_from_text(channel)
    short_id = short_batch_code(batch_or_picklist_id, ch_code).lower()
    raw_id = re.sub(r"[^a-z0-9]+", "", str(batch_or_picklist_id or "").lower())
    if not short_id and not raw_id:
        return []
    base_root = root_dir or DAILY_SLIPS_ROOT
    day_dir = base_root / str(date_str)
    hits: list[str] = []
    for sub in ("TO_PRINT", "PRINTED"):
        d = day_dir / sub
        if not d.exists():
            continue
        for p in d.iterdir():
            if not p.is_file() or not SAFE_PDF_RE.match(p.name):
                continue
            try:
                if p.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            low = p.name.lower()
            if not low.startswith(f"{ch_code.lower()}_"):
                continue
            if (short_id and f"_{short_id}" in low) or (len(raw_id) >= 4 and raw_id[-4:] in low):
                hits.append(f"{sub}/{p.name}")
    return sorted(hits)


def _fitz_mod():
    try:
        import pymupdf as fitz  # type: ignore
        return fitz
    except Exception:
        import fitz  # type: ignore
        return fitz


def channel_code_from_text(text: str) -> str:
    low = (text or "").lower()
    if "flex" in low:
        return "FLEX"
    if "firstcry" in low or re.search(r"(^|[_\-\s])fc([_\-\s\d]|$)", low):
        return "FC"
    if "flipkart" in low or re.search(r"(^|[_\-\s])fk([_\-\s\d]|$)", low):
        return "FK"
    if "direct" in low or re.search(r"(^|[_\-\s])df([_\-\s\d]|$)", low):
        return "DF"
    if "merged" in low:
        return "MERGED"
    if "other" in low:
        return "OTHER"
    return "OTHER"


def short_batch_code(batch_name: str, channel_code: str) -> str:
    """Shorten `P1797929256698345` -> `P8345`, `2026-12-22-12` -> `B12`."""
    raw = (batch_name or "").strip()
    if not raw:
        return ""
    m_pl = re.fullmatch(r"P(\d{6,})", raw, re.I)
    if m_pl:
        return f"P{m_pl.group(1)[-4:]}"
    m_dt = re.search(r"\d{4}-\d{2}-\d{2}-(\d+)$", raw)
    if m_dt:
        return f"B{m_dt.group(1)}"
    clean = re.sub(r"[^A-Za-z0-9]+", "", raw)
    return clean[-8:] if len(clean) > 8 else clean


def build_short_to_full_batch_map(date_str: str | None = None, *, lookback_days: int = 5) -> dict[tuple[str, str], str]:
    """Build {(channel_code, SHORT_CODE): full_oms_batch_id} from `_archive/raw_batches/_index.json`."""
    d_base_str = (date_str or today_ist_str()).strip()
    try:
        d_base = datetime.strptime(d_base_str, "%Y-%m-%d").date()
    except ValueError:
        d_base = _now_ist().date()

    mapping: dict[tuple[str, str], str] = {}

    def _register(ch_raw: str, full_id: str) -> None:
        fid = str(full_id or "").strip()
        if not fid:
            return
        ch = channel_code_from_text(ch_raw) if ch_raw else ""
        sc = short_batch_code(fid, ch).upper()
        if not sc:
            return
        if ch:
            mapping.setdefault((ch, sc), fid)
        mapping.setdefault(("", sc), fid)
        m_pl = re.fullmatch(r"P(\d{6,})", fid, re.I)
        if m_pl:
            sc6 = f"P{m_pl.group(1)[-6:]}".upper()
            if ch:
                mapping.setdefault((ch, sc6), fid)
            mapping.setdefault(("", sc6), fid)

    for offset in range(max(0, lookback_days) + 1):
        d_cur = (d_base - timedelta(days=offset)).strftime("%Y-%m-%d")
        raw_dir = DAILY_SLIPS_ROOT / d_cur / "_archive" / "raw_batches"
        if not raw_dir.exists():
            continue
        idx_path = raw_dir / "_index.json"
        if idx_path.is_file():
            try:
                data = json.loads(idx_path.read_text(encoding="utf-8"))
                files_map = data.get("files") if isinstance(data, dict) else {}
                if isinstance(files_map, dict):
                    for info in files_map.values():
                        if isinstance(info, dict):
                            _register(str(info.get("channel") or ""), str(info.get("batch_id") or ""))
            except Exception:
                pass
        try:
            for p in raw_dir.iterdir():
                if not p.is_file() or p.name.startswith("_"):
                    continue
                m = re.match(r"^([^_]+(?:_[^_]+)?)__([A-Za-z0-9-]+?)_(?:Shipping|Invoices|packinglist)", p.name, re.I)
                if m:
                    _register(m.group(1), m.group(2))
        except Exception:
            pass
    return mapping


def resolve_full_batch_ids(
    raw_code: str,
    channel_code: str = "",
    date_str: str | None = None,
    *,
    batch_map: dict[tuple[str, str], str] | None = None,
) -> list[str]:
    """Resolve short or merged batch codes (e.g. `P7511`, `B29-B25-B23`) to exact full OMS batch IDs."""
    s = str(raw_code or "").strip()
    if not s:
        return []
    bmap = batch_map if batch_map is not None else build_short_to_full_batch_map(date_str)
    ch = channel_code_from_text(channel_code) if channel_code else ""
    if ch == "OTHER" and (channel_code or "").strip().upper() not in ("OTHER", ""):
        ch = (channel_code or "").strip().upper()

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d+", s) or re.fullmatch(r"P\d{10,}", s, re.I):
        return [s]

    out: list[str] = []
    for tok in (t.strip() for t in s.split("-") if t.strip()):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d+", tok) or re.fullmatch(r"P\d{10,}", tok, re.I):
            full = tok
        else:
            key_u = tok.upper()
            full = (ch and bmap.get((ch, key_u))) or bmap.get(("", key_u)) or tok
        if full not in out:
            out.append(full)
    return out


def compute_sumatra_timeout(page_count: int) -> int:
    """Dynamic SumatraPDF spool timeout: min(600, max(120, 30 + 18 * page_count)).

    Sized for slow LAN HP LaserJet spooling (observed 9p A5 = 124s -> 192s timeout).
    """
    return min(600, max(120, 30 + 18 * max(0, int(page_count or 0))))


def chunk_pdf_for_spool(
    pdf_path: Path,
    *,
    max_pages: int = 15,
    chunk_size: int = 12,
    out_dir: Path | None = None,
) -> list[Path]:
    """Split large PDFs (> max_pages) into chunk_size-page temp PDFs to prevent HP spooler timeouts."""
    total = _pdf_page_count(pdf_path)
    if total <= max_pages or total <= 0 or chunk_size <= 0:
        return [pdf_path]
    from pypdf import PdfReader, PdfWriter
    import tempfile

    reader = PdfReader(str(pdf_path))
    target_dir = out_dir or Path(tempfile.mkdtemp(prefix="ehk_spool_chunk_"))
    target_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[Path] = []
    for idx, start in enumerate(range(0, len(reader.pages), chunk_size), start=1):
        writer = PdfWriter()
        for p_idx in range(start, min(start + chunk_size, len(reader.pages))):
            writer.add_page(reader.pages[p_idx])
        cpath = target_dir / f"{pdf_path.stem}_part{idx}.pdf"
        with open(cpath, "wb") as fh:
            writer.write(fh)
        chunks.append(cpath)
    return chunks


def _has_active_spool_job(printer_name: str, doc_hint: str = "") -> bool:
    """Return True if Windows Print Spooler (`Get-PrintJob`) still shows an active job on `printer_name`."""
    if os.name != "nt" or not printer_name:
        return False
    safe_pr = str(printer_name).replace("'", "''")
    ps = (
        f"Get-PrintJob -PrinterName '{safe_pr}' -ErrorAction SilentlyContinue "
        "| Select-Object -Property DocumentName,JobStatus | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_SUBPROC_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return False
        raw = json.loads(proc.stdout.strip())
        jobs = [raw] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        hint_low = str(doc_hint or "").lower()
        for j in jobs:
            if not isinstance(j, dict):
                continue
            status_txt = str(j.get("JobStatus") or "").lower()
            doc_txt = str(j.get("DocumentName") or "").lower()
            if hint_low and hint_low in doc_txt:
                return True
            if any(tok in status_txt for tok in ("printing", "spooling", "paused", "sent")):
                return True
        return bool(jobs)
    except Exception:
        return False


def format_clean_packet_name(
    channel_name: str,
    kind: str,
    pages: int,
    batch_name: str,
    hhmm: str | None = None,
    dest_dir: Path | None = None,
) -> str:
    """
    Build immutable readable filename, e.g.:
      FLEX_1435_Labels3_P8596.pdf
      FLEX_1435_Invoices3_P8596.pdf
      DF_1320_Labels4_B12.pdf
    """
    ch = _CHANNEL_PREFIX.get((channel_name or "").strip().lower(), channel_code_from_text(channel_name))
    ts = re.sub(r"[^0-9]", "", hhmm or "")[:4] or _now_ist().strftime("%H%M")
    kind_tok = "Labels" if "label" in (kind or "").lower() else "Invoices"
    code = short_batch_code(batch_name, ch)
    pg = max(0, int(pages or 0))
    parts = [ch, ts, f"{kind_tok}{pg}"]
    if code:
        parts.append(code)
    stem = "_".join(parts)
    candidate = f"{stem}.pdf"
    if dest_dir is not None and (dest_dir / candidate).exists():
        # Fallback to last 6 digits for picklists before numeric suffix
        m_pl = re.fullmatch(r"P(\d{6,})", (batch_name or "").strip(), re.I)
        if m_pl:
            stem6 = "_".join([ch, ts, f"{kind_tok}{pg}", f"P{m_pl.group(1)[-6:]}"])
            if not (dest_dir / f"{stem6}.pdf").exists():
                return f"{stem6}.pdf"
        idx = 2
        while (dest_dir / f"{stem}_{idx}.pdf").exists():
            idx += 1
        return f"{stem}_{idx}.pdf"
    return candidate


def _validate_date_str(date_str: str) -> str:
    s = str(date_str or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError(f"Invalid date_str (expected YYYY-MM-DD): {date_str!r}")
    datetime.strptime(s, "%Y-%m-%d")
    return s


def _get_day_dirs(date_str: str) -> tuple[Path, Path, Path]:
    safe_date = _validate_date_str(date_str)
    day_root = (DAILY_SLIPS_ROOT / safe_date).resolve()
    root_res = DAILY_SLIPS_ROOT.resolve()
    if not day_root.is_relative_to(root_res):
        raise ValueError(f"Date path escapes DAILY_SLIPS_ROOT: {date_str!r}")
    return (
        day_root / "TO_PRINT",
        day_root / "PRINTED",
        day_root / "_archive" / "deleted_from_portal",
    )


_PDF_PAGE_COUNT_CACHE: dict[tuple[str, int, int], int] = {}


def _pdf_page_count(path: Path) -> int:
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
        cached = _PDF_PAGE_COUNT_CACHE.get(key)
        if cached is not None:
            return cached
        fitz = _fitz_mod()
        doc = fitz.open(str(path))
        n = len(doc)
        doc.close()
        if len(_PDF_PAGE_COUNT_CACHE) > 2000:
            _PDF_PAGE_COUNT_CACHE.clear()
        _PDF_PAGE_COUNT_CACHE[key] = n
        return n
    except Exception:
        return 0


def _list_windows_printers() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$pnp = @(Get-PnpDevice -Class Printer,USB -Status OK -ErrorAction SilentlyContinue | ForEach-Object { $_.FriendlyName }); "
                "Get-Printer | Select-Object Name,Default,PrinterStatus,PortName | ForEach-Object { "
                "$n = $_.Name; $port = [string]$_.PortName; $base = ($n -replace '\\s*\\(Copy \\d+\\)\\s*$', '').Trim(); "
                "$isNet = ($port -notmatch '^USB' -and $port -notmatch '^PORTPROMPT|^FILE|^LPT|^COM'); "
                "$conn = $false; "
                "if ($_.PrinterStatus -ne 'Offline' -and $_.PrinterStatus -ne 7) { "
                "if ($isNet) { "
                "$pp = Get-PrinterPort -Name $port -ErrorAction SilentlyContinue; "
                "$hostAddr = if ($pp -and $pp.PrinterHostAddress) { [string]$pp.PrinterHostAddress } else { '' }; "
                "if ($hostAddr) { "
                "$tcp = New-Object System.Net.Sockets.TcpClient; "
                "try { $ar = $tcp.BeginConnect($hostAddr, 9100, $null, $null); $conn = $ar.AsyncWaitHandle.WaitOne(400, $false) -and $tcp.Connected } catch { $conn = $false } finally { $tcp.Close() } "
                "} else { $conn = $true } "
                "} else { "
                "$conn = [bool]($pnp | Where-Object { $_ -like \"*$base*\" -or ($n -match 'Copy 1' -and $_ -like '*USB Group*') } | Select-Object -First 1) "
                "} "
                "}; "
                "[PSCustomObject]@{ Name=$n; Default=$_.Default; PrinterStatus=\"$($_.PrinterStatus)\"; Connected=[bool]$conn } "
                "} | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=_SUBPROC_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        data = json.loads(proc.stdout.strip())
        if isinstance(data, dict):
            data = [data]
        out: list[dict[str, Any]] = []
        for p in data:
            name = str(p.get("Name") or "").strip()
            if not name or name.lower() in ("microsoft print to pdf", "microsoft xps document writer", "fax", "onenote (desktop)"):
                continue
            raw_status = str(p.get("PrinterStatus") or "Normal")
            is_connected = bool(p.get("Connected", True))
            if raw_status.lower() in ("offline", "7"):
                status = "Offline"
                is_connected = False
            elif not is_connected:
                status = "Disconnected"
            else:
                status = "Ready"
            is_label = bool(re.search(r"tsc|zebra|thermal|label|argox|godex|dyno|dymo", name, re.I))
            out.append({
                "name": name,
                "default": bool(p.get("Default")),
                "status": status,
                "connected": is_connected,
                "is_label_printer": is_label,
            })
        out.sort(key=lambda x: (not x["is_label_printer"], x["name"].lower()))
        return out
    except Exception:
        return []


def _parse_pdf_filename(name: str) -> dict[str, Any]:
    """Parse both new (`FLEX_1435_Labels3_P8596.pdf`) and legacy (`14-18_Amazon_Flex_1lbl_Labels_P179...pdf`) names."""
    stem = Path(name).stem
    low = stem.lower()
    is_merged = stem.upper().startswith("MERGED_") or ("-" in stem and bool(re.search(r"P\d{4}-P\d{4}|DF\d+|FK\d+|FC\d+", stem)))
    ch = channel_code_from_text(stem)
    if stem.upper().startswith("MERGED_"):
        rest = stem[7:]
        ch = channel_code_from_text(rest) or "MERGED"

    kind = "labels" if ("label" in low or "lbl" in low) else ("invoices" if ("invoice" in low or "inv" in low) else "other")

    def _norm_df_code(raw: str) -> str:
        c = str(raw or "").strip()
        m_long = re.fullmatch(r"B?(\d{5,})", c, re.I)
        if m_long:
            return m_long.group(1)
        if re.fullmatch(r"\d{1,4}", c):
            return f"B{c}"
        return c

    time_str = ""
    m_mrp = re.match(
        r"^(?:MERGED_)?DF_(\d{4})_(MRPA5|A5_MRP|SMALL_MRP|MRP)_?(\d+)_(?:B?(.+))$",
        stem,
        re.I,
    )
    if m_mrp:
        hhmm = m_mrp.group(1)
        mrp_token = m_mrp.group(2).upper()
        is_a5 = mrp_token in ("MRPA5", "A5_MRP")
        code = m_mrp.group(4) or ""
        normalized_code = _norm_df_code(code) if code else ""
        return {
            "channel": "DF",
            "time": f"{hhmm[:2]}:{hhmm[2:]}",
            "kind": "mrp_a5" if is_a5 else "mrp_small",
            "declared_pages": int(m_mrp.group(3)),
            "code": normalized_code,
            # DF MRP companion files belong to their label/invoice batch, never
            # to a standalone MRP group (which rendered as a ghost --/-- row).
            "group_key": f"DF_{hhmm}_{normalized_code}" if normalized_code else f"DF_{hhmm}",
            "is_merged": is_merged,
        }

    m_doc = re.match(r"^DOC_(\d{4})_Pages(\d+)(?:_(.+))?$", stem, re.I)
    if m_doc:
        hhmm = m_doc.group(1)
        code = m_doc.group(3) or ""
        return {
            "channel": "DOC",
            "time": f"{hhmm[:2]}:{hhmm[2:]}",
            "kind": "other",
            "declared_pages": int(m_doc.group(2)),
            "code": code,
            "group_key": f"DOC_{hhmm}_{code}" if code else f"DOC_{hhmm}",
            "is_merged": False,
        }

    m_new = re.match(r"^(?:MERGED_)?(FLEX|DF|FC|FK|OTHER|MERGED)_(\d{4})_(Labels|Invoices)(\d+)(?:_(.+))?$", stem, re.I)
    if m_new:
        ch = m_new.group(1).upper()
        hhmm = m_new.group(2)
        time_str = f"{hhmm[:2]}:{hhmm[2:]}"
        kind = m_new.group(3).lower()
        code = m_new.group(5) or ""
        if ch == "DF" and code:
            code = _norm_df_code(code)
        return {
            "channel": ch,
            "time": time_str,
            "kind": kind,
            "declared_pages": int(m_new.group(4)),
            "code": code,
            "group_key": f"{ch}_{hhmm}_{code}" if code else f"{ch}_{hhmm}",
            "is_merged": is_merged or "-" in code,
        }

    # Legacy `14-18_Amazon_Flex_8lbl_Labels_P1797925545629602.pdf`
    m_t = re.match(r"^(\d{2})-(\d{2})_", stem)
    if m_t:
        time_str = f"{m_t.group(1)}:{m_t.group(2)}"
    m_p = re.search(r"(P\d{6,}|\d{4}-\d{2}-\d{2}-\d+)", stem)
    code = short_batch_code(m_p.group(1), ch) if m_p else ""
    hhmm_key = time_str.replace(":", "")
    return {
        "channel": ch,
        "time": time_str,
        "kind": kind,
        "declared_pages": 0,
        "code": code,
        "group_key": f"{ch}_{hhmm_key}_{code}" if code else stem,
        "is_merged": is_merged,
    }


def _safe_resolve_pdf(base_dir: Path, filename: str) -> Path | None:
    fn = str(filename or "").strip()
    if not fn or not SAFE_PDF_RE.fullmatch(fn):
        return None
    cand = (base_dir / fn).resolve()
    try:
        cand.relative_to(base_dir.resolve())
    except ValueError:
        return None
    return cand if cand.is_file() else None


def _load_raw_batch_names(date_str: str) -> list[str]:
    """Read known full batch/picklist names from today's and yesterday's raw_batches/_index.json."""
    names: list[str] = []
    seen: set[str] = set()
    try:
        cur_dt = datetime.strptime(date_str, "%Y-%m-%d")
        days = [date_str, (cur_dt - timedelta(days=1)).strftime("%Y-%m-%d")]
    except Exception:
        days = [date_str]
    for day in days:
        idx_path = DAILY_SLIPS_ROOT / day / "_archive" / "raw_batches" / "_index.json"
        if not idx_path.exists():
            continue
        try:
            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            for meta in (idx_data.get("files") or {}).values():
                for key in ("batch_name", "picklist_name", "batch_id"):
                    val = str((meta or {}).get(key) or "").strip()
                    if val and val not in seen:
                        seen.add(val)
                        names.append(val)
        except Exception:
            continue
    return names


def resolve_full_batch_name(code: str, date_str: str, raw_names: list[str] | None = None) -> str:
    """Expand short packet codes (B12 -> 2026-12-29-12, P8022 -> P179...8022) for display."""
    raw = str(code or "").strip()
    if not raw:
        return ""
    known = raw_names or []
    parts = [p.strip() for p in raw.split("-") if p.strip()]
    expanded: list[str] = []
    for tok in parts:
        m_b = re.fullmatch(r"B(\d+)", tok, re.I)
        if m_b:
            num = m_b.group(1)
            hit = next((n for n in known if re.fullmatch(rf"\d{{4}}-\d{{2}}-\d{{2}}-{num}", n)), "")
            expanded.append(hit or f"{date_str}-{num}")
            continue
        m_p = re.fullmatch(r"P(\d{3,6})", tok, re.I)
        if m_p:
            suf = m_p.group(1)
            hit = next((n for n in known if n.upper().startswith("P") and len(n) > len(tok) and n.endswith(suf)), "")
            expanded.append(hit or tok)
            continue
        expanded.append(tok)
    return " · ".join(expanded) if len(expanded) > 1 else (expanded[0] if expanded else raw)


def _extract_pdf_text_and_pages(pdf_path: Path, max_pages: int = 3) -> tuple[str, int]:
    """Read up to `max_pages` of text and total page count using pypdf or PyMuPDF."""
    text_parts: list[str] = []
    pages = 0
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        pages = len(reader.pages)
        for p in reader.pages[:max_pages]:
            try:
                text_parts.append(p.extract_text() or "")
            except Exception:
                pass
        return "\n".join(text_parts), pages
    except Exception:
        pass
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(str(pdf_path))
        try:
            pages = len(doc)
            for i in range(min(max_pages, pages)):
                text_parts.append(doc[i].get_text("text") or "")
        finally:
            doc.close()
        return "\n".join(text_parts), pages
    except Exception:
        return "", 0


def _classify_dropped_pdf(filename: str, text: str) -> tuple[str, str]:
    """Return (channel_code, doc_kind) where channel_code is FLEX/DF/FK/FC/DOC."""
    fn = filename.lower()
    body = (text or "").lower()
    combo = f"{fn}\n{body}"

    is_invoice = any(k in combo for k in ("tax invoice", "bill of supply", "invoice number", "invoice no"))
    is_label = any(k in combo for k in ("awb", "tracking", "ship to", "deliver to", "courier", "waybill", "label"))

    if any(k in combo for k in ("seller flex", "amazon flex", "sellerflex")) or re.search(r"\bflex\b", fn):
        return "FLEX", ("Invoices" if is_invoice and not is_label else "Labels")
    if any(k in combo for k in ("direct fulfillment", "vendor central", "purchase order")) or re.search(r"\bdf\b", fn):
        if "flipkart" not in body and "firstcry" not in body:
            return "DF", ("Invoices" if is_invoice and not is_label else "Labels")
    if any(k in combo for k in ("flipkart", "ekart", "fmpp")) or re.search(r"\bod4\d{12,}", body) or re.search(r"\bfk\b", fn):
        return "FK", ("Invoices" if is_invoice and not is_label else "Labels")
    if any(k in combo for k in ("firstcry", "brainbees")) or re.search(r"\bfc\b", fn):
        return "FC", ("Invoices" if is_invoice and not is_label else "Labels")
    # Order-related fallback only if clearly a shipping label or tax invoice with Amazon markers
    if ("amazon" in body) and (is_invoice or is_label):
        return "DF", ("Invoices" if is_invoice and not is_label else "Labels")
    return "DOC", "Pages"


def ingest_root_date_pdfs(date_str: str | None = None, *, min_age_sec: float = 5.0) -> list[str]:
    """Auto-detect raw PDFs dropped in `YYYY-MM-DD/`, classify, rename, and move into `TO_PRINT/`."""
    import time

    d = (date_str or today_ist_str()).strip()
    tp_dir, _pr_dir, _del_dir = _get_day_dirs(d)
    day_root = tp_dir.parent
    if not day_root.exists():
        return []
    tp_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    now_ts = time.time()
    for p in sorted(day_root.glob("*.pdf"), key=lambda x: x.stat().st_mtime):
        if not p.is_file() or p.name.startswith("."):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if (now_ts - st.st_mtime) < min_age_sec:
            continue
        text, pages = _extract_pdf_text_and_pages(p, max_pages=3)
        if pages <= 0:
            print(f"[print_queue] Skipped unreadable/encrypted PDF: {p.name}", flush=True)
            continue
        ch, kind = _classify_dropped_pdf(p.name, text)
        hhmm = datetime.fromtimestamp(st.st_mtime, tz=IST).strftime("%H%M")
        safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", p.stem).strip("_")[:60] or "Document"
        idx = 1
        while True:
            if ch == "DOC":
                new_name = (
                    f"DOC_{hhmm}_Pages{pages}_{safe_stem}.pdf"
                    if idx == 1
                    else f"DOC_{hhmm}_Pages{pages}_{safe_stem}_{idx}.pdf"
                )
            else:
                new_name = f"{ch}_{hhmm}_{kind}{pages}_MAN{idx}.pdf"
            dest = tp_dir / new_name
            if not dest.exists():
                break
            idx += 1
        try:
            shutil.move(str(p), str(dest))
            moved.append(f"{p.name} -> {new_name}")
            print(f"[print_queue] Auto-ingested {p.name} -> TO_PRINT/{new_name} (ch={ch}, pages={pages})", flush=True)
        except Exception as exc:
            print(f"[print_queue] Failed to move {p.name} -> {new_name}: {exc}", flush=True)
    return moved


def scan_print_queue(date_str: str | None = None, *, include_printers: bool = True) -> dict[str, Any]:
    """Scan `TO_PRINT/` and `PRINTED/` for `date_str` and return a grouped UI manifest."""
    d = (date_str or today_ist_str()).strip()
    tp_dir, pr_dir, del_dir = _get_day_dirs(d)
    try:
        ingest_root_date_pdfs(d)
    except Exception as exc:
        print(f"[print_queue] ingest_root_date_pdfs skipped: {exc}", flush=True)
    try:
        backfill_missing_df_mrp_in_to_print(d)
    except Exception:
        pass

    groups: dict[str, dict[str, Any]] = {}
    if tp_dir.exists():
        for p in sorted(tp_dir.glob("*.pdf"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.name.startswith("."):
                continue
            meta = _parse_pdf_filename(p.name)
            pg = _pdf_page_count(p) or meta["declared_pages"]
            stat = p.stat()
            mtime_ist = datetime.fromtimestamp(stat.st_mtime, tz=IST)
            gkey = meta["group_key"]
            if gkey not in groups:
                groups[gkey] = {
                    "id": gkey,
                    "channel": meta["channel"],
                    "time": meta["time"] or mtime_ist.strftime("%H:%M"),
                    "code": meta["code"],
                    "is_merged": meta["is_merged"],
                    "label_file": "",
                    "label_pages": 0,
                    "invoice_file": "",
                    "invoice_pages": 0,
                    "small_mrp_file": "",
                    "small_mrp_count": 0,
                    "large_mrp_file": "",
                    "large_mrp_count": 0,
                    "extra_files": [],
                    "size_bytes": 0,
                    "modified_at": mtime_ist.isoformat(),
                }
            g = groups[gkey]
            g["size_bytes"] += stat.st_size
            if mtime_ist.isoformat() > g["modified_at"]:
                g["modified_at"] = mtime_ist.isoformat()
            if meta["kind"] == "labels" and not g["label_file"]:
                g["label_file"] = p.name
                g["label_pages"] = pg
            elif meta["kind"] == "invoices" and not g["invoice_file"]:
                g["invoice_file"] = p.name
                g["invoice_pages"] = pg
            elif meta["kind"] == "mrp_small" and not g["small_mrp_file"]:
                g["small_mrp_file"] = p.name
                g["small_mrp_count"] = pg
            elif meta["kind"] == "mrp_a5" and not g["large_mrp_file"]:
                g["large_mrp_file"] = p.name
                # A5 sheets contain up to eight labels. The filename records
                # the label quantity, while pg is the number of PDF sheets.
                g["large_mrp_count"] = meta["declared_pages"] or pg
            else:
                g["extra_files"].append(p.name)

    batch_map = build_short_to_full_batch_map(d)
    for g in groups.values():
        fids = resolve_full_batch_ids(g.get("code") or "", g.get("channel") or "", d, batch_map=batch_map)
        g["full_batch_ids"] = fids
        g["full_batch_id"] = ", ".join(fids)

    items = sorted(groups.values(), key=lambda x: (x["modified_at"], x["id"]), reverse=True)
    printed_count = sum(1 for _ in pr_dir.rglob("*.pdf")) if pr_dir.exists() else 0
    deleted_count = sum(1 for _ in del_dir.glob("*.pdf")) if del_dir.exists() else 0

    total_labels = sum(int(i["label_pages"] or 0) for i in items)
    total_invoices = sum(int(i["invoice_pages"] or 0) for i in items)

    missing_mrp_alerts: list[dict[str, Any]] = []
    try:
        from mrp_labels import load_missing_mrp_alerts

        missing_mrp_alerts = load_missing_mrp_alerts(d)
    except Exception:
        missing_mrp_alerts = []

    printed_batches_map: dict[str, dict[str, Any]] = {}
    if pr_dir.exists():
        for pdf in sorted(pr_dir.glob("*.pdf"), key=lambda x: x.name):
            if not pdf.is_file() or pdf.stat().st_size == 0 or pdf.name.upper().startswith("REPRINT_"):
                continue
            meta = _parse_pdf_filename(pdf.name)
            gkey = f"{meta['channel']}_{meta['time'] or '0000'}_{meta['code'] or pdf.stem}"
            grp = printed_batches_map.setdefault(
                gkey,
                {
                    "id": gkey,
                    "channel": meta["channel"],
                    "time": meta["time"],
                    "code": meta["code"] or pdf.stem,
                    "is_merged": False,
                    "label_file": "",
                    "label_pages": 0,
                    "invoice_file": "",
                    "invoice_pages": 0,
                    "small_mrp_file": "",
                    "small_mrp_count": 0,
                    "large_mrp_file": "",
                    "large_mrp_count": 0,
                    "extra_files": [],
                    "size_bytes": 0,
                    "modified_at": "",
                },
            )
            pgs = _pdf_page_count(pdf)
            k = meta["kind"]
            if k in ("label", "labels"):
                grp["label_file"] = pdf.name
                grp["label_pages"] = pgs
            elif k in ("invoice", "invoices"):
                grp["invoice_file"] = pdf.name
                grp["invoice_pages"] = pgs
            elif k in ("small_mrp", "mrp"):
                grp["small_mrp_file"] = pdf.name
                grp["small_mrp_count"] = pgs
            elif k in ("large_mrp", "mrpa5"):
                grp["large_mrp_file"] = pdf.name
                grp["large_mrp_count"] = pgs
            grp["size_bytes"] += int(pdf.stat().st_size)
            grp["modified_at"] = datetime.fromtimestamp(pdf.stat().st_mtime, tz=IST).isoformat()
    for grp in printed_batches_map.values():
        fids = resolve_full_batch_ids(grp.get("code") or "", grp.get("channel") or "", d, batch_map=batch_map)
        grp["full_batch_ids"] = fids
        grp["full_batch_id"] = ", ".join(fids)
    printed_batches = sorted(printed_batches_map.values(), key=lambda g: g.get("modified_at") or "", reverse=True)
    raw_batch_names = _load_raw_batch_names(d)
    for it in items:
        it["full_batch_name"] = resolve_full_batch_name(str(it.get("code") or ""), d, raw_batch_names)
    for pb in printed_batches:
        pb["full_batch_name"] = resolve_full_batch_name(str(pb.get("code") or ""), d, raw_batch_names)

    payload: dict[str, Any] = {
        "date": d,
        "folder": str(tp_dir),
        "scanned_at": _now_ist().isoformat(),
        "items": items,
        "printed_batches": printed_batches,
        "missing_mrp_alerts": missing_mrp_alerts,
        "summary": {
            "item_count": len(items),
            "label_pages": total_labels,
            "invoice_pages": total_invoices,
            "printed_files": printed_count,
            "deleted_files": deleted_count,
        },
    }
    try:
        from firstcry_b2b_processor import get_b2b_status_summary
        payload["fc_b2b_orders"] = get_b2b_status_summary(limit=6)
    except Exception:
        payload["fc_b2b_orders"] = []
    if include_printers:
        payload["printers"] = _list_windows_printers()
    return payload


def sync_print_queue_manifest(date_str: str | None = None, *, force: bool = False) -> dict[str, Any]:
    """Scan `TO_PRINT/` and upload manifest JSON to Supabase Storage if changed or stale."""
    import time

    d = (date_str or today_ist_str()).strip()
    manifest = scan_print_queue(d, include_printers=True)
    if "printers" not in manifest:
        manifest["printers"] = _list_windows_printers()
    hash_basis = json.dumps(
        {
            "items": manifest["items"],
            "summary": manifest["summary"],
            "printers": manifest.get("printers") or [],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    h = hashlib.sha1(hash_basis.encode("utf-8")).hexdigest()
    now_ts = time.time()
    prev_h = _LAST_MANIFEST_HASH.get(d, "")
    prev_ts = _LAST_MANIFEST_UPLOAD_TS.get(d, 0.0)
    if not force and h == prev_h and (now_ts - prev_ts) < 120.0:
        return {"uploaded": False, "reason": "unchanged", "manifest": manifest}

    # Preserve cached printer list on periodic lightweight scans
    if not manifest.get("printers") and not force:
        manifest["printers"] = _list_windows_printers()

    client = _get_supabase_client()
    if client is None:
        return {"uploaded": False, "reason": "no_supabase_client", "manifest": manifest}

    raw_bytes = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    obj_name = f"print_queue_{d}.json"
    for name in (obj_name, "print_queue_latest.json"):
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            try:
                client.storage.from_(BUCKET_NAME).upload(
                    name,
                    raw_bytes,
                    {"content-type": "application/json", "upsert": "true"},
                )
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt < 3:
                    time.sleep(1.5)
        if last_exc is not None:
            raise last_exc
    _LAST_MANIFEST_HASH[d] = h
    _LAST_MANIFEST_UPLOAD_TS[d] = now_ts
    return {"uploaded": True, "object": obj_name, "manifest": manifest}


def find_duplicate_shipments_in_print_job(
    date_str: str,
    files: list[str],
    *,
    slips_root: Path | None = None,
) -> list[dict[str, Any]]:
    """
    Pre-print content-level duplicate guard (Order ID + AWB) across the PDFs being printed
    AND against today's and yesterday's PRINTED/ archive.
    Returns a list of duplicate hits: [{"key": ..., "kind": "awb"|"order_id", "sources": [...]}].
    """
    fitz = _fitz_mod()
    root = Path(slips_root) if slips_root else DAILY_SLIPS_ROOT
    d = (date_str or today_ist_str()).strip()
    tp_dir = root / d / "TO_PRINT"

    re_amz_oid = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
    re_fk_oid = re.compile(r"\bOD\d{14,22}\b", re.I)
    re_awb_12 = re.compile(r"\b(?:11\d{10}|36\d{10}|37\d{10}|13\d{12}|16\d{10}|FMPP\d+)\b", re.I)

    def _extract_keys(pdf_path: Path) -> list[tuple[str, str, int]]:
        hits: list[tuple[str, str, int]] = []
        try:
            doc = fitz.open(str(pdf_path))
            try:
                for idx, pg in enumerate(doc):
                    flat = " ".join((pg.get_text() or "").split())
                    seen_pg: set[str] = set()
                    for m in re_awb_12.findall(flat):
                        v = m.upper()
                        if v.startswith("1100"):
                            continue
                        if v not in seen_pg:
                            seen_pg.add(v)
                            hits.append(("awb", v, idx + 1))
                    for m in re_amz_oid.findall(flat):
                        if m not in seen_pg:
                            seen_pg.add(m)
                            hits.append(("order_id", m, idx + 1))
                    for m in re_fk_oid.findall(flat):
                        v = m.upper()
                        if v not in seen_pg:
                            seen_pg.add(v)
                            hits.append(("order_id", v, idx + 1))
            finally:
                doc.close()
        except Exception:
            pass
        return hits

    seen: dict[str, tuple[str, list[str]]] = {}
    target_names = set()
    for fn in files or []:
        if "label" not in str(fn).lower():
            continue
        p = tp_dir / Path(str(fn)).name
        if not p.exists():
            continue
        target_names.add(p.name)
        for kind, key, pno in _extract_keys(p):
            entry = seen.setdefault(key, (kind, []))
            entry[1].append(f"{p.name}:p{pno}")

    if not seen:
        return []

    # Cross-check against today's and yesterday's PRINTED/ label PDFs
    try:
        cur_dt = datetime.strptime(d, "%Y-%m-%d")
        check_days = [d, (cur_dt - timedelta(days=1)).strftime("%Y-%m-%d")]
    except Exception:
        check_days = [d]

    for day in check_days:
        pr_dir = root / day / "PRINTED"
        if not pr_dir.exists():
            continue
        for pdf_p in pr_dir.glob("*.pdf"):
            if "label" not in pdf_p.name.lower() or "MERGED_SOURCES" in str(pdf_p):
                continue
            for kind, key, pno in _extract_keys(pdf_p):
                if key in seen:
                    seen[key][1].append(f"PRINTED/{day}/{pdf_p.name}:p{pno}")

    return [
        {"kind": kind, "key": key, "sources": srcs}
        for key, (kind, srcs) in sorted(seen.items())
        if len(srcs) > 1
    ]


def merge_print_items(date_str: str, files: list[str]) -> dict[str, Any]:
    """Merge selected PDFs in `TO_PRINT/` into one Labels PDF and one Invoices PDF."""
    d = (date_str or today_ist_str()).strip()
    tp_dir, pr_dir, _ = _get_day_dirs(d)
    merged_src_dir = pr_dir / "MERGED_SOURCES"
    fitz = _fitz_mod()

    valid: list[Path] = []
    seen: set[str] = set()
    for fn in files:
        p = _safe_resolve_pdf(tp_dir, fn)
        if p is not None and p.name not in seen:
            seen.add(p.name)
            valid.append(p)
    if not valid:
        raise ValueError("No valid PDF files found in TO_PRINT for merge.")

    lbl_files = [p for p in valid if _parse_pdf_filename(p.name)["kind"] == "labels"]
    inv_files = [p for p in valid if _parse_pdf_filename(p.name)["kind"] == "invoices"]
    sml_files = [p for p in valid if _parse_pdf_filename(p.name)["kind"] == "mrp_small"]
    a5_files = [p for p in valid if _parse_pdf_filename(p.name)["kind"] == "mrp_a5"]
    if not lbl_files and not inv_files:
        raise ValueError("Selected files contain neither Labels nor Invoices PDFs.")

    # Auto-include sibling DF MRP PDFs (small + A5) in exact batch order even if caller omitted them.
    order_ref = lbl_files if lbl_files else inv_files
    ordered_df_keys: list[str] = []
    seen_df_keys: set[str] = set()
    for p in order_ref:
        meta = _parse_pdf_filename(p.name)
        if meta["channel"] == "DF" and meta["group_key"] not in seen_df_keys:
            seen_df_keys.add(meta["group_key"])
            ordered_df_keys.append(meta["group_key"])

    if ordered_df_keys and tp_dir.exists():
        by_key_sml: dict[str, list[Path]] = {}
        by_key_a5: dict[str, list[Path]] = {}
        for cand in sorted(tp_dir.glob("*.pdf")):
            cm = _parse_pdf_filename(cand.name)
            if cm["channel"] != "DF" or cm["group_key"] not in seen_df_keys:
                continue
            if cm["kind"] == "mrp_small":
                by_key_sml.setdefault(cm["group_key"], []).append(cand)
            elif cm["kind"] == "mrp_a5":
                by_key_a5.setdefault(cm["group_key"], []).append(cand)
        # Rebuild sml_files / a5_files in the exact order of lbl_files/inv_files
        existing_sml_names = {p.name for p in sml_files}
        existing_a5_names = {p.name for p in a5_files}
        ordered_sml: list[Path] = []
        ordered_a5: list[Path] = []
        for gk in ordered_df_keys:
            for cand in by_key_sml.get(gk, []):
                if cand not in ordered_sml:
                    ordered_sml.append(cand)
            for cand in by_key_a5.get(gk, []):
                if cand not in ordered_a5:
                    ordered_a5.append(cand)
        # Keep any explicitly passed MRP files that didn't match a label group_key at the end
        for p in sml_files:
            if p not in ordered_sml and p.name in existing_sml_names:
                ordered_sml.append(p)
        for p in a5_files:
            if p not in ordered_a5 and p.name in existing_a5_names:
                ordered_a5.append(p)
        sml_files = ordered_sml
        a5_files = ordered_a5

    channels = sorted({_parse_pdf_filename(p.name)["channel"] for p in valid})
    codes: list[str] = []
    seen_codes: set[str] = set()
    for p in lbl_files or inv_files:
        c = _parse_pdf_filename(p.name)["code"]
        if c and c not in seen_codes:
            seen_codes.add(c)
            codes.append(c)

    if len(channels) == 1:
        ch_tag = channels[0]
    elif set(channels) <= {"DF", "FC", "FK"}:
        ch_tag = "OTHER"
    else:
        ch_tag = "MERGED"
    hhmm = _now_ist().strftime("%H%M")
    # Keep filename compact (max 4 short codes, then "pN" — SAFE_PDF_RE rejects "+")
    code_tag = "-".join(codes[:4]) + (f"p{len(codes)-4}" if len(codes) > 4 else "")

    def _merge_list(
        srcs: list[Path],
        kind_tok: str,
        page_override: int | None = None,
        *,
        include_merged_prefix: bool = True,
    ) -> tuple[str | None, int]:
        if not srcs:
            return None, 0
        out_doc = fitz.open()
        try:
            for sp in srcs:
                sub = fitz.open(str(sp))
                out_doc.insert_pdf(sub)
                sub.close()
            pg = len(out_doc)
            if pg <= 0:
                return None, 0
            name_n = page_override if (page_override and page_override > 0) else pg
            parts = (["MERGED"] if include_merged_prefix else []) + [ch_tag, hhmm, f"{kind_tok}{name_n}"]
            if code_tag:
                parts.append(code_tag)
            out_name = "_".join(parts) + ".pdf"
            out_path = tp_dir / out_name
            idx = 2
            while out_path.exists():
                out_name = "_".join(parts) + f"_{idx}.pdf"
                out_path = tp_dir / out_name
                idx += 1
            tmp_p = tp_dir / f".{out_name}.tmp.pdf"
            out_doc.save(str(tmp_p), garbage=3, deflate=True)
            out_doc.close()
            os.replace(str(tmp_p), str(out_path))
            return out_name, pg
        finally:
            try:
                out_doc.close()
            except Exception:
                pass

    lbl_out, lbl_pg = _merge_list(lbl_files, "Labels")
    inv_out, inv_pg = _merge_list(inv_files, "Invoices", page_override=lbl_pg or None)
    sml_total = sum(int(_parse_pdf_filename(p.name).get("declared_pages") or 0) for p in sml_files)
    a5_total = sum(int(_parse_pdf_filename(p.name).get("declared_pages") or 0) for p in a5_files)
    sml_out, sml_pg = _merge_list(sml_files, "MRP", page_override=sml_total or None, include_merged_prefix=False)
    a5_out, a5_pg = _merge_list(a5_files, "MRPA5_", page_override=a5_total or None, include_merged_prefix=False)

    merged_src_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for sp in lbl_files + inv_files + sml_files + a5_files:
        dest = merged_src_dir / sp.name
        if dest.exists():
            dest = merged_src_dir / f"{sp.stem}_{hhmm}{sp.suffix}"
        shutil.move(str(sp), str(dest))
        moved.append(sp.name)

    sync_print_queue_manifest(d, force=True)
    return {
        "action": "merge",
        "date": d,
        "labels_file": lbl_out,
        "labels_pages": lbl_pg,
        "invoices_file": inv_out,
        "invoices_pages": inv_pg,
        "small_mrp_file": sml_out,
        "small_mrp_count": sml_total or sml_pg,
        "large_mrp_file": a5_out,
        "large_mrp_count": a5_total or a5_pg,
        "moved_sources": moved,
    }


def mark_printed_items(date_str: str, files: list[str]) -> dict[str, Any]:
    """Move selected PDFs from `TO_PRINT/` -> `PRINTED/`."""
    d = (date_str or today_ist_str()).strip()
    tp_dir, pr_dir, _ = _get_day_dirs(d)
    pr_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    hhmm = _now_ist().strftime("%H%M")
    for fn in files:
        sp = _safe_resolve_pdf(tp_dir, fn)
        if sp is None:
            continue
        dest = pr_dir / sp.name
        if dest.exists():
            dest = pr_dir / f"{sp.stem}_{hhmm}{sp.suffix}"
        shutil.move(str(sp), str(dest))
        moved.append(sp.name)
    sync_print_queue_manifest(d, force=True)
    return {"action": "mark_printed", "date": d, "moved": moved}


def delete_print_items(date_str: str, files: list[str]) -> dict[str, Any]:
    """Soft-delete selected PDFs from `TO_PRINT/` -> `_archive/deleted_from_portal/`."""
    d = (date_str or today_ist_str()).strip()
    tp_dir, _, del_dir = _get_day_dirs(d)
    del_dir.mkdir(parents=True, exist_ok=True)
    deleted: list[str] = []
    hhmm = _now_ist().strftime("%H%M")
    for fn in files:
        sp = _safe_resolve_pdf(tp_dir, fn)
        if sp is None:
            continue
        dest = del_dir / sp.name
        if dest.exists():
            dest = del_dir / f"{sp.stem}_{hhmm}{sp.suffix}"
        shutil.move(str(sp), str(dest))
        deleted.append(sp.name)
    sync_print_queue_manifest(d, force=True)
    return {"action": "delete", "date": d, "deleted": deleted}


def _find_sumatra_pdf() -> Path | None:
    """Return SumatraPDF path if installed (supports full CLI scaling/copies/duplex/paper)."""
    candidates = [
        Path(r"C:\Program Files\SumatraPDF\SumatraPDF.exe"),
        Path(r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "SumatraPDF" / "SumatraPDF.exe",
    ]
    for c in candidates:
        if c and c.is_file():
            return c
    which = shutil.which("SumatraPDF")
    return Path(which) if which else None


def _build_sumatra_settings(opts: dict[str, Any] | None) -> str:
    """Build SumatraPDF `-print-settings` string from UI advanced printer options."""
    if not isinstance(opts, dict):
        return "fit"
    tokens: list[str] = []
    try:
        copies = max(1, min(20, int(opts.get("copies") or 1)))
    except Exception:
        copies = 1
    if copies > 1:
        tokens.append(f"{copies}x")

    scaling = str(opts.get("scaling") or "fit").strip().lower()
    if scaling in ("fit", "shrink", "noscale"):
        tokens.append(scaling)
    else:
        tokens.append("fit")

    orient = str(opts.get("orientation") or "auto").strip().lower()
    if orient in ("portrait", "landscape"):
        tokens.append(orient)

    duplex = str(opts.get("duplex") or "").strip().lower()
    if duplex in ("simplex", "duplexlong", "duplexshort"):
        tokens.append(duplex)

    paper = str(opts.get("paper") or "").strip()
    if paper and paper.lower() != "auto" and re.match(r"^[A-Za-z0-9x.-]{1,16}$", paper):
        tokens.append(f"paper={paper}")

    return ",".join(tokens) or "fit"


def open_printer_preferences(printer_name: str) -> dict[str, Any]:
    """Open native Windows Printing Preferences dialog on office-pc for the chosen printer."""
    if os.name != "nt":
        raise RuntimeError("Windows printer preferences are only available on office-pc.")
    printers = _list_windows_printers()
    valid_names = {p["name"] for p in printers}
    chosen = (printer_name or "").strip()
    if not chosen or chosen not in valid_names:
        raise ValueError(f"Unknown printer: {chosen!r}")
    subprocess.Popen(
        ["rundll32", "printui.dll,PrintUIEntry", "/e", "/n", chosen],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_SUBPROC_NO_WINDOW,
    )
    return {"action": "printer_prefs", "printer": chosen, "opened": True}


DEFAULT_LABEL_PRINTER = "TSC DA310"
DEFAULT_INVOICE_PRINTER = "HP LaserJet Pro MFP M126 plus series"
DEFAULT_DF_SMALL_LABEL_PRINTER = "TSC DA310 (Copy 1)"
DEFAULT_DF_LARGE_LABEL_PRINTER = "HP LaserJet Pro MFP M126 plus series"
DEFAULT_DF_SMALL_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "auto",
    "scaling": "noscale",
    "orientation": "portrait",
    "duplex": "simplex",
    "copies": 1,
    "layout": "1-up",
    "offset_x_mm": 0,
    "offset_y_mm": 0,
}
DEFAULT_DF_LARGE_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "A4",
    "scaling": "noscale",
    "orientation": "portrait",
    "duplex": "simplex",
    "copies": 1,
    "layout": "4x2",
    "offset_x_mm": 0,
    "offset_y_mm": 0,
}
DEFAULT_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "4x6",
    "scaling": "fit",
    "orientation": "auto",
    "duplex": "simplex",
    "copies": 1,
}
DEFAULT_INVOICE_SETTINGS: dict[str, Any] = {
    "paper": "A5",
    "scaling": "fit",
    "orientation": "portrait",
    "duplex": "simplex",
    "copies": 1,
}
PRINT_CONFIG_OBJECT = "print_queue_config.json"


def load_print_config() -> dict[str, Any]:
    """Load shared Auto-Print config from Supabase Storage (fails closed to auto_print_enabled=False)."""
    cfg: dict[str, Any] = {
        "auto_print_enabled": False,
        "daytime_only": True,
        "quiet_start_hour": 9,
        "quiet_end_hour": 19,
        "auto_move_printed": True,
        "label_printer": DEFAULT_LABEL_PRINTER,
        "invoice_printer": DEFAULT_INVOICE_PRINTER,
        "df_small_label_printer": DEFAULT_DF_SMALL_LABEL_PRINTER,
        "mrp_printer": DEFAULT_DF_SMALL_LABEL_PRINTER,
        "df_large_label_printer": DEFAULT_DF_LARGE_LABEL_PRINTER,
        "df_mrp_mode": "small",
        "mrp_format": "small",
        "label_settings": dict(DEFAULT_LABEL_SETTINGS),
        "invoice_settings": dict(DEFAULT_INVOICE_SETTINGS),
        "df_small_label_settings": dict(DEFAULT_DF_SMALL_LABEL_SETTINGS),
        "df_large_label_settings": dict(DEFAULT_DF_LARGE_LABEL_SETTINGS),
    }
    try:
        client = _get_supabase_client()
        if client is None:
            return cfg
        raw = client.storage.from_(BUCKET_NAME).download(PRINT_CONFIG_OBJECT)
        if not raw:
            return cfg
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            return cfg
        cfg["auto_print_enabled"] = bool(parsed.get("auto_print_enabled", False))
        cfg["daytime_only"] = parsed.get("daytime_only", True) is not False
        cfg["quiet_start_hour"] = max(0, min(23, int(parsed.get("quiet_start_hour", 9))))
        cfg["quiet_end_hour"] = max(1, min(24, int(parsed.get("quiet_end_hour", 19))))
        cfg["auto_move_printed"] = parsed.get("auto_move_printed", True) is not False
        if isinstance(parsed.get("label_printer"), str) and parsed["label_printer"].strip():
            cfg["label_printer"] = parsed["label_printer"].strip()[:120]
        if isinstance(parsed.get("invoice_printer"), str) and parsed["invoice_printer"].strip():
            cfg["invoice_printer"] = parsed["invoice_printer"].strip()[:120]
        sm_raw = str(parsed.get("df_small_label_printer") or parsed.get("mrp_printer") or "").strip()[:120]
        if sm_raw and "copy 2" not in sm_raw.lower():
            cfg["df_small_label_printer"] = sm_raw
            cfg["mrp_printer"] = sm_raw
        lg_raw = str(parsed.get("df_large_label_printer") or "").strip()[:120]
        if lg_raw:
            cfg["df_large_label_printer"] = lg_raw
        raw_mode = str(parsed.get("df_mrp_mode") or parsed.get("mrp_format") or "").strip().lower()
        if raw_mode == "a5":
            raw_mode = "large"
        if raw_mode in ("small", "large", "both"):
            cfg["df_mrp_mode"] = raw_mode
        raw_fmt = str(parsed.get("mrp_format") or "").strip().lower()
        if raw_fmt in ("a5", "large"):
            cfg["mrp_format"] = "a5"
        elif raw_fmt == "small":
            cfg["mrp_format"] = "small"
        elif cfg.get("df_mrp_mode") == "large":
            cfg["mrp_format"] = "a5"
        if isinstance(parsed.get("label_settings"), dict):
            cfg["label_settings"] = {**DEFAULT_LABEL_SETTINGS, **parsed["label_settings"]}
        if isinstance(parsed.get("invoice_settings"), dict):
            cfg["invoice_settings"] = {**DEFAULT_INVOICE_SETTINGS, **parsed["invoice_settings"]}
        if isinstance(parsed.get("df_small_label_settings"), dict):
            cfg["df_small_label_settings"] = {**DEFAULT_DF_SMALL_LABEL_SETTINGS, **parsed["df_small_label_settings"]}
        if isinstance(parsed.get("df_large_label_settings"), dict):
            cfg["df_large_label_settings"] = {**DEFAULT_DF_LARGE_LABEL_SETTINGS, **parsed["df_large_label_settings"]}
    except Exception:
        # Fail closed (keep auto_print_enabled=False on missing/unreachable config)
        cfg["auto_print_enabled"] = False
    return cfg


def maybe_auto_print_after_process(
    date_str: str,
    emitted_files: list[str] | None = None,
) -> dict[str, Any]:
    """
    Auto-print newly emitted PDFs when `auto_print_enabled` is True in `print_queue_config.json`.
    Respects `daytime_only` (default 09:00-19:00 IST) and only touches explicit `emitted_files`
    present in `<date_str>/TO_PRINT/`.
    """
    d = (date_str or today_ist_str()).strip()
    names = [str(x).strip() for x in (emitted_files or []) if str(x).strip()]
    if not names:
        return {"auto_printed": False, "reason": "no_emitted_files", "date": d}
    cfg = load_print_config()
    if not cfg.get("auto_print_enabled"):
        return {"auto_printed": False, "reason": "disabled", "date": d}
    if cfg.get("daytime_only"):
        hr = _now_ist().hour
        st_hr = int(cfg.get("quiet_start_hour", 9))
        en_hr = int(cfg.get("quiet_end_hour", 19))
        if not (st_hr <= hr < en_hr):
            return {"auto_printed": False, "reason": f"outside_window_{st_hr}_{en_hr}", "date": d}
    tp_dir, _, _ = _get_day_dirs(d)
    existing = [fn for fn in names if _safe_resolve_pdf(tp_dir, fn) is not None]
    if not existing:
        return {"auto_printed": False, "reason": "files_not_in_to_print", "date": d}

    # Auto-generate DF-only MRP labels for any DF invoice PDFs in this batch
    mrp_generated: list[str] = []
    mrp_missing_total = 0
    mrp_fmt = str(cfg.get("mrp_format") or "small").strip().lower()
    for fn in list(existing):
        meta = _parse_pdf_filename(fn)
        if meta.get("channel") == "DF" and meta.get("kind") == "invoices":
            inv_path = _safe_resolve_pdf(tp_dir, fn)
            if inv_path is None:
                continue
            try:
                from mrp_labels import (
                    generate_df_mrp_for_invoice,
                    load_missing_mrp_alerts,
                    save_missing_mrp_alerts,
                )

                bcode = str(meta.get("code") or "1").lstrip("Bb") or "1"
                gen = generate_df_mrp_for_invoice(inv_path, tp_dir, channel="DF", batch_code=bcode, fmt=mrp_fmt)
                if gen.get("file_name") and _safe_resolve_pdf(tp_dir, gen["file_name"]) is not None:
                    mrp_generated.append(gen["file_name"])
                    # Pause auto-printing of small_mrp until TSC DA310 (Copy 1) paper size is set to 50x25mm
                    # (A5 MRP, shipping labels, invoices, and the BarTender CSV remain active).
                    auto_print_small = os.getenv("AUTO_PRINT_SMALL_MRP", "0").strip().lower() in ("1", "true", "yes")
                    gen_meta = _parse_pdf_filename(gen["file_name"])
                    if gen_meta.get("kind") == "mrp_small" and not auto_print_small:
                        print(
                            f"[print_queue] Paused auto-print for small MRP {gen['file_name']} "
                            f"(use BarTender CSV {gen.get('bartender_csv_name') or 'DF_*_BARTENDER_SMALL_MRP.csv'}).",
                            flush=True,
                        )
                    else:
                        existing.append(gen["file_name"])
                if gen.get("missing_items"):
                    alerts = load_missing_mrp_alerts(d)
                    seen = {(str(a.get("batch_id") or ""), str(a.get("asin") or "").upper()) for a in alerts}
                    for mi in gen["missing_items"]:
                        key = (bcode, str(mi.get("asin") or "").upper())
                        if key not in seen:
                            alerts.append({**mi, "batch_id": bcode, "mrp_format": mrp_fmt, "detected_at": _now_ist().isoformat()})
                            seen.add(key)
                            mrp_missing_total += 1
                    save_missing_mrp_alerts(d, alerts)
            except Exception as exc:
                print(f"[print_queue] DF MRP auto-gen skipped for {fn}: {exc}", flush=True)

    res = print_items_on_pc(
        d,
        existing,
        label_printer=str(cfg.get("label_printer") or DEFAULT_LABEL_PRINTER),
        invoice_printer=str(cfg.get("invoice_printer") or DEFAULT_INVOICE_PRINTER),
        mrp_printer=str(cfg.get("df_small_label_printer") or cfg.get("mrp_printer") or DEFAULT_DF_SMALL_LABEL_PRINTER),
        df_small_label_printer=str(cfg.get("df_small_label_printer") or cfg.get("mrp_printer") or DEFAULT_DF_SMALL_LABEL_PRINTER),
        df_large_label_printer=str(cfg.get("df_large_label_printer") or DEFAULT_DF_LARGE_LABEL_PRINTER),
        label_settings=cfg.get("label_settings") if isinstance(cfg.get("label_settings"), dict) else None,
        invoice_settings=cfg.get("invoice_settings") if isinstance(cfg.get("invoice_settings"), dict) else None,
        df_small_label_settings=cfg.get("df_small_label_settings") if isinstance(cfg.get("df_small_label_settings"), dict) else None,
        df_large_label_settings=cfg.get("df_large_label_settings") if isinstance(cfg.get("df_large_label_settings"), dict) else None,
        auto_move_printed=cfg.get("auto_move_printed", True) is not False,
    )
    return {"auto_printed": True, "mrp_generated": mrp_generated, "mrp_missing_count": mrp_missing_total, **res}


def print_items_on_pc(
    date_str: str,
    files: list[str],
    printer_name: str = "",
    *,
    label_printer: str = "",
    invoice_printer: str = "",
    mrp_printer: str = "",
    df_small_label_printer: str = "",
    df_large_label_printer: str = "",
    label_settings: dict[str, Any] | None = None,
    invoice_settings: dict[str, Any] | None = None,
    df_small_label_settings: dict[str, Any] | None = None,
    df_large_label_settings: dict[str, Any] | None = None,
    auto_move_printed: bool = True,
    allow_duplicates: bool = False,
    source_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Send selected PDFs to their dedicated Windows printers (Labels -> label_printer,
    Invoices & A5 MRP sheets -> invoice_printer, Small 50x25mm MRP labels -> mrp_printer).
    Uses SumatraPDF when installed (applies advanced CLI settings & waits cleanly);
    otherwise falls back to Adobe Acrobat `/N /T`.
    When `auto_move_printed` is True, moves successfully spooled PDFs to `PRINTED/`.
    """
    import time

    if os.name != "nt":
        raise RuntimeError("Direct printing is only supported on Windows office-pc.")
    d = (date_str or today_ist_str()).strip()
    tp_dir, pr_dir, _ = _get_day_dirs(d)
    src_dir = source_dir if source_dir is not None else tp_dir
    if not allow_duplicates:
        try:
            dups = find_duplicate_shipments_in_print_job(d, files)
            if dups:
                summary = "; ".join(
                    f"{item['kind'].upper()} {item['key']} ({', '.join(item['sources'][:3])})"
                    for item in dups[:5]
                )
                print(f"[DUP_GUARD] Blocked duplicate print on {d}: {summary}", flush=True)
                raise RuntimeError(f"Duplicate shipment detected — blocked print: {summary}")
        except RuntimeError:
            raise
        except Exception as dup_exc:
            print(f"[DUP_GUARD] Warning: duplicate scan skipped ({dup_exc})", flush=True)
    printers = _list_windows_printers()
    valid_names = {p["name"] for p in printers}
    default_printer = next((p["name"] for p in printers if p.get("default")), "")
    fallback = (printer_name or "").strip() or default_printer
    eff_label_printer = (label_printer or "").strip() or (
        DEFAULT_LABEL_PRINTER if DEFAULT_LABEL_PRINTER in valid_names else fallback
    )
    eff_invoice_printer = (invoice_printer or "").strip() or (
        DEFAULT_INVOICE_PRINTER if DEFAULT_INVOICE_PRINTER in valid_names else fallback
    )
    req_mrp_printer = (df_small_label_printer or mrp_printer or "").strip()
    if (not req_mrp_printer) or (
        req_mrp_printer.lower() == eff_label_printer.lower()
        and DEFAULT_DF_SMALL_LABEL_PRINTER.lower() != eff_label_printer.lower()
    ):
        cfg_mrp = ""
        try:
            cfg_mrp = str(load_print_config().get("df_small_label_printer") or "").strip()
        except Exception:
            cfg_mrp = ""
        if cfg_mrp and cfg_mrp.lower() != eff_label_printer.lower() and cfg_mrp in valid_names:
            if req_mrp_printer:
                print(
                    f"[print_queue] Guard: ignoring stale small-MRP printer {req_mrp_printer!r} "
                    f"(same as label printer); using config {cfg_mrp!r}",
                    flush=True,
                )
            eff_mrp_printer = cfg_mrp
        elif DEFAULT_DF_SMALL_LABEL_PRINTER in valid_names:
            if req_mrp_printer:
                print(
                    f"[print_queue] Guard: ignoring stale small-MRP printer {req_mrp_printer!r} "
                    f"(same as label printer); using {DEFAULT_DF_SMALL_LABEL_PRINTER!r}",
                    flush=True,
                )
            eff_mrp_printer = DEFAULT_DF_SMALL_LABEL_PRINTER
        else:
            eff_mrp_printer = ""
    else:
        eff_mrp_printer = req_mrp_printer
    eff_df_large_printer = (df_large_label_printer or "").strip() or (
        DEFAULT_DF_LARGE_LABEL_PRINTER if DEFAULT_DF_LARGE_LABEL_PRINTER in valid_names else eff_invoice_printer
    )

    def _pick_printer(preferred: str, kind: str) -> str:
        if kind == "df_small_label":
            name = (preferred or "").strip()
            if not name or name not in valid_names:
                raise RuntimeError(
                    f"Small MRP printer {name or DEFAULT_DF_SMALL_LABEL_PRINTER!r} is missing or not installed "
                    f"(refusing to fall back to label/default printer)."
                )
            return name
        name = (preferred or "").strip() or fallback
        if not name:
            raise RuntimeError(f"No {kind} printer selected and no default printer available.")
        if name not in valid_names:
            raise ValueError(f"Unknown {kind} printer: {name!r}")
        return name

    sumatra = _find_sumatra_pdf()
    acrobat = Path(r"C:\Program Files\Adobe\Acrobat DC\Acrobat\Acrobat.exe")
    engine = "sumatra" if sumatra else ("acrobat" if acrobat.exists() else "shell")

    printed: list[str] = []
    printed_paths: list[Path] = []
    moved: list[str] = []
    used_printers: dict[str, str] = {}
    used_acrobat = False
    hhmm = _now_ist().strftime("%H%M")

    def _move_to_printed_now(src_path: Path) -> None:
        if not auto_move_printed or not src_path.exists():
            return
        pr_dir.mkdir(parents=True, exist_ok=True)
        dest = pr_dir / src_path.name
        if dest.exists():
            dest = pr_dir / f"{src_path.stem}_{hhmm}{src_path.suffix}"
        shutil.move(str(src_path), str(dest))
        moved.append(src_path.name)

    try:
        for fn in files:
            sp = _safe_resolve_pdf(src_dir, fn)
            if sp is None:
                continue
            meta = _parse_pdf_filename(sp.name)
            kind = meta["kind"]
            if kind == "invoices" or meta.get("channel") == "DOC":
                target_printer = _pick_printer(eff_invoice_printer, "invoice")
                opts = {**DEFAULT_INVOICE_SETTINGS, **(invoice_settings if isinstance(invoice_settings, dict) else {})}
            elif kind == "mrp_a5":
                target_printer = _pick_printer(eff_df_large_printer, "df_large_label")
                opts = {**DEFAULT_DF_LARGE_LABEL_SETTINGS, **(df_large_label_settings if isinstance(df_large_label_settings, dict) else {})}
            elif kind == "mrp_small":
                target_printer = _pick_printer(eff_mrp_printer, "df_small_label")
                opts = {**DEFAULT_DF_SMALL_LABEL_SETTINGS, **(df_small_label_settings if isinstance(df_small_label_settings, dict) else {})}
            else:
                target_printer = _pick_printer(eff_label_printer, "label")
                opts = {**DEFAULT_LABEL_SETTINGS, **(label_settings if isinstance(label_settings, dict) else {})}

            try:
                copies = max(1, min(20, int(opts.get("copies") or 1)))
            except Exception:
                copies = 1

            from tsc_tspl import print_pdf_small_mrp_tspl, should_use_raw_tspl

            spooled_with_acrobat = False
            if should_use_raw_tspl(kind, target_printer):
                try:
                    tspl_res = print_pdf_small_mrp_tspl(sp, target_printer, copies=copies, doc_name="eHomeKart MRP")
                    print(
                        f"[print_queue] RAW TSPL printed {sp.name} -> {target_printer!r} "
                        f"pages={tspl_res['pages']} bytes={tspl_res['bytes']} dpi={tspl_res['dpi']} job={tspl_res['job_id']}",
                        flush=True,
                    )
                except Exception as exc:
                    print(f"[print_queue] RAW TSPL FAILED for {sp.name} -> {target_printer!r}: {exc}", flush=True)
                    raise RuntimeError(f"Raw TSPL print failed for {sp.name} on {target_printer!r}: {exc}") from exc
            elif sumatra is not None:
                psettings = _build_sumatra_settings(opts)
                spool_files = (
                    chunk_pdf_for_spool(sp, max_pages=15, chunk_size=12)
                    if kind == "mrp_a5"
                    else [sp]
                )
                try:
                    for chunk_p in spool_files:
                        chunk_pages = _pdf_page_count(chunk_p)
                        spool_timeout = compute_sumatra_timeout(chunk_pages)
                        try:
                            proc = subprocess.run(
                                [
                                    str(sumatra),
                                    "-print-to",
                                    target_printer,
                                    "-print-settings",
                                    psettings,
                                    "-silent",
                                    str(chunk_p),
                                ],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=spool_timeout,
                                check=False,
                                creationflags=_SUBPROC_NO_WINDOW,
                            )
                            if proc.returncode != 0:
                                raise RuntimeError(f"SumatraPDF returned exit code {proc.returncode} for {chunk_p.name}")
                        except subprocess.TimeoutExpired as tex:
                            if _has_active_spool_job(target_printer, chunk_p.stem):
                                print(
                                    f"[print_queue] SumatraPDF timed out ({spool_timeout}s) for {chunk_p.name}, "
                                    f"but Get-PrintJob shows active spool job on {target_printer!r} — NOT retrying to avoid double-print.",
                                    flush=True,
                                )
                            else:
                                raise RuntimeError(
                                    f"SumatraPDF timed out after {spool_timeout}s for {chunk_p.name} "
                                    f"(no active spool job on {target_printer!r})"
                                ) from tex
                finally:
                    if spool_files and spool_files[0] != sp:
                        shutil.rmtree(spool_files[0].parent, ignore_errors=True)
            elif acrobat.exists():
                for _ in range(copies):
                    subprocess.Popen(
                        [str(acrobat), "/N", "/T", str(sp), target_printer],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                used_acrobat = True
                spooled_with_acrobat = True
            else:
                if kind == "mrp_small":
                    raise RuntimeError(
                        f"Refusing os.startfile default-printer fallback for small MRP {sp.name} "
                        f"(requires raw TSPL / SumatraPDF on {target_printer!r})."
                    )
                for _ in range(copies):
                    os.startfile(str(sp), "print")  # type: ignore[attr-defined]
                used_acrobat = True
                spooled_with_acrobat = True

            printed.append(sp.name)
            printed_paths.append(sp)
            used_printers[sp.name] = target_printer
            # CRITICAL: Move each completed file immediately so a later file timeout
            # NEVER leaves already-printed files stuck in TO_PRINT\ (double-print risk!).
            if not spooled_with_acrobat:
                _move_to_printed_now(sp)
    except Exception as exc:
        if printed:
            raise RuntimeError(
                f"Partial print ({len(printed)} printed, moved={len(moved)}): {exc}"
            ) from exc
        raise
    finally:
        if auto_move_printed and used_acrobat and printed_paths:
            remaining = [p for p in printed_paths if p.exists()]
            if remaining:
                time.sleep(8.0)
                for sp in remaining:
                    _move_to_printed_now(sp)
        if files and not printed:
            raise RuntimeError(f"No PDFs were printed for {d} (requested={len(files)}, unresolved/skipped={len(files)}).")
        if printed or moved:
            try:
                sync_print_queue_manifest(d, force=True)
            except Exception:
                pass
    return {
        "action": "print",
        "date": d,
        "engine": engine,
        "printer": fallback,
        "label_printer": label_printer or fallback,
        "invoice_printer": invoice_printer or fallback,
        "used_printers": used_printers,
        "printed": printed,
        "auto_moved": moved,
    }


def _extract_order_ids_from_pdf(path: Path) -> list[str]:
    """Extract unique Order / Shipment IDs from label or invoice PDF text (best-effort, zero browser)."""
    ids: list[str] = []
    seen: set[str] = set()
    try:
        fitz = _fitz_mod()
        doc = fitz.open(str(path))
        try:
            for page in doc:
                txt = page.get_text("text") or ""
                # Amazon Order IDs: 404-6905388-2629140 / 171-...
                for m in re.findall(r"\b\d{3}-\d{7}-\d{7}\b", txt):
                    if m not in seen:
                        seen.add(m)
                        ids.append(m)
                # Flipkart Order IDs: OD339456109582003100
                for m in re.findall(r"\bOD\d{14,22}\b", txt):
                    if m not in seen:
                        seen.add(m)
                        ids.append(m)
                # FirstCry Order IDs: 22378773HBPEC88907
                for m in re.findall(r"\b\d{7,10}[A-Z0-9]{6,12}\b", txt):
                    if re.search(r"[A-Z]", m) and m not in seen and len(m) >= 14:
                        seen.add(m)
                        ids.append(m)
        finally:
            doc.close()
    except Exception:
        pass
    return ids[:200]


def next_print_id(date_str: str, existing_logs: list[dict[str, Any]]) -> str:
    """Generate sequential daily Print ID in format P-DDMM-NN (e.g. P-2812-01)."""
    d = (date_str or today_ist_str()).strip()
    parts = d.split("-")
    ddmm = f"{parts[2]}{parts[1]}" if len(parts) == 3 else datetime.now(IST).strftime("%d%m")
    prefix = f"P-{ddmm}-"
    max_seq = 0
    for row in existing_logs or []:
        pid = str(row.get("print_id") or "").strip().upper()
        if pid.startswith(prefix):
            try:
                max_seq = max(max_seq, int(pid[len(prefix):]))
            except ValueError:
                pass
    return f"{prefix}{max_seq + 1:02d}"


def _append_print_log(date_str: str, entry: dict[str, Any]) -> None:
    """Append a structured Print Log entry to local `_archive/print_logs.json` + Supabase Storage."""
    d = (date_str or today_ist_str()).strip()
    log_path = DAILY_SLIPS_ROOT / d / "_archive" / "print_logs.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = []
    if log_path.exists():
        try:
            parsed = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                existing = parsed
        except Exception:
            existing = []
    full_entry = {
        "id": f"pl_{int(_now_ist().timestamp() * 1000)}",
        "print_id": str(entry.get("print_id") or "").strip() or next_print_id(d, existing),
        "ts": _now_ist().isoformat(),
        **entry,
    }
    existing.insert(0, full_entry)
    existing = existing[:300]
    raw_bytes = json.dumps(existing, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        log_path.write_bytes(raw_bytes)
    except Exception:
        pass
    try:
        client = _get_supabase_client()
        if client is not None:
            for obj in (f"print_logs_{d}.json", "print_logs_latest.json"):
                client.storage.from_(BUCKET_NAME).upload(
                    obj, raw_bytes, {"content-type": "application/json", "upsert": "true"}
                )
    except Exception:
        pass


def audit_windows_print_events(date_str: str | None = None) -> dict[str, Any]:
    """
    Read Windows `Microsoft-Windows-PrintService/Operational` Event ID 307 for `date_str`
    and compare actual printed pages vs TO_PRINT / PRINTED PDFs.
    """
    d = _validate_date_str(date_str or today_ist_str())
    tp_dir, pr_dir, _ = _get_day_dirs(d)
    events: list[dict[str, Any]] = []
    if os.name == "nt":
        try:
            ps = (
                "$start=[datetime]::ParseExact($env:EHK_AUDIT_DATE,'yyyy-MM-dd',$null);"
                "$end=$start.AddDays(1);"
                "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-PrintService/Operational';Id=307;StartTime=$start;EndTime=$end} "
                "-ErrorAction SilentlyContinue | Select-Object -First 200 TimeCreated,Message | ConvertTo-Json -Compress"
            )
            ps_env = {**os.environ, "EHK_AUDIT_DATE": d}
            proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=ps_env, capture_output=True, text=True, timeout=20, creationflags=_SUBPROC_NO_WINDOW)
            if proc.returncode == 0 and proc.stdout.strip():
                raw = json.loads(proc.stdout.strip())
                if isinstance(raw, dict):
                    raw = [raw]
                for ev in raw:
                    msg = str(ev.get("Message") or "")
                    # Event 307: "Document <id>, <docname> owned by <user> on <host> was printed on <printer> ... Pages printed: <n>."
                    m_doc = re.search(r"Document\s+\d+,\s*(.+?)\s+owned by", msg, re.I)
                    m_pr = re.search(r"was printed on\s+(.+?)\s+through port", msg, re.I)
                    m_pg = re.search(r"Pages printed:\s*(\d+)", msg, re.I)
                    events.append({
                        "time": str(ev.get("TimeCreated") or ""),
                        "document": (m_doc.group(1).strip() if m_doc else msg[:80]),
                        "printer": (m_pr.group(1).strip() if m_pr else ""),
                        "pages": int(m_pg.group(1)) if m_pg else 0,
                    })
        except Exception:
            pass

    to_print_pdfs = list(tp_dir.glob("*.pdf")) if tp_dir.exists() else []
    printed_pdfs = [p for p in pr_dir.rglob("*.pdf") if "MERGED_SOURCES" not in str(p)] if pr_dir.exists() else []
    expected_pages = sum(_pdf_page_count(p) for p in to_print_pdfs + printed_pdfs)
    printed_dir_pages = sum(_pdf_page_count(p) for p in printed_pdfs)
    pending_dir_pages = sum(_pdf_page_count(p) for p in to_print_pdfs)
    spooler_pages = sum(int(e.get("pages") or 0) for e in events)

    mismatches: list[str] = []
    if pending_dir_pages > 0:
        mismatches.append(f"{len(to_print_pdfs)} PDF(s) ({pending_dir_pages} pages) still unprinted in TO_PRINT\\")
    if spooler_pages > 0 and printed_dir_pages > 0 and spooler_pages < printed_dir_pages:
        mismatches.append(f"Spooler printed {spooler_pages} pages vs {printed_dir_pages} pages in PRINTED\\")

    # Cross-check packed/shipped OMS orders for this date against PDF Order IDs
    pdf_order_ids: set[str] = set()
    for p in to_print_pdfs + printed_pdfs:
        for oid in _extract_order_ids_from_pdf(p):
            pdf_order_ids.add(oid)
    oms_packed_oids: set[str] = set()
    oms_missing_pdfs: list[str] = []
    try:
        client_oms = _get_supabase_client()
        if client_oms is not None:
            start_utc = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=IST).astimezone(timezone.utc).isoformat()
            end_utc = (datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=IST) + timedelta(days=1)).astimezone(timezone.utc).isoformat()
            oms_res = (
                client_oms.table("oms_orders")
                .select("channel_order_id,channel_sub_order_id,order_status,channel_name")
                .gte("order_date", start_utc)
                .lt("order_date", end_utc)
                .limit(500)
                .execute()
            )
            packed_tokens = ("packed", "ready to ship", "rts", "dispatched", "shipped", "manifest", "handover", "transit", "delivered")
            for row in oms_res.data or []:
                sub_id = str(row.get("channel_sub_order_id") or "")
                if sub_id.startswith(("AMZSC_", "FKSC_")):
                    continue
                st = str(row.get("order_status") or "").lower()
                if any(tok in st for tok in packed_tokens):
                    oid_val = str(row.get("channel_order_id") or "").strip()
                    if oid_val:
                        oms_packed_oids.add(oid_val)
            if pdf_order_ids and oms_packed_oids:
                oms_missing_pdfs = sorted(oms_packed_oids - pdf_order_ids)
                if oms_missing_pdfs:
                    mismatches.append(
                        f"{len(oms_missing_pdfs)} packed OMS order(s) missing from TO_PRINT\\/PRINTED\\ PDFs"
                    )
    except Exception:
        pass

    audit = {
        "date": d,
        "audited_at": _now_ist().isoformat(),
        "spooler_event_count": len(events),
        "spooler_pages_printed": spooler_pages,
        "to_print_files": len(to_print_pdfs),
        "to_print_pages": pending_dir_pages,
        "printed_files": len(printed_pdfs),
        "printed_pages": printed_dir_pages,
        "expected_total_pages": expected_pages,
        "oms_packed_orders": len(oms_packed_oids),
        "pdf_order_count": len(pdf_order_ids),
        "missing_from_pdfs": oms_missing_pdfs[:40],
        "mismatches": mismatches,
        "events": events[:50],
    }
    try:
        client = _get_supabase_client()
        if client is not None:
            raw_b = json.dumps(audit, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            for obj in (f"print_audit_{d}.json", "print_audit_latest.json"):
                client.storage.from_(BUCKET_NAME).upload(
                    obj, raw_b, {"content-type": "application/json", "upsert": "true"}
                )
    except Exception:
        pass
    return audit


_MRP_WATCHER_LAST_SIG: dict[str, tuple[int, int, str]] = {}


def _load_resolved_mrp_keys(date_str: str, root_dir: Path | None = None) -> set[str]:
    base = root_dir or DAILY_SLIPS_ROOT
    p = base / date_str / "_archive" / "resolved_mrp_keys.json"
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return set(str(x) for x in data) if isinstance(data, list) else set()
    except Exception:
        return set()


def _save_resolved_mrp_keys(date_str: str, keys: set[str], root_dir: Path | None = None) -> None:
    base = root_dir or DAILY_SLIPS_ROOT
    p = base / date_str / "_archive" / "resolved_mrp_keys.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sorted(keys)[-500:], ensure_ascii=False, indent=2), encoding="utf-8")


def auto_resolve_missing_mrp_alerts(
    date_str: str | None = None,
    *,
    excel_path: Path | None = None,
    root_dir: Path | None = None,
    include_supabase: bool = True,
    sync_manifest: bool = True,
) -> dict[str, Any]:
    """
    Hands-free background watcher: checks open Missing MRP Label alerts against
    `LABEL SHEET - RKW.xls` (and Supabase `mrp_label_master`) using `(mtime_ns, size)`
    change detection so unchanged files are never redundantly re-read.

    - Fast zero-overhead exit when no open alerts exist.
    - Records idempotency key `batch_id|order_id|asin` & clears alert BEFORE printing
      so a second loop tick can never double-print.
    - Auto-Print ON  -> prints silently to configured `mrp_printer`/`invoice_printer` & moves to `PRINTED/`.
    - Auto-Print OFF -> saves PDF in `TO_PRINT/` ready for 1-click print & clears alert.
    """
    from mrp_labels import (
        format_mrp_pdf_filename,
        generate_mrp_labels_pdf,
        load_missing_mrp_alerts,
        load_mrp_master_map,
        resolve_excel_sheet_path,
        save_missing_mrp_alerts,
    )

    d = (date_str or today_ist_str()).strip()
    base = root_dir or DAILY_SLIPS_ROOT
    alerts = load_missing_mrp_alerts(d, root_dir=base)
    if not alerts:
        return {"ok": True, "skipped": True, "reason": "no_open_alerts", "resolved": 0, "remaining": 0}

    xls_path = excel_path or resolve_excel_sheet_path()
    mtime_ns = 0
    fsize = 0
    if xls_path is not None and xls_path.exists():
        try:
            st = xls_path.stat()
            mtime_ns = int(st.st_mtime_ns)
            fsize = int(st.st_size)
        except OSError:
            pass

    alert_sig = "|".join(
        sorted(
            f"{a.get('batch_id','')}:{a.get('order_id','')}:{a.get('invoice_number') or a.get('awb') or ''}:{str(a.get('asin') or '').upper()}"
            for a in alerts
        )
    )
    cur_sig = (mtime_ns, fsize, alert_sig)
    prev_sig = _MRP_WATCHER_LAST_SIG.get(d)
    if prev_sig is not None and prev_sig == cur_sig:
        return {"ok": True, "skipped": True, "reason": "excel_unchanged", "resolved": 0, "remaining": len(alerts)}

    try:
        master_map = load_mrp_master_map(
            excel_path=xls_path,
            include_excel=bool(xls_path and xls_path.exists()),
            include_supabase=include_supabase,
        )
    except Exception as exc:
        print(f"[mrp_watcher] Transient read error ({exc}); will retry next tick.", flush=True)
        return {"ok": False, "skipped": True, "reason": "read_error", "error": str(exc), "resolved": 0, "remaining": len(alerts)}

    _MRP_WATCHER_LAST_SIG[d] = cur_sig
    resolved_keys = _load_resolved_mrp_keys(d, root_dir=base)
    cfg = load_print_config()
    auto_print_on = bool(cfg.get("auto_print_enabled"))
    default_fmt = str(cfg.get("mrp_format") or "small").strip().lower()
    tp_dir = base / d / "TO_PRINT"
    tp_dir.mkdir(parents=True, exist_ok=True)

    to_resolve: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    still_missing: list[dict[str, Any]] = []
    for al in alerts:
        asin = str(al.get("asin") or "").strip().upper()
        batch_id = str(al.get("batch_id") or "1").strip()
        order_id = str(al.get("order_id") or "").strip()
        inv_or_awb = str(al.get("invoice_number") or al.get("awb") or "").strip().upper()
        ikey = f"{batch_id}|{order_id}|{inv_or_awb}|{asin}"
        if ikey in resolved_keys:
            # Already handled previously — drop stale duplicate alert
            continue
        meta = master_map.get(asin)
        if meta is None:
            still_missing.append(al)
        else:
            to_resolve.append((al, meta, ikey))

    if not to_resolve:
        if len(still_missing) != len(alerts):
            save_missing_mrp_alerts(d, still_missing, root_dir=base)
        return {"ok": True, "skipped": False, "resolved": 0, "remaining": len(still_missing)}

    # Atomically persist cleared alerts & idempotency keys BEFORE printing to prevent double-print
    for _, _, ikey in to_resolve:
        resolved_keys.add(ikey)
    save_missing_mrp_alerts(d, still_missing, root_dir=base)
    _save_resolved_mrp_keys(d, resolved_keys, root_dir=base)
    _MRP_WATCHER_LAST_SIG.pop(d, None)

    generated_files: list[str] = []
    printed_files: list[str] = []
    for al, meta, _ in to_resolve:
        asin = str(al.get("asin") or "").strip().upper()
        batch_id = str(al.get("batch_id") or "1").strip()
        order_id = str(al.get("order_id") or "").strip()
        qty = max(1, int(al.get("qty") or 1))
        fmt = str(al.get("mrp_format") or default_fmt or "small").strip().lower()
        labels_list = [{**meta, "order_id": order_id} for _ in range(qty)]
        fname = format_mrp_pdf_filename(qty, batch_id, fmt=fmt)
        generate_mrp_labels_pdf(labels_list, tp_dir / fname, fmt=fmt)
        generated_files.append(fname)

        if auto_print_on:
            try:
                res = print_items_on_pc(
                    d,
                    [fname],
                    label_printer=str(cfg.get("label_printer") or DEFAULT_LABEL_PRINTER),
                    invoice_printer=str(cfg.get("invoice_printer") or DEFAULT_INVOICE_PRINTER),
                    mrp_printer=str(cfg.get("df_small_label_printer") or cfg.get("mrp_printer") or DEFAULT_DF_SMALL_LABEL_PRINTER),
                    df_small_label_printer=str(cfg.get("df_small_label_printer") or cfg.get("mrp_printer") or DEFAULT_DF_SMALL_LABEL_PRINTER),
                    df_large_label_printer=str(cfg.get("df_large_label_printer") or DEFAULT_DF_LARGE_LABEL_PRINTER),
                    df_small_label_settings=cfg.get("df_small_label_settings") if isinstance(cfg.get("df_small_label_settings"), dict) else None,
                    df_large_label_settings=cfg.get("df_large_label_settings") if isinstance(cfg.get("df_large_label_settings"), dict) else None,
                    auto_move_printed=cfg.get("auto_move_printed", True) is not False,
                )
                printed_files.extend(res.get("printed") or [])
            except Exception as exc:
                print(f"[mrp_watcher] Print failed for {fname} ({exc}); PDF left in TO_PRINT/.", flush=True)

    if sync_manifest:
        try:
            sync_print_queue_manifest(d, force=True)
        except Exception:
            pass

    return {
        "ok": True,
        "skipped": False,
        "auto_print_on": auto_print_on,
        "resolved": len(to_resolve),
        "remaining": len(still_missing),
        "generated_files": generated_files,
        "printed_files": printed_files,
    }


def parse_order_ids(raw: Any) -> list[str]:
    """Split raw order ID input on comma, semicolon, tab, or newline; trim, uppercase, deduplicate in order."""
    if isinstance(raw, list):
        tokens = [str(x or "") for x in raw]
    else:
        tokens = re.split(r"[,;\t\r\n]+", str(raw or ""))
    seen: set[str] = set()
    out: list[str] = []
    for tok in tokens:
        t = tok.strip().upper()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _detect_channel_from_filename(name: str) -> str:
    code = channel_code_from_text(name)
    if code == "FK":
        return "FLIPKART"
    if code in ("DF", "FLEX", "FC"):
        return code
    return "OTHER"


def reprint_order(
    date_str: str,
    order_ids: str | list[str],
    docs: list[str] | None = None,
    *,
    root_dir: Path | None = None,
    master_map: dict[str, dict[str, Any]] | None = None,
    df_small_label_printer: str = "",
    df_large_label_printer: str = "",
    label_printer: str = "",
    invoice_printer: str = "",
    print_now: bool = True,
) -> dict[str, Any]:
    """
    Bulk/Single Reprint across ALL channels (DF, FLEX, FLIPKART) without modifying original batch PDFs.
    Merges matched orders into one combined reprint PDF per requested doc type inside `<day>/PRINTED/_reprints/`.
    MRP labels (`small_mrp`, `large_mrp`) are strictly DF-only (gracefully skipped for FLEX/FLIPKART).
    """
    from mrp_labels import (
        generate_mrp_labels_pdf,
        load_missing_mrp_alerts,
        load_mrp_master_map,
        parse_df_invoice_items_from_text,
        resolve_batch_mrp_items,
        save_missing_mrp_alerts,
    )

    d = (date_str or today_ist_str()).strip()
    ids = parse_order_ids(order_ids)
    if not ids:
        return {"ok": False, "error": "Enter at least one Order ID."}
    wanted = {str(x).strip().lower() for x in (docs or ["shipping_label"]) if str(x).strip()}
    if not wanted:
        return {"ok": False, "error": "Select at least one document type to print."}

    base = root_dir or DAILY_SLIPS_ROOT
    day_dir = base / d
    tp_dir = day_dir / "TO_PRINT"
    pr_dir = day_dir / "PRINTED"
    reprint_dir = pr_dir / "_reprints"
    reprint_dir.mkdir(parents=True, exist_ok=True)

    search_dirs = [p for p in (tp_dir, pr_dir) if p.exists()]
    inv_pdfs: list[Path] = []
    lbl_pdfs: list[Path] = []
    for sd in search_dirs:
        for p in sorted(sd.glob("*.pdf")):
            if not p.is_file() or p.name.upper().startswith("REPRINT_"):
                continue
            low = p.name.lower()
            if "invoice" in low or "inv" in low:
                inv_pdfs.append(p)
            elif "label" in low or "lbl" in low:
                lbl_pdfs.append(p)

    fitz = _fitz_mod()
    # Pre-index page texts once for fast bulk lookup
    inv_index: list[tuple[Path, str, list[str]]] = []
    for pdf_p in inv_pdfs:
        doc = fitz.open(str(pdf_p))
        try:
            inv_index.append((pdf_p, _detect_channel_from_filename(pdf_p.name), [doc[i].get_text("text") or "" for i in range(len(doc))]))
        finally:
            doc.close()

    lbl_index: list[tuple[Path, str, list[str]]] = []
    for lp in lbl_pdfs:
        ldoc = fitz.open(str(lp))
        try:
            lbl_index.append((lp, _detect_channel_from_filename(lp.name), [ldoc[i].get_text("text") or "" for i in range(len(ldoc))]))
        finally:
            ldoc.close()

    matched_orders: list[dict[str, Any]] = []
    not_found: list[str] = []
    skipped_mrp: list[dict[str, str]] = []
    inv_slices: list[tuple[Path, list[int]]] = []
    lbl_slices: list[tuple[Path, list[int]]] = []
    all_mrp_items: list[dict[str, Any]] = []
    missing_items: list[dict[str, Any]] = []

    for oid_query in ids:
        q_low = oid_query.lower()
        found_ch = ""
        found_full_oid = oid_query
        found_inv_num = ""
        m_inv_p: Path | None = None
        m_inv_pages: list[int] = []
        m_inv_texts: list[str] = []

        # 1. Search ALL matching invoice pages (handles split invoices / multi-AWB sharing one order_id)
        found_shipments: list[dict[str, Any]] = []
        for pdf_p, ch, page_texts in inv_index:
            for i, txt in enumerate(page_texts):
                if q_low in txt.lower():
                    m_full = re.search(r"\b(\d{3}-\d{7}-\d{7}|OD\d{14,22})\b", txt, re.I)
                    full_oid = m_full.group(1).upper() if m_full else oid_query
                    m_inv = re.search(r"Invoice\s*Number\s*[:#]?\s*([A-Z0-9-]+)", txt, re.I)
                    inv_num = m_inv.group(1).strip() if m_inv else ""
                    m_awb = re.search(r"(?:AWB|Tracking\s*(?:ID|Number)?)\s*[:#]?\s*([A-Z0-9]{8,22})", txt, re.I)
                    awb_num = m_awb.group(1).strip().upper() if m_awb else ""
                    pages = [i]
                    txts = [txt]
                    for j in range(i + 1, len(page_texts)):
                        ntxt = page_texts[j]
                        if re.search(r"Order\s*Number\s*[:#]?\s*(\d{3}-\d{7}-\d{7}|OD\d{14,22})", ntxt, re.I):
                            break
                        pages.append(j)
                        txts.append(ntxt)
                    found_shipments.append({
                        "channel": ch,
                        "order_id": full_oid,
                        "invoice_number": inv_num,
                        "awb": awb_num,
                        "shipment_key": f"{full_oid}|{inv_num or awb_num or i}",
                        "inv_pdf": pdf_p,
                        "inv_pages": pages,
                        "inv_texts": txts,
                    })

        # 2. If no invoice matched, fall back to label-only match (e.g. Flipkart OD...)
        if not found_shipments:
            for lp, ch, page_texts in lbl_index:
                hits = [i for i, ltxt in enumerate(page_texts) if q_low in ltxt.lower()]
                if hits:
                    found_shipments.append({
                        "channel": ch,
                        "order_id": oid_query,
                        "invoice_number": "",
                        "awb": "",
                        "shipment_key": f"{oid_query}|lbl_{hits[0]}",
                        "inv_pdf": None,
                        "inv_pages": [],
                        "inv_texts": [],
                        "lbl_pdf": lp,
                        "lbl_pages": hits,
                    })
                    break

        if not found_shipments:
            not_found.append(oid_query)
            continue

        # 3. Pair shipping label to EACH shipment primarily by invoice_number / awb, else order_id
        for sh in found_shipments:
            m_lbl_p: Path | None = sh.get("lbl_pdf")
            m_lbl_pages: list[int] = list(sh.get("lbl_pages") or [])
            if m_lbl_p is None:
                inv_tok = str(sh.get("invoice_number") or "").lower()
                awb_tok = str(sh.get("awb") or "").lower()
                oid_tok = str(sh.get("order_id") or "").lower()
                for lp, _, page_texts in lbl_index:
                    hits = []
                    if inv_tok or awb_tok:
                        for i, ltxt in enumerate(page_texts):
                            lt_low = ltxt.lower()
                            if (inv_tok and inv_tok in lt_low) or (awb_tok and awb_tok in lt_low):
                                hits.append(i)
                    if not hits and oid_tok:
                        for i, ltxt in enumerate(page_texts):
                            if oid_tok in ltxt.lower():
                                hits.append(i)
                    if hits:
                        m_lbl_p = lp
                        m_lbl_pages = hits
                        break

            matched_orders.append({
                "order_id": sh["order_id"],
                "channel": sh["channel"],
                "invoice_number": sh["invoice_number"],
                "awb": sh["awb"],
                "shipment_key": sh["shipment_key"],
                "invoice_pages": len(sh["inv_pages"]),
                "label_pages": len(m_lbl_pages),
            })
            if "invoice" in wanted and sh["inv_pdf"] is not None and sh["inv_pages"]:
                inv_slices.append((sh["inv_pdf"], sh["inv_pages"]))
            if "shipping_label" in wanted and m_lbl_p is not None and m_lbl_pages:
                lbl_slices.append((m_lbl_p, m_lbl_pages))

            if "small_mrp" in wanted or "large_mrp" in wanted:
                if sh["channel"] != "DF":
                    skipped_mrp.append({"order_id": sh["order_id"], "channel": sh["channel"], "reason": "MRP skipped (DF only)"})
                elif sh["inv_texts"]:
                    all_mrp_items.extend(parse_df_invoice_items_from_text("\n".join(sh["inv_texts"])))

    if not matched_orders:
        return {
            "ok": False,
            "error": f"No matching order(s) found in {d} TO_PRINT/ or PRINTED/.",
            "not_found": not_found,
            "matched": [],
        }

    ts = _now_ist().strftime("%H%M")
    n_ord = len(matched_orders)
    generated: dict[str, str] = {}
    printed_files: list[str] = []

    if inv_slices:
        out_inv = reprint_dir / f"REPRINT_{ts}_INV_{n_ord}ord.pdf"
        out = fitz.open()
        try:
            for src_p, pages in inv_slices:
                src = fitz.open(str(src_p))
                try:
                    for pi in pages:
                        out.insert_pdf(src, from_page=pi, to_page=pi)
                finally:
                    src.close()
            out.save(str(out_inv))
        finally:
            out.close()
        generated["invoice"] = str(out_inv)

    if lbl_slices:
        out_lbl = reprint_dir / f"REPRINT_{ts}_LBL_{n_ord}ord.pdf"
        out = fitz.open()
        try:
            for src_p, pages in lbl_slices:
                src = fitz.open(str(src_p))
                try:
                    for pi in pages:
                        out.insert_pdf(src, from_page=pi, to_page=pi)
                finally:
                    src.close()
            out.save(str(out_lbl))
        finally:
            out.close()
        generated["shipping_label"] = str(out_lbl)

    if all_mrp_items and ("small_mrp" in wanted or "large_mrp" in wanted):
        mmap = master_map if master_map is not None else load_mrp_master_map()
        matched_mrp, missing_items = resolve_batch_mrp_items(all_mrp_items, mmap)
        if matched_mrp:
            if "small_mrp" in wanted:
                out_sm = reprint_dir / f"REPRINT_{ts}_MRP_{n_ord}ord.pdf"
                generate_mrp_labels_pdf(matched_mrp, out_sm, fmt="small")
                generated["small_mrp"] = str(out_sm)
            if "large_mrp" in wanted:
                out_lg = reprint_dir / f"REPRINT_{ts}_MRPA5_{n_ord}ord.pdf"
                generate_mrp_labels_pdf(matched_mrp, out_lg, fmt="a5")
                generated["large_mrp"] = str(out_lg)
        if missing_items:
            existing_alerts = load_missing_mrp_alerts(d, root_dir=base)
            seen = {(str(a.get("batch_id") or ""), str(a.get("asin") or "").upper()) for a in existing_alerts}
            for mi in missing_items:
                key = ("REPRINT", str(mi.get("asin") or "").upper())
                if key not in seen:
                    existing_alerts.append({**mi, "batch_id": "REPRINT", "detected_at": _now_ist().isoformat()})
                    seen.add(key)
            save_missing_mrp_alerts(d, existing_alerts, root_dir=base)

    page_checks: dict[str, dict[str, int]] = {}
    for key, pdf_file in generated.items():
        try:
            vdoc = fitz.open(pdf_file)
            n_pg = len(vdoc)
            n_ne = sum(
                1 for pg in vdoc if (pg.get_text("text") or "").strip() or pg.get_drawings() or pg.get_images()
            )
            vdoc.close()
        except Exception:
            n_pg, n_ne = 0, 0
        page_checks[key] = {"pages": n_pg, "non_empty_pages": n_ne}
        print(f"[reprint_order] VERIFY {key}: pages={n_pg} non_empty={n_ne} file={pdf_file}", flush=True)

    print_errors: list[str] = []
    if print_now and os.name == "nt" and generated:
        printers = _list_windows_printers()
        valid = {p["name"] for p in printers}
        sumatra = _find_sumatra_pdf()
        route_map = {
            "small_mrp": (df_small_label_printer or DEFAULT_DF_SMALL_LABEL_PRINTER, DEFAULT_DF_SMALL_LABEL_SETTINGS),
            "large_mrp": (df_large_label_printer or DEFAULT_DF_LARGE_LABEL_PRINTER, DEFAULT_DF_LARGE_LABEL_SETTINGS),
            "shipping_label": (label_printer or DEFAULT_LABEL_PRINTER, DEFAULT_LABEL_SETTINGS),
            "invoice": (invoice_printer or DEFAULT_INVOICE_PRINTER, DEFAULT_INVOICE_SETTINGS),
        }
        for key, pdf_file in generated.items():
            target, opts = route_map[key]
            target_clean = re.sub(r"^\[LBL\]\s*", "", str(target or "").strip(), flags=re.I)
            if target_clean not in valid:
                msg = f"{key}: printer {target_clean!r} not in installed printers"
                print(f"[reprint_order] SKIP {msg}", flush=True)
                print_errors.append(msg)
                continue
            from tsc_tspl import print_pdf_small_mrp_tspl, should_use_raw_tspl

            if should_use_raw_tspl(key, target_clean):
                try:
                    tspl_res = print_pdf_small_mrp_tspl(
                        pdf_file,
                        target_clean,
                        copies=int(opts.get("copies") or 1),
                        doc_name="eHomeKart MRP",
                    )
                    print(
                        f"[reprint_order] RAW TSPL {key} -> printer={target_clean!r} "
                        f"pages={tspl_res['pages']} bytes={tspl_res['bytes']} job={tspl_res['job_id']}",
                        flush=True,
                    )
                    printed_files.append(Path(pdf_file).name)
                except Exception as exc:
                    print(f"[reprint_order] RAW TSPL FAILED {key} -> {target_clean!r}: {exc}", flush=True)
                    raise
            elif sumatra is not None:
                psettings = _build_sumatra_settings(opts)
                print(f"[reprint_order] PRINT {key} -> printer={target_clean!r} settings={psettings!r} file={pdf_file}", flush=True)
                proc = subprocess.run(
                    [str(sumatra), "-print-to", target_clean, "-print-settings", psettings, "-silent", pdf_file],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=compute_sumatra_timeout(_pdf_page_count(Path(pdf_file))),
                    check=False,
                    creationflags=_SUBPROC_NO_WINDOW,
                )
                print(f"[reprint_order] SumatraPDF rc={proc.returncode} for {key} ({Path(pdf_file).name})", flush=True)
                if proc.returncode == 0:
                    printed_files.append(Path(pdf_file).name)
                else:
                    print_errors.append(f"{key}: SumatraPDF exited rc={proc.returncode}")
            else:
                msg = f"{key}: SumatraPDF not found; PDF saved at {pdf_file}"
                print(f"[reprint_order] WARN: {msg}", flush=True)
                print_errors.append(msg)

    err_out = ""
    if not generated:
        if not matched_orders:
            err_out = f"No matching orders found on {d} for: {', '.join(not_found) or 'input'}"
        else:
            missing_desc = ", ".join(sorted(wanted)) if wanted else "requested docs"
            lbl_total = sum(int(m.get("label_pages") or 0) for m in matched_orders)
            inv_total = sum(int(m.get("invoice_pages") or 0) for m in matched_orders)
            ids_str = ", ".join(str(m.get("order_id") or "") for m in matched_orders if m.get("order_id"))
            err_out = (
                f"Order {ids_str} found, but no {missing_desc} PDF exists on disk for {d} "
                f"(found label_pages={lbl_total}, invoice_pages={inv_total})"
            )
    elif print_errors:
        err_out = "; ".join(print_errors)
    elif print_now and os.name == "nt" and not printed_files:
        err_out = f"No files were printed for {d}"

    res: dict[str, Any] = {
        "ok": not bool(err_out),
        "date": d,
        "matched": matched_orders,
        "not_found": not_found,
        "skipped_mrp": skipped_mrp,
        "generated": generated,
        "page_checks": page_checks,
        "printed_files": printed_files,
        "missing_items": missing_items,
    }
    if err_out:
        res["error"] = err_out
    return res


def reprint_df_order(
    date_str: str,
    order_id: str,
    docs: list[str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Backward-compatible wrapper around `reprint_order`."""
    return reprint_order(date_str, [order_id], docs=docs, **kwargs)


def backfill_missing_df_mrp_in_to_print(
    date_str: str | None = None,
    *,
    root_dir: Path | None = None,
    master_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Safe idempotent backfill: find any DF invoice PDF in `<date>/TO_PRINT/` missing its
    companion Small MRP or Large A5 MRP PDF and generate both (NO auto-printing).
    """
    from mrp_labels import (
        generate_df_mrp_for_invoice,
        parse_df_invoice_pdf,
        resolve_batch_mrp_items,
        load_missing_mrp_alerts,
        load_mrp_master_map,
        save_missing_mrp_alerts,
    )

    d = (date_str or today_ist_str()).strip()
    base = root_dir or DAILY_SLIPS_ROOT
    tp_dir = base / d / "TO_PRINT"
    if not tp_dir.exists():
        return {"ok": True, "date": d, "generated": [], "skipped": "no_to_print_dir"}

    existing_names = {p.name for p in tp_dir.glob("*.pdf")}
    generated: list[str] = []
    missing_total = 0
    mmap: dict[str, dict[str, Any]] | None = master_map

    for inv_p in sorted(tp_dir.glob("DF_*_Invoices*.pdf")):
        meta = _parse_pdf_filename(inv_p.name)
        bcode = str(meta.get("code") or "1").lstrip("Bb") or "1"
        hhmm = str(meta.get("time") or "").replace(":", "") or None
        if not hhmm:
            continue
        if mmap is None:
            mmap = load_mrp_master_map()
        matched, _ = resolve_batch_mrp_items(parse_df_invoice_pdf(inv_p), mmap)
        expected = len(matched)
        def has_count(pattern: str) -> bool:
            return any(
                (m := re.fullmatch(pattern, nm, re.I)) and int(m.group(1)) == expected
                for nm in existing_names
            )
        prefix = rf"DF_{hhmm}_"
        suffix = rf"_B{re.escape(bcode)}\.pdf"
        has_small = has_count(prefix + r"MRP(\d+)" + suffix)
        has_a5 = has_count(prefix + r"MRPA5_(\d+)" + suffix)
        for fmt, already in (("small", has_small), ("a5", has_a5)):
            if already:
                continue
            gen = generate_df_mrp_for_invoice(inv_p, tp_dir, channel="DF", batch_code=bcode, fmt=fmt, hhmm=hhmm, master_map=mmap)
            if gen.get("file_name") and gen.get("pdf_path"):
                replacement = Path(gen["pdf_path"])
                generated.append(gen["file_name"])
                existing_names.add(gen["file_name"])
                # Only retire smaller companions of this exact batch and format
                # after the replacement has been written successfully.
                if replacement.is_file():
                    pattern = prefix + (r"MRP(\d+)" if fmt == "small" else r"MRPA5_(\d+)") + suffix
                    for old in tp_dir.iterdir():
                        match = re.fullmatch(pattern, old.name, re.I)
                        if (match and old != replacement and int(match.group(1)) < expected
                                and old.is_file() and old.stat().st_mtime <= replacement.stat().st_mtime):
                            old.unlink()
                            existing_names.discard(old.name)
            if gen.get("missing_items") and fmt == "small":
                alerts = load_missing_mrp_alerts(d, root_dir=base)
                seen = {(str(a.get("batch_id") or ""), str(a.get("asin") or "").upper()) for a in alerts}
                for mi in gen["missing_items"]:
                    key = (bcode, str(mi.get("asin") or "").upper())
                    if key not in seen:
                        alerts.append({**mi, "batch_id": bcode, "detected_at": _now_ist().isoformat()})
                        seen.add(key)
                        missing_total += 1
                save_missing_mrp_alerts(d, alerts, root_dir=base)

    return {"ok": True, "date": d, "generated": generated, "missing_alerts_added": missing_total}


def execute_print_queue_action(params: dict[str, Any]) -> dict[str, Any]:
    action = str(params.get("print_action") or "scan").strip().lower()
    date_str = str(params.get("date") or today_ist_str()).strip()
    files = [str(x) for x in (params.get("files") or []) if x]
    printer = str(params.get("printer") or "").strip()
    label_printer = str(params.get("label_printer") or "").strip()
    invoice_printer = str(params.get("invoice_printer") or "").strip()
    mrp_printer = str(params.get("df_small_label_printer") or params.get("mrp_printer") or "").strip()
    df_large_label_printer = str(params.get("df_large_label_printer") or "").strip()
    label_settings = params.get("label_settings") if isinstance(params.get("label_settings"), dict) else None
    invoice_settings = params.get("invoice_settings") if isinstance(params.get("invoice_settings"), dict) else None
    df_small_label_settings = params.get("df_small_label_settings") if isinstance(params.get("df_small_label_settings"), dict) else None
    df_large_label_settings = params.get("df_large_label_settings") if isinstance(params.get("df_large_label_settings"), dict) else None
    auto_move_printed = params.get("auto_move_printed") is not False
    actor = str(params.get("requested_by") or "portal").strip()

    if action == "scan":
        res = sync_print_queue_manifest(date_str, force=True)
        return {"action": "scan", "date": date_str, "items": len((res.get("manifest") or {}).get("items") or [])}
    if action == "audit":
        return audit_windows_print_events(date_str)
    if action == "merge":
        res = merge_print_items(date_str, files)
        bmap = build_short_to_full_batch_map(date_str)
        merge_batch_ids: list[str] = []
        for fn in (res.get("moved_sources") or files):
            meta = _parse_pdf_filename(Path(str(fn)).name)
            for bid in resolve_full_batch_ids(meta.get("code") or "", meta.get("channel") or "", date_str, batch_map=bmap):
                if bid not in merge_batch_ids:
                    merge_batch_ids.append(bid)
        _append_print_log(date_str, {
            "action": "merge",
            "user": actor,
            "files": res.get("moved_sources") or files,
            "batch_ids": merge_batch_ids,
            "output": [x for x in (res.get("labels_file"), res.get("invoices_file")) if x],
            "pages": int(res.get("labels_pages") or 0) + int(res.get("invoices_pages") or 0),
            "order_ids": [],
        })
        return res
    if action == "mark_printed":
        tp_dir, _, _ = _get_day_dirs(date_str)
        bmap = build_short_to_full_batch_map(date_str)
        mp_batch_ids: list[str] = []
        oids: list[str] = []
        pgs = 0
        for fn in files:
            sp = _safe_resolve_pdf(tp_dir, fn)
            if sp is not None:
                pgs += _pdf_page_count(sp)
                meta = _parse_pdf_filename(sp.name)
                for bid in resolve_full_batch_ids(meta.get("code") or "", meta.get("channel") or "", date_str, batch_map=bmap):
                    if bid not in mp_batch_ids:
                        mp_batch_ids.append(bid)
                for oid in _extract_order_ids_from_pdf(sp):
                    if oid not in oids:
                        oids.append(oid)
        res = mark_printed_items(date_str, files)
        _append_print_log(date_str, {
            "action": "mark_printed",
            "user": actor,
            "files": res.get("moved") or files,
            "batch_ids": mp_batch_ids,
            "pages": pgs,
            "order_ids": oids[:200],
        })
        return res
    if action == "delete":
        res = delete_print_items(date_str, files)
        _append_print_log(date_str, {
            "action": "delete",
            "user": actor,
            "files": res.get("deleted") or files,
            "pages": 0,
            "order_ids": [],
        })
        return res
    if action == "reprint_last_batch":
        tp_dir, pr_dir, _ = _get_day_dirs(date_str)
        pdfs = sorted(
            [p for p in pr_dir.glob("*.pdf") if p.is_file() and p.stat().st_size > 0],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not pdfs:
            raise RuntimeError(f"No printed PDFs found in PRINTED/ for {date_str}")
        target = pdfs[0]
        target_name = target.name
        pgs = max(1, _pdf_page_count(target))
        res = print_items_on_pc(
            date_str,
            [target_name],
            printer,
            label_printer=label_printer,
            invoice_printer=invoice_printer,
            mrp_printer=mrp_printer,
            df_small_label_printer=str(params.get("df_small_label_printer") or mrp_printer or ""),
            df_large_label_printer=str(params.get("df_large_label_printer") or ""),
            label_settings=params.get("label_settings") if isinstance(params.get("label_settings"), dict) else None,
            invoice_settings=params.get("invoice_settings") if isinstance(params.get("invoice_settings"), dict) else None,
            df_small_label_settings=params.get("df_small_label_settings") if isinstance(params.get("df_small_label_settings"), dict) else None,
            df_large_label_settings=params.get("df_large_label_settings") if isinstance(params.get("df_large_label_settings"), dict) else None,
            auto_move_printed=False,
            allow_duplicates=True,
            source_dir=pr_dir,
        )
        printed_list = res.get("printed") if isinstance(res, dict) else []
        if not printed_list:
            raise RuntimeError(f"reprint_last_batch did not print {target_name}")
        _append_print_log(date_str, {
            "action": "reprint_last_batch",
            "files": [target_name],
            "pages": pgs,
            "printer": label_printer or printer or "default",
            "status": "ok",
            "requested_by": str(params.get("requested_by") or "portal"),
        })
        return {"action": "reprint_last_batch", "file": target_name, "pages": pgs, "result": res}
    if action == "reprint_batches":
        dry_run = bool(params.get("dry_run"))
        _, pr_dir, _ = _get_day_dirs(date_str)
        source_print_id = str(params.get("print_id") or "").strip().upper()
        batch_ids = [str(b).strip().upper() for b in (params.get("batch_ids") or params.get("picklist_ids") or []) if str(b).strip()]
        if source_print_id and not batch_ids:
            log_path = DAILY_SLIPS_ROOT / (date_str or today_ist_str()) / "_archive" / "print_logs.json"
            if log_path.exists():
                try:
                    for row in json.loads(log_path.read_text(encoding="utf-8")) or []:
                        if str(row.get("print_id") or "").strip().upper() == source_print_id:
                            raw_bids = row.get("batch_ids") or row.get("batches") or []
                            batch_ids = [str(b).strip().upper() for b in raw_bids if str(b).strip()]
                            break
                except Exception:
                    pass
        doc_types_raw = [str(d).strip().lower() for d in (params.get("doc_types") or []) if str(d).strip()]
        channel_filter = str(params.get("channel") or "").strip().upper()
        if not batch_ids or not doc_types_raw:
            return {"ok": False, "action": "reprint_batches", "error": "batch_ids and doc_types are required", "printed": []}

        # Map doc_types to _parse_pdf_filename kinds (covers both legacy and current tokens)
        kind_map = {
            "shipping_label": {"label", "labels"},
            "invoice": {"invoice", "invoices"},
            "small_mrp": {"small_mrp", "mrp", "mrp_small"},
            "large_mrp": {"large_mrp", "mrpa5", "mrp_a5"},
        }
        allowed_kinds: set[str] = set()
        for dt in doc_types_raw:
            allowed_kinds.update(kind_map.get(dt, {dt}))

        # Normalize batch IDs: accept "B19", "2026-12-31-19", and full Flex "P1798704549760397" -> "P0397"
        norm_batch_ids: set[str] = set()
        for bid in batch_ids:
            norm_batch_ids.add(bid)
            m_full = re.match(r"^\d{4}-\d{2}-\d{2}-(\d+)$", bid)
            if m_full:
                norm_batch_ids.add(f"B{m_full.group(1)}")
            m_flex = re.match(r"^P(\d{6,})$", bid)
            if m_flex:
                norm_batch_ids.add(f"P{m_flex.group(1)[-4:]}")

        from ehk_contracts import batch_matches_filename_token

        def _scan_printed(use_ch_filter: bool) -> list[tuple[Path, dict[str, Any], int]]:
            hits: list[tuple[Path, dict[str, Any], int]] = []
            for p in sorted(pr_dir.glob("*.pdf"), key=lambda x: x.stat().st_mtime, reverse=True):
                if not p.is_file() or p.stat().st_size == 0:
                    continue
                if p.name.upper().startswith("REPRINT_"):
                    continue
                meta = _parse_pdf_filename(p.name)
                code_up = str(meta.get("code") or meta.get("batch_code") or "").strip().upper()
                ch_up = str(meta.get("channel") or "").strip().upper()
                kind_low = str(meta.get("kind") or "").strip().lower()
                if use_ch_filter and channel_filter and channel_filter != "ALL" and ch_up != channel_filter:
                    continue
                batch_match = any(
                    bid == code_up or batch_matches_filename_token(bid, p.name)
                    for bid in norm_batch_ids
                )
                if not batch_match:
                    continue
                if kind_low not in allowed_kinds:
                    continue
                pgs = _pdf_page_count(p)
                hits.append((p, meta, pgs))
            return hits

        matched_files = _scan_printed(use_ch_filter=True)
        # Fallback when Reprint Picker passes a stale/default channel (e.g. "DF" for a Flex P-picklist).
        if not matched_files and channel_filter and channel_filter != "ALL":
            matched_files = _scan_printed(use_ch_filter=False)

        if not matched_files:
            return {"ok": False, "action": "reprint_batches", "error": "No matching printed PDFs found", "batches": sorted(norm_batch_ids), "printed": []}

        total_pages = sum(pg for _, _, pg in matched_files)
        names = [p.name for p, _, _ in matched_files]
        printed_results: list[dict[str, Any]] = []
        cfg_printers: dict[str, Any] = {}
        try:
            cfg_printers = load_print_config() or {}
        except Exception:
            cfg_printers = {}
        eff_lbl = label_printer or str(cfg_printers.get("label_printer") or DEFAULT_LABEL_PRINTER)
        eff_inv = invoice_printer or str(cfg_printers.get("invoice_printer") or DEFAULT_INVOICE_PRINTER)
        eff_sm = (
            mrp_printer
            or str(cfg_printers.get("df_small_label_printer") or cfg_printers.get("mrp_printer") or "")
            or DEFAULT_DF_SMALL_LABEL_PRINTER
        )
        eff_lg = (
            df_large_label_printer
            or str(cfg_printers.get("df_large_label_printer") or "")
            or DEFAULT_DF_LARGE_LABEL_PRINTER
        )
        for p, meta, pgs in matched_files:
            kind_low = str(meta.get("kind") or "").lower()
            is_inv = kind_low in ("invoice", "invoices")
            is_sm = kind_low in ("small_mrp", "mrp", "mrp_small")
            is_lg = kind_low in ("large_mrp", "mrpa5", "mrp_a5")
            target_printer = (
                eff_inv if is_inv
                else (eff_sm if is_sm else (eff_lg if is_lg else (eff_lbl or printer)))
            )
            if not dry_run:
                res = print_items_on_pc(
                    date_str,
                    [p.name],
                    printer_name=target_printer or printer,
                    label_printer=eff_lbl,
                    invoice_printer=eff_inv,
                    mrp_printer=eff_sm,
                    df_small_label_printer=eff_sm,
                    df_large_label_printer=eff_lg,
                    label_settings=label_settings,
                    invoice_settings=invoice_settings,
                    df_small_label_settings=df_small_label_settings,
                    df_large_label_settings=df_large_label_settings,
                    auto_move_printed=False,
                    allow_duplicates=True,
                    source_dir=pr_dir,
                )
            else:
                res = {"dry_run": True, "file": p.name, "pages": pgs}
            printed_results.append({"file": p.name, "pages": pgs, "kind": kind_low, "result": res})

        if not dry_run:
            _append_print_log(date_str, {
                "action": "REPRINT",
                "source_print_id": source_print_id or None,
                "files": names,
                "batch_ids": batch_ids,
                "batches": batch_ids,
                "doc_types": doc_types_raw,
                "pages": total_pages,
                "printer": eff_lbl or eff_inv or printer or "default",
                "status": "ok",
                "user": str(params.get("requested_by") or "portal"),
                "requested_by": str(params.get("requested_by") or "portal"),
            })
        return {
            "ok": True,
            "action": "reprint_batches",
            "dry_run": dry_run,
            "files": names,
            "batch_ids": batch_ids,
            "batches": batch_ids,
            "doc_types": doc_types_raw,
            "pages": total_pages,
            "printed": printed_results,
        }
    if action == "printer_prefs":
        return open_printer_preferences(printer or label_printer or invoice_printer)
    if action in ("reprint_df_order", "reprint_order"):
        oid_input = params.get("order_ids") if isinstance(params.get("order_ids"), list) else str(params.get("order_id") or "")
        res = reprint_order(
            date_str,
            oid_input,
            docs=params.get("docs") if isinstance(params.get("docs"), list) else None,
            df_small_label_printer=str(params.get("df_small_label_printer") or params.get("mrp_printer") or ""),
            df_large_label_printer=str(params.get("df_large_label_printer") or ""),
            label_printer=label_printer,
            invoice_printer=invoice_printer,
            print_now=params.get("print_now", True) is not False,
        )
        printed_list = list(res.get("printed_files") or [])
        if printed_list:
            page_checks = res.get("page_checks") or {}
            total_pages = sum(int((v or {}).get("pages") or 0) for v in page_checks.values())
            _append_print_log(date_str, {
                "action": "reprint",
                "user": str(params.get("requested_by") or ""),
                "engine": "RAW-TSPL" if any("MRP" in f and "A5" not in f for f in printed_list) else "SumatraPDF",
                "label_printer": str(params.get("df_small_label_printer") or params.get("mrp_printer") or label_printer or ""),
                "invoice_printer": str(params.get("df_large_label_printer") or invoice_printer or ""),
                "files": printed_list,
                "batch_ids": ["REPRINT"],
                "pages": total_pages,
                "order_ids": list(res.get("matched") or []),
                "auto_moved": [],
            })
        sync_print_queue_manifest(date_str, force=True)
        return res
    if action in ("generate_mrp", "mrp_fill_print", "mrp_reload_print"):
        from mrp_labels import (
            clear_missing_mrp_alert,
            format_mrp_pdf_filename,
            generate_df_mrp_for_invoice,
            generate_mrp_labels_pdf,
            load_missing_mrp_alerts,
            load_mrp_master_map,
            save_missing_mrp_alerts,
            save_mrp_master_entry,
        )

        mrp_printer = str(params.get("mrp_printer") or "").strip()
        mrp_fmt = str(params.get("mrp_format") or "small").strip().lower()
        batch_id = str(params.get("batch_id") or "1").strip()
        tp_dir, _, _ = _get_day_dirs(date_str)
        tp_dir.mkdir(parents=True, exist_ok=True)

        if action == "generate_mrp":
            channel = str(params.get("channel") or "DF").strip()
            inv_file = str(params.get("invoice_file") or (files[0] if files else "")).strip()
            inv_path = _safe_resolve_pdf(tp_dir, inv_file)
            if inv_path is None:
                return {"ok": False, "error": f"Invoice PDF not found: {inv_file}"}
            gen = generate_df_mrp_for_invoice(inv_path, tp_dir, channel=channel, batch_code=batch_id, fmt=mrp_fmt)
            if gen.get("missing_items"):
                existing = load_missing_mrp_alerts(date_str)
                seen = {(str(a.get("batch_id") or ""), str(a.get("asin") or "").upper()) for a in existing}
                for mi in gen["missing_items"]:
                    key = (batch_id, str(mi.get("asin") or "").upper())
                    if key not in seen:
                        existing.append({**mi, "batch_id": batch_id, "mrp_format": mrp_fmt, "detected_at": _now_ist().isoformat()})
                        seen.add(key)
                save_missing_mrp_alerts(date_str, existing)
            sync_print_queue_manifest(date_str, force=True)
            return gen

        asin = str(params.get("asin") or "").strip().upper()
        qty = max(1, int(params.get("qty") or 1))
        order_id = str(params.get("order_id") or "").strip()
        if action == "mrp_fill_print":
            save_res = save_mrp_master_entry(
                {
                    "asin": asin,
                    "merchant_sku": params.get("merchant_sku") or "",
                    "mrp": params.get("mrp") or 0,
                    "title": params.get("title") or "",
                    "fnsku": params.get("fnsku") or "",
                },
                updated_by=actor,
            )
            entry = save_res["entry"]
        else:
            mmap = load_mrp_master_map()
            entry = mmap.get(asin)
            if entry is None:
                return {"ok": False, "error": f"ASIN {asin} still not found in LABEL SHEET - RKW.xls"}
            save_res = {"ok": True, "excel_synced": True, "excel_sync_pending": False}

        labels_list = [{**entry, "order_id": order_id} for _ in range(qty)]
        fname = format_mrp_pdf_filename(qty, batch_id, fmt=mrp_fmt)
        out_path = generate_mrp_labels_pdf(labels_list, tp_dir / fname, fmt=mrp_fmt)
        remaining_alerts = clear_missing_mrp_alert(date_str, asin=asin, batch_id=batch_id)
        print_res: dict[str, Any] = {}
        if os.name == "nt" and params.get("print_now", True):
            print_res = print_items_on_pc(
                date_str,
                [fname],
                printer_name=printer,
                label_printer=label_printer,
                invoice_printer=invoice_printer,
                mrp_printer=mrp_printer,
                df_small_label_printer=mrp_printer,
                df_large_label_printer=df_large_label_printer,
                df_small_label_settings=df_small_label_settings,
                df_large_label_settings=df_large_label_settings,
                auto_move_printed=auto_move_printed,
            )
        sync_print_queue_manifest(date_str, force=True)
        return {
            "ok": True,
            "action": action,
            "file_name": fname,
            "pdf_path": str(out_path),
            "remaining_alerts": remaining_alerts,
            "save_result": save_res,
            "print_result": print_res,
        }
    if action == "print":
        tp_dir, _, _ = _get_day_dirs(date_str)
        bmap = build_short_to_full_batch_map(date_str)
        oids = []
        pgs = 0
        batch_ids: list[str] = []
        for fn in files:
            sp = _safe_resolve_pdf(tp_dir, fn)
            if sp is not None:
                pgs += _pdf_page_count(sp)
                meta = _parse_pdf_filename(sp.name)
                for bid in resolve_full_batch_ids(meta.get("code") or "", meta.get("channel") or "", date_str, batch_map=bmap):
                    if bid not in batch_ids:
                        batch_ids.append(bid)
                for oid in _extract_order_ids_from_pdf(sp):
                    if oid not in oids:
                        oids.append(oid)
        res = print_items_on_pc(
            date_str,
            files,
            printer_name=printer,
            label_printer=label_printer,
            invoice_printer=invoice_printer,
            mrp_printer=mrp_printer,
            df_small_label_printer=mrp_printer,
            df_large_label_printer=df_large_label_printer,
            label_settings=label_settings,
            invoice_settings=invoice_settings,
            df_small_label_settings=df_small_label_settings,
            df_large_label_settings=df_large_label_settings,
            auto_move_printed=auto_move_printed,
        )
        _append_print_log(date_str, {
            "action": "print",
            "user": actor,
            "engine": res.get("engine"),
            "label_printer": res.get("label_printer"),
            "invoice_printer": res.get("invoice_printer"),
            "mrp_printer": mrp_printer or res.get("mrp_printer") or "",
            "paper_label": (label_settings or {}).get("paper") or DEFAULT_LABEL_SETTINGS["paper"],
            "paper_invoice": (invoice_settings or {}).get("paper") or DEFAULT_INVOICE_SETTINGS["paper"],
            "files": res.get("printed") or files,
            "batch_ids": batch_ids,
            "pages": pgs,
            "order_ids": oids[:200],
            "auto_moved": res.get("auto_moved") or [],
        })
        return res
    raise ValueError(f"Unsupported print_action: {action!r}")


if __name__ == "__main__":
    from amazon_session_store import load_office_env

    load_office_env(SCRAPER_DIR.parent / ".env")
    res = sync_print_queue_manifest(force=True)
    print(json.dumps(res.get("manifest"), indent=2, ensure_ascii=False))

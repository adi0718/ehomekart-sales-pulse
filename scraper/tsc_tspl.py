"""Raw TSPL2 printing for 50x25mm small MRP labels on TSC DA310* thermal printers.

Bypasses Windows driver stock/DEVMODE defaults (which often remain stuck at 4x6 in /
104.1x152.4mm and cause SumatraPDF `-print-settings noscale` to center 50x25mm labels
into blank margins). Matches BarTender's direct RAW TSPL2 output.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def is_tsc_da310_printer(printer_name: str) -> bool:
    """Return True if printer_name targets a TSC DA310 thermal printer queue."""
    return "tsc da310" in str(printer_name or "").strip().lower()


def should_use_raw_tspl(kind: str, printer_name: str) -> bool:
    """Strictly gate raw TSPL to small MRP labels (50x25mm) on TSC DA310* printers."""
    return str(kind or "").strip().lower() in ("mrp_small", "small_mrp") and is_tsc_da310_printer(printer_name)


def is_small_mrp_page_size(width_mm: float, height_mm: float) -> bool:
    """Return True when a PDF page matches the physical ~50x25mm small MRP sticker."""
    return (40.0 <= float(width_mm) <= 60.0) and (18.0 <= float(height_mm) <= 32.0)


def _fmt_mm(val: float) -> str:
    f = float(val)
    if abs(f - round(f)) < 1e-6:
        return str(int(round(f)))
    return f"{f:.1f}"


def grayscale_to_tspl_bitmap(
    gray_bytes: bytes,
    width_dots: int,
    height_dots: int,
    *,
    threshold: int = 180,
) -> tuple[int, bytes]:
    """Convert 8-bit grayscale row-major pixels to TSPL2 1-bit packed bytes.

    In TSPL2 BITMAP mode=0 (OVERWRITE): bit 0 = black (burn), bit 1 = white (no burn).
    Right-edge padding bits remain 1 (0xFF) so margins never print black bars.
    """
    w = int(width_dots)
    h = int(height_dots)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid bitmap dimensions: {w}x{h}")
    expected = w * h
    if len(gray_bytes) < expected:
        raise ValueError(f"Grayscale buffer too short: got {len(gray_bytes)}, expected {expected}")

    width_bytes = (w + 7) // 8
    out = bytearray(b"\xFF" * (width_bytes * h))
    thr = int(threshold)

    for y in range(h):
        row_in = y * w
        row_out = y * width_bytes
        for x in range(w):
            if gray_bytes[row_in + x] < thr:
                out[row_out + (x >> 3)] &= ~(0x80 >> (x & 7))
    return width_bytes, bytes(out)


def build_tspl_for_page(
    width_dots: int,
    height_dots: int,
    width_bytes: int,
    raw_bytes: bytes,
    *,
    width_mm: float = 50.0,
    height_mm: float = 25.0,
    gap_mm: float = 2.0,
    direction: int = 1,
    density: int = 8,
    copies: int = 1,
) -> bytes:
    """Build a single-label raw TSPL2 command buffer with explicit 50x25mm stock."""
    if len(raw_bytes) != int(width_bytes) * int(height_dots):
        raise ValueError(
            f"Bitmap byte length mismatch: got {len(raw_bytes)}, expected {int(width_bytes) * int(height_dots)}"
        )
    c = max(1, min(20, int(copies or 1)))
    d = max(0, min(15, int(density)))
    direc = 1 if int(direction) else 0
    header = (
        f"SIZE {_fmt_mm(width_mm)} mm, {_fmt_mm(height_mm)} mm\r\n"
        f"GAP {_fmt_mm(gap_mm)} mm, 0 mm\r\n"
        f"DIRECTION {direc}\r\n"
        f"DENSITY {d}\r\n"
        f"CLS\r\n"
        f"BITMAP 0,0,{int(width_bytes)},{int(height_dots)},0,"
    ).encode("ascii")
    footer = f"\r\nPRINT 1,{c}\r\n".encode("ascii")
    return header + raw_bytes + footer


def _read_env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except Exception:
        return default


def _read_env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except Exception:
        return default


def render_pdf_to_tspl_bytes(
    pdf_path: str | Path,
    *,
    dpi: int | None = None,
    gap_mm: float | None = None,
    direction: int | None = None,
    density: int | None = None,
    threshold: int | None = None,
    copies: int = 1,
    page_indices: list[int] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Render one or more ~50x25mm PDF pages to raw TSPL2 bytes."""
    try:
        import pymupdf as fitz  # type: ignore
    except Exception:
        import fitz  # type: ignore

    eff_dpi = int(dpi if dpi is not None else _read_env_int("TSPL_DPI", 300))
    eff_gap = float(gap_mm if gap_mm is not None else _read_env_float("TSPL_GAP_MM", 2.0))
    eff_dir = int(direction if direction is not None else _read_env_int("TSPL_DIRECTION", 1))
    eff_density = int(density if density is not None else _read_env_int("TSPL_DENSITY", 8))
    eff_thr = int(threshold if threshold is not None else _read_env_int("TSPL_THRESHOLD", 180))

    p = Path(pdf_path)
    doc = fitz.open(str(p))
    try:
        if len(doc) == 0:
            raise ValueError(f"PDF has no pages: {p}")
        indices = list(range(len(doc))) if page_indices is None else [int(i) for i in page_indices]
        if not indices:
            raise ValueError("No page indices requested for TSPL render")

        chunks: list[bytes] = []
        last_w_dots = 0
        last_h_dots = 0
        last_w_bytes = 0
        for idx in indices:
            if idx < 0 or idx >= len(doc):
                raise IndexError(f"Page index {idx} out of range for {p.name} (pages={len(doc)})")
            pg = doc[idx]
            w_mm = pg.rect.width * 25.4 / 72.0
            h_mm = pg.rect.height * 25.4 / 72.0
            if not is_small_mrp_page_size(w_mm, h_mm):
                raise ValueError(
                    f"Refusing raw TSPL for non-50x25mm page {idx} in {p.name}: {w_mm:.1f}x{h_mm:.1f}mm"
                )
            pix = pg.get_pixmap(dpi=eff_dpi, colorspace=fitz.csGRAY, alpha=False)
            w_bytes, raw_bits = grayscale_to_tspl_bitmap(
                pix.samples,
                pix.width,
                pix.height,
                threshold=eff_thr,
            )
            chunks.append(
                build_tspl_for_page(
                    pix.width,
                    pix.height,
                    w_bytes,
                    raw_bits,
                    width_mm=50.0,
                    height_mm=25.0,
                    gap_mm=eff_gap,
                    direction=eff_dir,
                    density=eff_density,
                    copies=copies,
                )
            )
            last_w_dots = pix.width
            last_h_dots = pix.height
            last_w_bytes = w_bytes

        payload = b"".join(chunks)
        meta = {
            "pages": len(indices),
            "bytes": len(payload),
            "dpi": eff_dpi,
            "gap_mm": eff_gap,
            "direction": eff_dir,
            "density": eff_density,
            "width_dots": last_w_dots,
            "height_dots": last_h_dots,
            "width_bytes": last_w_bytes,
        }
        return payload, meta
    finally:
        doc.close()


def print_raw_tspl(
    printer_name: str,
    payload: bytes,
    *,
    doc_name: str = "eHomeKart MRP",
) -> dict[str, Any]:
    """Send raw TSPL2 bytes directly to the exact named Windows printer via win32print."""
    import win32print  # type: ignore

    exact_name = str(printer_name or "").strip()
    if not exact_name:
        raise ValueError("printer_name must not be empty")
    if not payload:
        raise ValueError("TSPL payload is empty")

    hprinter = win32print.OpenPrinter(exact_name)
    try:
        job_id = win32print.StartDocPrinter(hprinter, 1, (doc_name, None, "RAW"))
        try:
            win32print.StartPagePrinter(hprinter)
            try:
                written = win32print.WritePrinter(hprinter, payload)
            finally:
                win32print.EndPagePrinter(hprinter)
        finally:
            win32print.EndDocPrinter(hprinter)
        return {
            "ok": True,
            "printer": exact_name,
            "job_id": job_id,
            "bytes_written": int(written),
        }
    finally:
        win32print.ClosePrinter(hprinter)


def print_pdf_small_mrp_tspl(
    pdf_path: str | Path,
    printer_name: str,
    *,
    copies: int = 1,
    page_indices: list[int] | None = None,
    doc_name: str = "eHomeKart MRP",
    **render_kwargs: Any,
) -> dict[str, Any]:
    """Render a 50x25mm small MRP PDF and send raw TSPL2 to exact TSC DA310* printer."""
    payload, meta = render_pdf_to_tspl_bytes(
        pdf_path,
        copies=copies,
        page_indices=page_indices,
        **render_kwargs,
    )
    res = print_raw_tspl(printer_name, payload, doc_name=doc_name)
    res.update(meta)
    return res

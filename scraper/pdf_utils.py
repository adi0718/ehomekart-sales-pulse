"""
pdf_utils.py - Vector PDF post-processing helpers using PyMuPDF (fitz).

Compacts Amazon / OMSGuru Tax Invoices where a trailing Page 2 only holds an
orphan footer block (`Authorized Signatory`, `Whether tax is payable under reverse
charge`, `Payment Transaction ID`, `Amount in Words`, or repeated `Page 2 of 2`
boilerplate) onto 1 crisp A4 page before saving to TO_PRINT/.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

_TOP_HEADER_RE = re.compile(
    r"(?:Tax\s+Invoice/Bill\s+of\s+Supply/Cash\s+Memo|Duplicate\s+for\s+Transporter|Original\s+for\s+Recipient|Triplicate\s+for\s+Supplier)",
    re.I,
)
_BOTTOM_BOILERPLATE_RE = re.compile(
    r"(?:\*ASSPL-Amazon|Customers\s+desirous\s+of\s+availing\s+input\s+GST|not\s+a\s+demand\s+for\s+payment|\bPage\s+\d+\s+of\s+\d+\b)",
    re.I,
)
_NEW_INVOICE_MARKERS = (
    "order number:",
    "order number :",
    "invoice number:",
    "invoice number :",
    "billing address",
    "shipping address",
    "sl. no",
)
_SPILL_HINT_RE = re.compile(
    r"(?:authorized\s+signatory|reverse\s+charge|for\s+[a-z0-9 .,&-]+private\s+limited|payment\s+transaction\s+id|amount\s+in\s+words)",
    re.I,
)


def _page_is_tax_invoice(text: str) -> bool:
    low = (text or "").lower()
    return ("tax invoice" in low) or ("invoice number" in low) or ("amount in words" in low)


def _starts_new_invoice(text: str) -> bool:
    low = (text or "").lower()
    return any(tok in low for tok in _NEW_INVOICE_MARKERS)


def _union_rects(rects: list[Any], fitz_mod: Any) -> Any | None:
    res = None
    for r in rects:
        rr = fitz_mod.Rect(r)
        if rr.is_empty or rr.width <= 0.5 or rr.height <= 0.5:
            continue
        res = rr if res is None else (res | rr)
    return res


def _is_top_header_block(rect: Any, text: str, page_h: float) -> bool:
    return rect.y1 <= max(68.0, page_h * 0.085) and (
        bool(_TOP_HEADER_RE.search(text)) or len(text.strip()) <= 3
    )


def _is_bottom_boilerplate_block(rect: Any, text: str, page_h: float) -> bool:
    return rect.y0 >= page_h * 0.86 and bool(_BOTTOM_BOILERPLATE_RE.search(text))


def _page1_bboxes(page: Any, fitz_mod: Any) -> tuple[Any | None, Any | None]:
    """Return (main_body_bbox, disclaimer_bbox_without_page_num) on Page i."""
    page_rect = page.rect
    h = float(page_rect.height)
    main_rects: list[Any] = []
    disc_rects: list[Any] = []

    for b in page.get_text("blocks"):
        r = fitz_mod.Rect(b[:4])
        txt = (b[4] or "").strip() if len(b) > 4 else ""
        if not txt and b[6] == 0:
            continue
        if _is_bottom_boilerplate_block(r, txt, h):
            if not re.fullmatch(r"Page\s+\d+\s+of\s+\d+", txt, re.I):
                disc_rects.append(r)
        else:
            main_rects.append(r)

    for im in page.get_image_info(xrefs=False):
        r = fitz_mod.Rect(im["bbox"])
        if r.y0 < h * 0.86:
            main_rects.append(r)

    for dr in page.get_drawings():
        r = dr.get("rect")
        if r is not None:
            rr = fitz_mod.Rect(r)
            if rr.y0 < h * 0.86:
                main_rects.append(rr)

    main_box = _union_rects(main_rects, fitz_mod)
    disc_box = _union_rects(disc_rects, fitz_mod)
    if main_box is not None:
        main_box = (main_box + (-2.0, -2.0, 2.0, 2.0)) & page_rect
    if disc_box is not None:
        disc_box = (disc_box + (-2.0, -2.0, 2.0, 2.0)) & page_rect
    return main_box, disc_box


def _orphan_page2_bbox(page: Any, fitz_mod: Any) -> tuple[bool, Any | None]:
    """
    Determine whether Page i+1 is an orphan trailing footer (excluding repeated header/footer boilerplate)
    and return (is_orphan, tight_footer_bbox_or_None).
    """
    txt = page.get_text("text") or ""
    if _starts_new_invoice(txt):
        return False, None

    page_rect = page.rect
    h = float(page_rect.height)
    body_rects: list[Any] = []
    body_texts: list[str] = []

    for b in page.get_text("blocks"):
        r = fitz_mod.Rect(b[:4])
        bt = (b[4] or "").strip() if len(b) > 4 else ""
        if not bt and b[6] == 0:
            continue
        if _is_top_header_block(r, bt, h):
            continue
        if _is_bottom_boilerplate_block(r, bt, h):
            continue
        body_rects.append(r)
        if bt:
            body_texts.append(bt)

    for im in page.get_image_info(xrefs=False):
        r = fitz_mod.Rect(im["bbox"])
        # Skip repeated amazon.in logo in top header band; keep signature images
        if r.y0 < 56.0 and r.y1 <= 72.0:
            continue
        if r.y0 >= h * 0.86:
            continue
        body_rects.append(r)

    for dr in page.get_drawings():
        r = dr.get("rect")
        if r is None:
            continue
        rr = fitz_mod.Rect(r)
        if rr.y0 >= 48.0 and rr.y1 <= h * 0.86:
            body_rects.append(rr)

    if not body_rects:
        # Pure boilerplate Page 2 of 2 (all real content already fit on Page 1)
        return True, None

    bbox = _union_rects(body_rects, fitz_mod)
    if bbox is None:
        return True, None

    combined_body = " ".join(body_texts)
    rel_h = bbox.height / max(1.0, h)
    if rel_h < 0.28 or (rel_h < 0.35 and _SPILL_HINT_RE.search(combined_body)):
        padded = (bbox + (-3.0, -3.0, 3.0, 3.0)) & page_rect
        return True, padded

    return False, None


def compact_orphan_invoice_pages(pdf_path: str | Path) -> dict[str, Any]:
    """
    Compact any Tax Invoice + orphan trailing Page 2 pair onto 1 clean A4 page using vector show_pdf_page().
    Atomically replaces `pdf_path` only when >= 1 orphan pair is compacted.
    """
    path = Path(pdf_path)
    stats: dict[str, Any] = {
        "path": str(path),
        "available": False,
        "original_pages": 0,
        "final_pages": 0,
        "compacted_pairs": 0,
    }
    if not path.exists() or path.suffix.lower() != ".pdf":
        return stats

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
    except Exception:
        return stats

    stats["available"] = True
    src = fitz.open(str(path))
    out = fitz.open()
    tmp_path = path.with_name(f".{path.stem}.compact.tmp.pdf")

    try:
        n_pages = len(src)
        stats["original_pages"] = n_pages
        i = 0
        while i < n_pages:
            p1 = src[i]
            if i + 1 < n_pages and _page_is_tax_invoice(p1.get_text("text") or ""):
                p2 = src[i + 1]
                is_orphan, bbox2 = _orphan_page2_bbox(p2, fitz)
                if is_orphan:
                    bbox1, disc1 = _page1_bboxes(p1, fitz)
                    if bbox1 is not None:
                        a4_w = float(p1.rect.width) if p1.rect.width > 100 else 595.28
                        a4_h = float(p1.rect.height) if p1.rect.height > 100 else 841.88
                        margin = 18.0
                        gap = 8.0
                        usable_w = a4_w - 2 * margin
                        usable_h = a4_h - 2 * margin

                        h2 = float(bbox2.height) if bbox2 is not None else 0.0
                        h_disc = float(disc1.height) if disc1 is not None else 0.0
                        gaps_total = (gap if bbox2 is not None else 0.0) + (gap if disc1 is not None else 0.0)

                        natural_total_h = float(bbox1.height) + h2 + h_disc + gaps_total
                        scale_h = (usable_h - gaps_total) / max(1.0, float(bbox1.height) + h2 + h_disc)
                        max_src_w = max(
                            float(bbox1.width),
                            float(bbox2.width) if bbox2 is not None else 0.0,
                            float(disc1.width) if disc1 is not None else 0.0,
                        )
                        scale_w = usable_w / max(1.0, max_src_w)
                        scale = min(1.0, scale_h, scale_w)

                        # Keep readable scale >= 0.85x; fall back to uncompacted copy if it wouldn't fit safely
                        if natural_total_h <= usable_h or scale >= 0.85:
                            out_page = out.new_page(width=a4_w, height=a4_h)
                            y_cursor = margin

                            dest1 = fitz.Rect(
                                margin,
                                y_cursor,
                                margin + float(bbox1.width) * scale,
                                y_cursor + float(bbox1.height) * scale,
                            )
                            out_page.show_pdf_page(dest1, src, i, clip=bbox1)
                            y_cursor = dest1.y1

                            if bbox2 is not None:
                                y_cursor += gap
                                x2_off = margin + max(0.0, float(bbox2.x0) - float(bbox1.x0)) * scale
                                x2_right = min(a4_w - margin, x2_off + float(bbox2.width) * scale)
                                dest2 = fitz.Rect(
                                    x2_off,
                                    y_cursor,
                                    x2_right,
                                    y_cursor + float(bbox2.height) * scale,
                                )
                                out_page.show_pdf_page(dest2, src, i + 1, clip=bbox2)
                                y_cursor = dest2.y1

                            if disc1 is not None:
                                disc_y = max(y_cursor + gap, a4_h - margin - float(disc1.height) * scale)
                                disc_w = float(disc1.width) * scale
                                disc_x = max(margin, (a4_w - disc_w) / 2.0)
                                dest_d = fitz.Rect(
                                    disc_x,
                                    disc_y,
                                    min(a4_w - margin, disc_x + disc_w),
                                    min(a4_h - margin, disc_y + float(disc1.height) * scale),
                                )
                                out_page.show_pdf_page(dest_d, src, i, clip=disc1)

                            stats["compacted_pairs"] += 1
                            i += 2
                            continue

            out.insert_pdf(src, from_page=i, to_page=i)
            i += 1

        stats["final_pages"] = len(out)
        if stats["compacted_pairs"] > 0 and len(out) > 0:
            out.save(str(tmp_path), garbage=3, deflate=True)
            out.close()
            src.close()
            os.replace(str(tmp_path), str(path))
            print(
                f"[PDF] Compacted {stats['compacted_pairs']} orphan invoice page(s) in {path.name} "
                f"({stats['original_pages']} -> {stats['final_pages']} pages)"
            )
            return stats
    finally:
        try:
            out.close()
        except Exception:
            pass
        try:
            src.close()
        except Exception:
            pass
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass

    return stats


def filter_firstcry_invoices(pdf_path: str | Path) -> dict[str, Any]:
    """
    Drop generic OMSGuru non-QR FirstCry invoice pages and keep ONLY FirstCry portal invoices (with QR).
    Safety guard: never leaves a 0-page PDF (skips filtering if 0 pages would remain).
    """
    path = Path(pdf_path)
    stats: dict[str, Any] = {
        "path": str(path),
        "available": False,
        "original_pages": 0,
        "final_pages": 0,
        "dropped_pages": 0,
    }
    if not path.exists() or path.suffix.lower() != ".pdf":
        return stats

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
    except Exception:
        return stats

    stats["available"] = True
    src = fitz.open(str(path))
    out = fitz.open()
    tmp_path = path.with_name(f".{path.stem}.fcfilter.tmp.pdf")

    try:
        n_pages = len(src)
        stats["original_pages"] = n_pages
        keep_indices: list[int] = []
        drop_indices: list[int] = []
        for idx in range(n_pages):
            txt = src[idx].get_text("text") or ""
            is_omsguru_generic = (
                "Tax Invoice/Bill of Supply/Cash Memo" in txt
                and "Portal:" in txt
                and "FirstCry" in txt
                and "Dispatch Through:" in txt
            )
            if is_omsguru_generic:
                drop_indices.append(idx)
            else:
                keep_indices.append(idx)

        if not drop_indices or not keep_indices:
            stats["final_pages"] = n_pages
            return stats

        for idx in keep_indices:
            out.insert_pdf(src, from_page=idx, to_page=idx)

        stats["dropped_pages"] = len(drop_indices)
        stats["final_pages"] = len(out)
        out.save(str(tmp_path), garbage=3, deflate=True)
        out.close()
        src.close()
        os.replace(str(tmp_path), str(path))
        print(
            f"[PDF] Dropped {stats['dropped_pages']} non-QR FirstCry invoice page(s) in {path.name} "
            f"({stats['original_pages']} -> {stats['final_pages']} pages)"
        )
        return stats
    finally:
        try:
            out.close()
        except Exception:
            pass
        try:
            src.close()
        except Exception:
            pass
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


from datetime import datetime, timedelta, timezone

_IST = timezone(timedelta(hours=5, minutes=30))
_CHANNEL_SORT_ORDER = ("amazon_flex", "flex", "amazon_df", "df", "firstcry", "fc", "flipkart", "fk")


def _channel_rank(filename: str) -> tuple[int, str]:
    low = filename.lower()
    for idx, tok in enumerate(_CHANNEL_SORT_ORDER):
        if f"_{tok}_" in low or low.startswith(f"{tok}_"):
            return idx, low
    return len(_CHANNEL_SORT_ORDER), low


def _channel_code(filename: str) -> str:
    low = filename.lower()
    if "amazon_flex" in low or "_flex_" in low or low.startswith("flex_"):
        return "FLEX"
    if "amazon_df" in low or "_df_" in low or low.startswith("df_"):
        return "DF"
    if "flipkart" in low or "_fk_" in low or low.startswith("fk_"):
        return "FK"
    if "firstcry" in low or "_fc_" in low or low.startswith("fc_"):
        return "FC"
    return "OTHER"


def _merge_bucket_to_pdf(
    fitz_mod: Any,
    tp_dir: Path,
    files: list[Path],
    *,
    ts_prefix: str,
    kind_label: str,
    is_flex: bool,
    cleanup_patterns: tuple[str, ...],
    name_counts: dict[str, int] | None = None,
) -> tuple[str | None, int, dict[str, int]]:
    if not files:
        return None, 0, {}
    counts: dict[str, int] = {}
    merged = fitz_mod.open()
    tmp_path: Path | None = None
    try:
        for f in files:
            ch = _channel_code(f.name)
            try:
                sub = fitz_mod.open(str(f))
                pg = len(sub)
                merged.insert_pdf(sub)
                sub.close()
                if pg > 0:
                    counts[ch] = counts.get(ch, 0) + pg
            except Exception as exc:
                print(f"[WARN] Skipping unreadable PDF {f.name} in master merge: {exc}")
        pg_cnt = len(merged)
        if pg_cnt <= 0:
            return None, 0, counts

        label_counts = name_counts if name_counts else counts
        if is_flex:
            flex_n = label_counts.get("FLEX", pg_cnt)
            out_name = f"{ts_prefix}_FLEX_{kind_label}_{flex_n}.pdf"
        else:
            order = ("DF", "FK", "FC", "OTHER")
            parts = [f"{code}{label_counts[code]}" for code in order if label_counts.get(code, 0) > 0]
            tag = "_".join(parts) if parts else str(pg_cnt)
            out_name = f"{ts_prefix}_{kind_label}_{tag}.pdf"

        out_path = tp_dir / out_name
        tmp_path = tp_dir / f".{out_name}.tmp.pdf"
        merged.save(str(tmp_path), garbage=3, deflate=True)
        merged.close()
        os.replace(str(tmp_path), str(out_path))

        # Remove older generated master PDFs in TO_PRINT/ root so staff never print stale copies
        for pat in cleanup_patterns:
            for old in tp_dir.glob(pat):
                if old.resolve() != out_path.resolve() and not old.name.startswith("."):
                    if not is_flex and "_FLEX_" in old.name.upper():
                        continue
                    try:
                        old.unlink()
                    except Exception:
                        pass

        print(f"[PDF] Master {out_name}: {pg_cnt} page(s) from {len(files)} file(s) {label_counts}")
        return str(out_path), pg_cnt, counts
    finally:
        try:
            merged.close()
        except Exception:
            pass
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def rebuild_master_print_pdfs(to_print_dir: str | Path, date_str: str) -> dict[str, Any]:
    """
    Merge channel PDFs in `<to_print_dir>/BY_CHANNEL/` into separate print-ready master files,
    using unique label counts per channel (labels are 1-per-order) for naming:
      - Non-Flex channels clubbed (DF, FK, FC):
          `<date>_<HH-MM>_LABELS_DF<n>_FK<n>_FC<n>.pdf`
          `<date>_<HH-MM>_INVOICES_DF<n>_FK<n>_FC<n>.pdf`
      - Seller Flex separate:
          `<date>_<HH-MM>_FLEX_LABELS_<n>.pdf`
          `<date>_<HH-MM>_FLEX_INVOICES_<n>.pdf`
    Written atomically via `.tmp.pdf` -> `os.replace`. Removes older master PDFs for the same date.
    """
    tp_dir = Path(to_print_dir)
    by_ch = tp_dir / "BY_CHANNEL"
    res: dict[str, Any] = {
        "labels_path": None,
        "labels_pages": 0,
        "invoices_path": None,
        "invoices_pages": 0,
        "flex_labels_path": None,
        "flex_labels_pages": 0,
        "flex_invoices_path": None,
        "flex_invoices_pages": 0,
    }
    if not by_ch.exists():
        return res

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
    except Exception:
        return res

    def _is_master_or_merged(name: str) -> bool:
        up = name.upper()
        return (
            up.startswith("ALL_SHIPPING_LABELS_")
            or up.startswith("ALL_INVOICES_")
            or up.startswith("MERGED_")
            or bool(re.match(r"^\d{4}-\d{2}-\d{2}_", name))
            or "_LABELS_" in up
            or "_INVOICES_" in up
        )

    pdfs = sorted(
        (p for p in by_ch.glob("*.pdf") if not _is_master_or_merged(p.name)),
        key=lambda p: _channel_rank(p.name),
    )
    lbl_all = [p for p in pdfs if "label" in p.name.lower() and "invoice" not in p.name.lower()]
    inv_all = [p for p in pdfs if "invoice" in p.name.lower() and "label" not in p.name.lower()]

    flex_lbl = [p for p in lbl_all if _channel_code(p.name) == "FLEX"]
    other_lbl = [p for p in lbl_all if _channel_code(p.name) != "FLEX"]
    flex_inv = [p for p in inv_all if _channel_code(p.name) == "FLEX"]
    other_inv = [p for p in inv_all if _channel_code(p.name) != "FLEX"]

    ts_prefix = f"{date_str}_{datetime.now(_IST).strftime('%H-%M')}"

    # Build Labels first so Invoices reuse exact per-channel label counts (1 label = 1 order)
    other_lbl_path, other_lbl_pg, other_lbl_counts = _merge_bucket_to_pdf(
        fitz,
        tp_dir,
        other_lbl,
        ts_prefix=ts_prefix,
        kind_label="LABELS",
        is_flex=False,
        cleanup_patterns=(f"ALL_SHIPPING_LABELS_{date_str}.pdf", f"{date_str}_*_LABELS_*.pdf"),
    )
    res["labels_path"] = other_lbl_path
    res["labels_pages"] = other_lbl_pg

    other_inv_path, other_inv_pg, _ = _merge_bucket_to_pdf(
        fitz,
        tp_dir,
        other_inv,
        ts_prefix=ts_prefix,
        kind_label="INVOICES",
        is_flex=False,
        cleanup_patterns=(f"ALL_INVOICES_{date_str}.pdf", f"{date_str}_*_INVOICES_*.pdf"),
        name_counts=other_lbl_counts or None,
    )
    res["invoices_path"] = other_inv_path
    res["invoices_pages"] = other_inv_pg

    flex_lbl_path, flex_lbl_pg, flex_lbl_counts = _merge_bucket_to_pdf(
        fitz,
        tp_dir,
        flex_lbl,
        ts_prefix=ts_prefix,
        kind_label="LABELS",
        is_flex=True,
        cleanup_patterns=(f"{date_str}_*_FLEX_LABELS_*.pdf",),
    )
    res["flex_labels_path"] = flex_lbl_path
    res["flex_labels_pages"] = flex_lbl_pg

    flex_inv_path, flex_inv_pg, _ = _merge_bucket_to_pdf(
        fitz,
        tp_dir,
        flex_inv,
        ts_prefix=ts_prefix,
        kind_label="INVOICES",
        is_flex=True,
        cleanup_patterns=(f"{date_str}_*_FLEX_INVOICES_*.pdf",),
        name_counts=flex_lbl_counts or None,
    )
    res["flex_invoices_path"] = flex_inv_path
    res["flex_invoices_pages"] = flex_inv_pg
    return res

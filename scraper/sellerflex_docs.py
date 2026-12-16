"""
sellerflex_docs.py - Verify saved OMSGuru Shipping Labels & Invoices against Seller Flex
picklists and directly fetch missing Shipping Label / Invoice PDFs from Seller Flex
(/orders/details/<ShipmentID>) whenever OMSGuru has (Short X) or missing pages.
"""

from __future__ import annotations

import base64
import io
import os
import re
from pathlib import Path
from typing import Any

import requests
from playwright.sync_api import Page, sync_playwright

from amazon_session_store import (
    SELLERFLEX_OBJECT_NAME,
    close_portal_context,
    open_portal_context,
)
from drive_docs import save_channel_doc

SCRAPER_DIR = Path(__file__).resolve().parent
PICK_URL = "https://sellerflex.amazon.in/pick"
LABELARY_PDF_URL = "https://api.labelary.com/v1/printers/12dpmm/labels/4x6/"


def count_pdf_pages(pdf_bytes: bytes) -> int:
    """Count pages in PDF bytes using pypdf when present, with pure-Python fallback."""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        return 0
    try:
        from pypdf import PdfReader  # type: ignore

        return len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception:
        return len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", pdf_bytes))


def count_saved_docs(paths: list[Path]) -> dict[str, int]:
    """Sum Shipping Label pages and Invoice pages across saved files on disk."""
    label_pages = 0
    invoice_pages = 0
    for p in paths:
        if not p.exists():
            continue
        nm = p.name.lower()
        data = p.read_bytes()
        if p.suffix.lower() == ".pdf":
            pg_cnt = count_pdf_pages(data)
            if "shippinglabel" in nm:
                label_pages += pg_cnt
            elif "_invoices.pdf" in nm or "_invoice.pdf" in nm:
                invoice_pages += pg_cnt
        elif "shippingzpl" in nm and p.suffix.lower() == ".html":
            txt = data.decode("utf-8", errors="ignore")
            sheets = len(re.findall(r"Start of a new label-sheet", txt))
            if sheets > 0:
                label_pages += sheets
            else:
                xz = len(re.findall(r"\^XZ", txt))
                label_pages += max(1, xz // 2) if "^FO" in txt else 0
    return {"label_pages": label_pages, "invoice_pages": invoice_pages}


def _open_picklist_rows(page: Page, picklist_name: str) -> list[dict[str, str]]:
    """Find `picklist_name` in Completed or Active pick lists and return its table rows."""
    page.goto(PICK_URL, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_selector("text=Completed", timeout=15000)
    except Exception:
        page.reload(wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("text=Completed", timeout=15000)
        except Exception:
            pass
    page.wait_for_timeout(2000)
    if "signin" in page.url.lower() or page.locator("input[type='password']").count() > 0:
        raise RuntimeError("SELLERFLEX_AUTH_REQUIRED")

    for tab_label in ("Completed", "Active pick lists"):
        tab = page.get_by_text(tab_label, exact=False).first
        if tab.count() == 0:
            continue
        try:
            tab.click(timeout=5000)
            page.wait_for_timeout(1800)
        except Exception:
            continue

        sb = page.locator('input[placeholder*="Search" i], input[type="search"]').first
        if sb.count() > 0:
            try:
                sb.fill(picklist_name)
                sb.press("Enter")
                page.wait_for_timeout(1800)
            except Exception:
                pass

        link = page.locator(f'a:has-text("{picklist_name}"), button:has-text("{picklist_name}")').first
        if link.count() == 0:
            continue

        link.click(timeout=8000)
        page.wait_for_timeout(2200)
        raw_rows = page.evaluate(
            """() => Array.from(document.querySelectorAll('table tbody tr')).map(tr =>
              Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim())
            )"""
        )
        parsed: list[dict[str, str]] = []
        for cells in raw_rows:
            if len(cells) < 6:
                continue
            sid = ""
            sku = cells[3] if len(cells) > 3 else ""
            units = cells[6] if len(cells) > 6 else "1"
            status = cells[7] if len(cells) > 7 else ""
            for c in cells:
                if re.fullmatch(r"T[A-Za-z0-9]{7,12}", c.strip()):
                    sid = c.strip()
                    break
            if not sid and len(cells) > 5:
                sid = cells[5].strip()
            if sid:
                parsed.append({"shipment_id": sid, "sku": sku or "ITEM", "units": units, "status": status})
        if parsed:
            return parsed
    return []


def _zpl_to_pdf(zpl: str) -> bytes:
    resp = requests.post(
        LABELARY_PDF_URL,
        headers={"Accept": "application/pdf"},
        data=zpl.encode("utf-8"),
        timeout=30,
    )
    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
        return resp.content
    raise RuntimeError(f"Labelary HTTP {resp.status_code}")


def _safe_filename_part(val: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", val or "ITEM").strip("_") or "ITEM"


def fetch_missing_sellerflex_docs(
    *,
    picklist_name: str,
    oms_shipment_ids: set[str],
    oms_label_pages: int,
    oms_invoice_pages: int,
    channel_label: str,
    run_tag: str,
    date_ist: str,
    direct_missing_sids: set[str] | None = None,
) -> dict[str, Any]:
    """
    Compare picklist orders on Seller Flex against OMSGuru's packed orders & PDF pages,
    and fetch missing Shipping Labels (ZPL->PDF) + Invoices (PDF) directly from Seller Flex.
    `oms_shipment_ids` represents orders ALREADY packed/ready in OMSGuru; `direct_missing_sids`
    contains known Shipment IDs (e.g. stuck in New status) needing direct Seller Flex download.
    """
    result: dict[str, Any] = {
        "sf_total": 0,
        "sf_rows": [],
        "fetched_labels": 0,
        "fetched_invoices": 0,
        "saved_paths": [],
        "missing_sids": [],
        "errors": [],
    }
    direct_sids = set(direct_missing_sids or set())

    with sync_playwright() as p:
        browser, ctx, _, profile_dir = open_portal_context(
            p,
            profile_name="sellerflex",
            cloud_object_name=SELLERFLEX_OBJECT_NAME,
            env_keys=("SELLERFLEX_SESSION_JSON",),
            local_fallbacks=[SCRAPER_DIR / "sellerflex_session.json"],
            tmp_out=SCRAPER_DIR / "_tmp_sellerflex_docs.json",
            domain_filter="amazon.",
            headless=True,
            viewport={"width": 1440, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            try:
                sf_rows = _open_picklist_rows(page, picklist_name)
            except RuntimeError as auth_err:
                if "SELLERFLEX_AUTH_REQUIRED" in str(auth_err):
                    result["errors"].append("Seller Flex session expired while fetching missing labels.")
                    return result
                raise

            result["sf_rows"] = sf_rows
            result["sf_total"] = len(sf_rows)

            need_all_docs = bool(oms_shipment_ids) and (
                oms_label_pages < len(oms_shipment_ids) or oms_invoice_pages < len(oms_shipment_ids)
            )
            by_sid: dict[str, dict[str, str]] = {}
            for r in sf_rows:
                sid = r["shipment_id"]
                if need_all_docs or sid not in oms_shipment_ids or sid in direct_sids:
                    by_sid[sid] = r
            for sid in sorted(direct_sids):
                if sid not in by_sid:
                    by_sid[sid] = {"shipment_id": sid, "sku": sid, "units": "1", "status": "Fallback"}

            targets = list(by_sid.values())
            result["missing_sids"] = [r["shipment_id"] for r in targets]
            if not targets:
                return result

            for item in targets:
                sid = item["shipment_id"]
                sku_safe = _safe_filename_part(item.get("sku", "ITEM"))
                page.goto(f"https://sellerflex.amazon.in/orders/details/{sid}", wait_until="domcontentloaded", timeout=35000)
                try:
                    page.wait_for_selector('button:has-text("Print label")', timeout=15000)
                except Exception:
                    result["errors"].append(f"{sid} ({sku_safe}): Print label button unavailable on Seller Flex.")
                    continue
                page.wait_for_timeout(700)

                captured: dict[str, Any] = {}

                def _on_resp(resp: Any) -> None:
                    url = resp.url
                    if "/api/invoice-ship-label/" in url:
                        try:
                            captured["label_json"] = resp.json()
                        except Exception as exc:
                            captured["label_err"] = str(exc)
                    elif "/api/print/" in url and "printable-pdf" in url:
                        try:
                            captured["invoice_b64"] = resp.text()
                        except Exception as exc:
                            captured["invoice_err"] = str(exc)

                page.on("response", _on_resp)
                try:
                    lbl_btn = page.locator('button:has-text("Print label")').first
                    if lbl_btn.count() > 0 and not lbl_btn.is_disabled():
                        lbl_btn.click()
                        page.wait_for_timeout(2800)

                    inv_btn = page.locator('button:has-text("Print invoice")').first
                    if inv_btn.count() > 0 and not inv_btn.is_disabled():
                        inv_btn.click()
                        page.wait_for_timeout(2800)
                finally:
                    page.remove_listener("response", _on_resp)

                # Save label PDF via ZPL->PDF
                lbl_payload = captured.get("label_json")
                zpl_text = ""
                if isinstance(lbl_payload, list) and lbl_payload:
                    zpl_text = str(lbl_payload[0].get("printableShipLabel") or "").strip()
                elif isinstance(lbl_payload, dict):
                    zpl_text = str(lbl_payload.get("printableShipLabel") or "").strip()

                if zpl_text:
                    try:
                        lbl_pdf = _zpl_to_pdf(zpl_text)
                        pg_cnt = count_pdf_pages(lbl_pdf)
                        out_lbl = save_channel_doc(
                            channel_label,
                            f"{picklist_name}_SellerFlex_{sid}_{sku_safe}_ShippingLabel.pdf",
                            lbl_pdf,
                            date_ist=date_ist,
                            run_tag=run_tag,
                        )
                        result["saved_paths"].append(out_lbl)
                        result["fetched_labels"] += max(1, pg_cnt)
                    except Exception as exc:
                        save_channel_doc(
                            channel_label,
                            f"{picklist_name}_SellerFlex_{sid}_{sku_safe}_ShippingLabel.zpl",
                            zpl_text.encode("utf-8"),
                            date_ist=date_ist,
                            run_tag=run_tag,
                        )
                        result["errors"].append(f"{sid} ({sku_safe}) label PDF convert failed: {exc}")
                else:
                    result["errors"].append(f"{sid} ({sku_safe}): Seller Flex did not return shipping label data.")

                # Save invoice PDF (Base64 -> %PDF)
                inv_b64 = str(captured.get("invoice_b64") or "").strip().strip('"')
                if inv_b64:
                    try:
                        inv_pdf = base64.b64decode(inv_b64)
                        pg_cnt = count_pdf_pages(inv_pdf)
                        if pg_cnt < 1:
                            raise RuntimeError("Decoded invoice was not a valid PDF")
                        out_inv = save_channel_doc(
                            channel_label,
                            f"{picklist_name}_SellerFlex_{sid}_{sku_safe}_Invoice.pdf",
                            inv_pdf,
                            date_ist=date_ist,
                            run_tag=run_tag,
                        )
                        result["saved_paths"].append(out_inv)
                        result["fetched_invoices"] += pg_cnt
                    except Exception as exc:
                        result["errors"].append(f"{sid} ({sku_safe}) invoice save failed: {exc}")
                else:
                    result["errors"].append(f"{sid} ({sku_safe}): Seller Flex did not return invoice PDF.")
        finally:
            close_portal_context(
                browser,
                ctx,
                cloud_object_name=SELLERFLEX_OBJECT_NAME,
                domain_filter="amazon.",
                profile_dir=profile_dir,
                persist_cloud=True,
            )

    return result

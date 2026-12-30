"""
sync_oms.py - Automated OMSGuru Order Report fetcher & Supabase upserter.

Supports:
  1. Headless Playwright export from OMSGuru Reports -> Order Report using oms_session.json.
  2. --days N (e.g., --days 14) for overnight order status reconciliation.
  3. --local-file <path> to parse and ingest a local .csv.zip or .csv export directly.
  4. --dry-run to validate parsing & totals without writing to Supabase.
"""

from __future__ import annotations

import argparse
import io
import math
import os
import re
import sys
import tempfile
import time
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv
from sku_mapper import SkuMapper
from amazon_session_store import OMS_OBJECT_NAME, close_portal_context, load_office_env, open_portal_context
from auto_relogin import try_auto_relogin

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "oms_session.json"
OMSGURU_BASE_URL = os.getenv("OMSGURU_BASE_URL", "https://client.omsguru.com")
OMSGURU_ORDERS_URL = os.getenv("OMSGURU_REPORT_URL", f"{OMSGURU_BASE_URL}/orders")

BACKTICK_COLUMNS = [
    "Channel Order Id",
    "Channel Sub Order Id",
    "Shipment Tracker",
    "Return Tracking Id",
]

TIMESTAMP_MAPPING = {
    "Order Date": "order_date",
    "Invoice Date": "invoice_date",
    "Sla Date": "sla_date",
    "Shipment Date": "shipment_date",
    "Delivery Date": "delivery_date",
    "Return Date": "return_date",
    "Return Delivered Date": "return_delivered_date",
}

NUMERIC_MAPPING = {
    "Selling Price Per Item": "selling_price_per_item",
    "Shipping Charge Per Item": "shipping_charge_per_item",
    "Promo Discount": "promo_discount",
    "Total": "total",
    "COD Collectible": "cod_collectible",
    "Tax Rate": "tax_rate",
    "Cgst Amount": "cgst_amount",
    "Sgst Amount": "sgst_amount",
    "Igst Amount": "igst_amount",
    "Tax Due": "tax_due",
    "Tax Refund": "tax_refund",
    "Cost of Goods": "cost_of_goods",
    "Total Channel Fees": "total_channel_fees",
    "Settlement Amount": "settlement_amount",
    "Expected Payment": "expected_payment",
    "Net Profit": "net_profit",
    "Payment Received": "payment_received",
}

STRING_MAPPING = {
    "Channel Sub Order Id": "channel_sub_order_id",
    "Channel Order Id": "channel_order_id",
    "Invoice ID": "invoice_id",
    "Invoice Number": "invoice_number",
    "Channel Id": "channel_id",
    "Channel Name": "channel_name",
    "Warehouse Name": "warehouse_name",
    "Order Status": "order_status",
    "Order Type": "order_type",
    "Category Name": "category_name",
    "Product Sku Code": "product_sku_code",
    "Product Name": "product_name",
    "Listing Sku Code": "listing_sku_code",
    "Shipping Company": "shipping_company",
    "Shipment Tracker": "shipment_tracker",
    "Return Tracking Id": "return_tracking_id",
    "Return Reason": "return_reason",
    "Return Sub Reason": "return_sub_reason",
    "Buyer Name": "buyer_name",
    "Buyer City": "buyer_city",
    "Buyer State": "buyer_state",
    "Buyer Pin Code": "buyer_pin_code",
}


def strip_backtick(val: Any) -> str | None:
    """Strip leading backticks and surrounding whitespace from OMSGuru IDs."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    if s.startswith("`"):
        s = s.lstrip("`").strip()
    return s if s and s.lower() != "nan" else None


def parse_oms_timestamp(val: Any) -> str | None:
    """Parse OMSGuru timestamp strings (IST) into ISO-8601 UTC strings."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "nat", "none", "-"}:
        return None

    dt = pd.to_datetime(s, errors="coerce")
    if pd.isna(dt):
        return None
    py_dt = dt.to_pydatetime()
    if py_dt.tzinfo is None:
        py_dt = py_dt.replace(tzinfo=IST)
    return py_dt.astimezone(timezone.utc).isoformat()


def format_inr(amount: float) -> str:
    """Format a number in Indian Rupee comma notation (e.g. 22,984 or 55,81,266.27)."""
    neg = amount < 0
    amount = abs(amount)
    int_part, dec_part = f"{amount:.2f}".split(".")
    if len(int_part) > 3:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        int_formatted = ",".join(reversed(groups)) + "," + last3
    else:
        int_formatted = int_part
    formatted = f"₹{int_formatted}" if dec_part == "00" else f"₹{int_formatted}.{dec_part}"
    return f"-{formatted}" if neg else formatted


def read_oms_export(file_path: Path) -> pd.DataFrame:
    """Load an OMSGuru .csv.zip or .csv file into a DataFrame."""
    if not file_path.exists():
        raise FileNotFoundError(f"Export file not found: {file_path}")

    if file_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(file_path, "r") as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_names:
                raise ValueError(f"No CSV file found inside zip: {file_path}")
            with zf.open(csv_names[0]) as raw_f:
                return pd.read_csv(io.TextIOWrapper(raw_f, encoding="utf-8-sig"), dtype=str)
    return pd.read_csv(file_path, encoding="utf-8-sig", dtype=str)


def transform_orders(df: pd.DataFrame) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Clean OMSGuru DataFrame and return (order_records, sku_catalog_records)."""
    for col in BACKTICK_COLUMNS:
        if col in df.columns:
            df[col] = df[col].apply(strip_backtick)

    # Drop rows missing primary key
    df = df[df["Channel Sub Order Id"].notna() & (df["Channel Sub Order Id"] != "")].copy()

    now_iso = datetime.now(timezone.utc).isoformat()
    orders_by_id: dict[str, dict[str, Any]] = {}
    seen_skus: dict[str, dict[str, Any]] = {}

    for _, row in df.iterrows():
        rec: dict[str, Any] = {"synced_at": now_iso}

        for csv_col, db_col in STRING_MAPPING.items():
            raw = row.get(csv_col)
            if raw is None or (isinstance(raw, float) and pd.isna(raw)):
                rec[db_col] = None
            elif csv_col in BACKTICK_COLUMNS:
                rec[db_col] = strip_backtick(raw)
            else:
                val = str(raw).strip()
                rec[db_col] = val if val and val.lower() != "nan" else None

        for csv_col, db_col in TIMESTAMP_MAPPING.items():
            rec[db_col] = parse_oms_timestamp(row.get(csv_col))

        qty_raw = pd.to_numeric(row.get("Qty"), errors="coerce")
        qty_val = 0 if (pd.isna(qty_raw) or not math.isfinite(float(qty_raw))) else int(qty_raw)
        rec["qty"] = qty_val

        for csv_col, db_col in NUMERIC_MAPPING.items():
            num_raw = pd.to_numeric(row.get(csv_col), errors="coerce")
            num_val = 0.0 if (pd.isna(num_raw) or not math.isfinite(float(num_raw))) else float(num_raw)
            rec[db_col] = round(num_val, 4)

        sub_id = rec.get("channel_sub_order_id")
        if sub_id:
            orders_by_id[sub_id] = rec

        sku_code = rec.get("product_sku_code")
        if sku_code and sku_code not in seen_skus:
            seen_skus[sku_code] = {
                "product_sku_code": sku_code,
                "display_name": rec.get("product_name") or sku_code,
                "category_name": rec.get("category_name") or "MISC",
                "updated_at": now_iso,
            }

    return list(orders_by_id.values()), list(seen_skus.values())


def _is_export_notification(txt: str) -> bool:
    t = (txt or "").lower()
    return "export" in t and not any(bad in t for bad in ("packing", "manifest", "label", "invoice"))


def _trigger_export_and_download(page: Any, export_url: str, notifications_url: str, download_dir: Path, tag: str) -> Path:
    """Navigate to an OMSGuru orders tab, click Export, and fetch the export via context HTTP API."""
    page.goto(export_url, wait_until="domcontentloaded", timeout=60000)
    export_btn = page.locator("#exportOrders a, a[title='Export Orders']").first
    export_btn.wait_for(state="visible", timeout=30000)

    # Record existing download hrefs before triggering so we grab ONLY the newly created export link
    page.goto(notifications_url, wait_until="domcontentloaded", timeout=60000)
    prev_hrefs = {
        a.get_attribute("href")
        for a in page.locator("a[href*='/orders/download/']").all()
        if a.get_attribute("href")
    }

    page.goto(export_url, wait_until="domcontentloaded", timeout=60000)
    export_btn = page.locator("#exportOrders a, a[title='Export Orders']").first
    export_btn.wait_for(state="visible", timeout=30000)
    export_btn.click()
    page.wait_for_timeout(1500)

    target_href: str | None = None
    for attempt in range(24):
        page.goto(notifications_url, wait_until="domcontentloaded", timeout=60000)
        rows = page.evaluate(
            """() => Array.from(document.querySelectorAll('table tbody tr, .list-group-item')).slice(0, 25).map(row => {
              const a = row.querySelector('a[href*="/orders/download/"]');
              if (!a) return null;
              return {
                txt: (row.innerText || '').replace(/\\s+/g, ' ').trim(),
                href: a.getAttribute('href') || ''
              };
            }).filter(Boolean)"""
        )
        for row in rows:
            href = (row.get("href") or "").strip()
            txt = row.get("txt") or ""
            if href and href not in prev_hrefs and _is_export_notification(txt):
                target_href = href
                break
        if target_href:
            break
        if attempt >= 4:
            for row in rows:
                href = (row.get("href") or "").strip()
                txt = row.get("txt") or ""
                if href and "unseen" in txt.lower() and _is_export_notification(txt):
                    target_href = href
                    break
        if target_href:
            break
        page.wait_for_timeout(2000)

    if not target_href:
        raise RuntimeError(f"Timed out waiting for OMSGuru Export notification link ({tag}).")

    full_url = urllib.parse.urljoin(OMSGURU_BASE_URL + "/", target_href)
    last_err: Exception | None = None
    for dl_try in range(2):
        try:
            resp = page.context.request.get(full_url, timeout=120000)
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status} downloading {full_url}")
            body = resp.body()
            if not body:
                raise RuntimeError(f"Empty export body from {full_url}")
            cd = resp.headers.get("content-disposition", "") if resp.headers else ""
            m_fn = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cd, re.I)
            raw_fn = m_fn.group(1).strip() if m_fn else ("order_info.csv.zip" if body[:2] == b"PK" else "order_info.csv")
            safe_fn = re.sub(r'[<>:"/\\|?*]+', "_", Path(raw_fn).name) or "order_info.csv.zip"
            dest = download_dir / f"{tag}_{safe_fn}"
            dest.write_bytes(body)
            print(f"Downloaded OMSGuru {tag} export ({len(body)} bytes): {dest}")
            return dest
        except Exception as exc:
            last_err = exc
            print(f"[WARN] OMSGuru {tag} download attempt {dl_try + 1} failed ({exc}); retrying...")
            time.sleep(2.0)

    raise RuntimeError(f"Failed downloading OMSGuru {tag} export after 2 attempts: {last_err}")


def fetch_omsguru_exports(
    session_path: Path, days: int, download_dir: Path, scan_counts: bool = False
) -> list[Path]:
    """Use headless Playwright + saved session to download All Orders and New Orders exports."""
    import json
    from urllib.parse import quote
    from playwright.sync_api import sync_playwright

    now_ist = datetime.now(IST)
    # Between 00:00 and 00:30 IST include yesterday too so 23:55-23:59 IST orders aren't skipped
    effective_days = max(days, 2) if (now_ist.hour == 0 and now_ist.minute <= 30) else days
    start_ist = (now_ist - timedelta(days=max(effective_days - 1, 0))).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    from_str = start_ist.strftime("%m/%d/%Y %I:%M %p")
    to_str = now_ist.strftime("%m/%d/%Y %I:%M %p")
    filter_json = json.dumps({"order_date": [from_str, to_str]})
    filtered_orders_url = f"{OMSGURU_ORDERS_URL}?filter={quote(filter_json)}"
    new_orders_url = f"{OMSGURU_BASE_URL}/orders/newOrders"
    notifications_url = f"{OMSGURU_BASE_URL}/notifications"
    print(f"Fetching OMSGuru All Orders ({from_str} -> {to_str}, {days}d) + New Orders tab...")

    with sync_playwright() as p:
        try:
            use_user3 = bool(
                os.getenv("OMS_USER3_EMAIL", "").strip()
                and os.getenv("OMS_USER3_PASSWORD", "").strip()
            )
            use_user2 = (not use_user3) and bool(
                os.getenv("OMS_USER2_EMAIL", "").strip()
                and os.getenv("OMS_USER2_PASSWORD", "").strip()
            )
            if use_user3:
                oms_profile = "omsguru_3"
                oms_cloud_obj = "oms_user3_session.json"
                oms_env_keys = ("OMS_USER3_SESSION_JSON",)
                oms_relogin_key = "omsguru_3"
                oms_local_fallbacks = [Path(__file__).resolve().parent / "oms_user3_session.json"]
                oms_tmp_name = "_tmp_oms3_session.json"
            elif use_user2:
                oms_profile = "omsguru_2"
                oms_cloud_obj = "oms_user2_session.json"
                oms_env_keys = ("OMS_USER2_SESSION_JSON",)
                oms_relogin_key = "omsguru_2"
                oms_local_fallbacks = [Path(__file__).resolve().parent / "oms_user2_session.json"]
                oms_tmp_name = "_tmp_oms2_session.json"
            else:
                oms_profile = "omsguru"
                oms_cloud_obj = OMS_OBJECT_NAME
                oms_env_keys = ("OMS_SESSION_JSON",)
                oms_relogin_key = "omsguru"
                oms_local_fallbacks = [session_path, DEFAULT_SESSION_PATH]
                oms_tmp_name = "_tmp_oms_session.json"
            browser, context, source, profile_dir = open_portal_context(
                p,
                profile_name=oms_profile,
                cloud_object_name=oms_cloud_obj,
                env_keys=oms_env_keys,
                local_fallbacks=oms_local_fallbacks,
                tmp_out=Path(__file__).resolve().parent / oms_tmp_name,
                domain_filter="omsguru",
                headless=True,
                viewport={"width": 1366, "height": 860},
                accept_downloads=True,
            )
            print(f"Loaded OMSGuru session ({oms_profile}) from {source}")
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
        try:
            from playwright_utils import attach_fast_asset_blocking
            attach_fast_asset_blocking(context, allow_visuals=False)
        except Exception:
            pass
        page = context.pages[0] if context.pages else context.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        logged_in_ok = False
        downloaded: list[Path] = []
        try:
            page.goto(OMSGURU_ORDERS_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(800)

            current_url = page.url.lower()
            login_visible = page.locator("input[type='password']").count() > 0
            if "login" in current_url or "signin" in current_url or login_visible:
                relogin_ok, _ = try_auto_relogin(page, oms_relogin_key)
                if relogin_ok:
                    page.goto(OMSGURU_ORDERS_URL, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(2000)
                    current_url = page.url.lower()
                    login_visible = page.locator("input[type='password']").count() > 0
            if "login" in current_url or "signin" in current_url or login_visible:
                print(
                    "SESSION_EXPIRED: OMSGuru redirected to login screen. "
                    "Please re-run scraper/save_session.py and update the OMS_SESSION_JSON secret.",
                    file=sys.stderr,
                )
                sys.exit(2)

            logged_in_ok = True

            # Select active warehouse if OMSGuru defaults to "Show Data For All Warehouses" (-1)
            wh_selected = page.evaluate("""() => {
                const sel = document.getElementById('warehouseSelector');
                if (!sel || sel.value !== '-1') return false;
                const opt = Array.from(sel.options).find(o => o.value && o.value !== '-1');
                if (!opt) return false;
                if (window.jQuery) {
                    window.jQuery('#warehouseSelector').val(opt.value).trigger('change');
                } else {
                    sel.value = opt.value;
                    sel.dispatchEvent(new Event('change', { bubbles: true }));
                }
                return true;
            }""")
            if wh_selected:
                page.wait_for_timeout(2000)

            # Trigger "Fetch New Orders" on New tab so OMSGuru pulls latest channel orders first
            try:
                page.goto(new_orders_url, wait_until="domcontentloaded", timeout=60000)
                fetch_btn = page.locator(
                    'input.bulkordersSelectButton[value="Fetch New Orders"]:visible, '
                    'input[value*="Fetch New Orders" i]:visible, '
                    'button:has-text("Fetch New Orders"):visible, '
                    'a:has-text("Fetch New Orders"):visible'
                ).first
                if fetch_btn.count() > 0:
                    fetch_btn.scroll_into_view_if_needed(timeout=4000)
                    fetch_btn.click(timeout=8000)
                    print("Triggered OMSGuru 'Fetch New Orders'...")
                    page.wait_for_timeout(4000)
            except Exception as exc:
                print(f"[WARN] Could not trigger Fetch New Orders (continuing): {exc}")

            downloaded.append(
                _trigger_export_and_download(page, filtered_orders_url, notifications_url, download_dir, "all_orders")
            )
            try:
                downloaded.append(
                    _trigger_export_and_download(page, new_orders_url, notifications_url, download_dir, "new_orders")
                )
            except Exception as exc:
                print(f"[WARN] Could not export New Orders tab (continuing with All Orders): {exc}")

            if scan_counts:
                try:
                    from oms_process_orders import scan_all_channel_counts

                    counts = scan_all_channel_counts(page)
                    print(f"Scanned KPI counts inside sync_oms: {counts}")
                except Exception as sc_exc:
                    print(f"[WARN] Inline KPI count scan failed (non-fatal): {sc_exc}")
        finally:
            close_portal_context(
                browser,
                context,
                cloud_object_name=OMS_OBJECT_NAME,
                domain_filter="omsguru",
                profile_dir=profile_dir,
                persist_cloud=logged_in_ok,
            )
        return downloaded


def upsert_to_supabase(orders: list[dict[str, Any]], skus: list[dict[str, Any]]) -> None:
    """Batch-upsert orders and auto-insert newly discovered SKUs into Supabase."""
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set to upsert to Supabase. "
            "Pass --dry-run to test parsing locally without Supabase."
        )

    client = create_client(url, key)

    # 0. Resolve FINAL EK-SKU, brand, and pack_qty from sku_mapping
    mapper = SkuMapper.from_supabase(client)

    if mapper.by_platform or mapper.by_channel_sku:
        resolved_skus: dict[str, dict[str, Any]] = {}
        for o in orders:
            raw_sku = o.get("channel_sku_raw") or o.get("product_sku_code") or ""
            res = mapper.resolve(
                o.get("channel_name") or "",
                raw_sku,
                o.get("listing_sku_code") or "",
                o.get("category_name") or "MISC",
            )
            o["product_sku_code"] = res["product_sku_code"]
            o["channel_sku_raw"] = res["channel_sku_raw"]
            o["brand"] = res["brand"]
            o["pack_qty"] = res["pack_qty"]
            o["category_name"] = res["category_name"]
            final_sku = res["product_sku_code"]
            if final_sku not in resolved_skus:
                resolved_skus[final_sku] = {
                    "product_sku_code": final_sku,
                    "display_name": o.get("product_name") or final_sku,
                    "category_name": res["category_name"],
                    "updated_at": o.get("synced_at"),
                }
        skus = list(resolved_skus.values())

    # 1. Auto-insert newly discovered SKUs (ON CONFLICT DO NOTHING)
    if skus:
        for i in range(0, len(skus), 500):
            chunk = skus[i : i + 500]
            client.table("sku_catalog").upsert(
                chunk, on_conflict="product_sku_code", ignore_duplicates=True
            ).execute()
        print(f"Synced {len(skus)} unique SKUs to sku_catalog (new SKUs auto-inserted).")

    # 2. Preserve existing non-midnight order_date timestamps (e.g. reconciled from Seller Central)
    # when OMSGuru only provides a date-only midnight IST (18:30:00+00:00) timestamp.
    midnight_sub_ids = [
        o["channel_sub_order_id"]
        for o in orders
        if o.get("order_date") and str(o["order_date"]).endswith("T18:30:00+00:00")
    ]
    existing_exact_dates: dict[str, str] = {}
    for i in range(0, len(midnight_sub_ids), 200):
        chunk_ids = midnight_sub_ids[i : i + 200]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, order_date")
            .in_("channel_sub_order_id", chunk_ids)
            .execute()
        )
        for row in res.data or []:
            dt_str = row.get("order_date") or ""
            if dt_str and not ("T18:30:00" in dt_str):
                existing_exact_dates[row["channel_sub_order_id"]] = dt_str

    if existing_exact_dates:
        for o in orders:
            exact = existing_exact_dates.get(o["channel_sub_order_id"])
            if exact:
                o["order_date"] = exact
        print(f"Preserved {len(existing_exact_dates)} exact non-midnight order_date timestamp(s).")

    # 2b. Never let lagging OMSGuru sync revert cancellations reconciled by Seller Central
    all_sub_ids = [o["channel_sub_order_id"] for o in orders if o.get("channel_sub_order_id")]
    existing_cancelled: dict[str, str] = {}
    for i in range(0, len(all_sub_ids), 200):
        chunk_ids = all_sub_ids[i : i + 200]
        try:
            res = (
                client.table("oms_orders")
                .select("channel_sub_order_id, order_status")
                .in_("channel_sub_order_id", chunk_ids)
                .in_("order_status", ["Cancelled", "Canceled"])
                .execute()
            )
            for row in res.data or []:
                sid = row.get("channel_sub_order_id")
                st = row.get("order_status")
                if sid and st:
                    existing_cancelled[sid] = st
        except Exception:
            pass
    if existing_cancelled:
        kept_cancelled = 0
        for o in orders:
            sid = o.get("channel_sub_order_id")
            if sid in existing_cancelled:
                inc = str(o.get("order_status") or "").lower()
                if not any(tok in inc for tok in ("cancel", "return", "rto", "undelivered", "rejected")):
                    o["order_status"] = existing_cancelled[sid]
                    kept_cancelled += 1
        if kept_cancelled:
            print(f"[SYNC] Preserved Cancelled status on {kept_cancelled} orders reconciled by Seller Central.")

    # 2c. Never let lagging OMSGuru sync downgrade Ready to ship / Shipped orders with a populated AWB back to New
    existing_advanced: dict[str, dict[str, Any]] = {}
    for i in range(0, len(all_sub_ids), 200):
        chunk_ids = all_sub_ids[i : i + 200]
        try:
            res = (
                client.table("oms_orders")
                .select("channel_sub_order_id, order_status, shipment_tracker, shipping_company")
                .in_("channel_sub_order_id", chunk_ids)
                .in_("order_status", ["Ready to ship", "Packed", "Shipped", "Dispatched", "Delivered"])
                .execute()
            )
            for row in res.data or []:
                sid = row.get("channel_sub_order_id")
                trk = str(row.get("shipment_tracker") or "").strip()
                if sid and trk:
                    existing_advanced[sid] = row
        except Exception:
            pass
    if existing_advanced:
        kept_advanced = 0
        for o in orders:
            sid = o.get("channel_sub_order_id")
            if sid in existing_advanced:
                inc = str(o.get("order_status") or "").strip().lower()
                if inc in ("", "new", "pending", "confirmed"):
                    prev = existing_advanced[sid]
                    o["order_status"] = prev["order_status"]
                    if not str(o.get("shipment_tracker") or "").strip():
                        o["shipment_tracker"] = prev["shipment_tracker"]
                    if not str(o.get("shipping_company") or "").strip() and prev.get("shipping_company"):
                        o["shipping_company"] = prev["shipping_company"]
                    kept_advanced += 1
        if kept_advanced:
            print(f"[SYNC] Preserved Ready-to-ship/Shipped status on {kept_advanced} orders with existing AWB.")

    # 3. Batch-upsert oms_orders (ON CONFLICT DO UPDATE)
    batch_size = 500
    for i in range(0, len(orders), batch_size):
        chunk = orders[i : i + batch_size]
        client.table("oms_orders").upsert(chunk, on_conflict="channel_sub_order_id").execute()
        print(f"Upserted orders {i + 1}..{i + len(chunk)} of {len(orders)}")

    # 4. Clean up any FKSC_ / AMZSC_ placeholder rows now covered by OMSGuru
    # Preserve sibling FKSC_<shipmentId> split rows that OMSGuru cannot see!
    oms_oids = sorted({o["channel_order_id"] for o in orders if o.get("channel_order_id")})
    oms_trackers_by_oid: dict[str, set[str]] = {}
    for o in orders:
        oid = str(o.get("channel_order_id") or "").strip()
        trk = str(o.get("shipment_tracker") or "").strip().upper()
        if oid and trk:
            oms_trackers_by_oid.setdefault(oid, set()).add(trk)
    stale_placeholders: list[str] = []
    for i in range(0, len(oms_oids), 100):
        chunk_oids = oms_oids[i : i + 100]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, channel_order_id, shipment_tracker")
            .in_("channel_order_id", chunk_oids)
            .execute()
        )
        fk_by_oid: dict[str, list[dict[str, Any]]] = {}
        for row in res.data or []:
            sid = str(row.get("channel_sub_order_id") or "")
            oid = str(row.get("channel_order_id") or "").strip()
            if sid.startswith("AMZSC_"):
                stale_placeholders.append(sid)
            elif sid.startswith("FKSC_"):
                fk_by_oid.setdefault(oid, []).append(row)
        for oid, fk_rows in fk_by_oid.items():
            # Only delete FKSC_ rows when single-shipment OR explicitly tracker-matched to OMSGuru
            if len(fk_rows) <= 1:
                stale_placeholders.extend(r["channel_sub_order_id"] for r in fk_rows)
            else:
                trks = oms_trackers_by_oid.get(oid, set())
                for r in fk_rows:
                    rtrk = str(r.get("shipment_tracker") or "").strip().upper()
                    if rtrk and rtrk in trks:
                        stale_placeholders.append(r["channel_sub_order_id"])
    if stale_placeholders:
        for i in range(0, len(stale_placeholders), 100):
            client.table("oms_orders").delete().in_("channel_sub_order_id", stale_placeholders[i : i + 100]).execute()
        print(f"Cleaned up {len(stale_placeholders)} portal placeholder(s) now covered by OMSGuru.")

    # 5. Proactively alert on new FirstCry multi-SKU / multi-qty orders so they can be split beforehand
    try:
        alert_firstcry_manual_split_orders(client, orders)
    except Exception as fc_exc:
        print(f"[SYNC] FirstCry split-alert check skipped ({fc_exc})")


def detect_firstcry_manual_split_orders(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return FirstCry `New` orders that require manual split (multi-SKU / multi-row or qty > 1)."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for o in orders:
        if not isinstance(o, dict):
            continue
        ch = str(o.get("channel_name") or "").lower()
        st = str(o.get("order_status") or "").strip().lower()
        if "firstcry" not in ch or st != "new":
            continue
        oid = str(o.get("channel_order_id") or "").strip()
        if not oid:
            continue
        grouped.setdefault(oid, []).append(o)

    flagged: list[dict[str, Any]] = []
    for oid in sorted(grouped.keys()):
        rows = grouped[oid]
        total_qty = sum(max(int(r.get("qty") or 0), 0) for r in rows)
        is_multi_sku = len(rows) > 1
        is_multi_qty = any(int(r.get("qty") or 0) > 1 for r in rows)
        if not (is_multi_sku or is_multi_qty):
            continue
        sku_qty_map: dict[str, int] = {}
        for r in rows:
            s_code = str(r.get("product_sku_code") or r.get("listing_sku_code") or "").split("|")[0].strip()
            q_val = max(int(r.get("qty") or 0), 0)
            if s_code:
                sku_qty_map[s_code] = sku_qty_map.get(s_code, 0) + q_val
        skus = sorted(sku_qty_map.keys())
        sku_lines = [{"sku": k, "qty": v} for k, v in sorted(sku_qty_map.items())]
        reasons: list[str] = []
        if is_multi_sku:
            reasons.append(f"multi-SKU ({len(rows)} rows)")
        if is_multi_qty:
            reasons.append(f"multi-qty (qty={total_qty})")
        flagged.append(
            {
                "order_id": oid,
                "skus": skus,
                "sku_lines": sku_lines,
                "total_qty": total_qty,
                "row_count": len(rows),
                "is_multi_sku": is_multi_sku,
                "is_multi_qty": is_multi_qty,
                "reason_text": " & ".join(reasons),
            }
        )
    return flagged


def alert_firstcry_manual_split_orders(client: Any, orders: list[dict[str, Any]]) -> int:
    """Record deduplicated Needs Attention items and push an ntfy alert for new FC split orders."""
    flagged = detect_firstcry_manual_split_orders(orders)
    if not flagged:
        return 0

    oids = [f["order_id"] for f in flagged]
    already_alerted: set[str] = set()
    try:
        ex = (
            client.table("ops_attention")
            .select("order_id")
            .eq("channel", "fc")
            .eq("kind", "pack_failed")
            .in_("order_id", oids)
            .execute()
        )
        for row in ex.data or []:
            rid = str(row.get("order_id") or "").strip()
            if rid:
                already_alerted.add(rid)
    except Exception:
        pass

    newly_flagged = [f for f in flagged if f["order_id"] not in already_alerted]
    if not newly_flagged:
        return 0

    from ops_journal import record_attention

    for f in newly_flagged:
        sku_txt = ", ".join(f["skus"][:3]) or "SKU"
        record_attention(
            "pack_failed",
            channel="fc",
            order_id=f["order_id"],
            summary=f"FirstCry manual portal split required ({f['reason_text']}): {f['order_id']} ({sku_txt})",
            details={
                "reason": "multi_sku_or_qty_manual_fc",
                "order_ids": [f["order_id"]],
                "skus": f["skus"],
                "sku_lines": f.get("sku_lines") or [],
                "total_qty": f["total_qty"],
                "items": [
                    {
                        "order_id": f["order_id"],
                        "skus": f["skus"],
                        "sku_lines": f.get("sku_lines") or [],
                        "qty": f["total_qty"],
                        "reason": f["reason_text"],
                    }
                ],
                "row_count": f["row_count"],
                "source": "sync_oms",
            },
        )

    try:
        from notify_ntfy import send_ntfy_card

        send_ntfy_card(
            title=f"FirstCry Split Required ({len(newly_flagged)})",
            subtitle="Split manually on FirstCry portal before next slot",
            status="warning",
            metrics=[
                ("Channel", "FirstCry"),
                ("Orders", str(len(newly_flagged))),
            ],
            rows=[
                (
                    f["order_id"],
                    ", ".join(f["skus"][:2]) or "—",
                    f["reason_text"],
                )
                for f in newly_flagged[:6]
            ],
            footer="Auto-skipped by bot until split on FirstCry",
            click_url="https://ehomekart-sales-pulse.vercel.app/",
            priority="high",
            level="alert",
            dedupe_key=f"fc_manual_split|{','.join(f['order_id'] for f in newly_flagged)}",
            dedupe_sec=21600,
        )
    except Exception as exc:
        print(f"[SYNC] FirstCry split ntfy push skipped ({exc})")

    print(
        f"[SYNC] Alerted {len(newly_flagged)} new FirstCry manual-split order(s): "
        f"{[f['order_id'] for f in newly_flagged]}"
    )
    return len(newly_flagged)


def main() -> None:
    load_office_env(Path(__file__).resolve().parent.parent / ".env")

    parser = argparse.ArgumentParser(description="Sync OMSGuru Order Report to Supabase.")
    parser.add_argument("--local-file", type=str, help="Path to local .csv.zip or .csv export")
    parser.add_argument("--days", type=int, default=1, help="Number of days to fetch (default: 1 = today)")
    parser.add_argument("--session", type=str, default=str(DEFAULT_SESSION_PATH), help="Path to oms_session.json")
    parser.add_argument("--dry-run", action="store_true", help="Parse and summarize without upserting to Supabase")
    parser.add_argument("--scan-counts", action="store_true", help="Scan OMSGuru KPI counts in the same browser session")
    args = parser.parse_args()

    if args.local_file:
        export_path = Path(args.local_file).resolve()
        df = read_oms_export(export_path)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            export_paths = fetch_omsguru_exports(
                Path(args.session), args.days, Path(tmpdir), scan_counts=args.scan_counts
            )
            dfs = [read_oms_export(p) for p in export_paths]
            df = pd.concat(dfs, ignore_index=True) if len(dfs) > 1 else dfs[0]

    orders, skus = transform_orders(df)
    total_gross = sum(o["total"] for o in orders)
    total_qty = sum(o["qty"] for o in orders)
    channels = sorted({o["channel_name"] for o in orders if o.get("channel_name")})

    print("\n--- OMSGuru Parse Summary ---")
    print(f"Rows parsed       : {len(orders)}")
    print(f"Total units (Qty) : {total_qty}")
    print(f"Total Gross Sales : {format_inr(total_gross)} ({total_gross:.2f})")
    print(f"Unique SKUs       : {len(skus)}")
    print(f"Channels ({len(channels)})      : {', '.join(channels)}")
    if orders:
        sample = orders[0]
        print(
            f"Sample IDs (stripped): sub_order={sample['channel_sub_order_id']} | "
            f"order={sample['channel_order_id']} | tracker={sample['shipment_tracker']}"
        )

    if args.dry_run:
        print("\n[DRY RUN] Skipping Supabase upsert.")
        return

    if not os.getenv("SUPABASE_URL") or not os.getenv("SUPABASE_SERVICE_ROLE_KEY"):
        print(
            "\n[INFO] SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not configured; "
            "skipping Supabase upsert (use --dry-run to suppress this notice)."
        )
        return

    upsert_to_supabase(orders, skus)
    print("\nSync completed successfully.")


if __name__ == "__main__":
    main()

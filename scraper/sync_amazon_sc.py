"""
sync_amazon_sc.py - Fetch Amazon Seller Central orders (including Pending & FBA)
from https://sellercentral.amazon.in/orders-v3/fba/all and upsert into Supabase oms_orders.

Deduplication invariant:
  - Placeholder rows use channel_sub_order_id = 'AMZSC_<orderItemId>'.
  - If an amazonOrderId already exists in oms_orders from OMSGuru (non-AMZSC_),
    any stale AMZSC_ placeholder for that order is deleted and the order is skipped
    so there is never double counting.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from sku_mapper import SkuMapper

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "amazon_session.json"
SC_ORDERS_URL = "https://sellercentral.amazon.in/orders-v3/fba/all?sort=order_date_desc&page=1"


def fetch_seller_central_orders(session_path: Path, max_pages: int = 3) -> list[dict[str, Any]]:
    """Capture /orders-api/search JSON responses from Seller Central Manage Orders."""
    from playwright.sync_api import sync_playwright

    if not session_path.exists():
        env_session = os.getenv("AMAZON_SESSION_JSON", "").strip()
        if env_session:
            session_path.parent.mkdir(parents=True, exist_ok=True)
            session_path.write_text(env_session, encoding="utf-8")
        else:
            print(f"ERROR: Amazon session not found at {session_path}", file=sys.stderr)
            sys.exit(2)

    captured_orders: dict[str, dict[str, Any]] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            storage_state=str(session_path),
            viewport={"width": 1366, "height": 860},
        )
        page = context.new_page()

        def on_response(resp: Any) -> None:
            if "/orders-api/search" in resp.url and resp.status == 200:
                try:
                    data = resp.json()
                    for o in data.get("orders") or []:
                        oid = o.get("amazonOrderId")
                        if oid:
                            captured_orders[oid] = o
                except Exception:
                    pass

        page.on("response", on_response)

        for page_num in range(1, max_pages + 1):
            url = f"https://sellercentral.amazon.in/orders-v3/fba/all?sort=order_date_desc&page={page_num}"
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)

            cur = page.url.lower()
            if "ap/signin" in cur or "signin" in cur or page.locator("input[type='password']").count() > 0:
                browser.close()
                print(
                    "AMAZON_SESSION_EXPIRED: Redirected to Amazon sign-in. "
                    "Re-run scraper/save_amazon_session.py and update AMAZON_SESSION_JSON.",
                    file=sys.stderr,
                )
                sys.exit(2)

        browser.close()

    return list(captured_orders.values())


def transform_sc_orders(
    raw_orders: list[dict[str, Any]], days: int, mapper: SkuMapper
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Map Seller Central /orders-api/search JSON into oms_orders & sku_catalog rows."""
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc - timedelta(days=days)
    now_iso = now_utc.isoformat()

    records: list[dict[str, Any]] = []
    seen_skus: dict[str, dict[str, Any]] = {}

    for o in raw_orders:
        oid = str(o.get("amazonOrderId") or "").strip()
        if not oid:
            continue

        epoch = o.get("orderDate")
        if epoch is None:
            continue
        order_dt = datetime.fromtimestamp(float(epoch), tz=timezone.utc)
        if order_dt < cutoff_utc:
            continue

        status = str(o.get("orderFulfillmentStatus") or "Pending").strip()
        badges = o.get("badgeList") or []
        order_type = "COD" if "COD" in badges else "PrePaid"
        channel_name = "ARK TRADERS - Amazon Flex"

        for idx, item in enumerate(o.get("orderItems") or []):
            item_id = str(item.get("orderItemId") or f"{oid}_{idx}").strip()
            sub_id = f"AMZSC_{item_id}"
            raw_sku = str(item.get("sellerSku") or item.get("asin") or "UNKNOWN_SKU").strip()
            asin = str(item.get("asin") or "").strip()
            title = str(item.get("productName") or item.get("extendedTitle") or raw_sku).strip()
            qty = int(item.get("quantityOrdered") or 0)
            unit_price_obj = item.get("unitPrice") or {}
            unit_price = float(unit_price_obj.get("Amount") or 0.0)
            total = round(unit_price * max(qty, 1), 2)

            resolved = mapper.resolve(channel_name, raw_sku, asin)
            final_sku = resolved["product_sku_code"]

            records.append({
                "channel_sub_order_id": sub_id,
                "channel_order_id": oid,
                "order_date": order_dt.isoformat(),
                "channel_name": channel_name,
                "order_status": status,
                "order_type": order_type,
                "category_name": "MISC",
                "product_sku_code": final_sku,
                "channel_sku_raw": resolved["channel_sku_raw"],
                "brand": resolved["brand"],
                "pack_qty": resolved["pack_qty"],
                "product_name": title,
                "listing_sku_code": asin or None,
                "qty": qty,
                "selling_price_per_item": round(unit_price, 2),
                "total": total,
                "cod_collectible": total if order_type == "COD" else 0.0,
                "synced_at": now_iso,
            })

            if final_sku and final_sku not in seen_skus:
                seen_skus[final_sku] = {
                    "product_sku_code": final_sku,
                    "display_name": title[:200],
                    "category_name": "MISC",
                    "image_url": item.get("imageUrl") or "",
                    "updated_at": now_iso,
                }

    return records, list(seen_skus.values())


def sync_sc_to_supabase(raw_orders: list[dict[str, Any]], days: int) -> None:
    """Deduplicate against OMSGuru orders and upsert missing/Pending Seller Central orders."""
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    client = create_client(url, key)
    mapper = SkuMapper.from_supabase(client)
    records, skus = transform_sc_orders(raw_orders, days=days, mapper=mapper)
    total_val = sum(r["total"] for r in records)
    print(f"Seller Central fetched: {len(raw_orders)} orders -> {len(records)} items (₹{total_val:,.2f})")

    order_ids = sorted({r["channel_order_id"] for r in records if r.get("channel_order_id")})
    existing_omsguru_oids: set[str] = set()
    stale_amzsc_ids: list[str] = []

    for i in range(0, len(order_ids), 100):
        chunk_oids = order_ids[i : i + 100]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, channel_order_id")
            .in_("channel_order_id", chunk_oids)
            .execute()
        )
        for row in res.data or []:
            sub_id = row["channel_sub_order_id"]
            if not sub_id.startswith("AMZSC_"):
                existing_omsguru_oids.add(row["channel_order_id"])

        for row in res.data or []:
            if row["channel_sub_order_id"].startswith("AMZSC_") and row["channel_order_id"] in existing_omsguru_oids:
                stale_amzsc_ids.append(row["channel_sub_order_id"])

    if stale_amzsc_ids:
        client.table("oms_orders").delete().in_("channel_sub_order_id", stale_amzsc_ids).execute()
        print(f"Cleaned up {len(stale_amzsc_ids)} AMZSC_ placeholder(s) now covered by OMSGuru.")

    # Reconcile exact order_date timestamps from Seller Central onto OMSGuru Amazon Flex rows
    exact_dates_by_oid = {
        r["channel_order_id"]: r["order_date"]
        for r in records
        if r.get("channel_order_id") and r.get("order_date")
    }
    reconciled = 0
    for oid in existing_omsguru_oids:
        exact_dt = exact_dates_by_oid.get(oid)
        if exact_dt:
            client.table("oms_orders").update({"order_date": exact_dt}).eq("channel_order_id", oid).execute()
            reconciled += 1
    if reconciled:
        print(f"Reconciled exact order_date timestamps for {reconciled} existing Amazon order(s).")

    to_upsert = [r for r in records if r["channel_order_id"] not in existing_omsguru_oids]
    if not to_upsert:
        print("All Seller Central orders are already present via OMSGuru.")
        return

    if skus:
        client.table("sku_catalog").upsert(
            skus, on_conflict="product_sku_code", ignore_duplicates=True
        ).execute()

    for i in range(0, len(to_upsert), 200):
        chunk = to_upsert[i : i + 200]
        client.table("oms_orders").upsert(chunk, on_conflict="channel_sub_order_id").execute()
    print(f"Upserted {len(to_upsert)} Seller Central (Pending/SC) order item(s) to oms_orders.")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Sync Amazon Seller Central orders to Supabase.")
    parser.add_argument("--days", type=int, default=2, help="Lookback days (default: 2)")
    parser.add_argument("--pages", type=int, default=2, help="Max Seller Central pages (default: 2)")
    parser.add_argument("--session", type=str, default=str(DEFAULT_SESSION_PATH))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    raw = fetch_seller_central_orders(Path(args.session), max_pages=args.pages)
    if args.dry_run:
        records, _ = transform_sc_orders(raw, days=args.days, mapper=SkuMapper([]))
        total_val = sum(r["total"] for r in records)
        print(f"[DRY RUN] Seller Central fetched: {len(raw)} orders -> {len(records)} items (₹{total_val:,.2f})")
        return

    sync_sc_to_supabase(raw, days=args.days)


if __name__ == "__main__":
    main()

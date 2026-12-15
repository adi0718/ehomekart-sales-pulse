"""
sync_flipkart.py - Fetch Flipkart Seller Hub 'Upcoming' and 'Pending to Accept' orders
and upsert missing orders into Supabase oms_orders.

Key invariants:
  1. Attributes Upcoming orders strictly to their Order Date ('creationTime' in IST),
     even though their dispatch date is in the future.
  2. Tallies against oms_orders by 'channel_order_id' ('OD...'):
     - Placeholder rows use channel_sub_order_id = 'FKSC_<orderItemId>'.
     - If an Order ID already exists in oms_orders from OMSGuru (non-FKSC_),
       any stale FKSC_ placeholder is deleted and the order is skipped (zero double counting).
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "flipkart_session.json"

FLIPKART_TILES = [
    ("upcoming", "Upcoming"),
    ("pendingToAccept", "Pending"),
]


def fetch_flipkart_tiles(session_path: Path) -> list[tuple[str, dict[str, Any]]]:
    """Visit Flipkart Upcoming and Pending to Accept tiles and capture GraphQL shipments."""
    from urllib.parse import quote
    from playwright.sync_api import sync_playwright

    if not session_path.exists():
        env_session = os.getenv("FLIPKART_SESSION_JSON", "").strip()
        if env_session:
            session_path.parent.mkdir(parents=True, exist_ok=True)
            session_path.write_text(env_session, encoding="utf-8")
        else:
            print(f"ERROR: Flipkart session not found at {session_path}", file=sys.stderr)
            sys.exit(2)

    captured: dict[str, tuple[str, dict[str, Any]]] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            storage_state=str(session_path),
            viewport={"width": 1366, "height": 860},
        )
        page = context.new_page()

        current_status_label = "Upcoming"

        def on_response(resp: Any) -> None:
            if "orchestrator/graphql" in resp.url and resp.status == 200:
                try:
                    data = resp.json()
                    sgs = (
                        ((data.get("data") or {}).get("filteredShipmentGroups") or {}).get("shipmentGroups")
                        or []
                    )
                    for sg in sgs:
                        for sh in sg.get("shipments") or []:
                            oid = sh.get("orderId")
                            if oid:
                                captured[oid] = (current_status_label, sh)
                except Exception:
                    pass

        page.on("response", on_response)

        # Load Active Orders directly on Upcoming tile
        upcoming_url = "https://seller.flipkart.com/index.html#dashboard/active-orders?query=%7B%22activeShipmentTile%22%3A%22upcoming%22%7D"
        page.goto(upcoming_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(8000)

        if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
            browser.close()
            print(
                "FLIPKART_SESSION_EXPIRED: Redirected to Flipkart login. "
                "Re-run scraper/save_flipkart_session.py and update FLIPKART_SESSION_JSON.",
                file=sys.stderr,
            )
            sys.exit(2)

        if not captured:
            tile_up = page.locator("text=Upcoming Orders").first
            if tile_up.count() > 0:
                tile_up.click()
                page.wait_for_timeout(7000)

        # Click "To Accept" tile for Pending to Accept orders
        current_status_label = "Pending"
        tile_accept = page.locator("text=To Accept").first
        if tile_accept.count() > 0:
            tile_accept.click()
            page.wait_for_timeout(7000)

        browser.close()

    return list(captured.values())


def parse_fk_ist_timestamp(raw: str | None) -> str | None:
    """Parse Flipkart '2026-12-12T19:54:09' (IST) into ISO-8601 UTC string."""
    if not raw:
        return None
    s = str(raw).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def transform_flipkart_shipments(
    items: list[tuple[str, dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert Flipkart GraphQL shipments into oms_orders & sku_catalog rows."""
    now_iso = datetime.now(timezone.utc).isoformat()
    records_by_sub_id: dict[str, dict[str, Any]] = {}
    seen_skus: dict[str, dict[str, Any]] = {}

    for status_label, sh in items:
        oid = str(sh.get("orderId") or "").strip()
        if not oid:
            continue

        order_date_iso = parse_fk_ist_timestamp(sh.get("creationTime"))
        payment_mode = str(sh.get("paymentMode") or "").lower()
        order_type = "COD" if payment_mode == "cod" else "PrePaid"
        seller_price = float(sh.get("sellerPrice") or 0.0)

        specs = (sh.get("shipmentContents") or {}).get("shipmentGroupSpecs") or []
        spec_product = ((specs[0].get("listing") or {}).get("product") or {}) if specs else {}
        sku = str(spec_product.get("sku") or spec_product.get("fsn") or "UNKNOWN_SKU").strip()
        fsn = str(spec_product.get("fsn") or "").strip() or None
        title = str(spec_product.get("displayTitle") or spec_product.get("title") or sku).strip()
        img_url = str(spec_product.get("primaryImageUrl") or "").strip()

        order_items = sh.get("shipmentOrderItems") or []
        item_count = max(len(order_items), 1)
        per_item_total = round(seller_price / item_count, 2)

        for idx, oi in enumerate(order_items or [{}]):
            item_id = str(oi.get("orderItemId") or f"{oid}_{idx}").strip()
            sub_id = f"FKSC_{item_id}"
            qty = int(oi.get("quantity") or (specs[0].get("quantity") if specs else 1) or 1)
            unit_price = round(per_item_total / max(qty, 1), 2)

            records_by_sub_id[sub_id] = {
                "channel_sub_order_id": sub_id,
                "channel_order_id": oid,
                "order_date": order_date_iso,
                "channel_name": "ARK TRADERS - Flipkart",
                "order_status": status_label,
                "order_type": order_type,
                "category_name": "MISC",
                "product_sku_code": sku,
                "product_name": title[:200],
                "listing_sku_code": fsn,
                "qty": qty,
                "selling_price_per_item": unit_price,
                "total": per_item_total,
                "cod_collectible": per_item_total if order_type == "COD" else 0.0,
                "synced_at": now_iso,
            }

            if sku and sku not in seen_skus:
                seen_skus[sku] = {
                    "product_sku_code": sku,
                    "display_name": title[:200],
                    "category_name": "MISC",
                    "image_url": img_url,
                    "updated_at": now_iso,
                }

    return list(records_by_sub_id.values()), list(seen_skus.values())


def sync_flipkart_to_supabase(records: list[dict[str, Any]], skus: list[dict[str, Any]]) -> None:
    """Tally against OMSGuru orders and upsert missing Upcoming / Pending Flipkart orders."""
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    client = create_client(url, key)

    order_ids = sorted({r["channel_order_id"] for r in records if r.get("channel_order_id")})
    existing_omsguru_oids: set[str] = set()
    stale_fksc_ids: list[str] = []

    for i in range(0, len(order_ids), 100):
        chunk_oids = order_ids[i : i + 100]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, channel_order_id")
            .in_("channel_order_id", chunk_oids)
            .execute()
        )
        for row in res.data or []:
            if not row["channel_sub_order_id"].startswith("FKSC_"):
                existing_omsguru_oids.add(row["channel_order_id"])

        for row in res.data or []:
            if row["channel_sub_order_id"].startswith("FKSC_") and row["channel_order_id"] in existing_omsguru_oids:
                stale_fksc_ids.append(row["channel_sub_order_id"])

    if stale_fksc_ids:
        client.table("oms_orders").delete().in_("channel_sub_order_id", stale_fksc_ids).execute()
        print(f"Cleaned up {len(stale_fksc_ids)} FKSC_ placeholder(s) now covered by OMSGuru.")

    to_upsert = [r for r in records if r["channel_order_id"] not in existing_omsguru_oids]
    if not to_upsert:
        print("All Flipkart Upcoming/Pending orders are already covered by OMSGuru.")
        return

    if skus:
        client.table("sku_catalog").upsert(
            skus, on_conflict="product_sku_code", ignore_duplicates=True
        ).execute()

    for i in range(0, len(to_upsert), 200):
        chunk = to_upsert[i : i + 200]
        client.table("oms_orders").upsert(chunk, on_conflict="channel_sub_order_id").execute()
    print(f"Upserted {len(to_upsert)} Flipkart (Upcoming/Pending) order item(s) to oms_orders.")


def main() -> None:
    load_dotenv()
    raw = fetch_flipkart_tiles(DEFAULT_SESSION_PATH)
    records, skus = transform_flipkart_shipments(raw)
    upcoming_cnt = sum(1 for r in records if r["order_status"] == "Upcoming")
    pending_cnt = sum(1 for r in records if r["order_status"] == "Pending")
    total_val = sum(r["total"] for r in records)
    print(
        f"Flipkart fetched: {len(records)} items (Upcoming={upcoming_cnt}, Pending={pending_cnt}, ₹{total_val:,.2f})"
    )
    sync_flipkart_to_supabase(records, skus)


if __name__ == "__main__":
    main()

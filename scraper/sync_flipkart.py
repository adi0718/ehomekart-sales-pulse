"""
sync_flipkart.py - Fetch Flipkart Seller Hub Upcoming, To Accept, To Pack,
To Dispatch, and In Transit orders by letting Flipkart's authenticated SPA
fetch each tile cleanly, resolving FINAL EK-SKU via SkuMapper, and tallying
against oms_orders.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from sku_mapper import SkuMapper
from amazon_session_store import (
    FLIPKART_OBJECT_NAME,
    close_portal_context,
    load_office_env,
    open_portal_context,
)
from auto_relogin import try_auto_relogin

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "flipkart_session.json"

FLIPKART_TILES = [
    ("upcoming", "Upcoming"),
    ("pendingToAccept", "Pending"),
    ("pendingToPack", "Packed"),
    ("pendingToDispatch", "Ready to ship"),
    ("inTransit", "In Transit"),
]


def fetch_flipkart_shipments(session_path: Path) -> list[tuple[str, dict[str, Any]]]:
    """Visit each Flipkart Active Orders tile via reload so SPA fires GraphQL with valid headers."""
    from playwright.sync_api import sync_playwright

    results: dict[str, tuple[str, dict[str, Any]]] = {}

    with sync_playwright() as p:
        try:
            browser, context, source, profile_dir = open_portal_context(
                p,
                profile_name="flipkart",
                cloud_object_name=FLIPKART_OBJECT_NAME,
                env_keys=("FLIPKART_SESSION_JSON",),
                local_fallbacks=[
                    session_path,
                    Path(__file__).resolve().parent / "flipkart_session_slim.json",
                ],
                tmp_out=Path(__file__).resolve().parent / "_tmp_flipkart_session.json",
                domain_filter="flipkart.",
                headless=True,
                viewport={"width": 1366, "height": 860},
            )
            print(f"Loaded Flipkart session from {source}")
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
        try:
            from playwright_utils import attach_fast_asset_blocking
            attach_fast_asset_blocking(context, allow_visuals=False)
        except Exception:
            pass
        page = context.pages[0] if context.pages else context.new_page()
        logged_in_ok = True

        current_label = "Upcoming"
        last_page_info: dict[str, Any] = {}
        graphql_seen = [0]
        fsg_rows_seen = [0]
        seen_ops: list[str] = []

        def _is_shipment_graphql(resp: Any) -> bool:
            if "orchestrator/graphql" not in resp.url or resp.status != 200:
                return False
            pd = resp.request.post_data or ""
            return ("GetShipmentListByOrderId" in pd) or ("filteredShipmentGroups" in pd) or ("shipment" in pd.lower())

        def _tile_looks_empty() -> bool:
            try:
                txt = (page.locator("body").inner_text(timeout=1500) or "").lower()
                return any(
                    m in txt
                    for m in (
                        "no shipments",
                        "no orders",
                        "0 shipments",
                        "0 orders",
                        "no records found",
                        "nothing to show",
                    )
                )
            except Exception:
                return False

        def on_response(resp: Any) -> None:
            if "orchestrator/graphql" in resp.url and resp.status == 200:
                try:
                    op_name = ""
                    pd = resp.request.post_data or ""
                    if "operationName" in pd:
                        import json as _json
                        try:
                            op_name = str(_json.loads(pd).get("operationName") or "")
                        except Exception:
                            pass
                    if op_name and op_name not in seen_ops and len(seen_ops) < 8:
                        seen_ops.append(op_name)
                    data = resp.json()
                    fsg = (data.get("data") or {}).get("filteredShipmentGroups") or {}
                    if not fsg:
                        return
                    graphql_seen[0] += 1
                    last_page_info["hasMore"] = bool((fsg.get("pageInfo") or {}).get("hasMore"))
                    last_page_info["total"] = (fsg.get("pageInfo") or {}).get("total")
                    for sg in fsg.get("shipmentGroups") or []:
                        for sh in sg.get("shipments") or []:
                            oid = sh.get("orderId")
                            if oid and oid not in results:
                                results[oid] = (current_label, sh)
                                fsg_rows_seen[0] += 1
                except Exception:
                    pass

        page.on("response", on_response)

        def _looks_logged_out() -> bool:
            low_url = (page.url or "").lower()
            if "login" in low_url:
                return True
            try:
                if page.locator("input[type='password']").count() > 0:
                    return True
                txt = (page.locator("body").inner_text(timeout=1200) or "").lower()
                return any(
                    m in txt
                    for m in (
                        "existing seller?",
                        "start selling",
                        "become a seller",
                        "sell online",
                        "explore our product recommendations",
                    )
                )
            except Exception:
                return False

        try:
            for idx, (tile_key, status_label) in enumerate(FLIPKART_TILES):
                t_tile = time.time()
                current_label = status_label
                last_page_info.clear()
                graphql_seen[0] = 0
                fsg_rows_seen[0] = 0
                seen_ops.clear()
                did_reload = False
                did_click = False
                query = quote(f'{{"activeShipmentTile":"{tile_key}"}}')
                url = f"https://seller.flipkart.com/index.html#dashboard/active-orders?query={query}"

                try:
                    with page.expect_response(_is_shipment_graphql, timeout=5500):
                        page.goto(url, wait_until="domcontentloaded", timeout=60000)
                except Exception:
                    pass
                page.wait_for_timeout(400)
                # Auto-dismiss Flipkart's new-dashboard "Dispatch Faster, Scale Bigger!" promo modal
                try:
                    skip_btn = page.get_by_role("button", name="Skip for Later").first
                    if skip_btn.count() > 0 and skip_btn.is_visible():
                        skip_btn.click(timeout=2000)
                        page.wait_for_timeout(300)
                except Exception:
                    pass
                t_goto = time.time() - t_tile

                # Fail fast on Flipkart marketing/logged-out landing page (don't waste 75s reloading 5 tiles!)
                if graphql_seen[0] == 0 and _looks_logged_out():
                    relogin_ok, _ = try_auto_relogin(page, "flipkart")
                    if relogin_ok:
                        graphql_seen[0] = 0
                        fsg_rows_seen[0] = 0
                        try:
                            with page.expect_response(_is_shipment_graphql, timeout=6500):
                                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        except Exception:
                            page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(600)
                    if graphql_seen[0] == 0 and _looks_logged_out():
                        logged_in_ok = False
                        print(
                            "FLIPKART_SESSION_EXPIRED: Flipkart redirected to logged-out seller landing page "
                            "(not logged in). Re-login via Phone Re-Login or run scraper/save_flipkart_session.py.",
                            file=sys.stderr,
                            flush=True,
                        )
                        sys.exit(2)

                is_empty_after_goto = _tile_looks_empty()

                if graphql_seen[0] == 0 and not is_empty_after_goto:
                    did_reload = True
                    try:
                        with page.expect_response(_is_shipment_graphql, timeout=4500):
                            page.reload(wait_until="domcontentloaded", timeout=60000)
                    except Exception:
                        pass
                    page.wait_for_timeout(300)

                if tile_key in {"pendingToAccept", "pendingToPack"} and fsg_rows_seen[0] == 0 and not _tile_looks_empty():
                    order_id_btn = page.locator("button:has-text('Order ID'), [role='button']:has-text('Order ID'), span:has-text('Order ID')").last
                    if order_id_btn.count() > 0 and order_id_btn.is_visible():
                        did_click = True
                        try:
                            with page.expect_response(_is_shipment_graphql, timeout=4500):
                                order_id_btn.click(force=True)
                        except Exception:
                            pass
                        page.wait_for_timeout(400)

                snippet = ""
                if graphql_seen[0] == 0:
                    try:
                        snippet = " ".join((page.locator("body").inner_text(timeout=800) or "").split())[:90]
                    except Exception:
                        pass
                print(
                    f"[FK_TILE] {tile_key} goto={t_goto:.1f}s total={time.time()-t_tile:.1f}s "
                    f"gql={graphql_seen[0]} rows={fsg_rows_seen[0]} empty={is_empty_after_goto} "
                    f"reload={did_reload} click={did_click} ops={seen_ops}"
                    + (f" txt={snippet!r}" if snippet else ""),
                    flush=True,
                )

                if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                    relogin_ok, _ = try_auto_relogin(page, "flipkart")
                    if relogin_ok:
                        graphql_seen[0] = 0
                        fsg_rows_seen[0] = 0
                        try:
                            with page.expect_response(_is_shipment_graphql, timeout=6500):
                                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        except Exception:
                            page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(600)
                        if tile_key in {"pendingToAccept", "pendingToPack"} and fsg_rows_seen[0] == 0 and not _tile_looks_empty():
                            order_id_btn = page.locator("button:has-text('Order ID'), [role='button']:has-text('Order ID'), span:has-text('Order ID')").last
                            if order_id_btn.count() > 0 and order_id_btn.is_visible():
                                try:
                                    with page.expect_response(_is_shipment_graphql, timeout=4500):
                                        order_id_btn.click(force=True)
                                except Exception:
                                    pass
                                page.wait_for_timeout(400)
                if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                    logged_in_ok = False
                    print(
                        "FLIPKART_SESSION_EXPIRED: Redirected to Flipkart login. "
                        "Re-run scraper/save_flipkart_session.py and update FLIPKART_SESSION_JSON.",
                        file=sys.stderr,
                    )
                    sys.exit(2)

                if tile_key in {"upcoming", "pendingToAccept"} and last_page_info.get("hasMore"):
                    try:
                        next_btn = page.locator("[data-testid='next-page-button'], button[aria-label='Next Page']").first
                        if next_btn.count() > 0:
                            next_btn.scroll_into_view_if_needed(timeout=5000)
                            try:
                                with page.expect_response(_is_shipment_graphql, timeout=4500):
                                    next_btn.click(force=True, timeout=10000)
                            except Exception:
                                page.wait_for_timeout(1200)
                    except Exception as exc:
                        print(f"[WARN] Could not paginate {tile_key} page 2: {exc}")
        finally:
            close_portal_context(
                browser,
                context,
                cloud_object_name=FLIPKART_OBJECT_NAME,
                domain_filter="flipkart.",
                profile_dir=profile_dir,
                persist_cloud=logged_in_ok,
            )

    return list(results.values())


def parse_fk_ist_timestamp(raw: str | None) -> str | None:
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
    mapper: SkuMapper,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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
        tracking = sh.get("tracking") or {}
        courier = str(tracking.get("courierName") or tracking.get("logisticsPartner") or "").strip() or None
        tracker = str(tracking.get("trackingId") or "").strip() or None

        order_items = sh.get("shipmentOrderItems") or []
        item_count = max(len(order_items), 1)
        per_item_default = round(seller_price / item_count, 2)

        for idx, oi in enumerate(order_items or [{}]):
            item_id = str(oi.get("orderItemId") or f"{oid}_{idx}").strip()
            oi_listing = str(oi.get("listingId") or "").strip()
            # Match order_item to its specific shipmentGroupSpec instead of always specs[0]
            matched_spec = next(
                (
                    sp
                    for sp in specs
                    if (oi_listing and str((sp.get("listing") or {}).get("listingId") or "").strip() == oi_listing)
                    or str(sp.get("orderItemId") or "").strip() == item_id
                ),
                specs[idx] if idx < len(specs) else (specs[0] if specs else {}),
            )
            spec_product = ((matched_spec.get("listing") or {}).get("product") or {}) if matched_spec else {}
            raw_sku = str(spec_product.get("sku") or spec_product.get("fsn") or oi.get("sku") or "UNKNOWN_SKU").strip()
            fsn = str(spec_product.get("fsn") or "").strip()
            listing_id = str((matched_spec.get("listing") or {}).get("listingId") or oi_listing or fsn).strip()
            title = str(spec_product.get("displayTitle") or spec_product.get("title") or raw_sku).strip()
            img_url = str(spec_product.get("primaryImageUrl") or "").strip()

            resolved = mapper.resolve("ARK TRADERS - Flipkart", raw_sku, listing_id or fsn)
            final_sku = resolved["product_sku_code"]

            shipment_id = str(sh.get("shipmentId") or "").strip()
            sub_id = f"FKSC_{shipment_id}" if shipment_id else f"FKSC_{item_id}"
            qty = int(oi.get("quantity") or (matched_spec.get("quantity") if matched_spec else 1) or 1)
            item_total = float(oi.get("sellerPrice") or oi.get("price") or per_item_default)
            unit_price = round(item_total / max(qty, 1), 2)

            records_by_sub_id[sub_id] = {
                "channel_sub_order_id": sub_id,
                "channel_order_id": oid,
                "order_date": order_date_iso,
                "channel_name": "ARK TRADERS - Flipkart",
                "order_status": status_label,
                "order_type": order_type,
                "category_name": resolved["category_name"],
                "product_sku_code": final_sku,
                "channel_sku_raw": resolved["channel_sku_raw"],
                "brand": resolved["brand"],
                "pack_qty": resolved["pack_qty"],
                "product_name": title[:200],
                "listing_sku_code": fsn or None,
                "qty": qty,
                "selling_price_per_item": unit_price,
                "total": item_total,
                "cod_collectible": item_total if order_type == "COD" else 0.0,
                "shipping_company": courier,
                "shipment_tracker": tracker,
                "synced_at": now_iso,
            }

            if final_sku and final_sku not in seen_skus:
                seen_skus[final_sku] = {
                    "product_sku_code": final_sku,
                    "display_name": title[:200],
                    "category_name": resolved["category_name"],
                    "image_url": img_url,
                    "updated_at": now_iso,
                }

    # Tag multi-shipment splits in memory (persisted to Storage ledger, stripped before DB upsert)
    records = list(records_by_sub_id.values())
    oid_counts: dict[str, int] = {}
    for r in records:
        oid_k = str(r.get("channel_order_id") or "").strip()
        if oid_k:
            oid_counts[oid_k] = oid_counts.get(oid_k, 0) + 1
    for r in records:
        cnt = oid_counts.get(str(r.get("channel_order_id") or "").strip(), 1)
        r["_is_multi_shipment_split"] = cnt > 1
        r["_split_group_size"] = cnt

    return records, list(seen_skus.values())


def sync_flipkart_to_supabase(items: list[tuple[str, dict[str, Any]]]) -> None:
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    client = create_client(url, key)
    mapper = SkuMapper.from_supabase(client)
    records, skus = transform_flipkart_shipments(items, mapper)

    upcoming_cnt = sum(1 for r in records if r["order_status"] == "Upcoming")
    pending_cnt = sum(1 for r in records if r["order_status"] == "Pending")
    total_val = sum(r["total"] for r in records)
    print(
        f"Flipkart fetched: {len(records)} items (Upcoming={upcoming_cnt}, Pending={pending_cnt}, ₹{total_val:,.2f})"
    )

    current_fk_sub_ids = {r["channel_sub_order_id"] for r in records}
    cutoff_14d = (datetime.now(timezone.utc) - __import__("datetime").timedelta(days=14)).isoformat()
    existing_fksc_res = (
        client.table("oms_orders")
        .select("channel_sub_order_id, channel_order_id, order_status")
        .like("channel_sub_order_id", "FKSC_%")
        .gte("order_date", cutoff_14d)
        .execute()
    )
    existing_fksc_rows = existing_fksc_res.data or []
    all_oids = sorted(
        {r["channel_order_id"] for r in records if r.get("channel_order_id")}
        | {r["channel_order_id"] for r in existing_fksc_rows if r.get("channel_order_id")}
    )
    existing_omsguru_oids: set[str] = set()
    stale_fksc_ids: list[str] = []

    from fk_split_handler import compute_uncovered_fk_records

    omsguru_rows: list[dict[str, Any]] = []
    for i in range(0, len(all_oids), 100):
        chunk_oids = all_oids[i : i + 100]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, channel_order_id, shipment_tracker, invoice_number")
            .in_("channel_order_id", chunk_oids)
            .execute()
        )
        for row in res.data or []:
            if not str(row.get("channel_sub_order_id") or "").startswith("FKSC_"):
                existing_omsguru_oids.add(row["channel_order_id"])
                omsguru_rows.append(row)

    to_upsert, fully_covered_oids = compute_uncovered_fk_records(records, omsguru_rows)
    uncovered_sub_ids = {r["channel_sub_order_id"] for r in to_upsert}

    for row in existing_fksc_rows:
        sub_id = row["channel_sub_order_id"]
        oid = row["channel_order_id"]
        if oid in fully_covered_oids:
            stale_fksc_ids.append(sub_id)
        elif row.get("order_status") in ("Upcoming", "Pending", "Packed", "Ready to ship") and sub_id not in current_fk_sub_ids and sub_id not in uncovered_sub_ids:
            stale_fksc_ids.append(sub_id)

    if stale_fksc_ids:
        for i in range(0, len(stale_fksc_ids), 100):
            client.table("oms_orders").delete().in_("channel_sub_order_id", stale_fksc_ids[i : i + 100]).execute()
        print(f"Cleaned up {len(stale_fksc_ids)} covered/cancelled FKSC_ placeholder(s).")

    if not to_upsert:
        print("All Flipkart active/upcoming orders are already covered by OMSGuru.")
        return

    # Strip internal split metadata keys before Supabase upsert (persisted in Storage ledger instead)
    db_rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in to_upsert]

    if skus:
        client.table("sku_catalog").upsert(
            skus, on_conflict="product_sku_code", ignore_duplicates=True
        ).execute()

    for i in range(0, len(db_rows), 200):
        chunk = db_rows[i : i + 200]
        client.table("oms_orders").upsert(chunk, on_conflict="channel_sub_order_id").execute()
    print(f"Upserted {len(db_rows)} Flipkart (Upcoming/Active) order item(s) to oms_orders.")


def main() -> None:
    load_office_env(Path(__file__).resolve().parent.parent / ".env")
    raw = fetch_flipkart_shipments(DEFAULT_SESSION_PATH)
    sync_flipkart_to_supabase(raw)


if __name__ == "__main__":
    main()

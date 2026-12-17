"""
sync_amazon_sc.py - Fetch Amazon Seller Central orders (Pending & All) via
/orders-api/search?limit=100 inside an authenticated Playwright session,
resolve FINAL EK-SKU via SkuMapper, reconcile exact timestamps, and clean up
stale/canceled AMZSC_ placeholders.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from sku_mapper import SkuMapper
from amazon_session_store import OBJECT_NAME, close_portal_context, load_office_env, open_portal_context
from auto_relogin import try_auto_relogin

IST = ZoneInfo("Asia/Kolkata")
SCRAPER_DIR = Path(__file__).resolve().parent
DEFAULT_SESSION_PATH = SCRAPER_DIR / "amazon_session_slim.json"
DEFAULT_FULL_SESSION_PATH = SCRAPER_DIR / "amazon_session.json"
_STD_AMZ_OID_RE = re.compile(r"^\d{3}-\d{7}-\d{7}$")


def fetch_seller_central_orders(
    session_path: Path, max_orders: int = 1200, days: int = 3
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch Pending + recent All orders via Seller Central's /orders-api/search endpoint.

    Returns (orders, fetch_complete). Stops early on `all` once pages pass the `days` lookback
    window so lifetime totals (60k+) never falsely mark the run partial and block Pending cleanup.
    """
    from playwright.sync_api import sync_playwright

    captured_orders: dict[str, dict[str, Any]] = {}
    fetch_complete = True

    with sync_playwright() as p:
        try:
            browser, context, source, profile_dir = open_portal_context(
                p,
                profile_name="amazon_ads_sc",
                cloud_object_name=OBJECT_NAME,
                env_keys=("AMAZON_ADS_SESSION_JSON", "AMAZON_SESSION_JSON"),
                local_fallbacks=[session_path, DEFAULT_SESSION_PATH, DEFAULT_FULL_SESSION_PATH],
                tmp_out=SCRAPER_DIR / "_tmp_sc_session.json",
                domain_filter="amazon.",
                headless=True,
                viewport={"width": 1366, "height": 860},
                user_agent=(
                    None
                    if os.name == "nt"
                    else (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    )
                ),
                args=["--disable-blink-features=AutomationControlled"],
            )
            print(f"Loaded Seller Central session from {source}")
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
        page = context.pages[0] if context.pages else context.new_page()
        logged_in_ok = True
        try:
            page.goto(
                "https://sellercentral.amazon.in/orders-v3/fba/pending?sort=order_date_desc&page=1",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            page.wait_for_timeout(3500)

            if "account-switcher" in page.url.lower():
                try:
                    ehk_btn = page.get_by_role("button", name="eHomeKart").first
                    if ehk_btn.count() > 0:
                        ehk_btn.click()
                        page.wait_for_timeout(400)
                    ind_btn = page.get_by_role("button", name="India").first
                    if ind_btn.count() > 0:
                        ind_btn.click()
                        page.wait_for_timeout(400)
                    sel_btn = page.get_by_role("button", name="Select account").first
                    if sel_btn.count() > 0:
                        sel_btn.click()
                        page.wait_for_timeout(4000)
                except Exception as exc:
                    print(f"Note: account-switcher auto-select failed ({exc})")

            cur = page.url.lower()
            if "ap/signin" in cur or "signin" in cur or page.locator("input[type='password']").count() > 0:
                relogin_ok, _ = try_auto_relogin(page, "amazon")
                if relogin_ok:
                    page.goto(
                        "https://sellercentral.amazon.in/orders-v3/fba/pending?sort=order_date_desc&page=1",
                        wait_until="domcontentloaded",
                        timeout=60000,
                    )
                    page.wait_for_timeout(3500)
                    if "account-switcher" in page.url.lower():
                        try:
                            ehk_btn = page.get_by_role("button", name="eHomeKart").first
                            if ehk_btn.count() > 0:
                                ehk_btn.click()
                                page.wait_for_timeout(400)
                            ind_btn = page.get_by_role("button", name="India").first
                            if ind_btn.count() > 0:
                                ind_btn.click()
                                page.wait_for_timeout(400)
                            sel_btn = page.get_by_role("button", name="Select account").first
                            if sel_btn.count() > 0:
                                sel_btn.click()
                                page.wait_for_timeout(4000)
                        except Exception as exc:
                            print(f"Note: account-switcher auto-select failed ({exc})")
                    cur = page.url.lower()
            if "ap/signin" in cur or "signin" in cur or page.locator("input[type='password']").count() > 0:
                logged_in_ok = False
                print(
                    "AMAZON_SESSION_EXPIRED: Redirected to Amazon sign-in. "
                    "Use Phone Re-Login or run scraper/save_amazon_session.py.",
                    file=sys.stderr,
                )
                sys.exit(2)

            cutoff_epoch = (datetime.now(timezone.utc) - timedelta(days=max(days, 1) + 1)).timestamp()
            for order_status_filter in ("pending", "all"):
                offset = 0
                while offset < max_orders:
                    api_url = (
                        f"https://sellercentral.amazon.in/orders-api/search"
                        f"?limit=100&offset={offset}&sort=order_date_desc"
                        f"&fulfillmentType=fba&orderStatus={order_status_filter}"
                        f"&forceOrdersTableRefreshTrigger=false"
                    )
                    data = page.evaluate(
                        """async (url) => {
                            const r = await fetch(url, { credentials: 'include' });
                            if (!r.ok) return { error: r.status };
                            const txt = await r.text();
                            try {
                                return JSON.parse(txt);
                            } catch {
                                return { error: 'non_json', status: r.status, url: r.url };
                            }
                        }""",
                        api_url,
                    )
                    if not isinstance(data, dict) or data.get("error"):
                        print(f"[WARN] Seller Central API error on {order_status_filter} offset={offset}: {data}")
                        fetch_complete = False
                        break
                    batch = data.get("orders") or []
                    batch_epochs: list[float] = []
                    for o in batch:
                        oid = o.get("amazonOrderId")
                        if oid and oid not in captured_orders:
                            captured_orders[oid] = o
                        if o.get("orderDate") is not None:
                            try:
                                batch_epochs.append(float(o["orderDate"]))
                            except Exception:
                                pass
                    total = int(data.get("total") or 0)
                    offset += len(batch)
                    if not batch or offset >= total:
                        break
                    if order_status_filter != "pending" and batch_epochs and min(batch_epochs) < cutoff_epoch:
                        break
                else:
                    # Hit offset >= max_orders while more recent orders may still remain
                    if total > offset:
                        print(f"[WARN] Seller Central {order_status_filter} hit max_orders cap ({offset}/{total}); marking partial.")
                        fetch_complete = False
        except Exception as exc:
            print(f"[WARN] Seller Central fetch exception: {exc}")
            fetch_complete = False
        finally:
            close_portal_context(
                browser,
                context,
                cloud_object_name=OBJECT_NAME,
                domain_filter="amazon.",
                profile_dir=profile_dir,
                persist_cloud=logged_in_ok,
            )

    return list(captured_orders.values()), fetch_complete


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
        if not oid or not _STD_AMZ_OID_RE.match(oid):
            # Exclude Amazon FBA Removal / Disposal / MCF orders (e.g. S02-xxxxxxx-xxxxxxx)
            continue

        sales_ch = str(o.get("salesChannel") or "").strip().lower()
        order_type_str = str(o.get("orderType") or "").strip().lower()
        if "non-amazon" in sales_ch or "removal" in order_type_str or "disposal" in order_type_str:
            continue

        epoch = o.get("orderDate")
        if epoch is None:
            continue
        order_dt = datetime.fromtimestamp(float(epoch), tz=timezone.utc)
        if order_dt < cutoff_utc:
            continue

        status = str(o.get("orderFulfillmentStatus") or "Pending").strip()
        if status.lower() in ("canceled", "cancelled"):
            status = "Cancelled"
        if status.lower() == "shipping" and all(
            float((it.get("unitPrice") or {}).get("Amount") or 0.0) <= 0.0
            for it in (o.get("orderItems") or [])
        ):
            continue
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
            total = round(unit_price * qty, 2) if qty > 0 else 0.0

            resolved = mapper.resolve(channel_name, raw_sku, asin)
            final_sku = resolved["product_sku_code"]

            records.append({
                "channel_sub_order_id": sub_id,
                "channel_order_id": oid,
                "order_date": order_dt.isoformat(),
                "channel_name": channel_name,
                "order_status": status,
                "order_type": order_type,
                "category_name": resolved["category_name"],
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
                    "category_name": resolved["category_name"],
                    "image_url": item.get("imageUrl") or "",
                    "updated_at": now_iso,
                }

    return records, list(seen_skus.values())


def sync_sc_to_supabase(raw_orders: list[dict[str, Any]], days: int, fetch_complete: bool = True) -> None:
    """Deduplicate against OMSGuru, remove stale Pending rows, and upsert current SC orders."""
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    client = create_client(url, key)
    mapper = SkuMapper.from_supabase(client)
    records, skus = transform_sc_orders(raw_orders, days=days, mapper=mapper)

    sc_pending_cnt = sum(1 for r in records if r["order_status"] == "Pending")
    sc_total_val = sum(r["total"] for r in records)
    print(
        f"Seller Central fetched: {len(raw_orders)} orders -> {len(records)} items "
        f"(Pending={sc_pending_cnt}, ₹{sc_total_val:,.2f})"
    )

    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max(days, 1) + 2)).isoformat()
    existing_amzsc_res = (
        client.table("oms_orders")
        .select("channel_sub_order_id, channel_order_id, order_status")
        .like("channel_sub_order_id", "AMZSC_%")
        .gte("order_date", cutoff_iso)
        .execute()
    )
    current_sc_sub_ids = {r["channel_sub_order_id"] for r in records}

    order_ids = sorted(
        {r["channel_order_id"] for r in records if r.get("channel_order_id")}
        | {r["channel_order_id"] for r in (existing_amzsc_res.data or []) if r.get("channel_order_id")}
    )
    existing_omsguru_oids: set[str] = set()
    for i in range(0, len(order_ids), 100):
        chunk_oids = order_ids[i : i + 100]
        res = (
            client.table("oms_orders")
            .select("channel_sub_order_id, channel_order_id")
            .in_("channel_order_id", chunk_oids)
            .execute()
        )
        for row in res.data or []:
            if not row["channel_sub_order_id"].startswith("AMZSC_"):
                existing_omsguru_oids.add(row["channel_order_id"])

    # Clean up AMZSC_ placeholders that are now in OMSGuru, vanished from SC, or are non-order removal IDs (S02-...)
    stale_amzsc_ids: list[str] = []
    for row in existing_amzsc_res.data or []:
        sub_id = row["channel_sub_order_id"]
        oid = str(row.get("channel_order_id") or "")
        if not _STD_AMZ_OID_RE.match(oid):
            stale_amzsc_ids.append(sub_id)
        elif oid in existing_omsguru_oids:
            stale_amzsc_ids.append(sub_id)
        elif fetch_complete and row.get("order_status") == "Pending" and sub_id not in current_sc_sub_ids:
            stale_amzsc_ids.append(sub_id)

    if not fetch_complete:
        print("[WARN] Partial Seller Central fetch (cap or API error); preserving unmatched AMZSC_ Pending rows.")

    if stale_amzsc_ids:
        for i in range(0, len(stale_amzsc_ids), 100):
            client.table("oms_orders").delete().in_("channel_sub_order_id", stale_amzsc_ids[i : i + 100]).execute()
        print(f"Cleaned up {len(stale_amzsc_ids)} stale/covered AMZSC_ placeholder(s).")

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

    # Reconcile Cancelled status from Seller Central onto already-synced OMSGuru rows
    sc_cancelled_oids = sorted(
        {
            r["channel_order_id"]
            for r in records
            if r.get("channel_order_id") in existing_omsguru_oids and r.get("order_status") == "Cancelled"
        }
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    for i in range(0, len(sc_cancelled_oids), 100):
        chunk_oids = sc_cancelled_oids[i : i + 100]
        client.table("oms_orders").update({"order_status": "Cancelled", "synced_at": now_iso}).in_(
            "channel_order_id", chunk_oids
        ).neq("order_status", "Cancelled").execute()
    if sc_cancelled_oids:
        print(f"Reconciled Cancelled status for {len(sc_cancelled_oids)} existing Amazon order(s).")

    to_upsert = [r for r in records if r["channel_order_id"] not in existing_omsguru_oids]
    if not to_upsert:
        print("All Seller Central orders are already covered by OMSGuru.")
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
    load_office_env(SCRAPER_DIR.parent / ".env")
    parser = argparse.ArgumentParser(description="Sync Amazon Seller Central orders to Supabase.")
    parser.add_argument("--days", type=int, default=3, help="Lookback days (default: 3)")
    parser.add_argument("--max-orders", type=int, default=1200, help="Max orders per query (default: 1200)")
    parser.add_argument("--session", type=str, default=str(DEFAULT_SESSION_PATH))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    raw, fetch_complete = fetch_seller_central_orders(
        Path(args.session), max_orders=args.max_orders, days=args.days
    )
    if args.dry_run:
        records, _ = transform_sc_orders(raw, days=args.days, mapper=SkuMapper([]))
        total_val = sum(r["total"] for r in records)
        print(f"[DRY RUN] Seller Central fetched: {len(raw)} orders (complete={fetch_complete}) -> {len(records)} items (₹{total_val:,.2f})")
        return

    sync_sc_to_supabase(raw, days=args.days, fetch_complete=fetch_complete)


if __name__ == "__main__":
    main()

"""
oms_process_orders.py - Process New orders in OMSGuru (Amazon Flex Picklists, Amazon DF, FirstCry),
download generated Packing Documents/Invoices, save per-channel into Google Drive DAILY_PACKING_SLIPS,
and push PNG status alerts via ntfy.

Usage:
  python scraper/oms_process_orders.py --batch-id 24625001 --dry-run
  python scraper/oms_process_orders.py --batch-id 24625001
  python scraper/oms_process_orders.py --channel flex
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import (
    OMS_OBJECT_NAME,
    close_portal_context,
    load_office_env,
    open_portal_context,
)
from drive_docs import get_channel_dir, save_channel_doc

IST = timezone(timedelta(hours=5, minutes=30))
OMS_BASE = "https://client.omsguru.com"


def now_ist() -> datetime:
    return datetime.now(IST)


def _ensure_warehouse_and_reload(page: Page) -> None:
    wh_changed = page.evaluate(
        """() => {
          const sel = document.getElementById('warehouseSelector');
          if (!sel || sel.value !== '-1') return false;
          const opt = Array.from(sel.options).find(o => o.value && o.value !== '-1');
          if (!opt) return false;
          if (window.jQuery) window.jQuery('#warehouseSelector').val(opt.value).trigger('change');
          else { sel.value = opt.value; sel.dispatchEvent(new Event('change', { bubbles: true })); }
          return true;
        }"""
    )
    if wh_changed:
        page.wait_for_timeout(3000)


def _get_notification_links(page: Page) -> list[dict[str, str]]:
    page.goto(f"{OMS_BASE}/notifications", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('table tbody tr, .list-group-item')).slice(0, 20).map(row => {
          const a = row.querySelector('a[href*="/orders/download/"]');
          return {
            txt: (row.innerText || '').replace(/\\s+/g, ' ').trim(),
            href: a ? (a.getAttribute('href') || '') : ''
          };
        }).filter(x => x.href)"""
    )


def _download_packing_docs(
    ctx: Any,
    page: Page,
    prev_hrefs: set[str],
    channel_label: str,
    batch_name: str,
    wait_sec: int = 45,
) -> list[Path]:
    saved_paths: list[Path] = []
    deadline = time.time() + wait_sec
    target_href = ""

    while time.time() < deadline:
        links = _get_notification_links(page)
        for item in links:
            href = item["href"]
            txt = item["txt"].lower()
            if href not in prev_hrefs and ("packing document" in txt or "pack" in txt or "label" in txt or "invoice" in txt):
                target_href = href
                break
        if target_href:
            break
        page.wait_for_timeout(3000)

    if not target_href:
        return saved_paths

    if target_href.startswith("/"):
        target_href = OMS_BASE + target_href

    resp = ctx.request.get(target_href, timeout=45000)
    if not resp.ok:
        raise RuntimeError(f"Download failed HTTP {resp.status} for {target_href}")

    body = resp.body()
    cd = resp.headers.get("content-disposition", "") or ""
    m = re.search(r'filename="?([^";]+)"?', cd, re.I)
    raw_name = m.group(1).strip() if m else f"{batch_name}_packing_docs.pdf"
    day_str = now_ist().strftime("%Y-%m-%d")

    if raw_name.lower().endswith(".zip") or body[:2] == b"PK":
        # Save archive AND unpack individual PDFs neatly into the channel subfolder
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            pdf_count = 0
            for member in zf.namelist():
                if member.endswith("/"):
                    continue
                inner_name = f"{batch_name}_{Path(member).name}"
                saved_paths.append(save_channel_doc(channel_label, inner_name, zf.read(member), date_ist=day_str))
                pdf_count += 1
            if pdf_count == 0:
                saved_paths.append(save_channel_doc(channel_label, f"{batch_name}_{raw_name}", body, date_ist=day_str))
    else:
        ext = Path(raw_name).suffix or ".pdf"
        clean_name = f"{batch_name}_packing_slip{ext}"
        saved_paths.append(save_channel_doc(channel_label, clean_name, body, date_ist=day_str))

    return saved_paths


def _find_pending_flex_batches(page: Page) -> list[dict[str, str]]:
    page.goto(f"{OMS_BASE}/invoice_pack_logs", wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)
    _ensure_warehouse_and_reload(page)
    page.reload(wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(1500)

    rows = page.evaluate(
        """() => Array.from(document.querySelectorAll('table tbody tr')).slice(0, 20).map(tr => {
          const link = tr.querySelector('a[href*="/invoice_pack_logs/view/"]');
          const txt = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
          const m = link ? link.getAttribute('href').match(/\\/view\\/(\\d+)/) : null;
          return {
            batchId: m ? m[1] : '',
            txt
          };
        })"""
    )
    out: list[dict[str, str]] = []
    for r in rows:
        txt = r.get("txt") or ""
        if r.get("batchId") and "Amazon Flex" in txt and re.search(r"\bNew\s+\d+", txt):
            name_m = re.match(r"^([A-Za-z0-9_-]+)", txt)
            out.append({
                "batch_id": r["batchId"],
                "batch_name": name_m.group(1) if name_m else r["batchId"],
                "summary": txt[:140],
            })
    return out


def _log_process_run(*, channel_label: str, action: str, count: int, status: str, message: str, dry_run: bool) -> None:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return
    try:
        from supabase import create_client

        dt = now_ist()
        create_client(url, key).table("ads_budget_logs").insert(
            {
                "run_at": dt.astimezone(timezone.utc).isoformat(),
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": f"OMSGuru ({channel_label})",
                "mode": "oms_process",
                "rule_label": "OMSGuru Order Pack",
                "budget_action": action,
                "campaigns_count": count,
                "status": status,
                "message": message[:500],
                "dry_run": dry_run,
            }
        ).execute()
    except Exception as exc:
        print(f"Note: could not log oms_process run ({exc})")


def process_batch_id(batch_id: str, *, channel_label: str = "Amazon Flex", dry_run: bool = False) -> int:
    processed_orders = 0
    saved_files: list[Path] = []
    batch_name = batch_id
    post_status = ""

    with sync_playwright() as p:
        browser, ctx, source, profile_dir = open_portal_context(
            p,
            profile_name="omsguru",
            cloud_object_name=OMS_OBJECT_NAME,
            env_keys=("OMS_SESSION_JSON",),
            local_fallbacks=[SCRAPER_DIR / "oms_session.json"],
            tmp_out=SCRAPER_DIR / "_tmp_oms_process_session.json",
            domain_filter="omsguru",
            headless=True,
            viewport={"width": 1440, "height": 900},
            accept_downloads=True,
        )
        print(f"Loaded OMSGuru session from {source}")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", lambda d: d.accept())

        try:
            # 1) Inspect batch details first
            page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
            if "login" in page.url.lower() or page.locator("input[type='password']").count() > 0:
                print("SESSION_EXPIRED: OMSGuru redirected to login.")
                _log_process_run(
                    channel_label=channel_label,
                    action="Session Expired",
                    count=0,
                    status="error",
                    message="OMSGuru session expired before packing.",
                    dry_run=dry_run,
                )
                return 2

            _ensure_warehouse_and_reload(page)
            batch_meta = page.evaluate(
                """() => {
                  const rows = Array.from(document.querySelectorAll('table tr'));
                  let bName = '';
                  for (const tr of rows) {
                    const tds = tr.querySelectorAll('td, th');
                    if (tds.length >= 2 && /^Name$/i.test((tds[0].innerText || '').trim())) {
                      bName = (tds[1].innerText || '').trim();
                      break;
                    }
                  }
                  const newRows = document.querySelectorAll('table tbody tr').length;
                  return { batchName: bName, rows: newRows };
                }"""
            )
            if batch_meta.get("batchName"):
                batch_name = batch_meta["batchName"]

            # 2) Open New Orders filtered by this batch
            filter_url = f"{OMS_BASE}/orders/newOrders?filter=%7B%22invoice_pack_log%22%3A%7B%220%22%3A%22{batch_id}%22%7D%7D"
            page.goto(filter_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1800)

            row_info = page.evaluate(
                """() => Array.from(document.querySelectorAll('table tbody tr')).map(tr => ({
                  txt: (tr.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 180),
                  hasCb: !!tr.querySelector('input.orders_cb_select')
                })).filter(r => r.hasCb)"""
            )
            processed_orders = len(row_info)
            print(f"Batch {batch_name} (id={batch_id}) -> {processed_orders} New order(s) found:")
            for r in row_info:
                print("  *", r["txt"])

            if processed_orders == 0:
                # Even if 0 New orders remain, check if any Packed orders still need Dispatch -> Ready to ship
                pack_orders_url = f"{OMS_BASE}/orders/packOrders?filter=%7B%22invoice_pack_log%22%3A%7B%220%22%3A%22{batch_id}%22%7D%7D"
                page.goto(pack_orders_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                packed_cbs = page.locator("input.orders_cb_select")
                if packed_cbs.count() > 0:
                    prev_links = {x["href"] for x in _get_notification_links(page)}
                    page.goto(pack_orders_url, wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1200)
                    packed_cbs = page.locator("input.orders_cb_select")
                    processed_orders = packed_cbs.count()
                    for idx in range(processed_orders):
                        if not packed_cbs.nth(idx).is_checked():
                            packed_cbs.nth(idx).click(force=True)
                    page.wait_for_timeout(400)
                    page.locator('input.bulkordersSelectButton[value="Dispatch Orders"]').first.click(timeout=10000)
                    page.wait_for_timeout(600)
                    disp_confirm = page.locator("#ordersModel1 button#confirm").first
                    disp_confirm.wait_for(state="visible", timeout=10000)
                    disp_confirm.click(timeout=10000)
                    print(f"Submitted 'Dispatch Orders' for {processed_orders} Packed order(s) in {batch_name}...")
                    deadline_disp = time.time() + 30
                    while time.time() < deadline_disp:
                        page.wait_for_timeout(3000)
                        page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1000)
                        post_status = page.evaluate(
                            """() => {
                              const t = (document.body?.innerText || '');
                              const m = t.match(/(Ready to ship\\s*:\\s*\\d+|Packed\\s*:\\s*\\d+|New\\s*:\\s*\\d+|Failed\\s*:\\s*\\d+)/ig);
                              return m ? m.join(', ') : '';
                            }"""
                        )
                        if "ready to ship" in post_status.lower():
                            break
                    print("POST_DISPATCH_STATUS:", post_status)
                    doc_stage = "Ready to ship" if "ready to ship" in post_status.lower() else "Packed"
                    page.goto(f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{batch_id}/{doc_stage}", wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1500)
                    saved_files = _download_packing_docs(
                        ctx, page, prev_links, channel_label=channel_label, batch_name=batch_name, wait_sec=45
                    )
                    _log_process_run(
                        channel_label=channel_label,
                        action=f"Dispatched {processed_orders} order(s)",
                        count=processed_orders,
                        status="success" if "ready to ship" in post_status.lower() else "error",
                        message=f"Batch {batch_name}: {post_status}. Saved {len(saved_files)} file(s) to {get_channel_dir(channel_label)}.",
                        dry_run=False,
                    )
                    return 0

                _log_process_run(
                    channel_label=channel_label,
                    action="0 New/Packed orders",
                    count=0,
                    status="no_action",
                    message=f"Batch {batch_name} has 0 remaining New/Packed orders.",
                    dry_run=dry_run,
                )
                return 0

            if dry_run:
                _log_process_run(
                    channel_label=channel_label,
                    action=f"Dry Run: {processed_orders} ready",
                    count=processed_orders,
                    status="dry_run",
                    message=f"Would pack {processed_orders} order(s) in {batch_name}.",
                    dry_run=True,
                )
                return 0

            # 3) Snapshot notifications BEFORE clicking Pack Orders
            prev_links = {x["href"] for x in _get_notification_links(page)}

            # Back to batch New Orders view, select all rows, click Pack Orders -> confirm!
            page.goto(filter_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)

            cbs = page.locator("input.orders_cb_select")
            for idx in range(cbs.count()):
                if not cbs.nth(idx).is_checked():
                    cbs.nth(idx).check(force=True)
            page.wait_for_timeout(400)

            pack_btn = page.locator('input.bulkordersSelectButton[value="Pack Orders"]').first
            pack_btn.click(timeout=10000)
            page.wait_for_timeout(800)

            confirm_btn = page.locator("#ordersModel1 button#confirm").first
            confirm_btn.wait_for(state="visible", timeout=10000)
            confirm_btn.click(timeout=10000)
            print(f"Submitted 'Pack Orders' for batch {batch_name}; polling status (up to 35s)...")
            deadline_pack = time.time() + 35
            while time.time() < deadline_pack:
                page.wait_for_timeout(3500)
                page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1200)
                post_status = page.evaluate(
                    """() => {
                      const t = (document.body?.innerText || '');
                      const m = t.match(/(Ready to ship\\s*:\\s*\\d+|Packed\\s*:\\s*\\d+|New\\s*:\\s*\\d+|Failed\\s*:\\s*\\d+)/ig);
                      return m ? m.join(', ') : '';
                    }"""
                )
                if "packed" in post_status.lower() or "ready to ship" in post_status.lower():
                    break
            print("POST_PACK_STATUS:", post_status or "(checking notifications)")

            # 3b) Also dispatch any Packed orders in this batch -> moves Packed to Ready to ship!
            pack_orders_url = f"{OMS_BASE}/orders/packOrders?filter=%7B%22invoice_pack_log%22%3A%7B%220%22%3A%22{batch_id}%22%7D%7D"
            page.goto(pack_orders_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
            packed_cbs = page.locator("input.orders_cb_select")
            if packed_cbs.count() > 0:
                for idx in range(packed_cbs.count()):
                    if not packed_cbs.nth(idx).is_checked():
                        packed_cbs.nth(idx).click(force=True)
                page.wait_for_timeout(400)
                disp_btn = page.locator('input.bulkordersSelectButton[value="Dispatch Orders"]').first
                disp_btn.click(timeout=10000)
                page.wait_for_timeout(600)
                disp_confirm = page.locator("#ordersModel1 button#confirm").first
                disp_confirm.wait_for(state="visible", timeout=10000)
                disp_confirm.click(timeout=10000)
                print(f"Submitted 'Dispatch Orders' for batch {batch_name}; polling Ready to ship...")
                deadline_disp = time.time() + 30
                while time.time() < deadline_disp:
                    page.wait_for_timeout(3000)
                    page.goto(f"{OMS_BASE}/invoice_pack_logs/view/{batch_id}", wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(1000)
                    post_status = page.evaluate(
                        """() => {
                          const t = (document.body?.innerText || '');
                          const m = t.match(/(Ready to ship\\s*:\\s*\\d+|Packed\\s*:\\s*\\d+|New\\s*:\\s*\\d+|Failed\\s*:\\s*\\d+)/ig);
                          return m ? m.join(', ') : '';
                        }"""
                    )
                    if "ready to ship" in post_status.lower():
                        break
                print("POST_DISPATCH_STATUS:", post_status)

            # 4) Queue Packing Document download directly from OMSGuru batch view
            doc_stage = "Ready to ship" if "ready to ship" in post_status.lower() else "Packed"
            page.goto(f"{OMS_BASE}/invoice_pack_logs/queueDocumentDownload/{batch_id}/{doc_stage}", wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2000)

            saved_files = _download_packing_docs(
                ctx, page, prev_links, channel_label=channel_label, batch_name=batch_name, wait_sec=45
            )
            print(f"Saved {len(saved_files)} document(s) to Drive:", [str(p) for p in saved_files])

            status_val = "success" if ("ready to ship" in post_status.lower() or "packed" in post_status.lower() or saved_files) else "warning"
            _log_process_run(
                channel_label=channel_label,
                action=f"Packed {processed_orders} order(s)",
                count=processed_orders,
                status="success" if status_val == "success" else "error",
                message=f"Batch {batch_name}: {post_status or 'Pack submitted'}. Saved {len(saved_files)} file(s) to {get_channel_dir(channel_label)}.",
                dry_run=False,
            )
        finally:
            close_portal_context(
                browser,
                ctx,
                cloud_object_name=OMS_OBJECT_NAME,
                domain_filter="omsguru",
                profile_dir=profile_dir,
                persist_cloud=True,
            )

    # Send crisp PNG summary card via ntfy outside Playwright loop
    try:
        from notify_ntfy import send_ntfy_card

        drive_folder = str(get_channel_dir(channel_label))
        rows = [
            ("Batch ID", channel_label, batch_name),
            ("Post Status", "OMSGuru", post_status or "Submitted"),
            ("Saved Files", "Drive", f"{len(saved_files)} PDF/doc(s)"),
        ]
        send_ntfy_card(
            title=f"OMSGuru Packed: {channel_label}",
            subtitle=f"Batch {batch_name} • Saved to Google Drive",
            status="success" if (saved_files or "ready to ship" in post_status.lower()) else "warning",
            metrics=[
                ("Orders", str(processed_orders)),
                ("Docs Saved", str(len(saved_files))),
                ("Channel", channel_label.replace("Amazon ", "")),
            ],
            rows=rows,
            footer=f"Drive: {drive_folder}",
            click_url="https://ehomekart-sales-pulse.vercel.app/",
        )
    except Exception as exc:
        print(f"Note: ntfy card skipped ({exc})")

    return 0


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-id", help="Explicit OMSGuru invoice_pack_log ID (e.g. 24625001)")
    parser.add_argument("--channel", choices=["flex"], default="flex", help="Scan pending batches for channel")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.batch_id:
        sys.exit(process_batch_id(args.batch_id, channel_label="Amazon Flex", dry_run=args.dry_run))

    with sync_playwright() as p:
        browser, ctx, _, profile_dir = open_portal_context(
            p,
            profile_name="omsguru",
            cloud_object_name=OMS_OBJECT_NAME,
            env_keys=("OMS_SESSION_JSON",),
            local_fallbacks=[SCRAPER_DIR / "oms_session.json"],
            tmp_out=SCRAPER_DIR / "_tmp_oms_process_session.json",
            domain_filter="omsguru",
            headless=True,
        )
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        batches = _find_pending_flex_batches(pg)
        close_portal_context(browser, ctx, persist_cloud=False)

    print(f"Found {len(batches)} pending Amazon Flex batch(es):", batches)
    for b in batches:
        process_batch_id(b["batch_id"], channel_label="Amazon Flex", dry_run=args.dry_run)


if __name__ == "__main__":
    main()

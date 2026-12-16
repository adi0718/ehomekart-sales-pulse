"""
sellerflex_pick_bot.py - Automates Amazon Seller Flex (sellerflex.amazon.in/pick)
picklist inspection & activation for node QNMP and logs every run to Supabase `ads_budget_logs`.

Usage:
  python scraper/sellerflex_pick_bot.py --dry-run      # Safe inspect only (never clicks Activate)
  python scraper/sellerflex_pick_bot.py                # Live mode: activates Today's ready picklists
  python scraper/sellerflex_pick_bot.py --save-login   # Headed local login helper to capture cookies
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from playwright.sync_api import Page, sync_playwright

from amazon_session_store import (
    SELLERFLEX_OBJECT_NAME,
    close_portal_context,
    load_office_env,
    open_portal_context,
    save_cloud_session,
)

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
PICK_URL = "https://sellerflex.amazon.in/pick"
LOCAL_SESSION_FILE = SCRAPER_DIR / "sellerflex_session.json"
LOCAL_SLIM_FILE = SCRAPER_DIR / "sellerflex_session_slim.json"
TMP_SESSION_FILE = SCRAPER_DIR / "_tmp_sellerflex_session.json"
DEFAULT_NODE = "QNMP"

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def _is_signin_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "signin"))


def log_to_supabase(
    *,
    node: str,
    rule_label: str,
    budget_action: str,
    orders_count: int,
    status: str,
    message: str,
    dry_run: bool,
) -> None:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        print("SUPABASE_URL/KEY not set; skipping DB log.")
        return
    try:
        from supabase import create_client

        client = create_client(url, key)
        dt = now_ist()
        client.table("ads_budget_logs").insert(
            {
                "run_at": dt.astimezone(timezone.utc).isoformat(),
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": f"Seller Flex {node}",
                "mode": "sellerflex_pick",
                "rule_label": rule_label,
                "budget_action": budget_action,
                "campaigns_count": orders_count,
                "status": status,
                "message": message[:500],
                "dry_run": dry_run,
            }
        ).execute()
        print(f"Logged Seller Flex run to ads_budget_logs: status={status} orders={orders_count}")
    except Exception as exc:
        print(f"Warning: could not write Seller Flex log to Supabase: {exc}")


def interactive_local_login(node: str) -> None:
    print(f"Opening headed browser for {PICK_URL} — please sign in...")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(viewport={"width": 1366, "height": 860}, locale="en-IN", timezone_id="Asia/Kolkata")
        page = ctx.new_page()
        page.goto(PICK_URL, wait_until="domcontentloaded", timeout=60000)
        input("Press ENTER after you are completely logged in on sellerflex.amazon.in/pick...")
        state = ctx.storage_state()
        LOCAL_SESSION_FILE.write_text(json.dumps(state), encoding="utf-8")
        saved = save_cloud_session(SELLERFLEX_OBJECT_NAME, state, domain_filter="amazon.")
        print(f"Saved local session ({LOCAL_SESSION_FILE.name}) & cloud session ({saved} bytes).")
        browser.close()


def ensure_node_selected(page: Page, target_node: str) -> str:
    """Verify/select warehouse node dropdown (e.g. QNMP) on Seller Flex header."""
    selects = page.locator("select")
    for idx in range(min(selects.count(), 4)):
        sel = selects.nth(idx)
        try:
            opts = sel.evaluate(
                "el => Array.from(el.options).map(o => ({v: o.value, t: (o.textContent||'').trim()}))"
            )
            matched = [o for o in opts if target_node.upper() in o["t"].upper() or target_node.upper() in o["v"].upper()]
            if matched:
                cur_val = sel.input_value()
                if cur_val != matched[0]["v"]:
                    sel.select_option(matched[0]["v"])
                    page.wait_for_timeout(2000)
                    print(f"Switched Seller Flex warehouse node -> {matched[0]['t']}")
                else:
                    print(f"Warehouse node verified: {matched[0]['t']}")
                return matched[0]["t"]
        except Exception:
            continue
    return target_node


def parse_pick_page_state(page: Page) -> dict[str, Any]:
    """Read Today summary, Pre-pull summary, and visible Create table picklists."""
    return page.evaluate(
        """() => {
          const textAll = (document.body?.innerText || '').replace(/\\r/g, '');
          const lines = textAll.split('\\n').map(s => s.trim()).filter(Boolean);

          const todayLine = lines.find(l => /Today,/i.test(l)) || '';
          const todayOrdersLine = lines.find(l => /orders? to be picked/i.test(l)) || '';
          const prepullIdx = lines.findIndex(l => /Pre-pull Order/i.test(l));
          const prepullInfo = prepullIdx >= 0 ? lines.slice(prepullIdx, prepullIdx + 2).join(' · ') : '';

          const rows = [];
          const trs = Array.from(document.querySelectorAll('table tbody tr'));
          for (const tr of trs) {
            const tds = Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim());
            const btn = tr.querySelector('button');
            const btnText = btn ? (btn.innerText || '').trim() : '';
            const btnDisabled = btn ? !!btn.disabled : true;
            if (tds.length >= 3) {
              rows.push({
                cells: tds,
                buttonText: btnText,
                canActivate: !!btn && !btnDisabled && /activate/i.test(btnText),
              });
            }
          }

          const standaloneActivateBtns = Array.from(document.querySelectorAll('button'))
            .filter(b => /activate pick list/i.test((b.innerText || '').trim()))
            .map(b => ({ text: (b.innerText || '').trim(), disabled: !!b.disabled }));

          return {
            todayLine,
            todayOrdersLine,
            prepullInfo,
            rows,
            activateButtonsCount: standaloneActivateBtns.filter(b => !b.disabled).length,
            sampleLines: lines.slice(0, 35),
          };
        }"""
    )


def run_pick_bot(
    *,
    dry_run: bool,
    target_node: str,
    include_prepull: bool,
    notify: bool = False,
) -> int:
    with sync_playwright() as p:
        try:
            browser, ctx, source, profile_dir = open_portal_context(
                p,
                profile_name="sellerflex",
                cloud_object_name=SELLERFLEX_OBJECT_NAME,
                env_keys=("SELLERFLEX_SESSION_JSON",),
                local_fallbacks=[LOCAL_SESSION_FILE, LOCAL_SLIM_FILE],
                tmp_out=TMP_SESSION_FILE,
                domain_filter="amazon.",
                headless=True,
                viewport={"width": 1440, "height": 900},
            )
            print(f"Loaded Seller Flex session from {source}")
        except FileNotFoundError as exc:
            msg = str(exc)
            print(f"ERROR: {msg}")
            log_to_supabase(
                node=target_node,
                rule_label="Seller Flex Picklist",
                budget_action="Login Required",
                orders_count=0,
                status="error",
                message="No Seller Flex session saved yet. Open Phone Re-Login -> Seller Flex to sign in once.",
                dry_run=dry_run,
            )
            return 2

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(PICK_URL, wait_until="domcontentloaded", timeout=45000)
        try:
            page.locator("input[type='password'], text=/Today,|orders? to be picked|No pick lists/i").first.wait_for(
                state="visible", timeout=20000
            )
            page.wait_for_timeout(1800)
        except Exception:
            page.wait_for_timeout(4500)

        if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
            err_msg = "Seller Flex session expired or signed out. Tap Phone Re-Login -> Seller Flex (QNMP)."
            print(f"AUTH_REQUIRED: {err_msg} (url={page.url})")
            log_to_supabase(
                node=target_node,
                rule_label="Seller Flex Picklist",
                budget_action="Session Expired",
                orders_count=0,
                status="error",
                message=err_msg,
                dry_run=dry_run,
            )
            try:
                from notify_ntfy import send_ntfy_card

                send_ntfy_card(
                    title="Seller Flex Login Expired",
                    subtitle=f"Warehouse {target_node} redirected to Amazon Sign In",
                    status="error",
                    metrics=[("Warehouse", target_node), ("Status", "Signed Out")],
                    rows=[("Action", "Phone Re-Login -> Seller Flex", "Required")],
                    footer="Tap to open Sales Pulse Phone Re-Login",
                    click_url="https://ehomekart-sales-pulse.vercel.app/",
                    priority="high",
                )
            except Exception:
                pass
            close_portal_context(browser, ctx, persist_cloud=False)
            return 2

        node_name = ensure_node_selected(page, target_node)

        # Ensure Create tab and Today tile are selected cleanly
        create_tab = page.locator("button, a, [role='tab']").filter(has_text=re.compile(r"^Create$", re.I)).first
        if create_tab.count() > 0:
            try:
                create_tab.click(timeout=5000)
                page.wait_for_timeout(1200)
            except Exception:
                pass

        today_card = page.locator("button, [role='button'], a, div").filter(has_text=re.compile(r"^Today,\s+\w+", re.I)).first
        if today_card.count() > 0:
            try:
                today_card.click(timeout=5000)
                page.wait_for_timeout(1500)
            except Exception:
                pass

        state = parse_pick_page_state(page)
        print("PICK_PAGE_STATE:", json.dumps(state, indent=2))

        has_today_card = bool(state.get("todayLine"))
        ready_rows = [r for r in state.get("rows", []) if r.get("canActivate")] if has_today_card else []
        ready_orders = 0
        slot_summaries: list[str] = []
        for r in ready_rows:
            cells = r.get("cells") or []
            # Columns: Checkbox | Priority | Orders | Shipout time | Channel | Special pkg | Action
            ord_num = 0
            for c in cells[1:4]:
                if re.fullmatch(r"\d+", c):
                    val = int(c)
                    if val > 0:
                        ord_num = val
            ready_orders += ord_num
            slot_txt = next((c for c in cells if "pick up" in c.lower() or "pm" in c.lower() or "am" in c.lower()), "")
            if slot_txt:
                slot_summaries.append(f"{ord_num or '?'} ord ({slot_txt})")

        if ready_orders == 0 and has_today_card and state.get("activateButtonsCount", 0) > 0:
            m = re.search(r"(\d+)\s+orders?\s+to be picked", state.get("todayOrdersLine", ""), re.I)
            if m:
                ready_orders = int(m.group(1))

        # Check Active pick lists tab count for visibility
        active_pick_summary = ""
        active_tab = page.locator("button, a, [role='tab']").filter(has_text=re.compile(r"Active pick lists", re.I)).first
        if active_tab.count() > 0:
            try:
                active_tab.click(timeout=5000)
                page.wait_for_timeout(1200)
                active_rows = page.locator("table tbody tr").count()
                active_pick_summary = f"Active pick lists: {active_rows}"
                if create_tab.count() > 0 and not dry_run and len(ready_rows) > 0:
                    create_tab.click(timeout=5000)
                    page.wait_for_timeout(1200)
                    if today_card.count() > 0:
                        today_card.click(timeout=5000)
                        page.wait_for_timeout(1200)
            except Exception:
                pass

        prepull_note = f" | {state['prepullInfo']}" if state.get("prepullInfo") else ""
        today_note = f"{state.get('todayLine', 'Today')} ({state.get('todayOrdersLine', '').strip()})"

        if dry_run:
            action_str = (
                f"Dry Run: {len(ready_rows)} ready ({ready_orders} ord)"
                if ready_rows
                else "Dry Run: 0 ready picklists"
            )
            detail_msg = (
                f"{today_note}. Slots: {', '.join(slot_summaries) if slot_summaries else 'none'}."
                f"{prepull_note}. {active_pick_summary}"
            ).strip()
            log_to_supabase(
                node=node_name,
                rule_label="Seller Flex Inspect",
                budget_action=action_str,
                orders_count=ready_orders,
                status="dry_run",
                message=detail_msg,
                dry_run=True,
            )
        else:
            activated_count = 0
            if has_today_card and state.get("activateButtonsCount", 0) > 0:
                btns = page.locator("button:has-text('Activate pick list'):not([disabled])")
                max_clicks = min(btns.count(), 15)
                for _ in range(max_clicks):
                    cur_btn = page.locator("button:has-text('Activate pick list'):not([disabled])").first
                    if cur_btn.count() == 0:
                        break
                    cur_btn.click(timeout=10000)
                    page.wait_for_timeout(1500)
                    confirm_btn = page.locator(
                        "[role='dialog'] button:has-text('Activate'), [role='dialog'] button:has-text('Confirm')"
                    ).first
                    if confirm_btn.count() > 0 and confirm_btn.is_visible():
                        confirm_btn.click(timeout=5000)
                        page.wait_for_timeout(1500)
                    activated_count += 1

            # Optional Pre-pull tab handling only if explicitly passed --include-prepull
            if include_prepull:
                prepull_card = page.locator("button, div[role='button'], a").filter(has_text=re.compile(r"Pre-pull Order", re.I)).first
                if prepull_card.count() > 0:
                    prepull_card.click(timeout=5000)
                    page.wait_for_timeout(1500)
                    while page.locator("button:has-text('Activate pick list'):not([disabled])").count() > 0:
                        page.locator("button:has-text('Activate pick list'):not([disabled])").first.click(timeout=10000)
                        page.wait_for_timeout(1500)
                        activated_count += 1

            # Re-check Active pick lists count after activation so we capture Pick list ID
            if activated_count > 0 and active_tab.count() > 0:
                try:
                    page.wait_for_timeout(1500)
                    active_tab.click(timeout=5000)
                    page.wait_for_timeout(1500)
                    active_text = page.locator("table tbody tr").first.inner_text() if page.locator("table tbody tr").count() > 0 else ""
                    if active_text:
                        print("LATEST_ACTIVE_PICKLIST:", " | ".join(active_text.split()))
                        active_pick_summary = f"Active pick lists: {page.locator('table tbody tr').count()}"
                except Exception:
                    pass

            status_val = "success" if activated_count > 0 else "no_action"
            action_str = (
                f"Activated {activated_count} picklist(s)"
                if activated_count > 0
                else "0 picklists ready"
            )
            detail_msg = (
                f"{today_note}. Activated {activated_count} picklist(s) ({ready_orders} orders)."
                f"{prepull_note}. {active_pick_summary}"
            ).strip()
            log_to_supabase(
                node=node_name,
                rule_label="Seller Flex Picklist",
                budget_action=action_str,
                orders_count=ready_orders,
                status=status_val,
                message=detail_msg,
                dry_run=False,
            )

        close_portal_context(
            browser,
            ctx,
            cloud_object_name=SELLERFLEX_OBJECT_NAME,
            domain_filter="amazon.",
            profile_dir=profile_dir,
            persist_cloud=True,
        )

        if notify or (not dry_run and activated_count > 0):
            try:
                from notify_ntfy import send_ntfy_card

                slot_rows = [("Today Status", "Create", state.get("todayOrdersLine", "—"))]
                for s in slot_summaries[:4]:
                    slot_rows.append(("Pickup Slot", "Today", s))
                if state.get("prepullInfo"):
                    slot_rows.append(("Pre-pull", "Held", state["prepullInfo"]))
                send_ntfy_card(
                    title="Seller Flex Picklists" + (" (Dry Run Preview)" if dry_run else " Activated"),
                    subtitle=f"{node_name} • {state.get('todayLine', 'Today')}",
                    status="info" if dry_run else "success",
                    metrics=[
                        ("Ready Orders", str(ready_orders)),
                        ("Picklists", str(len(ready_rows) if dry_run else activated_count)),
                        ("Node", node_name),
                    ],
                    rows=slot_rows,
                    footer="Tap to open Sales Pulse Dashboard",
                    click_url="https://ehomekart-sales-pulse.vercel.app/",
                )
            except Exception as ntfy_exc:
                print(f"Note: ntfy card send skipped ({ntfy_exc})")

    return 0


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Inspect picklists without clicking Activate.")
    parser.add_argument("--save-login", action="store_true", help="Open headed browser to sign in manually.")
    parser.add_argument("--node", default=DEFAULT_NODE, help="Warehouse node code (default: QNMP).")
    parser.add_argument("--include-prepull", action="store_true", help="Also activate Pre-pull Order tab picklists.")
    parser.add_argument("--notify", action="store_true", help="Send ntfy PNG summary card after inspect/run.")
    args = parser.parse_args()

    if args.save_login:
        interactive_local_login(args.node)
        return

    code = run_pick_bot(
        dry_run=args.dry_run,
        target_node=args.node,
        include_prepull=args.include_prepull,
        notify=args.notify,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()

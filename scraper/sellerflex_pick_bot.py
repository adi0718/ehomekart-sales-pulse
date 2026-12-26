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
    update_order_kpi_snapshot,
)
from auto_relogin import try_auto_relogin
from oms_picklist_push import push_active_picklists_to_oms
from ops_journal import finish_run, heartbeat, record_attention, start_run, step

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
        if status == "error" and not dry_run:
            try:
                from notify_ntfy import send_ntfy_card

                send_ntfy_card(
                    title="Seller Flex Error",
                    subtitle=f"{node} • {budget_action}",
                    status="error",
                    metrics=[("Warehouse", node), ("Orders", str(orders_count))],
                    rows=[("Reason", message[:160], "ERROR")],
                    footer="Tap to inspect Order Processing",
                    click_url="https://ehomekart-sales-pulse.vercel.app/",
                    priority="high",
                )
            except Exception as ntfy_exc:
                print(f"Note: ntfy error card skipped ({ntfy_exc})")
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

          const headers = Array.from(document.querySelectorAll('table thead th')).map(th => (th.innerText || '').trim().toLowerCase());
          const ordersColIdx = headers.findIndex(h => /\border/i.test(h));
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
                ordersColIdx,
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


def parse_all_date_cards(page: Page) -> dict[str, Any]:
    """Read Today, Tomorrow, Future date cards, and Pre-pull Order summary on Seller Flex Create tab."""
    return page.evaluate(
        """() => {
          const textAll = (document.body?.innerText || '').replace(/\\r/g, '');
          const lines = textAll.split('\\n').map(s => s.trim()).filter(Boolean);

          // Collect candidate clickable date cards in Create section
          const seenTxt = new Set();
          const dateCards = [];
          const candidates = Array.from(document.querySelectorAll('.create-picklist-card'));
          for (const el of candidates) {
            const raw = (el.innerText || '').replace(/\\s+/g, ' ').trim();
            if (!raw || raw.length > 160 || seenTxt.has(raw)) continue;
            const isToday = /^Today,/i.test(raw);
            const isTomorrow = /^Tomorrow,/i.test(raw);
            const isDay = /^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\\s+[A-Z][a-z]+\\s+\\d+/i.test(raw);
            const isPrepull = /^Pre-pull Order/i.test(raw);
            if (!(isToday || isTomorrow || isDay || isPrepull)) continue;
            if (!/orders? to be picked|available for picking/i.test(raw)) continue;
            seenTxt.add(raw);
            const mPick = raw.match(/(\\d+)\\s+(?:of\\s+\\d+\\s+)?orders? to be picked/i);
            const mAvail = raw.match(/(\\d+)\\s+available for picking/i);
            const toBePicked = mPick ? parseInt(mPick[1], 10) : 0;
            const available = mAvail ? parseInt(mAvail[1], 10) : toBePicked;
            const disabled = (el.className || '').includes('disabled');
            dateCards.push({
              kind: isToday ? 'today' : isTomorrow ? 'tomorrow' : isPrepull ? 'prepull' : 'future',
              title: raw.split(/\\d+\\s+(?:of\\s+\\d+\\s+)?orders?|\\d+\\s+available/i)[0].trim(),
              raw,
              toBePicked,
              available,
              disabled,
            });
          }

          return { dateCards, lines: lines.slice(0, 45) };
        }"""
    )


def _format_future_date_token(yyyy_mm_dd: str) -> str:
    """Convert YYYY-MM-DD -> 'Dec 18' to match Seller Flex tile title."""
    try:
        dt = datetime.strptime(yyyy_mm_dd.strip(), "%Y-%m-%d")
        return f"{dt.strftime('%b')} {dt.day}"
    except Exception:
        return ""


def _activate_visible_table(page: Page) -> tuple[int, int, list[str], str]:
    """Inspect active tile table and click every enabled 'Activate pick list' button safely."""
    activated = 0
    activated_orders = 0
    slots: list[str] = []
    last_err = ""

    for _ in range(15):
        state = parse_pick_page_state(page)
        ready_rows = [r for r in state.get("rows", []) if r.get("canActivate")]
        if not ready_rows:
            break

        # Re-read the FIRST ready row's order count + slot before clicking its Activate button
        first_row = ready_rows[0]
        cells = first_row.get("cells") or []
        orders_col_idx = int(first_row.get("ordersColIdx") or -1)
        ord_num = 0
        if 0 <= orders_col_idx < len(cells) and re.fullmatch(r"\d+", cells[orders_col_idx]):
            ord_num = int(cells[orders_col_idx])
        else:
            for c in cells[1:4]:
                if re.fullmatch(r"\d+", c):
                    val = int(c)
                    if val > 0:
                        ord_num = val
        slot_txt = next((c for c in cells if "pick up" in c.lower() or "pm" in c.lower() or "am" in c.lower()), "")

        prev_sig = (len(ready_rows), tuple(cells))
        cur_btn = page.locator("button:has-text('Activate pick list'):not([disabled])").first
        if cur_btn.count() == 0:
            break
        try:
            cur_btn.scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            cur_btn.click(timeout=10000)
            page.wait_for_timeout(1500)
            confirm_btn = page.locator(
                "[role='dialog'] button:has-text('Activate'), [role='dialog'] button:has-text('Confirm')"
            ).first
            if confirm_btn.count() > 0 and confirm_btn.is_visible():
                confirm_btn.click(timeout=5000)
                page.wait_for_timeout(2800)
            else:
                page.wait_for_timeout(2800)
            activated += 1
            activated_orders += ord_num
            if slot_txt:
                slots.append(f"{ord_num or '?'} ord ({slot_txt})")
            post_state = parse_pick_page_state(page)
            post_ready = [r for r in post_state.get("rows", []) if r.get("canActivate")]
            post_sig = (len(post_ready), tuple(post_ready[0].get("cells") or [])) if post_ready else None
            # On high-latency connections the DOM table can take >4s to update after Activate succeeds.
            if post_sig == prev_sig:
                for _poll in range(5):
                    page.wait_for_timeout(2000)
                    post_state = parse_pick_page_state(page)
                    post_ready = [r for r in post_state.get("rows", []) if r.get("canActivate")]
                    post_sig = (len(post_ready), tuple(post_ready[0].get("cells") or [])) if post_ready else None
                    if post_sig != prev_sig:
                        break
            if post_sig == prev_sig:
                activated -= 1
                activated_orders -= ord_num
                if slot_txt and slots:
                    slots.pop()
                last_err = "No-op Activate pick list click (table unchanged)"
                print(f"Warning: {last_err}")
                break
        except Exception as exc:
            last_err = str(exc)[:180]
            print(f"Warning clicking Activate pick list (after {activated} ok): {last_err}")
            break

    return activated, activated_orders, slots, last_err


def run_pick_bot(
    *,
    dry_run: bool,
    target_node: str,
    dates: set[str] | None = None,
    future_date: str = "",
    include_prepull: bool = False,
    notify: bool = False,
) -> int:
    selected_dates = set(dates or {"today"})
    if include_prepull:
        selected_dates.add("future")
    future_token = _format_future_date_token(future_date) if future_date else ""

    today_avail = 0
    tomorrow_avail = 0
    future_avail = 0
    prepull_avail = 0
    total_avail = 0
    ready_orders = 0
    activated_count = 0
    oms_picklists_pushed = 0
    slot_summaries: list[str] = []
    node_name = target_node
    jr = start_run(
        "scan" if dry_run else "pick",
        channel="Seller Flex",
        initial_step="queued",
        progress={"dry_run": dry_run, "dates": sorted(selected_dates)},
    )

    with sync_playwright() as p:
        browser = None
        ctx = None
        profile_dir = None
        logged_in_ok = False
        try:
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
                try:
                    from playwright_utils import attach_fast_asset_blocking
                    attach_fast_asset_blocking(ctx, allow_visuals=False)
                except Exception:
                    pass
            except FileNotFoundError as exc:
                msg = str(exc)
                print(f"ERROR: {msg}")
                log_to_supabase(
                    node=target_node,
                    rule_label="Seller Flex Picklist",
                    budget_action="Login Required",
                    orders_count=0,
                    status="error",
                    message="No Seller Flex session saved yet. Open Portal Re-Login -> Seller Flex to sign in once.",
                    dry_run=dry_run,
                )
                finish_run(jr, status="error", current_step="session missing", error_summary=msg[:400])
                return 2

            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(PICK_URL, wait_until="domcontentloaded", timeout=45000)
            try:
                page.locator("input[type='password'], .create-picklist-card, text=/No pick lists/i").first.wait_for(
                    state="visible", timeout=22000
                )
                page.wait_for_timeout(1800)
            except Exception:
                page.wait_for_timeout(4500)

            if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
                relogin_ok, relogin_reason = try_auto_relogin(page, "sellerflex")
                if relogin_ok:
                    page.goto(PICK_URL, wait_until="domcontentloaded", timeout=45000)
                    try:
                        page.locator("input[type='password'], .create-picklist-card, text=/No pick lists/i").first.wait_for(
                            state="visible", timeout=20000
                        )
                        page.wait_for_timeout(1500)
                    except Exception:
                        page.wait_for_timeout(3500)
            if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
                err_msg = "Seller Flex session expired or signed out. Tap Portal Re-Login -> Seller Flex (QNMP)."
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
                record_attention(
                    "session_expired",
                    channel="sellerflex",
                    summary=err_msg,
                    run_id=jr.run_id,
                )
                finish_run(jr, status="error", current_step="session expired", error_summary=err_msg)
                return 2

            logged_in_ok = True
            step(jr, "opened Seller Flex")
            node_name = ensure_node_selected(page, target_node)

            create_tab = page.locator("button, a, [role='tab']").filter(has_text=re.compile(r"^Create$", re.I)).first
            if page.locator(".create-picklist-card").count() == 0 and create_tab.count() > 0:
                try:
                    create_tab.click(timeout=5000)
                    page.wait_for_timeout(1200)
                except Exception:
                    pass

            card_summary: dict[str, Any] = {"dateCards": [], "lines": []}
            for _ in range(5):
                card_summary = parse_all_date_cards(page)
                if card_summary.get("dateCards"):
                    break
                page.wait_for_timeout(2000)
            cards = card_summary.get("dateCards") or []
            print("SELLERFLEX_DATE_CARDS:", json.dumps(cards, indent=2))

            today_cards = [c for c in cards if c["kind"] == "today"]
            tomorrow_cards = [c for c in cards if c["kind"] == "tomorrow"]
            future_cards = [c for c in cards if c["kind"] == "future"]
            prepull_cards = [c for c in cards if c["kind"] == "prepull"]

            today_avail = sum(c["available"] for c in today_cards)
            tomorrow_avail = sum(c["available"] for c in tomorrow_cards)
            future_avail = sum(c["available"] for c in future_cards)
            prepull_avail = max((c["available"] for c in prepull_cards), default=0)
            total_avail = today_avail + tomorrow_avail + max(future_avail, prepull_avail)

            # Save live snapshot so top KPI cards always reflect Orders Available to be Fetched
            update_order_kpi_snapshot(
                "sellerflex",
                {
                    "updated_at": now_ist().isoformat(),
                    "node": node_name,
                    "today": today_avail,
                    "tomorrow": tomorrow_avail,
                    "future": max(future_avail, prepull_avail),
                    "prepull": prepull_avail,
                    "total": total_avail,
                    "future_dates": [
                        {"title": c["title"], "toBePicked": c["toBePicked"], "available": c["available"]}
                        for c in future_cards
                    ],
                },
            )
            step(
                jr,
                "scanned tile counts",
                {
                    "ready": total_avail,
                    "today": today_avail,
                    "tomorrow": tomorrow_avail,
                    "future": max(future_avail, prepull_avail),
                },
            )

            # Skip toggling away from Create before activating (prevents React re-mount race)
            active_pick_summary = ""
            active_tab = page.locator("button, a, [role='tab']").filter(has_text=re.compile(r"Active pick lists", re.I)).first

            slot_summaries: list[str] = []
            ready_orders = 0

            hazmat_blocked = False
            if dry_run:
                if active_tab.count() > 0:
                    try:
                        active_tab.click(timeout=5000)
                        page.wait_for_timeout(1000)
                        active_pick_summary = f"Active pick lists: {page.locator('table tbody tr').count()}"
                    except Exception:
                        pass
                future_breakdown = ", ".join(
                    f"{c['title']} ({c['available']}/{c['toBePicked']})" for c in future_cards if c["toBePicked"] > 0
                )
                detail_msg = (
                    f"Available to fetch -> Today: {today_avail}, Tomorrow: {tomorrow_avail}, "
                    f"Future/Pre-pull: {max(future_avail, prepull_avail)}"
                    + (f" [{future_breakdown}]" if future_breakdown else "")
                    + (f". {active_pick_summary}" if active_pick_summary else "")
                )
                log_to_supabase(
                    node=node_name,
                    rule_label="Seller Flex Dry Run",
                    budget_action=f"Available: {total_avail} ord",
                    orders_count=total_avail,
                    status="dry_run",
                    message=detail_msg,
                    dry_run=True,
                )
            else:
                activated_count = 0
                activated_labels: list[str] = []
                pre_active_ids: set[str] = set()
                new_active_ids: list[str] = []
                try:
                    pre_resp = ctx.request.get(
                        "https://sellerflex.amazon.in/api/pick/lists/active",
                        headers={"Accept": "application/json"},
                        timeout=20000,
                    )
                    if pre_resp.ok:
                        pre_data = pre_resp.json()
                        if isinstance(pre_data, list):
                            pre_active_ids = {
                                str(it.get("id") or "").strip()
                                for it in pre_data
                                if isinstance(it, dict) and it.get("id")
                            }
                except Exception as pre_exc:
                    print(f"Note: pre-activation active-picklist snapshot skipped ({pre_exc})")

                targets_to_click: list[tuple[str, str]] = []
                if "today" in selected_dates and today_cards:
                    targets_to_click.append(("Today", r"^Today,\s+\w+"))
                if "tomorrow" in selected_dates and tomorrow_cards:
                    targets_to_click.append(("Tomorrow", r"^Tomorrow,\s+\w+"))
                if "future" in selected_dates:
                    if future_token:
                        targets_to_click.append((f"Future {future_token}", re.escape(future_token)))
                    else:
                        for fc in future_cards:
                            if fc.get("available", 0) > 0:
                                targets_to_click.append((fc["title"], re.escape(fc["title"])))
                        if prepull_cards and prepull_avail > 0:
                            targets_to_click.append(("Pre-pull Order", r"Pre-pull Order"))

                for label, pat in targets_to_click:
                    tile = page.locator(".create-picklist-card").filter(
                        has_text=re.compile(pat, re.I)
                    ).first
                    if tile.count() == 0:
                        continue
                    try:
                        tile.scroll_into_view_if_needed()
                        tile.click(timeout=5000)
                        try:
                            page.locator("button:has-text('Activate pick list'):not([disabled])").first.wait_for(
                                state="visible", timeout=5000
                            )
                        except Exception:
                            page.wait_for_timeout(1500)

                        # Activate all visible picklists, and also cycle any remaining non-completed carrier pickup slots
                        visited_slots: set[str] = set()
                        for _slot_pass in range(6):
                            act_cnt, ord_cnt, slots, act_err = _activate_visible_table(page)
                            if act_cnt > 0:
                                activated_count += act_cnt
                                ready_orders += ord_cnt
                                activated_labels.append(f"{label}: {ord_cnt} ord")
                                slot_summaries.extend(slots)
                            if act_err:
                                print(f"Slot activation note for {label}: {act_err}")
                            if act_cnt == 0:
                                # Try clicking any other pending pickup-time tab/box not yet visited
                                clicked_next = page.evaluate(
                                    """(visited) => {
                                      const visitedSet = new Set(visited || []);
                                      const els = Array.from(document.querySelectorAll('div, button'));
                                      for (const el of els) {
                                        if (el.closest('table')) continue;
                                        const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                                        if (!/^\\d{1,2}:\\d{2}\\s*(AM|PM)\\s+\\d+\\s+orders? to be picked$/i.test(txt)) continue;
                                        if (/completed/i.test(txt) || visitedSet.has(txt)) continue;
                                        const r = el.getBoundingClientRect();
                                        if (r.width > 0 && r.height > 0 && r.height < 110) {
                                          el.click();
                                          return txt;
                                        }
                                      }
                                      return '';
                                    }""",
                                    list(visited_slots),
                                )
                                if not clicked_next:
                                    break
                                visited_slots.add(clicked_next)
                                page.wait_for_timeout(1500)
                                act_cnt2, ord_cnt2, slots2, _ = _activate_visible_table(page)
                                if act_cnt2 > 0:
                                    activated_count += act_cnt2
                                    ready_orders += ord_cnt2
                                    activated_labels.append(f"{label}: {ord_cnt2} ord")
                                    slot_summaries.extend(slots2)
                                else:
                                    continue
                            page.wait_for_timeout(1500)
                    except Exception as exc:
                        print(f"Warning activating {label}: {exc}")

                # Ground-truth check via Seller Flex API so slow DOM refreshes never cause false no-ops.
                if targets_to_click:
                    try:
                        post_resp = ctx.request.get(
                            "https://sellerflex.amazon.in/api/pick/lists/active",
                            headers={"Accept": "application/json"},
                            timeout=20000,
                        )
                        if post_resp.ok:
                            post_data = post_resp.json()
                            if isinstance(post_data, list):
                                new_items = [
                                    it for it in post_data
                                    if isinstance(it, dict)
                                    and str(it.get("id") or "").strip()
                                    and str(it.get("id") or "").strip() not in pre_active_ids
                                ]
                                new_active_ids = [str(it["id"]).strip() for it in new_items]
                                if new_active_ids and activated_count == 0:
                                    api_orders = sum(int(it.get("numberOfOrders") or 0) for it in new_items)
                                    activated_count = len(new_active_ids)
                                    ready_orders = max(ready_orders, api_orders)
                                    activated_labels.append(f"API confirmed: {api_orders} ord ({len(new_active_ids)} picklist)")
                                    print(
                                        f"[SellerFlex] Confirmed {len(new_active_ids)} newly active picklist(s) via API "
                                        f"despite slow DOM refresh: {new_active_ids} ({api_orders} ord)"
                                    )
                    except Exception as post_api_exc:
                        print(f"Note: post-activation active-picklist API check skipped ({post_api_exc})")

                # Always persist last_activated_count immediately so run_ci_job waits for OMSGuru sync even if reload fails
                if activated_count > 0:
                    base_act_kpi = {
                        "updated_at": now_ist().isoformat(),
                        "node": node_name,
                        "today": max(0, today_avail - (ready_orders if "today" in selected_dates and tomorrow_avail == 0 else 0)),
                        "tomorrow": tomorrow_avail,
                        "future": max(future_avail, prepull_avail),
                        "prepull": prepull_avail,
                        "total": total_avail,
                        "last_activated_at": now_ist().isoformat(),
                        "last_activated_count": activated_count,
                        "last_activated_orders": ready_orders,
                        "future_dates": [
                            {"title": c["title"], "toBePicked": c["toBePicked"], "available": c["available"]}
                            for c in future_cards
                        ],
                    }
                    try:
                        update_order_kpi_snapshot("sellerflex", base_act_kpi)
                    except Exception as kpi_exc:
                        print(f"Warning: could not persist pre-reload activation KPI ({kpi_exc})")
                    try:
                        page.wait_for_timeout(1500)
                        page.reload(wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(2000)
                        post_cards = parse_all_date_cards(page).get("dateCards") or []
                        if post_cards:
                            p_today = sum(c["available"] for c in post_cards if c["kind"] == "today")
                            p_tmr = sum(c["available"] for c in post_cards if c["kind"] == "tomorrow")
                            p_fut = sum(c["available"] for c in post_cards if c["kind"] == "future")
                            p_pre = max((c["available"] for c in post_cards if c["kind"] == "prepull"), default=0)
                            update_order_kpi_snapshot(
                                "sellerflex",
                                {
                                    "updated_at": now_ist().isoformat(),
                                    "node": node_name,
                                    "today": p_today,
                                    "tomorrow": p_tmr,
                                    "future": max(p_fut, p_pre),
                                    "prepull": p_pre,
                                    "total": p_today + p_tmr + max(p_fut, p_pre),
                                    "last_activated_at": now_ist().isoformat(),
                                    "last_activated_count": activated_count,
                                    "last_activated_orders": ready_orders,
                                    "future_dates": [
                                        {"title": c["title"], "toBePicked": c["toBePicked"], "available": c["available"]}
                                        for c in post_cards
                                        if c["kind"] == "future"
                                    ],
                                },
                            )
                    except Exception as post_exc:
                        print(f"Note: post-activation Seller Flex KPI refresh skipped ({post_exc})")
                else:
                    try:
                        cur_sf = {}
                        cur_sf.update(
                            {
                                "updated_at": now_ist().isoformat(),
                                "node": node_name,
                                "today": today_avail,
                                "tomorrow": tomorrow_avail,
                                "future": max(future_avail, prepull_avail),
                                "prepull": prepull_avail,
                                "total": total_avail,
                                "last_activated_count": 0,
                                "last_activated_orders": 0,
                            }
                        )
                        update_order_kpi_snapshot("sellerflex", cur_sf)
                    except Exception:
                        pass

                if activated_count > 0 and active_tab.count() > 0:
                    try:
                        active_tab.click(timeout=5000)
                        page.wait_for_timeout(1200)
                        active_pick_summary = f"Active pick lists: {page.locator('table tbody tr').count()}"
                    except Exception:
                        pass

                if activated_count > 0 and os.getenv("OMSGURU_DIRECT_PUSH_ENABLED", "false").lower() == "true":
                    try:
                        push_res = push_active_picklists_to_oms(
                            ctx,
                            picklist_ids=new_active_ids or None,
                        )
                        oms_picklists_pushed = int(push_res.get("pushed") or 0)
                    except Exception as push_exc:
                        print(f"Warning: OMSGuru picklist push failed (non-blocking): {push_exc}")

                if activated_count == 0 and targets_to_click:
                    try:
                        st_disabled = parse_pick_page_state(page)
                        disabled_rows = [r for r in (st_disabled.get("rows") or []) if not r.get("canActivate")]
                        if total_avail > 0 and disabled_rows:
                            hazmat_blocked = any(
                                re.search(r"hazmat|restrict|unavailable", " ".join(r.get("cells") or []) + " " + str(r.get("buttonText") or ""), re.I)
                                for r in disabled_rows
                            )
                    except Exception:
                        pass

                status_val = "success" if activated_count > 0 else ("error" if hazmat_blocked else "no_action")
                wanted_str = ", ".join(sorted(selected_dates)) + (f" ({future_date})" if future_date else "")
                action_str = (
                    f"Activated {activated_count} picklist(s)"
                    if activated_count > 0
                    else ("Hazmat / Label Disabled" if hazmat_blocked else f"0 picklists ready ({wanted_str})")
                )
                detail_msg = (
                    f"Dates [{wanted_str}]: "
                    + (", ".join(activated_labels) if activated_labels else f"0 ready (Today={today_avail}, Tomorrow={tomorrow_avail}, Future={max(future_avail, prepull_avail)})")
                    + (f". {active_pick_summary}" if active_pick_summary else "")
                )
                if hazmat_blocked:
                    detail_msg = f"Disabled Activate / possible Hazmat restriction. {detail_msg}"
                    record_attention(
                        "hazmat_unavailable",
                        channel="sellerflex",
                        summary=f"Seller Flex QNMP picklist disabled/hazmat ({wanted_str}, avail={total_avail}).",
                        details={"today": today_avail, "tomorrow": tomorrow_avail, "future": max(future_avail, prepull_avail)},
                        run_id=jr.run_id,
                    )
                log_to_supabase(
                    node=node_name,
                    rule_label="Seller Flex Picklist",
                    budget_action=action_str,
                    orders_count=ready_orders,
                    status=status_val,
                    message=detail_msg,
                    dry_run=False,
                )
                step(
                    jr,
                    "activated picklist" if activated_count > 0 else ("hazmat unavailable" if hazmat_blocked else "0 picklists ready"),
                    {"ready": ready_orders, "activated_picklists": activated_count, "oms_picklists_pushed": oms_picklists_pushed},
                )
            finish_run(
                jr,
                status="partial" if hazmat_blocked else "ok",
                current_step="dry run done" if dry_run else ("hazmat unavailable" if hazmat_blocked else ("activated picklist" if activated_count > 0 else "0 picklists ready")),
                progress={
                    "ready": total_avail if dry_run else ready_orders,
                    "activated_picklists": activated_count,
                    "oms_picklists_pushed": oms_picklists_pushed,
                },
                error_summary=detail_msg if hazmat_blocked else "",
            )
        except Exception as exc:
            err_msg = f"Seller Flex run failed: {exc}"
            print(f"ERROR: {err_msg}")
            log_to_supabase(
                node=node_name,
                rule_label="Seller Flex Picklist",
                budget_action="Execution Error",
                orders_count=ready_orders,
                status="error",
                message=err_msg[:450],
                dry_run=dry_run,
            )
            finish_run(
                jr,
                status="error",
                current_step="failed",
                progress={
                    "ready": ready_orders,
                    "activated_picklists": activated_count,
                    "oms_picklists_pushed": oms_picklists_pushed,
                },
                error_summary=err_msg[:450],
            )
            return 1
        finally:
            if ctx is not None or browser is not None:
                close_portal_context(
                    browser,
                    ctx,
                    cloud_object_name=SELLERFLEX_OBJECT_NAME,
                    domain_filter="amazon.",
                    profile_dir=profile_dir,
                    persist_cloud=logged_in_ok,
                )

    should_notify = (not dry_run and activated_count > 0) or (dry_run and notify)
    if should_notify:
        try:
            from notify_ntfy import send_ntfy_card

            slot_rows = [
                ("Available", "Breakdown", f"Today {today_avail} | Tmr {tomorrow_avail} | Fut {max(future_avail, prepull_avail)}")
            ]
            for s in slot_summaries[:4]:
                slot_rows.append(("Pickup Slot", "Activated", s))
            send_ntfy_card(
                title="Seller Flex Picklists" + (" (Dry Run)" if dry_run else " Activated"),
                subtitle=f"{node_name} • Orders Available: {total_avail}",
                status="info" if dry_run else "success",
                metrics=[
                    ("Picked" if not dry_run else "Available", str(ready_orders if not dry_run else total_avail)),
                    ("Today", str(today_avail)),
                    ("Tomorrow", str(tomorrow_avail)),
                ],
                rows=slot_rows,
                footer="Meanwhile process DF / FC / Flipkart in Orders tab",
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
    parser.add_argument("--dates", default="today", help="Comma-separated: today,tomorrow,future")
    parser.add_argument("--future-date", default="", help="Optional specific YYYY-MM-DD future date")
    parser.add_argument("--include-prepull", action="store_true", help="Include Future / Pre-pull tab picklists.")
    parser.add_argument("--notify", action="store_true", help="Send ntfy PNG summary card after inspect/run.")
    args = parser.parse_args()

    if args.save_login:
        interactive_local_login(args.node)
        return

    parsed_dates = {d.strip().lower() for d in (args.dates or "today").split(",") if d.strip()}
    code = run_pick_bot(
        dry_run=args.dry_run,
        target_node=args.node,
        dates=parsed_dates,
        future_date=args.future_date.strip(),
        include_prepull=args.include_prepull,
        notify=args.notify,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()

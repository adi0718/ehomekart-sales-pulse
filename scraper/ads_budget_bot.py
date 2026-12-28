"""
ads_budget_bot.py - Automates Amazon Ads (advertising.amazon.in) Campaign Manager daily budgets
for account 'ehomekart AMS' (entityId=ENTITY24TMYB3OTLG91) and logs every run to Supabase.

Schedule Rules (IST):
  - 12:01 AM IST (--mode reset)        : Remove 'Out of budget', keep Enabled, Set all budgets to ₹100.
  - Every 30 mins (--mode boost / auto):
      * Before 2:00 PM IST (hour < 14) : Increase 'Out of budget' Enabled campaigns by +10%.
      * 2:00 PM IST onwards (hour >=14): Increase 'Out of budget' Enabled campaigns by +6%.
  - --dry-run                          : Runs all navigation, filters, selection, and fills panel, then Cancels.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright
from amazon_session_store import (
    OBJECT_NAME,
    close_portal_context,
    load_office_env,
    open_portal_context,
)
from auto_relogin import try_auto_relogin
from ops_journal import _get_client, finish_run, record_attention, start_run, step
from ads_strategy import (
    classify_campaign_rows_by_acos,
    compute_lookback_date_range,
    effective_strategy_mode,
    evaluate_ads_strategy,
    load_ads_strategy_config,
    parse_acos_value,
)
from profile_lock import LOCKS_DIR

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
DEFAULT_SESSION_FILE = SCRAPER_DIR / "amazon_session_slim.json"
DEFAULT_FULL_SESSION_FILE = SCRAPER_DIR / "amazon_session.json"
DEFAULT_ADS_SESSION_FILE = SCRAPER_DIR / "amazon_ads_session.json"
DEFAULT_URL = "https://advertising.amazon.in/campaign-manager/all-campaigns?entityId=ENTITY24TMYB3OTLG91"
PORTFOLIOS_URL = "https://advertising.amazon.in/cm/portfolios?entityId=ENTITY24TMYB3OTLG91"
TARGET_ACCOUNT = "ehomekart AMS"

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def now_ist_str() -> str:
    return now_ist().strftime("%Y-%m-%d %I:%M:%S %p IST")


ADS_CONFIG_OBJECT = "ads_bot_config.json"
ADS_DAILY_SNAPSHOT_OBJECT = "ads_daily_snapshot.json"


def upload_ads_daily_snapshot(
    client: Any,
    *,
    total_spend: float = 0.0,
    total_sales: float = 0.0,
    portfolios: list[dict[str, Any]] | None = None,
    campaigns: list[dict[str, Any]] | None = None,
) -> bool:
    """Publish daily Ads Spend / Sales / ACOS, portfolio breakdown, and top 5 campaigns to Supabase Storage."""
    if client is None:
        return False
    try:
        spend = round(max(0.0, float(total_spend or 0.0)), 2)
        sales = round(max(0.0, float(total_sales or 0.0)), 2)
        acos = round((spend / sales) * 100.0, 2) if sales > 0 else 0.0
        camps = sorted(
            [dict(c) for c in (campaigns or []) if isinstance(c, dict)],
            key=lambda x: (float(x.get("sales") or 0.0), float(x.get("spend") or 0.0)),
            reverse=True,
        )[:5]
        payload = {
            "date_ist": now_ist().strftime("%Y-%m-%d"),
            "updated_at": now_ist().isoformat(timespec="seconds"),
            "total_spend": spend,
            "total_sales": sales,
            "acos": acos,
            "portfolios": list(portfolios or []),
            "top_campaigns": camps,
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        client.storage.from_("bot-sessions").upload(
            path=ADS_DAILY_SNAPSHOT_OBJECT,
            file=raw,
            file_options={"content-type": "application/json", "upsert": "true"},
        )
        return True
    except Exception as exc:
        print(f"[ads_budget_bot] Failed to upload {ADS_DAILY_SNAPSHOT_OBJECT}: {exc}", flush=True)
        return False


def load_ads_bot_config() -> dict[str, Any]:
    """Load editable Ads Bot rules from Supabase Storage (`bot-sessions/ads_bot_config.json`)."""
    default_cfg: dict[str, Any] = {
        "reset_budget": 100.0,
        "reset_window_start": "00:00",
        "reset_window_end": "00:45",
        "portfolio_inc": 300.0,
        "portfolio_interval_hrs": 2.0,
        "cooldown_min": 25,
        "boost_rules": [
            {"from": "00:45", "to": "14:00", "pct": 10.0, "label": "Pre-2PM Boost", "enabled": True},
            {"from": "14:00", "to": "23:59", "pct": 6.0, "label": "Post-2PM Boost", "enabled": True},
        ],
    }
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return default_cfg
    try:
        from supabase import create_client
        client = create_client(url, key)
        raw = client.storage.from_("bot-sessions").download(ADS_CONFIG_OBJECT)
        if not raw:
            return default_cfg
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            return default_cfg
        out = dict(default_cfg)
        if parsed.get("reset_budget") is not None:
            out["reset_budget"] = max(1.0, float(parsed["reset_budget"]))
        if parsed.get("portfolio_inc") is not None:
            out["portfolio_inc"] = max(1.0, float(parsed["portfolio_inc"]))
        if parsed.get("portfolio_interval_hrs") is not None:
            out["portfolio_interval_hrs"] = max(0.5, float(parsed["portfolio_interval_hrs"]))
        if parsed.get("cooldown_min") is not None:
            out["cooldown_min"] = max(0, int(parsed["cooldown_min"]))
        for k in ("reset_window_start", "reset_window_end"):
            if isinstance(parsed.get(k), str) and re.fullmatch(r"\d{2}:\d{2}", parsed[k].strip()):
                out[k] = parsed[k].strip()
        if isinstance(parsed.get("boost_rules"), list) and parsed["boost_rules"]:
            out["boost_rules"] = parsed["boost_rules"]
        return out
    except Exception:
        return default_cfg


def _hm_to_min(hhmm: str) -> int:
    try:
        h, m = [int(x) for x in str(hhmm).strip().split(":")]
        return h * 60 + m
    except Exception:
        return 0


def resolve_effective_mode_and_pct(
    requested_mode: str,
    boost_pct_override: float | None,
    portfolio_inc: float = 300.0,
    force_reset: bool = False,
    cfg: dict[str, Any] | None = None,
) -> tuple[str, float, str]:
    """Resolve mode ('reset'|'boost'|'portfolio'), amount/%, and human-readable rule label for IST time."""
    dt = now_ist()
    c = cfg or {}
    reset_amt = int(round(float(c.get("reset_budget") or 100.0)))
    r_start = _hm_to_min(str(c.get("reset_window_start") or "00:00"))
    r_end = _hm_to_min(str(c.get("reset_window_end") or "00:45"))
    cur_min = dt.hour * 60 + dt.minute
    p_hrs = float(c.get("portfolio_interval_hrs") or 2.0)
    p_tag = f"{int(p_hrs)}H" if p_hrs.is_integer() else f"{p_hrs}H"

    if requested_mode == "portfolio":
        return "portfolio", float(portfolio_inc), f"{p_tag} Portfolio Check (+₹{int(portfolio_inc)})"
    if requested_mode == "reset":
        if force_reset or (r_start <= cur_min <= r_end):
            return "reset", 0.0, f"Midnight Reset (₹{reset_amt})"
        print(
            f"SAFETY GUARD: Blocking delayed 'reset' trigger at {dt.strftime('%I:%M %p IST')} "
            "(only allowed inside configured reset window unless --force-reset); running boost instead."
        )
    if requested_mode == "auto":
        if (dt.hour == 0 and dt.minute >= 1) or (dt.hour == 1 and dt.minute <= 30) or (r_start <= cur_min <= r_end):
            return "reset", 0.0, f"Midnight Reset (₹{reset_amt})"

    pct = boost_pct_override
    matched_label = ""
    if pct is None:
        rules = c.get("boost_rules") if isinstance(c.get("boost_rules"), list) else []
        for rule in rules:
            if not isinstance(rule, dict) or rule.get("enabled") is False:
                continue
            f_min = _hm_to_min(str(rule.get("from") or "00:00"))
            t_min = _hm_to_min(str(rule.get("to") or "23:59"))
            if f_min <= cur_min <= t_min:
                try:
                    pct = float(rule.get("pct"))
                    matched_label = str(rule.get("label") or "").strip()
                    break
                except Exception:
                    pass
    if pct is None:
        pct = 10.0 if dt.hour < 14 else 6.0
    pct_str = f"{int(pct)}" if float(pct).is_integer() else f"{pct}"
    if boost_pct_override is not None:
        label = f"30m Boost (+{pct_str}%)"
    elif matched_label:
        label = f"{matched_label} (+{pct_str}%)"
    else:
        label = f"Pre-2PM Boost (+{pct_str}%)" if dt.hour < 14 else f"Post-2PM Boost (+{pct_str}%)"
    return "boost", float(pct), label


def log_to_supabase(
    *,
    mode: str,
    rule_label: str,
    budget_action: str,
    campaigns_count: int,
    status: str,
    message: str,
    dry_run: bool,
) -> None:
    """Insert an execution record into Supabase ads_budget_logs."""
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        print("SUPABASE_URL/KEY not configured; skipping DB log.")
        return
    try:
        from supabase import create_client
        client = create_client(url, key)
        dt = now_ist()
        payload: dict[str, Any] = {
            "run_at": dt.astimezone(timezone.utc).isoformat(),
            "run_date_ist": dt.strftime("%Y-%m-%d"),
            "account_name": TARGET_ACCOUNT,
            "mode": mode,
            "rule_label": rule_label,
            "budget_action": budget_action,
            "campaigns_count": campaigns_count,
            "status": status,
            "message": message,
            "dry_run": dry_run,
        }
        client.table("ads_budget_logs").insert(payload).execute()
        print(f"Logged to Supabase ads_budget_logs: status={status} campaigns={campaigns_count}")
        if status == "error" and not dry_run:
            try:
                from notify_ntfy import send_ntfy_card

                is_urgent_reset = str(mode or "").strip().lower() == "reset"
                send_ntfy_card(
                    title=f"Ads Bot Alert: {rule_label}",
                    subtitle=message[:180],
                    status="error",
                    level="urgent" if is_urgent_reset else "alert",
                    metrics=[("Account", TARGET_ACCOUNT), ("Action", budget_action[:28])],
                    rows=[("Schedule", mode.upper(), "Failed"), ("Fix", "Phone Re-Login", "Tap to open")],
                    footer="Tap notification to re-login from mobile",
                    click_url="https://ehomekart-sales-pulse.vercel.app/",
                    priority="max" if is_urgent_reset else "high",
                )
            except Exception as ntfy_exc:
                print(f"Note: could not send Ads error ntfy alert: {ntfy_exc}")
    except Exception as exc:
        print(f"Warning: could not write to ads_budget_logs: {exc}")


def load_storage_state(session_file: Path) -> str:
    tmp_path = SCRAPER_DIR / "_tmp_ads_session.json"
    fallbacks = [session_file, DEFAULT_SESSION_FILE, DEFAULT_ADS_SESSION_FILE, DEFAULT_FULL_SESSION_FILE]
    resolved, source = load_amazon_session(fallbacks, tmp_path)
    print(f"Loaded Amazon session from {source}")
    return resolved


def ensure_target_account(page: Page, target_account: str = TARGET_ACCOUNT) -> None:
    """Ensure top-right Amazon Ads account switcher is set to 'ehomekart AMS'."""
    switcher = page.locator(
        "header button, nav button, [role='banner'] button, header [role='button'], nav [role='button']"
    ).filter(has_text=re.compile(r"eHomeKart|Sponsored ads", re.I)).first

    try:
        switcher.wait_for(state="visible", timeout=25000)
    except PlaywrightTimeoutError:
        try:
            body_txt = page.locator("body").inner_text(timeout=5000)
        except Exception:
            body_txt = ""
        if re.search(r"payment\s+fail(?:ure|ed)|out\s+of\s+balance|insufficient\s+balance|billing\s+issue", body_txt, re.I):
            print("[BILLING_ALERT] Payment/balance issue text visible while waiting for Ads account switcher.")
        try:
            page.reload(wait_until="domcontentloaded", timeout=35000)
        except Exception:
            pass
        try:
            switcher.wait_for(state="visible", timeout=25000)
        except PlaywrightTimeoutError as exc:
            has_entity = "entityId=ENTITY24TMYB3OTLG91" in (page.url or "")
            def _safe_vis(loc) -> bool:
                try:
                    return bool(loc.is_visible())
                except Exception:
                    return False
            has_grid_or_filter = (
                _safe_vis(page.locator('button:has-text("Filter by")').first)
                or _safe_vis(page.locator('[role="grid"]').first)
            )
            if has_entity and has_grid_or_filter:
                print(
                    f"[WARN] Account switcher not visible, but entityId=ENTITY24TMYB3OTLG91 & campaign grid/filter are present ({page.url}); continuing."
                )
                return
            shot_dir = ROOT_DIR / "Data_and_CSVs"
            shot_dir.mkdir(parents=True, exist_ok=True)
            shot_path = shot_dir / "ads_switcher_timeout.png"
            try:
                page.screenshot(path=str(shot_path), full_page=False)
            except Exception:
                pass
            try:
                pg_title = page.title()
            except Exception:
                pg_title = ""
            raise RuntimeError(
                f"Account switcher timeout on url={page.url} title={pg_title!r}: {exc}"
            ) from exc

    if target_account.lower() in switcher.inner_text().lower():
        print(f"Account verified: {target_account}")
        return

    print(f"Switching Amazon Ads account to '{target_account}'...")
    switcher.click()
    opt = page.get_by_text(target_account, exact=False).first
    opt.wait_for(state="visible", timeout=10000)
    opt.click()
    try:
        page.wait_for_load_state("networkidle", timeout=25000)
    except PlaywrightTimeoutError:
        pass
    page.locator('button:has-text("Filter by")').wait_for(state="visible", timeout=25000)
    print(f"Switched account to '{target_account}'.")


def _active_chip_container(page: Page, label_pattern: str):
    return page.locator("button[aria-pressed='true']").filter(
        has_text=re.compile(label_pattern, re.I)
    )


def _remove_filter_chip(page: Page, label_pattern: str) -> bool:
    chip = _active_chip_container(page, label_pattern).first
    if chip.count() == 0:
        return False
    parent = chip.locator("..")
    rem = parent.get_by_role("button", name=re.compile(r"remove", re.I)).first
    if rem.count() > 0:
        rem.click()
        page.wait_for_timeout(1200)
        return True
    sib = chip.locator("xpath=following-sibling::button[1]")
    if sib.count() > 0:
        sib.click()
        page.wait_for_timeout(1200)
        return True
    return False


def _has_billing_alert(page: Page) -> list[str]:
    """Return up to 3 visible Amazon Ads billing/payment failure alert snippets."""
    try:
        return page.evaluate(
            """() => {
              const pat = /payment\\s+fail(?:ure|ed)|out\\s+of\\s+balance|insufficient\\s+balance|billing\\s+issue/i;
              const hits = [];
              const banners = document.querySelectorAll('[role="alert"], .a-alert-error, [data-testid*="alert"], [class*="Alert"]');
              for (const b of banners) {
                const t = (b.innerText || '').replace(/\\s+/g, ' ').trim();
                if (t && pat.test(t)) hits.push(t.slice(0, 140));
              }
              const cells = document.querySelectorAll('[role="grid"] [role="gridcell"], table tbody td');
              for (const c of cells) {
                const t = (c.innerText || '').replace(/\\s+/g, ' ').trim();
                if (t && pat.test(t)) {
                  hits.push(t.slice(0, 140));
                  break;
                }
              }
              return hits.slice(0, 3);
            }"""
        ) or []
    except Exception:
        return []


def _open_filter_by_menu(page: Page):
    """Click 'Filter by' (with fallback + 1x reload) and return the visible menu locator."""
    def _wait_for_hydration() -> None:
        try:
            page.locator(
                '[role="grid"], button:has-text("Filter by"), [role="button"]:has-text("Filter by")'
            ).first.wait_for(state="visible", timeout=20000)
        except Exception:
            pass

    def _try_click_filter() -> bool:
        for loc in (
            page.get_by_role("button", name=re.compile(r"^Filter by$", re.I)).first,
            page.locator('button:has-text("Filter by")').first,
            page.locator('[role="button"]:has-text("Filter by")').first,
            page.locator('button:has-text("Add filter")').first,
        ):
            try:
                loc.wait_for(state="visible", timeout=15000)
                loc.click(timeout=15000)
                return True
            except PlaywrightTimeoutError:
                continue
        return False

    _wait_for_hydration()
    if not _try_click_filter():
        billing_hits = _has_billing_alert(page)
        if billing_hits:
            ams_msg = f"AMS out of balance — Payment failure detected on Amazon Ads ({billing_hits[0][:120]})"
            print(f"[BILLING_ALERT] {ams_msg}")
            try:
                log_to_supabase(
                    mode="auto",
                    rule_label="Pre-Filter Billing Check",
                    budget_action="AMS out of balance",
                    campaigns_count=0,
                    status="AMS out of balance",
                    message=ams_msg[:400],
                    dry_run=False,
                )
            except Exception:
                pass
            try:
                record_attention(
                    "ads_payment_failure",
                    channel="amazon_ads",
                    summary="AMS out of balance — Payment failure detected on Amazon Ads",
                    details={"hits": billing_hits},
                )
            except Exception:
                pass
            raise RuntimeError(ams_msg)
        print(f"[WARN] 'Filter by' button not visible on {page.url}; reloading once...")
        try:
            page.reload(wait_until="domcontentloaded", timeout=35000)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        _wait_for_hydration()
        ensure_target_account(page, TARGET_ACCOUNT)
        if not _try_click_filter():
            shot_dir = ROOT_DIR / "Data_and_CSVs"
            shot_dir.mkdir(parents=True, exist_ok=True)
            shot_path = shot_dir / "ads_filter_timeout.png"
            try:
                page.screenshot(path=str(shot_path), full_page=False)
            except Exception:
                pass
            try:
                pg_title = page.title()
            except Exception:
                pg_title = ""
            raise RuntimeError(
                f"'Filter by' button timeout after reload on url={page.url} title={pg_title!r}"
            )

    menu = page.get_by_role("menu").first
    menu.wait_for(state="visible", timeout=10000)
    return menu


def apply_active_enabled_filter(page: Page) -> None:
    """Ensure 'Active status : Enabled' filter chip is active."""
    if _active_chip_container(page, r"Active status\s*:?\s*Enabled").count() > 0:
        print("Filter verified: Active status : Enabled")
        return

    _remove_filter_chip(page, r"Active status")

    menu = _open_filter_by_menu(page)
    menu.get_by_role("menuitem", name=re.compile(r"Active status", re.I)).first.click()

    enabled_radio = page.get_by_role("radio", name=re.compile(r"^Enabled$", re.I)).first
    enabled_radio.wait_for(state="visible", timeout=10000)
    enabled_radio.check(force=True)
    page.get_by_role("button", name=re.compile(r"^Apply$", re.I)).first.click()
    page.wait_for_timeout(1500)
    print("Applied filter: Active status : Enabled")


def set_out_of_budget_filter(page: Page, enable: bool) -> None:
    """Add or remove the 'Out of budget' filter chip."""
    has_chip = _active_chip_container(page, r"Out of budget").count() > 0
    if enable and has_chip:
        print("Filter verified: Out of budget")
        return
    if not enable and not has_chip:
        print("Filter verified: Out of budget is OFF")
        return

    if not enable:
        if not _remove_filter_chip(page, r"Out of budget"):
            menu = _open_filter_by_menu(page)
            oob = menu.get_by_role("menuitem", name=re.compile(r"Out of budget", re.I)).first
            oob.scroll_into_view_if_needed()
            oob.click()
            page.keyboard.press("Escape")
            page.wait_for_timeout(1500)
        print("Removed filter: Out of budget")
        return

    menu = _open_filter_by_menu(page)
    oob = menu.get_by_role("menuitem", name=re.compile(r"Out of budget", re.I)).first
    oob.scroll_into_view_if_needed()
    oob.click()
    page.keyboard.press("Escape")
    page.wait_for_timeout(1500)
    print("Applied filter: Out of budget")


def ensure_300_results_per_page(page: Page) -> None:
    rpp_btn = page.get_by_role("button", name=re.compile(r"Results per page:", re.I)).first
    if rpp_btn.count() == 0 or "300" in rpp_btn.inner_text():
        return
    rpp_btn.click()
    opt300 = (
        page.get_by_role("option", name=re.compile(r"300"))
        .or_(page.get_by_role("menuitem", name=re.compile(r"300")))
        .first
    )
    if opt300.count() > 0:
        opt300.click()
        page.wait_for_timeout(2000)
        print("Switched Results per page -> 300")


def _get_active_filter_chip_labels(page: Page) -> list[str]:
    """Return visible active filter chip labels on the Amazon Ads Campaigns toolbar."""
    try:
        labels = page.evaluate(
            """() => {
              const out = [];
              const seen = new Set();
              const candidates = document.querySelectorAll('button[aria-pressed="true"], [data-testid*="chip" i], [data-e2e-id*="chip" i], [class*="FilterChip" i], [class*="filter-chip" i], [role="listitem"]');
              for (const el of candidates) {
                const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (!t || t.length > 80) continue;
                if (!t.includes(':') && !/out of budget|enabled|paused|archived|sponsored|delivery/i.test(t)) continue;
                if (seen.has(t)) continue;
                seen.add(t);
                out.push(t);
              }
              return out.slice(0, 12);
            }"""
        ) or []
        return [str(x) for x in labels]
    except Exception:
        return []


def _wait_for_stable_total(page: Page, max_wait_sec: int = 15) -> int:
    """Wait until count_visible_rows(page) returns the same value on two reads 3s apart."""
    deadline = time.time() + max(3, max_wait_sec)
    prev = count_visible_rows(page)
    while time.time() < deadline:
        page.wait_for_timeout(3000)
        cur = count_visible_rows(page)
        if cur > 0 and cur == prev:
            return cur
        prev = cur
    return prev


def count_visible_rows(page: Page) -> int:
    total_loc = page.get_by_text(re.compile(r"^Total:\s*\d+", re.I)).first
    if total_loc.count() > 0:
        m = re.search(r"Total:\s*(\d+)", total_loc.inner_text(), re.I)
        if m:
            return int(m.group(1))
    row_boxes = page.locator("input[type='checkbox'][aria-checked]")
    return max(0, row_boxes.count() - 1)


def _get_select_all_checkbox(page: Page):
    loc = page.locator('[data-e2e-id="campaignOverviewAllCampaigns:bulkActions:selectAllCheckbox"]').first
    if loc.count() > 0:
        return loc
    return page.locator("thead input[type='checkbox'], [role='columnheader'] input[type='checkbox']").first


def select_all_and_open_budget_panel(page: Page) -> int:
    """Click the Select-all checkbox (force=True past Storm UI wrapper) and open Bulk actions -> Budget."""
    select_all = _get_select_all_checkbox(page)
    select_all.wait_for(state="attached", timeout=15000)
    select_all.scroll_into_view_if_needed()
    if select_all.get_attribute("aria-checked") != "true":
        select_all.click(force=True)
    page.wait_for_timeout(800)

    bulk_btn = page.get_by_role("button", name=re.compile(r"Bulk actions\s*\(\d+\s*selected\)", re.I)).first
    try:
        bulk_btn.wait_for(state="visible", timeout=12000)
    except Exception:
        # Retry select-all once if Amazon Ads Storm UI ignored the first click
        try:
            select_all.click(force=True)
            page.wait_for_timeout(1200)
        except Exception:
            pass
        bulk_btn.wait_for(state="visible", timeout=15000)
    m = re.search(r"\((\d+)\s*selected\)", bulk_btn.inner_text(), re.I)
    selected_count = int(m.group(1)) if m else 0
    if selected_count == 0:
        return 0

    print(f"Selected {selected_count} campaigns -> opening Bulk actions -> Budget...")
    bulk_btn.click()
    menu = page.get_by_role("menu").first
    menu.wait_for(state="visible", timeout=10000)
    menu.get_by_role("menuitem", name=re.compile(r"^Budget$", re.I)).first.click()
    page.get_by_text(re.compile(r"^Change budget$", re.I)).first.wait_for(state="visible", timeout=10000)
    return selected_count


def set_ads_date_range(page: Page, lookback_days: int) -> str:
    """Best-effort switch of Amazon Ads Campaign Manager date range to last N days (e.g., 10d)."""
    start_d, end_d = compute_lookback_date_range(lookback_days)
    # Closest preset fallback order when custom date inputs aren't directly fillable
    preset_candidates = []
    if lookback_days == 7:
        preset_candidates.append(("Last 7 days", re.compile(r"Last\s*7\s*days", re.I)))
    elif lookback_days == 14:
        preset_candidates.append(("Last 14 days", re.compile(r"Last\s*14\s*days", re.I)))
    elif lookback_days == 30:
        preset_candidates.append(("Last 30 days", re.compile(r"Last\s*30\s*days", re.I)))
    else:
        preset_candidates.append(("Last 7 days", re.compile(r"Last\s*7\s*days", re.I)))
        preset_candidates.append(("Last 14 days", re.compile(r"Last\s*14\s*days", re.I)))

    try:
        # Amazon Ads renders TWO date pickers: (1) top KPI summary bar, (2) Performance + Campaigns table toolbar.
        # We MUST click the table toolbar's date picker (the LAST date button above the grid), not the top KPI bar.
        date_candidates = page.locator(
            '[data-e2e-id*="date" i] button, button[data-e2e-id*="date" i], '
            'button[aria-label*="date" i], [data-testid*="date-range" i] button'
        )
        if date_candidates.count() == 0:
            date_candidates = page.get_by_role(
                "button",
                name=re.compile(
                    r"(Today|Yesterday|Last\s+\d+\s+days|This\s+month|Last\s+month|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec),?\s+\d{4}\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\b)",
                    re.I,
                ),
            )
        if date_candidates.count() == 0:
            print("[STRATEGY] Date-range button not found; keeping current portal date range.")
            return "unchanged (button not found)"

        # Pick the last visible date button that isn't a column header ("start date"/"end date")
        date_btn = None
        for idx in range(date_candidates.count() - 1, -1, -1):
            cand = date_candidates.nth(idx)
            try:
                if not cand.is_visible():
                    continue
                txt = (cand.inner_text(timeout=1500) or "").strip()
                if re.search(r"start\s+date|end\s+date", txt, re.I):
                    continue
                date_btn = cand
                print(f"[STRATEGY] Clicking table date picker button: '{txt}'")
                break
            except Exception:
                continue
        if date_btn is None:
            print("[STRATEGY] No visible table date-range button found; keeping current portal date range.")
            return "unchanged (button not visible)"

        # If the table already shows a multi-day range (e.g. '20 Dec - 26 Dec, 2026'), avoid a redundant click/reload.
        btn_txt = (date_btn.inner_text(timeout=1500) or "").strip()
        if lookback_days in (7, 10, 14) and re.search(r"[-–]", btn_txt) and not re.search(r"today|yesterday", btn_txt, re.I):
            print(f"[STRATEGY] Table date range already set: '{btn_txt}' (skipping redundant click)")
            return f"already set ({btn_txt})"

        date_btn.scroll_into_view_if_needed(timeout=4000)
        date_btn.click(timeout=8000)
        page.wait_for_timeout(900)

        applied_label = ""
        # 1. Try exact preset if lookback matches a standard Amazon Ads preset
        if lookback_days in (7, 14, 30):
            for label, pat in preset_candidates:
                opt = (
                    page.get_by_role("option", name=pat)
                    .or_(page.get_by_role("menuitem", name=pat))
                    .or_(page.get_by_role("button", name=pat))
                    .first
                )
                if opt.count() > 0 and opt.is_visible():
                    opt.click(timeout=5000)
                    applied_label = label
                    break

        # 2. For custom lookback (e.g. 10d), try custom start/end date inputs first
        if not applied_label:
            start_inp = page.locator(
                'input[aria-label*="start date" i], input[placeholder*="start" i], input[name*="start" i]'
            ).first
            end_inp = page.locator(
                'input[aria-label*="end date" i], input[placeholder*="end" i], input[name*="end" i]'
            ).first
            if start_inp.count() > 0 and end_inp.count() > 0 and start_inp.is_visible() and end_inp.is_visible():
                fmt_candidates = [
                    (start_d.strftime("%d/%m/%Y"), end_d.strftime("%d/%m/%Y")),
                    (start_d.strftime("%Y-%m-%d"), end_d.strftime("%Y-%m-%d")),
                ]
                for s_str, e_str in fmt_candidates:
                    try:
                        start_inp.fill(s_str)
                        end_inp.fill(e_str)
                        end_inp.press("Tab")
                        applied_label = f"Custom {s_str} -> {e_str} ({lookback_days}d)"
                        break
                    except Exception:
                        continue

        # 3. Fallback to closest standard preset (e.g., Last 7 days)
        if not applied_label:
            for label, pat in preset_candidates:
                opt = (
                    page.get_by_role("option", name=pat)
                    .or_(page.get_by_role("menuitem", name=pat))
                    .or_(page.get_by_role("button", name=pat))
                    .or_(page.get_by_text(pat))
                    .first
                )
                if opt.count() > 0 and opt.is_visible():
                    opt.click(timeout=5000)
                    applied_label = f"{label} (fallback for {lookback_days}d)"
                    break

        # Click Save / Apply if shown
        save_btn = page.get_by_role("button", name=re.compile(r"^(Save|Apply|Done)$", re.I)).first
        if save_btn.count() > 0 and save_btn.is_visible():
            try:
                save_btn.click(timeout=5000)
            except Exception:
                pass
        else:
            page.keyboard.press("Escape")

        if applied_label:
            page.wait_for_timeout(3500)
            print(f"[STRATEGY] Date range set to: {applied_label}")
            return applied_label
        page.keyboard.press("Escape")
        print("[STRATEGY] Could not match date range option; keeping current portal date range.")
        return "unchanged (option not matched)"
    except Exception as exc:
        print(f"[STRATEGY] Warning: failed to switch date range ({exc}); continuing.")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return f"unchanged ({exc})"


def read_campaign_acos_rows(page: Page) -> list[dict[str, Any]]:
    """Read visible campaign rows with name and ACOS from Amazon Ads AG Grid (supports horizontal scroll) or HTML table."""
    try:
        page.evaluate("""() => {
          const vp = document.querySelector('.ag-center-cols-viewport');
          if (vp) vp.scrollIntoView({ behavior: 'instant', block: 'center' });
        }""")
        page.wait_for_selector('.ag-center-cols-container [row-index]', timeout=12000)
    except Exception:
        pass
    raw = page.evaluate(
        """async () => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const vp = document.querySelector('.ag-center-cols-viewport');
          if (vp) {
            const bvp = document.querySelector('.ag-body-viewport') || vp;
            const maxX = Math.max(0, vp.scrollWidth - vp.clientWidth);
            const maxY = Math.max(0, bvp.scrollHeight - bvp.clientHeight);
            const yStep = Math.max(250, Math.floor((bvp.clientHeight || 500) * 0.8));
            const maxSteps = 30;

            // 1. Sweep horizontally once to discover the ACOS col-id & its scrollLeft
            let acosCid = null;
            let acosX = 0;
            const seenCols = {};
            for (let x = 0; x <= maxX + 400; x += 400) {
              const targetX = Math.min(x, maxX);
              vp.scrollLeft = targetX;
              await new Promise(r => setTimeout(r, 250));
              const headers = Array.from(document.querySelectorAll('.ag-header-cell[col-id]'));
              for (const h of headers) {
                const cid = h.getAttribute('col-id');
                if (cid) seenCols[cid] = norm(h.innerText || h.textContent);
              }
              const acosHeader = headers.find(h => {
                const cid = (h.getAttribute('col-id') || '').toLowerCase();
                const txt = norm(h.innerText || h.textContent).toLowerCase();
                return cid === 'acos' || cid.includes('acos') || /^acos\\b|\\bacos\\b/.test(txt);
              });
              if (acosHeader) {
                acosCid = acosHeader.getAttribute('col-id');
                acosX = targetX;
                break;
              }
              if (x >= maxX) break;
            }
            if (!acosCid) {
              vp.scrollLeft = 0;
              bvp.scrollTop = 0;
              return { mode: 'ag-grid', acosIdx: -1, headers: Object.values(seenCols), colIds: Object.keys(seenCols), rows: [] };
            }

            // 2. Sweep vertically at scrollLeft=0 to collect ALL campaign names by row-index
            const namesMap = {};
            vp.scrollLeft = 0;
            bvp.scrollTop = 0;
            await new Promise(r => setTimeout(r, 200));
            for (let step = 0; step < maxSteps; step++) {
              const targetY = Math.min(step * yStep, maxY);
              bvp.scrollTop = targetY;
              await new Promise(r => setTimeout(r, 200));
              for (const row of document.querySelectorAll('.ag-center-cols-container [row-index], .ag-pinned-left-cols-container [row-index]')) {
                const ri = row.getAttribute('row-index');
                const cell = row.querySelector('[col-id="name"]');
                if (ri != null && cell && !namesMap[ri]) {
                  namesMap[ri] = norm(cell.innerText).slice(0, 80);
                }
              }
              if (targetY >= maxY) break;
            }

            // 3. Sweep vertically at acosX to collect ALL ACOS cells by row-index
            const acosMap = {};
            vp.scrollLeft = acosX;
            bvp.scrollTop = 0;
            await new Promise(r => setTimeout(r, 250));
            for (let step = 0; step < maxSteps; step++) {
              const targetY = Math.min(step * yStep, maxY);
              bvp.scrollTop = targetY;
              await new Promise(r => setTimeout(r, 250));
              for (const row of document.querySelectorAll('.ag-center-cols-container [row-index]')) {
                const ri = row.getAttribute('row-index');
                const cell = row.querySelector(`[col-id="${acosCid}"]`);
                if (ri != null && cell) {
                  acosMap[ri] = norm(cell.innerText);
                }
              }
              if (targetY >= maxY) break;
            }

            vp.scrollLeft = 0;
            bvp.scrollTop = 0;
            await new Promise(r => setTimeout(r, 150));

            const allIndices = Array.from(new Set([...Object.keys(namesMap), ...Object.keys(acosMap)]))
              .map(Number)
              .filter(n => !Number.isNaN(n))
              .sort((a, b) => a - b);
            const rows = allIndices.map(idx => {
              const ri = String(idx);
              return {
                row_index: idx,
                name: namesMap[ri] || `Row ${idx + 1}`,
                acos_text: acosMap[ri] || '',
              };
            });
            return { mode: 'ag-grid', acosIdx: 0, acosCid, headers: Object.keys(seenCols), rows };
          }
          // Fallback: plain ARIA grid or HTML table
          let headerCells = Array.from(document.querySelectorAll('[role="columnheader"]'));
          let rowEls = Array.from(document.querySelectorAll('[role="row"]')).filter(r => r.querySelector('[role="gridcell"], [role="cell"]'));
          if (headerCells.length === 0 || rowEls.length === 0) {
            const tbl = document.querySelector('table');
            if (!tbl) return { mode: 'none', acosIdx: -1, nameIdx: -1, headers: [], rows: [] };
            headerCells = Array.from(tbl.querySelectorAll('thead th'));
            rowEls = Array.from(tbl.querySelectorAll('tbody tr'));
          }
          const headers = headerCells.map(h => norm(h.innerText || h.textContent));
          const acosIdx = headers.findIndex(h => /^acos\\b|\\bacos\\b/i.test(h));
          const nameIdx = headers.findIndex(h => /campaign/i.test(h));
          if (acosIdx < 0) return { mode: 'table', acosIdx: -1, nameIdx, headers, rows: [] };
          const rows = [];
          rowEls.forEach((r, idx) => {
            const cells = Array.from(r.querySelectorAll('[role="gridcell"], [role="cell"], td'));
            if (cells.length <= acosIdx) return;
            const cb = r.querySelector('input[type="checkbox"]');
            if (!cb) return;
            const nameText = nameIdx >= 0 && cells[nameIdx] ? norm(cells[nameIdx].innerText) : `Row ${idx + 1}`;
            const acosText = norm(cells[acosIdx].innerText);
            rows.push({ row_index: idx, name: nameText.slice(0, 80), acos_text: acosText });
          });
          return { mode: 'table', acosIdx, nameIdx, headers: headers.slice(0, 20), rows };
        }"""
    ) or {}
    if int(raw.get("acosIdx", -1)) < 0:
        print(f"[STRATEGY] ACOS column not visible in table (mode={raw.get('mode')}, headers={raw.get('headers', [])})")
        return []
    out: list[dict[str, Any]] = []
    for item in raw.get("rows") or []:
        out.append(
            {
                "row_index": int(item["row_index"]),
                "name": str(item.get("name") or ""),
                "acos_text": str(item.get("acos_text") or ""),
                "acos_pct": parse_acos_value(item.get("acos_text")),
            }
        )
    return out


def select_campaign_rows_by_indices(page: Page, row_indices: set[int]) -> int:
    """Uncheck select-all, check only the specified row indices, and open Bulk actions -> Budget."""
    if not row_indices:
        return 0
    select_all = _get_select_all_checkbox(page)
    if select_all.count() > 0 and select_all.get_attribute("aria-checked") == "true":
        select_all.click(force=True)
        page.wait_for_timeout(400)

    checked = page.evaluate(
        """(indices) => {
          const wanted = new Set(indices);
          // Support AG Grid rows matched by [row-index]
          const agRows = Array.from(document.querySelectorAll('.ag-pinned-left-cols-container [row-index], .ag-center-cols-container [row-index]'))
            .filter(r => r.querySelector('input[type="checkbox"]'));
          if (agRows.length > 0) {
            let count = 0;
            for (const r of agRows) {
              const ri = Number(r.getAttribute('row-index'));
              const cb = r.querySelector('input[type="checkbox"]');
              if (!cb || Number.isNaN(ri)) continue;
              const isChecked = cb.checked || cb.getAttribute('aria-checked') === 'true';
              const shouldCheck = wanted.has(ri);
              if (shouldCheck && !isChecked) {
                cb.click();
                count++;
              } else if (!shouldCheck && isChecked) {
                cb.click();
              } else if (shouldCheck && isChecked) {
                count++;
              }
            }
            return count;
          }
          let rowEls = Array.from(document.querySelectorAll('[role="row"]')).filter(r => r.querySelector('[role="gridcell"], [role="cell"]'));
          if (rowEls.length === 0) {
            const tbl = document.querySelector('table');
            if (!tbl) return 0;
            rowEls = Array.from(tbl.querySelectorAll('tbody tr'));
          }
          let count = 0;
          rowEls.forEach((r, idx) => {
            const cb = r.querySelector('input[type="checkbox"]');
            if (!cb) return;
            const isChecked = cb.checked || cb.getAttribute('aria-checked') === 'true';
            const shouldCheck = wanted.has(idx);
            if (shouldCheck && !isChecked) {
              cb.click();
              count++;
            } else if (!shouldCheck && isChecked) {
              cb.click();
            } else if (shouldCheck && isChecked) {
              count++;
            }
          });
          return count;
        }""",
        sorted(row_indices),
    ) or 0
    page.wait_for_timeout(700)
    if checked == 0:
        return 0

    bulk_btn = page.get_by_role("button", name=re.compile(r"Bulk actions\s*\(\d+\s*selected\)", re.I)).first
    bulk_btn.wait_for(state="visible", timeout=10000)
    m = re.search(r"\((\d+)\s*selected\)", bulk_btn.inner_text(), re.I)
    selected_count = int(m.group(1)) if m else int(checked)
    if selected_count == 0:
        return 0

    print(f"[STRATEGY] Selected {selected_count} targeted campaign(s) -> opening Bulk actions -> Budget...")
    bulk_btn.click()
    menu = page.get_by_role("menu").first
    menu.wait_for(state="visible", timeout=10000)
    menu.get_by_role("menuitem", name=re.compile(r"^Budget$", re.I)).first.click()
    page.get_by_text(re.compile(r"^Change budget$", re.I)).first.wait_for(state="visible", timeout=10000)
    return selected_count


def _apply_strategy_boost_batches(
    page: Page,
    *,
    eff_strat: str,
    base_boost_pct: float,
    strat_cfg: dict[str, Any],
    dry_run: bool,
) -> tuple[int, dict[str, Any] | None]:
    """Read ACOS rows, split into stop/boost_2x/normal, and apply per-bucket budget changes.
    Returns (total_updated, summary_dict) or (0, None) if ACOS column is unavailable (caller falls back to bulk).
    """
    rows = read_campaign_acos_rows(page)
    if not rows:
        return 0, None

    stop_pct = float(strat_cfg.get("acos_stop_pct", 35.0))
    boost_pct_thr = float(strat_cfg.get("acos_boost_pct", 15.0))
    boost_mult = max(1.0, min(5.0, float(strat_cfg.get("boost_multiplier", 2.0))))
    buckets = classify_campaign_rows_by_acos(
        rows,
        eff_strat,
        acos_stop_pct=stop_pct,
        acos_boost_pct=boost_pct_thr,
    )
    stop_rows = buckets["stop"]
    boost2x_rows = buckets["boost_2x"]
    normal_rows = buckets["normal"]

    print(
        f"[STRATEGY:{eff_strat}] Scanned {len(rows)} campaigns | "
        f"stop(>{stop_pct:.1f}%)={len(stop_rows)} | "
        f"boost_{boost_mult:g}x(<{boost_pct_thr:.1f}%)={len(boost2x_rows)} | "
        f"normal={len(normal_rows)}"
    )
    if stop_rows:
        print("[STRATEGY] Stopping (skipping boost): " + ", ".join(f"{r['name']} ({r['acos_text']})" for r in stop_rows[:15]))
    if boost2x_rows:
        print(f"[STRATEGY] Boosting {boost_mult:g}x: " + ", ".join(f"{r['name']} ({r['acos_text']})" for r in boost2x_rows[:15]))

    total_updated = 0
    if boost2x_rows:
        pct_boosted = min(100.0, round(float(base_boost_pct) * boost_mult, 2))
        sel = select_campaign_rows_by_indices(page, {r["row_index"] for r in boost2x_rows})
        if sel > 0:
            apply_bulk_budget_change(page, "boost", pct_boosted, 0.0, dry_run)
            total_updated += sel
            if not dry_run:
                page.wait_for_timeout(1200)

    if normal_rows and not (dry_run and boost2x_rows):
        sel = select_campaign_rows_by_indices(page, {r["row_index"] for r in normal_rows})
        if sel > 0:
            apply_bulk_budget_change(page, "boost", float(base_boost_pct), 0.0, dry_run)
            total_updated += sel

    summary = {
        "scanned": len(rows),
        "stop_count": len(stop_rows),
        "boost_2x_count": len(boost2x_rows),
        "normal_count": len(normal_rows),
        "stop_campaigns": [{"name": r["name"], "acos": r["acos_text"]} for r in stop_rows[:30]],
        "boost_2x_campaigns": [{"name": r["name"], "acos": r["acos_text"]} for r in boost2x_rows[:30]],
        "normal_campaigns": [{"name": r["name"], "acos": r["acos_text"]} for r in normal_rows[:30]],
    }
    return total_updated, summary


def apply_bulk_budget_change(
    page: Page,
    mode: str,
    boost_pct: float,
    reset_amount: float,
    dry_run: bool,
) -> str:
    """Fill Change budget panel and click Save changes (or Cancel in dry-run). Returns action description."""
    target_option = "Increase budget by (%)" if mode == "boost" else "Set budget to (₹)"
    target_value = (
        str(int(boost_pct) if float(boost_pct).is_integer() else boost_pct)
        if mode == "boost"
        else str(int(reset_amount) if float(reset_amount).is_integer() else reset_amount)
    )
    action_desc = f"Increase budget by {target_value}%" if mode == "boost" else f"Set budget to ₹{target_value}"

    action_btn = page.locator("button").filter(
        has_text=re.compile(r"(Increase|Decrease|Set)\s+budget\s+(by|to)\s+\([%₹]\)", re.I)
    ).first
    action_btn.wait_for(state="visible", timeout=10000)
    if target_option.lower() not in action_btn.inner_text().lower():
        action_btn.click()
        listbox = page.get_by_role("listbox").first
        listbox.wait_for(state="visible", timeout=10000)
        listbox.get_by_role("option", name=target_option, exact=True).click()
        page.wait_for_timeout(400)

    amt_input = (
        page.get_by_role("spinbutton").first
        if page.get_by_role("spinbutton").count() > 0
        else page.locator("input[type='number']").first
    )
    amt_input.wait_for(state="visible", timeout=10000)
    amt_input.click()
    amt_input.fill("")
    amt_input.fill(target_value)
    amt_input.press("Tab")
    page.wait_for_timeout(400)

    if dry_run:
        shot_path = ROOT_DIR / "Data_and_CSVs" / f"dry_run_ads_{mode}.png"
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shot_path))
        print(f"DRY RUN: Verified '{target_option}' = '{target_value}'. Screenshot: {shot_path}")
        page.get_by_role("button", name=re.compile(r"^Cancel$", re.I)).first.click()
        select_all = _get_select_all_checkbox(page)
        if select_all.count() > 0 and select_all.get_attribute("aria-checked") == "true":
            select_all.click(force=True)
        return action_desc

    save_btn = page.get_by_role("button", name=re.compile(r"^Save changes$", re.I)).first
    save_btn.wait_for(state="visible", timeout=10000)
    if save_btn.is_disabled():
        raise RuntimeError(f"Save changes button stayed disabled for {action_desc}")
    save_btn.click()
    page.get_by_text(re.compile(r"^Change budget$", re.I)).first.wait_for(state="hidden", timeout=25000)
    page.wait_for_timeout(1500)
    print(f"SUCCESS [{now_ist_str()}]: {action_desc}")
    return action_desc


def _is_portfolio_check_due(min_interval_minutes: int = 115) -> bool:
    """Return True if no non-dry-run portfolio check happened in the last `min_interval_minutes`."""
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return True
    try:
        from supabase import create_client

        client = create_client(url, key)
        res = (
            client.table("ads_budget_logs")
            .select("run_at")
            .eq("mode", "portfolio")
            .eq("dry_run", False)
            .in_("status", ["success", "no_action"])
            .order("id", desc=True)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        if not rows:
            return True
        last_dt = datetime.fromisoformat(str(rows[0]["run_at"]).replace("Z", "+00:00"))
        elapsed_min = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60.0
        return elapsed_min >= min_interval_minutes
    except Exception as exc:
        print(f"Note: could not check last portfolio run time ({exc}); running check.")
        return True


def _is_signin_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "signin"))


def _scan_budgeted_portfolios(page: Page) -> list[dict[str, Any]]:
    """
    Scan ALL budgeted portfolios cleanly across both AG-Grid ([role='row'][row-index])
    and Storm/HTML table layouts on /cm/portfolios (no silent 0-row regressions).
    """
    try:
        ensure_300_results_per_page(page)
    except Exception:
        pass
    collected: dict[str, dict[str, Any]] = {}

    def _harvest_visible() -> list[dict[str, Any]]:
        return page.evaluate(
            """() => {
                // 1) Try explicit AG-Grid [role="row"][row-index] first
                const indexedRows = Array.from(document.querySelectorAll('[role="row"][row-index]'));
                if (indexedRows.length > 0) {
                    const rowsByIdx = new Map();
                    for (const row of indexedRows) {
                        const rIdx = row.getAttribute('row-index');
                        if (rIdx === null) continue;
                        if (!rowsByIdx.has(rIdx)) rowsByIdx.set(rIdx, []);
                        rowsByIdx.get(rIdx).push(row);
                    }
                    const out = [];
                    for (const [rIdx, els] of rowsByIdx.entries()) {
                        let inputEl = null;
                        let name = '';
                        const statuses = [];
                        for (const el of els) {
                            const inp = el.querySelector('input[aria-label="enter amount in ₹"]');
                            if (inp && (inp.readOnly || (inp.id || '').includes('currency_renderer_input'))) {
                                inputEl = inp;
                            }
                            const link = el.querySelector('a');
                            if (link && (link.innerText || '').trim() && !name) {
                                name = link.innerText.trim();
                            }
                            for (const cell of el.querySelectorAll('[role="gridcell"]')) {
                                const t = (cell.innerText || '').replace(/\\s+/g, ' ').trim();
                                if (t && t.length < 80) statuses.push(t);
                            }
                        }
                        if (inputEl) {
                            out.push({
                                rowKey: `idx:${rIdx}`,
                                rowIndex: rIdx,
                                inputId: inputEl.id || '',
                                name: name || `Portfolio #${Number(rIdx) + 1}`,
                                statuses,
                                value: (inputEl.value || '').trim(),
                            });
                        }
                    }
                    if (out.length > 0) return out;
                }

                // 2) Universal coordinate + input matcher scoped strictly to [role="grid"] (Storm/React tables)
                const inputs = Array.from(document.querySelectorAll('input[aria-label="enter amount in ₹"], input'))
                    .filter(inp => {
                        const aria = (inp.getAttribute('aria-label') || '').toLowerCase();
                        const id = (inp.id || '').toLowerCase();
                        if (aria.includes('enter amount in')) return inp.readOnly || id.includes('currency_renderer_input') || !id.includes('editable');
                        return id.includes('currency_renderer_input');
                    });
                if (inputs.length === 0) return [];

                const grid = inputs[0].closest('[role="grid"], [role="table"], table') || document;

                const nameLinks = Array.from(document.querySelectorAll('a[href*="/cm/portfolios/"], a'))
                    .filter(a => !a.closest('nav, [role="navigation"], aside'))
                    .map(a => ({
                        text: (a.innerText || '').trim(),
                        href: a.getAttribute('href') || '',
                        r: a.getBoundingClientRect(),
                    }))
                    .filter(x => x.text && x.r.width > 0 && x.r.height > 0 && (x.href.includes('/portfolios/') || (x.r.left >= 250 && x.r.left < 650)));

                const statusEls = Array.from(grid.querySelectorAll('[role="gridcell"], [role="cell"], span, div, td'))
                    .filter(el => !el.closest('[role="columnheader"]'))
                    .map(el => ({ text: (el.innerText || '').trim(), r: el.getBoundingClientRect() }))
                    .filter(x => x.r.width > 0 && x.r.height > 0 && x.r.left >= 220 && x.r.left <= 750 && x.text && x.text.length < 80 && !x.text.includes('\\n'));

                return inputs.map((inp, idx) => {
                    const ir = inp.getBoundingClientRect();
                    if (ir.width <= 0 || ir.height <= 0) return null;
                    const inpCy = ir.top + ir.height / 2;
                    const rowContainer = inp.closest('tr, [role="row"]');
                    let bestName = '';
                    const rowStatuses = [];
                    if (rowContainer) {
                        const rLink = rowContainer.querySelector('a');
                        if (rLink && (rLink.innerText || '').trim()) bestName = rLink.innerText.trim();
                        for (const cell of rowContainer.querySelectorAll('td, [role="gridcell"], span, div')) {
                            const t = (cell.innerText || '').replace(/\\s+/g, ' ').trim();
                            if (t && t.length < 80 && !t.includes('\\n')) rowStatuses.push(t);
                        }
                    }
                    if (!bestName) {
                        let bestDy = 999;
                        for (const nl of nameLinks) {
                            const cy = nl.r.top + nl.r.height / 2;
                            const dy = Math.abs(cy - inpCy);
                            if (dy < 26 && dy < bestDy) {
                                bestDy = dy;
                                bestName = nl.text;
                            }
                        }
                    }
                    if (rowStatuses.length === 0) {
                        for (const s of statusEls) {
                            const cy = s.r.top + s.r.height / 2;
                            if (Math.abs(cy - inpCy) < 26) rowStatuses.push(s.text);
                        }
                    }
                    const nameKey = bestName || `Portfolio #${idx + 1}`;
                    return {
                        rowKey: inp.id || `name:${nameKey}`,
                        rowIndex: String(idx),
                        inputId: inp.id || '',
                        name: nameKey,
                        statuses: rowStatuses,
                        value: (inp.value || '').trim(),
                    };
                }).filter(Boolean);
            }"""
        )

    for scroll_top in (0, 400, 800, 1200, 1600, 2000):
        page.evaluate(
            """(y) => {
                const vp = document.querySelector('.ag-body-viewport');
                if (vp) vp.scrollTop = y;
                window.scrollTo(0, y);
            }""",
            scroll_top,
        )
        page.wait_for_timeout(300)
        for item in _harvest_visible():
            k = str(item.get("rowKey") or item.get("name"))
            prev = collected.get(k)
            if not prev:
                collected[k] = item
                continue
            prev_placeholder = str(prev.get("name") or "").startswith("Portfolio #")
            new_placeholder = str(item.get("name") or "").startswith("Portfolio #")
            if (prev_placeholder and not new_placeholder) or (not prev.get("statuses") and item.get("statuses")):
                collected[k] = item

    page.evaluate(
        "() => { const vp = document.querySelector('.ag-body-viewport'); if (vp) vp.scrollTop = 0; window.scrollTo(0, 0); }"
    )
    return sorted(collected.values(), key=lambda x: int(x.get("rowIndex") or 0))


def _scroll_grid_until_input(page: Page, inp_id: str, row_idx: str) -> None:
    """Ensure virtualized row/input is mounted in the DOM before clicking."""
    target_sel = (
        f'[id="{inp_id}"]'
        if inp_id
        else f'[role="row"][row-index="{row_idx}"] input[aria-label="enter amount in ₹"]'
    )
    if page.locator(target_sel).count() > 0:
        return
    for scroll_top in (0, 350, 700, 1050, 1400, 1750, 2100):
        page.evaluate(
            """(y) => {
                const vp = document.querySelector('.ag-body-viewport');
                if (vp) vp.scrollTop = y;
                window.scrollTo(0, y);
            }""",
            scroll_top,
        )
        page.wait_for_timeout(250)
        if page.locator(target_sel).count() > 0:
            return


def _run_portfolio_check_on_page(
    page: Page,
    *,
    portfolio_inc: float,
    dry_run: bool,
    record_log: bool,
    portfolio_interval_hrs: float = 2.0,
) -> int:
    """Navigate to Amazon Ads Portfolios page and boost any Out-of-budget / Not-delivering portfolio cap by +₹inc."""
    p_tag = f"{int(portfolio_interval_hrs)}H" if float(portfolio_interval_hrs).is_integer() else f"{portfolio_interval_hrs}H"
    rule_label = f"{p_tag} Portfolio Check (+₹{int(portfolio_inc)})"
    updated_names: list[str] = []

    page.goto(PORTFOLIOS_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(2500)

    if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
        relogin_ok, _ = try_auto_relogin(page, "amazon")
        if relogin_ok:
            page.goto(PORTFOLIOS_URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except PlaywrightTimeoutError:
                pass
            page.wait_for_timeout(2000)
    if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
        raise RuntimeError("Amazon Ads session expired (redirected to Sign In) on Portfolios page.")

    ensure_target_account(page, TARGET_ACCOUNT)
    try:
        page.locator(r"text=/Total:\s*\d+/i").first.wait_for(state="visible", timeout=15000)
    except Exception:
        pass
    ensure_300_results_per_page(page)
    page.wait_for_timeout(1200)

    rows = _scan_budgeted_portfolios(page)
    oob_rows = [
        r
        for r in rows
        if any(
            ("out of budget" in s.lower() or "portfolio not delivering" in s.lower())
            and "ended" not in s.lower()
            and "paused" not in s.lower()
            for s in r.get("statuses", [])
        )
    ]
    total_portfolios_txt = page.evaluate(
        """() => (document.body?.innerText || '').match(/Total:\\s*(\\d+)/i)?.[1] || ''"""
    )
    total_hint = f" (of {total_portfolios_txt} total)" if total_portfolios_txt else ""
    print(f"[portfolio] Scanned {len(rows)} budgeted portfolios{total_hint}; OOB/not-delivering={len(oob_rows)}")

    oob_names = [str(r["name"]) for r in oob_rows]
    for loop_idx, target_name in enumerate(oob_names):
        fresh_rows = rows if loop_idx == 0 else _scan_budgeted_portfolios(page)
        matched_row = next((x for x in fresh_rows if x.get("name") == target_name), None)
        if not matched_row:
            print(f"Portfolio '{target_name}' no longer present after table refresh; skipping.")
            continue

        raw_val = re.sub(r"[^0-9.]", "", str(matched_row.get("value") or ""))
        try:
            old_amt = float(raw_val)
        except ValueError:
            print(f"Skipping '{target_name}' with unparseable budget '{matched_row.get('value')}'")
            continue

        new_amt = int(round(old_amt + portfolio_inc))
        inp_id = str(matched_row.get("inputId") or "")
        row_idx = str(matched_row.get("rowIndex") or loop_idx)
        _scroll_grid_until_input(page, inp_id, row_idx)
        cell_loc = (
            page.locator(f'[id="{inp_id}"]')
            if inp_id
            else page.locator(f'[role="row"][row-index="{row_idx}"] input[aria-label="enter amount in ₹"]').first
        )
        cell_loc.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        cell_loc.click()
        page.wait_for_timeout(600)

        edit_id = inp_id.replace("currency_renderer_input", "currency-renderer-editable-input") if inp_id else ""
        edit_loc = (
            page.locator(f'[id="{edit_id}"]')
            if edit_id and edit_id != inp_id
            else page.locator('input[aria-label="enter amount in ₹"]:not([readonly])').first
        )
        try:
            edit_loc.wait_for(state="visible", timeout=4000)
        except PlaywrightTimeoutError:
            cell_loc.click(force=True)
            edit_loc = page.locator('input[aria-label="enter amount in ₹"]:not([readonly])').first
            edit_loc.wait_for(state="visible", timeout=8000)

        edit_loc.fill("")
        edit_loc.fill(str(new_amt))
        page.wait_for_timeout(300)

        if dry_run:
            shot = ROOT_DIR / "Data_and_CSVs" / "dry_run_portfolio.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot))
            cancel_btn = page.get_by_role("button", name=re.compile(r"^Cancel$", re.I)).first
            if cancel_btn.count() > 0:
                cancel_btn.click()
            try:
                edit_loc.wait_for(state="hidden", timeout=5000)
            except Exception:
                page.keyboard.press("Escape")
                page.wait_for_timeout(400)
            print(f"DRY RUN [portfolio]: '{target_name}' ₹{int(old_amt)} -> ₹{new_amt}")
            updated_names.append(f"{target_name} (₹{int(old_amt)}→₹{new_amt})")
            continue

        save_btn = page.get_by_role("button", name=re.compile(r"^Save$", re.I)).first
        save_btn.wait_for(state="visible", timeout=8000)
        save_btn.click()
        save_btn.wait_for(state="hidden", timeout=15000)
        page.wait_for_timeout(1500)
        print(f"SUCCESS [portfolio]: '{target_name}' ₹{int(old_amt)} -> ₹{new_amt}")
        updated_names.append(f"{target_name} (₹{int(old_amt)}→₹{new_amt})")

    ist_hhmm = now_ist().strftime("%I:%M %p IST").lstrip("0")
    if not oob_rows:
        msg = f"Checked {len(rows)} budgeted portfolios{total_hint} at {ist_hhmm} — 0 out of budget / not delivering."
        if not dry_run or record_log:
            log_to_supabase(
                mode="portfolio",
                rule_label=rule_label,
                budget_action="Checked Portfolios (0 OOB)",
                campaigns_count=0,
                status="dry_run" if dry_run else "no_action",
                message=msg,
                dry_run=dry_run,
            )
    else:
        joined = ", ".join(updated_names[:6])
        msg = f"Boosted {len(updated_names)} out-of-budget portfolio(s) by +₹{int(portfolio_inc)} at {ist_hhmm}: {joined}"
        if not dry_run or record_log:
            log_to_supabase(
                mode="portfolio",
                rule_label=rule_label,
                budget_action=f"+₹{int(portfolio_inc)} OOB Portfolios",
                campaigns_count=len(updated_names),
                status="dry_run" if dry_run else "success",
                message=msg,
                dry_run=dry_run,
            )
    return len(updated_names)


def _recent_boost_cooldown_minutes(cooldown_min: int = 25) -> int | None:
    """Return elapsed minutes if a live non-dry-run boost succeeded within cooldown_min, else None."""
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    try:
        from supabase import create_client

        client = create_client(url, key)
        res = (
            client.table("ads_budget_logs")
            .select("id,run_at,campaigns_count")
            .eq("mode", "boost")
            .eq("status", "success")
            .eq("dry_run", False)
            .gt("campaigns_count", 0)
            .order("id", desc=True)
            .limit(1)
            .execute()
        )
        if not res.data:
            return None
        run_at = res.data[0].get("run_at")
        if not run_at:
            return None
        dt_prev = datetime.fromisoformat(str(run_at).replace("Z", "+00:00"))
        age_min = (datetime.now(timezone.utc) - dt_prev).total_seconds() / 60.0
        if 0 <= age_min < cooldown_min:
            return int(age_min)
        return None
    except Exception:
        return None


def _last_reset_campaign_count() -> int | None:
    """Return the median successful non-dry-run reset campaigns_count from the last 3 runs (7d)."""
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    try:
        from supabase import create_client

        client = create_client(url, key)
        cutoff = (now_ist() - timedelta(days=7)).strftime("%Y-%m-%d")
        res = (
            client.table("ads_budget_logs")
            .select("campaigns_count")
            .eq("mode", "reset")
            .eq("status", "success")
            .eq("dry_run", False)
            .gte("run_date_ist", cutoff)
            .order("run_at", desc=True)
            .limit(3)
            .execute()
        )
        counts = sorted(
            int(r["campaigns_count"])
            for r in (res.data or [])
            if r.get("campaigns_count")
        )
        if counts:
            return counts[len(counts) // 2]
        return None
    except Exception:
        return None


def _has_reset_run_today_ist() -> bool:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return False
    try:
        from supabase import create_client

        client = create_client(url, key)
        today_str = now_ist().strftime("%Y-%m-%d")
        res = (
            client.table("ads_budget_logs")
            .select("id")
            .eq("run_date_ist", today_str)
            .eq("mode", "reset")
            .eq("status", "success")
            .eq("dry_run", False)
            .limit(1)
            .execute()
        )
        return bool(res.data)
    except Exception:
        return False


def run(
    requested_mode: str,
    boost_pct_override: float | None,
    reset_amount: float,
    portfolio_inc: float,
    with_portfolio_if_due: bool,
    force_reset: bool,
    dry_run: bool,
    record_log: bool,
    headless: bool,
    session_file: Path,
) -> None:
    load_office_env(ROOT_DIR / ".env")
    ads_cfg = load_ads_bot_config()
    if reset_amount == 100.0 and ads_cfg.get("reset_budget"):
        reset_amount = float(ads_cfg["reset_budget"])
    if portfolio_inc == 300.0 and ads_cfg.get("portfolio_inc"):
        portfolio_inc = float(ads_cfg["portfolio_inc"])
    cooldown_min = int(ads_cfg["cooldown_min"]) if ads_cfg.get("cooldown_min") is not None else 25
    p_hrs = float(ads_cfg.get("portfolio_interval_hrs") or 2.0)
    p_tag = f"{int(p_hrs)}H" if p_hrs.is_integer() else f"{p_hrs}H"
    portfolio_interval_min = max(30, int(round(p_hrs * 60)) - 5)
    mode, boost_pct, rule_label = resolve_effective_mode_and_pct(
        requested_mode, boost_pct_override, portfolio_inc=portfolio_inc, force_reset=force_reset, cfg=ads_cfg
    )
    if mode == "reset" and not force_reset and _has_reset_run_today_ist():
        print("Midnight Reset already completed today IST; switching to boost mode instead.")
        mode, boost_pct, rule_label = resolve_effective_mode_and_pct(
            "boost", boost_pct_override, portfolio_inc=portfolio_inc, cfg=ads_cfg
        )

    if mode == "boost" and not dry_run and boost_pct_override is None and cooldown_min > 0:
        cool_age = _recent_boost_cooldown_minutes(cooldown_min)
        if cool_age is not None:
            msg = f"Skipped +{int(boost_pct)}% boost — last boost succeeded {cool_age}m ago ({cooldown_min}m Amazon OOB settle cooldown)."
            print(f"[COOLDOWN] {msg}")
            if record_log:
                log_to_supabase(
                    mode="boost",
                    rule_label=rule_label,
                    budget_action=f"Boost Cooldown ({cooldown_min}m)",
                    campaigns_count=0,
                    status="no_action",
                    message=msg,
                    dry_run=False,
                )
            if not (with_portfolio_if_due and _is_portfolio_check_due(portfolio_interval_min)):
                jr_cool = start_run("ads", channel="Amazon Ads", initial_step="boost cooldown skipped", progress={"cooldown_age_min": cool_age})
                finish_run(jr_cool, status="ok", current_step="boost cooldown skipped")
                return
            mode = "portfolio"
            rule_label = f"{p_tag} Portfolio Check (+₹{int(portfolio_inc)})"

    print(f"[{now_ist_str()}] Amazon Ads Bot | mode={mode} | rule='{rule_label}' | dry_run={dry_run}")

    strategy_info: dict[str, Any] = {"base_mode": "normal", "effective_mode": "normal", "lookback_days": 10}
    strat_cfg: dict[str, Any] = {}
    eff_strat = "normal"
    base_boost_pct = float(boost_pct)
    if mode == "boost":
        try:
            strat_cfg = load_ads_strategy_config(_get_client())
            eff_strat = effective_strategy_mode(
                strat_cfg["mode"],
                dayparting_enabled=strat_cfg["dayparting_enabled"],
                peak_start_hour=strat_cfg["peak_start_hour"],
                peak_end_hour=strat_cfg["peak_end_hour"],
            )
            strategy_info = {
                "base_mode": strat_cfg["mode"],
                "effective_mode": eff_strat,
                "lookback_days": strat_cfg["lookback_days"],
                "acos_stop_pct": strat_cfg["acos_stop_pct"],
                "acos_boost_pct": strat_cfg["acos_boost_pct"],
                "dayparting_enabled": strat_cfg["dayparting_enabled"],
            }
            if eff_strat != "normal":
                print(
                    f"[STRATEGY] mode={eff_strat} (base={strat_cfg['mode']}, "
                    f"lookback={strat_cfg['lookback_days']}d, "
                    f"stop>{strat_cfg['acos_stop_pct']}%, boost<{strat_cfg['acos_boost_pct']}%)"
                )
                if eff_strat == "aggressive":
                    rule_label = f"{rule_label} [Aggressive {strat_cfg['lookback_days']}d]"
                elif eff_strat == "conservative":
                    rule_label = f"{rule_label} [Conservative {strat_cfg['lookback_days']}d]"
                elif eff_strat == "hybrid":
                    rule_label = f"{rule_label} [Hybrid {strat_cfg['lookback_days']}d]"
        except Exception as strat_exc:
            print(f"[STRATEGY] Warning: failed to load strategy config ({strat_exc}); continuing normal.")

    jr = start_run(
        "ads",
        channel="Amazon Ads",
        initial_step="queued",
        progress={"mode": mode, "rule": rule_label, "dry_run": dry_run, "strategy": strategy_info},
    )
    total_updated = 0
    logged_in_ok = False
    action_desc = (
        f"+₹{int(portfolio_inc)} OOB Portfolios"
        if mode == "portfolio"
        else f"Increase budget by {int(boost_pct)}%"
        if mode == "boost"
        else f"Set budget to ₹{int(reset_amount)}"
    )

    try:
        with sync_playwright() as p:
            browser, context, source, profile_dir = open_portal_context(
                p,
                profile_name="amazon_ads_sc",
                cloud_object_name=OBJECT_NAME,
                env_keys=("AMAZON_ADS_SESSION_JSON", "AMAZON_SESSION_JSON"),
                local_fallbacks=[session_file, DEFAULT_SESSION_FILE, DEFAULT_ADS_SESSION_FILE, DEFAULT_FULL_SESSION_FILE],
                tmp_out=SCRAPER_DIR / "_tmp_ads_session.json",
                domain_filter="amazon.",
                headless=headless,
                viewport={"width": 1440, "height": 900},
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
            print(f"Loaded Amazon session from {source}")
            page = context.pages[0] if context.pages else context.new_page()
            try:
                if mode == "portfolio":
                    step(jr, "checking portfolios")
                    p_cnt = _run_portfolio_check_on_page(
                        page,
                        portfolio_inc=portfolio_inc,
                        dry_run=dry_run,
                        record_log=record_log,
                    )
                    logged_in_ok = True
                    finish_run(jr, status="ok", current_step="checked portfolios", progress={"campaigns": p_cnt})
                    return

                page.goto(DEFAULT_URL, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=25000)
                except PlaywrightTimeoutError:
                    pass

                if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
                    relogin_ok, _ = try_auto_relogin(page, "amazon")
                    if relogin_ok:
                        page.goto(DEFAULT_URL, wait_until="domcontentloaded", timeout=60000)
                        try:
                            page.wait_for_load_state("networkidle", timeout=25000)
                        except PlaywrightTimeoutError:
                            pass
                        page.wait_for_timeout(1500)
                if _is_signin_url(page.url) or page.locator("input[type='password']").count() > 0:
                    raise RuntimeError(
                        "Amazon Ads session expired (redirected to Sign In). Use Portal Re-Login -> Amazon Ads / Seller Central."
                    )

                ensure_target_account(page, TARGET_ACCOUNT)
                logged_in_ok = True
                step(jr, "opened Amazon Ads")
                apply_active_enabled_filter(page)
                set_out_of_budget_filter(page, enable=(mode == "boost"))
                page.wait_for_timeout(1500)

                ensure_300_results_per_page(page)
                billing_hits = _has_billing_alert(page)
                if billing_hits:
                    ams_msg = f"AMS out of balance — Payment failure detected on Amazon Ads ({billing_hits[0][:120]})"
                    print(f"[BILLING_ALERT] {ams_msg}")
                    if not dry_run or record_log:
                        log_to_supabase(
                            mode=mode,
                            rule_label=rule_label,
                            budget_action="AMS out of balance",
                            campaigns_count=0,
                            status="AMS out of balance",
                            message=ams_msg[:400],
                            dry_run=dry_run,
                        )
                    record_attention(
                        "ads_payment_failure",
                        channel="amazon_ads",
                        summary="AMS out of balance — Payment failure detected on Amazon Ads",
                        details={"hits": billing_hits},
                        run_id=jr.run_id if jr else None,
                    )
                    ntfy_marker = LOCKS_DIR / "ams_payment_ntfy.json"
                    should_notify = True
                    if ntfy_marker.exists():
                        try:
                            prev_n = json.loads(ntfy_marker.read_text(encoding="utf-8"))
                            if time.time() - float(prev_n.get("ts") or 0) < 6 * 3600:
                                should_notify = False
                        except Exception:
                            pass
                    if should_notify:
                        try:
                            from notify_ntfy import send_ntfy_card

                            send_ntfy_card(
                                title="AMS Out of Balance",
                                subtitle="Amazon Ads Payment Failure",
                                status="error",
                                metrics=[("Account", "eHomeKart AMS"), ("Status", "Out of Balance")],
                                rows=[("Action Required", "Amazon Ads", "Top up wallet / fix payment method")],
                                footer="Logged to Needs Attention (6h ntfy cooldown)",
                                click_url="https://ehomekart-sales-pulse.vercel.app/",
                                priority="high",
                            )
                            ntfy_marker.parent.mkdir(parents=True, exist_ok=True)
                            ntfy_marker.write_text(json.dumps({"ts": time.time()}), encoding="utf-8")
                        except Exception:
                            pass
                    finish_run(
                        jr,
                        status="error",
                        current_step="AMS out of balance",
                        error_summary="AMS out of balance — Payment failure detected on Amazon Ads",
                    )
                    sys.exit(1)

                reset_drop_note = ""
                if mode == "reset":
                    chips = _get_active_filter_chip_labels(page)
                    print(f"[reset] Active filter chips: {chips}")
                    total = _wait_for_stable_total(page, max_wait_sec=15)
                    prev_reset = _last_reset_campaign_count()
                    if prev_reset and total < prev_reset - 5:
                        print(
                            f"[RESET_DROP_WARN] Visible count {total} < prior reset max {prev_reset} "
                            f"(chips={chips}); reloading once to verify..."
                        )
                        try:
                            page.reload(wait_until="domcontentloaded", timeout=35000)
                            page.wait_for_timeout(2000)
                            ensure_target_account(page, TARGET_ACCOUNT)
                            apply_active_enabled_filter(page)
                            set_out_of_budget_filter(page, enable=False)
                            page.wait_for_timeout(1500)
                            ensure_300_results_per_page(page)
                            chips = _get_active_filter_chip_labels(page)
                            total = _wait_for_stable_total(page, max_wait_sec=15)
                            print(f"[reset] After reload: total={total}, chips={chips}")
                        except Exception as rel_exc:
                            print(f"[RESET_DROP_WARN] Reload retry failed ({rel_exc})")
                        if total < prev_reset - 5:
                            reset_drop_note = f" [WARN: {total} vs prior {prev_reset}; chips={chips}]"
                            record_attention(
                                "ads_reset_drop",
                                channel="amazon_ads",
                                summary=f"Midnight reset saw {total} enabled campaigns vs prior max {prev_reset}.",
                                details={"total": total, "prev_max": prev_reset, "chips": chips},
                                run_id=jr.run_id if jr else None,
                            )
                else:
                    total = count_visible_rows(page)
                print(f"[{mode}] Matching campaigns visible: {total}")
                step(jr, "scanned campaigns", {"campaigns": total})

                if total == 0:
                    msg = "0 out-of-budget campaigns; no adjustment needed."
                    print(f"[{mode}] {msg}")
                    if not dry_run or record_log:
                        log_to_supabase(
                            mode=mode,
                            rule_label=rule_label,
                            budget_action="Checked (0 Out of Budget)",
                            campaigns_count=0,
                            status="dry_run" if dry_run else "no_action",
                            message=msg,
                            dry_run=dry_run,
                        )
                    if with_portfolio_if_due and _is_portfolio_check_due(portfolio_interval_min):
                        mode = "portfolio"
                        rule_label = f"{p_tag} Portfolio Check (+₹{int(portfolio_inc)})"
                        action_desc = f"Increase out-of-budget portfolios by ₹{int(portfolio_inc)}"
                        step(jr, "checking portfolios")
                        total_updated = _run_portfolio_check_on_page(
                            page,
                            portfolio_inc=portfolio_inc,
                            dry_run=dry_run,
                            record_log=record_log,
                            portfolio_interval_hrs=p_hrs,
                        )
                    finish_run(jr, status="ok", current_step="finished", progress={"campaigns": total_updated})
                    return

                page_num = 1
                strategy_note = ""
                if mode == "boost" and eff_strat != "normal" and strat_cfg:
                    range_label = set_ads_date_range(page, int(strat_cfg.get("lookback_days", 10)))
                    strategy_info["date_range"] = range_label
                    strat_updated, strat_summary = _apply_strategy_boost_batches(
                        page,
                        eff_strat=eff_strat,
                        base_boost_pct=base_boost_pct,
                        strat_cfg=strat_cfg,
                        dry_run=dry_run,
                    )
                    if strat_summary is not None:
                        total_updated = strat_updated
                        strategy_info.update(strat_summary)
                        mult_lbl = max(1.0, min(5.0, float(strat_cfg.get("boost_multiplier", 2.0))))
                        strategy_note = (
                            f" [stop={strat_summary['stop_count']}, "
                            f"{mult_lbl:g}x={strat_summary['boost_2x_count']}, "
                            f"normal={strat_summary['normal_count']}, "
                            f"range={range_label}]"
                        )
                        action_desc = f"Strategy {eff_strat}: {strat_summary['boost_2x_count']}x{mult_lbl:g}x, {strat_summary['normal_count']}x1x, {strat_summary['stop_count']} stopped"
                    else:
                        print("[STRATEGY] ACOS column unavailable; falling back to bulk boost.")
                        if eff_strat == "aggressive":
                            mult_fb = max(1.0, min(5.0, float(strat_cfg.get("boost_multiplier", 2.0))))
                            boost_pct = min(100.0, round(float(base_boost_pct) * mult_fb, 2))
                        while True:
                            selected = select_all_and_open_budget_panel(page)
                            if selected == 0:
                                break
                            action_desc = apply_bulk_budget_change(page, mode, boost_pct, reset_amount, dry_run)
                            total_updated += selected
                            if dry_run:
                                break
                            next_btn = page.get_by_role("button", name=re.compile(r"Navigate to next page", re.I)).first
                            if next_btn.count() > 0 and not next_btn.is_disabled():
                                next_btn.click()
                                page.wait_for_timeout(2000)
                                page_num += 1
                            else:
                                break
                else:
                    while True:
                        selected = select_all_and_open_budget_panel(page)
                        if selected == 0:
                            break
                        action_desc = apply_bulk_budget_change(page, mode, boost_pct, reset_amount, dry_run)
                        total_updated += selected
                        if dry_run:
                            break
                        next_btn = page.get_by_role("button", name=re.compile(r"Navigate to next page", re.I)).first
                        if next_btn.count() > 0 and not next_btn.is_disabled():
                            next_btn.click()
                            page.wait_for_timeout(2000)
                            page_num += 1
                        else:
                            break

                ist_hhmm = now_ist().strftime("%I:%M %p IST").lstrip("0")
                msg = (
                    f"Midnight reset done at {ist_hhmm} — set {total_updated} enabled campaigns to ₹{int(reset_amount)}.{reset_drop_note}"
                    if mode == "reset"
                    else f"{rule_label} applied at {ist_hhmm} — updated {total_updated} out-of-budget campaigns (+{int(boost_pct)}% base).{strategy_note}"
                )
                step(jr, "applied budget changes", {"campaigns": total_updated, "strategy": strategy_info})
                if not dry_run or record_log:
                    log_to_supabase(
                        mode=mode,
                        rule_label=rule_label,
                        budget_action=action_desc,
                        campaigns_count=total_updated,
                        status="dry_run" if dry_run else "success",
                        message=msg,
                        dry_run=dry_run,
                    )
                if with_portfolio_if_due and _is_portfolio_check_due(portfolio_interval_min):
                    mode = "portfolio"
                    rule_label = f"{p_tag} Portfolio Check (+₹{int(portfolio_inc)})"
                    action_desc = f"Increase out-of-budget portfolios by ₹{int(portfolio_inc)}"
                    step(jr, "checking portfolios")
                    _run_portfolio_check_on_page(
                        page,
                        portfolio_inc=portfolio_inc,
                        dry_run=dry_run,
                        record_log=record_log,
                        portfolio_interval_hrs=p_hrs,
                    )
                finish_run(jr, status="ok", current_step="finished", progress={"campaigns": total_updated})
            finally:
                close_portal_context(
                    browser,
                    context,
                    cloud_object_name=OBJECT_NAME,
                    domain_filter="amazon.",
                    profile_dir=profile_dir,
                    persist_cloud=logged_in_ok,
                )
    except Exception as exc:
        if not dry_run or record_log:
            log_to_supabase(
                mode=mode,
                rule_label=rule_label,
                budget_action=action_desc,
                campaigns_count=total_updated,
                status="error",
                message=str(exc)[:400],
                dry_run=dry_run,
            )
        finish_run(jr, status="error", current_step="failed", error_summary=str(exc)[:400])
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Automate Amazon Ads budgets & log to Supabase.")
    parser.add_argument(
        "--mode",
        choices=["auto", "boost", "reset", "portfolio"],
        default="auto",
        help="auto, boost, reset (₹100 at 12:01 AM), or portfolio (+₹300 OOB check)",
    )
    parser.add_argument("--boost-pct", type=float, default=None, help="Override boost pct (default: 10 < 2PM, 6 >= 2PM)")
    parser.add_argument("--reset-amount", type=float, default=100.0, help="Midnight reset budget INR (default 100)")
    parser.add_argument("--portfolio-inc", type=float, default=300.0, help="Portfolio OOB budget increase INR (default 300)")
    parser.add_argument(
        "--with-portfolio-if-due",
        action="store_true",
        help="Also run 2-hourly Portfolio OOB +₹300 check if >=115m since last run",
    )
    parser.add_argument(
        "--force-reset",
        action="store_true",
        help="Allow --mode reset outside 12:00–12:45 AM IST (manual override only)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Fill form without clicking Save changes")
    parser.add_argument("--record-log", action="store_true", help="Write even dry-run entries to ads_budget_logs")
    parser.add_argument("--headed", action="store_true", help="Show Chromium window")
    parser.add_argument("--session-file", type=Path, default=DEFAULT_SESSION_FILE, help="Path to storage_state JSON")
    args = parser.parse_args()

    run(
        requested_mode=args.mode,
        boost_pct_override=args.boost_pct,
        reset_amount=args.reset_amount,
        portfolio_inc=args.portfolio_inc,
        with_portfolio_if_due=args.with_portfolio_if_due,
        force_reset=args.force_reset,
        dry_run=args.dry_run,
        record_log=args.record_log,
        headless=not args.headed,
        session_file=args.session_file,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

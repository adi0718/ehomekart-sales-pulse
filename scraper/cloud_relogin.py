"""
cloud_relogin.py - Interactive remote-screen login for phone browsers (Amazon or OMSGuru).

Runs headed Chromium inside Xvfb + noVNC + cloudflared tunnel, posts the
temporary password-protected mobile URL to Supabase `ads_budget_logs` (`status='waiting_login'`),
waits for the user to sign in from their phone browser, saves slimmed cookies
to Supabase private `bot-sessions` bucket, and scrubs the temporary URL.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from amazon_session_store import (
    AMAZON_DF_OBJECT_NAME,
    FIRSTCRY_OBJECT_NAME,
    FLIPKART_OBJECT_NAME,
    OBJECT_NAME,
    OMS_OBJECT_NAME,
    SELLERFLEX_OBJECT_NAME,
    save_cloud_session,
)

IST = timezone(timedelta(hours=5, minutes=30))
ADS_URL = "https://advertising.amazon.in/campaign-manager/all-campaigns?entityId=ENTITY24TMYB3OTLG91"
SC_URL = "https://sellercentral.amazon.in/orders-v3/fba/pending?sort=order_date_desc&page=1"
OMSGURU_URL = "https://client.omsguru.com/orders"
SELLERFLEX_URL = "https://sellerflex.amazon.in/pick"
AMAZON_DF_URL = "https://www.vendorcentral.in/hz/vendor/members/df/orders"
FIRSTCRY_URL = "https://in-vcom.brainbees.com/#/"
FLIPKART_URL = "https://seller.flipkart.com/index.html#dashboard/active-orders"
ROOT_DIR = Path(__file__).resolve().parent.parent

SERVICE_META = {
    "amazon": ("ehomekart AMS", "Phone Amazon Login", "Amazon"),
    "omsguru": ("OMSGuru", "Phone OMSGuru Login", "OMSGuru"),
    "sellerflex": ("Seller Flex QNMP", "Phone Seller Flex Login", "Seller Flex"),
    "amazon_df": ("Amazon DF", "Phone Amazon DF Login", "Amazon DF"),
    "firstcry": ("FirstCry Vendor", "Phone FirstCry Login", "FirstCry"),
    "flipkart": ("Flipkart Seller", "Phone Flipkart Login", "Flipkart"),
}


def _supabase_client():
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.")
    from supabase import create_client

    return create_client(url, key)


def _write_relogin_link_state(client, service: str, payload_dict: dict) -> None:
    import json

    obj_name = f"relogin_active_{service}.json"
    raw = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
    try:
        buckets = [b.name for b in client.storage.list_buckets()]
        if "bot-sessions" not in buckets:
            client.storage.create_bucket("bot-sessions", options={"public": False})
        client.storage.from_("bot-sessions").upload(
            obj_name,
            raw,
            {"content-type": "application/json", "upsert": "true"},
        )
    except Exception as exc:
        print(f"Note: could not update {obj_name}: {exc}")


def _clear_relogin_link_state(client, service: str) -> None:
    _write_relogin_link_state(
        client,
        service,
        {
            "active": False,
            "service": service,
            "cleared_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _insert_waiting_log(client, service: str) -> int | None:
    dt = datetime.now(IST)
    account_name, label, target_name = SERVICE_META.get(service, SERVICE_META["amazon"])
    res = (
        client.table("ads_budget_logs")
        .insert(
            {
                "run_at": dt.astimezone(timezone.utc).isoformat(),
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": account_name,
                "mode": "relogin",
                "rule_label": label,
                "budget_action": "Waiting for owner cloud login",
                "campaigns_count": 0,
                "status": "waiting_login",
                "message": f"Cloud {target_name} login browser active (owner-only link).",
                "dry_run": False,
            }
        )
        .execute()
    )
    rows = res.data or []
    return int(rows[0]["id"]) if rows and "id" in rows[0] else None


def _finalize_log(
    client,
    row_id: int | None,
    service: str,
    status: str,
    budget_action: str,
    message: str,
) -> None:
    payload = {
        "status": status,
        "budget_action": budget_action,
        "message": message,
        "run_at": datetime.now(timezone.utc).isoformat(),
    }
    if row_id is not None:
        client.table("ads_budget_logs").update(payload).eq("id", row_id).execute()
    else:
        dt = datetime.now(IST)
        account_name, label, _ = SERVICE_META.get(service, SERVICE_META["amazon"])
        client.table("ads_budget_logs").insert(
            {
                **payload,
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": account_name,
                "mode": "relogin",
                "rule_label": label,
                "campaigns_count": 0,
                "dry_run": False,
            }
        ).execute()


def _is_signin_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "signin", "login"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--service",
        choices=["amazon", "omsguru", "sellerflex", "amazon_df", "firstcry", "flipkart"],
        default="amazon",
    )
    args = parser.parse_args()
    service = args.service

    load_dotenv(ROOT_DIR / ".env")
    tunnel_url = os.getenv("RELOGIN_TUNNEL_URL", "").strip().rstrip("/")
    vnc_pass = os.getenv("RELOGIN_VNC_PASSWORD", "").strip()
    try:
        timeout_sec = max(30, min(600, int(str(os.getenv("RELOGIN_TIMEOUT_SEC", "240")).strip() or "240")))
    except ValueError:
        timeout_sec = 240

    if not tunnel_url:
        raise RuntimeError("RELOGIN_TUNNEL_URL is empty; cloudflared tunnel did not start.")
    if not vnc_pass:
        raise RuntimeError("RELOGIN_VNC_PASSWORD is empty; refusing to expose an unauthenticated VNC link.")

    vnc_url = f"{tunnel_url}/mobile.html?password={vnc_pass}"
    client = _supabase_client()
    now_utc = datetime.now(timezone.utc)
    _write_relogin_link_state(
        client,
        service,
        {
            "active": True,
            "service": service,
            "vnc_url": vnc_url,
            "vnc_pass": vnc_pass or "",
            "created_at": now_utc.isoformat(),
            "expires_at": (now_utc + timedelta(seconds=min(int(timeout_sec or 600), 600))).isoformat(),
            "consumed": False,
        },
    )
    row_id = _insert_waiting_log(client, service)
    print(f"Posted {service} owner-only relogin state + safe status row id={row_id}")

    if service == "omsguru":
        start_url, obj_name, dom_filter = OMSGURU_URL, OMS_OBJECT_NAME, "omsguru"
    elif service == "sellerflex":
        start_url, obj_name, dom_filter = SELLERFLEX_URL, SELLERFLEX_OBJECT_NAME, "amazon."
    elif service == "amazon_df":
        start_url, obj_name, dom_filter = AMAZON_DF_URL, AMAZON_DF_OBJECT_NAME, ""
    elif service == "firstcry":
        start_url, obj_name, dom_filter = FIRSTCRY_URL, FIRSTCRY_OBJECT_NAME, "brainbees"
    elif service == "flipkart":
        start_url, obj_name, dom_filter = FLIPKART_URL, FLIPKART_OBJECT_NAME, "flipkart"
    else:
        start_url, obj_name, dom_filter = ADS_URL, OBJECT_NAME, "amazon."

    try:
        with sync_playwright() as p:
            launch_kwargs: dict = {
                "headless": False,
                "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            }
            for chrome_bin in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
                if Path(chrome_bin).exists():
                    launch_kwargs["executable_path"] = chrome_bin
                    break
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                viewport={"width": 1000, "height": 740},
                locale="en-IN",
                timezone_id="Asia/Kolkata",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            page.goto(start_url, wait_until="domcontentloaded", timeout=60000)

            deadline = time.time() + timeout_sec
            while time.time() < deadline:
                cur = (page.url or "").lower()
                if service == "omsguru":
                    if (
                        "client.omsguru.com" in cur
                        and not _is_signin_url(cur)
                        and page.locator("input[type='password']").count() == 0
                    ):
                        page.wait_for_timeout(1500)
                        break
                elif service == "sellerflex":
                    if (
                        "sellerflex.amazon.in" in cur
                        and not _is_signin_url(cur)
                        and page.locator("input[type='password']").count() == 0
                    ):
                        has_pick_ui = (
                            page.locator("text=Pick").count() > 0
                            or page.locator("text=Activate pick list").count() > 0
                            or page.locator("text=Active pick lists").count() > 0
                        )
                        if has_pick_ui:
                            page.wait_for_timeout(2000)
                            break
                elif service == "amazon_df":
                    if (
                        ("vendorcentral.in" in cur or "sellercentral.amazon.in" in cur or "vendorcentral.amazon.in" in cur)
                        and not _is_signin_url(cur)
                        and page.locator("input[type='password']").count() == 0
                    ):
                        page.wait_for_timeout(2000)
                        break
                elif service == "firstcry":
                    if (
                        ("brainbees.com" in cur or "firstcry.com" in cur)
                        and not _is_signin_url(cur)
                        and "login" not in cur
                        and page.locator("input[type='password']").count() == 0
                    ):
                        page.wait_for_timeout(2000)
                        break
                elif service == "flipkart":
                    if (
                        "seller.flipkart.com" in cur
                        and not _is_signin_url(cur)
                        and "login" not in cur
                        and page.locator("input[type='password']").count() == 0
                    ):
                        page.wait_for_timeout(2000)
                        break
                else:
                    if "advertising.amazon.in/campaign-manager" in cur and not _is_signin_url(cur):
                        if page.locator('button:has-text("Filter by")').count() > 0:
                            break
                page.wait_for_timeout(1500)
            else:
                _finalize_log(
                    client,
                    row_id,
                    service,
                    "error",
                    "Phone Login Timed Out",
                    f"4-minute window expired before {service} login completed. Tap Phone Re-Login to retry.",
                )
                browser.close()
                sys.exit(1)

            if service == "amazon":
                try:
                    page.goto(SC_URL, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2500)
                except Exception as exc:
                    print(f"Note: Seller Central warm visit skipped ({exc})")

            saved_bytes = save_cloud_session(
                obj_name,
                context.storage_state(),
                domain_filter=dom_filter,
                source="manual_relogin",
            )
            browser.close()

            if not saved_bytes:
                raise RuntimeError(f"Captured {service} cookies could not be uploaded to Supabase.")

            if service == "omsguru":
                done_label = "OMSGuru Cloud Re-Login"
                done_msg = f"OMSGuru session saved ({saved_bytes} bytes). Triggering order sync now!"
            elif service == "sellerflex":
                done_label = "Seller Flex Cloud Re-Login"
                done_msg = f"Seller Flex (QNMP) session saved ({saved_bytes} bytes). Running picklist inspect now!"
            else:
                done_label = "Amazon Cloud Re-Login"
                done_msg = f"Amazon Ads & Seller Central session saved ({saved_bytes} bytes). Auto-sync & Ads Bot restored!"
            _finalize_log(client, row_id, service, "success", done_label, done_msg)
            print(f"SUCCESS: Uploaded refreshed {service} session ({saved_bytes} bytes) to Supabase.")
    except Exception as exc:
        _finalize_log(client, row_id, service, "error", "Phone Login Failed", str(exc)[:350])
        raise
    finally:
        _clear_relogin_link_state(client, service)


if __name__ == "__main__":
    main()

"""
cloud_relogin.py - Interactive remote-screen Amazon login for phone browsers.

Runs on a headed Chromium inside Xvfb + noVNC + cloudflared tunnel, posts the
temporary password-protected tunnel URL to Supabase `ads_budget_logs` (`status='waiting_login'`),
waits for the user to log in + complete 2FA from their phone browser, captures
both Amazon Ads + Seller Central HttpOnly cookies, saves `amazon_session_slim.json`
to Supabase private `bot-sessions` bucket, and scrubs the temporary URL.
"""

from __future__ import annotations

import os
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from amazon_session_store import save_amazon_session_to_supabase

IST = timezone(timedelta(hours=5, minutes=30))
ADS_URL = "https://advertising.amazon.in/campaign-manager/all-campaigns?entityId=ENTITY24TMYB3OTLG91"
SC_URL = "https://sellercentral.amazon.in/orders-v3/fba/pending?sort=order_date_desc&page=1"
ROOT_DIR = Path(__file__).resolve().parent.parent


def _supabase_client():
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.")
    from supabase import create_client

    return create_client(url, key)


def _insert_waiting_log(client, vnc_url: str, vnc_pass: str) -> int | None:
    dt = datetime.now(IST)
    res = (
        client.table("ads_budget_logs")
        .insert(
            {
                "run_at": dt.astimezone(timezone.utc).isoformat(),
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": "ehomekart AMS",
                "mode": "relogin",
                "rule_label": "Phone Cloud Login",
                "budget_action": vnc_url,
                "campaigns_count": 0,
                "status": "waiting_login",
                "message": f"Tap 'Open Amazon Login' within 4 mins & sign in (Code: {vnc_pass}).",
                "dry_run": False,
            }
        )
        .execute()
    )
    rows = res.data or []
    return int(rows[0]["id"]) if rows and "id" in rows[0] else None


def _finalize_log(client, row_id: int | None, status: str, budget_action: str, message: str) -> None:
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
        client.table("ads_budget_logs").insert(
            {
                **payload,
                "run_date_ist": dt.strftime("%Y-%m-%d"),
                "account_name": "ehomekart AMS",
                "mode": "relogin",
                "rule_label": "Phone Cloud Login",
                "campaigns_count": 0,
                "dry_run": False,
            }
        ).execute()


def _is_signin_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "signin"))


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    tunnel_url = os.getenv("RELOGIN_TUNNEL_URL", "").strip().rstrip("/")
    vnc_pass = os.getenv("RELOGIN_VNC_PASSWORD", "").strip()
    timeout_sec = int(os.getenv("RELOGIN_TIMEOUT_SEC", "240"))

    if not tunnel_url:
        raise RuntimeError("RELOGIN_TUNNEL_URL is empty; cloudflared tunnel did not start.")

    vnc_url = f"{tunnel_url}/vnc.html?autoconnect=true&resize=scale&password={vnc_pass}"
    client = _supabase_client()
    row_id = _insert_waiting_log(client, vnc_url, vnc_pass or "none")
    print(f"Posted Phone Cloud Login link to ads_budget_logs id={row_id} ({tunnel_url})")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            context = browser.new_context(
                viewport={"width": 1000, "height": 740},
                locale="en-IN",
                timezone_id="Asia/Kolkata",
            )
            page = context.new_page()
            page.goto(ADS_URL, wait_until="domcontentloaded", timeout=60000)

            deadline = time.time() + timeout_sec
            while time.time() < deadline:
                cur = (page.url or "").lower()
                if "advertising.amazon.in/campaign-manager" in cur and not _is_signin_url(cur):
                    if page.locator('button:has-text("Filter by")').count() > 0:
                        break
                page.wait_for_timeout(1500)
            else:
                _finalize_log(
                    client,
                    row_id,
                    "error",
                    "Phone Login Timed Out",
                    "4-minute window expired before login completed. Tap Phone Re-Login to start a fresh link.",
                )
                browser.close()
                sys.exit(1)

            # Warm Seller Central in the same browser context so SC + Ads cookies are unified
            try:
                page.goto(SC_URL, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
            except Exception as exc:
                print(f"Note: Seller Central warm visit skipped ({exc})")

            saved_bytes = save_amazon_session_to_supabase(context.storage_state())
            browser.close()

            if not saved_bytes:
                raise RuntimeError("Captured cookies could not be uploaded to Supabase.")

            _finalize_log(
                client,
                row_id,
                "success",
                "Phone Cloud Re-Login",
                f"Amazon Ads & Seller Central session saved ({saved_bytes} bytes). Auto-sync & Ads Bot restored!",
            )
            print(f"SUCCESS: Uploaded refreshed Amazon session ({saved_bytes} bytes) to Supabase.")
    except Exception as exc:
        _finalize_log(
            client,
            row_id,
            "error",
            "Phone Login Failed",
            str(exc)[:350],
        )
        raise


if __name__ == "__main__":
    main()

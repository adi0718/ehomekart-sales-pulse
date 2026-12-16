"""
save_amazon_session.py - One-time manual Amazon Seller Central login helper.

Launches a headed Chromium browser to Seller Central FBA/Manage Orders so you can
log in manually (including 2FA/OTP) and saves cookies + localStorage to amazon_session.json.
"""

import argparse
import json
import os
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

DEFAULT_URL = os.getenv(
    "AMAZON_SC_URL",
    "https://sellercentral.amazon.in/orders-v3/fba/all?sort=order_date_asc&page=1",
)
ADS_URL = "https://advertising.amazon.in/campaign-manager/all-campaigns?entityId=ENTITY24TMYB3OTLG91"
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "amazon_session.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Save Amazon Seller Central + Ads authenticated session.")
    parser.add_argument("--url", default=DEFAULT_URL, help="Seller Central URL")
    parser.add_argument("--out", default=str(DEFAULT_SESSION_PATH), help="Output JSON path")
    parser.add_argument("--auto-wait", action="store_true", help="Auto-detect login completion without ENTER")
    args = parser.parse_args()

    out_path = Path(args.out).resolve()
    print(f"Launching Chromium to: {args.url}")
    print("Please complete your Amazon login (tick 'Keep me signed in' + 2FA) in the browser window.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        page.goto(args.url, wait_until="domcontentloaded")

        if args.auto_wait:
            deadline = time.time() + 300
            while time.time() < deadline:
                cur = (page.url or "").lower()
                if (
                    "sellercentral.amazon.in" in cur
                    and "/ap/signin" not in cur
                    and "/ap/mfa" not in cur
                    and "/ap/cvf" not in cur
                    and "/ap/challenge" not in cur
                ):
                    break
                page.wait_for_timeout(1500)
            else:
                raise TimeoutError("Timed out waiting for Seller Central login completion.")
        else:
            input("\n>>> Press ENTER here once you see your Seller Central orders page... ")

        # Also touch Amazon Ads Campaign Manager so advertising.amazon.in cookies are stored cleanly
        try:
            page.goto(ADS_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
        except Exception as exc:
            print(f"Note: could not pre-load Ads URL ({exc}); saving current cookies anyway.")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(out_path))

        # Write slim version (< 64KB GitHub Secret limit) keeping essential Amazon cookies only
        raw = json.loads(out_path.read_text(encoding="utf-8"))
        from dotenv import load_dotenv
        from amazon_session_store import save_amazon_session_to_supabase, slim_storage_state

        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        slim = slim_storage_state(raw)
        slim_path = out_path.with_name(f"{out_path.stem}_slim.json")
        slim_path.write_text(json.dumps(slim, separators=(",", ":")), encoding="utf-8")

        print(f"Amazon session saved: {out_path} ({out_path.stat().st_size} bytes)")
        print(f"Slim session saved  : {slim_path} ({slim_path.stat().st_size} bytes)")
        try:
            cloud_bytes = save_amazon_session_to_supabase(slim)
            if cloud_bytes:
                print(f"Cloud session synced: Supabase bot-sessions/amazon_session_slim.json ({cloud_bytes} bytes)")
        except Exception as exc:
            print(f"Note: could not upload slim session to Supabase ({exc})")
        browser.close()


if __name__ == "__main__":
    main()

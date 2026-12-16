"""
save_session.py - One-time manual OMSGuru login helper for eHomeKart Sales Pulse.

Launches a headed Chromium browser so you can log in to OMSGuru manually
(including 2FA/OTP if enabled) and saves cookies + localStorage to oms_session.json.
"""

import argparse
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

DEFAULT_LOGIN_URL = os.getenv("OMSGURU_LOGIN_URL", "https://client.omsguru.com/")
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "oms_session.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Save OMSGuru authenticated browser session.")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="OMSGuru login URL")
    parser.add_argument("--out", default=str(DEFAULT_SESSION_PATH), help="Output JSON path")
    args = parser.parse_args()

    out_path = Path(args.out).resolve()
    print(f"Launching Chromium to: {args.url}")
    print("Please complete your OMSGuru login in the browser window.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        page.goto(args.url, wait_until="domcontentloaded")

        input("\n>>> Press ENTER here once you are fully logged in to OMSGuru... ")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(out_path))
        print(f"Session saved successfully to: {out_path}")
        try:
            from dotenv import load_dotenv
            from amazon_session_store import OMS_OBJECT_NAME, save_cloud_session

            load_dotenv(Path(__file__).resolve().parent.parent / ".env")
            saved_bytes = save_cloud_session(OMS_OBJECT_NAME, out_path, domain_filter="omsguru")
            if saved_bytes:
                print(f"Cloud session synced: Supabase bot-sessions/{OMS_OBJECT_NAME} ({saved_bytes} bytes)")
        except Exception as exc:
            print(f"Note: could not upload OMSGuru session to Supabase ({exc})")
        browser.close()


if __name__ == "__main__":
    main()

"""
save_amazon_session.py - One-time manual Amazon Seller Central login helper.

Launches a headed Chromium browser to Seller Central FBA/Manage Orders so you can
log in manually (including 2FA/OTP) and saves cookies + localStorage to amazon_session.json.
"""

import argparse
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

DEFAULT_URL = os.getenv(
    "AMAZON_SC_URL",
    "https://sellercentral.amazon.in/orders-v3/fba/all?sort=order_date_asc&page=1",
)
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "amazon_session.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Save Amazon Seller Central authenticated session.")
    parser.add_argument("--url", default=DEFAULT_URL, help="Seller Central URL")
    parser.add_argument("--out", default=str(DEFAULT_SESSION_PATH), help="Output JSON path")
    args = parser.parse_args()

    out_path = Path(args.out).resolve()
    print(f"Launching Chromium to: {args.url}")
    print("Please complete your Amazon Seller Central login (including 2FA) in the browser window.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        page.goto(args.url, wait_until="domcontentloaded")

        input("\n>>> Press ENTER here once you see your Seller Central orders page... ")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(out_path))
        print(f"Amazon session saved successfully to: {out_path}")
        print("You can copy the contents of this file into the GitHub Secret 'AMAZON_SESSION_JSON'.")
        browser.close()


if __name__ == "__main__":
    main()

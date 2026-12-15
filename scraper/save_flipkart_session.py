"""
save_flipkart_session.py - One-time manual Flipkart Seller Hub login helper.

Launches a headed Chromium browser to Flipkart Seller Hub Active Orders so you can
log in manually (including OTP) and saves cookies + localStorage to flipkart_session.json.
"""

import argparse
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

DEFAULT_URL = os.getenv(
    "FLIPKART_SELLER_URL",
    "https://seller.flipkart.com/index.html#dashboard/active-orders?query=%7B%22activeShipmentTile%22%3A%22upcoming%22%7D",
)
DEFAULT_SESSION_PATH = Path(__file__).resolve().parent / "flipkart_session.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Save Flipkart Seller Hub authenticated session.")
    parser.add_argument("--url", default=DEFAULT_URL, help="Flipkart Seller URL")
    parser.add_argument("--out", default=str(DEFAULT_SESSION_PATH), help="Output JSON path")
    args = parser.parse_args()

    out_path = Path(args.out).resolve()
    print(f"Launching Chromium to: {args.url}")
    print("Please complete your Flipkart Seller Hub login (including OTP) in the browser window.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        page.goto(args.url, wait_until="domcontentloaded")

        input("\n>>> Press ENTER here once you see your Flipkart Active Orders page... ")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(out_path))
        print(f"Flipkart session saved successfully to: {out_path}")
        print("You can copy the contents of this file into the GitHub Secret 'FLIPKART_SESSION_JSON'.")
        browser.close()


if __name__ == "__main__":
    main()

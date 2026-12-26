"""Unit tests for scraper/playwright_utils.py asset-blocking filter."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import playwright_utils as pu  # noqa: E402


class TestPlaywrightAssetBlocking(unittest.TestCase):
    def test_blocks_image_media_font_and_analytics_when_visuals_disabled(self) -> None:
        self.assertTrue(pu.should_block_request("image", "https://cdn.example.com/pic.png"))
        self.assertTrue(pu.should_block_request("media", "https://cdn.example.com/video.mp4"))
        self.assertTrue(pu.should_block_request("font", "https://cdn.example.com/font.woff2"))
        self.assertTrue(pu.should_block_request("other", "https://www.google-analytics.com/g/collect"))
        self.assertTrue(pu.should_block_request("ping", "https://www.googletagmanager.com/gtag/js"))

    def test_never_blocks_core_types_or_pdf_label_downloads(self) -> None:
        for rtype in ("document", "xhr", "fetch", "script", "stylesheet"):
            self.assertFalse(pu.should_block_request(rtype, "https://seller.flipkart.com/api/orders"))
        self.assertFalse(pu.should_block_request("image", "https://omsguru.com/export/label.pdf"))
        self.assertFalse(pu.should_block_request("other", "https://omsguru.com/download/invoice_123"))

    def test_allows_all_when_visuals_enabled_for_portal_audit(self) -> None:
        self.assertFalse(pu.should_block_request("image", "https://cdn.example.com/pic.png", allow_visuals=True))
        self.assertFalse(pu.should_block_request("font", "https://cdn.example.com/font.woff2", allow_visuals=True))
        self.assertFalse(pu.should_block_request("media", "https://cdn.example.com/video.mp4", allow_visuals=True))

        ctx = MagicMock()
        pu.attach_fast_asset_blocking(ctx, allow_visuals=True)
        ctx.route.assert_not_called()

        pu.attach_fast_asset_blocking(ctx, allow_visuals=False)
        ctx.route.assert_called_once()


if __name__ == "__main__":
    unittest.main()

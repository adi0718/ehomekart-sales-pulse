"""Unit tests for Amazon.in ASIN Health scanner helpers."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import asin_health_scan as ah  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class TestAsinHealth(unittest.TestCase):
    def test_hero_top_100_ranking(self) -> None:
        now = datetime(2026, 12, 25, 10, 0, tzinfo=IST)
        orders = []
        # Create 105 distinct Amazon ASINs with descending revenue
        for idx in range(1, 106):
            asin = f"B0{idx:08d}"
            orders.append(
                {
                    "channel_name": "Amazon India",
                    "order_status": "Shipped",
                    "order_date": (now - timedelta(days=5)).isoformat(),
                    "listing_sku_code": asin,
                    "product_sku_code": f"SKU-{idx}",
                    "product_name": f"Product {idx}",
                    "qty": 1,
                    "pack_qty": 1,
                    "total": float(2000 - idx * 10),
                }
            )
        # Non-Amazon order must be ignored
        orders.append(
            {
                "channel_name": "Flipkart",
                "order_status": "Shipped",
                "order_date": (now - timedelta(days=2)).isoformat(),
                "listing_sku_code": "B099999999",
                "product_sku_code": "FK-SKU",
                "qty": 50,
                "pack_qty": 1,
                "total": 999999.0,
            }
        )
        # Cancelled Amazon order must be ignored
        orders.append(
            {
                "channel_name": "Amazon SellerFlex",
                "order_status": "Cancelled",
                "order_date": (now - timedelta(days=1)).isoformat(),
                "listing_sku_code": "B088888888",
                "product_sku_code": "CAN-SKU",
                "qty": 100,
                "pack_qty": 1,
                "total": 500000.0,
            }
        )
        # Old (>30d) Amazon order must be ignored
        orders.append(
            {
                "channel_name": "Amazon India",
                "order_status": "Delivered",
                "order_date": (now - timedelta(days=45)).isoformat(),
                "listing_sku_code": "B077777777",
                "product_sku_code": "OLD-SKU",
                "qty": 50,
                "pack_qty": 1,
                "total": 400000.0,
            }
        )

        ranked = ah.rank_hero_asins(orders, hero_count=100, days=30, now_ist=now)
        self.assertEqual(len(ranked), 105)
        self.assertEqual(ranked[0]["asin"], "B000000001")
        self.assertTrue(ranked[0]["is_hero"])
        self.assertEqual(ranked[0]["hero_rank"], 1)
        self.assertTrue(ranked[99]["is_hero"])
        self.assertEqual(ranked[99]["hero_rank"], 100)
        self.assertFalse(ranked[100]["is_hero"])
        self.assertIsNone(ranked[100]["hero_rank"])
        asins = {r["asin"] for r in ranked}
        self.assertNotIn("B099999999", asins)
        self.assertNotIn("B088888888", asins)
        self.assertNotIn("B077777777", asins)

    def test_alternate_day_and_sunday_scheduling(self) -> None:
        # Friday 2026-12-25 06:15 IST
        fri_0615 = datetime(2026, 12, 25, 6, 15, tzinfo=IST)
        # Last hero run 1 day ago -> NOT due
        self.assertFalse(ah.is_hero_scan_due(fri_0615, last_hero_run_date_ist="2026-12-24"))
        # Last hero run 2 days ago -> DUE
        self.assertTrue(ah.is_hero_scan_due(fri_0615, last_hero_run_date_ist="2026-12-23"))
        # Wrong hour -> NOT due
        fri_1000 = datetime(2026, 12, 25, 10, 0, tzinfo=IST)
        self.assertFalse(ah.is_hero_scan_due(fri_1000, last_hero_run_date_ist="2026-12-20"))

        # Sunday 2026-12-27 04:10 IST -> full scan DUE
        sun_0410 = datetime(2026, 12, 27, 4, 10, tzinfo=IST)
        self.assertTrue(ah.is_full_scan_due(sun_0410, last_full_run_date_ist="2026-12-20"))
        # Already ran today -> NOT due
        self.assertFalse(ah.is_full_scan_due(sun_0410, last_full_run_date_ist="2026-12-27"))
        # Non-Sunday at 04:10 -> NOT due
        self.assertFalse(ah.is_full_scan_due(datetime(2026, 12, 26, 4, 10, tzinfo=IST), last_full_run_date_ist="2026-12-20"))

        scan_type, slot_key = ah.should_enqueue_scheduled_asin_scan(sun_0410, "2026-12-25", "2026-12-20")
        self.assertIsNone(scan_type)
        self.assertIsNone(slot_key)

        # New rotating weekly 02:00 AM IST cohort schedule
        # Mon(0)/Wed(2)/Fri(4) -> hero_1_50, Tue(1)/Thu(3)/Sat(5) -> hero_51_100, Sun(6) -> full
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 21, 2, 0, tzinfo=IST)), "hero_1_50")   # Mon
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 22, 2, 0, tzinfo=IST)), "hero_51_100") # Tue
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 23, 2, 0, tzinfo=IST)), "hero_1_50")   # Wed
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 24, 2, 0, tzinfo=IST)), "hero_51_100") # Thu
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 25, 2, 0, tzinfo=IST)), "hero_1_50")   # Fri
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 26, 2, 0, tzinfo=IST)), "hero_51_100") # Sat
        self.assertEqual(ah.get_weekly_cohort_for_date(datetime(2026, 12, 27, 2, 0, tzinfo=IST)), "full")        # Sun

        self.assertEqual(ah.get_cohort_slice("hero_1_50"), ("hero", 0, 50))
        self.assertEqual(ah.get_cohort_slice("hero_51_100"), ("hero", 50, 50))
        self.assertEqual(ah.get_cohort_slice("full"), ("full", 0, None))
        self.assertEqual(ah.get_cohort_slice("hero"), ("hero", 0, None))

        fri_0210 = datetime(2026, 12, 25, 2, 10, tzinfo=IST)
        self.assertEqual(
            ah.should_enqueue_scheduled_asin_scan(fri_0210, "2026-12-24", "2026-12-20"),
            ("hero_1_50", "asin_health|hero_1_50|2026-12-25"),
        )
        # Same-day dedupe blocks duplicate run
        self.assertEqual(
            ah.should_enqueue_scheduled_asin_scan(fri_0210, "2026-12-25", "2026-12-20"),
            (None, None),
        )
        sat_0215 = datetime(2026, 12, 26, 2, 15, tzinfo=IST)
        self.assertEqual(
            ah.should_enqueue_scheduled_asin_scan(sat_0215, "2026-12-25", "2026-12-20"),
            ("hero_51_100", "asin_health|hero_51_100|2026-12-26"),
        )
        sun_0205 = datetime(2026, 12, 27, 2, 5, tzinfo=IST)
        self.assertEqual(
            ah.should_enqueue_scheduled_asin_scan(sun_0205, "2026-12-26", "2026-12-20"),
            ("full", "asin_health|full|2026-12-27"),
        )

    def test_delivery_date_to_days_parsing(self) -> None:
        ref = date(2026, 12, 25)
        self.assertEqual(ah.parse_delivery_days("Get it Today by 9 PM", today_ist=ref)[0], 0)
        self.assertEqual(ah.parse_delivery_days("FREE delivery Tomorrow, 26 December", today_ist=ref)[0], 1)
        self.assertEqual(ah.parse_delivery_days("FREE delivery Monday, 28 December", today_ist=ref)[0], 3)
        # Year rollover Dec 25 -> Jan 2 = 8 days
        self.assertEqual(ah.parse_delivery_days("FREE delivery Saturday, 2 January", today_ist=ref)[0], 8)
        self.assertEqual(ah.parse_delivery_days("Delivery in 4-6 days", today_ist=ref)[0], 4)
        self.assertIsNone(ah.parse_delivery_days("Currently unavailable", today_ist=ref)[0])

    def test_buy_box_seller_matching(self) -> None:
        sellers = ["ARK Traders", "eHomeKart"]
        self.assertTrue(ah.is_our_seller("ARK Traders", sellers))
        self.assertTrue(ah.is_our_seller("ark  traders.", sellers))
        self.assertTrue(ah.is_our_seller("eHomeKart India", sellers))
        self.assertFalse(ah.is_our_seller("Appario Retail Private Ltd", sellers))
        self.assertFalse(ah.is_our_seller("Cloudtail India", sellers))
        self.assertIsNone(ah.is_our_seller("", sellers))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for Phase 2 features: Ads Strategy modes, Dayparting, Shadow Simulator, and Pause Auto."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import ads_strategy as ads  # noqa: E402
import ops_worker  # noqa: E402
import traffic_controller as tc  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class TestAdsStrategyAndDayparting(unittest.TestCase):
    def test_conservative_aggressive_hybrid_decisions(self) -> None:
        # Normal mode (no strategy) always returns normal
        self.assertEqual(ads.evaluate_ads_strategy(90.0, "normal")["action"], "normal")
        self.assertEqual(ads.evaluate_ads_strategy(2.0, "normal")["action"], "normal")
        self.assertEqual(ads.effective_strategy_mode("normal", dayparting_enabled=True), "normal")

        # High ACoS (>35%)
        self.assertEqual(ads.evaluate_ads_strategy(42.0, "conservative")["action"], "stop")
        self.assertEqual(ads.evaluate_ads_strategy(42.0, "hybrid")["action"], "stop")
        self.assertEqual(ads.evaluate_ads_strategy(42.0, "aggressive")["action"], "normal")

        # Low ACoS (<15%) with custom boost_multiplier
        self.assertEqual(ads.evaluate_ads_strategy(10.0, "aggressive")["action"], "boost_2x")
        self.assertEqual(ads.evaluate_ads_strategy(10.0, "aggressive", boost_multiplier=1.5)["multiplier"], 1.5)
        self.assertEqual(ads.normalize_strategy_config({"boost_multiplier": 1.75})["boost_multiplier"], 1.75)
        self.assertEqual(ads.normalize_strategy_config({"boost_multiplier": 99})["boost_multiplier"], 5.0)
        self.assertEqual(ads.evaluate_ads_strategy(10.0, "hybrid")["action"], "boost_2x")
        self.assertEqual(ads.evaluate_ads_strategy(10.0, "conservative")["action"], "normal")

        # Middle band (15–35%)
        for mode in ("conservative", "aggressive", "hybrid"):
            self.assertEqual(ads.evaluate_ads_strategy(24.0, mode)["action"], "normal")

    def test_dayparting_switches_peak_vs_offpeak_ist(self) -> None:
        peak_dt = datetime(2026, 12, 27, 14, 0, tzinfo=IST)
        off_dt = datetime(2026, 12, 27, 6, 0, tzinfo=IST)
        self.assertEqual(
            ads.effective_strategy_mode("hybrid", dayparting_enabled=True, now_ist=peak_dt),
            "aggressive",
        )
        self.assertEqual(
            ads.effective_strategy_mode("hybrid", dayparting_enabled=True, now_ist=off_dt),
            "conservative",
        )
        self.assertEqual(
            ads.effective_strategy_mode("hybrid", dayparting_enabled=False, now_ist=off_dt),
            "hybrid",
        )

    def test_shadow_simulator_computes_saved_and_boost(self) -> None:
        rows = [
            {"budget_added": 200, "acos_7d_pct": 50.0},  # high -> stopped in cons/hybrid
            {"budget_added": 150, "acos_7d_pct": 10.0},  # low  -> 2x in agg/hybrid
            {"budget_added": 100, "acos_7d_pct": 25.0},  # mid  -> normal
        ]
        sim = ads.simulate_ads_strategies(rows, acos_stop_pct=35.0, acos_boost_pct=15.0)
        self.assertEqual(sim["conservative"]["spend_saved_inr"], 200.0)
        self.assertEqual(sim["conservative"]["extra_boost_inr"], 0.0)
        self.assertEqual(sim["aggressive"]["spend_saved_inr"], 0.0)
        self.assertEqual(sim["aggressive"]["extra_boost_inr"], 150.0)
        self.assertEqual(sim["hybrid"]["spend_saved_inr"], 200.0)
        self.assertEqual(sim["hybrid"]["extra_boost_inr"], 150.0)

    def test_parse_acos_and_lookback_range(self) -> None:
        self.assertEqual(ads.parse_acos_value("18.5%"), 18.5)
        self.assertEqual(ads.parse_acos_value("1,234.2%"), 1234.2)
        self.assertIsNone(ads.parse_acos_value("—"))
        self.assertIsNone(ads.parse_acos_value("N/A"))
        self.assertIsNone(ads.parse_acos_value(""))
        from datetime import date
        s, e = ads.compute_lookback_date_range(10, today=date(2026, 12, 27))
        self.assertEqual((s, e), (date(2026, 12, 17), date(2026, 12, 26)))

    def test_classify_campaign_rows_by_acos(self) -> None:
        rows = [
            {"row_index": 0, "name": "High", "acos_text": "48.2%"},
            {"row_index": 1, "name": "Low", "acos_text": "9.4%"},
            {"row_index": 2, "name": "Mid", "acos_text": "24.0%"},
            {"row_index": 3, "name": "NoData", "acos_text": "—"},
        ]
        hyb = ads.classify_campaign_rows_by_acos(rows, "hybrid", acos_stop_pct=35.0, acos_boost_pct=15.0)
        self.assertEqual([r["name"] for r in hyb["stop"]], ["High"])
        self.assertEqual([r["name"] for r in hyb["boost_2x"]], ["Low"])
        self.assertEqual([r["name"] for r in hyb["normal"]], ["Mid", "NoData"])

        cons = ads.classify_campaign_rows_by_acos(rows, "conservative", acos_stop_pct=35.0, acos_boost_pct=15.0)
        self.assertEqual([r["name"] for r in cons["stop"]], ["High"])
        self.assertEqual(cons["boost_2x"], [])

        agg = ads.classify_campaign_rows_by_acos(rows, "aggressive", acos_stop_pct=35.0, acos_boost_pct=15.0)
        self.assertEqual(agg["stop"], [])
        self.assertEqual([r["name"] for r in agg["boost_2x"]], ["Low"])


class TestPauseAutoAndFastPaths(unittest.TestCase):
    def test_pause_resume_auto_bypass_browser_locks(self) -> None:
        self.assertFalse(tc.job_needs_browser({"type": "scan", "channel": "pause_auto"}))
        self.assertFalse(tc.job_needs_browser({"type": "scan", "channel": "resume_auto"}))
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "pause_auto"}), "sync_oms")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "resume_auto"}), "sync_oms")

    def test_planner_tick_skips_scheduled_jobs_when_paused(self) -> None:
        fake_client = MagicMock()
        with patch.object(ops_worker, "is_auto_paused", return_value=True):
            ops_worker._planner_tick(fake_client, "office-pc")
        fake_client.table.assert_not_called()


if __name__ == "__main__":
    unittest.main()

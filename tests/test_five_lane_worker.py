"""Unit tests for the 5-lane worker architecture and local file-lock traffic controller."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import ops_worker  # noqa: E402
import traffic_controller as tc  # noqa: E402


class TestFiveLaneRouting(unittest.TestCase):
    def test_lane_names_and_poll_intervals(self) -> None:
        self.assertEqual(
            ops_worker.LANE_NAMES,
            (
                "print",
                "orders",
                "audit",
                "sync_amazon",
                "sync_flipkart",
                "sync_firstcry",
                "sync_oms",
                "background",
            ),
        )
        self.assertEqual(ops_worker.LANE_POLL_SEC["print"], 1.5)
        self.assertEqual(ops_worker.LANE_POLL_SEC["orders"], 2.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["audit"], 5.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["sync_amazon"], 5.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["sync_flipkart"], 5.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["sync_firstcry"], 5.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["sync_oms"], 5.0)
        self.assertEqual(ops_worker.LANE_POLL_SEC["background"], 15.0)

    def test_single_planner_owner_is_sync_oms(self) -> None:
        owners = [ln for ln in ops_worker.LANE_NAMES if ops_worker.lane_owns_planner(ln)]
        self.assertEqual(owners, ["sync_oms"])

    def test_classify_job_lane_all_job_types(self) -> None:
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "print_queue"}), "print")
        self.assertEqual(ops_worker.classify_job_lane({"type": "process", "channel": "flex"}), "orders")
        self.assertEqual(ops_worker.classify_job_lane({"type": "process", "channel": "df"}), "orders")
        self.assertEqual(ops_worker.classify_job_lane({"type": "process", "channel": "flipkart"}), "orders")
        self.assertEqual(ops_worker.classify_job_lane({"type": "process", "channel": "fc"}), "orders")
        self.assertEqual(ops_worker.classify_job_lane({"type": "pick", "channel": "sellerflex"}), "orders")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "portal_audit"}), "audit")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "portal_canary"}), "audit")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "platform_fallback"}), "audit")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "oms"}), "sync_oms")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "omsguru"}), "sync_oms")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "flipkart"}), "sync_flipkart")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "fk"}), "sync_flipkart")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "firstcry"}), "sync_firstcry")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "fc"}), "sync_firstcry")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "amazon_sc"}), "sync_amazon")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "amazon_flex"}), "sync_amazon")
        self.assertEqual(ops_worker.classify_job_lane({"type": "sync", "channel": "df"}), "sync_amazon")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "oms"}), "sync_oms")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": ""}), "sync_oms")
        self.assertEqual(ops_worker.classify_job_lane({"type": "scan", "channel": "asin_health_scan"}), "background")
        self.assertEqual(ops_worker.classify_job_lane({"type": "ads", "channel": "amazon_ads"}), "background")


class TestTrafficControllerLocks(unittest.TestCase):
    def test_per_portal_lock_exclusion_and_different_portals_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            # First Amazon job holds amazon.lock + browser_slot_1.lock
            lease1 = tc.acquire_job_locks(
                {"type": "process", "channel": "flex"},
                lane="orders",
                owner="office-pc:orders",
                wait_timeout_sec=0.3,
                max_browsers=2,
                locks_dir=ldir,
            )
            try:
                self.assertFalse(lease1.bypassed)
                self.assertEqual(lease1.portals, ("amazon", "oms"))
                self.assertEqual(lease1.browser_slot, 1)

                # Audit job touching Amazon must be blocked by amazon.lock
                with self.assertRaises(TimeoutError):
                    tc.acquire_job_locks(
                        {"type": "scan", "channel": "portal_audit", "params": {"channels": ["flex"]}},
                        lane="audit",
                        owner="office-pc:audit",
                        wait_timeout_sec=0.15,
                        max_browsers=2,
                        locks_dir=ldir,
                    )

                # Sync job touching Flipkart (different portal) MUST succeed on browser_slot_2
                lease2 = tc.acquire_job_locks(
                    {"type": "sync", "channel": "flipkart"},
                    lane="sync",
                    owner="office-pc:sync",
                    wait_timeout_sec=0.3,
                    max_browsers=2,
                    locks_dir=ldir,
                )
                try:
                    self.assertEqual(lease2.portals, ("flipkart",))
                    self.assertEqual(lease2.browser_slot, 2)
                finally:
                    lease2.release()
            finally:
                lease1.release()

            self.assertEqual(tc.probe_busy_portal_locks(locks_dir=ldir), [])
            self.assertEqual(tc.probe_active_browser_slots(max_slots=2, locks_dir=ldir), [])

    def test_two_browser_slot_cap_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            l1 = tc.acquire_job_locks(
                {"type": "sync", "channel": "amazon_sc"},
                lane="sync",
                owner="office-pc:sync",
                wait_timeout_sec=0.3,
                max_browsers=2,
                locks_dir=ldir,
            )
            l2 = tc.acquire_job_locks(
                {"type": "sync", "channel": "flipkart"},
                lane="sync",
                owner="office-pc:sync",
                wait_timeout_sec=0.3,
                max_browsers=2,
                locks_dir=ldir,
            )
            try:
                self.assertEqual(sorted([l1.browser_slot, l2.browser_slot]), [1, 2])
                # Third distinct portal (firstcry) MUST be blocked by 2-browser cap
                with self.assertRaises(TimeoutError):
                    tc.acquire_job_locks(
                        {"type": "sync", "channel": "firstcry"},
                        lane="background",
                        owner="office-pc:background",
                        wait_timeout_sec=0.15,
                        max_browsers=2,
                        locks_dir=ldir,
                    )

                # Once slot 1 is released, third job can immediately acquire it
                l1.release()
                l3 = tc.acquire_job_locks(
                    {"type": "sync", "channel": "firstcry"},
                    lane="background",
                    owner="office-pc:background",
                    wait_timeout_sec=0.3,
                    max_browsers=2,
                    locks_dir=ldir,
                )
                try:
                    self.assertEqual(l3.browser_slot, 1)
                finally:
                    l3.release()
            finally:
                l1.release()
                l2.release()

    def test_print_lane_bypasses_all_locks_even_when_saturated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            l1 = tc.acquire_job_locks(
                {"type": "sync", "channel": "amazon_sc"},
                lane="sync",
                wait_timeout_sec=0.3,
                max_browsers=2,
                locks_dir=ldir,
            )
            l2 = tc.acquire_job_locks(
                {"type": "sync", "channel": "flipkart"},
                lane="sync",
                wait_timeout_sec=0.3,
                max_browsers=2,
                locks_dir=ldir,
            )
            try:
                p_lease = tc.acquire_job_locks(
                    {"type": "scan", "channel": "print_queue"},
                    lane="print",
                    wait_timeout_sec=0.05,
                    max_browsers=2,
                    locks_dir=ldir,
                )
                self.assertTrue(p_lease.bypassed)
                self.assertEqual(p_lease.portals, ())
                self.assertIsNone(p_lease.browser_slot)
                p_lease.release()
            finally:
                l1.release()
                l2.release()

    def test_exception_releases_locks_in_finally(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            with self.assertRaises(RuntimeError):
                with tc.acquire_job_locks(
                    {"type": "process", "channel": "flipkart"},
                    lane="orders",
                    wait_timeout_sec=0.3,
                    max_browsers=2,
                    locks_dir=ldir,
                ):
                    self.assertEqual(tc.probe_active_browser_slots(max_slots=2, locks_dir=ldir), [1])
                    raise RuntimeError("simulated browser crash")

            self.assertEqual(tc.probe_busy_portal_locks(locks_dir=ldir), [])
            self.assertEqual(tc.probe_active_browser_slots(max_slots=2, locks_dir=ldir), [])


if __name__ == "__main__":
    unittest.main()

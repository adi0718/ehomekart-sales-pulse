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
                "flex_pick",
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
        self.assertEqual(ops_worker.classify_job_lane({"type": "pick", "channel": "sellerflex"}), "flex_pick")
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
                self.assertEqual(lease1.portals, ("flex", "oms_1"))
                self.assertEqual(lease1.browser_slot, 1)

                # Same portal (flex) must be blocked by flex.lock (while amazon_sc_ads is independent)
                with self.assertRaises(TimeoutError):
                    tc.acquire_job_locks(
                        {"type": "pick", "channel": "sellerflex"},
                        lane="flex_pick",
                        owner="office-pc:flex_pick",
                        wait_timeout_sec=0.15,
                        max_browsers=3,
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
                {"type": "process", "channel": "flex"},
                lane="orders",
                owner="office-pc:orders",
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
                self.assertEqual([l1.browser_slot, l2.browser_slot], [1, 2])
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

                # Once background Slot 2 is released, another background job can acquire Slot 2
                l2.release()
                l3 = tc.acquire_job_locks(
                    {"type": "sync", "channel": "firstcry"},
                    lane="background",
                    owner="office-pc:background",
                    wait_timeout_sec=0.3,
                    max_browsers=2,
                    locks_dir=ldir,
                )
                try:
                    self.assertEqual(l3.browser_slot, 2)
                finally:
                    l3.release()
            finally:
                l1.release()
                l2.release()

    def test_print_lane_bypasses_all_locks_even_when_saturated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            l1 = tc.acquire_job_locks(
                {"type": "process", "channel": "flex"},
                lane="orders",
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

    def test_portal_audit_does_not_lock_all_portals_upfront(self) -> None:
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "scan", "channel": "portal_audit"}),
            (),
        )
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            # Audit acquires background browser_slot_2 and leaves Slot 1 reserved for orders + portals free
            audit_lease = tc.try_acquire_job_locks(
                {"type": "scan", "channel": "portal_audit"},
                lane="audit",
                owner="office-pc:audit",
                max_browsers=2,
                locks_dir=ldir,
            )
            self.assertIsNotNone(audit_lease)
            assert audit_lease is not None
            try:
                self.assertEqual(audit_lease.portals, ())
                self.assertEqual(audit_lease.browser_slot, 2)

                # While audit holds Slot 2 (auditing Flipkart), orders can immediately grab reserved Slot 1 + amazon.lock
                with tc.acquire_portal_lock("flipkart", owner="audit:fk", locks_dir=ldir):
                    ord_lease = tc.try_acquire_job_locks(
                        {"type": "process", "channel": "flex"},
                        lane="orders",
                        owner="office-pc:orders",
                        max_browsers=2,
                        locks_dir=ldir,
                    )
                    self.assertIsNotNone(ord_lease)
                    assert ord_lease is not None
                    try:
                        self.assertEqual(ord_lease.portals, ("flex", "oms_1"))
                        self.assertEqual(ord_lease.browser_slot, 1)
                    finally:
                        ord_lease.release()
            finally:
                audit_lease.release()

    def test_claim_next_job_skips_busy_lock_without_marking_running(self) -> None:
        from unittest.mock import MagicMock

        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            held = tc.acquire_job_locks(
                {"type": "process", "channel": "flex"},
                lane="orders",
                owner="office-pc:orders",
                max_browsers=2,
                locks_dir=ldir,
            )
            try:
                fake_client = MagicMock()
                fake_client.table.return_value.select.return_value.eq.return_value.order.return_value.order.return_value.limit.return_value.execute.return_value.data = [
                    {"id": 999, "type": "sync", "channel": "amazon_sc", "status": "queued", "priority": 20}
                ]
                got = ops_worker._claim_next_job_for_lane(
                    fake_client,
                    "office-pc:sync_amazon",
                    "sync_amazon",
                    locks_dir=ldir,
                    max_browsers=2,
                )
                self.assertIsNone(got)
                # Ensure ops_jobs.update(...) was NEVER called while lock was busy
                fake_client.table.return_value.update.assert_not_called()
            finally:
                held.release()

    def test_requeue_job_cleanly_logs_error_and_only_updates_status(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import MagicMock

        ok_client = MagicMock()
        self.assertTrue(ops_worker._requeue_job_cleanly(ok_client, 123))
        args, _ = ok_client.table.return_value.update.call_args
        self.assertEqual(args[0], {"status": "queued"})

        bad_client = MagicMock()
        bad_client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.side_effect = RuntimeError("db down")
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok = ops_worker._requeue_job_cleanly(bad_client, 456)
        self.assertFalse(ok)
        self.assertIn("ERROR: failed to requeue job #456", buf.getvalue())
        self.assertIn("db down", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

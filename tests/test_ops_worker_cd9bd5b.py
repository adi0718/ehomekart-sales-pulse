"""Regression tests for cd9bd5b ops_worker.py heartbeat TypeError & lane dispatch."""

from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRAPER_DIR = ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import ops_worker  # noqa: E402


class _FakeQuery:
    def __init__(self, rows: list[dict], sink: list[tuple[str, dict]]):
        self._rows = rows
        self._sink = sink
        self._op = ""
        self._payload = None

    def upsert(self, payload: dict, on_conflict: str = "") -> "_FakeQuery":
        self._op = "upsert"
        self._payload = payload
        return self

    def update(self, payload: dict) -> "_FakeQuery":
        self._op = "update"
        self._payload = payload
        return self

    def eq(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def select(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def execute(self):
        if self._op:
            self._sink.append((self._op, self._payload))
        return SimpleNamespace(data=self._rows)


class _FakeClient:
    def __init__(self) -> None:
        self.writes: list[tuple[str, dict]] = []

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery([], self.writes)


class TestOpsWorkerHeartbeatAndLanes(unittest.TestCase):
    def setUp(self) -> None:
        ops_worker._LAST_HEARTBEAT_STATE.clear()
        ops_worker._STOP_REQUESTED = False
        ops_worker._RELOAD_REQUESTED = False

    def test_upsert_heartbeat_handles_list_browser_slots_and_dedups(self) -> None:
        client = _FakeClient()
        t_vals = [1000.0]

        def fake_time() -> float:
            return t_vals[0]

        with (
            mock.patch.object(ops_worker, "probe_active_browser_slots", return_value=[1]),
            mock.patch.object(ops_worker, "probe_busy_portal_locks", return_value=["oms_1"]),
            mock.patch.object(ops_worker, "get_max_concurrent_browsers", return_value=2),
            mock.patch.object(ops_worker.time, "time", side_effect=fake_time),
        ):
            ops_worker._upsert_heartbeat(client, "office-pc:sync_oms", status="busy", active_job_id=31645, lane="sync_oms")
            self.assertEqual(len(client.writes), 1)
            self.assertEqual(client.writes[0][1]["meta_json"]["active_browser_slots"], [1])

            # Same state within keepalive window -> deduped
            t_vals[0] = 1030.0
            ops_worker._upsert_heartbeat(client, "office-pc:sync_oms", status="busy", active_job_id=31645, lane="sync_oms")
            self.assertEqual(len(client.writes), 1)

            # After keepalive window -> refreshed
            t_vals[0] = 1076.0
            ops_worker._upsert_heartbeat(client, "office-pc:sync_oms", status="busy", active_job_id=31645, lane="sync_oms")
            self.assertEqual(len(client.writes), 2)

        # Slot change ([1] -> [1, 2]) -> written immediately even inside keepalive window
        with (
            mock.patch.object(ops_worker, "probe_active_browser_slots", return_value=[1, 2]),
            mock.patch.object(ops_worker, "probe_busy_portal_locks", return_value=["oms_1", "flex"]),
            mock.patch.object(ops_worker, "get_max_concurrent_browsers", return_value=2),
            mock.patch.object(ops_worker.time, "time", return_value=1080.0),
        ):
            ops_worker._upsert_heartbeat(client, "office-pc:sync_oms", status="busy", active_job_id=31645, lane="sync_oms")
            self.assertEqual(len(client.writes), 3)

        # Offline status is never deduped
        with (
            mock.patch.object(ops_worker, "probe_active_browser_slots", return_value=[1, 2]),
            mock.patch.object(ops_worker, "probe_busy_portal_locks", return_value=["oms_1"]),
            mock.patch.object(ops_worker, "get_max_concurrent_browsers", return_value=2),
            mock.patch.object(ops_worker.time, "time", return_value=1081.0),
        ):
            ops_worker._upsert_heartbeat(client, "office-pc:sync_oms", status="offline", active_job_id=None, lane="sync_oms")
            self.assertEqual(len(client.writes), 4)

    def test_sync_oms_lane_dispatches_job_with_active_browser_slot(self) -> None:
        client = _FakeClient()
        executed: list[int] = []
        fake_lease = SimpleNamespace(browser_slot=1, portals=("oms_1",), release=mock.Mock())
        fake_job = {"id": 31645, "type": "sync", "channel": "oms", "priority": 50, "params": {}}

        with (
            mock.patch.object(ops_worker, "load_office_env"),
            mock.patch.object(ops_worker, "_get_client", return_value=client),
            mock.patch.object(ops_worker, "_is_network_reachable", return_value=True),
            mock.patch.object(ops_worker, "probe_active_browser_slots", return_value=[1]),
            mock.patch.object(ops_worker, "probe_busy_portal_locks", return_value=["oms_1"]),
            mock.patch.object(ops_worker, "probe_busy_profiles", return_value=["omsguru"]),
            mock.patch.object(ops_worker, "get_max_concurrent_browsers", return_value=2),
            mock.patch.object(ops_worker, "_claim_next_job_for_lane", return_value=(fake_job, fake_lease)),
            mock.patch.object(ops_worker, "_execute_claimed_job", side_effect=lambda c, h, j: executed.append(j["id"])),
        ):
            rc = ops_worker.run_lane_worker_loop(host="office-pc", lane="sync_oms", once=True, enable_planner=False)

        self.assertEqual(rc, 0)
        self.assertEqual(executed, [31645])
        fake_lease.release.assert_called_once()
        busy_idx = next(i for i, (op, p) in enumerate(client.writes) if op == "upsert" and p.get("status") == "busy")
        post_busy_errors = [
            p for op, p in client.writes[busy_idx:] if op == "update" and p.get("status") == "error"
        ]
        self.assertEqual(post_busy_errors, [])

    def test_background_lane_heartbeats_and_executes_ads_while_slot_busy(self) -> None:
        client = _FakeClient()
        executed: list[int] = []
        fake_lease = SimpleNamespace(browser_slot=0, portals=("amazon_sc_ads",), release=mock.Mock())
        fake_job = {"id": 31649, "type": "ads", "channel": "amazon_ads", "priority": 90, "params": {"mode": "boost"}}

        with (
            mock.patch.object(ops_worker, "load_office_env"),
            mock.patch.object(ops_worker, "_get_client", return_value=client),
            mock.patch.object(ops_worker, "_is_network_reachable", return_value=True),
            mock.patch.object(ops_worker, "probe_active_browser_slots", return_value=[1]),
            mock.patch.object(ops_worker, "probe_busy_portal_locks", return_value=["oms_1"]),
            mock.patch.object(ops_worker, "probe_busy_profiles", return_value=["omsguru"]),
            mock.patch.object(ops_worker, "get_max_concurrent_browsers", return_value=2),
            mock.patch.object(ops_worker, "_claim_next_job_for_lane", return_value=(fake_job, fake_lease)),
            mock.patch.object(ops_worker, "_execute_claimed_job", side_effect=lambda c, h, j: executed.append(j["id"])),
        ):
            rc = ops_worker.run_lane_worker_loop(host="office-pc", lane="background", once=True, enable_planner=False)

        self.assertEqual(rc, 0)
        self.assertEqual(executed, [31649])
        fake_lease.release.assert_called_once()
        # Verify idle, busy, and offline heartbeats all succeeded with active_browser_slots=[1]
        statuses = [p.get("status") for op, p in client.writes if op == "upsert"]
        self.assertIn("idle", statuses)
        self.assertIn("busy", statuses)
        self.assertIn("offline", statuses)


if __name__ == "__main__":
    unittest.main()

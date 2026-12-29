"""Unit tests for the 2026-12-29 resilience fixes & portal_oms_audit #30914 fixes."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import ghost_batch_reconciler as gbr
import oms_process_orders as opo
import ops_worker
import portal_oms_audit as poa
import print_queue as pq
from traffic_controller import BrowserSlotGate


class TestS3BackoffAndBatchState(unittest.TestCase):
    def test_transient_error_classifier_catches_enotfound_10054_timeout(self) -> None:
        self.assertTrue(opo.is_transient_download_error("getaddrinfo ENOTFOUND omsguru.s3.ap-southeast-1.amazonaws.com"))
        self.assertTrue(opo.is_transient_download_error("[WinError 10054] An existing connection was forcibly closed"))
        self.assertTrue(opo.is_transient_download_error("TimeoutError: Page.goto: Timeout 35000ms exceeded"))
        self.assertFalse(opo.is_transient_download_error("HTTP 403 Forbidden"))

    def test_retry_with_backoff_uses_exact_delays_and_recovers(self) -> None:
        attempts = {"n": 0}
        slept: list[int] = []

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 4:
                raise RuntimeError(
                    [
                        "getaddrinfo ENOTFOUND omsguru.s3.ap-southeast-1.amazonaws.com",
                        "[WinError 10054] connection reset",
                        "TimeoutError: Timeout 35000ms exceeded",
                    ][attempts["n"] - 1]
                )
            return "ok"

        res = opo._retry_with_backoff(flaky, delays=(2, 5, 10, 20, 30), label="s3", sleep_fn=slept.append)
        self.assertEqual(res, "ok")
        self.assertEqual(attempts["n"], 4)
        self.assertEqual(slept, [2, 5, 10])

    def test_batch_state_round_trip(self) -> None:
        store: dict[str, bytes] = {}
        bucket = MagicMock()
        bucket.upload.side_effect = lambda obj, payload, _opts=None: store.__setitem__(obj, payload)
        bucket.download.side_effect = lambda obj: store[obj]
        sb = MagicMock()
        sb.storage.from_.return_value = bucket

        opo.set_batch_phase("24826022", "dispatched", batch_name="P1798522635955253", channel="Amazon Flex", client=sb)
        self.assertEqual(opo.get_batch_phase("24826022", client=sb), "dispatched")
        opo.set_batch_phase("24826022", "docs_downloaded", client=sb)
        self.assertEqual(opo.get_batch_phase("24826022", client=sb), "docs_downloaded")


class TestGhostBatchReconciler(unittest.TestCase):
    def test_find_ghost_batches_flags_missing_label_or_invoice(self) -> None:
        ready = [
            {"batch_id": "24826022", "batch_name": "P1798522635955253", "channel": "flex", "order_count": 3},
            {"batch_id": "24823254", "batch_name": "P1798519358628022", "channel": "flex", "order_count": 19},
            {"batch_id": "24824229", "batch_name": "2026-12-29-7", "channel": "flipkart", "order_count": 22},
        ]
        saved = [
            "FLEX_1156_Labels19_P8022.pdf",
            "FLEX_1156_Invoices20_P8022.pdf",
            "FK_1034_Labels22_B7.pdf",
        ]
        ghosts = gbr.find_ghost_batches(ready, saved)
        by_name = {g["batch_name"]: g for g in ghosts}
        self.assertNotIn("P1798519358628022", by_name)
        self.assertEqual(by_name["P1798522635955253"]["missing_kinds"], ["label", "invoice"])
        self.assertEqual(by_name["2026-12-29-7"]["missing_kinds"], ["invoice"])

    def test_reconcile_ghost_batches_caps_at_2_and_escalates(self) -> None:
        storage_box: dict[str, bytes] = {}
        inserted_jobs: list[dict] = []

        bucket = MagicMock()
        bucket.upload.side_effect = lambda obj, payload, _opts=None: storage_box.__setitem__(obj, payload)
        bucket.download.side_effect = lambda obj: storage_box[obj]

        tbl = MagicMock()
        tbl.insert.side_effect = lambda row: (inserted_jobs.append(row), MagicMock(execute=lambda: MagicMock(data=[row])))[1]

        sb = MagicMock()
        sb.storage.from_.return_value = bucket
        sb.table.return_value = tbl

        ghost_list = [{"batch_id": "24826022", "batch_name": "P1798522635955253", "channel": "flex", "order_count": 3}]
        with patch.object(gbr, "_collect_day_files", return_value=([], {})), patch.object(
            gbr, "_collect_ready_batches_from_supabase", return_value=ghost_list
        ), patch("ops_journal.record_attention") as mock_att:
            r1 = gbr.reconcile_ghost_batches(sb, date_ist="2026-12-29", max_attempts=2)
            r2 = gbr.reconcile_ghost_batches(sb, date_ist="2026-12-29", max_attempts=2)
            r3 = gbr.reconcile_ghost_batches(sb, date_ist="2026-12-29", max_attempts=2)

        self.assertEqual(len(r1["enqueued"]), 1)
        self.assertEqual(len(r2["enqueued"]), 1)
        self.assertEqual(len(r3["enqueued"]), 0)
        self.assertEqual(len(r3["escalated"]), 1)
        mock_att.assert_called_once()
        self.assertEqual(mock_att.call_args[0][0], "ghost_batch_missing_docs")


class TestPrintSpoolerGuards(unittest.TestCase):
    def test_dynamic_sumatra_timeout(self) -> None:
        self.assertEqual(pq.compute_sumatra_timeout(0), 120)
        self.assertEqual(pq.compute_sumatra_timeout(1), 120)
        self.assertEqual(pq.compute_sumatra_timeout(5), 120)
        self.assertEqual(pq.compute_sumatra_timeout(9), 192)
        self.assertEqual(pq.compute_sumatra_timeout(12), 246)
        self.assertEqual(pq.compute_sumatra_timeout(20), 390)
        self.assertEqual(pq.compute_sumatra_timeout(30), 570)
        self.assertEqual(pq.compute_sumatra_timeout(40), 600)

    def test_chunk_pdf_for_spool_splits_over_15_pages(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "DF_1027_MRPA5_26_B6.pdf"
            w = PdfWriter()
            for _ in range(26):
                w.add_blank_page(width=420, height=595)
            with open(src, "wb") as fh:
                w.write(fh)

            out_dir = Path(td) / "chunks"
            chunks = pq.chunk_pdf_for_spool(src, max_pages=15, chunk_size=12, out_dir=out_dir)
            self.assertEqual(len(chunks), 3)
            self.assertEqual([pq._pdf_page_count(c) for c in chunks], [12, 12, 2])

    def test_chunk_pdf_noop_at_or_under_15_pages(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "DF_1027_MRPA5_12_B6.pdf"
            w = PdfWriter()
            for _ in range(12):
                w.add_blank_page(width=420, height=595)
            with open(src, "wb") as fh:
                w.write(fh)
            chunks = pq.chunk_pdf_for_spool(src, max_pages=15, chunk_size=12)
            self.assertEqual(chunks, [src])


class TestReservedBrowserSlotsAndDnsGate(unittest.TestCase):
    def test_slot_1_reserved_for_orders_lane(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gate = BrowserSlotGate(max_slots=2, locks_dir=Path(td))
            # Background lane MUST only get Slot 2, leaving Slot 1 free for orders.
            got_bg1 = gate.try_acquire(owner="sync_amazon", lane="sync_amazon")
            self.assertIsNotNone(got_bg1)
            slot_bg1, lk_bg1 = got_bg1  # type: ignore[misc]
            self.assertEqual(slot_bg1, 2)

            # Second background lane MUST NOT steal Slot 1.
            self.assertIsNone(gate.try_acquire(owner="audit", lane="audit"))

            # Orders lane immediately gets reserved Slot 1.
            got_ord = gate.try_acquire(owner="orders", lane="orders")
            self.assertIsNotNone(got_ord)
            slot_ord, lk_ord = got_ord  # type: ignore[misc]
            self.assertEqual(slot_ord, 1)

            lk_ord.release()
            lk_bg1.release()

    def test_dns_outage_gate_blocks_when_s3_fails_dns(self) -> None:
        ops_worker._NET_OK_CACHE.update({"ts": 0.0, "val": True, "reason": ""})

        def fake_probe(host: str, timeout_sec: float = 3.0) -> tuple[bool, str]:
            if "s3" in host:
                return False, "omsguru.s3.ap-southeast-1.amazonaws.com: gaierror: ENOTFOUND"
            return True, ""

        with patch.object(ops_worker, "_probe_host_dns_https", side_effect=fake_probe):
            self.assertFalse(ops_worker._is_network_reachable())


class TestPortalAuditFlexAndBug30914(unittest.TestCase):
    def test_flex_assigned_picklist_triggers_mismatch_but_new_only_does_not(self) -> None:
        pr_assigned = {
            "flex": {
                "status": "ok",
                "new_orders": 0,
                "assigned_picklist": 1,
                "unshipped_count": 1,
                "order_status_map": {"406-4936045-2297108": "Ready to pack", "407-2766593-5562740": "Packed"},
            }
        }
        mm = poa.compare_portal_vs_oms(pr_assigned, {"flex": 0}, emitted_pdf_text="")
        self.assertEqual(len(mm), 1)
        self.assertEqual(mm[0]["channel"], "flex")
        self.assertEqual(mm[0]["missing_order_ids"], ["406-4936045-2297108"])
        self.assertFalse(poa.should_resolve_portal_mismatch("flex", pr_assigned["flex"]))

        pr_new_only = {
            "flex": {
                "status": "ok",
                "new_orders": 5,
                "assigned_picklist": 0,
                "unshipped_count": 5,
                "order_status_map": {"407-2766593-5562740": "Ready to pick"},
            }
        }
        self.assertEqual(poa.compare_portal_vs_oms(pr_new_only, {"flex": 0}, emitted_pdf_text=""), [])
        self.assertTrue(poa.should_resolve_portal_mismatch("flex", pr_new_only["flex"]))

    def test_failed_flex_audit_preserves_prior_snapshot_and_sets_stale(self) -> None:
        prev = {
            "status": "ok",
            "new_orders": 2,
            "assigned_picklist": 1,
            "order_ids": ["406-4936045-2297108"],
            "order_status_map": {"406-4936045-2297108": "Ready to pack"},
            "proof_updated_at": "2026-12-29T12:14:07+05:30",
            "last_ok_at": "2026-12-29T12:13:49+05:30",
        }
        failed = {
            "status": "error",
            "note": "Page.evaluate: Execution context was destroyed, most likely because of a navigation",
        }
        merged = poa.merge_portal_snapshot(prev, failed, now_iso="2026-12-29T12:34:14+05:30")
        self.assertEqual(merged["status"], "error")
        self.assertTrue(merged["stale"])
        self.assertEqual(merged["new_orders"], 2)
        self.assertEqual(merged["assigned_picklist"], 1)
        self.assertEqual(merged["order_status_map"], {"406-4936045-2297108": "Ready to pack"})
        self.assertEqual(merged["order_ids"], ["406-4936045-2297108"])
        self.assertEqual(merged["last_ok_at"], "2026-12-29T12:13:49+05:30")
        self.assertIn("Execution context was destroyed", merged["last_error"])
        self.assertEqual(merged["last_error_at"], "2026-12-29T12:34:14+05:30")

    def test_failed_or_stale_audit_never_auto_resolves_mismatch(self) -> None:
        self.assertFalse(poa.should_resolve_portal_mismatch("flex", {"status": "error", "stale": True}))
        self.assertFalse(poa.should_resolve_portal_mismatch("flipkart", {"status": "error", "note": "fk_tiles_still_loading_skeleton"}))
        self.assertFalse(poa.should_resolve_portal_mismatch("df", {"status": "ok", "stale": True}))

    def test_targeted_flex_audit_failure_exits_nonzero(self) -> None:
        fake_report = {
            "portals": {"flex": {"status": "error", "stale": True, "last_error": "nav destroyed"}},
            "failed_channels": {"flex": "nav destroyed"},
            "partial_error": "flex: nav destroyed",
            "mismatches": [],
        }
        with patch.object(poa, "run_portal_oms_audit", return_value=fake_report), patch.object(
            sys, "argv", ["portal_oms_audit.py", "--channels", "flex", "--no-notify"]
        ):
            with self.assertRaises(SystemExit) as ctx:
                poa.main()
            self.assertEqual(ctx.exception.code, 1)

    def test_safe_evaluate_retries_once_on_execution_context_destroyed(self) -> None:
        pg = MagicMock()
        pg.evaluate.side_effect = [
            RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation"),
            "Orders Table Ready",
        ]
        res = poa._safe_evaluate_with_nav_retry(pg, "() => document.body.innerText")
        self.assertEqual(res, "Orders Table Ready")
        self.assertEqual(pg.evaluate.call_count, 2)


if __name__ == "__main__":
    unittest.main()

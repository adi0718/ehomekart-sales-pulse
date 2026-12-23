"""Lightweight regression suite for eHomeKart Sales Pulse hardening & pure logic (#14)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import notify_ntfy  # noqa: E402
import print_queue  # noqa: E402
import sla_monitor  # noqa: E402


class TestPrintSafety(unittest.TestCase):
    def test_safe_pdf_regex_allows_normal_names(self) -> None:
        self.assertRegex("FLEX_1435_Labels3_P8596.pdf", print_queue.SAFE_PDF_RE)
        self.assertRegex("DF_1320_Invoices4_B12.pdf", print_queue.SAFE_PDF_RE)

    def test_safe_pdf_regex_blocks_traversal_and_flags(self) -> None:
        for bad in (
            "../secret.pdf",
            "..\\secret.pdf",
            "-print-to.pdf",
            ".hidden.pdf",
            "foo;rm.pdf",
            "foo bar.pdf",
            "notes.txt",
        ):
            self.assertNotRegex(bad, print_queue.SAFE_PDF_RE, f"should reject {bad!r}")


class TestNtfyScrubber(unittest.TestCase):
    def test_strips_pii_and_currency_preserves_order_id(self) -> None:
        raw = "Buyer test@example.com +91 9876543210 total Rs. 1,234.50 and ₹999 order AMZ123"
        cleaned = notify_ntfy._scrub_ntfy_text(raw)
        self.assertNotIn("example.com", cleaned)
        self.assertNotIn("9876543210", cleaned)
        self.assertNotIn("1,234", cleaned)
        self.assertNotIn("999", cleaned)
        self.assertIn("AMZ123", cleaned)

    def test_ads_sales_keeps_currency_but_strips_email_and_phone(self) -> None:
        raw = "Midnight Reset (₹100) +₹300 ops@example.com +91 9876543210"
        cleaned = notify_ntfy._scrub_ntfy_text(raw, redact_currency=False)
        self.assertIn("₹100", cleaned)
        self.assertIn("₹300", cleaned)
        self.assertNotIn("example.com", cleaned)
        self.assertNotIn("9876543210", cleaned)


class TestSlaParsing(unittest.TestCase):
    def test_parse_cpt_datetime_formats(self) -> None:
        dt1 = sla_monitor.parse_cpt_datetime("December 22, 2026 02:00:00 PM in 41 minutes")
        self.assertIsNotNone(dt1)
        assert dt1 is not None
        self.assertEqual((dt1.year, dt1.month, dt1.day, dt1.hour, dt1.minute), (2026, 12, 22, 14, 0))

        dt2 = sla_monitor.parse_cpt_datetime("2026-12-22 09:30")
        self.assertIsNotNone(dt2)
        assert dt2 is not None
        self.assertEqual((dt2.hour, dt2.minute), (9, 30))

        self.assertIsNone(sla_monitor.parse_cpt_datetime(""))


class TestApiHardeningStatic(unittest.TestCase):
    def test_access_request_has_ip_cap_and_24h_ttl(self) -> None:
        src = (REPO_ROOT / "frontend" / "api" / "access-request.js").read_text(encoding="utf-8")
        self.assertIn("ipRecentCount", src)
        self.assertIn("nonce", src)
        self.assertIn("24 * 3600", src)

    def test_amazon_session_checks_consumed_and_expiry(self) -> None:
        src = (REPO_ROOT / "frontend" / "api" / "amazon-session.js").read_text(encoding="utf-8")
        self.assertIn("consumed", src)
        self.assertIn("isUnexpired", src)

    def test_order_actions_has_per_user_enqueue_rate_limit(self) -> None:
        src = (REPO_ROOT / "frontend" / "api" / "order-actions.js").read_text(encoding="utf-8")
        self.assertIn("checkUserEnqueueRate", src)
        self.assertNotIn("ENQUEUE_RATE_MAP", src)
        self.assertIn("requested_by=eq.", src)

    def test_workflows_pinned_to_commit_shas(self) -> None:
        for wf in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
            text = wf.read_text(encoding="utf-8")
            self.assertNotIn("actions/checkout@v4", text, wf.name)
            self.assertNotIn("actions/setup-python@v5", text, wf.name)
            self.assertNotIn("actions/cache@v4", text, wf.name)


class TestIdempotentDispatch(unittest.TestCase):
    def test_detects_existing_to_print_and_printed_pdfs(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            to_print = root / "2026-12-23" / "TO_PRINT"
            printed = root / "2026-12-23" / "PRINTED"
            to_print.mkdir(parents=True)
            printed.mkdir(parents=True)
            (to_print / "FLEX_1435_Labels3_P8596.pdf").write_bytes(b"%PDF")
            (printed / "FLEX_1100_Labels2_P1234.pdf").write_bytes(b"%PDF")
            (to_print / "FLEX_1500_Labels1_P7777.pdf").write_bytes(b"")  # 0-byte truncated file

            self.assertEqual(
                print_queue.has_already_dispatched_artifact("2026-12-23", "flex", "P1797932626448596", root_dir=root),
                ["TO_PRINT/FLEX_1435_Labels3_P8596.pdf"],
            )
            self.assertEqual(
                print_queue.has_already_dispatched_artifact("2026-12-23", "flex", "P1797932626441234", root_dir=root),
                ["PRINTED/FLEX_1100_Labels2_P1234.pdf"],
            )
            self.assertEqual(
                print_queue.has_already_dispatched_artifact("2026-12-23", "flex", "P1797932626447777", root_dir=root),
                [],
            )
            self.assertEqual(
                print_queue.has_already_dispatched_artifact("2026-12-23", "flex", "P1797932626449999", root_dir=root),
                [],
            )


class TestAttentionAutoResolve(unittest.TestCase):
    def test_matches_oms_batch_id_without_clearing_other_batches(self) -> None:
        import ops_journal
        from unittest.mock import MagicMock, patch

        fake_rows = [
            {"id": 36, "kind": "label_mismatch", "channel": "flipkart", "batch_id": "2026-12-23-1", "details_json": {"oms_batch_id": "24724472"}},
            {"id": 99, "kind": "label_mismatch", "channel": "flipkart", "batch_id": "2026-12-23-9", "details_json": {"oms_batch_id": "99999999"}},
            {"id": 100, "kind": "worker_error", "channel": "flipkart", "batch_id": "2026-12-23-1", "details_json": {"oms_batch_id": "24724472"}},
        ]
        captured_ids = []
        mock_client = MagicMock()
        mock_client.table.return_value.select.return_value.in_.return_value.limit.return_value.execute.return_value.data = fake_rows
        def fake_in(col, ids):
            captured_ids.extend(ids)
            m = MagicMock()
            m.execute.return_value = MagicMock()
            return m
        mock_client.table.return_value.update.return_value.in_.side_effect = fake_in

        with patch.object(ops_journal, "_get_client", return_value=mock_client):
            resolved = ops_journal.resolve_attention(
                channel="flipkart",
                kinds=("label_mismatch", "dispatch_pending"),
                batch_id="24724472",
                resolved_by="auto_resolved:job_23854",
            )
        self.assertEqual(resolved, 1)
        self.assertEqual(captured_ids, [36])


class TestOutageBreakerAndIdVerification(unittest.TestCase):
    def test_outage_deferral_includes_both_failed_and_untested_batches(self) -> None:
        import oms_process_orders as opo
        batches = [
            {"batch_id": "b1"},
            {"batch_id": "b2"},
            {"batch_id": "b3"},
            {"batch_id": "b4"},
        ]
        res = opo.compute_outage_deferral(batches, failed_clean_at_idx=1)
        self.assertEqual(res["reason"], "oms_systemic")
        self.assertEqual([b["batch_id"] for b in res["deferred_batches"]], ["b1", "b2", "b3", "b4"])
        self.assertEqual(res["retry_offsets_min"], [5, 15, 30, 60])

    def test_verify_dispatch_id_sets_awb_normalization_and_guards(self) -> None:
        import oms_process_orders as opo
        # Flex/DF AWB mapped back to order_id -> auto-resolve allowed
        ok = opo.verify_dispatch_id_sets(
            expected_ids={"406-1", "406-2"},
            cancelled_ids={"406-2"},
            label_ids={"AWB111"},
            invoice_ids={"406-1"},
            awb_to_order_id={"AWB111": "406-1"},
        )
        self.assertTrue(ok["can_auto_resolve"])
        self.assertEqual(ok["missing"], [])
        self.assertEqual(ok["do_not_ship_order_ids"], [])

        # 2 short with 1 recovered -> stays unresolved
        short_res = opo.verify_dispatch_id_sets(
            expected_ids={"406-1", "406-2"},
            label_ids={"AWB111"},
            invoice_ids={"406-1"},
            awb_to_order_id={"AWB111": "406-1"},
        )
        self.assertFalse(short_res["can_auto_resolve"])
        self.assertEqual(short_res["missing"], ["406-2"])

        # Cancelled after label + 1 missing -> do_not_ship_order_ids flagged & unresolved
        dns = opo.verify_dispatch_id_sets(
            expected_ids={"406-1", "406-2"},
            cancelled_ids={"406-1"},
            label_ids={"AWB111"},
            invoice_ids={"406-1"},
            awb_to_order_id={"AWB111": "406-1"},
        )
        self.assertFalse(dns["can_auto_resolve"])
        self.assertEqual(dns["do_not_ship_order_ids"], ["406-1"])

        # dispatch_pending without Ready to ship proof -> unresolved
        dp = opo.verify_dispatch_id_sets(
            expected_ids={"406-1"},
            label_ids={"406-1"},
            invoice_ids={"406-1"},
            dispatch_pending=True,
            oms_ready_to_ship=False,
        )
        self.assertFalse(dp["can_auto_resolve"])

    def test_format_manual_picklist_card(self) -> None:
        import ops_journal
        text = ops_journal.format_manual_picklist_card(
            [
                {"picklist_id": "P1797994856954876", "batch_id": "24724833", "pending": 24, "short": 4},
                {"picklist_id": "P1797994852209076", "batch_id": "24724832", "pending": 2},
            ]
        )
        self.assertIn("Pack manually: 26 orders in 2 picklists", text)
        self.assertIn("P1797994856954876 (24724833): 24 orders, short 4", text)
        self.assertIn("P1797994852209076 (24724832): 2 orders", text)

    def test_shipment_docs_awb_mismatch_guard(self) -> None:
        from unittest.mock import MagicMock
        fake_sb = MagicMock()
        fake_sb.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"awb": "OLD123", "file_name": "FLEX_OLD.pdf", "status": "saved"}
        ]
        res = print_queue.mark_shipment_doc_saved(
            "SID1", "label", file_name="FLEX_NEW.pdf", awb="NEW999", client=fake_sb
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["awb_mismatch"])
        self.assertIn("DO NOT SHIP OLD LABEL", res["message"])


if __name__ == "__main__":
    unittest.main()

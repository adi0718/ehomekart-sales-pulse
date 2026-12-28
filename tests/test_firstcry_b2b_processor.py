"""Unit tests for hardened FirstCry B2B direct-panel fallback processor."""

from __future__ import annotations

import inspect
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRAPER_DIR = Path(__file__).resolve().parent.parent / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import firstcry_b2b_processor as b2b
import platform_fallback as pf


class TestFirstCryB2BProcessor(unittest.TestCase):
    def test_multi_sku_multi_qty_gating(self):
        self.assertFalse(b2b.should_notify_for_b2b_order(1, 1))
        self.assertTrue(b2b.should_notify_for_b2b_order(2, 2))
        self.assertTrue(b2b.should_notify_for_b2b_order(1, 2))
        self.assertTrue(b2b.should_notify_for_b2b_order(2, 1))

    def test_volumetric_dims_edge_values(self):
        self.assertEqual(b2b.volumetric_dims_for_weight_kg(None), (50, 25, 20))
        self.assertEqual(b2b.volumetric_dims_for_weight_kg(0), (50, 25, 20))
        self.assertEqual(b2b.volumetric_dims_for_weight_kg(-3.0), (50, 25, 20))
        self.assertEqual(b2b.volumetric_dims_for_weight_kg(5.0), (50, 25, 20))
        for w in (0.5, 18.0, 25.0):
            l, br, h = b2b.volumetric_dims_for_weight_kg(w)
            self.assertGreaterEqual(l, 5)
            self.assertGreaterEqual(br, 5)
            self.assertGreaterEqual(h, 5)

    def test_order_id_po_normalization(self):
        self.assertEqual(b2b.normalize_fc_order_id("848826T5FC237D"), "848826T5FC237D")
        self.assertEqual(b2b.normalize_fc_order_id("W848826T5FC237D1"), "848826T5FC237D")
        self.assertEqual(b2b.normalize_fc_order_id("848826T5FC237D1"), "848826T5FC237D")
        self.assertEqual(b2b.normalize_fc_order_id("  w848826t5fc237d1 "), "848826T5FC237D")
        self.assertEqual(b2b.normalize_fc_order_id(""), "")

    def test_pdf_integrity_validation(self):
        valid_pdf = b"%PDF-1.4\n" + (b"0" * 1500)
        self.assertTrue(b2b.is_valid_pdf_bytes(valid_pdf))
        self.assertFalse(b2b.is_valid_pdf_bytes(b"%PDF-1.4\nshort"))
        self.assertFalse(b2b.is_valid_pdf_bytes(b"<html>Error</html>" + b" " * 2000))
        self.assertFalse(b2b.is_valid_pdf_bytes(b"<?xml version='1.0'?><Error/>" + b" " * 2000))
        self.assertFalse(b2b.is_valid_pdf_bytes(b""))
        self.assertFalse(b2b.is_valid_pdf_bytes(None))

    def test_packaging_option_matching(self):
        opts = [
            {"value": "Select", "label": "Select"},
            {"value": "box_99", "label": "  nonfcpackaging   material  "},
        ]
        self.assertEqual(b2b.match_packaging_option_value(opts, "NonFCPackaging Material"), "box_99")
        self.assertIsNone(b2b.match_packaging_option_value([{"value": "Select", "label": "Select"}], "NonFCPackaging Material"))

    def test_false_negative_save_polling_succeeds_without_double_save(self):
        attempts = []

        def fake_verify(_pg, oid):
            attempts.append(oid)
            if len(attempts) < 3:
                return {"order_id": oid, "awb": ""}
            return {"order_id": oid, "awb": "111616776797", "shipping_date": "2026-12-28"}

        res = b2b.poll_searchdetails_for_awb(
            None,
            "848826T5FC237D",
            delays=(0, 0, 0, 0),
            verify_fn=fake_verify,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(res.get("awb"), "111616776797")
        self.assertEqual(len(attempts), 3)

    def test_monotonic_state_never_downgrades(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "fc_b2b_state.json"
            state = b2b.load_b2b_state(sp)
            self.assertEqual(state["848826T5FC237D"]["state"], "tspl_queued")
            b2b.update_b2b_state(state, "848826T5FC237D", "pending", state_path=sp)
            self.assertEqual(state["848826T5FC237D"]["state"], "tspl_queued")
            b2b.update_b2b_state(state, "TESTORDER1234", "shipment_created", awb="999000111", state_path=sp)
            b2b.update_b2b_state(state, "TESTORDER1234", "pending", state_path=sp)
            self.assertEqual(state["TESTORDER1234"]["state"], "shipment_created")
            self.assertEqual(state["TESTORDER1234"]["awb"], "999000111")

    def test_strict_idempotency_noop_for_seeded_order(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "fc_b2b_state.json"
            res = b2b.process_pending_firstcry_b2b_orders(
                target_order_ids=["W848826T5FC237D1"],
                state_path=sp,
                slips_root=Path(td),
            )
            self.assertEqual(res["processed"], [])
            self.assertEqual(res["failed"], [])
            self.assertIn("848826T5FC237D:already_queued", res["skipped"])

    def test_has_existing_b2b_pdfs_detects_to_print_and_printed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tp = root / "2026-12-28" / "TO_PRINT"
            tp.mkdir(parents=True)
            pdf = tp / "FC_2130_Labels1_848826T5FC237D.pdf"
            pdf.write_bytes(b"%PDF-1.4\n" + b"x" * 1500)
            found = b2b.has_existing_b2b_pdfs("848826T5FC237D", slips_root=root, days_back=2)
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].endswith("848826T5FC237D.pdf"))

    def test_platform_fallback_signature_and_fc_routing(self):
        sig = inspect.signature(pf.run_platform_fallback)
        self.assertIn("batch_name", sig.parameters)
        self.assertIn("error_reason", sig.parameters)

        fake_b2b_res = {
            "processed": [{"order_id": "NEWORDER99999", "awb": "111616779999"}],
            "resumed": [],
            "notified_multi": [],
            "failed": [],
            "skipped": [],
            "saved_paths": ["FC_2130_Labels1_NEWORDER99999.pdf"],
        }
        with patch.object(b2b, "process_pending_firstcry_b2b_orders", return_value=fake_b2b_res), \
             patch.object(pf, "_get_supabase_client", return_value=None):
            out = pf.run_platform_fallback(
                channel="FC",
                batch_name="24816999",
                order_ids=["NEWORDER99999"],
                error_reason="partial_mismatch",
            )
        self.assertFalse(out["escalated"])
        self.assertEqual(out["saved_paths"], ["FC_2130_Labels1_NEWORDER99999.pdf"])
        self.assertEqual(out["recovered_files"], ["FC_2130_Labels1_NEWORDER99999.pdf"])

    def test_batch_coverage_suppresses_alert_for_24816058_without_browser(self):
        with patch.object(b2b, "process_pending_firstcry_b2b_orders") as mock_proc, \
             patch.object(pf, "send_ntfy_card") as mock_ntfy, \
             patch.object(pf, "record_attention") as mock_att, \
             patch.object(pf, "_get_supabase_client", return_value=None):
            out = pf.run_platform_fallback(
                channel="FC",
                batch_name="24816058",
                order_ids=[],
                error_reason="partial_mismatch:1lbl_2inv_of_2",
                missing_count=1,
            )
        mock_proc.assert_not_called()
        mock_ntfy.assert_not_called()
        mock_att.assert_not_called()
        self.assertTrue(out.get("already_covered"))
        self.assertEqual(out.get("status"), "ok")
        self.assertFalse(out.get("escalated"))

    def test_unrelated_fc_batch_still_fires_fallback_alert(self):
        empty_b2b = {
            "processed": [],
            "resumed": [],
            "notified_multi": [],
            "failed": [],
            "skipped": [],
            "saved_paths": [],
        }
        with patch.object(b2b, "process_pending_firstcry_b2b_orders", return_value=empty_b2b), \
             patch.object(pf, "send_ntfy_card") as mock_ntfy, \
             patch.object(pf, "record_attention") as mock_att, \
             patch.object(pf, "_get_supabase_client", return_value=None):
            out = pf.run_platform_fallback(
                channel="FC",
                batch_name="99999999",
                order_ids=[],
                error_reason="partial_mismatch:1lbl_2inv_of_2",
                missing_count=1,
            )
        self.assertTrue(out.get("escalated"))
        mock_att.assert_called_once()
        mock_ntfy.assert_called_once()

    def test_ops_worker_existing_slot_initialized_before_branch(self):
        src = (SCRAPER_DIR / "ops_worker.py").read_text(encoding="utf-8")
        idx_init = src.find("existing_slot = None")
        idx_branch = src.find("if inserted_chain:")
        self.assertGreater(idx_init, 0, "existing_slot must be initialized before if inserted_chain:")
        self.assertLess(idx_init, idx_branch)


if __name__ == "__main__":
    unittest.main()

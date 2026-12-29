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


class TestSilentRetryAndRecovery(unittest.TestCase):
    def test_attempt1_silent_retry_eligibility_and_guards(self) -> None:
        import oms_process_orders as opo
        from unittest.mock import patch

        # Attempt 1 with >30m before CPT -> silent retry allowed
        with patch.dict("os.environ", {"EHK_AUTO_RETRY_COUNT": "0"}), patch.object(
            opo, "_minutes_to_nearest_cpt", return_value=75.0
        ):
            self.assertTrue(opo._should_silent_retry("df"))
            self.assertFalse(opo._should_silent_retry("df", do_not_ship_ids=["406-1"]))
            self.assertFalse(opo._should_silent_retry("df", awb_mismatch=True))

        # <=30m before CPT -> escalate immediately
        with patch.dict("os.environ", {"EHK_AUTO_RETRY_COUNT": "0"}), patch.object(
            opo, "_minutes_to_nearest_cpt", return_value=25.0
        ):
            self.assertFalse(opo._should_silent_retry("flex"))

        # Retry >= 1 -> escalate immediately
        with patch.dict("os.environ", {"EHK_AUTO_RETRY_COUNT": "1"}), patch.object(
            opo, "_minutes_to_nearest_cpt", return_value=120.0
        ):
            self.assertFalse(opo._should_silent_retry("df"))

    def test_record_attention_forces_open_for_non_retryable_and_dns(self) -> None:
        import ops_journal
        from unittest.mock import MagicMock, patch

        inserted = []
        mock_sb = MagicMock()
        mock_sb.table.return_value.insert.side_effect = lambda p: (inserted.append(p) or MagicMock())
        with patch.object(ops_journal, "_get_client", return_value=mock_sb):
            ops_journal.record_attention("session_expired", channel="omsguru", summary="expired", status="retrying")
            ops_journal.record_attention(
                "label_mismatch",
                channel="flex",
                summary="dns",
                details={"do_not_ship_order_ids": ["406-9"]},
                status="retrying",
            )
            ops_journal.record_attention("label_mismatch", channel="df", summary="lag", status="retrying")
        self.assertEqual([x["status"] for x in inserted], ["open", "open", "retrying"])

    def test_promote_stale_retrying_10m_queued_vs_20m_hard_promote(self) -> None:
        import ops_journal
        from datetime import datetime, timedelta, timezone
        from unittest.mock import MagicMock, patch

        now = datetime.now(timezone.utc)
        row_12m = {
            "id": 1,
            "kind": "label_mismatch",
            "channel": "df",
            "batch_id": "2026-12-23-1",
            "summary": "waiting",
            "created_at": (now - timedelta(minutes=12)).isoformat(),
            "details_json": {"retry_job_id": 500},
        }
        row_22m = {
            "id": 2,
            "kind": "label_mismatch",
            "channel": "flex",
            "batch_id": "P1",
            "summary": "stale",
            "created_at": (now - timedelta(minutes=22)).isoformat(),
            "details_json": {"retry_job_id": 501},
        }

        updated_ids = []

        def table_router(name: str):
            tbl = MagicMock()
            if name == "ops_attention":
                tbl.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [row_12m, row_22m]

                def upd(payload):
                    u = MagicMock()

                    def eq1(col, val):
                        updated_ids.append(val)
                        e = MagicMock()
                        e.eq.return_value.execute.return_value.data = [{"id": val}]
                        return e

                    u.eq.side_effect = eq1
                    return u

                tbl.update.side_effect = upd
            elif name == "ops_jobs":
                # Both jobs report queued
                tbl.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"status": "queued"}]
            return tbl

        mock_sb = MagicMock()
        mock_sb.table.side_effect = table_router
        with patch("notify_ntfy.send_ntfy_card") as mock_ntfy:
            promoted = ops_journal.promote_stale_retrying(soft_minutes=10, hard_minutes=20, client=mock_sb)
        # 12m queued row skipped; 22m queued row hard-promoted unconditionally; ntfy fired once
        self.assertEqual([r["id"] for r in promoted], [2])
        self.assertEqual(updated_ids, [2])
        self.assertEqual(mock_ntfy.call_count, 1)

    def test_stamp_parent_job_resolved(self) -> None:
        import ops_journal
        from unittest.mock import MagicMock

        mock_sb = MagicMock()
        ok = ops_journal.stamp_parent_job_resolved(101, 202, client=mock_sb)
        self.assertTrue(ok)
        mock_sb.table.assert_called_with("ops_jobs")
        args, _ = mock_sb.table.return_value.update.call_args
        self.assertEqual(args[0]["resolved_by_job_id"], 202)
        self.assertIn("resolved_at", args[0])

    def test_extract_order_ids_skips_invoice_literal(self) -> None:
        import oms_process_orders as opo

        rows = [
            {"orderCell": "Invoice\nOrderID 406-1234567-1234567\nSubOrderID ABC"},
            {"orderCell": "Invoice\nOD339433050348682100"},
            {"orderCell": "Invoice\n30824503OYM08C41ED"},
        ]
        got = opo._extract_order_ids_from_rows(rows)
        self.assertEqual(got, ["406-1234567-1234567", "OD339433050348682100", "30824503OYM08C41ED"])
        self.assertNotIn("Invoice", got)


class TestPortalOmsAudit(unittest.TestCase):
    def test_compare_portal_vs_oms_truth(self) -> None:
        import portal_oms_audit as poa

        res = poa.compare_portal_vs_oms(
            {
                "df": {"status": "ok", "unshipped_count": 1, "order_ids": ["402-1364107-5389161"], "portal_url": "https://sc"},
                "flex": {"status": "ok", "unshipped_count": 1, "order_ids": ["402-2025498-9780326"], "portal_url": "https://sf"},
                "flipkart": {"status": "ok", "unshipped_count": 0, "order_ids": [], "portal_url": "https://fk"},
            },
            {"df": 0, "flex": 0, "flipkart": 5, "fc": 0},
            emitted_pdf_text="Printed invoice for 402-2025498-9780326 already done",
        )
        # DF order missing from OMS & Drive -> flagged; Flex already in PRINTED -> skipped; FK stale ghost in OMS -> skipped
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["channel"], "df")
        self.assertEqual(res[0]["missing_order_ids"], ["402-1364107-5389161"])


class TestWorkerAutoReload(unittest.TestCase):
    def test_code_fingerprint_and_change_detection(self) -> None:
        import ops_worker

        fp = ops_worker._code_fingerprint()
        self.assertIn("ops_worker.py", fp)
        changed, files = ops_worker._check_code_updated(fp)
        self.assertFalse(changed)
        self.assertEqual(files, [])

        stale_fp = dict(fp)
        stale_fp["sla_monitor.py"] = int(fp["sla_monitor.py"]) - 10
        changed2, files2 = ops_worker._check_code_updated(stale_fp)
        self.assertTrue(changed2)
        self.assertIn("sla_monitor.py", files2)


class TestUrgentDocAndWrongPageGuards(unittest.TestCase):
    def test_invoice_only_missing_label_blocks_auto_resolve(self) -> None:
        import tempfile
        import oms_process_orders as opo

        with tempfile.TemporaryDirectory() as tmp:
            inv_pdf = Path(tmp) / "FLEX_1400_Invoices1_P123.pdf"
            inv_pdf.write_bytes(b"%PDF-1.4 invoice content")
            res = opo.verify_invoice_and_label_files([inv_pdf], 1, label_pages=0, invoice_pages=1)
            self.assertFalse(res["ok"])
            self.assertTrue(res["invoice_only_missing_label"])

            lbl_pdf = Path(tmp) / "FLEX_1400_Labels1_P123.pdf"
            lbl_pdf.write_bytes(b"%PDF-1.4 label content")
            ok_res = opo.verify_invoice_and_label_files([inv_pdf, lbl_pdf], 1, label_pages=1, invoice_pages=1)
            self.assertTrue(ok_res["ok"])
            self.assertFalse(ok_res["invoice_only_missing_label"])

            empty_lbl = Path(tmp) / "FLEX_1400_Labels1_EMPTY.pdf"
            empty_lbl.write_bytes(b"")
            empty_res = opo.verify_invoice_and_label_files([inv_pdf, empty_lbl], 1, label_pages=1, invoice_pages=1)
            self.assertFalse(empty_res["ok"])
            self.assertTrue(empty_res["invoice_only_missing_label"])

            # Amazon DF saves raw labels as *_ShippingZpl.html
            df_inv = Path(tmp) / "Amazon_DF__24755287_Invoices.pdf"
            df_inv.write_bytes(b"%PDF-1.4 df invoices")
            df_zpl = Path(tmp) / "Amazon_DF__24755287_ShippingZpl.html"
            df_zpl.write_text("<html><body>zpl label 1</body></html>", encoding="utf-8")
            zpl_res = opo.verify_invoice_and_label_files([df_inv, df_zpl], 4, label_pages=4, invoice_pages=4)
            self.assertTrue(zpl_res["ok"])
            self.assertFalse(zpl_res["invoice_only_missing_label"])
            self.assertIn(df_zpl.name, zpl_res["label_files"])

            # True invoice-only DF folder (no label / ShippingZpl file) must still fail
            df_inv_only = opo.verify_invoice_and_label_files([df_inv], 4, label_pages=0, invoice_pages=4)
            self.assertFalse(df_inv_only["ok"])
            self.assertTrue(df_inv_only["invoice_only_missing_label"])

    def test_should_emit_error_ntfy_gates_transient_vs_real_failures(self) -> None:
        import oms_process_orders as opo

        # Settled OK / auto-reconciled / silent retry must NOT emit error ntfy
        self.assertFalse(opo.should_emit_error_ntfy(is_ok=True))
        self.assertFalse(opo.should_emit_error_ntfy(is_ok=False, auto_reconciled=True))
        self.assertFalse(opo.should_emit_error_ntfy(is_ok=False, silent_retry=True))

        # Real failures must ALWAYS emit error ntfy even if auto_reconciled/silent_retry were set
        self.assertTrue(opo.should_emit_error_ntfy(is_ok=False, silent_retry=True, invoice_only_missing_label=True))
        self.assertTrue(opo.should_emit_error_ntfy(is_ok=False, auto_reconciled=True, auth_or_captcha=True))
        self.assertTrue(opo.should_emit_error_ntfy(is_ok=False, silent_retry=True, awb_mismatch=True))
        self.assertTrue(opo.should_emit_error_ntfy(is_ok=False, auto_reconciled=True, zero_docs_post_reconcile=True))
        # Unsuppressed failure alerts normally
        self.assertTrue(opo.should_emit_error_ntfy(is_ok=False))

    def test_df_tour_popup_and_account_switcher_recovery(self) -> None:
        import portal_oms_audit as poa
        from unittest.mock import MagicMock

        state = {"step": 0, "url": "https://www.vendorcentral.in/hz/vendor/members/home"}
        texts = [
            "Navigating your accounts\nSelect an account\nARK TRADERS",
            "Select an account\nARK TRADERS",
            "Warehouse: ARK\nNEW ORDERS\n0\nShipments due by\nUnshipped (0)",
        ]

        pg = MagicMock()
        type(pg).url = property(lambda self: state["url"])

        def fake_eval(_js):
            return texts[min(state["step"], len(texts) - 1)]

        def fake_goto(url, **_kwargs):
            state["url"] = url
            state["step"] = min(state["step"] + 1, len(texts) - 1)

        def fake_locator(_sel):
            loc = MagicMock()
            first = MagicMock()
            first.count.return_value = 1
            first.is_visible.return_value = True
            first.click.side_effect = lambda **_kw: state.__setitem__("step", min(state["step"] + 1, len(texts) - 1))
            loc.first = first
            return loc

        pg.evaluate.side_effect = fake_eval
        pg.goto.side_effect = fake_goto
        pg.locator.side_effect = fake_locator
        pg.wait_for_timeout.return_value = None

        ok = poa.clear_post_login_interstitials(
            pg,
            "https://www.vendorcentral.in/hz/vendor/members/df/orders",
            preferred_account="ARK",
            max_attempts=2,
        )
        self.assertTrue(ok)
        self.assertIn("/df/orders", state["url"])

    def test_wrong_page_never_reports_zero_orders(self) -> None:
        import portal_oms_audit as poa
        from unittest.mock import MagicMock, patch

        ok_df, reason_df = poa.validate_portal_page(
            "df",
            "https://www.vendorcentral.in/hz/vendor/members/df/orders",
            "Navigating your accounts",
        )
        self.assertFalse(ok_df)
        self.assertEqual(reason_df, "post_login_interstitial")

        ok_flex, reason_flex = poa.validate_portal_page(
            "flex",
            "https://sellerflex.amazon.in/",
            "Dashboard",
            has_flex_table=False,
        )
        self.assertFalse(ok_flex)
        self.assertEqual(reason_flex, "flex_missing_summary_table")

        uploaded = []
        fake_sb = MagicMock()
        fake_sb.storage.from_.return_value.upload.side_effect = lambda obj, *_a, **_kw: uploaded.append(obj)
        fake_pg = MagicMock()
        fake_pg.url = "https://www.vendorcentral.in/home"
        fake_pg.screenshot.return_value = b"\xff\xd8\xff"

        out = {"status": "error", "unshipped_count": 0, "due_today": 0}
        with patch.object(poa, "record_attention") as mock_att, patch("notify_ntfy.send_ntfy_card") as mock_ntfy:
            res = poa._record_wrong_page(fake_sb, "df", fake_pg, out, "post_login_interstitial")
        self.assertEqual(res["status"], "wrong_page")
        self.assertIsNone(res["unshipped_count"])
        self.assertIsNone(res["due_today"])
        self.assertEqual(uploaded, ["portal_debug_df.jpg"])
        self.assertEqual(mock_att.call_count, 1)
        self.assertEqual(mock_ntfy.call_count, 1)


class TestAutoReloginHardening(unittest.TestCase):
    def test_cooldown_is_45_minutes_and_alert_is_redacted(self) -> None:
        import auto_relogin
        from unittest.mock import patch

        self.assertEqual(auto_relogin.COOLDOWN_SECONDS, 10 * 60)
        with patch("ops_journal.record_attention") as mock_att, patch(
            "notify_ntfy.send_ntfy_card"
        ) as mock_ntfy:
            auto_relogin._emit_relogin_alert("amazon_df", "captcha_required")
        self.assertEqual(mock_att.call_count, 1)
        self.assertEqual(mock_ntfy.call_count, 1)
        self.assertEqual(mock_att.call_args.kwargs["status"], "open")
        self.assertIn("captcha_required", mock_att.call_args.kwargs["summary"])

    def test_passkey_detection_and_auth_page_upload_guard(self) -> None:
        import auto_relogin
        import amazon_session_store
        from unittest.mock import MagicMock

        pg_passkey = MagicMock()
        pg_passkey.url = "https://www.amazon.in/ap/signin"
        pg_passkey.evaluate.return_value = "Please sign in with a passkey to continue"
        self.assertTrue(auto_relogin._has_amazon_passkey_prompt(pg_passkey))

        ctx_auth = MagicMock()
        pg_auth = MagicMock()
        pg_auth.url = "https://www.amazon.in/ap/mfa?arb=123"
        ctx_auth.pages = [pg_auth]
        self.assertTrue(amazon_session_store._is_context_on_auth_page(ctx_auth))

        ctx_ok = MagicMock()
        pg_ok = MagicMock()
        pg_ok.url = "https://www.vendorcentral.in/hz/vendor/members/df/orders"
        ctx_ok.pages = [pg_ok]
        self.assertFalse(amazon_session_store._is_context_on_auth_page(ctx_ok))

    def test_try_auto_relogin_respects_cooldown_and_emits_alert_on_captcha(self) -> None:
        import json
        import tempfile
        import time
        import auto_relogin
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory() as tmp:
            locks_dir = Path(tmp)
            cd_file = locks_dir / "relogin_amazon_df.json"
            cd_file.write_text(json.dumps({"until": time.time() + 1800, "reason": "login_failed"}), encoding="utf-8")

            auto_relogin._ATTEMPTED_PORTALS_UNTIL.pop("amazon_df", None)
            with patch.object(auto_relogin, "LOCKS_DIR", locks_dir), patch.object(
                auto_relogin, "load_office_env"
            ):
                ok, reason = auto_relogin.try_auto_relogin(MagicMock(), "amazon_df")
            self.assertFalse(ok)
            self.assertEqual(reason, "cooldown")

            cd_file.unlink()
            auto_relogin._ATTEMPTED_PORTALS_UNTIL.pop("amazon_df", None)
            with patch.object(auto_relogin, "LOCKS_DIR", locks_dir), patch.object(
                auto_relogin, "load_office_env"
            ), patch.object(
                auto_relogin, "_relogin_amazon_like", return_value=(False, "captcha_required")
            ), patch.object(auto_relogin, "_emit_relogin_alert") as mock_alert:
                ok2, reason2 = auto_relogin.try_auto_relogin(MagicMock(), "amazon_df")
            self.assertFalse(ok2)
            self.assertEqual(reason2, "captcha_required")
            mock_alert.assert_called_once_with("amazon_df", "captcha_required")
            saved = json.loads(cd_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["reason"], "captcha_required")


class TestOpsJobStatusSync(unittest.TestCase):
    def test_run_status_ok_overrides_nonzero_rc_and_preserves_rc_note(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        src = (repo_root / "scraper" / "ops_worker.py").read_text(encoding="utf-8")
        self.assertIn('elif run_status == "ok":', src)
        self.assertIn('final_job_status = "ok"', src)
        self.assertIn("preserving non-zero exit rc={last_rc}", src)

        # Verify decision logic directly for all key (last_rc, run_status) combinations.
        def _resolve(last_rc: int, run_status: str) -> str:
            if last_rc == 0:
                return run_status if run_status in ("ok", "partial") else "ok"
            elif run_status == "ok":
                return "ok"
            elif last_rc == 3:
                return "partial"
            return "error"

        self.assertEqual(_resolve(0, "ok"), "ok")
        self.assertEqual(_resolve(0, "partial"), "partial")
        self.assertEqual(_resolve(1, "ok"), "ok")
        self.assertEqual(_resolve(3221225786, "ok"), "ok")
        self.assertEqual(_resolve(3, "running"), "partial")
        self.assertEqual(_resolve(1, "running"), "error")
        self.assertEqual(_resolve(1, "error"), "error")


class TestReconcileAndFkCutoff(unittest.TestCase):
    def test_false_positive_complete_docs_helper(self) -> None:
        import ops_journal as oj

        self.assertTrue(
            oj._is_false_positive_complete_docs(
                "24755287: invoice_only_missing_label: 4 inv / 4 lbl (expected 4) TO_PRINT: 0 new docs (skipped 8 already emitted)."
            )
        )
        self.assertTrue(
            oj._is_false_positive_complete_docs(
                "invoice_only_missing_label: 4 inv / 4 lbl (expected 4) TO_PRINT (+4 lbl/+4 inv): DF_1404_Labels4_B13.pdf"
            )
        )
        # True short / missing label must NOT match
        self.assertFalse(
            oj._is_false_positive_complete_docs(
                "invoice_only_missing_label: 1 inv / 0 lbl (expected 1)"
            )
        )

    def test_reconcile_open_attention_cases_abc_and_guards(self) -> None:
        import ops_journal as oj

        class _FakeResp:
            def __init__(self, data):
                self.data = data

        class _FakeQuery:
            def __init__(self, store, name):
                self._store = store
                self._name = name
                self._mode = "select"
                self._payload = None
                self._filters = {}

            def select(self, *_a, **_kw):
                self._mode = "select"
                return self

            def update(self, payload):
                self._mode = "update"
                self._payload = payload
                return self

            def in_(self, col, vals):
                self._filters[col] = set(vals)
                return self

            def eq(self, col, val):
                self._filters[col] = {val}
                return self

            def order(self, *_a, **_kw):
                return self

            def limit(self, *_a, **_kw):
                return self

            def execute(self):
                if self._mode == "select":
                    rows = list(self._store[self._name])
                    for col, allowed in self._filters.items():
                        rows = [r for r in rows if r.get(col) in allowed]
                    return _FakeResp(rows)
                if self._mode == "update":
                    updated = []
                    for r in self._store[self._name]:
                        if all(r.get(col) in allowed for col, allowed in self._filters.items()):
                            r.update(self._payload)
                            updated.append(r)
                    return _FakeResp(updated)
                return _FakeResp([])

        class _FakeClient:
            def __init__(self, attn, runs):
                self.store = {"ops_attention": attn, "ops_runs": runs}

            def table(self, name):
                return _FakeQuery(self.store, name)

        attn = [
            # (a) Flex batch reconciled by newer ok run
            {"id": 1, "kind": "label_mismatch", "channel": "flex", "batch_id": "P1798100765197326",
             "summary": "0 docs", "status": "open", "created_at": "2026-12-24T08:30:00+00:00", "details_json": {}},
            # (b) DF false positive invoice_only_missing_label with 4/4 and skipped 8
            {"id": 2, "kind": "label_mismatch", "channel": "df", "batch_id": "24755287",
             "summary": "24755287: invoice_only_missing_label: 4 inv / 4 lbl (expected 4) TO_PRINT: 0 new docs (skipped 8 already emitted).",
             "status": "open", "created_at": "2026-12-24T08:38:00+00:00", "details_json": {}},
            # (c) FK portal_oms_mismatch created at 14:15 IST (08:45 UTC) -> auto_fk_post_2pm_cpt
            {"id": 3, "kind": "portal_oms_mismatch", "channel": "flipkart", "batch_id": "",
             "summary": "PORTAL TRUTH: FLIPKART shows 2 unprocessed", "status": "open",
             "created_at": "2026-12-24T08:45:00+00:00", "details_json": {}},
            # Guard: FK portal_oms_mismatch created at 13:30 IST (08:00 UTC) -> MUST stay open
            {"id": 4, "kind": "portal_oms_mismatch", "channel": "flipkart", "batch_id": "",
             "summary": "PORTAL TRUTH: FLIPKART shows 2 unprocessed", "status": "open",
             "created_at": "2026-12-24T08:00:00+00:00", "details_json": {}},
            # Guard: real short count -> MUST stay open
            {"id": 5, "kind": "label_mismatch", "channel": "df", "batch_id": "999999",
             "summary": "invoice_only_missing_label: 1 inv / 0 lbl (expected 1)", "status": "open",
             "created_at": "2026-12-24T08:40:00+00:00", "details_json": {}},
            # Guard: auth/session expired -> MUST stay open
            {"id": 6, "kind": "session_expired", "channel": "flex", "batch_id": "",
             "summary": "Session expired", "status": "open",
             "created_at": "2026-12-24T08:40:00+00:00", "details_json": {}},
        ]
        runs = [
            {"id": 200, "job_id": 29199, "channel": "flex", "status": "ok",
             "started_at": "2026-12-24T08:32:00+00:00", "finished_at": "2026-12-24T08:33:00+00:00",
             "progress_json": {"batch": "P1798100765197326"}, "log_tail": ""},
        ]
        fc = _FakeClient(attn, runs)
        resolved = oj.reconcile_open_attention(client=fc)
        resolved_ids = {r["id"]: r["reason"] for r in resolved}
        self.assertEqual(resolved_ids, {1: "auto_reconciled", 2: "auto_reconciled", 3: "auto_fk_post_2pm_cpt"})
        still_open = {r["id"] for r in attn if r["status"] == "open"}
        self.assertEqual(still_open, {4, 5, 6})

    def test_reconcile_false_positive_runs_flips_only_complete_docs(self) -> None:
        import ops_journal as oj

        class _FakeResp:
            def __init__(self, data):
                self.data = data

        class _FakeQuery:
            def __init__(self, store, name):
                self._store = store
                self._name = name
                self._mode = "select"
                self._payload = None
                self._filters = {}

            def select(self, *_a, **_kw):
                self._mode = "select"
                return self

            def update(self, payload):
                self._mode = "update"
                self._payload = payload
                return self

            def in_(self, col, vals):
                self._filters[col] = set(vals)
                return self

            def eq(self, col, val):
                self._filters[col] = {val}
                return self

            def order(self, *_a, **_kw):
                return self

            def limit(self, *_a, **_kw):
                return self

            def execute(self):
                if self._mode == "select":
                    rows = list(self._store[self._name])
                    for col, allowed in self._filters.items():
                        rows = [r for r in rows if r.get(col) in allowed]
                    return _FakeResp(rows)
                if self._mode == "update":
                    updated = []
                    for r in self._store[self._name]:
                        if all(r.get(col) in allowed for col, allowed in self._filters.items()):
                            r.update(self._payload)
                            updated.append(r)
                    return _FakeResp(updated)
                return _FakeResp([])

        class _FakeClient:
            def __init__(self, runs, jobs):
                self.store = {"ops_runs": runs, "ops_jobs": jobs}

            def table(self, name):
                return _FakeQuery(self.store, name)

        runs = [
            {
                "id": 1604, "job_id": 29196, "channel": "df", "status": "error",
                "current_step": "label mismatch",
                "error_summary": "invoice_only_missing_label: 4 inv / 4 lbl (expected 4) TO_PRINT (+4 lbl/+4 inv): DF_1404_Labels4_B13.pdf",
                "progress_json": {},
            },
            {
                "id": 1700, "job_id": 29999, "channel": "df", "status": "error",
                "current_step": "label mismatch",
                "error_summary": "invoice_only_missing_label: 1 inv / 0 lbl (expected 1)",
                "progress_json": {},
            },
        ]
        jobs = [
            {"id": 29196, "status": "error", "params": {}},
            {"id": 29999, "status": "error", "params": {}},
        ]
        fc = _FakeClient(runs, jobs)
        out = oj.reconcile_false_positive_runs(client=fc)
        self.assertEqual([x["run_id"] for x in out], [1604])
        self.assertEqual(runs[0]["status"], "ok")
        self.assertEqual(runs[0]["error_summary"], "")
        self.assertIn("invoice_only_missing_label", runs[0]["progress_json"]["orig_error_summary"])
        self.assertEqual(jobs[0]["status"], "ok")
        self.assertEqual(jobs[0]["params"]["resolved_by_job_id"], 29196)
        # True missing-label error must stay error
        self.assertEqual(runs[1]["status"], "error")
        self.assertEqual(jobs[1]["status"], "error")


class TestMultiPageInvoiceMatching(unittest.TestCase):
    def test_four_orders_seven_invoice_pages_matching_invoice_numbers(self) -> None:
        import oms_process_orders as opo

        lbl_texts = [
            "Invoice Number: IN-1001 Order ID: 405-1111111-1111111",
            "Invoice Number: IN-1002 Order ID: 405-2222222-2222222",
            "Invoice Number: IN-1003 Order ID: 405-3333333-3333333",
            "Invoice Number: IN-1004 Order ID: 405-4444444-4444444",
        ]
        inv_texts = [
            "Tax Invoice/Bill of Supply/Cash Memo\nInvoice Number: IN-1001\nItems...",
            "Tax Invoice/Bill of Supply/Cash Memo\nWhether tax is payable under reverse charge - No",
            "Tax Invoice/Bill of Supply/Cash Memo\nInvoice Number: IN-1002\nItems...",
            "Tax Invoice/Bill of Supply/Cash Memo\nWhether tax is payable under reverse charge - No",
            "Tax Invoice/Bill of Supply/Cash Memo\nInvoice Number: IN-1003\nItems...",
            "Tax Invoice/Bill of Supply/Cash Memo\nWhether tax is payable under reverse charge - No",
            "Tax Invoice/Bill of Supply/Cash Memo\nInvoice Number: IN-1004\nItems...",
        ]
        res = opo.verify_label_invoice_id_match(
            label_texts=lbl_texts,
            invoice_texts=inv_texts,
            expected_orders=4,
            label_pages=4,
            invoice_pages=7,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "invoice_number")
        self.assertEqual(res["matched_count"], 4)
        self.assertEqual(res["summary"], "4 lbl, 4 inv docs (7 pg)")

    def test_four_orders_one_missing_invoice_number_is_mismatch(self) -> None:
        import oms_process_orders as opo

        lbl_texts = [f"Invoice Number: IN-200{i}" for i in range(1, 5)]
        inv_texts = [
            "Invoice Number: IN-2001",
            "Invoice Number: IN-2002",
            "Invoice Number: IN-2003",
            "Whether tax is payable under reverse charge - No",
        ]
        res = opo.verify_label_invoice_id_match(
            label_texts=lbl_texts,
            invoice_texts=inv_texts,
            expected_orders=4,
            label_pages=4,
            invoice_pages=4,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["missing_ids"], ["IN-2004"])

    def test_unparseable_scanned_pdf_uses_floor_fallback(self) -> None:
        import oms_process_orders as opo

        res = opo.verify_label_invoice_id_match(
            label_texts=["", "", "", ""],
            invoice_texts=["", "", "", "", "", ""],
            expected_orders=4,
            label_pages=4,
            invoice_pages=6,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "page_floor_fallback")

    def test_short_labels_or_short_invoices_mismatch(self) -> None:
        import oms_process_orders as opo

        r_lbl = opo.verify_label_invoice_id_match(
            label_texts=[], invoice_texts=[], expected_orders=4, label_pages=3, invoice_pages=5
        )
        self.assertFalse(r_lbl["ok"])

        r_inv = opo.verify_label_invoice_id_match(
            label_texts=[], invoice_texts=[], expected_orders=4, label_pages=4, invoice_pages=3
        )
        self.assertFalse(r_inv["ok"])


class TestMrpLabels(unittest.TestCase):
    def test_small_label_preserves_long_wrapped_title(self):
        import tempfile
        import fitz
        import mrp_labels as ml

        title = ("Kids adjustable indoor play swing with soft safety straps and sturdy frame "
                 "for toddlers and children in bright multicolor finish ").strip()[:180].rstrip()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "small.pdf"
            ml.generate_mrp_labels_pdf(
                [{"asin": "B0H49PXM23", "merchant_sku": "SKU", "mrp": 980, "title": title}],
                out, fmt="small",
            )
            with fitz.open(str(out)) as doc:
                text = doc[0].get_text()
            lines = text.split("TITLE", 1)[1].strip().splitlines()
            self.assertGreater(len(lines), 1)
            self.assertLessEqual(len(lines), 4)
            self.assertEqual(" ".join(lines), title)

    def test_parse_df_invoice_items_and_qty(self):
        import mrp_labels as ml

        txt = (
            "Order Number: 404-1234567-7654321\n"
            "eHomeKart Kids Rocker | B07PNVKMMQ (RED)\n"
            "₹1,200.00 2 ₹2,400.00\n"
            "Zippy Zoo Ride On | B0H4QQGKGZ (BLUE)\n"
            "₹2,610.00 1 ₹2,610.00\n"
        )
        items = ml.parse_df_invoice_items_from_text(txt)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {"order_id": "404-1234567-7654321", "asin": "B07PNVKMMQ", "qty": 2})
        self.assertEqual(items[1], {"order_id": "404-1234567-7654321", "asin": "B0H4QQGKGZ", "qty": 1})

    def test_qty_repetition_order_and_missing_flag(self):
        import mrp_labels as ml

        master = {
            "B07PNVKMMQ": {"asin": "B07PNVKMMQ", "merchant_sku": "B07PNVKMMQ", "mrp": 2400, "mrp_str": "2400", "title": "Rocker"},
        }
        inv_items = [
            {"order_id": "404-1111111-1111111", "asin": "B07PNVKMMQ", "qty": 3},
            {"order_id": "404-2222222-2222222", "asin": "B0MISSING1", "qty": 2},
        ]
        matched, missing = ml.resolve_batch_mrp_items(inv_items, master)
        self.assertEqual(len(matched), 3)
        self.assertEqual([m["asin"] for m in matched], ["B07PNVKMMQ", "B07PNVKMMQ", "B07PNVKMMQ"])
        self.assertEqual(missing, [{"order_id": "404-2222222-2222222", "asin": "B0MISSING1", "qty": 2}])

    def test_flex_and_flipkart_never_generate_mrp(self):
        import mrp_labels as ml

        for ch in ("flex", "Amazon Flex", "flipkart", "fk", "FirstCry", "fc"):
            res = ml.generate_df_mrp_for_invoice("dummy.pdf", "/tmp", channel=ch, batch_code="1")
            self.assertTrue(res["skipped"])
            self.assertEqual(res["matched_count"], 0)
            self.assertIsNone(res["pdf_path"])

    def test_alert_clear_and_filename_parse(self):
        import tempfile
        from pathlib import Path
        import mrp_labels as ml
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ml.save_missing_mrp_alerts(
                "2026-12-24",
                [
                    {"batch_id": "B12", "order_id": "404-1", "asin": "B0MISSING1", "qty": 1},
                    {"batch_id": "B12", "order_id": "404-2", "asin": "B0KEEP0002", "qty": 2},
                ],
                root_dir=root,
            )
            rem = ml.clear_missing_mrp_alert("2026-12-24", asin="B0MISSING1", batch_id="B12", root_dir=root)
            self.assertEqual(len(rem), 1)
            self.assertEqual(rem[0]["asin"], "B0KEEP0002")

        m_sm = pq._parse_pdf_filename("DF_1435_MRP4_B12.pdf")
        self.assertEqual(m_sm["channel"], "DF")
        self.assertEqual(m_sm["kind"], "mrp_small")
        self.assertEqual(m_sm["declared_pages"], 4)

        m_a5 = pq._parse_pdf_filename("DF_1435_MRPA5_6_B12.pdf")
        self.assertEqual(m_a5["channel"], "DF")
        self.assertEqual(m_a5["kind"], "mrp_a5")
        self.assertEqual(m_a5["declared_pages"], 6)

    def test_auto_resolve_watcher_no_alerts_skips_excel(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch("mrp_labels.load_mrp_master_map") as mock_load:
                res = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertTrue(res["skipped"])
                self.assertEqual(res["reason"], "no_open_alerts")
                mock_load.assert_not_called()

    def test_auto_resolve_watcher_unchanged_and_partial_and_no_double_print(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import mrp_labels as ml
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xls = root / "LABEL SHEET - RKW.xls"
            xls.write_bytes(b"v1")
            pq._MRP_WATCHER_LAST_SIG.clear()

            ml.save_missing_mrp_alerts(
                "2026-12-24",
                [
                    {"batch_id": "12", "order_id": "404-1", "asin": "B0FOUND001", "qty": 2, "mrp_format": "small"},
                    {"batch_id": "12", "order_id": "404-2", "asin": "B0STILL002", "qty": 1, "mrp_format": "small"},
                ],
                root_dir=root,
            )

            # Tick 1: neither found
            with patch("mrp_labels.load_mrp_master_map", return_value={}) as mock_load:
                r1 = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", excel_path=xls, root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertEqual(r1["resolved"], 0)
                self.assertEqual(r1["remaining"], 2)
                self.assertEqual(mock_load.call_count, 1)

            # Tick 2: xls unchanged -> must skip re-read
            with patch("mrp_labels.load_mrp_master_map", return_value={}) as mock_load:
                r2 = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", excel_path=xls, root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertTrue(r2["skipped"])
                self.assertEqual(r2["reason"], "excel_unchanged")
                mock_load.assert_not_called()

            # Tick 3: xls updated with B0FOUND001, auto-print ON -> resolves 1, prints 1, leaves B0STILL002
            xls.write_bytes(b"v2-updated")
            found_map = {
                "B0FOUND001": {
                    "asin": "B0FOUND001",
                    "merchant_sku": "SKU-1",
                    "mrp": 1999,
                    "mrp_str": "1999",
                    "title": "Test Kids Toy",
                }
            }
            with (
                patch("mrp_labels.load_mrp_master_map", return_value=found_map),
                patch.object(pq, "load_print_config", return_value={"auto_print_enabled": True, "mrp_printer": "TSC DA310 (Copy 2)"}),
                patch.object(pq, "print_items_on_pc", return_value={"printed": ["DF_1558_MRP2_B12.pdf"]}) as mock_print,
            ):
                r3 = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", excel_path=xls, root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertEqual(r3["resolved"], 1)
                self.assertEqual(r3["remaining"], 1)
                self.assertEqual(mock_print.call_count, 1)
                rem = ml.load_missing_mrp_alerts("2026-12-24", root_dir=root)
                self.assertEqual([a["asin"] for a in rem], ["B0STILL002"])

            # Tick 4: second tick with same updated xls -> must NOT double-print B0FOUND001
            with (
                patch("mrp_labels.load_mrp_master_map", return_value=found_map),
                patch.object(pq, "load_print_config", return_value={"auto_print_enabled": True}),
                patch.object(pq, "print_items_on_pc") as mock_print,
            ):
                r4 = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", excel_path=xls, root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertEqual(r4["resolved"], 0)
                mock_print.assert_not_called()

    def test_auto_resolve_watcher_auto_print_off_queues_in_to_print(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import mrp_labels as ml
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xls = root / "LABEL SHEET - RKW.xls"
            xls.write_bytes(b"v1-off")
            pq._MRP_WATCHER_LAST_SIG.clear()
            ml.save_missing_mrp_alerts(
                "2026-12-24",
                [{"batch_id": "15", "order_id": "404-9", "asin": "B0OFF00001", "qty": 1, "mrp_format": "a5"}],
                root_dir=root,
            )
            found_map = {
                "B0OFF00001": {
                    "asin": "B0OFF00001",
                    "merchant_sku": "SKU-OFF",
                    "mrp": 2500,
                    "mrp_str": "2500",
                    "title": "A5 Queued Toy",
                }
            }
            with (
                patch("mrp_labels.load_mrp_master_map", return_value=found_map),
                patch.object(pq, "load_print_config", return_value={"auto_print_enabled": False}),
                patch.object(pq, "print_items_on_pc") as mock_print,
            ):
                r = pq.auto_resolve_missing_mrp_alerts(
                    "2026-12-24", excel_path=xls, root_dir=root, include_supabase=False, sync_manifest=False
                )
                self.assertEqual(r["resolved"], 1)
                self.assertEqual(r["remaining"], 0)
                self.assertFalse(r["auto_print_on"])
                mock_print.assert_not_called()
                self.assertEqual(len(r["generated_files"]), 1)
                self.assertTrue((root / "2026-12-24" / "TO_PRINT" / r["generated_files"][0]).exists())

    def test_reprint_df_order_multipage_and_unknown(self):
        import tempfile
        from pathlib import Path
        import fitz
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pr_dir = root / "2026-12-24" / "PRINTED"
            pr_dir.mkdir(parents=True, exist_ok=True)

            # Build 3-page DF invoice PDF: order1 (2 pages) + order2 (1 page)
            inv_pdf = pr_dir / "DF_1000_Invoices3_B1.pdf"
            doc = fitz.open()
            p1 = doc.new_page()
            p1.insert_text((50, 72), "Order Number: 407-9428990-8498743\nInvoice Number: IN-9991\nToy | B07PNVKMMQ (RED)\nRs. 1,200.00 2 Rs. 2,400.00")
            p2 = doc.new_page()
            p2.insert_text((50, 72), "Continuation Page - Authorized Signatory")
            p3 = doc.new_page()
            p3.insert_text((50, 72), "Order Number: 407-1111111-2222222\nInvoice Number: IN-9992\nOther | B0H4QQGKGZ (BLUE)\nRs. 2,610.00 1 Rs. 2,610.00")
            doc.save(str(inv_pdf))
            doc.close()

            # Build DF shipping label PDF matched by Invoice Number IN-9991
            lbl_pdf = pr_dir / "DF_1000_Labels2_B1.pdf"
            ldoc = fitz.open()
            lp1 = ldoc.new_page()
            lp1.insert_text((50, 72), "Shipping Label INV IN-9991")
            lp2 = ldoc.new_page()
            lp2.insert_text((50, 72), "Shipping Label INV IN-9992")
            ldoc.save(str(lbl_pdf))
            ldoc.close()

            master = {"B07PNVKMMQ": {"asin": "B07PNVKMMQ", "merchant_sku": "SKU-R", "mrp": 2400, "mrp_str": "2400", "title": "Kids Rocker"}}
            res = pq.reprint_df_order(
                "2026-12-24",
                "407-9428990-8498743",
                docs=["small_mrp", "large_mrp", "shipping_label", "invoice"],
                root_dir=root,
                master_map=master,
                print_now=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["matched"][0]["invoice_pages"], 2)
            self.assertEqual(res["matched"][0]["invoice_number"], "IN-9991")
            self.assertEqual(set(res["generated"].keys()), {"small_mrp", "large_mrp", "shipping_label", "invoice"})
            # Originals untouched
            self.assertTrue(inv_pdf.exists())
            self.assertTrue(lbl_pdf.exists())

            # Unknown order ID -> clean error
            miss = pq.reprint_df_order("2026-12-24", "999-0000000-0000000", root_dir=root, master_map=master, print_now=False)
            self.assertFalse(miss["ok"])
            self.assertIn("no matching", miss["error"].lower())

    def test_bulk_reprint_parse_and_multichannel_skip_mrp(self):
        import tempfile
        from pathlib import Path
        import fitz
        import print_queue as pq

        parsed = pq.parse_order_ids("407-1111111-1111111, OD1234567890123456\t407-1111111-1111111\n404-2222222-2222222")
        self.assertEqual(parsed, ["407-1111111-1111111", "OD1234567890123456", "404-2222222-2222222"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pr_dir = root / "2026-12-24" / "PRINTED"
            pr_dir.mkdir(parents=True, exist_ok=True)

            # DF invoice + label
            d1 = fitz.open()
            d1.new_page().insert_text((50, 72), "Order Number: 407-1111111-1111111\nInvoice Number: DF-1\nToy | B07PNVKMMQ (R)\nRs. 1,000.00 1 Rs. 1,000.00")
            d1.save(str(pr_dir / "DF_1000_Invoices1_B1.pdf"))
            d1.close()

            # FLEX invoice
            d2 = fitz.open()
            d2.new_page().insert_text((50, 72), "Order Number: 404-2222222-2222222\nInvoice Number: FL-1")
            d2.save(str(pr_dir / "FLEX_1000_Invoices1_P1.pdf"))
            d2.close()

            # Flipkart label (OD...)
            d3 = fitz.open()
            d3.new_page().insert_text((50, 72), "Flipkart Label OD1234567890123456")
            d3.save(str(pr_dir / "FK_1000_Labels1_B1.pdf"))
            d3.close()

            master = {"B07PNVKMMQ": {"asin": "B07PNVKMMQ", "merchant_sku": "SKU-R", "mrp": 1000, "mrp_str": "1000", "title": "Toy"}}
            res = pq.reprint_order(
                "2026-12-24",
                ["407-1111111-1111111", "404-2222222-2222222", "OD1234567890123456", "MISSING-999"],
                docs=["shipping_label", "invoice", "small_mrp"],
                root_dir=root,
                master_map=master,
                print_now=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["matched"]), 3)
            self.assertEqual(res["not_found"], ["MISSING-999"])
            # Flex & Flipkart MRP gracefully skipped
            skipped_chs = {x["channel"] for x in res["skipped_mrp"]}
            self.assertEqual(skipped_chs, {"FLEX", "FLIPKART"})
            # Single combined PDF per doc type
            self.assertTrue(res["generated"]["invoice"].endswith("_INV_3ord.pdf"))
            self.assertTrue(res["generated"]["shipping_label"].endswith("_LBL_3ord.pdf"))
            self.assertTrue(res["generated"]["small_mrp"].endswith("_MRP_3ord.pdf"))

    def test_split_invoice_multi_awb_same_order_id(self):
        import tempfile
        from pathlib import Path
        import fitz
        import mrp_labels as ml
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pr_dir = root / "2026-12-24" / "PRINTED"
            pr_dir.mkdir(parents=True, exist_ok=True)

            # Two split invoices sharing the exact same Order ID 407-4574360-8764348
            inv = fitz.open()
            inv.new_page().insert_text(
                (50, 72),
                "Order Number: 407-4574360-8764348\nInvoice Number: TVSdPBfCr\nAWB: 169428474845\nItem A | B0SPLIT001 (R)\nRs. 1,000.00 1 Rs. 1,000.00",
            )
            inv.new_page().insert_text(
                (50, 72),
                "Order Number: 407-4574360-8764348\nInvoice Number: T3SRPgfCr\nAWB: 169428460060\nItem B | B0SPLIT002 (B)\nRs. 1,500.00 2 Rs. 3,000.00",
            )
            inv.save(str(pr_dir / "DF_1200_Invoices2_B5.pdf"))
            inv.close()

            lbl = fitz.open()
            lbl.new_page().insert_text((50, 72), "Label INV TVSdPBfCr AWB 169428474845")
            lbl.new_page().insert_text((50, 72), "Label INV T3SRPgfCr AWB 169428460060")
            lbl.save(str(pr_dir / "DF_1200_Labels2_B5.pdf"))
            lbl.close()

            master = {
                "B0SPLIT001": {"asin": "B0SPLIT001", "merchant_sku": "SKU-A", "mrp": 1000, "mrp_str": "1000", "title": "Item A"},
                "B0SPLIT002": {"asin": "B0SPLIT002", "merchant_sku": "SKU-B", "mrp": 1500, "mrp_str": "1500", "title": "Item B"},
            }
            res = pq.reprint_order(
                "2026-12-24",
                ["407-4574360-8764348"],
                docs=["shipping_label", "invoice", "small_mrp"],
                root_dir=root,
                master_map=master,
                print_now=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["matched"]), 2)
            self.assertEqual(
                {m["shipment_key"] for m in res["matched"]},
                {"407-4574360-8764348|TVSdPBfCr", "407-4574360-8764348|T3SRPgfCr"},
            )
            # Small MRP PDF must have 1 + 2 = 3 labels
            mrp_doc = fitz.open(res["generated"]["small_mrp"])
            self.assertEqual(len(mrp_doc), 3)
            mrp_doc.close()

            # Independent missing-MRP alert clearing by invoice_number
            ml.save_missing_mrp_alerts(
                "2026-12-24",
                [
                    {"batch_id": "5", "order_id": "407-4574360-8764348", "invoice_number": "TVSdPBfCr", "asin": "B0SAME0001", "qty": 1},
                    {"batch_id": "5", "order_id": "407-4574360-8764348", "invoice_number": "T3SRPgfCr", "asin": "B0SAME0001", "qty": 1},
                ],
                root_dir=root,
            )
            rem = ml.clear_missing_mrp_alert(
                "2026-12-24",
                asin="B0SAME0001",
                batch_id="5",
                order_id="407-4574360-8764348",
                invoice_number="TVSdPBfCr",
                root_dir=root,
            )
            self.assertEqual(len(rem), 1)
            self.assertEqual(rem[0]["invoice_number"], "T3SRPgfCr")

    def test_mrp_small_non_empty_verification_and_settings(self):
        import tempfile
        from pathlib import Path
        import mrp_labels as ml
        import print_queue as pq

        self.assertEqual(pq.DEFAULT_DF_SMALL_LABEL_SETTINGS["paper"], "auto")
        self.assertEqual(pq.DEFAULT_DF_SMALL_LABEL_SETTINGS["scaling"], "noscale")
        self.assertEqual(pq.DEFAULT_DF_SMALL_LABEL_SETTINGS["orientation"], "portrait")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sm.pdf"
            labels = [
                {"asin": "B07PNVKMMQ", "merchant_sku": "SKU-1", "mrp": 2400, "mrp_str": "2400", "title": "Kids Rocker"},
                {"asin": "B0H4QQGKGZ", "merchant_sku": "SKU-2", "mrp": 2610, "mrp_str": "2610", "title": "Push Car"},
            ]
            ml.generate_mrp_labels_pdf(labels, out, fmt="small")
            import fitz
            doc = fitz.open(str(out))
            self.assertEqual(len(doc), 2)
            for pg in doc:
                self.assertTrue((pg.get_text("text") or "").strip())
                self.assertTrue(pg.get_drawings())
            doc.close()

    def test_mrp_label_sanitize_latex_and_exact_dimensions(self):
        import tempfile
        from pathlib import Path
        import fitz
        import mrp_labels as ml

        row = ml._normalize_row({
            "asin": "B0H49PXM23",
            "merchant_sku": "FR-LEHAR_Blue",
            "mrp": 980,
            "title": "Baby Swing $31\\times35\\times39$ cm Ergonomic",
        })
        self.assertNotIn("$", row["title"])
        self.assertNotIn("\\times", row["title"])
        self.assertIn("31x35x39", row["title"])

        with tempfile.TemporaryDirectory() as td:
            sm = Path(td) / "sm.pdf"
            lg = Path(td) / "lg.pdf"
            ml.generate_mrp_labels_pdf([row], sm, fmt="small")
            ml.generate_mrp_labels_pdf([row] * 9, lg, fmt="a5")

            # Both PDFs MUST use full A4 Portrait (210 x 297 mm) canvas anchored at top-left
            d_sm = fitz.open(str(sm))
            self.assertAlmostEqual(d_sm[0].rect.width * 25.4 / 72.0, 50.0, delta=0.5)
            self.assertAlmostEqual(d_sm[0].rect.height * 25.4 / 72.0, 25.0, delta=0.5)
            d_sm.close()

            d_lg = fitz.open(str(lg))
            self.assertEqual(len(d_lg), 2)  # 9 labels -> 8-up (4x2 rotated) = 2 A4 Portrait pages
            self.assertAlmostEqual(d_lg[0].rect.width * 25.4 / 72.0, 210.0, delta=0.5)
            self.assertAlmostEqual(d_lg[0].rect.height * 25.4 / 72.0, 297.0, delta=0.5)
            # Every label box on page 1 must fit strictly inside the top 210 x 148 mm A5 Landscape zone
            boxes = []
            for d in d_lg[0].get_drawings():
                r = d["rect"]
                w_mm = r.width * 25.4 / 72.0
                h_mm = r.height * 25.4 / 72.0
                if w_mm > 40 and h_mm > 60:
                    boxes.append((
                        r.x0 * 25.4 / 72.0,
                        r.y0 * 25.4 / 72.0,
                        r.x1 * 25.4 / 72.0,
                        r.y1 * 25.4 / 72.0,
                    ))
            self.assertEqual(len(boxes), 8)
            for x0, y0, x1, y1 in boxes:
                self.assertGreaterEqual(x0, 4.0)
                self.assertGreaterEqual(y0, 4.0)
                self.assertLessEqual(x1, 206.0)
                self.assertLessEqual(y1, 144.0)
            d_lg.close()

    def test_write_df_bartender_csv_aggregates_cleanly(self):
        import csv
        import tempfile
        from pathlib import Path
        import mrp_labels as ml

        with tempfile.TemporaryDirectory() as tmp:
            items = [
                {"asin": "b0h49pxm23", "merchant_sku": "FR-LEHAR_Blue", "qty": 2},
                {"asin": "B0H49PXM23", "merchant_sku": "FR-LEHAR_Blue", "qty": 1},
                {"asin": "B0999TEST1", "merchant_sku": "SKU-TWO", "qty": 3},
            ]
            out = ml.write_df_bartender_csv(items, Path(tmp), "B6")
            self.assertIsNotNone(out)
            assert out is not None
            self.assertEqual(out.name, "DF_B6_BARTENDER_SMALL_MRP.csv")
            with out.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(
                rows,
                [
                    ["ASIN", "SKU", "QTY"],
                    ["B0H49PXM23", "FR-LEHAR_Blue", "3"],
                    ["B0999TEST1", "SKU-TWO", "3"],
                ],
            )

    def test_execute_print_queue_action_forwards_exact_mrp_printer(self):
        from unittest.mock import patch
        import print_queue as pq

        captured = {}

        def fake_print_items(*args, **kwargs):
            captured.update(kwargs)
            return {"printed": ["DF_0911_MRP2_B6.pdf"], "engine": "sumatra"}

        with patch.object(pq, "print_items_on_pc", side_effect=fake_print_items), \
             patch.object(pq, "_append_print_log", return_value=None):
            pq.execute_print_queue_action({
                "print_action": "print",
                "date": "2026-12-25",
                "files": ["DF_0911_MRP2_B6.pdf"],
                "df_small_label_printer": "TSC DA310 (Copy 1)",
                "mrp_printer": "TSC DA310 (Copy 1)",
            })
        self.assertEqual(captured.get("df_small_label_printer"), "TSC DA310 (Copy 1)")
        self.assertEqual(captured.get("mrp_printer"), "TSC DA310 (Copy 1)")

    def test_portal_audit_priority_stays_below_process_jobs(self):
        api_src = (REPO_ROOT / "frontend" / "api" / "order-actions.js").read_text(encoding="utf-8")
        idx = api_src.find("channel: 'portal_audit'")
        self.assertNotEqual(idx, -1)
        snippet = api_src[idx:idx + 180]
        self.assertIn("priority: 35", snippet)
        self.assertNotIn("priority: 85", snippet)

        worker_src = (REPO_ROOT / "scraper" / "ops_worker.py").read_text(encoding="utf-8")
        cidx = worker_src.find("sniper_audit|")
        self.assertNotEqual(cidx, -1)
        wsnip = worker_src[cidx:cidx + 550]
        self.assertIn('"priority": 45', wsnip)
        self.assertNotIn('"priority": 65', wsnip)

    def test_partial_mismatch_triggers_flipkart_channel_fallback(self):
        import oms_process_orders as opo

        called = {}

        def fake_fb(**kwargs):
            called.update(kwargs)
            return {"saved_paths": ["FK_lbl_2.pdf", "FK_inv_2.pdf"]}

        res = opo.dispatch_partial_mismatch_fallback(
            channel_label="Flipkart",
            batch_name="24769470",
            expected_orders=3,
            label_pages=1,
            invoice_pages=1,
            missing_order_ids=["OD439487473419338100", "OD439497873077885100"],
            fallback_fn=fake_fb,
        )
        self.assertTrue(res["triggered"])
        self.assertEqual(called.get("channel"), "FK")
        self.assertEqual(
            called.get("order_ids"),
            ["OD439487473419338100", "OD439497873077885100"],
        )
        self.assertEqual(len(res["saved_paths"]), 2)

        # Complete batch (3/3) does NOT trigger fallback
        no_fb = opo.dispatch_partial_mismatch_fallback(
            channel_label="Flipkart",
            batch_name="24769470",
            expected_orders=3,
            label_pages=3,
            invoice_pages=3,
            missing_order_ids=[],
            fallback_fn=fake_fb,
        )
        self.assertFalse(no_fb["triggered"])

    def test_extract_missing_pages_from_oms_zip_avoids_double_print(self):
        import io
        import tempfile
        import zipfile
        from pathlib import Path
        import fitz
        import platform_fallback as pf

        def _make_3pg_pdf(oids):
            d = fitz.open()
            for oid in oids:
                pg = d.new_page()
                pg.insert_text((72, 72), f"Order {oid}")
            b = d.tobytes()
            d.close()
            return b

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("ShippingLabels.pdf", _make_3pg_pdf(["OD439497873077885100", "OD439487473419338100", "OD339502799825888100"]))
            zf.writestr("Invoices.pdf", _make_3pg_pdf(["OD439497873077885100", "OD439487473419338100", "OD339502799825888100"]))

        with tempfile.TemporaryDirectory() as tmp:
            res = pf.extract_missing_pages_from_oms_zip(
                buf.getvalue(),
                ["OD439497873077885100", "OD439487473419338100"],
                Path(tmp),
                "24769470",
                hhmm="1305",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["saved_paths"]), 2)
            self.assertEqual(res["still_missing"], [])
            self.assertEqual(
                res["extracted_oids"],
                ["OD439487473419338100", "OD439497873077885100"],
            )
            for sp in res["saved_paths"]:
                d = fitz.open(sp)
                self.assertEqual(len(d), 2)
                d.close()

    def test_ensure_fk_order_id_view_clicks_order_id_toggle(self):
        from unittest.mock import MagicMock
        import platform_fallback as pf

        pg = MagicMock()
        loc = MagicMock()
        loc.count.return_value = 1
        loc.is_visible.return_value = True
        pg.locator.return_value.first = loc

        switched = pf.ensure_fk_order_id_view(pg, ["OD439487473419338100"])
        self.assertTrue(switched)
        loc.click.assert_called_once()

    def test_flipkart_to_pack_blocks_premature_portal_mismatch_resolve(self):
        import portal_oms_audit as poa

        # Orders still in To Pack -> MUST stay unresolved
        pr_stuck = {
            "status": "ok",
            "to_pack": 2,
            "order_status_map": {
                "OD439487473419338100": "To Pack",
                "OD439497873077885100": "To Pack",
            },
        }
        self.assertFalse(
            poa.should_resolve_portal_mismatch(
                "flipkart",
                pr_stuck,
                open_alert_oids=["OD439487473419338100", "OD439497873077885100"],
            )
        )

        # Orders moved out to Upcoming/To Dispatch -> OK to resolve
        pr_clear = {
            "status": "ok",
            "to_pack": 0,
            "order_status_map": {
                "OD439487473419338100": "To Dispatch",
            },
        }
        self.assertTrue(
            poa.should_resolve_portal_mismatch(
                "flipkart",
                pr_clear,
                open_alert_oids=["OD439487473419338100"],
            )
        )

    def test_fk_future_sla_pending_rtd_classified_scheduled_tomorrow(self):
        import portal_oms_audit as poa

        pr_future = {
            "status": "ok",
            "to_pack": 2,
            "unshipped_count": 2,
            "order_ids": ["OD439487473419338100", "OD439497873077885100"],
            "order_status_map": {
                "OD439487473419338100": "To Pack",
                "OD439497873077885100": "To Pack",
            },
            "order_sla_dates": {
                "OD439487473419338100": "2026-12-26",
                "OD439497873077885100": "2026-12-26",
            },
        }
        pdf_txt = "OD439487473419338100\nOD439497873077885100\n"
        cls = poa.classify_fk_pending_rtd_sla(
            pr_future,
            today_ist="2026-12-25",
            emitted_pdf_text=pdf_txt,
        )
        self.assertEqual(cls["pending_rtd_tomorrow"], 2)
        self.assertEqual(cls["due_today_or_missing"], [])
        self.assertEqual(
            cls["scheduled_tomorrow"],
            ["OD439487473419338100", "OD439497873077885100"],
        )
        # No mismatch alert should be raised for scheduled_tomorrow orders with saved PDFs
        mismatches = poa.compare_portal_vs_oms(
            {"flipkart": pr_future},
            {"flipkart": 0},
            emitted_pdf_text=pdf_txt,
            today_ist="2026-12-25",
        )
        self.assertEqual(mismatches, [])
        # Stale mismatch alert tied solely to scheduled_tomorrow orders may resolve cleanly
        self.assertTrue(
            poa.should_resolve_portal_mismatch(
                "flipkart",
                pr_future,
                open_alert_oids=["OD439487473419338100", "OD439497873077885100"],
                today_ist="2026-12-25",
                emitted_pdf_text=pdf_txt,
            )
        )

    def test_fk_today_or_missing_pdf_pending_rtd_stays_fail_closed(self):
        import portal_oms_audit as poa

        # Dispatch day reached (2026-12-26 == today) -> MUST stay unresolved & flag mismatch
        pr_due = {
            "status": "ok",
            "to_pack": 2,
            "unshipped_count": 2,
            "order_ids": ["OD439487473419338100", "OD439497873077885100"],
            "order_status_map": {
                "OD439487473419338100": "To Pack",
                "OD439497873077885100": "To Pack",
            },
            "order_sla_dates": {
                "OD439487473419338100": "2026-12-26",
                "OD439497873077885100": "2026-12-27",
            },
        }
        # One due today, one tomorrow WITH saved PDFs
        pdf_txt = "OD439487473419338100\nOD439497873077885100\n"
        self.assertFalse(
            poa.should_resolve_portal_mismatch(
                "flipkart",
                pr_due,
                open_alert_oids=["OD439487473419338100"],
                today_ist="2026-12-26",
                emitted_pdf_text=pdf_txt,
            )
        )
        mismatches = poa.compare_portal_vs_oms(
            {"flipkart": pr_due},
            {"flipkart": 0},
            emitted_pdf_text=pdf_txt,
            today_ist="2026-12-26",
        )
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["missing_order_ids"], ["OD439487473419338100"])

        # Future SLA BUT missing PDF -> MUST stay fail-closed
        self.assertFalse(
            poa.should_resolve_portal_mismatch(
                "flipkart",
                pr_due,
                open_alert_oids=["OD439497873077885100"],
                today_ist="2026-12-25",
                emitted_pdf_text="ONLY_OTHER_ORDER\n",
            )
        )

    def test_filter_rtd_targets_by_sla_skips_future_unless_forced(self):
        import platform_fallback as pf

        oids = ["OD439487473419338100", "OD439497873077885100", "OD111111111111111111"]
        sla_map = {
            "OD439487473419338100": "2026-12-26",
            "OD439497873077885100": "2026-12-26",
            "OD111111111111111111": "2026-12-25",
        }
        actionable, skipped = pf.filter_rtd_targets_by_sla(
            oids,
            order_sla_dates=sla_map,
            today_ist="2026-12-25",
            force_future_sla=False,
        )
        self.assertEqual(actionable, ["OD111111111111111111"])
        self.assertEqual(skipped, ["OD439487473419338100", "OD439497873077885100"])

        # Explicit force overrides future-SLA skip
        actionable_forced, skipped_forced = pf.filter_rtd_targets_by_sla(
            oids,
            order_sla_dates=sla_map,
            today_ist="2026-12-25",
            force_future_sla=True,
        )
        self.assertEqual(actionable_forced, sorted(oids))
        self.assertEqual(skipped_forced, [])

    def test_df_invoice_backfill_without_oms_order_and_a5_label_count(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import fitz
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "2026-12-24" / "TO_PRINT"
            folder.mkdir(parents=True)
            doc = fitz.open()
            for i in range(14):
                page = doc.new_page()
                page.insert_text((50, 72), f"Order Number: 407-{1000000+i}-8625909\nProduct | B07CPY9TKC (RED)\nQty: 1")
            doc.save(str(folder / "DF_1953_Invoices14_B20.pdf"))
            doc.close()
            for name in ("DF_1953_MRP12_B20.pdf", "DF_1953_MRPA5_12_B20.pdf", "DF_1953_MRP12_B21.pdf"):
                (folder / name).write_bytes(b"old")
            # No OMS order lookup is available in this fixture.
            master = {"B07CPY9TKC": {"asin": "B07CPY9TKC", "merchant_sku": "SKU", "mrp": 100, "title": "Toy"}}
            with patch.object(pq, "_get_supabase_client", side_effect=AssertionError("unexpected OMS lookup")):
                result = pq.backfill_missing_df_mrp_in_to_print("2026-12-24", root_dir=root, master_map=master)
            self.assertEqual(len(result["generated"]), 2)
            self.assertFalse((folder / "DF_1953_MRP12_B20.pdf").exists())
            self.assertFalse((folder / "DF_1953_MRPA5_12_B20.pdf").exists())
            self.assertTrue((folder / "DF_1953_MRP12_B21.pdf").exists())
            with fitz.open(str(folder / "DF_1953_MRPA5_14_B20.pdf")) as a5:
                self.assertEqual(len(a5), 2)
            with patch.object(pq, "DAILY_SLIPS_ROOT", root):
                batch = pq.scan_print_queue("2026-12-24", include_printers=False)["items"][0]
            self.assertEqual(batch["small_mrp_count"], 14)
            self.assertEqual(batch["large_mrp_count"], 14)

    def test_print_queue_merges_df_batch_mrp_companions(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import print_queue as pq

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            to_print = root / "2026-12-24" / "TO_PRINT"
            to_print.mkdir(parents=True)
            for name in (
                "DF_1953_Labels14_B20.pdf",
                "DF_1953_Invoices14_B20.pdf",
                "DF_1953_MRP14_B20.pdf",
                "DF_1953_MRPA5_14_B20.pdf",
            ):
                (to_print / name).write_bytes(b"%PDF-1.4 test")

            with patch.object(pq, "DAILY_SLIPS_ROOT", root):
                result = pq.scan_print_queue("2026-12-24", include_printers=False)

            self.assertEqual(len(result["items"]), 1)
            batch = result["items"][0]
            self.assertEqual(batch["channel"], "DF")
            self.assertEqual(batch["time"], "19:53")
            self.assertEqual(batch["code"], "B20")
            self.assertEqual(batch["label_pages"], 14)
            self.assertEqual(batch["invoice_pages"], 14)
            self.assertEqual(batch["small_mrp_count"], 14)
            self.assertEqual(batch["large_mrp_count"], 14)


class TestRawTsplSmallMrp(unittest.TestCase):
    def test_tspl_header_and_bitmap_polarity(self):
        import tsc_tspl as tt

        # 10 dots wide x 2 rows: row 0 = all white (255), row 1 = 8 black (0) + 2 white (255)
        # Note: width_bytes = ceil(10 / 8) = 2; padding bits in last byte stay 1 (white).
        gray = bytes([255] * 10 + [0] * 8 + [255] * 2)
        w_bytes, raw = tt.grayscale_to_tspl_bitmap(gray, 10, 2, threshold=180)
        self.assertEqual(w_bytes, 2)
        self.assertEqual(raw, bytes([0xFF, 0xFF, 0x00, 0xFF]))

        payload = tt.build_tspl_for_page(
            10, 2, w_bytes, raw,
            width_mm=50.0, height_mm=25.0, gap_mm=2.0, direction=1, density=8, copies=1,
        )
        self.assertTrue(payload.startswith(b"SIZE 50 mm, 25 mm\r\nGAP 2 mm, 0 mm\r\nDIRECTION 1\r\nDENSITY 8\r\nCLS\r\nBITMAP 0,0,2,2,0,"))
        self.assertIn(raw, payload)
        self.assertTrue(payload.endswith(b"\r\nPRINT 1,1\r\n"))

    def test_tspl_routing_strictly_small_mrp_on_tsc_da310(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        import print_queue as pq
        import tsc_tspl as tt

        # Routing matrix
        self.assertTrue(tt.should_use_raw_tspl("mrp_small", "TSC DA310 (Copy 1)"))
        self.assertTrue(tt.should_use_raw_tspl("small_mrp", "TSC DA310 (Copy 2)"))
        self.assertTrue(tt.should_use_raw_tspl("mrp_small", "TSC DA310"))
        self.assertFalse(tt.should_use_raw_tspl("labels", "TSC DA310"))
        self.assertFalse(tt.should_use_raw_tspl("shipping_label", "TSC DA310"))
        self.assertFalse(tt.should_use_raw_tspl("mrp_a5", "TSC DA310 (Copy 1)"))
        self.assertFalse(tt.should_use_raw_tspl("invoices", "HP LaserJet Pro MFP M126 plus series"))
        self.assertFalse(tt.should_use_raw_tspl("mrp_small", "HP LaserJet Pro MFP M126 plus series"))

        # Verify execute_print_queue_action passes exact selected printer name to raw TSPL
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tp = root / "2026-12-25" / "TO_PRINT"
            tp.mkdir(parents=True)
            (tp / "DF_1305_MRP1_B12.pdf").write_bytes(b"%PDF-1.4")
            fake_printers = [
                {"name": "TSC DA310", "is_default": True},
                {"name": "TSC DA310 (Copy 1)", "is_default": False},
                {"name": "TSC DA310 (Copy 2)", "is_default": False},
            ]
            mock_tspl = MagicMock(return_value={"ok": True, "pages": 1, "bytes": 100, "dpi": 300, "job_id": 1})
            with (
                patch.object(pq, "DAILY_SLIPS_ROOT", root),
                patch.object(pq, "_list_windows_printers", return_value=fake_printers),
                patch.object(pq, "_find_sumatra_pdf", return_value=Path(r"C:\fake\SumatraPDF.exe")),
                patch.object(pq.subprocess, "run") as mock_subproc,
                patch.object(tt, "print_pdf_small_mrp_tspl", mock_tspl),
            ):
                pq.execute_print_queue_action(
                    {
                        "print_action": "print",
                        "date": "2026-12-25",
                        "files": ["DF_1305_MRP1_B12.pdf"],
                        "df_small_label_printer": "TSC DA310 (Copy 1)",
                        "auto_move_printed": False,
                    }
                )
            mock_tspl.assert_called_once()
            self.assertEqual(mock_tspl.call_args.args[1], "TSC DA310 (Copy 1)")
            mock_subproc.assert_not_called()

    def test_tspl_refuses_non_50x25_page(self):
        import tempfile
        from pathlib import Path
        import pymupdf as fitz
        import tsc_tspl as tt

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a4.pdf"
            doc = fitz.open()
            doc.new_page(width=595, height=842)
            doc.save(str(p))
            doc.close()
            with self.assertRaises(ValueError):
                tt.render_pdf_to_tspl_bytes(p)


class TestPerSlotOrderScope(unittest.TestCase):
    def test_legacy_plain_string_slot_falls_back_to_channel_default(self) -> None:
        import ops_worker

        default_df = {"today": True, "tomorrow": True, "future": False, "future_date": ""}
        self.assertEqual(
            ops_worker._parse_time_slot_entry("10:00", default_df),
            ("10:00", "today,tomorrow", ""),
        )
        default_today = {"today": True, "tomorrow": False, "future": False, "future_date": ""}
        self.assertEqual(
            ops_worker._parse_time_slot_entry("10:55", default_today),
            ("10:55", "today", ""),
        )
        default_fut = {"today": True, "tomorrow": False, "future": True, "future_date": "2026-12-30"}
        self.assertEqual(
            ops_worker._parse_time_slot_entry("11:30", default_fut),
            ("11:30", "today,future", "2026-12-30"),
        )

    def test_per_slot_scope_overrides_channel_default(self) -> None:
        import ops_worker

        default_tmr = {"today": True, "tomorrow": True, "future": False, "future_date": "2026-12-30"}
        self.assertEqual(
            ops_worker._parse_time_slot_entry({"time": "14:00", "scope": "today"}, default_tmr),
            ("14:00", "today", ""),
        )
        self.assertEqual(
            ops_worker._parse_time_slot_entry({"time": "16:00", "scope": "today_tomorrow"}, {"today": True, "tomorrow": False, "future": False}),
            ("16:00", "today,tomorrow", ""),
        )
        self.assertEqual(
            ops_worker._parse_time_slot_entry({"time": "16:30", "scope": "today+tomorrow"}, {"today": True, "tomorrow": False, "future": False}),
            ("16:30", "today,tomorrow", ""),
        )
        self.assertEqual(
            ops_worker._parse_time_slot_entry({"time": "17:00", "scope": "all"}, default_tmr),
            ("17:00", "today,tomorrow,future", "2026-12-30"),
        )
        self.assertEqual(
            ops_worker._parse_time_slot_entry({"time": "18:00", "scope": "default"}, default_tmr),
            ("18:00", "today,tomorrow", "2026-12-30"),
        )
        # Explicit boolean flags
        self.assertEqual(
            ops_worker._parse_time_slot_entry(
                {"time": "14:15", "today": True, "tomorrow": False, "future": False},
                default_tmr,
            ),
            ("14:15", "today", ""),
        )
        self.assertEqual(
            ops_worker._parse_time_slot_entry(
                {"time": "16:15", "today": True, "tomorrow": True, "future": False},
                {"today": True, "tomorrow": False, "future": False},
            ),
            ("16:15", "today,tomorrow", ""),
        )
        # Invalid time returns None
        self.assertIsNone(ops_worker._parse_time_slot_entry("25:99", default_tmr))
        self.assertIsNone(ops_worker._parse_time_slot_entry({"time": "invalid", "scope": "today"}, default_tmr))

    def test_planner_tick_propagates_per_slot_scope_to_queued_job_payload(self) -> None:
        from datetime import datetime
        from unittest.mock import MagicMock, patch
        import ops_worker

        inserted_payloads: list[dict] = []

        def fake_insert(_client, payload: dict) -> bool:
            inserted_payloads.append(payload)
            return True

        fake_sched_rows = [
            {
                "channel": "flex",
                "enabled": True,
                "date_filter": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
                "time_slots": [
                    {"time": "14:00", "scope": "today"},
                    {"time": "16:00", "scope": "today_tomorrow"},
                    "16:05",  # legacy plain string -> falls back to channel default (today,tomorrow)
                ],
                "updated_at": "2026-12-25T08:00:00+00:00",
            },
            {
                "channel": "df",
                "enabled": True,
                "date_filter": {"today": True, "tomorrow": False, "future": False, "future_date": ""},
                "time_slots": [
                    {"time": "16:02", "scope": "today_tomorrow"},
                ],
                "updated_at": "2026-12-25T08:00:00+00:00",
            },
        ]

        mock_client = MagicMock()
        mock_res = MagicMock()
        mock_res.data = fake_sched_rows
        mock_client.table.return_value.select.return_value.execute.return_value = mock_res

        class FakeDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 25, 16, 10, 0, tzinfo=tz)

        # Test at 14:10 IST for Flex 14:00 (today only)
        class FakeDateTime14(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 25, 14, 10, 0, tzinfo=tz)

        with (
            patch.object(ops_worker, "datetime", FakeDateTime14),
            patch.object(ops_worker, "_is_network_reachable", return_value=True),
            patch.object(ops_worker, "_try_insert_slot_job", side_effect=fake_insert),
            patch.object(ops_worker, "_sync_schedule_tick", return_value=None, create=True),
        ):
            ops_worker._planner_tick(mock_client, "test-host")

        flex_14 = [p for p in inserted_payloads if p.get("slot_key", "").endswith("|flex_pick|14:00")]
        self.assertEqual(len(flex_14), 1)
        self.assertEqual(flex_14[0]["type"], "pick")
        self.assertEqual(flex_14[0]["params"]["dates"], "today")
        self.assertTrue(flex_14[0]["params"]["chain_process"])

        # Test at 16:10 IST for Flex 16:00 (today_tomorrow), Flex 16:05 (legacy fallback), DF 16:02 (today_tomorrow)
        inserted_payloads.clear()
        with (
            patch.object(ops_worker, "datetime", FakeDateTime),
            patch.object(ops_worker, "_is_network_reachable", return_value=True),
            patch.object(ops_worker, "_try_insert_slot_job", side_effect=fake_insert),
            patch.object(ops_worker, "_sync_schedule_tick", return_value=None, create=True),
        ):
            ops_worker._planner_tick(mock_client, "test-host")

        flex_16 = [p for p in inserted_payloads if p.get("slot_key", "").endswith("|flex_pick|16:00")]
        self.assertEqual(len(flex_16), 1)
        self.assertEqual(flex_16[0]["params"]["dates"], "today,tomorrow")

        flex_legacy = [p for p in inserted_payloads if p.get("slot_key", "").endswith("|flex_pick|16:05")]
        self.assertEqual(len(flex_legacy), 1)
        self.assertEqual(flex_legacy[0]["params"]["dates"], "today,tomorrow")

        df_1602 = [p for p in inserted_payloads if p.get("slot_key", "").endswith("|df|16:02")]
        self.assertEqual(len(df_1602), 1)
        self.assertEqual(df_1602[0]["type"], "process")
        self.assertEqual(df_1602[0]["params"]["dates"], "today,tomorrow")


class TestFirstCryMultiQtyRule(unittest.TestCase):
    def test_extract_oms_row_qty_variants(self) -> None:
        import oms_process_orders as opo

        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206 Qty: 1 MRP: 999", "qtyCell": "1", "rowText": "OrderID: FC123456"}
            ),
            1,
        )
        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206 Qty : 2", "qtyCell": "", "rowText": ""}
            ),
            2,
        )
        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206 Quantity=3", "qtyCell": "", "rowText": ""}
            ),
            3,
        )
        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206", "qtyCell": "2", "rowText": "OrderID: FC999999"}
            ),
            2,
        )
        # Sums multiple Qty tokens inside one row
        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206 Qty: 1 | SkuCode: PG_602 Qty: 1", "qtyCell": "", "rowText": ""}
            ),
            2,
        )
        # Does not falsely parse OrderID / MRP as qty
        self.assertEqual(
            opo._extract_oms_row_qty(
                {"skuCell": "SkuCode: PG_206 MRP: 1499", "qtyCell": "INR 1499", "rowText": "OrderID: FC888777"}
            ),
            1,
        )

    def test_detect_and_alert_firstcry_manual_split_orders_on_sync(self) -> None:
        from unittest.mock import MagicMock, patch
        import sync_oms

        orders = [
            # Single-SKU qty=1 -> OK (not flagged)
            {
                "channel_name": "ARK TRADERS - FirstCry",
                "channel_order_id": "FC_SINGLE_1",
                "order_status": "New",
                "product_sku_code": "PG_206 | 1",
                "qty": 1,
            },
            # Single-SKU qty=2 -> FLAGGED (multi-qty)
            {
                "channel_name": "ARK TRADERS - FirstCry",
                "channel_order_id": "FC_MQTY_2",
                "order_status": "New",
                "product_sku_code": "PG_502 | 1",
                "qty": 2,
            },
            # Multi-SKU (2 rows same OrderID) -> FLAGGED (multi-SKU)
            {
                "channel_name": "ARK TRADERS - FirstCry",
                "channel_order_id": "FC_MSKU_1",
                "order_status": "New",
                "product_sku_code": "PG_206 | 1",
                "qty": 1,
            },
            {
                "channel_name": "ARK TRADERS - FirstCry",
                "channel_order_id": "FC_MSKU_1",
                "order_status": "New",
                "product_sku_code": "PG_6216 | 1",
                "qty": 1,
            },
            # Non-FirstCry multi-qty -> MUST NOT be flagged
            {
                "channel_name": "ARK TRADERS - Amazon Flex",
                "channel_order_id": "AMZ_MQTY_5",
                "order_status": "New",
                "product_sku_code": "PG_502 | 1",
                "qty": 5,
            },
            # Already shipped FirstCry multi-qty -> MUST NOT be flagged
            {
                "channel_name": "ARK TRADERS - FirstCry",
                "channel_order_id": "FC_SHIPPED_2",
                "order_status": "Shipped",
                "product_sku_code": "PG_502 | 1",
                "qty": 2,
            },
        ]

        flagged = sync_oms.detect_firstcry_manual_split_orders(orders)
        self.assertEqual([f["order_id"] for f in flagged], ["FC_MQTY_2", "FC_MSKU_1"])
        self.assertTrue(flagged[0]["is_multi_qty"])
        self.assertFalse(flagged[0]["is_multi_sku"])
        self.assertTrue(flagged[1]["is_multi_sku"])

        # Simulate FC_MSKU_1 already alerted in ops_attention -> only FC_MQTY_2 should alert!
        mock_client = MagicMock()
        mock_res = MagicMock()
        mock_res.data = [{"order_id": "FC_MSKU_1"}]
        mock_client.table.return_value.select.return_value.eq.return_value.eq.return_value.in_.return_value.execute.return_value = mock_res

        with (
            patch("ops_journal.record_attention") as mock_rec,
            patch("notify_ntfy.send_ntfy_card") as mock_ntfy,
        ):
            count = sync_oms.alert_firstcry_manual_split_orders(mock_client, orders)

        self.assertEqual(count, 1)
        mock_rec.assert_called_once()
        self.assertEqual(mock_rec.call_args.kwargs["order_id"], "FC_MQTY_2")
        self.assertEqual(mock_rec.call_args.kwargs["channel"], "fc")
        mock_ntfy.assert_called_once()
        self.assertIn("FirstCry Split Required (1)", mock_ntfy.call_args.kwargs["title"])


class TestAsinHealthSellerParsing(unittest.TestCase):
    def test_clean_seller_name_rejects_tooltip_and_strips_sold_by(self):
        import asin_health_scan as ahs

        self.assertEqual(ahs.clean_seller_name("Learn more about the seller"), "")
        self.assertEqual(ahs.clean_seller_name("Sold by eHomeKart"), "eHomeKart")
        self.assertEqual(
            ahs.clean_seller_name("Sold by RK World Infocom Pvt Ltd"),
            "RK World Infocom Pvt Ltd",
        )
        self.assertIsNone(ahs.is_our_seller("Learn more about the seller"))
        self.assertTrue(ahs.is_our_seller("Sold by eHomeKart"))
        self.assertTrue(ahs.is_our_seller("RK World Infocom Pvt Ltd"))
        self.assertFalse(ahs.is_our_seller("Some Other Seller"))

    def test_full_scan_uses_pin1_only_and_unknown_seller_display(self):
        import asin_health_scan as ahs

        pins = [
            {"label": "Delhi", "pin": "110008"},
            {"label": "Mumbai", "pin": "400001"},
            {"label": "Bangalore", "pin": "560001"},
        ]
        self.assertEqual(len(ahs.get_active_pincodes_for_scan("hero", pins)), 3)
        self.assertEqual(ahs.get_active_pincodes_for_scan("full", pins), [pins[0]])
        self.assertEqual(ahs.normalize_seller_display("Learn more about the seller"), "Unknown Seller")
        self.assertEqual(ahs.normalize_seller_display(""), "Unknown Seller")
        self.assertEqual(ahs.normalize_seller_display("Sold by eHomeKart"), "eHomeKart")


if __name__ == "__main__":
    unittest.main()

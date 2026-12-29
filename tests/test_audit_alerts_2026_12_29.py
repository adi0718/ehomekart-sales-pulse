"""Targeted tests for 2026-12-29 FK session_expired and DF audit_nav_error fixes."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
SCRAPER = ROOT / "scraper"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRAPER) not in sys.path:
    sys.path.insert(0, str(SCRAPER))

import portal_oms_audit as poa  # noqa: E402


class TestAuditAlertFixes20261229(unittest.TestCase):
    def test_record_wrong_page_emits_audit_nav_error_not_mismatch(self) -> None:
        pg = MagicMock()
        pg.url = "https://www.vendorcentral.in/account/choose?returnTo=%2Fhz%2Fvendor%2Fmembers%2Fdf%2Forders"
        out = {"status": "error", "unshipped_count": 0, "due_today": 0}
        with (
            patch.object(poa, "_upload_debug_screenshot", return_value="portal_debug_df.jpg"),
            patch.object(poa, "record_attention") as mock_rec,
            patch("notify_ntfy.send_ntfy_card"),
        ):
            res = poa._record_wrong_page(MagicMock(), "df", pg, out, "post_login_interstitial")

        self.assertEqual(res["status"], "wrong_page")
        self.assertIsNone(res["unshipped_count"])
        self.assertIsNone(res["due_today"])
        mock_rec.assert_called_once()
        self.assertEqual(mock_rec.call_args[0][0], "audit_nav_error")
        self.assertNotEqual(mock_rec.call_args[0][0], "portal_oms_mismatch")
        self.assertEqual(mock_rec.call_args[1]["channel"], "df")

    def test_fk_empty_spa_body_not_session_expired(self) -> None:
        # Simulate the exact 02:05 PM IST failure mode: empty body on active-orders URL, no login form
        url = "https://seller.flipkart.com/index.html#dashboard/active-orders"
        body_txt = ""
        has_pw_input = False
        is_real_logout = poa._is_signin_url(url) or poa._is_fk_marketing_page(body_txt) or has_pw_input
        self.assertFalse(is_real_logout)

        # Real sign-in URL must still be treated as session_expired
        signin_url = "https://seller.flipkart.com/login"
        self.assertTrue(poa._is_signin_url(signin_url) or poa._is_fk_marketing_page(body_txt) or False)

    def test_flex_missing_summary_table_emits_audit_nav_error(self) -> None:
        pg = MagicMock()
        pg.url = "https://sellerflex.amazon.in/pick"
        out = {"status": "error", "unshipped_count": 1}
        ok, reason = poa.validate_portal_page("flex", pg.url, "Shipout time\nActivate pick list", has_flex_table=False)
        self.assertFalse(ok)
        self.assertEqual(reason, "flex_missing_summary_table")
        with (
            patch.object(poa, "_upload_debug_screenshot", return_value="portal_debug_flex.jpg"),
            patch.object(poa, "record_attention") as mock_rec,
            patch("notify_ntfy.send_ntfy_card"),
        ):
            res = poa._record_wrong_page(MagicMock(), "flex", pg, out, reason)
        self.assertEqual(res["status"], "wrong_page")
        self.assertIsNone(res["unshipped_count"])
        mock_rec.assert_called_once()
        self.assertEqual(mock_rec.call_args[0][0], "audit_nav_error")
        self.assertEqual(mock_rec.call_args[1]["channel"], "flex")

    def test_flex_packed_missing_label_flagged_vs_present_in_pdf(self) -> None:
        pr_missing = {
            "flex": {
                "status": "ok",
                "new_orders": 0,
                "assigned_picklist": 0,
                "unshipped_count": 0,
                "order_status_map": {
                    "171-6418492-9491508": "Packed",
                    "407-2766593-5562740": "Packed",
                },
            }
        }
        # 171-6418492-9491508 is absent from PDF/OMS -> flagged; 407-2766593-5562740 is in PDF -> not flagged.
        mm = poa.compare_portal_vs_oms(
            pr_missing,
            {"flex": 0},
            emitted_pdf_text="Invoice for order 407-2766593-5562740",
            oms_known_oids=set(),
        )
        self.assertEqual(len(mm), 1)
        self.assertEqual(mm[0]["channel"], "flex")
        self.assertEqual(mm[0]["missing_order_ids"], ["171-6418492-9491508"])
        self.assertEqual(mm[0]["platform_unshipped"], 1)
        self.assertIn("missing-label", mm[0]["note"].lower())

        # When both Packed orders are present (one in PDF, one in oms_known_oids) -> not flagged.
        mm_ok = poa.compare_portal_vs_oms(
            pr_missing,
            {"flex": 0},
            emitted_pdf_text="Invoice for order 407-2766593-5562740",
            oms_known_oids={"171-6418492-9491508"},
        )
        self.assertEqual(mm_ok, [])


if __name__ == "__main__":
    unittest.main()

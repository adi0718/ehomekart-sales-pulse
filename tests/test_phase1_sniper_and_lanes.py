"""Unit tests for Phase 1 upgrade:
  (a) 9 targeted 1-portal sniper audits (single channel per job, zero post-CPT runs, DNS skip)
  (b) Split locks (flex, df, amazon_sc_ads) & MAX_CONCURRENT_BROWSERS=3 enforcement
  (c) OMS User 2 routing (oms_2 + separate session when configured, oms_1 fallback when unset)
  (d) auto_relogin.py TTL cooldown (3m transient IMAP vs 10m normal, cleared on success) + 1 IMAP retry
  (e) sync_oms 90s timeout cap, postpick_sync skip logic, and inter-batch yield helper
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import imaplib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SCRAPER_DIR = Path(__file__).resolve().parent.parent / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import auto_relogin
import gmail_otp
import oms_process_orders
import ops_worker
import traffic_controller as tc


class TestSplitLocksAndRamCap(unittest.TestCase):
    def test_split_amazon_locks_are_independent(self) -> None:
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "pick", "channel": "sellerflex"}),
            ("flex",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "sync", "channel": "amazon_df"}),
            ("df",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "ads", "channel": "amazon_ads"}),
            ("amazon_sc_ads",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "sync", "channel": "amazon_sc"}),
            ("amazon_sc_ads",),
        )

    def test_sniper_single_channel_audit_locks_only_that_portal(self) -> None:
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "scan", "channel": "portal_audit", "params": {"channels": ["fc"]}}),
            ("firstcry",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "scan", "channel": "portal_audit", "params": {"channels": ["flipkart"]}}),
            ("flipkart",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "scan", "channel": "portal_audit", "params": {"channels": ["df"]}}),
            ("df",),
        )
        self.assertEqual(
            tc.resolve_portals_for_job({"type": "scan", "channel": "portal_audit", "params": {"channels": ["flex"]}}),
            ("flex",),
        )

    def test_default_max_concurrent_browsers_is_3_and_flex_pick_lane(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAX_CONCURRENT_BROWSERS", None)
            self.assertEqual(tc.get_max_concurrent_browsers(), 3)
        self.assertEqual(
            ops_worker.classify_job_lane({"type": "pick", "channel": "sellerflex"}),
            "flex_pick",
        )
        gate = tc.BrowserSlotGate(max_slots=3, locks_dir=Path(tempfile.gettempdir()) / "ehk_test_slots")
        self.assertEqual(gate.candidate_slots("flex_pick"), (1, 2, 3))
        self.assertEqual(gate.candidate_slots("orders"), (1, 2, 3))
        self.assertEqual(gate.candidate_slots("sync_amazon"), (2, 3))


class TestOmsUser2Routing(unittest.TestCase):
    def test_oms_user2_routes_fc_when_configured(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OMS_USER2_EMAIL": "staff2@example.com",
                "OMS_USER2_PASSWORD": "secret",
                "OMS_USER2_CHANNELS": "fc",
            },
            clear=False,
        ):
            self.assertTrue(tc.is_oms_user2_configured())
            self.assertEqual(tc.resolve_oms_lock_for_channel("fc"), "oms_2")
            self.assertEqual(tc.resolve_oms_lock_for_channel("firstcry"), "oms_2")
            self.assertEqual(tc.resolve_oms_lock_for_channel("flex"), "oms_1")
            self.assertEqual(
                tc.resolve_oms_session_object_for_channel("fc"),
                tc.OMS_USER2_SESSION_OBJECT,
            )
            self.assertEqual(
                tc.resolve_oms_session_object_for_channel("flex"),
                "oms_session_slim.json",
            )

    def test_oms_user2_falls_back_to_oms_1_when_unset(self) -> None:
        with patch.dict(
            os.environ,
            {"OMS_USER2_EMAIL": "", "OMS_USER2_PASSWORD": ""},
            clear=False,
        ):
            self.assertFalse(tc.is_oms_user2_configured())
            self.assertEqual(tc.resolve_oms_lock_for_channel("fc"), "oms_1")
            self.assertEqual(tc.resolve_oms_session_object_for_channel("fc"), "oms_session_slim.json")


class TestAutoReloginTTLAndImapRetry(unittest.TestCase):
    def test_ttl_cooldown_3m_transient_vs_10m_normal_and_clear_on_success(self) -> None:
        auto_relogin._ATTEMPTED_PORTALS_UNTIL.clear()
        with tempfile.TemporaryDirectory() as tmp:
            locks_dir = Path(tmp)
            with patch.object(auto_relogin, "LOCKS_DIR", locks_dir), patch.object(
                auto_relogin, "load_office_env", lambda: None
            ):
                # Normal failure -> 10m cooldown
                with patch.object(auto_relogin, "_relogin_flipkart", return_value=(False, "login_failed")):
                    ok, reason = auto_relogin.try_auto_relogin(MagicMock(), "flipkart")
                self.assertFalse(ok)
                self.assertEqual(reason, "login_failed")
                rem = auto_relogin._ATTEMPTED_PORTALS_UNTIL["flipkart"] - auto_relogin.time.time()
                self.assertTrue(540 <= rem <= 605, f"expected ~600s cooldown, got {rem}")

                # Transient IMAP error -> 3m cooldown
                auto_relogin._ATTEMPTED_PORTALS_UNTIL.clear()
                (locks_dir / "relogin_flipkart.json").unlink(missing_ok=True)
                with patch.object(auto_relogin, "_relogin_flipkart", return_value=(False, "imap_error")):
                    ok, reason = auto_relogin.try_auto_relogin(MagicMock(), "flipkart")
                self.assertFalse(ok)
                rem_t = auto_relogin._ATTEMPTED_PORTALS_UNTIL["flipkart"] - auto_relogin.time.time()
                self.assertTrue(120 <= rem_t <= 185, f"expected ~180s cooldown, got {rem_t}")

                # Success clears cooldown immediately
                auto_relogin._ATTEMPTED_PORTALS_UNTIL.clear()
                (locks_dir / "relogin_flipkart.json").unlink(missing_ok=True)
                with patch.object(auto_relogin, "_relogin_flipkart", return_value=(True, "ok")):
                    ok, reason = auto_relogin.try_auto_relogin(MagicMock(), "flipkart")
                self.assertTrue(ok)
                self.assertNotIn("flipkart", auto_relogin._ATTEMPTED_PORTALS_UNTIL)

    def test_gmail_imap_retries_once_on_imap_error(self) -> None:
        calls = {"n": 0}

        def _fake_imap(*_args, **_kwargs):
            calls["n"] += 1
            raise imaplib.IMAP4.error("transient")

        with patch.dict(
            os.environ,
            {"GMAIL_OTP_EMAIL": "a@b.com", "GMAIL_OTP_APP_PASSWORD": "abcd efgh ijkl mnop"},
            clear=False,
        ), patch.object(gmail_otp.imaplib, "IMAP4_SSL", side_effect=_fake_imap), patch.object(
            gmail_otp.time, "sleep", lambda _s: None
        ):
            res = gmail_otp.fetch_latest_otp(wait_sec=20, poll_interval=1)
        self.assertIsNone(res)
        self.assertEqual(calls["n"], 2)


class TestSyncOmsCapAndInterBatchYield(unittest.TestCase):
    def test_sync_oms_timeout_is_90s(self) -> None:
        cmds = ops_worker._build_commands_for_job({"type": "sync", "channel": "oms", "params": {"days": "1"}})
        self.assertEqual(cmds[0][0], "sync_oms.py")
        self.assertEqual(cmds[0][2], 90)

    def test_inter_batch_yield_detects_starving_other_channel(self) -> None:
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
        fake_client = MagicMock()
        (
            fake_client.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data
        ) = [
            {"id": 42, "channel": "df", "created_at": old_ts, "status": "queued", "type": "process"},
        ]
        found = oms_process_orders._should_yield_for_waiting_process_job("flex", client=fake_client)
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], 42)
        self.assertIsNone(
            oms_process_orders._should_yield_for_waiting_process_job("df", client=fake_client)
        )


class TestFlipkartMobileRelogin(unittest.TestCase):
    def test_prefers_mobile_selectors_and_falls_back_to_short_url(self) -> None:
        fake_page = MagicMock()
        fake_page.url = "https://seller.flipkart.com/index.html#dashboard/active-orders"
        calls: list[tuple[tuple[str, ...], str]] = []

        def _fake_fill(_page, selectors, value):
            calls.append((tuple(selectors), value))
            # Succeed only after navigating to short URL and when input[type='tel'] is offered
            return fake_page.goto.called and "input[type='tel']" in selectors

        def _fake_goto(url, **_kwargs):
            fake_page.url = url

        fake_page.goto.side_effect = _fake_goto
        fake_page.locator.return_value.count.return_value = 0

        with patch.dict(
            os.environ,
            {
                "FLIPKART_MOBILE": "9876543210",
                "FLIPKART_EMAIL": "seller@example.com",
                "FLIPKART_PASSWORD": "",
                "GMAIL_OTP_EMAIL": "",
                "GMAIL_OTP_APP_PASSWORD": "",
            },
            clear=False,
        ), patch.object(auto_relogin, "_fill_first_visible", side_effect=_fake_fill), patch.object(
            auto_relogin, "_click_first_visible", return_value=True
        ), patch.object(auto_relogin, "_has_flipkart_otp_prompt", return_value=False):
            ok, reason = auto_relogin._relogin_flipkart(fake_page)

        self.assertTrue(fake_page.goto.called)
        self.assertEqual(fake_page.goto.call_args[0][0], "https://seller.flipkart.com/")
        self.assertGreaterEqual(len(calls), 3)
        first_selectors, first_val = calls[0]
        self.assertEqual(first_val, "9876543210")
        self.assertLess(first_selectors.index("input[type='tel']"), first_selectors.index("input[type='email']"))
        self.assertFalse(ok)
        self.assertNotEqual(reason, "username_field_not_found")

    def test_falls_back_to_email_selectors_first_when_mobile_unset(self) -> None:
        fake_page = MagicMock()
        fake_page.url = "https://seller.flipkart.com/"
        seen: list[tuple[tuple[str, ...], str]] = []

        def _fake_fill(_page, selectors, value):
            seen.append((tuple(selectors), value))
            return True

        fake_page.locator.return_value.count.return_value = 0

        with patch.dict(
            os.environ,
            {
                "FLIPKART_MOBILE": "",
                "FLIPKART_EMAIL": "seller@example.com",
                "FLIPKART_PASSWORD": "",
                "GMAIL_OTP_EMAIL": "",
                "GMAIL_OTP_APP_PASSWORD": "",
            },
            clear=False,
        ), patch.object(auto_relogin, "_fill_first_visible", side_effect=_fake_fill), patch.object(
            auto_relogin, "_click_first_visible", return_value=True
        ), patch.object(auto_relogin, "_has_flipkart_otp_prompt", return_value=False):
            ok, reason = auto_relogin._relogin_flipkart(fake_page)

        first_selectors, first_val = seen[0]
        self.assertEqual(first_val, "seller@example.com")
        self.assertLess(first_selectors.index("input[type='email']"), first_selectors.index("input[type='tel']"))
        self.assertFalse(ok)
        self.assertNotEqual(reason, "username_field_not_found")


if __name__ == "__main__":
    unittest.main()

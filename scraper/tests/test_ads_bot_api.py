"""Mocked unit tests for scraper/ads_bot_api.py and ads_budget_bot.py wrapper."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
import sys
import tempfile
import unittest

SCRAPER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SCRAPER_DIR not in sys.path:
    sys.path.insert(0, SCRAPER_DIR)

import ads_bot_api
import ads_budget_bot
import ads_common


DUMMY_CONFIG = {
    "token_url": "https://api.amazon.co.uk/auth/o2/token",
    "api_host": "https://advertising-api-eu.amazon.com",
    "client_id": "amzn1.application-oa2-client.TEST_ONLY",
    "client_secret": "TEST_SECRET_DO_NOT_USE",
    "refresh_token": "Atzr|TEST_REFRESH_ONLY",
    "seller_profile_id": "2708673347457029",
    "vendor_profile_id": "3109588773752510",
    "supabase_url": "",
    "supabase_key": "",
}


class FakeResponse:
    def __init__(self, status: int, body: object) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")
        self.headers = {}

    def read(self) -> bytes:
        return self._raw

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class FakeOpener:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, req, timeout=30):
        self.requests.append(
            {
                "method": req.get_method(),
                "url": req.full_url,
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": req.data.decode("utf-8") if req.data else None,
            }
        )
        if not self.responses:
            raise AssertionError(f"Unexpected extra HTTP request: {req.get_method()} {req.full_url}")
        return self.responses.pop(0)


class TestTimeAndRoundingRules(unittest.TestCase):
    def test_ist_reset_window_and_force_reset(self) -> None:
        t_0000 = datetime(2026, 12, 30, 0, 0, tzinfo=ads_bot_api.IST)
        t_0045 = datetime(2026, 12, 30, 0, 45, tzinfo=ads_bot_api.IST)
        t_0046 = datetime(2026, 12, 30, 0, 46, tzinfo=ads_bot_api.IST)
        t_1530 = datetime(2026, 12, 30, 15, 30, tzinfo=ads_bot_api.IST)

        self.assertEqual(ads_bot_api.resolve_mode("auto", t_0000), "reset")
        self.assertEqual(ads_bot_api.resolve_mode("auto", t_0045), "reset")
        self.assertEqual(ads_bot_api.resolve_mode("auto", t_0046), "boost")
        self.assertEqual(ads_bot_api.resolve_mode("auto", t_1530), "boost")

        with self.assertRaises(ads_common.ConfigError):
            ads_bot_api.resolve_mode("reset", t_0046, force_reset=False)
        self.assertEqual(ads_bot_api.resolve_mode("reset", t_0046, force_reset=True), "reset")

    def test_boost_multiplier_cutoff_at_1400_ist(self) -> None:
        t_1359 = datetime(2026, 12, 30, 13, 59, tzinfo=ads_bot_api.IST)
        t_1400 = datetime(2026, 12, 30, 14, 0, tzinfo=ads_bot_api.IST)
        self.assertEqual(ads_bot_api.get_boost_multiplier(t_1359), Decimal("1.10"))
        self.assertEqual(ads_bot_api.get_boost_multiplier(t_1400), Decimal("1.06"))

    def test_decimal_round_half_up_2dp(self) -> None:
        self.assertEqual(ads_bot_api.compute_boosted_budget(Decimal("160.40"), Decimal("1.06")), Decimal("170.02"))
        self.assertEqual(ads_bot_api.compute_boosted_budget(Decimal("100.05"), Decimal("1.10")), Decimal("110.06"))


class TestPlanningAndPortfolioRules(unittest.TestCase):
    def test_date_range_portfolio_omits_end_date_when_absent(self) -> None:
        raw_portfolios = [
            {
                "portfolioId": "P_NO_END",
                "name": "Open-Ended Date Range",
                "state": "ENABLED",
                "inBudget": False,
                "budget": {
                    "amount": 1000.0,
                    "currencyCode": "INR",
                    "policy": "DATE_RANGE",
                    "startDate": "2026-12-01",
                },
                "extendedData": {"servingStatus": "PORTFOLIO_OUT_OF_BUDGET"},
            },
            {
                "portfolioId": "P_EMPTY_END",
                "name": "Empty End Date",
                "state": "ENABLED",
                "inBudget": False,
                "budget": {
                    "amount": 500.0,
                    "currencyCode": "INR",
                    "policy": "DATE_RANGE",
                    "startDate": "2026-12-01",
                    "endDate": "",
                },
                "extendedData": {"servingStatus": "PORTFOLIO_OUT_OF_BUDGET"},
            },
            {
                "portfolioId": "P_WITH_END",
                "name": "Closed Date Range",
                "state": "ENABLED",
                "inBudget": False,
                "budget": {
                    "amount": 700.0,
                    "currencyCode": "INR",
                    "policy": "DATE_RANGE",
                    "startDate": "2026-12-01",
                    "endDate": "2026-12-31",
                },
                "extendedData": {"servingStatus": "PORTFOLIO_OUT_OF_BUDGET"},
            },
        ]
        norm = [ads_bot_api.normalize_portfolio(p) for p in raw_portfolios]
        updates, _ = ads_bot_api.plan_portfolio_boost(norm)
        by_id = {u["item"]["portfolioId"]: u["payload"]["budget"] for u in updates}

        self.assertNotIn("endDate", by_id["P_NO_END"])
        self.assertEqual(by_id["P_NO_END"]["startDate"], "2026-12-01")
        self.assertEqual(by_id["P_NO_END"]["amount"], Decimal("1300.00"))

        self.assertNotIn("endDate", by_id["P_EMPTY_END"])
        self.assertEqual(by_id["P_WITH_END"]["endDate"], "2026-12-31")

    def test_per_profile_reset_budget_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            t_midnight = datetime(2026, 12, 30, 0, 5, tzinfo=ads_bot_api.IST)
            opener = FakeOpener(
                [
                    FakeResponse(200, {"access_token": "Atza|MOCK"}),
                    FakeResponse(
                        200,
                        {
                            "campaigns": [
                                {
                                    "campaignId": "S1",
                                    "name": "Seller Daily",
                                    "state": "ENABLED",
                                    "budget": {"budgetType": "DAILY", "budget": 500.0},
                                }
                            ]
                        },
                    ),
                    FakeResponse(207, {"campaigns": {"success": [{"campaignId": "S1", "index": 0}], "error": []}}),
                    FakeResponse(
                        200,
                        {
                            "campaigns": [
                                {
                                    "campaignId": "V1",
                                    "name": "Vendor Daily",
                                    "state": "ENABLED",
                                    "budget": {"budgetType": "DAILY", "budget": 500.0},
                                }
                            ]
                        },
                    ),
                    FakeResponse(207, {"campaigns": {"success": [{"campaignId": "V1", "index": 0}], "error": []}}),
                ]
            )
            res = ads_bot_api.run_bot(
                config=DUMMY_CONFIG,
                profile_arg="both",
                ad_types_arg="sp",
                mode_arg="auto",
                apply_changes=True,
                seller_reset_budget=Decimal("100.00"),
                vendor_reset_budget=Decimal("200.00"),
                state_file=os.path.join(tmpdir, "state.json"),
                audit_file=os.path.join(tmpdir, "audit.jsonl"),
                now=t_midnight,
                opener=opener,
            )
            self.assertFalse(res["hasErrors"])
            put_reqs = [r for r in opener.requests if r["method"] == "PUT"]
            self.assertIn("100.00", put_reqs[0]["body"])
            self.assertIn("200.00", put_reqs[1]["body"])

    def test_reset_skips_lifetime_and_already_at_target(self) -> None:
        camps = [
            ads_bot_api.normalize_campaign("sp", {"campaignId": "1", "name": "SP Daily", "state": "ENABLED", "budget": {"budgetType": "DAILY", "budget": 250.0}}),
            ads_bot_api.normalize_campaign("sp", {"campaignId": "2", "name": "SP 100", "state": "ENABLED", "budget": {"budgetType": "DAILY", "budget": 100.0}}),
            ads_bot_api.normalize_campaign("sb", {"campaignId": "3", "name": "SB Life", "state": "ENABLED", "budget": 5000.0, "budgetType": "LIFETIME"}),
            ads_bot_api.normalize_campaign("sd", {"campaignId": 4, "name": "SD Life", "state": "enabled", "budget": 3000.0, "budgetType": "lifetime"}),
        ]
        updates, skipped = ads_bot_api.plan_campaign_reset(camps)
        self.assertEqual([u["item"]["campaignId"] for u in updates], ["1"])
        self.assertEqual({s["item"]["campaignId"] for s in skipped}, {"2", "3", "4"})


class TestSupabaseAndWrapper(unittest.TestCase):
    def test_supabase_cooldown_and_audit_log_rest(self) -> None:
        sb_cfg = dict(DUMMY_CONFIG)
        sb_cfg["supabase_url"] = "https://example.supabase.co"
        sb_cfg["supabase_key"] = "SB_KEY_TEST"

        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "state.json")
            audit_path = os.path.join(tmpdir, "audit.jsonl")
            t_now = datetime(2026, 12, 30, 15, 0, tzinfo=ads_bot_api.IST)

            opener = FakeOpener(
                [
                    # 1. GET state from Supabase Storage (404 -> fallback local)
                    FakeResponse(200, {"profiles": {}}),
                    # 2. OAuth token
                    FakeResponse(200, {"access_token": "Atza|MOCK"}),
                    # 3. List SP
                    FakeResponse(
                        200,
                        {
                            "campaigns": [
                                {
                                    "campaignId": "SP1",
                                    "name": "OOB SP",
                                    "state": "ENABLED",
                                    "budget": {"budgetType": "DAILY", "budget": 160.40},
                                    "extendedData": {
                                        "servingStatus": "CAMPAIGN_OUT_OF_BUDGET",
                                        "servingStatusDetails": [{"name": "CAMPAIGN_OUT_OF_BUDGET_DETAIL"}],
                                    },
                                }
                            ]
                        },
                    ),
                    # 4. PUT SP
                    FakeResponse(207, {"campaigns": {"success": [{"campaignId": "SP1", "index": 0}], "error": []}}),
                    # 5. POST ads_budget_logs summary
                    FakeResponse(201, {}),
                    # 6. POST bot-sessions/ads_bot_state.json upsert
                    FakeResponse(200, {}),
                ]
            )
            res = ads_bot_api.run_bot(
                config=sb_cfg,
                profile_arg="seller",
                ad_types_arg="sp",
                mode_arg="boost",
                apply_changes=True,
                state_file=state_path,
                audit_file=audit_path,
                now=t_now,
                opener=opener,
            )
            self.assertFalse(res["hasErrors"])
            log_req = opener.requests[4]
            self.assertEqual(log_req["url"], "https://example.supabase.co/rest/v1/ads_budget_logs")
            log_body = json.loads(log_req["body"])
            self.assertEqual(log_body["account_name"], "ehomekart AMS (Seller)")
            self.assertEqual(log_body["status"], "success")
            self.assertEqual(log_body["campaigns_count"], 1)
            self.assertFalse(log_body["dry_run"])

            state_req = opener.requests[5]
            self.assertEqual(
                state_req["url"],
                "https://example.supabase.co/storage/v1/object/bot-sessions/ads_bot_state.json",
            )
            self.assertEqual(state_req["headers"]["x-upsert"], "true")

    def test_billing_alert_aborts_before_any_put(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            t_now = datetime(2026, 12, 30, 11, 0, tzinfo=ads_bot_api.IST)
            opener = FakeOpener(
                [
                    FakeResponse(200, {"access_token": "Atza|MOCK"}),
                    FakeResponse(
                        200,
                        {
                            "campaigns": [
                                {
                                    "campaignId": "S1",
                                    "name": "OOB",
                                    "state": "ENABLED",
                                    "budget": {"budgetType": "DAILY", "budget": 200.0},
                                    "extendedData": {"servingStatus": "CAMPAIGN_OUT_OF_BUDGET"},
                                },
                                {
                                    "campaignId": "S2",
                                    "name": "Alert",
                                    "state": "ENABLED",
                                    "budget": {"budgetType": "DAILY", "budget": 200.0},
                                    "extendedData": {"servingStatus": "ADVERTISER_PAYMENT_FAILURE"},
                                },
                            ]
                        },
                    ),
                ]
            )
            res = ads_bot_api.run_bot(
                config=DUMMY_CONFIG,
                profile_arg="seller",
                ad_types_arg="sp",
                mode_arg="boost",
                apply_changes=True,
                state_file=os.path.join(tmpdir, "state.json"),
                audit_file=os.path.join(tmpdir, "audit.jsonl"),
                now=t_now,
                opener=opener,
            )
            self.assertTrue(res["hasErrors"])
            self.assertEqual(res["profiles"][0]["billingAlerts"], ["ADVERTISER_PAYMENT_FAILURE"])
            self.assertEqual([r for r in opener.requests if r["method"] == "PUT"], [])

    def test_ads_budget_bot_wrapper_defaults_dry_run_and_5000_cap(self) -> None:
        args = ads_budget_bot.build_delegated_args([])
        self.assertIn("--mode", args)
        self.assertEqual(args[args.index("--mode") + 1], "auto")
        self.assertEqual(args[args.index("--profile") + 1], "both")
        self.assertEqual(args[args.index("--ad-types") + 1], "all")
        self.assertEqual(args[args.index("--max-daily-budget") + 1], "5000")
        self.assertNotIn("--apply", args)

        live_args = ads_budget_bot.build_delegated_args(["--mode", "portfolio", "--apply"])
        self.assertEqual(live_args[live_args.index("--mode") + 1], "boost")
        self.assertEqual(live_args[live_args.index("--ad-types") + 1], "portfolios")
        self.assertIn("--apply", live_args)

        override_args = ads_budget_bot.build_delegated_args(["--apply", "--dry-run"])
        self.assertNotIn("--apply", override_args)


class _RawBytesResponse:
    def __init__(self, status: int, data: bytes) -> None:
        self.status = status
        self._raw = data
        self.headers = {}

    def read(self) -> bytes:
        return self._raw

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "_RawBytesResponse":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class TestSnapshotSyncCadence(unittest.TestCase):
    def test_plan_snapshot_sync_dates_skips_finalized_older_days(self) -> None:
        history = {
            "2026-12-29": {"date_ist": "2026-12-29", "finalized": True},
            "2026-12-30": {"date_ist": "2026-12-30", "finalized": True},
            "2026-12-31": {"date_ist": "2026-12-31", "finalized": False},
            "2027-01-01": {"date_ist": "2027-01-01", "finalized": False},
        }
        dates = ads_bot_api.plan_snapshot_sync_dates(history, "2027-01-01", lookback_days=3)
        self.assertEqual(dates, ["2026-12-31", "2027-01-01"])

    def test_aggregate_daily_report_rows_builds_portfolios_and_top_campaigns(self) -> None:
        rows = [
            {
                "date": "2027-01-01",
                "campaignId": "C1",
                "campaignName": "Camp Alpha",
                "portfolioId": "P1",
                "cost": 100.0,
                "sales14d": 500.0,
            },
            {
                "date": "2027-01-01",
                "campaignId": "C2",
                "campaignName": "Camp Beta",
                "portfolioId": "P1",
                "cost": 50.0,
                "sales14d": 100.0,
            },
            {
                "date": "2026-12-31",
                "campaignId": "C1",
                "campaignName": "Camp Alpha",
                "portfolioId": "",
                "cost": 200.0,
                "sales14d": 400.0,
            },
        ]
        out = ads_bot_api.aggregate_daily_report_rows(
            rows,
            {"P1": "Toys"},
            today_ist="2027-01-01",
            updated_at_iso="2027-01-01T23:50:00+05:30",
        )
        self.assertFalse(out["2027-01-01"]["finalized"])
        self.assertTrue(out["2026-12-31"]["finalized"])
        self.assertEqual(out["2027-01-01"]["total_spend"], 150.0)
        self.assertEqual(out["2027-01-01"]["total_sales"], 600.0)
        self.assertEqual(out["2027-01-01"]["acos"], 25.0)
        self.assertEqual(out["2027-01-01"]["portfolios"][0]["name"], "Toys")
        self.assertEqual(out["2027-01-01"]["top_campaigns"][0]["name"], "Camp Alpha")
        self.assertEqual(out["2026-12-31"]["portfolios"][0]["name"], "No Portfolio")

    def test_sync_ads_performance_snapshots_only_requests_unfinalized_and_today(self) -> None:
        import gzip

        cfg = {
            **DUMMY_CONFIG,
            "supabase_url": "https://example.supabase.co",
            "supabase_key": "test-service-key",
        }
        existing_history = {
            "updated_at": "2026-12-31T23:00:00+05:30",
            "days": {
                "2026-12-25": {"date_ist": "2026-12-25", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-26": {"date_ist": "2026-12-26", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-27": {"date_ist": "2026-12-27", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-28": {"date_ist": "2026-12-28", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-29": {"date_ist": "2026-12-29", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-30": {"date_ist": "2026-12-30", "finalized": True, "total_spend": 10, "total_sales": 50},
                "2026-12-31": {"date_ist": "2026-12-31", "finalized": False, "total_spend": 0, "total_sales": 0},
            },
        }
        report_payload = gzip.compress(
            json.dumps(
                [
                    {
                        "date": "2026-12-31",
                        "campaignId": "C1",
                        "campaignName": "YearEnd",
                        "portfolioId": "P1",
                        "cost": 120.0,
                        "sales14d": 480.0,
                    },
                    {
                        "date": "2027-01-01",
                        "campaignId": "C2",
                        "campaignName": "NewYear",
                        "portfolioId": "P1",
                        "cost": 80.0,
                        "sales14d": 400.0,
                    },
                ]
            ).encode("utf-8")
        )
        opener = FakeOpener(
            [
                FakeResponse(200, existing_history),
                FakeResponse(202, {"reportId": "rep-123"}),
                FakeResponse(200, {"status": "COMPLETED", "url": "https://s3.example/rep-123.json.gz"}),
                _RawBytesResponse(200, report_payload),
                FakeResponse(200, {"ok": True}),  # POST ads_daily_history.json
                FakeResponse(200, {"ok": True}),  # POST ads_daily_snapshot.json
            ]
        )
        res = ads_bot_api.sync_ads_performance_snapshots(
            cfg,
            "tok",
            [("seller", "2708673347457029")],
            {"2708673347457029": {"P1": "Core"}},
            datetime(2027, 1, 1, 23, 50, tzinfo=ads_bot_api.IST),
            lookback_days=7,
            opener=opener,
            sleep_fn=lambda _: None,
        )
        self.assertTrue(res["saved"])
        self.assertEqual(res["syncedDates"], ["2026-12-31", "2027-01-01"])
        # Verify the report request asked only for 2026-12-31 .. 2027-01-01
        report_req = json.loads(opener.requests[1]["body"])
        self.assertEqual(report_req["startDate"], "2026-12-31")
        self.assertEqual(report_req["endDate"], "2027-01-01")
        # Verify saved history finalized 2026-12-31 and left 2027-01-01 unfinalized
        saved_hist = json.loads(opener.requests[4]["body"])
        self.assertTrue(saved_hist["days"]["2026-12-31"]["finalized"])
        self.assertEqual(saved_hist["days"]["2026-12-31"]["total_spend"], 120.0)
        self.assertFalse(saved_hist["days"]["2027-01-01"]["finalized"])
        self.assertEqual(saved_hist["days"]["2027-01-01"]["total_sales"], 400.0)


if __name__ == "__main__":
    unittest.main()

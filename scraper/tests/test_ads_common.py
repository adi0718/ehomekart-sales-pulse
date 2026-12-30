"""Mocked unit tests for scraper/ads_common.py (zero live calls, zero .env reads)."""

from __future__ import annotations

from decimal import Decimal
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

SCRAPER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SCRAPER_DIR not in sys.path:
    sys.path.insert(0, SCRAPER_DIR)

import ads_common


class FakeResponse:
    def __init__(self, status: int, body: object, headers: dict | None = None) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")
        self.headers = headers or {}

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
        self.requests.append({"method": req.get_method(), "url": req.full_url})
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class TestAdsCommon(unittest.TestCase):
    def test_load_env_file_parses_comments_and_quotes(self) -> None:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".env", encoding="utf-8") as tmp:
            tmp.write("# comment line\n")
            tmp.write("FOO=bar\n")
            tmp.write('QUOTED="hello world"\n')
            tmp.write("export SINGLE='abc=123'\n")
            path = tmp.name
        try:
            loaded = ads_common.load_env_file(path)
            self.assertEqual(loaded["FOO"], "bar")
            self.assertEqual(loaded["QUOTED"], "hello world")
            self.assertEqual(loaded["SINGLE"], "abc=123")
        finally:
            os.unlink(path)

    def test_resolve_setting_prefers_process_env(self) -> None:
        key = "ADS_TEST_PRECEDENCE_VAR"
        old = os.environ.get(key)
        os.environ[key] = "from_env"
        try:
            val = ads_common.resolve_setting(key, {key: "from_file"}, default="from_default")
            self.assertEqual(val, "from_env")
        finally:
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def test_parse_money_strict_decimal(self) -> None:
        self.assertEqual(ads_common.parse_money("1250.5"), Decimal("1250.50"))
        self.assertEqual(ads_common.parse_money(100), Decimal("100.00"))
        self.assertEqual(ads_common.parse_money("0", allow_zero=True), Decimal("0.00"))
        for bad in (None, True, False, "", "NaN", "Infinity", "-10", "0", "abc"):
            with self.assertRaises(ads_common.ConfigError):
                ads_common.parse_money(bad)

    def test_encode_json_with_exact_decimals(self) -> None:
        payload = {"budget": Decimal("1250.50"), "items": [Decimal("10.00")]}
        raw = ads_common.encode_json_with_exact_decimals(payload).decode("utf-8")
        self.assertIn('"budget": 1250.50', raw)
        self.assertEqual(json.loads(raw)["budget"], 1250.5)

    def test_is_bumpable_serving_status_strict(self) -> None:
        ok, _ = ads_common.is_bumpable_serving_status("CAMPAIGN_OUT_OF_BUDGET")
        self.assertTrue(ok)
        for allowed in (
            ["CAMPAIGN_OUT_OF_BUDGET_DETAIL"],
            ["CAMPAIGN_OUT_OF_BUDGET"],
            ["CAMPAIGN_OUT_OF_BUDGET", "CAMPAIGN_OUT_OF_BUDGET_DETAIL"],
        ):
            ok, reason = ads_common.is_bumpable_serving_status("CAMPAIGN_OUT_OF_BUDGET", allowed)
            self.assertTrue(ok, reason)

        for blocked in (
            "",
            None,
            "CAMPAIGN_STATUS_ENABLED",
            "PORTFOLIO_OUT_OF_BUDGET",
            "ACCOUNT_OUT_OF_BUDGET",
            "ADVERTISER_OUT_OF_PREPAY_BALANCE",
        ):
            ok, _ = ads_common.is_bumpable_serving_status(blocked)
            self.assertFalse(ok)

        for detail in (
            "PORTFOLIO_OUT_OF_BUDGET_DETAIL",
            "ACCOUNT_OUT_OF_BUDGET_DETAIL",
            "ADVERTISER_OUT_OF_PREPAY_BALANCE_DETAIL",
            "PORTFOLIO_ENDED_DETAIL",
            "CAMPAIGN_PAUSED_DETAIL",
            "CAMPAIGN_INCOMPLETE_DETAIL",
        ):
            ok, _ = ads_common.is_bumpable_serving_status(
                "CAMPAIGN_OUT_OF_BUDGET", ["CAMPAIGN_OUT_OF_BUDGET_DETAIL", detail]
            )
            self.assertFalse(ok)

    def test_http_retry_on_429_and_503(self) -> None:
        sleeps: list[float] = []
        err_429 = urllib.error.HTTPError(
            "https://example.com", 429, "Too Many Requests", {"Retry-After": "1"}, io.BytesIO(b"{}")
        )
        err_503 = urllib.error.HTTPError(
            "https://example.com", 503, "Service Unavailable", {}, io.BytesIO(b"{}")
        )
        opener = FakeOpener([err_429, err_503, FakeResponse(200, {"ok": True})])
        status, data = ads_common.http_request_json(
            "GET", "https://example.com", {}, opener=opener, sleep_fn=sleeps.append, jitter_fn=lambda a, b: 0.0
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True})
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(sleeps[0], 1.0)

    def test_sanitize_error_text_redacts_tokens(self) -> None:
        self.assertIn("redacted", ads_common.sanitize_error_text("Bearer Atza|secret123"))
        self.assertIn("redacted", ads_common.sanitize_error_text("refresh_token=xyz"))


if __name__ == "__main__":
    unittest.main()

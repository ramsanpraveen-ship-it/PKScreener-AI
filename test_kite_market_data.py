import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import kite_market_data as kite
from kite_market_data import KiteMarketDataError


class Response:
    status_code = 200

    def json(self):
        return {"status": "success", "data": {"access_token": "server-only-token"}}


class KiteAuthenticationTests(unittest.TestCase):
    def setUp(self):
        kite.invalidate_access_token()
        with kite._lock:
            kite._pending_state = None
            kite._pending_state_at = 0

    @patch.dict("os.environ", {"KITE_API_KEY": "local-key", "KITE_API_SECRET": "local-secret"})
    def test_login_url_contains_random_state_but_no_secret(self):
        result = kite.begin_login()
        query = parse_qs(urlparse(result["login_url"]).query)
        state = parse_qs(query["redirect_params"][0])["state"][0]
        self.assertEqual(len(state), 64)
        self.assertNotIn("local-secret", result["login_url"])
        self.assertEqual(result["redirect_url"], "http://127.0.0.1:8000/api/kite/callback")

    @patch.dict("os.environ", {"KITE_API_KEY": "local-key", "KITE_API_SECRET": "local-secret"})
    @patch("kite_market_data.requests.post", return_value=Response())
    def test_request_token_exchange_is_single_use_and_keeps_access_token_private(self, post):
        login = kite.begin_login()
        state = parse_qs(parse_qs(urlparse(login["login_url"]).query)["redirect_params"][0])["state"][0]
        self.assertTrue(kite.exchange_request_token("short-lived-request-token", state))
        self.assertEqual(kite._get_access_token(), "server-only-token")
        self.assertNotIn("server-only-token", str(login))
        self.assertEqual(post.call_count, 1)
        with self.assertRaises(KiteMarketDataError):
            kite.exchange_request_token("another-token", state)

    @patch.dict("os.environ", {"KITE_API_KEY": "local-key", "KITE_API_SECRET": "local-secret"})
    @patch("kite_market_data.requests.get")
    def test_rejected_quote_token_is_cleared(self, get):
        class Unauthorized:
            status_code = 401

        get.return_value = Unauthorized()
        with kite._lock:
            kite._access_token = "expired-token"
        with self.assertRaises(KiteMarketDataError):
            kite.get_live_quotes(["INFY"], force_refresh=True)
        self.assertIsNone(kite._get_access_token())

    def test_daily_expiry_is_06_ist_on_the_following_day(self):
        authorized_at = datetime(2026, 11, 27, 15, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
        self.assertEqual(
            kite.next_token_expiry_utc(authorized_at),
            datetime(2026, 11, 28, 0, 30, tzinfo=timezone.utc),
        )

    def test_expired_token_is_not_reported_as_authenticated(self):
        with kite._lock:
            kite._access_token = "expired-token"
            kite._access_token_expires_at = datetime.now(timezone.utc).replace(year=2020)
        self.assertIsNone(kite._get_access_token())
        self.assertFalse(kite.get_auth_state()["authenticated"])


if __name__ == "__main__":
    unittest.main()

from datetime import date
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException

from backend.app import main
from backend.app.schemas import KiteHistoricalRequest
from kite_data_provider import MarketDataRepository


class FakeKiteProvider:
    def __init__(self):
        self.calls = []

    def get_historical_candles(self, symbol, interval, start, end):
        self.calls.append((symbol, interval, start, end))
        return pd.DataFrame(
            {"Open": [100], "High": [102], "Low": [99], "Close": [101], "Volume": [500]},
            index=pd.DatetimeIndex(["2026-11-27T03:45:00Z"], name="Timestamp"),
        )

    def get_provider_health(self):
        return {"provider": "kite_connect", "configured": True, "authenticated": True, "orders_enabled": False}


class KiteDataApiTests(unittest.TestCase):
    def test_history_endpoint_persists_and_returns_provenance(self):
        provider = FakeKiteProvider()
        body = KiteHistoricalRequest(symbol="infy", interval="day", start_date=date(2026, 11, 27), end_date=date(2026, 11, 27))
        with tempfile.TemporaryDirectory() as directory:
            repository = MarketDataRepository(directory)
            with patch("backend.app.main.KITE_DATA_PROVIDER", provider), \
                    patch("backend.app.main.MarketDataRepository", return_value=repository):
                result = main.ingest_kite_history(body)
            self.assertEqual(result["status"], "INGESTED")
            self.assertEqual(result["symbol"], "INFY")
            self.assertEqual(result["adjustment_status"], "unadjusted_provider_data")
            self.assertTrue(result["session_coverage_verified"])
            self.assertEqual(result["missing_sessions"], [])
            self.assertEqual(result["corporate_actions_status"], "not_verified")
            self.assertFalse(result["backtest_eligible"])
            self.assertEqual(len(result["candles"]), 1)
            self.assertTrue((repository.root / "history" / result["normalized_archive"]).exists())
            self.assertTrue((repository.root / "history" / result["raw_archive"]).exists())
            self.assertTrue((repository.root / "history" / result["manifest"]).exists())

    def test_api_quality_endpoint_reports_unknown_calendar_as_unverified(self):
        frame = pd.DataFrame(
            {"Open": [100], "High": [102], "Low": [99], "Close": [101], "Volume": [500]},
            index=pd.DatetimeIndex(["2019-11-27T03:45:00Z"], name="Timestamp"),
        )
        with tempfile.TemporaryDirectory() as directory:
            repository = MarketDataRepository(directory)
            repository.save("INFY", "day", frame)
            with patch("backend.app.main.MarketDataRepository", return_value=repository):
                result = main.kite_data_quality("INFY", "day")
        self.assertFalse(result["session_coverage_verified"])
        self.assertIn("CALENDAR_UNAVAILABLE", result["calendar_unavailable_reason"])
        self.assertFalse(result["backtest_eligible"])

    def test_intraday_range_limit_fails_before_provider_access(self):
        body = KiteHistoricalRequest(symbol="INFY", interval="minute", start_date=date(2026, 11, 1), end_date=date(2026, 11, 4))
        with patch.object(main.KITE_DATA_PROVIDER, "get_historical_candles") as provider:
            with self.assertRaises(HTTPException) as raised:
                main.ingest_kite_history(body)
        self.assertEqual(raised.exception.status_code, 422)
        provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()

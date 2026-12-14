import tempfile
import unittest
from pathlib import Path

import pandas as pd

from kite_data_provider import MarketDataRepository
from kite_scanner_data import fetch_kite_daily_frame
from kite_market_data import KiteMarketDataError


class _Provider:
    def __init__(self, timestamp="2026-11-26T18:30:00Z"):
        self.timestamp = timestamp

    def get_historical_candles(self, symbol, interval, start, end):
        self.request = (symbol, interval, start, end)
        return pd.DataFrame(
            {"Open": [100.0], "High": [102.0], "Low": [99.0], "Close": [101.0], "Volume": [1000]},
            index=pd.DatetimeIndex([self.timestamp], name="Timestamp"),
        )


class KiteScannerDataTests(unittest.TestCase):
    def test_returns_completed_kite_bars_on_nse_local_dates_and_archives_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = _Provider()
            repository = MarketDataRepository(Path(directory))
            result = fetch_kite_daily_frame(
                "INFY", "2y", provider=provider, repository=repository,
                expected_session=pd.Timestamp("2026-11-27").date(),
            )
            self.assertEqual(result.index[-1], pd.Timestamp("2026-11-27"))
            self.assertIn("Kite Connect", result["DataSource"].iloc[-1])
            self.assertEqual(provider.request[0:2], ("INFY", "day"))
            self.assertTrue((Path(directory) / "history" / "NSE_INFY_day.csv").is_file())
            manifest = repository.load_latest_manifest("INFY", "day")
            self.assertEqual(manifest["source"], "kite_connect")
            self.assertEqual(manifest["adjustment_status"], "unadjusted_provider_data")

    def test_stale_kite_history_fails_without_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(KiteMarketDataError, "ends 2026-11-26; expected 2026-11-27"):
                fetch_kite_daily_frame(
                    "INFY", "2y", provider=_Provider("2026-11-25T18:30:00Z"), repository=MarketDataRepository(directory),
                    expected_session=pd.Timestamp("2026-11-27").date(),
                )


if __name__ == "__main__":
    unittest.main()

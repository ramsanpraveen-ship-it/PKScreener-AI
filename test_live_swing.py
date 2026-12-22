import csv
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from live_swing import LiveSwingScanner
from nse_calendar import IST


class FakeStream:
    def __init__(self, quote, bar, previous_bar=None):
        self.quote = quote
        self.bar = bar
        self.previous_bar = previous_bar

    def latest_quotes(self):
        return [self.quote]

    def intraday_bars(self, interval, include_forming=True, symbol=None):
        return ([item for item in (self.previous_bar, self.bar) if item]
                if interval == 1 else [])

    def latest_completed_bars(self, interval):
        return [self.bar] if interval == 1 and self.bar else []

    def instrument_health(self):
        return {"receiving_instruments": 100, "stale_instruments": 0}

    def status(self):
        return {"state": "LIVE", "subscribed_symbols": 100, "last_tick_age_seconds": 1,
                "reconnect_count": 0, "last_error": None}


class LiveSwingScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.output = self.root / "data" / "screening_results"
        self.output.mkdir(parents=True)
        self.metadata = self.output / "scan_metadata_20261204_170000.json"
        self.results = self.output / "screening_results_20261204_170000.csv"
        self.row = {
            "analysis_date": "2026-12-04", "symbol": "INFY", "candidate_status": "SETUP_WATCH",
            "trend_template_pass": "True", "relative_strength_pass": "True", "vcp_sequence_pass": "True",
            "breakout_level": "100", "stop_loss": "90", "target_price": "125", "latest_price": "95",
            "expected_net_reward_risk": "2.4", "relative_strength": "12.0", "confidence_pct": "70",
            "setup_quality_score": "75", "market_data_source": "Kite Connect daily",
            "feature_snapshot_json": json.dumps({"research_features": {"breakout_features": {"average_daily_volume_20d": 1000}}}),
        }
        with self.results.open("w", newline="", encoding="utf-8") as target:
            writer = csv.DictWriter(target, fieldnames=list(self.row))
            writer.writeheader()
            writer.writerow(self.row)
        self.metadata.write_text(json.dumps({"created_at": "2026-12-04T17:00:00+05:30",
                                             "results_file": self.results.name}), encoding="utf-8")
        self.scanner = LiveSwingScanner(self.root)
        self.quote = {"symbol": "INFY", "last_price": 101.8, "age_seconds": 1, "fresh": True,
                      "exchange_timestamp": "2026-12-07T04:30:00+00:00", "volume": 2000,
                      "ohlc": {"close": 95}}
        self.bar = {"symbol": "INFY", "minute_utc": "2026-12-07T04:29:00+00:00",
                    "open": 100, "high": 102, "low": 100, "close": 101.8,
                    "tick_count": 20, "complete": True}
        self.previous_bar = {"symbol": "INFY", "minute_utc": "2026-12-07T04:28:00+00:00",
                             "open": 99, "high": 100, "low": 98.5, "close": 99,
                             "tick_count": 20, "complete": True}

    def tearDown(self):
        self.temp.cleanup()

    def test_live_breakout_requires_a_completed_strong_candle_and_volume(self):
        fixed = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
        with patch("live_swing.load_latest_scan", return_value={"status": "FRESH", "expected_session": "2026-12-04"}), \
             patch("live_swing.is_nse_trading_day", return_value=True):
            loaded, freshness = self.scanner._load_setups(force=True)
            result = self.scanner.evaluate(FakeStream(self.quote, self.bar, self.previous_bar), now=fixed)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(freshness["status"], "FRESH")
        self.assertEqual(result["status"], "LIVE")
        self.assertEqual(result["setup_count"], 1)
        self.assertEqual(result["setups"][0]["live_status"], "BREAKOUT_CONFIRMED")
        self.assertEqual(result["setups"][0]["price_state"], "LIVE")
        self.assertEqual(result["setups"][0]["live_volume_ratio_vs_20d_daily_avg"], 2)

    def test_watch_setup_below_trigger_waits_instead_of_reporting_missing_live_data(self):
        fixed = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
        quote = dict(self.quote, last_price=99.0, volume=500)
        bar = dict(self.bar, open=98.0, high=100.0, low=98.0, close=99.0)
        with patch("live_swing.load_latest_scan", return_value={"status": "FRESH", "expected_session": "2026-12-04"}), \
             patch("live_swing.is_nse_trading_day", return_value=True):
            result = self.scanner.evaluate(FakeStream(quote, bar, self.previous_bar), now=fixed)

        self.assertEqual(result["setups"][0]["live_status"], "WAITING_FOR_BREAKOUT")
        self.assertEqual(result["setups"][0]["price_state"], "LIVE")

    def test_forming_candle_and_missing_live_quote_never_confirm(self):
        fixed = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
        forming = dict(self.bar, complete=False)
        quote = dict(self.quote, fresh=False, age_seconds=60)
        with patch("live_swing.load_latest_scan", return_value={"status": "FRESH", "expected_session": "2026-12-04"}), \
             patch("live_swing.is_nse_trading_day", return_value=True):
            result = self.scanner.evaluate(FakeStream(quote, forming, self.previous_bar), now=fixed)
        self.assertEqual(result["setups"][0]["live_status"], "LIVE_DATA_UNAVAILABLE")
        self.assertIsNone(result["setups"][0]["live_price"])

    def test_a_later_candle_above_the_trigger_does_not_reuse_an_old_breakout(self):
        fixed = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
        already_above = dict(self.previous_bar, close=100.5)
        with patch("live_swing.load_latest_scan", return_value={"status": "FRESH", "expected_session": "2026-12-04"}), \
             patch("live_swing.is_nse_trading_day", return_value=True):
            result = self.scanner.evaluate(FakeStream(self.quote, self.bar, already_above), now=fixed)

        self.assertEqual(result["setups"][0]["live_status"], "ENTRY_NO_LONGER_VALID")
        self.assertFalse(result["setups"][0]["completed_1m_crossed_trigger"])

    def test_breakout_confirmation_expires_after_the_immediate_next_minute(self):
        quote = dict(self.quote, exchange_timestamp="2026-12-07T04:31:01+00:00")
        fixed = datetime(2026, 12, 7, 10, 1, 1, tzinfo=IST)
        with patch("live_swing.load_latest_scan", return_value={"status": "FRESH", "expected_session": "2026-12-04"}), \
             patch("live_swing.is_nse_trading_day", return_value=True):
            result = self.scanner.evaluate(FakeStream(quote, self.bar, self.previous_bar), now=fixed)

        self.assertEqual(result["setups"][0]["live_status"], "ENTRY_NO_LONGER_VALID")
        self.assertFalse(result["setups"][0]["completed_1m_fresh_for_entry"])


if __name__ == "__main__":
    unittest.main()

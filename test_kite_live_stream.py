import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from kite_live_stream import KiteLiveStreamService, MAX_SUBSCRIPTIONS, STALE_AFTER_SECONDS


class FakeTicker:
    MODE_QUOTE = "quote"
    MODE_FULL = "full"

    def __init__(self, *_args, **_kwargs):
        self.closed = False

    def connect(self, threaded=False):
        self.threaded = threaded
        self.on_connect(self, {})

    def subscribe(self, tokens):
        self.tokens = tokens

    def set_mode(self, mode, tokens):
        self.mode = mode
        self.mode_tokens = tokens

    def close(self):
        self.closed = True


class KiteLiveStreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc).timestamp()
        self.service = KiteLiveStreamService(FakeTicker, Path(self.temp.name), clock=lambda: self.now)

    def tearDown(self):
        self.service.stop()
        self.temp.cleanup()

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "secret-token"))
    def test_connect_subscribe_validate_and_persist_quotes(self, _credentials):
        status = self.service.start({"INFY": 408065, "TCS": 2953217})
        self.assertEqual(status["state"], "LIVE")
        ticker = self.service._ticker
        self.assertEqual(ticker.tokens, [408065, 2953217])
        self.assertEqual(ticker.mode, FakeTicker.MODE_FULL)
        timestamp = datetime.fromtimestamp(self.now, timezone.utc)
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 1500.5, "timestamp": timestamp},
            {"instrument_token": 999, "last_price": 12, "timestamp": timestamp},
            {"instrument_token": 2953217, "last_price": float("nan"), "timestamp": timestamp},
        ])
        self.assertEqual(self.service.status()["accepted_tick_count"], 1)
        files = list(Path(self.temp.name).glob("*.jsonl"))
        self.assertEqual(len(files), 1)
        line = files[0].read_text().strip()
        self.assertIn('"symbol":"INFY"', line)
        self.assertNotIn("secret-token", line)

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_rejects_out_of_order_ticks_and_marks_feed_stale(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        newer = datetime.fromtimestamp(self.now, timezone.utc)
        older = newer - timedelta(seconds=1)
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 100, "timestamp": newer},
        ])
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 99, "timestamp": older},
        ])
        self.assertEqual(self.service.status()["accepted_tick_count"], 1)
        self.now += STALE_AFTER_SECONDS + 1
        self.assertEqual(self.service.status()["state"], "STALE")

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_feed_becomes_stale_if_connected_but_no_ticks_arrive(self, _credentials):
        self.service.start({"INFY": 408065})
        self.now += STALE_AFTER_SECONDS + 1
        self.assertEqual(self.service.status()["state"], "STALE")

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_open_paper_symbol_can_be_added_without_restarting_stream(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        status = self.service.add_subscriptions({"TCS": 2953217})
        self.assertIs(self.service._ticker, ticker)
        self.assertEqual(status["symbols"], ["INFY", "TCS"])
        self.assertEqual(ticker.tokens, [2953217])
        self.assertEqual(ticker.mode_tokens, [2953217])

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_timestamped_ticks_roll_into_separate_observed_minute_bars(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        start = datetime.fromtimestamp(self.now, timezone.utc)
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 10, "timestamp": start},
            {"instrument_token": 408065, "last_price": 12, "timestamp": start + timedelta(seconds=2)},
            {"instrument_token": 408065, "last_price": 9, "timestamp": start + timedelta(seconds=4)},
        ])
        forming = self.service.current_minute_bars()[0]
        self.assertEqual((forming["open"], forming["high"], forming["low"], forming["close"]), (10, 12, 9, 9))
        self.assertEqual(forming["tick_count"], 3)
        self.now += 60
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 11, "timestamp": start + timedelta(minutes=1)}
        ])
        archived = list(Path(self.temp.name).glob("kite_1m_observations_*.jsonl"))
        self.assertEqual(len(archived), 1)
        bar = __import__("json").loads(archived[0].read_text().splitlines()[0])
        self.assertTrue(bar["complete"])
        self.assertEqual(bar["coverage"], "ticks_observed_only")
        self.assertEqual(bar["tick_count"], 3)
        self.assertEqual(self.service.latest_quotes()[0]["last_price"], 11)

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_quote_mode_ticks_without_exchange_timestamp_use_receipt_time_for_bars(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        self.service._on_ticks(ticker, [{"instrument_token": 408065, "last_price": 10, "volume": 100}])
        quote = self.service.latest_quotes()[0]
        self.assertIsNone(quote["exchange_timestamp"])
        self.assertEqual(quote["timestamp_basis"], "received")
        self.assertEqual(len(self.service.current_minute_bars()), 1)
        self.now += 61
        self.service._on_ticks(ticker, [{"instrument_token": 408065, "last_price": 11, "volume": 110}])
        completed = self.service.latest_completed_bars(1)
        self.assertEqual(len(completed), 1)
        self.assertTrue(completed[0]["complete"])
        self.assertEqual(completed[0]["volume"], 0)

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_full_mode_uses_pykiteconnect_volume_field_names(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        first_stamp = datetime.fromtimestamp(self.now, timezone.utc)
        self.service._on_ticks(ticker, [{
            "instrument_token": 408065, "last_price": 100,
            "volume_traded": 1000, "average_traded_price": 99.5,
            "last_traded_quantity": 12, "exchange_timestamp": first_stamp,
        }])
        self.now += 1
        self.service._on_ticks(ticker, [{
            "instrument_token": 408065, "last_price": 101,
            "volume_traded": 1025, "average_traded_price": 99.6,
            "last_traded_quantity": 25, "exchange_timestamp": first_stamp + timedelta(seconds=1),
        }])
        quote = self.service.latest_quotes()[0]
        self.assertEqual(quote["volume"], 1025)
        self.assertEqual(quote["volume_delta"], 25)
        self.assertEqual(quote["average_price"], 99.6)
        self.assertEqual(quote["last_quantity"], 25)

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_completed_one_five_and_fifteen_minute_bars_and_volume_delta(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        start = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
        self.now = (start + timedelta(minutes=16)).timestamp()
        self.service._on_ticks(ticker, [
            {"instrument_token": 408065, "last_price": 10, "volume": 100, "timestamp": start},
            {"instrument_token": 408065, "last_price": 11, "volume": 110, "timestamp": start + timedelta(minutes=1)},
            # A duplicate delivery must not add price observations or volume twice.
            {"instrument_token": 408065, "last_price": 11, "volume": 110, "timestamp": start + timedelta(minutes=1)},
            {"instrument_token": 408065, "last_price": 12, "volume": 130, "timestamp": start + timedelta(minutes=5)},
            {"instrument_token": 408065, "last_price": 13, "volume": 140, "timestamp": start + timedelta(minutes=15)},
        ])
        one = self.service.intraday_bars(1, include_forming=False)
        five = self.service.intraday_bars(5, include_forming=False)
        fifteen = self.service.intraday_bars(15, include_forming=False)
        self.assertTrue(one)
        self.assertTrue(five)
        self.assertTrue(fifteen)
        self.assertTrue(all(row["complete"] for row in one + five + fifteen))
        one_at_minute_one = next(row for row in one if row["minute_utc"] == (start + timedelta(minutes=1)).isoformat())
        self.assertEqual(one_at_minute_one["volume"], 10)
        self.assertEqual(five[0]["volume"], 10)
        self.assertEqual(fifteen[0]["volume"], 30)
        self.assertEqual(self.service.status()["accepted_tick_count"], 4)

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_restart_recovers_bars_from_persisted_session_ticks(self, _credentials):
        self.service.start({"INFY": 408065})
        start = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
        self.now = (start + timedelta(minutes=2)).timestamp()
        self.service._on_ticks(self.service._ticker, [
            {"instrument_token": 408065, "last_price": 10, "volume": 100, "timestamp": start},
            {"instrument_token": 408065, "last_price": 11, "volume": 110, "timestamp": start + timedelta(minutes=1)},
        ])
        restored = KiteLiveStreamService(FakeTicker, Path(self.temp.name), clock=lambda: self.now)
        restored.start({"INFY": 408065})
        self.assertEqual(len(restored.intraday_bars(1, include_forming=False)), 1)
        self.assertEqual(restored.current_minute_bars()[0]["open"], 11)
        restored.stop()

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_stop_archives_forming_bar_as_incomplete(self, _credentials):
        self.service.start({"INFY": 408065})
        timestamp = datetime.fromtimestamp(self.now, timezone.utc)
        self.service._on_ticks(self.service._ticker, [
            {"instrument_token": 408065, "last_price": 10, "timestamp": timestamp},
        ])
        self.service.stop()
        path = next(Path(self.temp.name).glob("kite_1m_observations_*.jsonl"))
        row = __import__("json").loads(path.read_text().splitlines()[0])
        self.assertFalse(row["complete"])

    def test_subscription_limit(self):
        with self.assertRaises(ValueError):
            self.service.start({f"S{i}": i + 1 for i in range(MAX_SUBSCRIPTIONS + 1)})

    @patch("kite_live_stream.get_websocket_credentials", return_value=("key", "token"))
    def test_stop_disconnects_and_clears_subscriptions(self, _credentials):
        self.service.start({"INFY": 408065})
        ticker = self.service._ticker
        status = self.service.stop()
        self.assertTrue(ticker.closed)
        self.assertEqual(status["state"], "DISCONNECTED")
        self.assertEqual(status["subscribed_symbols"], 0)
        self.assertFalse(status["live_orders_enabled"])


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from kite_live_stream import KiteLiveStreamService, MAX_SUBSCRIPTIONS, STALE_AFTER_SECONDS


class FakeTicker:
    MODE_QUOTE = "quote"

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
        self.assertEqual(ticker.mode, FakeTicker.MODE_QUOTE)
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

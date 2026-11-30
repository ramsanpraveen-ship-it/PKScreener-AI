import unittest
from unittest.mock import patch

from backend.app.main import forward_paper_live_monitor


class ForwardPaperMonitorTests(unittest.TestCase):
    def test_fresh_quote_only_labels_stop_or_target_threshold(self):
        book = {"trades": [{"status": "OPEN", "symbol": "INFY", "quantity": 2,
                           "entry_price": 100, "stop_loss": 95, "target_price": 110}]}
        with patch("backend.app.main.get_forward_book", return_value=book), \
             patch("backend.app.main.kite_live_stream.latest_quotes", return_value=[
                 {"symbol": "INFY", "last_price": 94, "age_seconds": 1, "fresh": True}
             ]), \
             patch("backend.app.main.kite_live_stream.status", return_value={"state": "LIVE"}):
            result = forward_paper_live_monitor()
        self.assertEqual(result["positions"][0]["state"], "AT_OR_BELOW_STOP")
        self.assertTrue(result["thresholds_are_alerts_not_fills"])
        self.assertFalse(result["live_orders_enabled"])

    def test_stale_or_missing_quotes_do_not_emit_threshold_crossings(self):
        book = {"trades": [{"status": "OPEN", "symbol": "INFY", "quantity": 2,
                           "entry_price": 100, "stop_loss": 95, "target_price": 110}]}
        with patch("backend.app.main.get_forward_book", return_value=book), \
             patch("backend.app.main.kite_live_stream.latest_quotes", return_value=[
                 {"symbol": "INFY", "last_price": 90, "age_seconds": 40, "fresh": False}
             ]), \
             patch("backend.app.main.kite_live_stream.status", return_value={"state": "STALE"}):
            result = forward_paper_live_monitor()
        self.assertEqual(result["positions"][0]["state"], "NO_FRESH_QUOTE")
        self.assertIsNone(result["positions"][0]["last_price"])


if __name__ == "__main__":
    unittest.main()

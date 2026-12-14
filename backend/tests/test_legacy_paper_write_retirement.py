import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from backend.app.main import (
    add_manual_position, add_paper_trade, close_manual_position, close_paper_trade,
    ensure_paper_position_stream,
)


class LegacyPaperWriteRetirementTests(unittest.TestCase):
    def test_legacy_manual_writes_are_retired_without_touching_databases(self):
        actions = (
            lambda: add_manual_position(None),
            lambda: close_manual_position(1, None),
            lambda: add_paper_trade(None),
            lambda: close_paper_trade(1, None),
        )
        for action in actions:
            with self.subTest(action=action), self.assertRaises(HTTPException) as raised:
                action()
            self.assertEqual(raised.exception.status_code, 410)

    def test_open_forward_positions_are_added_to_the_existing_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master_dir = root / "data" / "kite_market_data" / "instruments"
            master_dir.mkdir(parents=True)
            with (master_dir / "kite_nse_instruments_20261201.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["tradingsymbol", "instrument_token", "exchange", "segment", "instrument_type"])
                writer.writeheader()
                writer.writerow({"tradingsymbol": "INFY", "instrument_token": 408065,
                                 "exchange": "NSE", "segment": "NSE", "instrument_type": "EQ"})
            live = {"stream_started": True, "symbols": ["TCS"], "state": "LIVE"}
            with patch("backend.app.main.PROJECT_ROOT", root), \
                 patch("backend.app.main.load_nifty100_universe", return_value=["INFY"]), \
                 patch("backend.app.main.get_forward_book", return_value={"trades": [{"symbol": "INFY", "status": "OPEN"}]}), \
                 patch("backend.app.main.kite_live_stream.status", return_value=live), \
                 patch("backend.app.main.kite_live_stream.add_subscriptions", return_value={**live, "symbols": ["INFY", "TCS"]}) as add:
                result = ensure_paper_position_stream()
        add.assert_called_once_with({"INFY": 408065})
        self.assertEqual(result["paper_position_symbols"], ["INFY"])
        self.assertEqual(result["paper_entry_symbols"], [])
        self.assertTrue(result["automatic_monitoring"])

    def test_next_session_queued_entries_are_subscribed_for_quote_observation(self):
        from datetime import datetime
        from backend.app.main import IST
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master_dir = root / "data" / "kite_market_data" / "instruments"
            master_dir.mkdir(parents=True)
            with (master_dir / "kite_nse_instruments_20261201.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["tradingsymbol", "instrument_token", "exchange", "segment", "instrument_type"])
                writer.writeheader()
                writer.writerow({"tradingsymbol": "INFY", "instrument_token": 408065,
                                 "exchange": "NSE", "segment": "NSE", "instrument_type": "EQ"})
            today = datetime.now(IST).date()
            live = {"stream_started": True, "symbols": ["TCS"], "state": "LIVE"}
            queued = [{"symbol": "INFY", "signal_date": "2026-12-03", "status": "QUEUED"}]
            with patch("backend.app.main.PROJECT_ROOT", root), \
                 patch("backend.app.main.load_nifty100_universe", return_value=["INFY"]), \
                 patch("backend.app.main.get_forward_book", return_value={"trades": queued}), \
                 patch("backend.app.main._next_nse_session", return_value=today), \
                 patch("backend.app.main.kite_live_stream.status", return_value=live), \
                 patch("backend.app.main.kite_live_stream.add_subscriptions", return_value=live) as add:
                result = ensure_paper_position_stream()
        add.assert_called_once_with({"INFY": 408065})
        self.assertEqual(result["paper_position_symbols"], [])
        self.assertEqual(result["paper_entry_symbols"], ["INFY"])
        self.assertTrue(result["automatic_monitoring"])


if __name__ == "__main__":
    unittest.main()

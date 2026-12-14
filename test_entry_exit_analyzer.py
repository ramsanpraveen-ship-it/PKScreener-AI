import unittest

import pandas as pd

from entry_exit_analyzer import analyse_entry_exit


class EntryExitAnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({
            "Close": [100.0] * 100,
            "ATR": [2.0] * 100,
        })
        self.swings = {"recent_swings": [
            {"type": "LOW", "index": 90, "price": 90.0, "date": "2026-11-20"},
        ]}
        self.breakout = {
            "breakout_confirmed": False,
            "breakout_level": 110.0,
        }

    def test_watch_setup_plans_stop_and_target_at_prospective_breakout(self):
        result = analyse_entry_exit(
            self.frame, self.swings, self.breakout,
            symbol="ICICIBANK", allow_unconfirmed_breakout=True,
        )

        self.assertEqual(result["status"], "LEVELS_CALCULATED")
        self.assertEqual(result["entry_price"], 110.0)
        self.assertEqual(result["entry_price_type"], "PROSPECTIVE_BREAKOUT_TRIGGER")
        self.assertEqual(result["stop_loss"], 89.5)
        self.assertEqual(result["target_reference_2r"], 151.0)

    def test_unconfirmed_breakout_remains_rejected_by_default(self):
        result = analyse_entry_exit(self.frame, self.swings, self.breakout)
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "Breakout has not been confirmed")


if __name__ == "__main__":
    unittest.main()

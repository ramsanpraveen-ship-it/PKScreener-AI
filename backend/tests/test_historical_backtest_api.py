import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.app.main import historical_backtest


class HistoricalBacktestApiTests(unittest.TestCase):
    def test_replay_returns_its_universe_manifest_with_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            results = root / "data" / "backtest" / "results"
            results.mkdir(parents=True)
            (results / "backtest_metrics.json").write_text(json.dumps({"trade_count": 12}), encoding="utf-8")
            (results / "backtest_assumptions.json").write_text(json.dumps({"universe": "PIT membership required"}), encoding="utf-8")
            (results / "backtest_trades.csv").write_text("symbol\nINFY\n", encoding="utf-8")
            (root / "data" / "backtest" / "universe_manifest.json").write_text(json.dumps({
                "universe_scope": "Nifty 500 constituents in NSE EQ series",
                "coverage_start": "2025-04-01", "coverage_end": "2026-11-26",
                "performance_start": "2026-05-26", "performance_end": "2026-11-26",
            }), encoding="utf-8")
            with patch("backend.app.main.PROJECT_ROOT", root):
                result = historical_backtest()
        self.assertTrue(result["available"])
        self.assertEqual(result["metrics"]["trade_count"], 12)
        self.assertEqual(result["data_manifest"]["universe_scope"], "Nifty 500 constituents in NSE EQ series")
        self.assertEqual(result["data_manifest"]["performance_start"], "2026-05-26")


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.main import (
    get_intraday_risk_config, intraday_research, intraday_scanner,
    update_intraday_risk_config,
)
from fastapi import HTTPException


class IntradayApiTests(unittest.TestCase):
    def test_research_does_not_fabricate_strategy_metrics(self):
        result = intraday_research()
        self.assertEqual(result["accepted"], [])
        self.assertEqual(len(result["leaderboard"]), 8)
        self.assertTrue(all(row["total_trades"] is None for row in result["leaderboard"]))
        self.assertFalse(result["coverage"]["eligible_for_backtest"])

    def test_scanner_is_nifty100_capped_and_does_not_backfill(self):
        result = intraday_scanner()
        self.assertEqual(result["universe"], "NIFTY100_EQ")
        self.assertEqual(result["universe_count"], 100)
        self.assertEqual(result["maximum_results"], 10)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["accepted_strategies"], [])

    def test_scanner_returns_live_stock_analysis_separately_from_validated_setups(self):
        quote = {"symbol": "AAA", "last_price": 105, "fresh": True,
                 "timestamp_basis": "exchange", "exchange_timestamp": "2026-12-14T10:00:00+05:30",
                 "ohlc": {"open": 101, "high": 106, "low": 100, "close": 100},
                 "average_price": 103, "volume": 1000,
                 "best_bid": 104.9, "best_ask": 105.1}
        with patch("backend.app.main.load_nifty100_universe", return_value=["AAA"]), \
             patch("backend.app.main.get_verified_nifty100_manifest", return_value={"normalized_sha256": "test"}), \
             patch("backend.app.main.kite_live_stream.status", return_value={"state": "LIVE", "connected": True}), \
             patch("backend.app.main.kite_live_stream.latest_quotes", return_value=[
                 {**quote, "symbol": "NIFTY 50", "last_price": 1005,
                  "ohlc": {"open": 1000, "high": 1010, "low": 995, "close": 1000}}, quote]):
            result = intraday_scanner()
        self.assertEqual(len(result["live_analysis"]), 1)
        self.assertEqual(result["live_analysis"][0]["symbol"], "AAA")
        self.assertFalse(result["live_analysis"][0]["paper_entry_eligible"])
        self.assertEqual(result["candidates"], [])

    def test_intraday_risk_settings_persist_separately_and_remain_paper_only(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "intraday.json"
            with patch("backend.app.main._intraday_config_path", return_value=config_path):
                initial = get_intraday_risk_config()
                self.assertEqual(initial["starting_capital"], 100_000)
                saved = update_intraday_risk_config({"max_deployment": 35_000,
                                                     "automatic_paper_trading_enabled": False})
                self.assertEqual(saved["max_deployment"], 35_000)
                self.assertEqual(get_intraday_risk_config()["max_deployment"], 35_000)
                self.assertFalse(saved["live_orders_enabled"])
                with self.assertRaises(HTTPException) as raised:
                    update_intraday_risk_config({"max_risk_per_trade_pct": 0.75})
                self.assertEqual(raised.exception.status_code, 422)
                with self.assertRaises(HTTPException) as raised:
                    update_intraday_risk_config({"live_orders_enabled": True})
                self.assertEqual(raised.exception.status_code, 422)
                enabled = update_intraday_risk_config({"automatic_paper_trading_enabled": True,
                                                       "allow_unvalidated_experimental": True})
                self.assertTrue(enabled["automatic_paper_trading_enabled"])
                self.assertTrue(enabled["allow_unvalidated_experimental"])
                self.assertFalse(enabled["live_orders_enabled"])


if __name__ == "__main__":
    unittest.main()

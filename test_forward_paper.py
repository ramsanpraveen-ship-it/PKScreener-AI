import csv
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

import pandas as pd

from forward_paper import process_fresh_scan
from forward_paper import _connect, get_forward_book, set_risk_profile, approve_signal
from dividend_cash_actions import import_dividend_actions


class ForwardPaperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.scan = self.root / "scan.csv"
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["analysis_date", "candidate_status"])
            writer.writeheader()
            writer.writerow({"analysis_date": "2026-11-27", "candidate_status": "NOT_QUALIFIED"})
        self.meta = self.root / "metadata.json"
        self.meta.write_text(json.dumps({
            "freshness_status": "FRESH", "expected_session": "2026-11-27",
            "benchmark_date": "2026-11-27", "has_analysis_errors": False,
            "stock_dates": {"TEST": "2026-11-27"},
        }), encoding="utf-8")
        self.db = self.root / "paper.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_freshness_metadata_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "metadata is required"):
            process_fresh_scan(self.scan, "2026-11-27", db_path=self.db)

    def test_session_advances_once_with_fresh_metadata(self):
        first = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        second = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        self.assertEqual(first["status"], "PROCESSED")
        self.assertEqual(second["status"], "ALREADY_PROCESSED")

    def test_concurrent_session_runs_advance_once(self):
        db = _connect(self.db)
        db.close()
        def advance(_):
            return process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)["status"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(advance, range(2)))
        self.assertCountEqual(statuses, ["PROCESSED", "ALREADY_PROCESSED"])

    def test_new_paper_signal_persists_risk_and_feature_provenance(self):
        feature_snapshot = {"schema_version": 1, "strategy_version": "baseline_v1",
                            "quality_score": {"score": 77.2, "status": "COMPLETE"}}
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference",
                "stop_loss", "target_price", "latest_price", "relative_strength",
                "confidence_pct", "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({
                "analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 90,
                "target_price": 120, "latest_price": 100, "relative_strength": 12,
                "confidence_pct": 90, "feature_snapshot_json": json.dumps(feature_snapshot),
            })
        bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=bar):
            result = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        self.assertEqual(result["new_signals_queued"], 1)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["strategy_version"], "baseline_v1")
        self.assertEqual(trade["risk_profile_version"], "baseline_fixed_v1")
        self.assertEqual(trade["risk_tier"], "FIXED_LEGACY")
        self.assertEqual(trade["risk_budget"], 500)
        self.assertEqual(json.loads(trade["feature_snapshot_json"])["quality_score"]["score"], 77.2)
        self.assertEqual(len(trade["risk_config_sha256"]), 64)

    def test_existing_paper_database_gains_additive_provenance_columns(self):
        connection = sqlite3.connect(self.db)
        connection.execute("CREATE TABLE forward_trades (id INTEGER PRIMARY KEY, symbol TEXT)")
        connection.commit()
        connection.close()
        db = _connect(self.db)
        columns = {row[1] for row in db.execute("PRAGMA table_info(forward_trades)")}
        db.close()
        self.assertIn("risk_config_sha256", columns)
        self.assertIn("feature_snapshot_json", columns)
        self.assertIn("dividend_cash", columns)

    def test_adaptive_paper_signal_persists_plan_and_requires_manual_approval(self):
        research = {
            "vcp": {"depths_strictly_decreasing": True, "higher_lows": True,
                    "newest_to_oldest_contraction_atr_ratio": 0.8,
                    "average_contraction_volume_ratio": 0.6, "base_duration_sessions": 60},
            "breakout_features": {"nearest_overhead_resistance": 110,
                                   "average_daily_volume_20d": 100_000,
                                   "average_traded_value_20d": 600_000_000,
                                   "relative_volume_20d": 1.8,
                                   "breakout_close_position": 0.82,
                                   "extension_from_pivot_pct": 1.5},
        }
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference", "stop_loss",
                "target_price", "latest_price", "relative_strength", "relative_strength_percentile",
                "confidence_pct", "breakout_level", "breakout_confirmed", "vcp_sequence_pass",
                "relative_strength_pass", "market_regime", "setup_quality_score",
                "sector_classification", "industry", "correlation_group", "correlation_method",
                "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({
                "analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 96, "target_price": 108,
                "latest_price": 100, "relative_strength": 12, "relative_strength_percentile": 90,
                "confidence_pct": 90, "breakout_level": 100, "breakout_confirmed": True,
                "vcp_sequence_pass": True, "relative_strength_pass": True, "market_regime": "BULLISH",
                "setup_quality_score": 90, "sector_classification": "IT", "industry": "Software",
                "correlation_group": "INDUSTRY:SOFTWARE", "correlation_method": "industry_proxy",
                "feature_snapshot_json": json.dumps({
                    "strategy_version": "baseline_v1", "relative_strength_percentile": 90,
                    "market_regime": "BULLISH", "research_features": research,
                }),
            })
        set_risk_profile("adaptive_risk_v1", self.db)
        bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=bar):
            result = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        self.assertEqual(result["new_signals_queued"], 1)
        trade = get_forward_book(self.db)["trades"][0]
        book = get_forward_book(self.db)
        self.assertEqual(trade["risk_profile_version"], "adaptive_risk_v1")
        self.assertEqual(trade["risk_tier"], "EXCEPTIONAL")
        self.assertEqual(trade["status"], "PENDING_APPROVAL")
        self.assertEqual(trade["sector"], "IT")
        self.assertEqual(trade["correlation_method"], "industry_proxy")
        self.assertEqual(json.loads(trade["risk_config_json"])["version"], "adaptive_risk_v1")
        self.assertEqual(book["summary"]["risk_profile"], "adaptive_risk_v1")
        self.assertEqual(book["eligible_setups"][0]["risk_tier"], "EXCEPTIONAL")
        self.assertGreater(book["eligible_setups"][0]["risk_budget"], 0)
        self.assertTrue(approve_signal(trade["id"], self.db))

        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["analysis_date", "candidate_status"])
            writer.writeheader()
            writer.writerow({"analysis_date": "2026-11-30", "candidate_status": "NOT_QUALIFIED"})
        self.meta.write_text(json.dumps({
            "freshness_status": "FRESH", "expected_session": "2026-11-30",
            "benchmark_date": "2026-11-30", "has_analysis_errors": False,
            "stock_dates": {"TEST": "2026-11-30"},
        }), encoding="utf-8")
        next_bar = pd.Series({"Open": 101, "High": 102, "Low": 100, "Close": 101, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=next_bar):
            next_result = process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        self.assertEqual(next_result["trades_opened"], 0)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["status"], "CANCELLED")
        self.assertGreater(trade["actual_risk"], trade["risk_budget"])
        self.assertIn("planned risk budget", trade["exit_reason"])

    def test_unknown_risk_profile_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Risk profile must be"):
            set_risk_profile("unbounded_live_v0", self.db)

    def test_ex_date_dividend_credits_only_prior_close_holder_and_flows_into_net(self):
        action_csv = self.root / "dividends.csv"
        action_csv.write_text(
            "symbol,ex_date,dividend_per_share,source,source_url\n"
            "INFY,2026-11-30,10,NSE corporate action,https://www.nseindia.com/example-action\n",
            encoding="utf-8",
        )
        imported = import_dividend_actions(action_csv, self.db)
        self.assertEqual(imported["inserted"], 1)
        self.assertEqual(import_dividend_actions(action_csv, self.db)["inserted"], 0)
        db = _connect(self.db)
        db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_date,entry_price,fees,holding_sessions)
            VALUES('INFY','2026-11-27',100,95,110,'OPEN',2,'2026-11-27',100,1,1)""")
        db.commit()
        db.close()
        self.scan.write_text("analysis_date,candidate_status\n2026-11-30,NOT_QUALIFIED\n", encoding="utf-8")
        self.meta.write_text(json.dumps({
            "freshness_status": "FRESH", "expected_session": "2026-11-30",
            "benchmark_date": "2026-11-30", "has_analysis_errors": False,
            "stock_dates": {"INFY": "2026-11-30"},
        }), encoding="utf-8")
        stop_bar = pd.Series({"Open": 100, "High": 101, "Low": 94, "Close": 96, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=stop_bar):
            result = process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        self.assertEqual(result["dividend_credits"], 1)
        self.assertEqual(result["dividend_cash_credited"], 20)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["dividend_cash"], 20)
        self.assertAlmostEqual(trade["net_pnl"], (trade["exit_price"] - trade["entry_price"]) * trade["quantity"] - trade["fees"] + 20, places=2)
        self.assertEqual(get_forward_book(self.db)["summary"]["dividend_coverage_status"], "EVENTS_IMPORTED_COVERAGE_UNVERIFIED")

    def test_same_day_entry_does_not_receive_ex_date_dividend(self):
        action_csv = self.root / "dividends.csv"
        action_csv.write_text(
            "symbol,ex_date,dividend_per_share,source,source_url\n"
            "INFY,2026-11-30,10,NSE corporate action,https://www.nseindia.com/example-action\n",
            encoding="utf-8",
        )
        import_dividend_actions(action_csv, self.db)
        db = _connect(self.db)
        db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_date,entry_price,fees,holding_sessions)
            VALUES('INFY','2026-11-30',100,95,110,'OPEN',2,'2026-11-30',100,1,1)""")
        db.commit()
        db.close()
        self.scan.write_text("analysis_date,candidate_status\n2026-11-30,NOT_QUALIFIED\n", encoding="utf-8")
        self.meta.write_text(json.dumps({
            "freshness_status": "FRESH", "expected_session": "2026-11-30",
            "benchmark_date": "2026-11-30", "has_analysis_errors": False,
            "stock_dates": {"INFY": "2026-11-30"},
        }), encoding="utf-8")
        bar = pd.Series({"Open": 100, "High": 101, "Low": 99, "Close": 100, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=bar):
            result = process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        self.assertEqual(result["dividend_credits"], 0)
        self.assertEqual(get_forward_book(self.db)["trades"][0]["dividend_cash"], 0)

    def test_late_import_backfills_closed_position_once(self):
        action_csv = self.root / "dividends.csv"
        action_csv.write_text(
            "symbol,ex_date,dividend_per_share,source,source_url\n"
            "INFY,2026-11-30,10,NSE corporate action,https://www.nseindia.com/example-action\n",
            encoding="utf-8",
        )
        db = _connect(self.db)
        db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_date,entry_price,fees,holding_sessions)
            VALUES('INFY','2026-11-27',100,95,110,'OPEN',2,'2026-11-27',100,1,1)""")
        db.commit()
        db.close()
        self.scan.write_text("analysis_date,candidate_status\n2026-11-30,NOT_QUALIFIED\n", encoding="utf-8")
        self.meta.write_text(json.dumps({
            "freshness_status": "FRESH", "expected_session": "2026-11-30",
            "benchmark_date": "2026-11-30", "has_analysis_errors": False,
            "stock_dates": {"INFY": "2026-11-30"},
        }), encoding="utf-8")
        stop_bar = pd.Series({"Open": 100, "High": 101, "Low": 94, "Close": 96, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=stop_bar):
            process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        before = get_forward_book(self.db)["trades"][0]["net_pnl"]
        imported = import_dividend_actions(action_csv, self.db)
        self.assertEqual(imported["credits_backfilled"], 1)
        self.assertEqual(imported["cash_backfilled"], 20)
        after = get_forward_book(self.db)["trades"][0]["net_pnl"]
        self.assertEqual(after, before + 20)
        self.assertEqual(import_dividend_actions(action_csv, self.db)["credits_backfilled"], 0)


if __name__ == "__main__":
    unittest.main()

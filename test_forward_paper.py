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
from forward_paper import (_connect, get_forward_book, get_mode, set_mode, set_risk_profile,
                           approve_signal, sync_canonical_trade_ledger, process_live_quote_observation,
                           _close_trade, _resolve_quote_entry_observations, process_live_setup_entry)
from dividend_cash_actions import import_dividend_actions
from adaptive_risk import AdaptiveRiskConfig
from forward_paper import _paper_entry_gate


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

    def test_live_quote_simulates_exit_once_and_preserves_source_row(self):
        path = self.root / "quote-paper.sqlite3"
        db = _connect(path)
        cursor = db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_price,entry_date,fees,slippage,holding_sessions,dividend_cash,risk_config_json)
            VALUES('INFY','2026-12-03',100,95,110,'OPEN',2,100,'2026-12-04',0,0,1,0,'{}')""")
        trade_id = cursor.lastrowid
        db.commit()
        db.close()
        observation = {"symbol": "INFY", "last_price": 94, "source": "kite_connect_websocket",
                       "exchange_timestamp": "2026-12-04T04:30:00+00:00",
                       "received_at_utc": "2026-12-04T04:30:01+00:00"}
        now = pd.Timestamp("2026-12-04T04:30:02Z").to_pydatetime()
        with patch("forward_paper.is_nse_trading_day", return_value=True):
            result = process_live_quote_observation(observation, db_path=path, now_utc=now)
            repeated = process_live_quote_observation(observation, db_path=path, now_utc=now)
        db = _connect(path)
        row = db.execute("SELECT status,exit_reason FROM forward_trades WHERE id=?", (trade_id,)).fetchone()
        events = db.execute("SELECT COUNT(*) FROM quote_trigger_events WHERE trade_id=?", (trade_id,)).fetchone()[0]
        db.close()
        self.assertEqual(result[0]["trigger"], "STOP")
        self.assertEqual(repeated, [])
        self.assertEqual((row["status"], row["exit_reason"]), ("CLOSED", "KITE_QUOTE_STOP_SIMULATED"))
        self.assertEqual(events, 1)

    def test_fresh_quote_triggers_risk_checked_live_paper_entry_once(self):
        path = self.root / "entry-quote-paper.sqlite3"
        db = _connect(path)
        trade_id = db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,planned_quantity,
             planned_average_volume,risk_budget)
            VALUES('INFY','2026-12-03',100,95,110,'QUEUED',10,20000,1000)""").lastrowid
        db.commit()
        db.close()
        observation = {"symbol": "INFY", "last_price": 99.5, "source": "kite_connect_websocket",
                       "exchange_timestamp": "2026-12-04T04:30:00+00:00",
                       "received_at_utc": "2026-12-04T04:30:01+00:00"}
        now = pd.Timestamp("2026-12-04T04:30:02Z").to_pydatetime()
        with patch("forward_paper.is_nse_trading_day", return_value=True):
            result = process_live_quote_observation(observation, db_path=path, now_utc=now)
            repeated = process_live_quote_observation(observation, db_path=path, now_utc=now)
        db = _connect(path)
        trade = db.execute("SELECT status,entry_date,entry_price,quantity,entry_fill_status FROM forward_trades WHERE id=?", (trade_id,)).fetchone()
        event = db.execute("SELECT observed_price,entry_limit,trigger,fill_status,assumed_fill_price,filled_quantity FROM quote_entry_trigger_events WHERE trade_id=?", (trade_id,)).fetchone()
        db.close()
        self.assertEqual(result[0]["trade_id"], trade_id)
        self.assertEqual(repeated, [])
        self.assertEqual(trade["status"], "OPEN")
        self.assertEqual(trade["entry_date"], "2026-12-04")
        self.assertGreaterEqual(trade["entry_price"], 99.5)
        self.assertGreater(trade["quantity"], 0)
        self.assertTrue(trade["entry_fill_status"].startswith("LIVE_"))
        self.assertEqual(event["trigger"], "ENTRY_LIMIT_TOUCHED")
        self.assertEqual(event["fill_status"], "LIVE_FILL_CONFIRMED")
        self.assertGreater(event["assumed_fill_price"], 0)
        self.assertEqual(get_forward_book(db_path=path)["entry_trigger_observations"][0]["trade_id"], trade_id)

    def test_live_confirmed_watch_setup_opens_one_paper_trade_in_canonical_book(self):
        path = self.root / "live-watch-paper.sqlite3"
        candidate = {
            "symbol": "INFY", "analysis_date": "2026-12-04", "candidate_status": "SETUP_WATCH",
            "live_status": "BREAKOUT_CONFIRMED", "latest_price": "95", "breakout_level": "100",
            "stop_loss": "90", "target_price": "140", "relative_strength": "30",
            "confidence_pct": "80", "market_regime": "BULLISH", "setup_quality_score": "75",
            "feature_snapshot_json": json.dumps({"research_features": {"breakout_features": {
                "average_daily_volume_20d": 100000}}}),
        }
        observation = {"symbol": "INFY", "last_price": 101, "volume": 12000,
                       "source": "kite_connect_websocket",
                       "exchange_timestamp": "2026-12-07T04:00:00+00:00",
                       "received_at_utc": "2026-12-07T04:00:01+00:00"}
        now = pd.Timestamp("2026-12-07T04:00:02Z").to_pydatetime()
        with patch("forward_paper.is_nse_trading_day", return_value=True), \
             patch("forward_paper._next_nse_session", return_value=pd.Timestamp("2026-12-07").date()), \
             patch("adaptive_risk.load_config", return_value=AdaptiveRiskConfig()):
            result = process_live_setup_entry(observation, candidate, db_path=path, now_utc=now)
            repeated = process_live_setup_entry(observation, candidate, db_path=path, now_utc=now)
        self.assertEqual(result["status"], "PAPER_ENTRY_FILLED")
        self.assertFalse(result["orders_placed"])
        self.assertEqual(repeated["status"], "DUPLICATE_SIGNAL")
        book = get_forward_book(db_path=path)
        live_trade = next(row for row in book["trades"] if row["symbol"] == "INFY")
        self.assertEqual(live_trade["status"], "OPEN")
        self.assertEqual(live_trade["entry_date"], "2026-12-07")
        self.assertGreater(live_trade["quantity"], 0)
        self.assertTrue(live_trade["entry_fill_status"].startswith("LIVE_"))
        self.assertEqual(len(book["entry_trigger_observations"]), 1)

    def test_live_quote_target_limit_has_no_adverse_exit_slippage(self):
        path = self.root / "target-paper.sqlite3"
        db = _connect(path)
        trade_id = db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_price,entry_date,fees,slippage,holding_sessions,dividend_cash,risk_config_json)
            VALUES('INFY','2026-12-03',100,95,110,'OPEN',2,100,'2026-12-04',0,3,1,0,
                   '{"slippage_bps_per_side":100}')""").lastrowid
        db.commit()
        db.close()
        observation = {"symbol": "INFY", "last_price": 112, "source": "kite_connect_websocket",
                       "exchange_timestamp": "2026-12-04T04:30:00+00:00",
                       "received_at_utc": "2026-12-04T04:30:01+00:00"}
        with patch("forward_paper.is_nse_trading_day", return_value=True):
            result = process_live_quote_observation(observation, db_path=path,
                now_utc=pd.Timestamp("2026-12-04T04:30:02Z").to_pydatetime())
        db = _connect(path)
        trade = db.execute("SELECT exit_price,slippage,exit_reason FROM forward_trades WHERE id=?", (trade_id,)).fetchone()
        event = db.execute("SELECT observed_price,assumed_fill_price,trigger FROM quote_trigger_events WHERE trade_id=?", (trade_id,)).fetchone()
        db.close()
        self.assertEqual(result[0]["trigger"], "TARGET")
        self.assertEqual(trade["exit_price"], 110)
        self.assertEqual(trade["slippage"], 3)
        self.assertEqual(trade["exit_reason"], "KITE_QUOTE_TARGET_SIMULATED")
        self.assertEqual(tuple(event), (112, 110, "TARGET"))

    def test_daily_target_limit_has_no_adverse_exit_slippage(self):
        path = self.root / "daily-target-paper.sqlite3"
        db = _connect(path)
        trade_id = db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
             entry_price,entry_date,fees,slippage,holding_sessions,dividend_cash,risk_config_json)
            VALUES('INFY','2026-12-03',100,95,110,'OPEN',2,100,'2026-12-04',0,3,1,0,
                   '{"slippage_bps_per_side":100}')""").lastrowid
        trade = dict(db.execute("SELECT * FROM forward_trades WHERE id=?", (trade_id,)).fetchone())
        _close_trade(db, trade, "2026-12-04", 110, "TARGET", apply_exit_slippage=False)
        closed = db.execute("SELECT exit_price,slippage,exit_reason FROM forward_trades WHERE id=?", (trade_id,)).fetchone()
        db.close()
        self.assertEqual((closed["exit_price"], closed["slippage"], closed["exit_reason"]),
                         (110.0, 3.0, "TARGET"))

    def test_stale_and_after_hours_quotes_leave_open_positions_unchanged(self):
        observations = [
            {"symbol": "INFY", "last_price": 90, "source": "kite_connect_websocket",
             "exchange_timestamp": "2026-12-04T04:30:00+00:00", "received_at_utc": "2026-12-04T04:29:29+00:00"},
            {"symbol": "INFY", "last_price": 90, "source": "kite_connect_websocket",
             "exchange_timestamp": "2026-12-04T10:31:00+00:00", "received_at_utc": "2026-12-04T10:31:01+00:00"},
        ]
        for index, observation in enumerate(observations):
            with self.subTest(index=index):
                path = self.root / f"invalid-quote-{index}.sqlite3"
                db = _connect(path)
                trade_id = db.execute("""INSERT INTO forward_trades
                    (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,
                     entry_price,entry_date,fees,slippage,holding_sessions,dividend_cash,risk_config_json)
                    VALUES('INFY','2026-12-03',100,95,110,'OPEN',2,100,'2026-12-04',0,0,1,0,'{}')""").lastrowid
                db.commit()
                db.close()
                now = pd.Timestamp("2026-12-04T04:30:00Z" if index == 0 else "2026-12-04T10:31:02Z").to_pydatetime()
                with patch("forward_paper.is_nse_trading_day", return_value=True):
                    self.assertEqual(process_live_quote_observation(observation, db_path=path, now_utc=now), [])
                db = _connect(path)
                status = db.execute("SELECT status FROM forward_trades WHERE id=?", (trade_id,)).fetchone()[0]
                event_count = db.execute("SELECT COUNT(*) FROM quote_trigger_events").fetchone()[0]
                db.close()
                self.assertEqual(status, "OPEN")
                self.assertEqual(event_count, 0)

    def test_new_paper_book_defaults_to_automatic_mode(self):
        self.assertEqual(get_mode(self.db), "auto")

    def test_old_execution_preference_migrates_without_changing_trade_states(self):
        connection = sqlite3.connect(self.db)
        connection.execute("CREATE TABLE paper_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO paper_settings VALUES('mode','ask')")
        connection.execute("CREATE TABLE forward_trades (id INTEGER PRIMARY KEY, status TEXT)")
        connection.execute("INSERT INTO forward_trades VALUES(1,'PENDING_APPROVAL')")
        connection.commit()
        connection.close()
        db = _connect(self.db)
        state = db.execute("SELECT status FROM forward_trades WHERE id=1").fetchone()[0]
        db.close()
        self.assertEqual(get_mode(self.db), "auto")
        self.assertEqual(state, "PENDING_APPROVAL")
        self.assertFalse(approve_signal(1, self.db))

    def test_manual_and_threshold_approval_modes_are_not_available(self):
        with self.assertRaises(ValueError):
            set_mode("ask", self.db)
        with self.assertRaises(ValueError):
            set_mode("manual", self.db)

    def test_daily_loss_limit_stops_new_paper_entries(self):
        db = _connect(self.db)
        db.execute("INSERT INTO forward_trades(symbol,signal_date,reference_close,stop_loss,target_price,status,exit_date,net_pnl) VALUES('LOSS','2026-11-26',100,90,120,'CLOSED','2026-11-27',-2500)")
        db.commit()
        reason = _paper_entry_gate(db, "2026-11-27", AdaptiveRiskConfig())
        db.close()
        self.assertTrue(reason.startswith("DAILY_LOSS_LIMIT"))

    def test_drawdown_breaker_stops_new_entries(self):
        db = _connect(self.db)
        db.execute("INSERT INTO forward_trades(symbol,signal_date,reference_close,stop_loss,target_price,status,exit_date,net_pnl) VALUES('LOSS','2026-11-25',100,90,120,'CLOSED','2026-11-26',-11000)")
        db.commit()
        reason = _paper_entry_gate(db, "2026-11-27", AdaptiveRiskConfig())
        db.close()
        self.assertTrue(reason.startswith("MAX_DRAWDOWN_CIRCUIT_BREAKER"))

    def test_daily_entry_cap_is_counted_from_fills(self):
        db = _connect(self.db)
        db.execute("INSERT INTO forward_trades(symbol,signal_date,reference_close,stop_loss,target_price,status,entry_date,quantity) VALUES('A','2026-11-26',100,90,120,'OPEN','2026-11-27',1)")
        db.execute("INSERT INTO forward_trades(symbol,signal_date,reference_close,stop_loss,target_price,status,entry_date,quantity) VALUES('B','2026-11-26',100,90,120,'OPEN','2026-11-27',1)")
        db.execute("INSERT INTO forward_trades(symbol,signal_date,reference_close,stop_loss,target_price,status,entry_date,quantity) VALUES('C','2026-11-26',100,90,120,'CLOSED','2026-11-27',1)")
        db.commit()
        reason = _paper_entry_gate(db, "2026-11-27", AdaptiveRiskConfig())
        db.close()
        self.assertTrue(reason.startswith("MAX_ENTRIES_PER_DAY"))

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

    def test_paper_engine_does_not_bypass_scanner_qualification_gate(self):
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference",
                "stop_loss", "target_price", "latest_price", "eligible_for_paper", "rank", "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({
                "analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 90,
                "target_price": 120, "latest_price": 100, "eligible_for_paper": "false", "rank": 1,
            })
        with patch("forward_paper._session_bar") as session_bar:
            result = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        self.assertEqual(result["new_signals_queued"], 0)
        self.assertEqual(get_forward_book(self.db)["trades"], [])
        session_bar.assert_not_called()

    def test_new_paper_signal_persists_risk_and_feature_provenance(self):
        feature_snapshot = {"schema_version": 1, "strategy_version": "baseline_v1",
                            "quality_score": {"score": 77.2, "status": "COMPLETE"}}
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference",
                "stop_loss", "target_price", "latest_price", "relative_strength",
                "confidence_pct", "feature_snapshot_json", "eligible_for_paper", "rank",
            ])
            writer.writeheader()
            writer.writerow({
                "analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 90,
                "target_price": 125, "latest_price": 100, "relative_strength": 12,
                "confidence_pct": 90, "feature_snapshot_json": json.dumps(feature_snapshot),
                "eligible_for_paper": "true",
                "rank": 1,
            })
        bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100000})
        with patch("forward_paper._session_bar", return_value=bar):
            result = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
        self.assertEqual(result["new_signals_queued"], 1)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["strategy_version"], "baseline_v1")
        self.assertEqual(trade["risk_profile_version"], "baseline_fixed_v1")
        self.assertEqual(trade["risk_tier"], "FIXED_LEGACY")
        saved_risk_config = json.loads(trade["risk_config_json"])
        self.assertEqual(trade["risk_budget"],
                         saved_risk_config["starting_capital"] * saved_risk_config["max_risk_per_trade_pct"] / 100)
        self.assertEqual(json.loads(trade["feature_snapshot_json"])["quality_score"]["score"], 77.2)
        self.assertEqual(len(trade["risk_config_sha256"]), 64)

    def test_next_session_fill_respects_volume_cap_and_records_partial_quantity(self):
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference",
                "stop_loss", "target_price", "latest_price", "eligible_for_paper", "rank", "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({"analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                             "symbol": "INFY", "entry_reference": 100, "stop_loss": 90,
                             "target_price": 125, "latest_price": 100,
                             "eligible_for_paper": "true", "rank": 1,
                             "feature_snapshot_json": json.dumps({"research_features": {
                                 "breakout_features": {"average_daily_volume_20d": 100}}})})
        signal_bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100000})
        fill_bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100})
        with patch("forward_paper._session_bar", side_effect=[signal_bar, fill_bar]):
            queued = process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
            self.assertEqual(queued["new_signals_queued"], 1)
            with self.scan.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=["analysis_date", "candidate_status"])
                writer.writeheader()
                writer.writerow({"analysis_date": "2026-11-30", "candidate_status": "NOT_QUALIFIED"})
            self.meta.write_text(json.dumps({"freshness_status": "FRESH", "expected_session": "2026-11-30",
                "benchmark_date": "2026-11-30", "has_analysis_errors": False,
                "stock_dates": {"TEST": "2026-11-30"}}), encoding="utf-8")
            opened = process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        self.assertEqual(opened["trades_opened"], 1)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["status"], "OPEN")
        self.assertEqual(trade["quantity"], 1)  # 1% of the signal-date 100-share average volume
        self.assertEqual(trade["entry_fill_status"], "PARTIAL")
        self.assertGreater(trade["unfilled_quantity"], 0)

    def test_next_session_limit_order_expires_without_touch(self):
        with self.scan.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "analysis_date", "candidate_status", "symbol", "entry_reference", "stop_loss",
                "target_price", "latest_price", "eligible_for_paper", "rank", "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({"analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 90, "target_price": 125,
                "latest_price": 100, "eligible_for_paper": "true", "rank": 1,
                "feature_snapshot_json": json.dumps({"research_features": {"breakout_features": {
                    "average_daily_volume_20d": 10000}}})})
        signal_bar = pd.Series({"Open": 100, "High": 102, "Low": 99, "Close": 100, "Volume": 100000})
        no_touch_bar = pd.Series({"Open": 105, "High": 108, "Low": 101, "Close": 106, "Volume": 100000})
        with patch("forward_paper._session_bar", side_effect=[signal_bar, no_touch_bar]):
            process_fresh_scan(self.scan, "2026-11-27", self.meta, self.db)
            self.scan.write_text("analysis_date,candidate_status\n2026-11-30,NOT_QUALIFIED\n", encoding="utf-8")
            self.meta.write_text(json.dumps({"freshness_status": "FRESH", "expected_session": "2026-11-30",
                "benchmark_date": "2026-11-30", "has_analysis_errors": False,
                "stock_dates": {"TEST": "2026-11-30"}}), encoding="utf-8")
            process_fresh_scan(self.scan, "2026-11-30", self.meta, self.db)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["status"], "CANCELLED")
        self.assertEqual(trade["exit_reason"], "NO_ENTRY_LIMIT_TOUCH")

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
        self.assertIn("slippage", columns)
        self.assertIn("entry_fill_status", columns)
        self.assertIn("unfilled_quantity", columns)
        self.assertIn("planned_average_volume", columns)

    def test_canonical_ledger_sync_is_idempotent_and_labels_unknown_forward_costs(self):
        db = _connect(self.db)
        db.execute("""INSERT INTO forward_trades
            (symbol,signal_date,reference_close,stop_loss,target_price,status,quantity,planned_quantity,
             entry_price,exit_date,exit_price,fees,net_pnl)
            VALUES('INFY','2026-01-02',100,90,120,'CLOSED',2,2,100,'2026-01-08',110,1,19)""")
        db.commit()
        db.close()
        legacy = {"id": "legacy_paper_trades:4", "record_source": "legacy_paper_trades",
                  "symbol": "TCS", "signal_date": "2026-01-03", "status": "CLOSED",
                  "net_pnl": None, "gross_pnl_before_costs": 25, "accounting_basis": "GROSS_BEFORE_COSTS"}
        first = sync_canonical_trade_ledger([legacy], self.db)
        second = sync_canonical_trade_ledger([legacy], self.db)
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        db = _connect(self.db)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM forward_trades").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM canonical_trade_ledger").fetchone()[0], 2)
        db.close()
        forward = next(row for row in second if row["record_source"] == "forward_paper")
        self.assertEqual(forward["accounting_basis"], "NET_COSTS_SLIPPAGE_UNKNOWN")
        self.assertEqual(forward["gross_pnl_before_costs"], 20.0)
        legacy["gross_pnl_before_costs"] = 30
        third = sync_canonical_trade_ledger([legacy], self.db)
        self.assertEqual(len(third), 2)
        self.assertEqual(next(row for row in third if row["record_source"] == "legacy_paper_trades")["gross_pnl_before_costs"], 30)

    def test_adaptive_paper_signal_persists_plan_and_queues_automatically(self):
        research = {
            "vcp": {"depths_strictly_decreasing": True, "higher_lows": True,
                    "newest_to_oldest_contraction_atr_ratio": 0.8,
                    "average_contraction_volume_ratio": 0.6, "base_duration_sessions": 60},
            "breakout_features": {"nearest_overhead_resistance": 120,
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
                "eligible_for_paper", "rank",
                "feature_snapshot_json",
            ])
            writer.writeheader()
            writer.writerow({
                "analysis_date": "2026-11-27", "candidate_status": "BREAKOUT_CONFIRMED",
                "symbol": "INFY", "entry_reference": 100, "stop_loss": 96, "target_price": 110,
                "latest_price": 100, "relative_strength": 12, "relative_strength_percentile": 90,
                "confidence_pct": 90, "breakout_level": 100, "breakout_confirmed": True,
                "vcp_sequence_pass": True, "relative_strength_pass": True, "market_regime": "BULLISH",
                "setup_quality_score": 90, "sector_classification": "IT", "industry": "Software",
                "correlation_group": "INDUSTRY:SOFTWARE", "correlation_method": "industry_proxy",
                "eligible_for_paper": "true",
                "rank": 1,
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
        self.assertEqual(trade["status"], "QUEUED")
        self.assertEqual(trade["sector"], "IT")
        self.assertEqual(trade["correlation_method"], "industry_proxy")
        self.assertEqual(json.loads(trade["risk_config_json"])["version"], "adaptive_risk_v1")
        self.assertFalse(json.loads(trade["risk_config_json"])["require_manual_approval"])
        self.assertEqual(book["summary"]["risk_profile"], "adaptive_risk_v1")
        self.assertEqual(book["eligible_setups"][0]["risk_tier"], "EXCEPTIONAL")
        self.assertGreater(book["eligible_setups"][0]["risk_budget"], 0)
        self.assertFalse(approve_signal(trade["id"], self.db))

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
        self.assertEqual(next_result["trades_opened"], 1)
        trade = get_forward_book(self.db)["trades"][0]
        self.assertEqual(trade["status"], "OPEN")
        self.assertLessEqual(trade["actual_risk"], trade["risk_budget"])
        self.assertEqual(trade["entry_price"], 100)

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
             entry_date,entry_price,fees,holding_sessions,slippage)
            VALUES('INFY','2026-11-27',100,95,110,'OPEN',2,'2026-11-27',100,1,1,0.05)""")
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
        self.assertGreater(trade["slippage"], 0)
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

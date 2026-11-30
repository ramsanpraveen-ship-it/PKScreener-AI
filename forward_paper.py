"""Idempotent daily forward-paper simulator; never places broker orders."""
import csv
import hashlib
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from market_data import _nse_eq_bar
from nse_calendar import is_nse_trading_day
from risk_manager import (MAX_DEPLOYMENT, MAX_OPEN_POSITIONS,
                          MAX_POSITION_VALUE, MAX_RISK_PER_TRADE,
                          MAX_AGGREGATE_OPEN_RISK)

DB_PATH = Path(__file__).resolve().parent / "data" / "forward_paper.sqlite3"
SLIPPAGE_BPS_PER_SIDE = 5.0
AUTO_CONFIDENCE_THRESHOLD = 90.0
LEGACY_RISK_PROFILE_VERSION = "baseline_fixed_v1"


def _connect(path=DB_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS paper_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT OR IGNORE INTO paper_settings(key,value) VALUES('mode','ask')")
    db.execute("INSERT OR IGNORE INTO paper_settings(key,value) VALUES('risk_profile','baseline_fixed_v1')")
    db.execute("""CREATE TABLE IF NOT EXISTS paper_sessions (
        session_date TEXT PRIMARY KEY, scan_file TEXT NOT NULL, processed_at TEXT DEFAULT CURRENT_TIMESTAMP,
        queued INTEGER NOT NULL DEFAULT 0, opened INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
        rejected INTEGER NOT NULL DEFAULT 0
    )""")
    session_columns = {row[1] for row in db.execute("PRAGMA table_info(paper_sessions)")}
    if "rejected" not in session_columns:
        db.execute("ALTER TABLE paper_sessions ADD COLUMN rejected INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS forward_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, signal_date TEXT NOT NULL,
        signal_rank REAL NOT NULL DEFAULT 0, confidence_pct REAL NOT NULL DEFAULT 0, reference_close REAL NOT NULL,
        stop_loss REAL NOT NULL, target_price REAL NOT NULL,
        status TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
        planned_quantity INTEGER NOT NULL DEFAULT 0,
        entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
        exit_reason TEXT, fees REAL NOT NULL DEFAULT 0, net_pnl REAL,
        mark_price REAL, unrealized_pnl REAL, holding_sessions INTEGER NOT NULL DEFAULT 0,
        dividend_cash REAL NOT NULL DEFAULT 0,
        strategy_version TEXT, risk_profile_version TEXT, risk_profile_status TEXT,
        risk_tier TEXT, risk_budget REAL, planned_risk REAL, actual_risk REAL,
        risk_config_json TEXT, risk_config_sha256 TEXT, feature_snapshot_json TEXT,
        sector TEXT, industry TEXT, correlation_group TEXT, correlation_method TEXT,
        setup_quality_score REAL, market_regime TEXT,
        UNIQUE(symbol, signal_date)
    )""")
    existing_columns = {row[1] for row in db.execute("PRAGMA table_info(forward_trades)")}
    migrations = {
        "strategy_version": "TEXT", "risk_profile_version": "TEXT", "risk_profile_status": "TEXT",
        "risk_tier": "TEXT", "risk_budget": "REAL", "planned_risk": "REAL", "actual_risk": "REAL",
        "risk_config_json": "TEXT", "risk_config_sha256": "TEXT", "feature_snapshot_json": "TEXT",
        "sector": "TEXT", "industry": "TEXT", "correlation_group": "TEXT", "correlation_method": "TEXT",
        "setup_quality_score": "REAL", "market_regime": "TEXT",
        "dividend_cash": "REAL NOT NULL DEFAULT 0",
    }
    for column, data_type in migrations.items():
        if column not in existing_columns:
            db.execute(f"ALTER TABLE forward_trades ADD COLUMN {column} {data_type}")
    db.execute("""CREATE TABLE IF NOT EXISTS dividend_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, ex_date TEXT NOT NULL,
        dividend_per_share REAL NOT NULL, source TEXT NOT NULL, source_url TEXT NOT NULL,
        UNIQUE(symbol, ex_date, dividend_per_share, source_url)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS forward_dividend_credits (
        id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL,
        dividend_action_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
        amount REAL NOT NULL, credited_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(trade_id, dividend_action_id)
    )""")
    db.commit()
    return db


def _legacy_risk_snapshot():
    from risk_manager import (
        MAX_AGGREGATE_OPEN_RISK, MAX_DEPLOYMENT, MAX_OPEN_POSITIONS,
        MAX_POSITION_VALUE, MAX_RISK_PER_TRADE, TOTAL_CAPITAL,
    )
    snapshot = {
        "version": LEGACY_RISK_PROFILE_VERSION,
        "starting_capital": TOTAL_CAPITAL,
        "max_deployment": MAX_DEPLOYMENT,
        "max_positions": MAX_OPEN_POSITIONS,
        "max_position_value": MAX_POSITION_VALUE,
        "max_risk_per_trade": MAX_RISK_PER_TRADE,
        "max_aggregate_open_risk": MAX_AGGREGATE_OPEN_RISK,
        "slippage_bps_per_side": SLIPPAGE_BPS_PER_SIDE,
        "cost_method": "backtest_engine effective-dated statutory charges; brokerage assumed zero",
        "live_orders_enabled": False,
        "manual_approval_required": True,
    }
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return snapshot, payload, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_risk_profile(db_path=DB_PATH):
    db = _connect(db_path)
    try:
        row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        return row[0] if row else LEGACY_RISK_PROFILE_VERSION
    finally:
        db.close()


def set_risk_profile(profile, db_path=DB_PATH):
    if profile not in {LEGACY_RISK_PROFILE_VERSION, "adaptive_risk_v1"}:
        raise ValueError("Risk profile must be baseline_fixed_v1 or adaptive_risk_v1")
    db = _connect(db_path)
    try:
        db.execute("INSERT OR REPLACE INTO paper_settings(key,value) VALUES('risk_profile',?)", (profile,))
        db.commit()
    finally:
        db.close()
    return profile


def get_mode(db_path=DB_PATH):
    db = _connect(db_path)
    try:
        row = db.execute("SELECT value FROM paper_settings WHERE key='mode'").fetchone()
        return row[0] if row else "ask"
    finally:
        db.close()


def set_mode(mode, db_path=DB_PATH):
    if mode not in {"manual", "ask", "auto"}:
        raise ValueError("Mode must be manual, ask, or auto")
    db = _connect(db_path)
    try:
        db.execute("INSERT OR REPLACE INTO paper_settings(key,value) VALUES('mode',?)", (mode,))
        if mode == "manual":
            db.execute("UPDATE forward_trades SET status='PENDING_APPROVAL' WHERE status='QUEUED'")
        elif mode == "ask":
            db.execute("UPDATE forward_trades SET status='PENDING_APPROVAL' WHERE status='QUEUED' AND confidence_pct < ?", (AUTO_CONFIDENCE_THRESHOLD,))
            db.execute("UPDATE forward_trades SET status='QUEUED' WHERE status='PENDING_APPROVAL' AND confidence_pct >= ?", (AUTO_CONFIDENCE_THRESHOLD,))
        else:
            db.execute("UPDATE forward_trades SET status='QUEUED' WHERE status='PENDING_APPROVAL'")
        db.commit()
    finally:
        db.close()
    return mode


def approve_signal(trade_id, db_path=DB_PATH):
    db = _connect(db_path)
    try:
        cursor = db.execute("UPDATE forward_trades SET status='QUEUED' WHERE id=? AND status='PENDING_APPROVAL'", (trade_id,))
        db.commit()
        return cursor.rowcount == 1
    finally:
        db.close()


def _number(row, key):
    try:
        value = float(row.get(key, ""))
        return value if pd.notna(value) else None
    except (TypeError, ValueError):
        return None


def _csv_bool(row, key):
    value = str(row.get(key, "")).strip().lower()
    return True if value in {"true", "1", "yes"} else False if value in {"false", "0", "no"} else None


def _adaptive_account_and_positions(db, config):
    closed = db.execute("SELECT COALESCE(SUM(net_pnl),0) FROM forward_trades WHERE status='CLOSED'").fetchone()[0]
    open_rows = db.execute("SELECT * FROM forward_trades WHERE status='OPEN'").fetchall()
    unrealized = sum(float(item["unrealized_pnl"] or 0) for item in open_rows)
    equity = max(0.01, float(config.starting_capital) + float(closed or 0) + unrealized)
    positions = []
    deployed = aggregate_risk = 0.0
    for trade in open_rows:
        quantity = int(trade["quantity"])
        market_value = float(trade["entry_price"]) * quantity
        risk = float(trade["actual_risk"] or max(0.0, (float(trade["entry_price"]) - float(trade["stop_loss"])) * quantity))
        deployed += market_value
        aggregate_risk += risk
        positions.append({
            "risk": risk, "market_value": market_value,
            "sector": trade["sector"], "correlation_group": trade["correlation_group"],
        })
    return {
        "equity": equity, "deployed_capital": deployed,
        "available_cash": max(0.0, equity - deployed),
        "aggregate_open_risk": aggregate_risk,
    }, positions


def _adaptive_signal_plan(db, row, entry, stop):
    from adaptive_risk import load_config, calculate_adaptive_trade_plan

    config = load_config()
    try:
        snapshot = json.loads(str(row.get("feature_snapshot_json") or ""))
    except (json.JSONDecodeError, TypeError):
        snapshot = {}
    features = snapshot.get("research_features") or {}
    vcp = features.get("vcp") or {}
    breakout = features.get("breakout_features") or {}
    rs_percentile = _number(row, "relative_strength_percentile")
    quality_score = _number(row, "setup_quality_score")
    sector = str(row.get("sector_classification") or "").strip()
    correlation_group = str(row.get("correlation_group") or "").strip()
    average_volume = _number(breakout, "average_daily_volume_20d")
    traded_value = _number(breakout, "average_traded_value_20d")
    regime = str(row.get("market_regime") or "").upper()
    relative_volume = _number(breakout, "relative_volume_20d")
    close_position = _number(breakout, "breakout_close_position")
    extension = _number(breakout, "extension_from_pivot_pct")
    resistance = _number(breakout, "nearest_overhead_resistance")
    target = None
    scale = None
    adjusted_close = _number(row, "latest_price")
    if adjusted_close and adjusted_close > 0:
        scale = float(entry) / adjusted_close
    if resistance and scale:
        target = resistance * scale
    candidate = {
        "symbol": row.get("symbol"), "entry_price": entry, "stop_loss": stop,
        "target_price": target,
        "entry_trigger": (f"Next-session entry after close above {row.get('breakout_level')} breakout level"
                          if row.get("breakout_level") else None),
        "stop_reason": "Recent confirmed structural swing low with ATR buffer",
        "target_reason": "Nearest measured overhead resistance" if target else None,
        "invalidation_conditions": ["Entry gaps through the configured extension cap",
                                    "Structural stop is breached", "Required quality or data gates fail"],
        "setup_quality_score": quality_score,
        "relative_strength_percentile": rs_percentile,
        "market_regime": regime,
        "vcp_pass": _csv_bool(row, "vcp_sequence_pass") is True,
        "relative_strength_pass": _csv_bool(row, "relative_strength_pass") is True,
        "breakout_confirmed": _csv_bool(row, "breakout_confirmed") is True,
        "liquidity_pass": bool(traded_value is not None and traded_value >= 50_000_000),
        "sector": sector, "correlation_group": correlation_group,
        "average_daily_volume": average_volume,
        "exceptional_checks_pass": bool(
            quality_score is not None and quality_score >= config.exceptional_score_minimum
            and rs_percentile is not None and rs_percentile >= 80 and regime == "BULLISH"
            and relative_volume is not None and relative_volume >= 1.5
            and close_position is not None and close_position >= 0.7
            and extension is not None and 0 <= extension <= 5
            and bool(sector) and bool(correlation_group)
        ),
    }
    account, positions = _adaptive_account_and_positions(db, config)
    plan = calculate_adaptive_trade_plan(candidate, account, positions, config)
    return plan, candidate, config, account


def _session_bar(symbol, day):
    # Use exact-date raw NSE EQ OHLC for fills and P&L. Yahoo's auto-adjusted
    # history can revise past prices after dividends and split events.
    frame, _source = _nse_eq_bar(symbol, pd.Timestamp(day).date())
    if len(frame) != 1 or frame.empty:
        raise ValueError(f"{symbol}: expected one official EQ candle for {day}")
    return frame.iloc[0]


def _next_nse_session(day):
    candidate = pd.Timestamp(day).date() + timedelta(days=1)
    while not is_nse_trading_day(candidate):
        candidate += timedelta(days=1)
    return candidate


def _close_trade(db, trade, day, raw_price, reason):
    slip = SLIPPAGE_BPS_PER_SIDE / 10_000
    exit_price = float(raw_price) * (1 - slip)
    entry_price = float(trade["entry_price"])
    qty = int(trade["quantity"])
    # Statutory NSE delivery charges, with no assumed broker brokerage.
    from backtest_engine import BacktestConfig, _fee_rate
    cfg = BacktestConfig(slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE)
    exit_fees = exit_price * qty * _fee_rate(pd.Timestamp(day), "sell", cfg)
    entry_fees = float(trade["fees"])
    dividend_cash = float(trade.get("dividend_cash", 0) or 0)
    net = (exit_price - entry_price) * qty - entry_fees - exit_fees + dividend_cash
    db.execute("""UPDATE forward_trades SET status='CLOSED', exit_date=?, exit_price=?,
        exit_reason=?, fees=?, net_pnl=?, holding_sessions=?, dividend_cash=? WHERE id=?""",
        (str(day), round(exit_price, 4), reason, round(entry_fees + exit_fees, 2),
         round(net, 2), int(trade["holding_sessions"]), round(dividend_cash, 2), trade["id"]))


def _credit_ex_date_dividends(db, ex_date):
    actions = db.execute("SELECT * FROM dividend_actions WHERE ex_date=? ORDER BY id", (str(ex_date),)).fetchall()
    credits = 0
    amount_total = 0.0
    for action in actions:
        positions = db.execute("""SELECT * FROM forward_trades WHERE symbol=? AND status='OPEN'
            AND entry_date < ?""", (action["symbol"], str(ex_date))).fetchall()
        for position in positions:
            quantity = int(position["quantity"])
            amount = round(float(action["dividend_per_share"]) * quantity, 2)
            cursor = db.execute("""INSERT OR IGNORE INTO forward_dividend_credits
                (trade_id,dividend_action_id,quantity,amount) VALUES(?,?,?,?)""",
                (position["id"], action["id"], quantity, amount))
            if cursor.rowcount:
                db.execute("UPDATE forward_trades SET dividend_cash=dividend_cash+?,unrealized_pnl=COALESCE(unrealized_pnl,0)+? WHERE id=?",
                           (amount, amount, position["id"]))
                credits += 1
                amount_total += amount
    return credits, round(amount_total, 2)


def process_fresh_scan(results_file, expected_session, metadata_file=None, db_path=DB_PATH):
    """Advance one completed session exactly once; stale scans are rejected."""
    results_file = Path(results_file)
    expected = str(expected_session)
    if metadata_file is None:
        raise ValueError("Freshness metadata is required; paper book did not advance")
    import json
    meta = json.loads(Path(metadata_file).read_text(encoding="utf-8"))
    dates = meta.get("stock_dates") or {}
    if (meta.get("freshness_status") != "FRESH"
            or meta.get("expected_session") != expected
            or meta.get("benchmark_date") != expected
            or meta.get("has_analysis_errors") is not False
            or not dates or any(str(v) != expected for v in dates.values())):
        raise ValueError("Freshness gate closed; paper book did not advance")
    with results_file.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows or any(row.get("analysis_date") != expected for row in rows):
        raise ValueError("Scan rows are empty or do not match the expected session")

    db = _connect(db_path)
    try:
        # Serialize check, book advancement, and session marker as one write transaction.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM paper_sessions WHERE session_date=?", (expected,)).fetchone():
            db.rollback()
            return {"status": "ALREADY_PROCESSED", "session_date": expected}
        # Advance existing open positions using the exact completed daily candle.
        closed = opened = 0
        dividend_credit_count, dividend_credit_amount = _credit_ex_date_dividends(db, expected)
        open_trades = db.execute("SELECT * FROM forward_trades WHERE status='OPEN'").fetchall()
        for trade in open_trades:
            bar = _session_bar(trade["symbol"], expected)
            op, hi, lo, cl = map(float, (bar["Open"], bar["High"], bar["Low"], bar["Close"]))
            stop, target = float(trade["stop_loss"]), float(trade["target_price"])
            sessions_held = int(trade["holding_sessions"]) + 1
            reason = price = None
            if op <= stop:
                reason, price = "STOP_GAP", op
            elif op >= target:
                reason, price = "TARGET_GAP", op
            elif lo <= stop and hi >= target:
                reason, price = "STOP_BOTH_TOUCHED", stop
            elif lo <= stop:
                reason, price = "STOP", stop
            elif hi >= target:
                reason, price = "TARGET", target
            elif sessions_held >= 20:
                reason, price = "TIME_EXIT_20_SESSIONS", cl
            mark = cl * (1 - SLIPPAGE_BPS_PER_SIDE / 10_000)
            from backtest_engine import BacktestConfig, _fee_rate
            cfg = BacktestConfig(slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE)
            estimated_sell_fee = mark * int(trade["quantity"]) * _fee_rate(pd.Timestamp(expected), "sell", cfg)
            unrealized = ((mark - float(trade["entry_price"])) * int(trade["quantity"])
                          - float(trade["fees"]) - estimated_sell_fee + float(trade["dividend_cash"] or 0))
            db.execute("UPDATE forward_trades SET holding_sessions=?,mark_price=?,unrealized_pnl=? WHERE id=?",
                       (sessions_held, round(mark, 4), round(unrealized, 2), trade["id"]))
            if reason:
                trade = dict(trade)
                trade["holding_sessions"] = sessions_held
                _close_trade(db, trade, expected, price, reason)
                closed += 1

        # Execute prior-session confirmed signals at today's open. Rank high RS first.
        queued = db.execute("SELECT * FROM forward_trades WHERE status='QUEUED' AND signal_date<? ORDER BY signal_rank DESC, symbol", (expected,)).fetchall()
        active = db.execute("SELECT * FROM forward_trades WHERE status='OPEN'").fetchall()
        deployed = sum(float(t["entry_price"]) * int(t["quantity"]) for t in active)
        aggregate_risk = sum(float(t["actual_risk"] or max(0.0, (float(t["entry_price"]) - float(t["stop_loss"])) * int(t["quantity"]))) for t in active)
        for trade in queued:
            signal_day = pd.Timestamp(trade["signal_date"]).date()
            if _next_nse_session(signal_day).isoformat() != expected:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='MISSED_NEXT_SESSION_ENTRY' WHERE id=?", (trade["id"],))
                continue
            bar = _session_bar(trade["symbol"], expected)
            op = float(bar["Open"])
            entry = op * (1 + SLIPPAGE_BPS_PER_SIDE / 10_000)
            ref, stop = float(trade["reference_close"]), float(trade["stop_loss"])
            target = float(trade["target_price"])
            adaptive = trade["risk_profile_version"] == "adaptive_risk_v1"
            adaptive_config = None
            if adaptive:
                from adaptive_risk import AdaptiveRiskConfig, calculate_actual_fill_risk
                try:
                    saved_config = json.loads(trade["risk_config_json"] or "{}")
                    saved_config.pop("version", None)
                    adaptive_config = AdaptiveRiskConfig(**saved_config).validate()
                except (TypeError, ValueError, json.JSONDecodeError):
                    db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='INVALID_SAVED_RISK_CONFIG' WHERE id=?", (trade["id"],))
                    continue
            max_positions = adaptive_config.max_positions if adaptive_config else MAX_OPEN_POSITIONS
            if entry > ref * 1.05 or entry <= stop or entry >= target or len(active) >= max_positions:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason=? WHERE id=?",
                           ("GAP_OR_CAPACITY_RULE", trade["id"]))
                continue
            from backtest_engine import BacktestConfig, _fee_rate
            cfg = BacktestConfig(slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE)
            buy_fee_rate = _fee_rate(pd.Timestamp(expected), "buy", cfg)
            sell_fee_rate = _fee_rate(pd.Timestamp(expected), "sell", cfg)
            expected_stop = stop * (1 - SLIPPAGE_BPS_PER_SIDE / 10_000)
            risk_per_share = entry * (1 + buy_fee_rate) - expected_stop * (1 - sell_fee_rate)
            if adaptive:
                qty = int(trade["planned_quantity"])
                risk_budget = float(trade["risk_budget"] or 0)
                fill_check = calculate_actual_fill_risk(entry, stop, qty, risk_budget, adaptive_config)
                if not fill_check["allowed_to_open"]:
                    db.execute("UPDATE forward_trades SET status='CANCELLED', actual_risk=?, exit_reason=? WHERE id=?",
                               (fill_check.get("actual_risk_including_costs"), fill_check.get("reason") or fill_check["status"], trade["id"]))
                    continue
                actual_risk = float(fill_check["actual_risk_including_costs"])
                _account, _positions = _adaptive_account_and_positions(db, adaptive_config)
                aggregate_cap = _account["equity"] * adaptive_config.max_aggregate_open_risk_pct / 100
                deployment_cap = min(adaptive_config.max_deployment, _account["equity"])
                room = min(adaptive_config.max_position_value, deployment_cap - deployed, _account["available_cash"])
                outlay_estimate = qty * entry * (1 + adaptive_config.buy_cost_rate)
                sector = str(trade["sector"] or "").upper()
                corr = str(trade["correlation_group"] or "").upper()
                sector_count = sum(str(item["sector"] or "").upper() == sector for item in active)
                corr_count = sum(str(item["correlation_group"] or "").upper() == corr for item in active)
                if (not sector or not corr or sector_count >= adaptive_config.maximum_sector_positions
                        or corr_count >= adaptive_config.maximum_correlation_group_positions
                        or actual_risk + aggregate_risk > aggregate_cap + 1e-9
                        or outlay_estimate > room + 1e-9):
                    db.execute("UPDATE forward_trades SET status='CANCELLED',actual_risk=?,exit_reason='ADAPTIVE_PORTFOLIO_LIMIT_RECHECK' WHERE id=?",
                               (round(actual_risk, 2), trade["id"]))
                    continue
                risk_per_share = actual_risk / qty
            else:
                room = min(MAX_POSITION_VALUE, MAX_DEPLOYMENT - deployed)
                remaining_risk = max(0.0, MAX_AGGREGATE_OPEN_RISK - aggregate_risk)
                risk_budget = min(MAX_RISK_PER_TRADE, remaining_risk)
                qty = min(int(risk_budget // risk_per_share), int(room // (entry * (1 + buy_fee_rate))))
            if qty < 1:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='RISK_OR_CAPITAL_CAP' WHERE id=?", (trade["id"],))
                continue
            fee = entry * qty * buy_fee_rate
            close = float(bar["Close"])
            mark = close * (1 - SLIPPAGE_BPS_PER_SIDE / 10_000)
            estimated_sell_fee = mark * qty * sell_fee_rate
            unrealized = (mark - entry) * qty - fee - estimated_sell_fee + float(trade["dividend_cash"] or 0)
            actual_risk = qty * risk_per_share
            db.execute("""UPDATE forward_trades SET status='OPEN', quantity=?, entry_date=?, entry_price=?,
                fees=?,mark_price=?,unrealized_pnl=?,holding_sessions=1,actual_risk=?,risk_budget=? WHERE id=?""",
                       (qty, expected, round(entry, 4), round(fee, 2), round(mark, 4),
                        round(unrealized, 2), round(actual_risk, 2), round(risk_budget, 2), trade["id"]))
            deployed += qty * entry + fee
            aggregate_risk += qty * risk_per_share
            active.append({"symbol": trade["symbol"], "sector": trade["sector"],
                           "correlation_group": trade["correlation_group"]})
            opened += 1
            # Include entry-session intraday movement in the paper lifecycle.
            hi, lo, close = float(bar["High"]), float(bar["Low"]), float(bar["Close"])
            exit_reason = exit_price = None
            if lo <= stop and hi >= target:
                exit_reason, exit_price = "STOP_BOTH_TOUCHED", stop
            elif lo <= stop:
                exit_reason, exit_price = "STOP", stop
            elif hi >= target:
                exit_reason, exit_price = "TARGET", target
            if exit_reason:
                position = {"id": trade["id"], "entry_price": round(entry, 4), "quantity": qty,
                            "fees": round(fee, 2), "holding_sessions": 1}
                _close_trade(db, position, expected, exit_price, exit_reason)
                closed += 1

        # Record only confirmed signals with their feature and selected risk profile.
        queued_count = rejected_count = 0
        profile_row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        selected_risk_profile = profile_row[0] if profile_row else LEGACY_RISK_PROFILE_VERSION
        for row in rows:
            if row.get("candidate_status") != "BREAKOUT_CONFIRMED":
                continue
            adjusted_entry, adjusted_stop, adjusted_target = (_number(row, k) for k in ("entry_reference", "stop_loss", "target_price"))
            rs = _number(row, "relative_strength") or 0.0
            confidence = _number(row, "confidence_pct") or 0.0
            if not adjusted_entry or not adjusted_stop or not adjusted_target:
                continue
            raw_bar = _session_bar(row["symbol"], expected)
            adjusted_close = _number(row, "latest_price")
            raw_close = float(raw_bar["Close"])
            if not adjusted_close or adjusted_close <= 0:
                continue
            adjustment_scale = raw_close / adjusted_close
            entry = raw_close
            stop = float(adjusted_stop) * adjustment_scale
            baseline_target = float(adjusted_target) * adjustment_scale
            raw_feature_snapshot = str(row.get("feature_snapshot_json") or "")
            try:
                feature_snapshot = json.loads(raw_feature_snapshot) if raw_feature_snapshot else {
                    "schema_version": 1, "strategy_version": "baseline_v1",
                    "snapshot_status": "FEATURE_SNAPSHOT_NOT_PROVIDED",
                }
            except json.JSONDecodeError:
                feature_snapshot = {
                    "schema_version": 1, "strategy_version": "baseline_v1",
                    "snapshot_status": "FEATURE_SNAPSHOT_INVALID",
                }
            mode_row = db.execute("SELECT value FROM paper_settings WHERE key='mode'").fetchone()
            mode = mode_row[0] if mode_row else "ask"
            sector = str(row.get("sector_classification") or "") or None
            industry = str(row.get("industry") or "") or None
            correlation_group = str(row.get("correlation_group") or "") or None
            correlation_method = str(row.get("correlation_method") or "") or None
            quality_score = _number(row, "setup_quality_score")
            market_regime = str(row.get("market_regime") or "") or None
            exit_reason = None
            risk_budget = MAX_RISK_PER_TRADE
            risk_used_at_signal = 0.0
            risk_tier = "FIXED_LEGACY"
            if selected_risk_profile == "adaptive_risk_v1":
                plan, adaptive_candidate, adaptive_config, _account = _adaptive_signal_plan(db, row, entry, stop)
                status = "PENDING_APPROVAL" if plan["approved"] else "REJECTED_RISK"
                target = adaptive_candidate.get("target_price") or baseline_target
                planned_qty = int(plan.get("quantity", 0))
                risk_tier = plan.get("risk_tier")
                risk_budget = float(plan.get("risk_budget", 0) or 0)
                risk_used_at_signal = float(plan.get("risk_per_share_including_costs", 0) or 0) * planned_qty
                risk_config_json = json.dumps(plan["risk_config"], sort_keys=True, separators=(",", ":"))
                risk_config_sha256 = plan["risk_config_sha256"]
                risk_profile_status = "ADAPTIVE_PLAN_APPROVED" if plan["approved"] else f"REJECTED:{plan['reason']}"
                exit_reason = None if plan["approved"] else plan["reason"]
                if plan["approved"]:
                    sector = adaptive_candidate["sector"]
                    correlation_group = adaptive_candidate["correlation_group"]
                else:
                    rejected_count += 1
            else:
                target = baseline_target
                if not (0 < stop < entry < target):
                    continue
                from backtest_engine import BacktestConfig, _fee_rate
                cfg = BacktestConfig(slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE)
                buy_rate = _fee_rate(pd.Timestamp(expected), "buy", cfg)
                sell_rate = _fee_rate(pd.Timestamp(expected), "sell", cfg)
                stop_fill = stop * (1 - SLIPPAGE_BPS_PER_SIDE / 10_000)
                risk_per_share = entry * (1 + buy_rate) - stop_fill * (1 - sell_rate)
                planned_qty = min(int(MAX_RISK_PER_TRADE // risk_per_share), int(MAX_POSITION_VALUE // (entry * (1 + buy_rate))))
                if planned_qty < 1:
                    continue
                _risk_snapshot, risk_config_json, risk_config_sha256 = _legacy_risk_snapshot()
                risk_used_at_signal = planned_qty * max(0.0, entry - stop)
                status = "QUEUED" if mode == "auto" or (mode == "ask" and confidence >= AUTO_CONFIDENCE_THRESHOLD) else "PENDING_APPROVAL"
                risk_profile_status = "LEGACY_FIXED_ACTIVE"
            cur = db.execute("""INSERT OR IGNORE INTO forward_trades
                (symbol,signal_date,signal_rank,confidence_pct,reference_close,stop_loss,target_price,
                 planned_quantity,status,strategy_version,risk_profile_version,risk_profile_status,
                 risk_tier,risk_budget,planned_risk,risk_config_json,risk_config_sha256,feature_snapshot_json,
                 sector,industry,correlation_group,correlation_method,setup_quality_score,market_regime,exit_reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["symbol"], expected, rs, confidence, entry, stop, target, planned_qty, status,
                 "baseline_v1", selected_risk_profile, risk_profile_status,
                 risk_tier, risk_budget, round(risk_used_at_signal, 2),
                 risk_config_json, risk_config_sha256,
                 json.dumps(feature_snapshot, sort_keys=True, separators=(",", ":")),
                 sector, industry, correlation_group, correlation_method, quality_score, market_regime, exit_reason))
            if cur.rowcount and status != "REJECTED_RISK":
                queued_count += 1
        db.execute("INSERT INTO paper_sessions(session_date,scan_file,queued,opened,closed,rejected) VALUES(?,?,?,?,?,?)",
                   (expected, results_file.name, queued_count, opened, closed, rejected_count))
        db.commit()
        return {"status": "PROCESSED", "session_date": expected,
                "new_signals_queued": queued_count, "trades_opened": opened,
                "trades_closed": closed, "risk_rejections": rejected_count,
                "dividend_credits": dividend_credit_count, "dividend_cash_credited": dividend_credit_amount,
                "orders_placed": False}
    finally:
        db.close()


def get_forward_book(db_path=DB_PATH):
    db = _connect(db_path)
    try:
        trades = [dict(r) for r in db.execute("SELECT * FROM forward_trades ORDER BY signal_date DESC, id DESC")]
        sessions = [dict(r) for r in db.execute("SELECT * FROM paper_sessions ORDER BY session_date DESC")]
        profile_row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        risk_profile = profile_row[0] if profile_row else LEGACY_RISK_PROFILE_VERSION
        actions_count = int(db.execute("SELECT COUNT(*) FROM dividend_actions").fetchone()[0])
    finally:
        db.close()
    closed = [t for t in trades if t["status"] == "CLOSED"]
    wins = [float(t["net_pnl"]) for t in closed if float(t["net_pnl"] or 0) > 0]
    losses = [float(t["net_pnl"]) for t in closed if float(t["net_pnl"] or 0) < 0]
    gross_loss = abs(sum(losses))
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    equity = 100_000.0
    peak = equity
    max_drawdown = 0.0
    for trade in sorted(closed, key=lambda t: (t["exit_date"] or "", t["id"])):
        equity += float(trade["net_pnl"] or 0)
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
    summary = {
        "sessions_processed": len(sessions), "queued_trades": sum(t["status"] == "QUEUED" for t in trades),
        "open_trades": sum(t["status"] == "OPEN" for t in trades), "closed_trades": len(closed),
        "win_rate_percent": 100 * len(wins) / len(closed) if closed else None,
        "profit_factor": sum(wins) / gross_loss if gross_loss else ("infinite" if wins else None),
        "average_win": round(avg_win, 2) if avg_win is not None else None,
        "average_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "average_win_loss_ratio": round(avg_win / avg_loss, 3) if avg_win is not None and avg_loss else None,
        "max_drawdown_percent": round(max_drawdown, 3),
        "net_realized_pnl": round(sum(float(t["net_pnl"] or 0) for t in closed), 2),
        "unrealized_pnl": round(sum(float(t["unrealized_pnl"] or 0) for t in trades if t["status"] == "OPEN"), 2),
        "costs_included": True, "slippage_bps_per_side": SLIPPAGE_BPS_PER_SIDE,
        "brokerage_assumption": "₹0; actual brokerage varies by broker",
        "live_orders_placed": False, "mode": get_mode(db_path),
        "risk_profile": risk_profile,
        "risk_rejections": sum(int(s.get("rejected", 0) or 0) for s in sessions),
        "dividend_cash_credited": round(sum(float(t.get("dividend_cash") or 0) for t in trades), 2),
        "dividend_action_count": actions_count,
        "dividend_coverage_status": "EVENTS_IMPORTED_COVERAGE_UNVERIFIED" if actions_count else "NO_ACTIONS_IMPORTED",
        "total_return_verified": False,
    }
    latest_session = sessions[0]["session_date"] if sessions else None
    eligible_setups = [{
        "id": t["id"], "symbol": t["symbol"], "signal_date": t["signal_date"],
        "reference_close": t["reference_close"], "stop_loss": t["stop_loss"],
        "target_price": t["target_price"], "planned_quantity": t["planned_quantity"],
        "confidence_pct": t["confidence_pct"], "relative_strength": t["signal_rank"],
        "risk_profile_version": t.get("risk_profile_version"), "risk_profile_status": t.get("risk_profile_status"),
        "risk_tier": t.get("risk_tier"), "risk_budget": t.get("risk_budget"),
        "actual_risk": t.get("actual_risk"), "setup_quality_score": t.get("setup_quality_score"),
        "sector": t.get("sector"), "correlation_group": t.get("correlation_group"),
        "exit_reason": t.get("exit_reason"),
        "status": t["status"],
    } for t in trades if t["signal_date"] == latest_session
       and t["status"] in {"PENDING_APPROVAL", "QUEUED"}]
    return {"summary": summary, "trades": trades, "sessions": sessions,
            "latest_session": latest_session, "eligible_setups": eligible_setups}

"""Idempotent daily forward-paper simulator; never places broker orders."""
import csv
import hashlib
import json
import math
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pandas as pd

from market_data import _nse_eq_bar
from nse_calendar import is_nse_trading_day
from nse_calendar import IST
from risk_manager import (MAX_DEPLOYMENT, MAX_OPEN_POSITIONS,
                          MAX_POSITION_VALUE, MAX_RISK_PER_TRADE,
                          MAX_AGGREGATE_OPEN_RISK)
from trade_economics import calculate_net_reward_risk_for_fill, calculate_trade_plan

DB_PATH = Path(__file__).resolve().parent / "data" / "forward_paper.sqlite3"
SLIPPAGE_BPS_PER_SIDE = 5.0
LEGACY_RISK_PROFILE_VERSION = "baseline_fixed_v1"


def _connect(path=DB_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS paper_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS quote_trigger_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL UNIQUE,
        symbol TEXT NOT NULL, observed_at_utc TEXT NOT NULL, observed_price REAL NOT NULL,
        trigger TEXT NOT NULL, assumed_fill_price REAL NOT NULL, source TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS quote_entry_trigger_events (
        trade_id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, observed_at_utc TEXT NOT NULL,
        observed_price REAL NOT NULL, entry_limit REAL NOT NULL,
        trigger TEXT NOT NULL, fill_status TEXT NOT NULL, source TEXT NOT NULL
    )""")
    event_columns = {row[1] for row in db.execute("PRAGMA table_info(quote_entry_trigger_events)")}
    for column, sql_type in {"assumed_fill_price": "REAL", "filled_quantity": "INTEGER"}.items():
        if column not in event_columns:
            db.execute(f"ALTER TABLE quote_entry_trigger_events ADD COLUMN {column} {sql_type}")
    db.execute("""CREATE TABLE IF NOT EXISTS paper_risk_config_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, changed_at TEXT DEFAULT CURRENT_TIMESTAMP,
        old_config_json TEXT NOT NULL, new_config_json TEXT NOT NULL, source TEXT NOT NULL
    )""")
    db.execute("INSERT OR IGNORE INTO paper_settings(key,value) VALUES('mode','auto')")
    # Upgrade the execution preference only. Existing trade rows and their
    # approval states are preserved; new qualified scans queue automatically.
    db.execute("UPDATE paper_settings SET value='auto' WHERE key='mode' AND value IN ('ask','manual')")
    db.execute("INSERT OR IGNORE INTO paper_settings(key,value) VALUES('risk_profile','baseline_fixed_v1')")
    db.execute("""CREATE TABLE IF NOT EXISTS paper_sessions (
        session_date TEXT PRIMARY KEY, scan_file TEXT NOT NULL, processed_at TEXT DEFAULT CURRENT_TIMESTAMP,
        queued INTEGER NOT NULL DEFAULT 0, opened INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
        rejected INTEGER NOT NULL DEFAULT 0, circuit_breaker TEXT
    )""")
    session_columns = {row[1] for row in db.execute("PRAGMA table_info(paper_sessions)")}
    if "rejected" not in session_columns:
        db.execute("ALTER TABLE paper_sessions ADD COLUMN rejected INTEGER NOT NULL DEFAULT 0")
    if "circuit_breaker" not in session_columns:
        db.execute("ALTER TABLE paper_sessions ADD COLUMN circuit_breaker TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS paper_equity_snapshots (
        session_date TEXT PRIMARY KEY, equity REAL NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS forward_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, signal_date TEXT NOT NULL,
        signal_rank REAL NOT NULL DEFAULT 0, confidence_pct REAL NOT NULL DEFAULT 0, reference_close REAL NOT NULL,
        stop_loss REAL NOT NULL, target_price REAL NOT NULL,
        status TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
        planned_quantity INTEGER NOT NULL DEFAULT 0,
        entry_fill_status TEXT, unfilled_quantity INTEGER,
        planned_average_volume REAL,
        entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
        exit_reason TEXT, fees REAL NOT NULL DEFAULT 0, slippage REAL, net_pnl REAL,
        mark_price REAL, unrealized_pnl REAL, holding_sessions INTEGER NOT NULL DEFAULT 0,
        dividend_cash REAL NOT NULL DEFAULT 0,
        strategy_version TEXT, risk_profile_version TEXT, risk_profile_status TEXT,
        risk_tier TEXT, risk_budget REAL, planned_risk REAL, actual_risk REAL,
        risk_config_json TEXT, risk_config_sha256 TEXT, feature_snapshot_json TEXT,
        sector TEXT, industry TEXT, correlation_group TEXT, correlation_method TEXT,
        trading_mode TEXT NOT NULL DEFAULT 'swing',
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
        "slippage": "REAL",
        "entry_fill_status": "TEXT",
        "unfilled_quantity": "INTEGER",
        "planned_average_volume": "REAL",
        "trading_mode": "TEXT NOT NULL DEFAULT 'swing'",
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
    db.execute("""CREATE TABLE IF NOT EXISTS canonical_trade_ledger (
        record_source TEXT NOT NULL, source_id TEXT NOT NULL,
        ledger_id TEXT NOT NULL UNIQUE, record_json TEXT NOT NULL,
        synced_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(record_source, source_id)
    )""")
    db.commit()
    return db


def _canonical_forward_record(row):
    record = dict(row)
    record["ledger_id"] = f"forward_paper:{row['id']}"
    record["record_source"] = "forward_paper"
    status = str(record.get("status", "")).upper()
    if status == "CLOSED":
        if record.get("net_pnl") is None:
            record["accounting_basis"] = "NET_PNL_UNKNOWN"
        elif record.get("slippage") is None:
            record["accounting_basis"] = "NET_COSTS_SLIPPAGE_UNKNOWN"
        else:
            record["accounting_basis"] = "NET_AFTER_COSTS"
        record["gross_pnl_before_costs"] = (
            (float(record["exit_price"]) - float(record["entry_price"])) * int(record["quantity"])
            + float(record.get("dividend_cash") or 0)
            if record.get("exit_price") is not None and record.get("entry_price") is not None else None
        )
    elif status == "OPEN":
        record["accounting_basis"] = "OPEN_UNREALIZED_ESTIMATE"
        record["gross_pnl_before_costs"] = None
    else:
        record["accounting_basis"] = "NOT_REALIZED"
        record["gross_pnl_before_costs"] = None
    return record


def sync_canonical_trade_ledger(legacy_records=(), db_path=DB_PATH):
    """Additively project forward and legacy stores into one persistent read ledger."""
    db = _connect(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        records = [_canonical_forward_record(dict(row)) for row in db.execute("SELECT * FROM forward_trades")]
        records.extend(dict(row) for row in legacy_records)
        for record in records:
            source = str(record.get("record_source", ""))
            if source not in {"forward_paper", "legacy_paper_trades", "legacy_portfolio_positions"}:
                continue
            if source == "forward_paper":
                source_id = str(record["id"])
            else:
                source_id = str(record.get("id", "")).split(":", 1)[-1]
            if not source_id:
                continue
            record["ledger_id"] = f"{source}:{source_id}"
            payload = json.dumps(record, sort_keys=True, separators=(",", ":"), default=str)
            db.execute("""INSERT INTO canonical_trade_ledger(record_source,source_id,ledger_id,record_json)
                VALUES(?,?,?,?) ON CONFLICT(record_source,source_id) DO UPDATE SET
                ledger_id=excluded.ledger_id,record_json=excluded.record_json,synced_at=CURRENT_TIMESTAMP""",
                (source, source_id, record["ledger_id"], payload))
        db.commit()
        rows = db.execute("SELECT record_json FROM canonical_trade_ledger").fetchall()
        normalized = [json.loads(row["record_json"]) for row in rows]
        normalized.sort(key=lambda row: (row.get("signal_date") or "", row.get("ledger_id", "")), reverse=True)
        return normalized
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _legacy_risk_snapshot(config=None):
    if config is None:
        from adaptive_risk import load_config
        config = load_config()
    snapshot = {
        "version": LEGACY_RISK_PROFILE_VERSION,
        "starting_capital": config.starting_capital,
        "max_deployment": config.max_deployment,
        "max_positions": config.max_positions,
        "max_position_value": config.max_position_value,
        "max_risk_per_trade_pct": config.max_risk_per_trade_pct,
        "max_aggregate_open_risk_pct": config.max_aggregate_open_risk_pct,
        "daily_loss_limit_pct": config.daily_loss_limit_pct,
        "max_drawdown_limit_pct": config.max_drawdown_limit_pct,
        "max_entries_per_day": config.max_entries_per_day,
        "minimum_net_reward_risk": config.minimum_net_reward_risk,
        "minimum_holding_sessions": config.minimum_holding_sessions,
        "maximum_holding_sessions": config.maximum_holding_sessions,
        "slippage_bps_per_side": config.slippage_bps_per_side,
        "cost_method": "backtest_engine effective-dated statutory charges; brokerage assumed zero",
        "live_orders_enabled": False,
        "manual_approval_required": False,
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


def log_risk_config_change(old_config, new_config, db_path=DB_PATH, source="local_settings"):
    old_json = json.dumps(old_config, sort_keys=True, separators=(",", ":"))
    new_json = json.dumps(new_config, sort_keys=True, separators=(",", ":"))
    db = _connect(db_path)
    try:
        db.execute("INSERT INTO paper_risk_config_audit(old_config_json,new_config_json,source) VALUES(?,?,?)",
                   (old_json, new_json, source))
        db.commit()
    finally:
        db.close()


def get_risk_config_audit(db_path=DB_PATH, limit=25):
    db = _connect(db_path)
    try:
        rows = db.execute(
            "SELECT changed_at,old_config_json,new_config_json,source FROM paper_risk_config_audit ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    finally:
        db.close()
    result = []
    for row in rows:
        old = json.loads(row["old_config_json"])
        new = json.loads(row["new_config_json"])
        result.append({
            "changed_at": row["changed_at"], "source": row["source"],
            "changes": {key: {"from": old.get(key), "to": new.get(key)}
                        for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)},
        })
    return result


def get_mode(db_path=DB_PATH):
    db = _connect(db_path)
    try:
        row = db.execute("SELECT value FROM paper_settings WHERE key='mode'").fetchone()
        return row[0] if row else "auto"
    finally:
        db.close()


def set_mode(mode, db_path=DB_PATH):
    if mode != "auto":
        raise ValueError("Only automatic paper execution is supported")
    db = _connect(db_path)
    try:
        db.execute("INSERT OR REPLACE INTO paper_settings(key,value) VALUES('mode',?)", (mode,))
        db.commit()
    finally:
        db.close()
    return mode


def approve_signal(trade_id, db_path=DB_PATH):
    # Kept as a compatibility endpoint for old clients; execution is fully
    # automatic for new qualified signals and legacy pending rows stay inert.
    return False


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
    closed = db.execute("SELECT COALESCE(SUM(net_pnl),0) FROM forward_trades WHERE trading_mode='swing' AND status='CLOSED'").fetchone()[0]
    open_rows = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'").fetchall()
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


def _paper_equity(db, config):
    realized = float(db.execute(
        "SELECT COALESCE(SUM(net_pnl),0) FROM forward_trades WHERE trading_mode='swing' AND status='CLOSED'"
    ).fetchone()[0] or 0)
    unrealized = float(db.execute(
        "SELECT COALESCE(SUM(unrealized_pnl),0) FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'"
    ).fetchone()[0] or 0)
    return float(config.starting_capital) + realized + unrealized


def _paper_entry_gate(db, session_date, config):
    """Return a dated, auditable stop reason before any simulated entry."""
    session = str(session_date)
    equity = _paper_equity(db, config)
    prior = db.execute(
        "SELECT equity FROM paper_equity_snapshots WHERE session_date < ? ORDER BY session_date DESC LIMIT 1",
        (session,),
    ).fetchone()
    if prior:
        daily_change = equity - float(prior[0])
    else:
        daily_realized = float(db.execute(
            "SELECT COALESCE(SUM(net_pnl),0) FROM forward_trades WHERE trading_mode='swing' AND status='CLOSED' AND exit_date=?",
            (session,),
        ).fetchone()[0] or 0)
        daily_change = daily_realized + float(db.execute(
            "SELECT COALESCE(SUM(unrealized_pnl),0) FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'"
        ).fetchone()[0] or 0)

    starting = float(config.starting_capital)
    snapshots = [float(row[0]) for row in db.execute(
        "SELECT equity FROM paper_equity_snapshots WHERE session_date < ?", (session,)
    ).fetchall()]
    closed_rows = db.execute(
        "SELECT exit_date, net_pnl FROM forward_trades WHERE trading_mode='swing' AND status='CLOSED' AND exit_date < ? ORDER BY exit_date,id",
        (session,),
    ).fetchall()
    running = peak = starting
    for row in closed_rows:
        running += float(row[1] or 0)
        peak = max(peak, running)
    peak = max([peak, *snapshots])
    drawdown_pct = max(0.0, (peak - equity) / peak * 100) if peak > 0 else 0.0
    entries = int(db.execute(
        "SELECT COUNT(*) FROM forward_trades WHERE trading_mode='swing' AND entry_date=?", (session,)
    ).fetchone()[0])

    if drawdown_pct >= float(config.max_drawdown_limit_pct):
        return f"MAX_DRAWDOWN_CIRCUIT_BREAKER ({drawdown_pct:.2f}% >= {config.max_drawdown_limit_pct:.2f}%)"
    daily_limit = starting * float(config.daily_loss_limit_pct) / 100
    if daily_change <= -daily_limit:
        return f"DAILY_LOSS_LIMIT ({daily_change:.2f} <= -{daily_limit:.2f})"
    if entries >= int(config.max_entries_per_day):
        return f"MAX_ENTRIES_PER_DAY ({entries} >= {config.max_entries_per_day})"
    return None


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


def _trade_risk_config(trade, fallback=None):
    from adaptive_risk import AdaptiveRiskConfig, load_config
    fallback = fallback or load_config()
    try:
        saved = json.loads(trade["risk_config_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        saved = {}
    fields = AdaptiveRiskConfig.__dataclass_fields__
    values = {name: getattr(fallback, name) for name in fields}
    values.update({key: value for key, value in saved.items() if key in fields})
    return AdaptiveRiskConfig(**values).validate()


def _forward_trade_pnl(entry_price, quantity, entry_fees, raw_exit_price, day,
                       trade_config, dividend_cash=0.0, apply_exit_slippage=True):
    """Canonical forward-paper realized/open P&L after fees and modeled slippage."""
    from backtest_engine import BacktestConfig, _fee_rate
    cfg = BacktestConfig(slippage_bps_per_side=trade_config.slippage_bps_per_side)
    slip = trade_config.slippage_bps_per_side / 10_000
    raw_exit_price = float(raw_exit_price)
    exit_price = raw_exit_price * (1 - slip if apply_exit_slippage else 1)
    entry_price, quantity = float(entry_price), int(quantity)
    entry_fees, dividend_cash = float(entry_fees), float(dividend_cash or 0)
    # Statutory NSE delivery charges, with no assumed broker brokerage.
    exit_fees = exit_price * quantity * _fee_rate(pd.Timestamp(day), "sell", cfg)
    exit_slippage = raw_exit_price * quantity * slip if apply_exit_slippage else 0.0
    gross = (exit_price - entry_price) * quantity + dividend_cash
    net = gross - entry_fees - exit_fees
    return {"exit_price": exit_price, "exit_fees": exit_fees,
            "total_fees": entry_fees + exit_fees, "exit_slippage": exit_slippage,
            "gross_pnl_before_costs": gross, "net_pnl": net}


def _close_trade(db, trade, day, raw_price, reason, apply_exit_slippage=True):
    trade_config = _trade_risk_config(trade)
    pnl = _forward_trade_pnl(trade["entry_price"], trade["quantity"], trade["fees"], raw_price,
                             day, trade_config, trade.get("dividend_cash", 0), apply_exit_slippage)
    prior_slippage = trade.get("slippage")
    slippage_total = (float(prior_slippage) + pnl["exit_slippage"]) if prior_slippage is not None else None
    db.execute("""UPDATE forward_trades SET status='CLOSED', exit_date=?, exit_price=?,
        exit_reason=?, fees=?, slippage=?, net_pnl=?, holding_sessions=?, dividend_cash=? WHERE id=?""",
        (str(day), round(pnl["exit_price"], 4), reason, round(pnl["total_fees"], 2), round(slippage_total, 2) if slippage_total is not None else None,
         round(pnl["net_pnl"], 2), int(trade["holding_sessions"]), round(float(trade.get("dividend_cash", 0) or 0), 2), trade["id"]))


def _resolve_quote_entry_observations(db, processed_session):
    """Resolve tick observations only after the daily-bar execution pass finishes."""
    db.execute("""UPDATE quote_entry_trigger_events SET fill_status=CASE
            WHEN EXISTS (SELECT 1 FROM forward_trades t WHERE t.id=quote_entry_trigger_events.trade_id
                         AND t.status IN ('OPEN','CLOSED')) THEN 'DAILY_BAR_FILL_CONFIRMED'
            ELSE 'DAILY_BAR_FILL_REJECTED' END
        WHERE fill_status='DAILY_BAR_FILL_PENDING'
          AND trade_id IN (SELECT id FROM forward_trades WHERE signal_date<? AND status<>'QUEUED')""",
        (str(processed_session),))


def process_live_quote_observation(observation, db_path=DB_PATH, now_utc=None):
    """Observe queued entry-limit touches and close open positions from fresh Kite quotes."""
    if not isinstance(observation, dict) or observation.get("source") != "kite_connect_websocket":
        return []
    try:
        received = datetime.fromisoformat(observation["received_at_utc"].replace("Z", "+00:00"))
        stamp_value = observation.get("exchange_timestamp") or observation["received_at_utc"]
        stamp = datetime.fromisoformat(stamp_value.replace("Z", "+00:00"))
        price = float(observation["last_price"])
    except (KeyError, TypeError, ValueError):
        return []
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age = (now.astimezone(timezone.utc) - received.astimezone(timezone.utc)).total_seconds()
    local = stamp.astimezone(IST)
    if age < 0 or age > 30 or not math.isfinite(price) or price <= 0:
        return []
    if not is_nse_trading_day(local.date()) or not (time(9, 15) <= local.time().replace(tzinfo=None) <= time(15, 30)):
        return []
    symbol = str(observation.get("symbol", "")).strip().upper()
    if not symbol:
        return []
    db = _connect(db_path)
    closed = []
    opened = []
    try:
        db.execute("BEGIN IMMEDIATE")
        entry_monitor_enabled = False
        try:
            from adaptive_risk import load_config
            entry_monitor_enabled = load_config().automatic_paper_trading_enabled
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass
        if entry_monitor_enabled:
            queued = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND symbol=? AND status='QUEUED'", (symbol,)).fetchall()
            for trade in queued:
                try:
                    is_entry_session = _next_nse_session(pd.Timestamp(trade["signal_date"]).date()) == local.date()
                    reference = float(trade["reference_close"])
                    stop = float(trade["stop_loss"])
                    target = float(trade["target_price"])
                except (TypeError, ValueError):
                    continue
                if (is_entry_session and stop < price <= reference and price < target):
                    event = db.execute("""INSERT OR IGNORE INTO quote_entry_trigger_events
                        (trade_id,symbol,observed_at_utc,observed_price,entry_limit,trigger,fill_status,source)
                        VALUES(?,?,?,?,?,'ENTRY_LIMIT_TOUCHED','PAPER_FILL_PENDING',?)""",
                        (trade["id"], symbol, stamp.astimezone(timezone.utc).isoformat(), price,
                         reference, observation["source"]))
                    if event.rowcount != 1:
                        continue
                    trade = dict(trade)
                    config = _trade_risk_config(trade)
                    rejection = _paper_entry_gate(db, local.date().isoformat(), config)
                    average_volume = _number(trade, "planned_average_volume")
                    if rejection:
                        reason = rejection
                    elif average_volume is None or average_volume <= 0:
                        reason = "NO_SIGNAL_VOLUME_PROVENANCE"
                    else:
                        reason = None
                    from backtest_engine import BacktestConfig, _fee_rate
                    from trade_economics import calculate_net_reward_risk_for_fill
                    slip = config.slippage_bps_per_side / 10_000
                    fill = min(price * (1 + slip), reference)
                    if not reason and not stop < fill < target:
                        reason = "LIVE_FILL_OUTSIDE_STOP_TARGET"
                    economics = calculate_net_reward_risk_for_fill(
                        fill, stop, target, local.date().isoformat(),
                        BacktestConfig(slippage_bps_per_side=config.slippage_bps_per_side))
                    if not reason and (economics is None or economics["reward_risk"] < config.minimum_net_reward_risk):
                        reason = "LIVE_FILL_NET_REWARD_RISK_BELOW_MINIMUM"
                    open_rows = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'").fetchall()
                    deployed = sum(float(item["entry_price"]) * int(item["quantity"]) for item in open_rows)
                    aggregate_risk = sum(float(item["actual_risk"] or max(0.0,
                        (float(item["entry_price"]) - float(item["stop_loss"])) * int(item["quantity"]))) for item in open_rows)
                    buy_rate = _fee_rate(pd.Timestamp(local.date()), "buy",
                                         BacktestConfig(slippage_bps_per_side=config.slippage_bps_per_side))
                    sell_rate = _fee_rate(pd.Timestamp(local.date()), "sell",
                                          BacktestConfig(slippage_bps_per_side=config.slippage_bps_per_side))
                    risk_per_share = fill * (1 + buy_rate) - stop * (1 - slip) * (1 - sell_rate)
                    risk_budget = float(trade.get("risk_budget") or config.starting_capital * config.max_risk_per_trade_pct / 100)
                    risk_per_share = max(0.0, risk_per_share)
                    risk_cap = int(risk_budget // risk_per_share) if risk_per_share > 0 else 0
                    deployment_room = min(config.max_deployment, config.starting_capital) - deployed
                    allocation_cap = int(max(0.0, deployment_room) // (fill * (1 + buy_rate)))
                    volume_cap = int(average_volume * config.maximum_volume_participation_pct / 100)
                    quantity = min(int(trade.get("planned_quantity") or 0), risk_cap, allocation_cap, volume_cap)
                    quantity = min(quantity, int(config.max_position_value // (fill * (1 + buy_rate))))
                    actual_risk = risk_per_share * quantity
                    aggregate_cap = config.starting_capital * config.max_aggregate_open_risk_pct / 100
                    if not reason and (quantity < 1 or len(open_rows) >= config.max_positions):
                        reason = "RISK_OR_POSITION_CAP"
                    if not reason and (actual_risk > risk_budget + 1e-9 or aggregate_risk + actual_risk > aggregate_cap + 1e-9):
                        reason = "AGGREGATE_OR_TRADE_RISK_CAP"
                    if not reason and trade.get("risk_profile_version") == "adaptive_risk_v1":
                        from adaptive_risk import calculate_actual_fill_risk
                        checked = calculate_actual_fill_risk(fill, stop, quantity, risk_budget, config)
                        if not checked.get("allowed_to_open"):
                            reason = checked.get("reason") or "ADAPTIVE_FILL_RISK_REJECTED"
                    if reason:
                        db.execute("UPDATE forward_trades SET status='CANCELLED',exit_reason=? WHERE id=?",
                                   (reason, trade["id"]))
                        db.execute("UPDATE quote_entry_trigger_events SET fill_status='PAPER_FILL_REJECTED' WHERE trade_id=?",
                                   (trade["id"],))
                    else:
                        fee = fill * quantity * buy_rate
                        entry_slippage = max(0.0, fill - price) * quantity
                        pnl = _forward_trade_pnl(fill, quantity, fee, price, local.date().isoformat(), config)
                        planned = int(trade.get("planned_quantity") or quantity)
                        fill_status = "LIVE_PARTIAL" if quantity < planned else "LIVE_FULL"
                        db.execute("""UPDATE forward_trades SET status='OPEN',quantity=?,entry_fill_status=?,
                            unfilled_quantity=?,entry_date=?,entry_price=?,fees=?,slippage=?,mark_price=?,
                            unrealized_pnl=?,holding_sessions=0,actual_risk=?,risk_budget=? WHERE id=?""",
                            (quantity, fill_status, max(0, planned - quantity), local.date().isoformat(),
                             round(fill, 4), round(fee, 2), round(entry_slippage, 2), round(pnl["exit_price"], 4),
                             round(pnl["net_pnl"], 2), round(actual_risk, 2), round(risk_budget, 2), trade["id"]))
                        db.execute("""UPDATE quote_entry_trigger_events SET fill_status='LIVE_FILL_CONFIRMED',
                            assumed_fill_price=?,filled_quantity=? WHERE trade_id=?""",
                            (round(fill, 4), quantity, trade["id"]))
                        opened.append({"trade_id": trade["id"], "symbol": symbol, "fill_price": round(fill, 4),
                                       "quantity": quantity, "entry_timestamp": stamp.isoformat()})
        trades = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND symbol=? AND status='OPEN'", (symbol,)).fetchall()
        for trade in trades:
            trade_config = _trade_risk_config(dict(trade))
            mark = _forward_trade_pnl(trade["entry_price"], trade["quantity"], trade["fees"],
                                      price, local.date().isoformat(), trade_config,
                                      trade["dividend_cash"])
            db.execute("UPDATE forward_trades SET mark_price=?,unrealized_pnl=? WHERE id=?",
                       (round(mark["exit_price"], 4), round(mark["net_pnl"], 2), trade["id"]))
            trigger = "STOP" if price <= float(trade["stop_loss"]) else "TARGET" if price >= float(trade["target_price"]) else None
            if trigger is None:
                continue
            fill = price if trigger == "STOP" else float(trade["target_price"])
            reason = f"KITE_QUOTE_{trigger}_SIMULATED"
            _close_trade(db, dict(trade), local.date().isoformat(), fill, reason,
                         apply_exit_slippage=(trigger == "STOP"))
            db.execute("""INSERT INTO quote_trigger_events
                (trade_id,symbol,observed_at_utc,observed_price,trigger,assumed_fill_price,source)
                VALUES(?,?,?,?,?,?,?)""", (trade["id"], symbol, stamp.astimezone(timezone.utc).isoformat(), price, trigger, fill, observation["source"]))
            closed.append({"trade_id": trade["id"], "symbol": symbol, "trigger": trigger, "assumed_fill_price": fill})
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    if closed or opened:
        sync_canonical_trade_ledger(db_path=db_path)
    return closed + opened


def process_live_setup_entry(observation, candidate, db_path=DB_PATH, now_utc=None):
    """Open a paper position from a completed live-confirmed daily setup once."""
    from breakout_analyzer import MAX_EXTENSION_PCT
    if (not isinstance(observation, dict) or observation.get("source") != "kite_connect_websocket"
            or not isinstance(candidate, dict) or candidate.get("live_status") != "BREAKOUT_CONFIRMED"):
        return {"status": "NOT_TRIGGERED", "orders_placed": False}
    try:
        received = datetime.fromisoformat(str(observation["received_at_utc"]).replace("Z", "+00:00"))
        stamp_value = observation.get("exchange_timestamp") or observation["received_at_utc"]
        stamp = datetime.fromisoformat(str(stamp_value).replace("Z", "+00:00"))
        price = float(observation["last_price"])
        signal_day = date.fromisoformat(str(candidate["analysis_date"]))
        stop = float(candidate["stop_loss"])
        target = float(candidate["target_price"])
        trigger_price = float(candidate["breakout_level"])
        pivot = float(candidate.get("pivot_price") or trigger_price)
    except (KeyError, TypeError, ValueError):
        return {"status": "INVALID_LIVE_SIGNAL", "orders_placed": False}
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    received = received.replace(tzinfo=timezone.utc) if received.tzinfo is None else received.astimezone(timezone.utc)
    age = (now.astimezone(timezone.utc) - received).total_seconds()
    local = stamp.astimezone(IST)
    if (age < 0 or age > 30 or not is_nse_trading_day(local.date())
            or not (time(9, 15) <= local.time().replace(tzinfo=None) <= time(15, 30))
            or _next_nse_session(signal_day) != local.date()):
        return {"status": "STALE_OR_OUT_OF_SESSION", "orders_placed": False}
    symbol = str(candidate.get("symbol", "")).strip().upper()
    if not symbol or price <= stop or price >= target or price < trigger_price:
        return {"status": "ENTRY_NO_LONGER_VALID", "orders_placed": False}

    from adaptive_risk import load_config
    from backtest_engine import BacktestConfig, _fee_rate
    from trade_economics import calculate_net_reward_risk_for_fill, calculate_trade_plan

    paper_config = load_config()
    if not paper_config.automatic_paper_trading_enabled:
        return {"status": "AUTOMATIC_PAPER_DISABLED", "orders_placed": False}
    slip = paper_config.slippage_bps_per_side / 10_000
    fill = price * (1 + slip)
    if fill > pivot * (1 + MAX_EXTENSION_PCT / 100) or not stop < fill < target:
        return {"status": "ENTRY_NO_LONGER_VALID", "orders_placed": False}

    db = _connect(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM forward_trades WHERE trading_mode='swing' AND symbol=? AND signal_date=?",
                      (symbol, str(signal_day))).fetchone():
            db.rollback()
            return {"status": "DUPLICATE_SIGNAL", "orders_placed": False}
        breaker = _paper_entry_gate(db, local.date().isoformat(), paper_config)
        if breaker:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": breaker, "orders_placed": False}
        profile_row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        profile = profile_row[0] if profile_row else LEGACY_RISK_PROFILE_VERSION
        row = dict(candidate)
        row["candidate_status"] = "BREAKOUT_CONFIRMED"
        row["breakout_confirmed"] = "True"
        row["entry_reference"] = str(fill)
        row["latest_price"] = str(candidate.get("latest_price") or fill)
        row["analysis_date"] = str(signal_day)
        entry_plan = calculate_trade_plan(
            fill, stop, target, local.date().isoformat(), "BREAKOUT_CONFIRMED",
            risk_budget=paper_config.starting_capital * paper_config.max_risk_per_trade_pct / 100,
            position_value_limit=paper_config.max_position_value,
            minimum_net_reward_risk=paper_config.minimum_net_reward_risk,
            slippage_bps_per_side=paper_config.slippage_bps_per_side,
        )
        economics = calculate_net_reward_risk_for_fill(fill, stop, target, local.date().isoformat(),
                                                        BacktestConfig(slippage_bps_per_side=slip * 10_000))
        if not entry_plan["eligible_for_paper"] or economics is None:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Live fill fails sizing or net reward-to-risk checks", "orders_placed": False}
        rs = _number(row, "relative_strength") or 0.0
        confidence = _number(row, "confidence_pct") or 0.0
        sector = str(row.get("sector_classification") or "") or None
        industry = str(row.get("industry") or "") or None
        correlation_group = str(row.get("correlation_group") or "") or None
        correlation_method = str(row.get("correlation_method") or "") or None
        quality = _number(row, "setup_quality_score")
        market_regime = str(row.get("market_regime") or "") or None
        feature_json = str(row.get("feature_snapshot_json") or "{}")
        try:
            feature_snapshot = json.loads(feature_json)
        except (TypeError, json.JSONDecodeError):
            feature_snapshot = {}
        research = feature_snapshot.get("research_features") or {}
        breakout = research.get("breakout_features") or {}
        average_volume = _number(breakout, "average_daily_volume_20d")
        if average_volume is None or average_volume <= 0:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Historical volume provenance is missing", "orders_placed": False}

        quantity = int(entry_plan["planned_quantity"])
        risk_budget = float(entry_plan["risk_budget"])
        risk_tier = "FIXED_LEGACY"
        profile_status = "LIVE_CONFIRMATION_AUTO_PAPER"
        risk_snapshot, risk_json, risk_hash = _legacy_risk_snapshot(paper_config)
        selected_target = target
        if profile == "adaptive_risk_v1":
            plan, adaptive_candidate, adaptive_config, _account = _adaptive_signal_plan(db, row, fill, stop)
            if not plan.get("approved"):
                db.rollback()
                return {"status": "RISK_REJECTED", "reason": plan.get("reason"), "orders_placed": False}
            quantity = int(plan["quantity"])
            risk_budget = float(plan["risk_budget"])
            risk_tier = plan["risk_tier"]
            profile_status = "ADAPTIVE_LIVE_AUTO_PAPER"
            selected_target = float(plan["target_price"])
            sector = adaptive_candidate["sector"]
            correlation_group = adaptive_candidate["correlation_group"]
            risk_json = json.dumps(plan["risk_config"], sort_keys=True, separators=(",", ":"))
            risk_hash = plan["risk_config_sha256"]

        try:
            live_volume = float(observation["volume"]) if observation.get("volume") is not None else None
        except (TypeError, ValueError):
            live_volume = None
        volume_cap = max(0, int(average_volume * paper_config.maximum_volume_participation_pct / 100))
        quantity = min(quantity, volume_cap)
        open_rows = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'").fetchall()
        deployed = sum(float(item["entry_price"]) * int(item["quantity"]) for item in open_rows)
        if (quantity < 1 or len(open_rows) >= paper_config.max_positions
                or deployed + fill * quantity > min(paper_config.max_deployment, paper_config.starting_capital) + 1e-9):
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Position, volume, or deployment cap", "orders_placed": False}
        if live_volume is not None and live_volume <= 0:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Live traded volume is unavailable", "orders_placed": False}
        trade_config = paper_config
        risk = calculate_net_reward_risk_for_fill(fill, stop, selected_target,
                                                   local.date().isoformat(),
                                                   BacktestConfig(slippage_bps_per_side=trade_config.slippage_bps_per_side))
        if risk is None or risk["reward_risk"] < trade_config.minimum_net_reward_risk:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Actual entry no longer meets minimum net R:R", "orders_placed": False}
        buy_rate = _fee_rate(pd.Timestamp(local.date()), "buy", BacktestConfig(slippage_bps_per_side=trade_config.slippage_bps_per_side))
        sell_rate = _fee_rate(pd.Timestamp(local.date()), "sell", BacktestConfig(slippage_bps_per_side=trade_config.slippage_bps_per_side))
        per_share_risk = fill * (1 + buy_rate) - stop * (1 - slip) * (1 - sell_rate)
        actual_risk = per_share_risk * quantity
        aggregate_risk = sum(float(item["actual_risk"] or 0) for item in open_rows)
        aggregate_cap = trade_config.starting_capital * trade_config.max_aggregate_open_risk_pct / 100
        if actual_risk > risk_budget + 1e-9 or aggregate_risk + actual_risk > aggregate_cap + 1e-9:
            db.rollback()
            return {"status": "RISK_REJECTED", "reason": "Per-trade or aggregate open-risk cap", "orders_placed": False}
        entry_fee = fill * quantity * buy_rate
        entry_slippage = max(0.0, fill - price) * quantity
        mark = _forward_trade_pnl(fill, quantity, entry_fee, price, local.date().isoformat(), paper_config)
        planned_quantity = int(entry_plan["planned_quantity"])
        fill_status = "LIVE_PARTIAL" if quantity < planned_quantity else "LIVE_FULL"
        unfilled_quantity = max(0, planned_quantity - quantity)
        cursor = db.execute(f"""INSERT OR IGNORE INTO forward_trades
            (symbol,signal_date,signal_rank,confidence_pct,reference_close,stop_loss,target_price,
             status,quantity,planned_quantity,entry_fill_status,unfilled_quantity,planned_average_volume,
             entry_date,entry_price,fees,slippage,mark_price,unrealized_pnl,holding_sessions,
             strategy_version,risk_profile_version,risk_profile_status,risk_tier,risk_budget,planned_risk,
             actual_risk,risk_config_json,risk_config_sha256,feature_snapshot_json,sector,industry,
             correlation_group,correlation_method,setup_quality_score,market_regime)
            VALUES({','.join(['?'] * 7 + ["'OPEN'"] + ['?'] * 28)})""",
            (symbol, str(signal_day), _number(row, "relative_strength") or 0,
             _number(row, "confidence_pct") or 0, _number(row, "latest_price") or fill,
             stop, selected_target, quantity, planned_quantity, fill_status, unfilled_quantity, average_volume,
             local.date().isoformat(), round(fill, 4), round(entry_fee, 2), round(entry_slippage, 2),
             round(mark["exit_price"], 4), round(mark["net_pnl"], 2), 0,
             "baseline_v1", profile, profile_status, risk_tier, risk_budget, round(actual_risk, 2),
             round(actual_risk, 2), risk_json, risk_hash, feature_json, sector, industry,
             correlation_group, correlation_method, quality, market_regime))
        if cursor.rowcount != 1:
            db.rollback()
            return {"status": "DUPLICATE_SIGNAL", "orders_placed": False}
        trade_id = int(cursor.lastrowid)
        db.execute("""INSERT OR REPLACE INTO quote_entry_trigger_events
            (trade_id,symbol,observed_at_utc,observed_price,entry_limit,trigger,fill_status,source,assumed_fill_price,filled_quantity)
            VALUES(?,?,?,?,?,'LIVE_BREAKOUT_MARKETABLE_FILL','LIVE_FILL_CONFIRMED',?,?,?)""",
            (trade_id, symbol, stamp.isoformat(), price,
             round(pivot * (1 + MAX_EXTENSION_PCT / 100), 4), observation["source"], round(fill, 4), quantity))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    sync_canonical_trade_ledger(db_path=db_path)
    return {"status": "PAPER_ENTRY_FILLED", "trade_id": trade_id, "symbol": symbol,
            "entry_price": round(fill, 4), "quantity": quantity, "entry_timestamp": stamp.isoformat(),
            "orders_placed": False}


def _credit_ex_date_dividends(db, ex_date):
    actions = db.execute("SELECT * FROM dividend_actions WHERE ex_date=? ORDER BY id", (str(ex_date),)).fetchall()
    credits = 0
    amount_total = 0.0
    for action in actions:
        positions = db.execute("""SELECT * FROM forward_trades WHERE trading_mode='swing' AND symbol=? AND status='OPEN'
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
        from adaptive_risk import load_config
        paper_risk_config = load_config()
        # Serialize check, book advancement, and session marker as one write transaction.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM paper_sessions WHERE session_date=?", (expected,)).fetchone():
            db.rollback()
            return {"status": "ALREADY_PROCESSED", "session_date": expected}
        # Advance existing open positions using the exact completed daily candle.
        closed = opened = 0
        dividend_credit_count, dividend_credit_amount = _credit_ex_date_dividends(db, expected)
        open_trades = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'").fetchall()
        for trade in open_trades:
            position_config = _trade_risk_config(trade, paper_risk_config)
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
            else:
                maximum_holding = position_config.maximum_holding_sessions
                if sessions_held >= maximum_holding:
                    reason, price = f"TIME_EXIT_{maximum_holding}_SESSIONS", cl
            pnl = _forward_trade_pnl(trade["entry_price"], trade["quantity"], trade["fees"], cl,
                                     expected, position_config, trade["dividend_cash"])
            mark, unrealized = pnl["exit_price"], pnl["net_pnl"]
            db.execute("UPDATE forward_trades SET holding_sessions=?,mark_price=?,unrealized_pnl=? WHERE id=?",
                       (sessions_held, round(mark, 4), round(unrealized, 2), trade["id"]))
            if reason:
                trade = dict(trade)
                trade["holding_sessions"] = sessions_held
                _close_trade(db, trade, expected, price, reason,
                             apply_exit_slippage=not reason.startswith("TARGET"))
                closed += 1

        # Execute prior-session confirmed signals at today's open. Rank high RS first.
        queued = (db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='QUEUED' AND signal_date<? ORDER BY signal_rank DESC, symbol", (expected,)).fetchall()
                  if paper_risk_config.automatic_paper_trading_enabled else [])
        active = db.execute("SELECT * FROM forward_trades WHERE trading_mode='swing' AND status='OPEN'").fetchall()
        deployed = sum(float(t["entry_price"]) * int(t["quantity"]) for t in active)
        aggregate_risk = sum(float(t["actual_risk"] or max(0.0, (float(t["entry_price"]) - float(t["stop_loss"])) * int(t["quantity"]))) for t in active)
        circuit_breaker = None
        for trade in queued:
            circuit_breaker = _paper_entry_gate(db, expected, paper_risk_config)
            if circuit_breaker:
                db.execute("UPDATE forward_trades SET status='CANCELLED',exit_reason=? WHERE id=?",
                           (circuit_breaker, trade["id"]))
                continue
            signal_day = pd.Timestamp(trade["signal_date"]).date()
            if _next_nse_session(signal_day).isoformat() != expected:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='MISSED_NEXT_SESSION_ENTRY' WHERE id=?", (trade["id"],))
                continue
            bar = _session_bar(trade["symbol"], expected)
            op, high, low = float(bar["Open"]), float(bar["High"]), float(bar["Low"])
            ref, stop = float(trade["reference_close"]), float(trade["stop_loss"])
            target = float(trade["target_price"])
            # The queued signal is a buy limit at its reference price, valid
            # for the next NSE session only. Daily OHLC can establish a touch,
            # but cannot establish intraday execution order or queue position.
            if op > ref and low > ref:
                db.execute("UPDATE forward_trades SET status='CANCELLED',exit_reason='NO_ENTRY_LIMIT_TOUCH' WHERE id=?",
                           (trade["id"],))
                continue
            adaptive = trade["risk_profile_version"] == "adaptive_risk_v1"
            adaptive_config = None
            try:
                trade_config = _trade_risk_config(trade, paper_risk_config)
            except (TypeError, ValueError, json.JSONDecodeError):
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='INVALID_SAVED_RISK_CONFIG' WHERE id=?", (trade["id"],))
                continue
            raw_entry = min(op, ref)
            entry = min(raw_entry * (1 + trade_config.slippage_bps_per_side / 10_000), ref)
            if adaptive:
                from adaptive_risk import calculate_actual_fill_risk
                adaptive_config = trade_config
            max_positions = trade_config.max_positions
            if entry <= stop or entry >= target or len(active) >= max_positions:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason=? WHERE id=?",
                           ("GAP_OR_CAPACITY_RULE", trade["id"]))
                continue
            from backtest_engine import BacktestConfig, _fee_rate
            cfg = BacktestConfig(slippage_bps_per_side=trade_config.slippage_bps_per_side)
            net_economics = calculate_net_reward_risk_for_fill(entry, stop, target, expected, cfg)
            minimum_net_rr = trade_config.minimum_net_reward_risk
            if net_economics is None or net_economics["reward_risk"] < minimum_net_rr:
                db.execute("UPDATE forward_trades SET status='CANCELLED',actual_risk=?,exit_reason='NET_REWARD_RISK_BELOW_MINIMUM' WHERE id=?",
                           (round(net_economics["risk_per_share"] * int(trade["planned_quantity"]), 2)
                            if net_economics else None, trade["id"]))
                continue
            buy_fee_rate = _fee_rate(pd.Timestamp(expected), "buy", cfg)
            sell_fee_rate = _fee_rate(pd.Timestamp(expected), "sell", cfg)
            expected_stop = stop * (1 - trade_config.slippage_bps_per_side / 10_000)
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
                room = min(trade_config.max_position_value,
                           trade_config.max_deployment - deployed,
                           trade_config.starting_capital - deployed)
                aggregate_cap = trade_config.starting_capital * trade_config.max_aggregate_open_risk_pct / 100
                remaining_risk = max(0.0, aggregate_cap - aggregate_risk)
                risk_budget = min(trade_config.starting_capital * trade_config.max_risk_per_trade_pct / 100,
                                  remaining_risk)
                qty = min(int(risk_budget // risk_per_share), int(room // (entry * (1 + buy_fee_rate))))
            if qty < 1:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='RISK_OR_CAPITAL_CAP' WHERE id=?", (trade["id"],))
                continue
            planned_qty = int(trade["planned_quantity"])
            average_volume = max(0.0, float(trade["planned_average_volume"] or 0))
            if average_volume <= 0:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='NO_SIGNAL_VOLUME_PROVENANCE' WHERE id=?", (trade["id"],))
                continue
            # Daily-bar simulator assumes executable session capacity up to
            # the configured fraction of the signal-date 20-session ADV.
            # It never uses the entry session's final volume to decide an open fill.
            volume_cap = int(average_volume * trade_config.maximum_volume_participation_pct / 100)
            qty = min(qty, volume_cap)
            if qty < 1:
                db.execute("UPDATE forward_trades SET status='CANCELLED', exit_reason='NO_EXECUTABLE_VOLUME' WHERE id=?", (trade["id"],))
                continue
            fill_status = "PARTIAL" if qty < planned_qty else "FULL"
            unfilled_quantity = max(0, planned_qty - qty)
            fee = entry * qty * buy_fee_rate
            entry_slippage = max(0.0, entry - raw_entry) * qty
            close = float(bar["Close"])
            pnl = _forward_trade_pnl(entry, qty, fee, close, expected, trade_config, trade["dividend_cash"])
            mark, unrealized = pnl["exit_price"], pnl["net_pnl"]
            actual_risk = qty * risk_per_share
            db.execute("""UPDATE forward_trades SET status='OPEN', quantity=?, entry_fill_status=?, unfilled_quantity=?, entry_date=?, entry_price=?,
                fees=?,slippage=?,mark_price=?,unrealized_pnl=?,holding_sessions=1,actual_risk=?,risk_budget=? WHERE id=?""",
                       (qty, fill_status, unfilled_quantity, expected, round(entry, 4), round(fee, 2), round(entry_slippage, 2), round(mark, 4),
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
            elif hi >= target and op <= ref:
                exit_reason, exit_price = "TARGET", target
            if exit_reason:
                position = {"id": trade["id"], "entry_price": round(entry, 4), "quantity": qty,
                            "fees": round(fee, 2), "slippage": round(entry_slippage, 2), "holding_sessions": 1}
                _close_trade(db, position, expected, exit_price, exit_reason,
                             apply_exit_slippage=not exit_reason.startswith("TARGET"))
                closed += 1

        _resolve_quote_entry_observations(db, expected)

        # Record only confirmed signals with their feature and selected risk profile.
        queued_count = rejected_count = 0
        profile_row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        selected_risk_profile = profile_row[0] if profile_row else LEGACY_RISK_PROFILE_VERSION
        for row in rows:
            if not paper_risk_config.automatic_paper_trading_enabled:
                continue
            if row.get("candidate_status") != "BREAKOUT_CONFIRMED":
                continue
            if _csv_bool(row, "eligible_for_paper") is not True:
                continue
            circuit_breaker = _paper_entry_gate(db, expected, paper_risk_config)
            if circuit_breaker:
                rejected_count += 1
                continue
            rank = _number(row, "rank")
            if rank is None or not 1 <= rank <= 10:
                continue
            adjusted_entry, adjusted_stop, adjusted_target = (_number(row, k) for k in ("entry_reference", "stop_loss", "target_price"))
            rs = _number(row, "relative_strength") or 0.0
            confidence = _number(row, "confidence_pct") or 0.0
            if not adjusted_entry or not adjusted_stop or not adjusted_target:
                continue
            signal_plan = calculate_trade_plan(
                adjusted_entry, adjusted_stop, adjusted_target,
                row.get("analysis_date"), row.get("candidate_status"),
                risk_budget=paper_risk_config.starting_capital * paper_risk_config.max_risk_per_trade_pct / 100,
                position_value_limit=paper_risk_config.max_position_value,
                minimum_net_reward_risk=paper_risk_config.minimum_net_reward_risk,
                slippage_bps_per_side=paper_risk_config.slippage_bps_per_side,
            )
            if not signal_plan["eligible_for_paper"]:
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
            sector = str(row.get("sector_classification") or "") or None
            industry = str(row.get("industry") or "") or None
            correlation_group = str(row.get("correlation_group") or "") or None
            correlation_method = str(row.get("correlation_method") or "") or None
            quality_score = _number(row, "setup_quality_score")
            market_regime = str(row.get("market_regime") or "") or None
            research_features = feature_snapshot.get("research_features") or {}
            breakout_features = research_features.get("breakout_features") or {}
            planned_average_volume = _number(breakout_features, "average_daily_volume_20d")
            exit_reason = None
            risk_budget = paper_risk_config.starting_capital * paper_risk_config.max_risk_per_trade_pct / 100
            risk_used_at_signal = 0.0
            risk_tier = "FIXED_LEGACY"
            if selected_risk_profile == "adaptive_risk_v1":
                plan, adaptive_candidate, adaptive_config, _account = _adaptive_signal_plan(db, row, entry, stop)
                status = "QUEUED" if plan["approved"] else "REJECTED_RISK"
                target = adaptive_candidate.get("target_price") or baseline_target
                planned_qty = int(plan.get("quantity", 0))
                risk_tier = plan.get("risk_tier")
                risk_budget = float(plan.get("risk_budget", 0) or 0)
                risk_used_at_signal = float(plan.get("risk_per_share_including_costs", 0) or 0) * planned_qty
                risk_config_json = json.dumps(plan["risk_config"], sort_keys=True, separators=(",", ":"))
                risk_config_sha256 = plan["risk_config_sha256"]
                risk_profile_status = "ADAPTIVE_AUTO_PAPER_QUEUED" if plan["approved"] else f"REJECTED:{plan['reason']}"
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
                cfg = BacktestConfig(slippage_bps_per_side=paper_risk_config.slippage_bps_per_side)
                buy_rate = _fee_rate(pd.Timestamp(expected), "buy", cfg)
                sell_rate = _fee_rate(pd.Timestamp(expected), "sell", cfg)
                stop_fill = stop * (1 - paper_risk_config.slippage_bps_per_side / 10_000)
                risk_per_share = entry * (1 + buy_rate) - stop_fill * (1 - sell_rate)
                planned_qty = min(int(risk_budget // risk_per_share),
                                  int(paper_risk_config.max_position_value // (entry * (1 + buy_rate))))
                if planned_qty < 1:
                    continue
                _risk_snapshot, risk_config_json, risk_config_sha256 = _legacy_risk_snapshot(paper_risk_config)
                risk_used_at_signal = planned_qty * max(0.0, entry - stop)
                status = "QUEUED"
                risk_profile_status = "LEGACY_FIXED_ACTIVE"
            cur = db.execute("""INSERT OR IGNORE INTO forward_trades
                (symbol,signal_date,signal_rank,confidence_pct,reference_close,stop_loss,target_price,
                 planned_quantity,planned_average_volume,status,strategy_version,risk_profile_version,risk_profile_status,
                 risk_tier,risk_budget,planned_risk,risk_config_json,risk_config_sha256,feature_snapshot_json,
                 sector,industry,correlation_group,correlation_method,setup_quality_score,market_regime,exit_reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["symbol"], expected, rs, confidence, entry, stop, target, planned_qty, planned_average_volume, status,
                 "baseline_v1", selected_risk_profile, risk_profile_status,
                 risk_tier, risk_budget, round(risk_used_at_signal, 2),
                 risk_config_json, risk_config_sha256,
                 json.dumps(feature_snapshot, sort_keys=True, separators=(",", ":")),
                 sector, industry, correlation_group, correlation_method, quality_score, market_regime, exit_reason))
            if cur.rowcount and status != "REJECTED_RISK":
                queued_count += 1
        circuit_breaker = _paper_entry_gate(db, expected, paper_risk_config)
        ending_equity = _paper_equity(db, paper_risk_config)
        db.execute("INSERT OR REPLACE INTO paper_equity_snapshots(session_date,equity) VALUES(?,?)",
                   (expected, round(ending_equity, 2)))
        db.execute("INSERT INTO paper_sessions(session_date,scan_file,queued,opened,closed,rejected,circuit_breaker) VALUES(?,?,?,?,?,?,?)",
                   (expected, results_file.name, queued_count, opened, closed, rejected_count, circuit_breaker))
        db.commit()
        return {"status": "PROCESSED", "session_date": expected,
                "new_signals_queued": queued_count, "trades_opened": opened,
                "trades_closed": closed, "risk_rejections": rejected_count,
                "dividend_credits": dividend_credit_count, "dividend_cash_credited": dividend_credit_amount,
                "circuit_breaker": circuit_breaker, "orders_placed": False}
    finally:
        db.close()


def get_forward_book(db_path=DB_PATH, trading_mode="all"):
    if trading_mode not in {"all", "swing", "intraday"}:
        raise ValueError("trading_mode must be all, swing, or intraday")
    db = _connect(db_path)
    try:
        trades = [dict(r) for r in db.execute("SELECT * FROM forward_trades ORDER BY signal_date DESC, id DESC")]
        sessions = [dict(r) for r in db.execute("SELECT * FROM paper_sessions ORDER BY session_date DESC")]
        profile_row = db.execute("SELECT value FROM paper_settings WHERE key='risk_profile'").fetchone()
        risk_profile = profile_row[0] if profile_row else LEGACY_RISK_PROFILE_VERSION
        actions_count = int(db.execute("SELECT COUNT(*) FROM dividend_actions").fetchone()[0])
        equity_snapshots = [dict(r) for r in db.execute(
            "SELECT session_date,equity FROM paper_equity_snapshots ORDER BY session_date"
        ).fetchall()]
        entry_trigger_observations = [dict(r) for r in db.execute(
            "SELECT trade_id,symbol,observed_at_utc,observed_price,entry_limit,trigger,fill_status,source,assumed_fill_price,filled_quantity "
            "FROM quote_entry_trigger_events ORDER BY observed_at_utc DESC LIMIT 100"
        ).fetchall()]
    finally:
        db.close()
    if trading_mode != "all":
        trades = [trade for trade in trades if trade.get("trading_mode", "swing") == trading_mode]
        if trading_mode == "intraday":
            # Daily swing sessions, breaker snapshots and dividend credits are not intraday sessions.
            sessions = []
            entry_trigger_observations = []
    closed = [t for t in trades if t["status"] == "CLOSED"]
    wins = [float(t["net_pnl"]) for t in closed if float(t["net_pnl"] or 0) > 0]
    losses = [float(t["net_pnl"]) for t in closed if float(t["net_pnl"] or 0) < 0]
    gross_loss = abs(sum(losses))
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    from adaptive_risk import load_config
    risk_config = load_config()
    equity = float(risk_config.starting_capital)
    peak = equity
    max_drawdown = 0.0
    for snapshot in equity_snapshots:
        equity = float(snapshot["equity"])
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
    if not equity_snapshots:
        equity = peak = float(risk_config.starting_capital)
        for trade in sorted(closed, key=lambda t: (t["exit_date"] or "", t["id"])):
            equity += float(trade["net_pnl"] or 0)
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
    latest_breaker = sessions[0].get("circuit_breaker") if sessions else None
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
        "costs_included": True, "slippage_bps_per_side": risk_config.slippage_bps_per_side,
        "brokerage_assumption": "₹0; actual brokerage varies by broker",
        "live_orders_placed": False, "mode": get_mode(db_path),
        "risk_profile": risk_profile,
        "risk_limits": {
            "daily_loss_limit_pct": risk_config.daily_loss_limit_pct,
            "max_drawdown_limit_pct": risk_config.max_drawdown_limit_pct,
            "max_entries_per_day": risk_config.max_entries_per_day,
            "minimum_net_reward_risk": risk_config.minimum_net_reward_risk,
            "maximum_holding_sessions": risk_config.maximum_holding_sessions,
        },
        "circuit_breaker": latest_breaker,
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
            "latest_session": latest_session, "eligible_setups": eligible_setups,
            "entry_trigger_observations": entry_trigger_observations}

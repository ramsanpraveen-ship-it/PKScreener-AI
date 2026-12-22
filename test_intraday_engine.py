"""Deterministic checks for isolated intraday research/risk primitives."""

import numpy as np
import pandas as pd
import pytest
import json

from intraday_engine import (
    STRATEGIES, IntradayRiskConfig, calculate_intraday_indicators,
    calculate_intraday_transaction_costs, enter_intraday_paper_trade,
    aggregate_intraday_candles, evaluate_candidate, evaluate_intraday_market_filters,
    expire_intraday_positions_after_session, process_intraday_live_quote_observation,
    qualify_live_instrument,
    size_intraday_position, simulate_candidate, square_off_intraday_positions,
    audit_local_intraday_observations, validate_intraday_bars, walk_forward_evaluate,
    summarize_live_market_context,
    build_live_stock_analysis,
)


def bars(sessions=3, bars_per_session=80):
    stamps = []
    for day in pd.date_range("2026-01-05", periods=sessions, freq="B"):
        stamps.extend(pd.date_range(day + pd.Timedelta(hours=9, minutes=15),
                                    periods=bars_per_session, freq="5min"))
    index = pd.DatetimeIndex(stamps)
    close = 100 + np.arange(len(index)) * 0.025 + np.sin(np.arange(len(index)) / 4) * 0.15
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.08
    low = np.minimum(open_, close) - 0.08
    frame = pd.DataFrame({"Open": open_, "High": high, "Low": low,
                          "Close": close, "Volume": 1000 + (np.arange(len(index)) % 15) * 100,
                          "complete": True, "coverage": "historical_complete"}, index=index)
    return frame


def test_causal_indicators_reset_vwap_and_opening_range_by_session():
    frame = bars()
    result = calculate_intraday_indicators(frame)
    assert result.loc[frame.index[0], "VWAP"] == pytest.approx(
        (frame.iloc[0]["High"] + frame.iloc[0]["Low"] + frame.iloc[0]["Close"]) / 3)
    assert result.loc[frame.index[80], "VWAP"] == pytest.approx(
        (frame.iloc[80]["High"] + frame.iloc[80]["Low"] + frame.iloc[80]["Close"]) / 3)
    assert result.loc[frame.index[4], "ORH"] == pytest.approx(frame.iloc[:3]["High"].max())


def test_relative_volume_uses_prior_sessions_at_the_same_time_slot():
    frame = bars(6)
    slot = 9
    for session in range(6):
        frame.iloc[session * 80 + slot, frame.columns.get_loc("Volume")] = 1000 * (session + 1)
    result = calculate_intraday_indicators(frame)
    index = 5 * 80 + slot
    expected = 6000 / np.mean([1000, 2000, 3000, 4000, 5000])
    assert result.iloc[index]["RVOL"] == pytest.approx(expected)


def test_prior_day_levels_and_signals_do_not_use_future_session_values():
    frame = bars(3)
    base = calculate_intraday_indicators(frame)
    assert base.iloc[80]["PDH"] == pytest.approx(frame.iloc[:80]["High"].max())
    changed = frame.copy()
    changed.iloc[160:, changed.columns.get_loc("High")] += 500
    before = evaluate_candidate("previous_day_breakout", frame)
    after = evaluate_candidate("previous_day_breakout", changed)
    assert before.iloc[:160].equals(after.iloc[:160])


def test_utc_intraday_bar_timestamps_convert_to_nse_local_time():
    frame = bars(1).iloc[:5].copy()
    frame.index = frame.index.tz_localize("Asia/Kolkata").tz_convert("UTC")
    normalized = validate_intraday_bars(frame)
    assert normalized.index[0].hour == 9
    assert normalized.index[0].minute == 15


def test_candle_aggregation_sums_volume_and_drops_partial_buckets():
    index = pd.date_range("2026-01-05 09:15", periods=15, freq="min")
    close = np.arange(100.0, 115.0)
    frame = pd.DataFrame({"Open": close - 0.2, "High": close + 0.1,
                          "Low": close - 0.3, "Close": close,
                          "Volume": np.full(15, 10), "complete": True,
                          "coverage": "historical_complete"}, index=index)
    five = aggregate_intraday_candles(frame, source_interval_minutes=1, target_interval_minutes=5)
    assert len(five) == 3
    assert five.iloc[0]["Open"] == pytest.approx(99.8)
    assert five.iloc[0]["Close"] == pytest.approx(104)
    assert five.iloc[0]["Volume"] == 50
    assert five.index[0].hour == 9 and five.index[0].minute == 15
    partial = aggregate_intraday_candles(frame.iloc[:14], source_interval_minutes=1,
                                          target_interval_minutes=5)
    assert len(partial) == 2


def test_observed_only_or_incomplete_candles_fail_closed():
    frame = bars(1)
    frame["coverage"] = "ticks_observed_only"
    with pytest.raises(ValueError, match="provenance"):
        evaluate_candidate("opening_range_breakout", frame)


def test_historical_complete_session_rejects_missing_bar_gap():
    frame = bars(1).drop(index=bars(1).index[10])
    with pytest.raises(ValueError, match="missing or irregular"):
        evaluate_candidate("opening_range_breakout", frame)
    frame = bars(1).drop(columns="complete")
    with pytest.raises(ValueError, match="incomplete"):
        validate_intraday_bars(frame)
    frame = bars(1).drop(columns="coverage")
    with pytest.raises(ValueError, match="provenance"):
        evaluate_candidate("opening_range_breakout", frame)


@pytest.mark.parametrize("strategy", list(STRATEGIES))
def test_each_candidate_returns_boolean_events_and_no_signal_before_open(strategy):
    frame = bars()
    signal = evaluate_candidate(strategy, frame)
    assert signal.dtype == bool
    assert not signal.iloc[:3].any()


def test_next_bar_execution_and_costs_never_create_overnight_trade():
    frame = bars(1)
    trades = simulate_candidate("ema_trend_continuation", {"TEST": frame})
    assert all(pd.Timestamp(row["entry_time"]).date() == pd.Timestamp(row["exit_time"]).date()
               for row in trades)
    assert all(row["entry_time"] > row["signal_time"] for row in trades)
    assert all(row["cost_per_share"] > 0 for row in trades)


def test_intraday_costs_include_brokerage_and_statutory_charges():
    charges = calculate_intraday_transaction_costs(10_000, 10_000)
    assert charges["brokerage"] == pytest.approx(6.0)
    assert charges["stt"] == pytest.approx(2.5)
    assert charges["stamp_duty"] == pytest.approx(0.3)
    assert charges["total"] == pytest.approx(10.6069)


def test_walk_forward_is_research_only_without_provenance_evidence():
    result = walk_forward_evaluate({"TEST": bars(8)}, minimum_out_of_sample_trades=1,
                                   minimum_out_of_sample_stocks=1,
                                   minimum_out_of_sample_sessions=1)
    assert result["accepted"] == []
    assert result["coverage"]["coverage_status"] == "UNVERIFIED"
    assert all(row["status"] in {"RESEARCH_ONLY", "INSUFFICIENT_DATA"}
               for row in result["results"])


def test_position_sizing_respects_risk_and_capital_caps():
    config = IntradayRiskConfig()
    plan = size_intraday_position(100, 98, available_capital=100_000, config=config)
    assert plan["eligible"]
    assert plan["quantity"] == 200
    assert plan["position_value"] <= config.max_position_value
    assert plan["planned_risk"] <= config.starting_capital * config.max_risk_per_trade_pct / 100
    assert not size_intraday_position(100, 98, available_capital=100_000,
                                      aggregate_risk_used=1000, config=config)["eligible"]
    assert not size_intraday_position(100, 98, available_capital=100_000,
                                      open_positions=3, config=config)["eligible"]
    assert not size_intraday_position(100, 98, available_capital=100_000,
                                      entries_today=3, config=config)["eligible"]
    assert not size_intraday_position(100, 98, available_capital=100_000,
                                      daily_loss_used=1000, config=config)["eligible"]


def test_intraday_risk_cannot_enable_live_orders_or_raise_initial_risk_cap():
    with pytest.raises(ValueError, match="0.50%"):
        IntradayRiskConfig(max_risk_per_trade_pct=0.75).validate()
    with pytest.raises(ValueError, match="paper-only"):
        IntradayRiskConfig(live_orders_enabled=True).validate()


def test_market_filters_disable_missing_or_weak_market_context_and_scale_risk():
    missing = evaluate_intraday_market_filters(nifty50_change_pct=None)
    assert not missing["allow_entry"]
    assert missing["status"] == "FILTER_DATA_UNAVAILABLE"
    weak = evaluate_intraday_market_filters(nifty50_change_pct=-0.8,
        nifty100_advancing_pct=20, volatility_pct=3.5, stock_change_pct=-1,
        relative_volume=2, stock_vwap=100, stock_price=101, vwap_slope_pct=0.1, opening_gap_pct=0)
    assert not weak["allow_entry"]
    normal = evaluate_intraday_market_filters(nifty50_change_pct=0.4,
        nifty100_advancing_pct=65, volatility_pct=1.3, stock_change_pct=0.9,
        relative_volume=1.8, stock_vwap=100, stock_price=101, vwap_slope_pct=0.1, opening_gap_pct=0.5)
    assert normal["allow_entry"]
    assert normal["risk_mode"] == "STANDARD"
    cautious = evaluate_intraday_market_filters(nifty50_change_pct=-0.2,
        nifty100_advancing_pct=42, volatility_pct=2.4, stock_change_pct=0.9,
        relative_volume=1.8, stock_vwap=100, stock_price=101, vwap_slope_pct=0.1, opening_gap_pct=2.3)
    assert cautious["allow_entry"]
    assert cautious["risk_mode"] == "REDUCED"


def test_live_market_context_reports_index_and_breadth_but_never_invents_rvol():
    quotes = [{"symbol": "NIFTY 50", "last_price": 1010, "fresh": True,
               "timestamp_basis": "exchange", "exchange_timestamp": "2026-12-14T10:00:00+05:30",
               "ohlc": {"open": 1000, "high": 1015, "low": 995, "close": 1000}},
              {"symbol": "AAA", "last_price": 105, "fresh": True,
               "timestamp_basis": "exchange", "exchange_timestamp": "2026-12-14T10:00:00+05:30",
               "ohlc": {"open": 103, "high": 106, "low": 102, "close": 100},
               "average_price": 104},
              {"symbol": "BBB", "last_price": 99, "fresh": True,
               "timestamp_basis": "exchange", "exchange_timestamp": "2026-12-14T10:00:00+05:30",
               "ohlc": {"open": 100, "high": 101, "low": 98, "close": 100}}]
    result = summarize_live_market_context(quotes, universe={"AAA", "BBB", "CCC"})
    assert result["nifty50_change_pct"] == pytest.approx(1.0)
    assert result["nifty50_intraday_range_pct"] == pytest.approx(2.0)
    assert result["nifty100_advancing_pct"] == pytest.approx(50.0)
    assert result["nifty100_compared_count"] == 2
    assert result["status"] == "WAITING_FOR_FILTER_HISTORY"
    assert not result["allow_entry"]
    assert "same-time historical relative-volume baseline" in result["missing_inputs"]


def test_live_market_context_fails_closed_without_fresh_nifty_index():
    result = summarize_live_market_context([], universe={"AAA"})
    assert result["status"] == "FILTER_DATA_UNAVAILABLE"
    assert "fresh Nifty 50 index price versus previous close" in result["missing_inputs"]


def test_live_stock_analysis_ranks_fresh_nifty100_context_without_calling_it_a_signal():
    quotes = [
        {"symbol": "AAA", "fresh": True, "timestamp_basis": "exchange",
         "exchange_timestamp": "2026-12-14T10:00:00+05:30", "last_price": 110,
         "ohlc": {"open": 101, "high": 111, "low": 100, "close": 100},
         "average_price": 105, "volume": 1000, "best_bid": 109.9, "best_ask": 110.1},
        {"symbol": "BBB", "fresh": True, "timestamp_basis": "exchange",
         "exchange_timestamp": "2026-12-14T10:00:00+05:30", "last_price": 99,
         "ohlc": {"open": 100, "high": 101, "low": 98, "close": 100},
         "average_price": 100, "volume": 2000, "best_bid": 98.9, "best_ask": 99.1},
        {"symbol": "STALE", "fresh": False, "timestamp_basis": "exchange",
         "exchange_timestamp": "2026-12-14T09:00:00+05:30", "last_price": 100,
         "ohlc": {"open": 100, "high": 101, "low": 99, "close": 100}},
    ]
    result = build_live_stock_analysis(quotes, universe={"AAA", "BBB", "STALE"},
                                       nifty50_change_pct=0.2, limit=10)
    assert [row["symbol"] for row in result] == ["AAA", "BBB"]
    assert result[0]["relative_strength_pct"] == pytest.approx(9.8)
    assert result[0]["vwap_position"] == "ABOVE"
    assert result[0]["analysis"] == "POSITIVE_MOMENTUM"
    assert result[0]["paper_entry_eligible"] is False
    assert result[0]["coverage"] == "LIVE_QUOTE_CONTEXT_ONLY"


def test_live_stock_analysis_keeps_rows_when_optional_range_fields_are_missing():
    quote = {"symbol": "AAA", "fresh": True, "timestamp_basis": "exchange",
             "exchange_timestamp": "2026-12-14T10:00:00+05:30", "last_price": 105,
             "ohlc": {"close": 100}, "average_price": 103}
    result = build_live_stock_analysis([quote], universe={"AAA"},
                                       nifty50_change_pct=0.2)
    assert len(result) == 1
    assert result[0]["change_pct"] == pytest.approx(5.0)
    assert result[0]["opening_gap_pct"] is None
    assert result[0]["day_range_position_pct"] is None


def test_live_instrument_filter_requires_verified_eq_liquidity_and_normal_spread():
    valid = {"symbol": "INFY", "series": "EQ", "fresh": True,
             "timestamp_basis": "exchange", "exchange_timestamp": "2026-12-14T10:00:00+05:30",
             "suspended": False, "last_price": 1000, "average_daily_traded_value": 100_000_000,
             "best_bid": 999.5, "best_ask": 1000.5}
    assert qualify_live_instrument(valid, universe={"INFY"})["qualified"]
    illiquid = {**valid, "average_daily_traded_value": 10_000_000}
    assert not qualify_live_instrument(illiquid, universe={"INFY"})["qualified"]
    wide = {**valid, "best_bid": 990, "best_ask": 1000}
    assert "spread" in qualify_live_instrument(wide, universe={"INFY"})["reason"]


def test_tick_archive_audit_does_not_treat_closed_observation_bars_as_historical_complete(tmp_path):
    path = tmp_path / "kite_5m_observations_2026-01-05.jsonl"
    path.write_text(json.dumps({"minute_utc": "2026-01-05T03:45:00+00:00", "symbol": "ABC",
                                "interval_minutes": 5, "coverage": "ticks_observed_only",
                                "source": "kite_connect_websocket", "complete": True}) + "\n")
    result = audit_local_intraday_observations(tmp_path)
    assert result["bar_count"] == 1
    assert result["aggregation_windows_closed"] == 1
    assert result["eligible_for_backtest"] is False


def test_intraday_entry_uses_shared_paper_ledger_and_exits_at_target_once(tmp_path):
    from forward_paper import _connect
    from forward_paper import get_forward_book

    db_path = tmp_path / "forward.sqlite3"
    config = IntradayRiskConfig(automatic_paper_trading_enabled=True)
    signal_time = pd.Timestamp("2026-12-14 10:00:00", tz="Asia/Kolkata")
    signal = {"symbol": "INFY", "strategy_id": "opening_range_breakout",
              "entry_confirmed": True, "entry_price": 100.0, "stop_loss": 99.0,
              "target_price": 102.5, "exchange_timestamp": signal_time.isoformat(),
              "timestamp_basis": "exchange", "quote_age_seconds": 0,
              "liquidity_qualified": True, "market_filters_passed": True,
              "signal_id": "signal-1"}
    opened = enter_intraday_paper_trade(signal, validated_strategy_ids={"opening_range_breakout"},
                                        config=config, db_path=db_path, now=signal_time.to_pydatetime())
    assert opened["accepted"]
    assert opened["trading_mode"] == "intraday"
    duplicate = enter_intraday_paper_trade(signal, validated_strategy_ids={"opening_range_breakout"},
                                           config=config, db_path=db_path, now=signal_time.to_pydatetime())
    assert duplicate["duplicate"]
    db = _connect(db_path)
    try:
        row = db.execute("SELECT * FROM forward_trades WHERE id=?", (opened["trade_id"],)).fetchone()
        assert row["trading_mode"] == "intraday"
        assert row["status"] == "OPEN"
        from adaptive_risk import AdaptiveRiskConfig
        from forward_paper import _adaptive_account_and_positions, _paper_entry_gate
        swing_config = AdaptiveRiskConfig().validate()
        account, swing_positions = _adaptive_account_and_positions(db, swing_config)
        assert account["deployed_capital"] == 0
        assert swing_positions == []
        assert _paper_entry_gate(db, "2026-12-14", swing_config) is None
    finally:
        db.close()
    assert get_forward_book(db_path, "swing")["trades"] == []
    assert len(get_forward_book(db_path, "intraday")["trades"]) == 1

    exit_time = pd.Timestamp("2026-12-14 10:05:00", tz="Asia/Kolkata")
    quote = {"source": "kite_connect_websocket", "symbol": "INFY",
             "last_price": 102.7, "exchange_timestamp": exit_time.isoformat(),
             "received_at_utc": exit_time.tz_convert("UTC").isoformat()}
    stale_check = process_intraday_live_quote_observation(
        quote, db_path=db_path, config=config,
        now=(exit_time + pd.Timedelta(seconds=4)).to_pydatetime())
    assert not stale_check
    closed = process_intraday_live_quote_observation(quote, db_path=db_path, config=config,
                                                      now=exit_time.to_pydatetime())
    assert closed[0]["exit_reason"] == "TARGET"
    assert not process_intraday_live_quote_observation(quote, db_path=db_path, config=config,
                                                       now=exit_time.to_pydatetime())
    db = _connect(db_path)
    try:
        row = db.execute("SELECT * FROM forward_trades WHERE id=?", (opened["trade_id"],)).fetchone()
        assert row["status"] == "CLOSED"
        assert row["trading_mode"] == "intraday"
        assert row["exit_price"] == pytest.approx(102.5)
        assert row["net_pnl"] is not None
        ledger = db.execute("SELECT record_json FROM canonical_trade_ledger WHERE ledger_id=?",
                            (f"forward_paper:{opened['trade_id']}",)).fetchone()
        assert ledger is not None
        assert json.loads(ledger["record_json"])["trading_mode"] == "intraday"
    finally:
        db.close()


def test_intraday_squareoff_requires_fresh_quote_and_never_carries_open_row(tmp_path):
    from forward_paper import _connect

    db_path = tmp_path / "squareoff.sqlite3"
    config = IntradayRiskConfig(automatic_paper_trading_enabled=True)
    signal_time = pd.Timestamp("2026-12-14 10:00:00", tz="Asia/Kolkata")
    signal = {"symbol": "INFY", "strategy_id": "opening_range_breakout",
              "entry_confirmed": True, "entry_price": 100.0, "stop_loss": 99.0,
              "target_price": 102.5, "exchange_timestamp": signal_time.isoformat(),
              "timestamp_basis": "exchange", "quote_age_seconds": 0,
              "liquidity_qualified": True, "market_filters_passed": True}
    opened = enter_intraday_paper_trade(signal, validated_strategy_ids={"opening_range_breakout"},
                                        config=config, db_path=db_path, now=signal_time.to_pydatetime())
    assert opened["accepted"]
    cutoff = pd.Timestamp("2026-12-14 15:20:00", tz="Asia/Kolkata")
    stale = {"symbol": "INFY", "last_price": 101.0, "fresh": False,
             "exchange_timestamp": (cutoff - pd.Timedelta(minutes=1)).isoformat(),
             "received_at_utc": (cutoff - pd.Timedelta(minutes=1)).tz_convert("UTC").isoformat()}
    pending = square_off_intraday_positions([stale], db_path=db_path, config=config,
                                             now=cutoff.to_pydatetime())
    assert pending["pending_symbols"] == ["INFY"]
    current_stamp = cutoff - pd.Timedelta(seconds=1)
    fresh = {**stale, "fresh": True, "exchange_timestamp": current_stamp.isoformat(),
             "received_at_utc": current_stamp.tz_convert("UTC").isoformat()}
    closed = square_off_intraday_positions([fresh], db_path=db_path, config=config,
                                            now=cutoff.to_pydatetime())
    assert closed["status"] == "SQUARED_OFF"
    assert closed["closed"][0]["exit_reason"] == "MANDATORY_INTRADAY_SQUARE_OFF"
    db = _connect(db_path)
    try:
        row = db.execute("SELECT status,exit_date,exit_reason FROM forward_trades WHERE id=?",
                         (opened["trade_id"],)).fetchone()
        assert row["status"] == "CLOSED"
        assert row["exit_date"].endswith("15:20:00+05:30")
        assert row["exit_reason"] == "MANDATORY_INTRADAY_SQUARE_OFF"
    finally:
        db.close()


def test_intraday_data_gap_at_close_is_closed_with_unknown_pnl_not_carried(tmp_path):
    from forward_paper import _connect

    db_path = tmp_path / "expiry.sqlite3"
    config = IntradayRiskConfig(automatic_paper_trading_enabled=True)
    signal_time = pd.Timestamp("2026-12-14 10:00:00", tz="Asia/Kolkata")
    signal = {"symbol": "INFY", "strategy_id": "opening_range_breakout",
              "entry_confirmed": True, "entry_price": 100.0, "stop_loss": 99.0,
              "target_price": 102.5, "exchange_timestamp": signal_time.isoformat(),
              "timestamp_basis": "exchange", "quote_age_seconds": 0,
              "liquidity_qualified": True, "market_filters_passed": True}
    opened = enter_intraday_paper_trade(signal, validated_strategy_ids={"opening_range_breakout"},
                                        config=config, db_path=db_path, now=signal_time.to_pydatetime())
    assert opened["accepted"]
    expired = expire_intraday_positions_after_session(db_path=db_path,
        now=pd.Timestamp("2026-12-14 15:30:01", tz="Asia/Kolkata").to_pydatetime())
    assert expired[0]["exit_reason"] == "MISSED_SQUARE_OFF_DATA_GAP"
    db = _connect(db_path)
    try:
        row = db.execute("SELECT status,exit_price,exit_reason,net_pnl FROM forward_trades WHERE id=?",
                         (opened["trade_id"],)).fetchone()
        assert row["status"] == "CLOSED"
        assert row["exit_price"] is None
        assert row["net_pnl"] is None
        assert row["exit_reason"] == "MISSED_SQUARE_OFF_DATA_GAP"
    finally:
        db.close()


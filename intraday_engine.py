"""Separate, fail-closed NSE cash intraday research and paper-risk primitives.

The module intentionally does not submit broker orders and does not use the
swing scanner's daily signals. Candidate signals are evaluated on completed
bars; the simulator enters on the next bar to avoid same-bar look-ahead.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import time
import hashlib
import json
from typing import Mapping

import numpy as np
import pandas as pd


STRATEGIES = {
    "opening_range_breakout": "Opening Range Breakout",
    "vwap_reclaim_breakout": "VWAP Reclaim / Breakout",
    "first_pullback_trend": "First Pullback After Trend Confirmation",
    "previous_day_breakout": "Previous Day High Breakout",
    "relative_volume_momentum": "Momentum Breakout With Relative Volume",
    "ema_trend_continuation": "EMA Trend Continuation",
    "intraday_level_breakout": "Intraday Support / Resistance Breakout",
    "opening_gap_setup": "Opening Gap Continuation / Reversal",
}

# Default Kite/NSE cash intraday fee schedule audited 14 Dec 2026.
# Brokerage and exchange rates are configurable because fees vary by broker.
DEFAULT_COST_MODEL = {
    "brokerage_rate": 0.0003, "brokerage_cap_per_order": 20.0,
    "stt_sell_rate": 0.00025, "nse_transaction_rate": 0.0000307,
    "stamp_buy_rate": 0.00003, "sebi_rate": 0.0000001, "gst_rate": 0.18,
    "source": "https://zerodha.com/charges",
}

RESEARCH_ONLY = "RESEARCH_ONLY"
VALIDATED = "VALIDATED"


@dataclass(frozen=True)
class IntradayRiskConfig:
    starting_capital: float = 100_000.0
    max_deployment: float = 40_000.0
    max_positions: int = 3
    max_position_value: float = 20_000.0
    minimum_average_daily_traded_value: float = 50_000_000.0
    maximum_spread_pct: float = 0.15
    reduced_risk_pct: float = 0.25
    standard_risk_pct: float = 0.50
    exceptional_risk_pct: float = 0.75
    max_risk_per_trade_pct: float = 0.50
    max_aggregate_risk_pct: float = 1.00
    daily_loss_limit_pct: float = 1.00
    max_entries_per_day: int = 3
    minimum_net_reward_risk: float = 1.5
    automatic_paper_trading_enabled: bool = True
    allow_unvalidated_experimental: bool = True
    paper_trading_only: bool = True
    live_orders_enabled: bool = False
    square_off_time: str = "15:20"

    def validate(self) -> "IntradayRiskConfig":
        for name in ("max_positions", "max_entries_per_day"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{name} must be an integer")
        for name in ("automatic_paper_trading_enabled", "allow_unvalidated_experimental",
                     "paper_trading_only", "live_orders_enabled"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        positive = ("starting_capital", "max_deployment", "max_position_value",
                    "minimum_average_daily_traded_value", "maximum_spread_pct",
                    "minimum_net_reward_risk")
        for name in positive:
            value = getattr(self, name)
            if not np.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        if self.max_deployment > self.starting_capital:
            raise ValueError("max_deployment cannot exceed starting_capital")
        if self.max_position_value > self.max_deployment:
            raise ValueError("max_position_value cannot exceed max_deployment")
        if self.maximum_spread_pct > 1.0:
            raise ValueError("maximum_spread_pct cannot exceed 1.0%")
        if self.max_positions < 1 or self.max_entries_per_day < 1:
            raise ValueError("position and daily-entry limits must be positive integers")
        for name in ("reduced_risk_pct", "standard_risk_pct", "exceptional_risk_pct",
                     "max_risk_per_trade_pct", "max_aggregate_risk_pct", "daily_loss_limit_pct"):
            value = getattr(self, name)
            if not np.isfinite(value) or value <= 0 or value > 100:
                raise ValueError(f"{name} must be between 0 and 100")
        if self.max_risk_per_trade_pct > 0.50:
            raise ValueError("max_risk_per_trade_pct cannot exceed 0.50% before validation")
        if self.max_aggregate_risk_pct > 1.0 or self.daily_loss_limit_pct > 1.0:
            raise ValueError("intraday aggregate risk and daily loss limits cannot exceed 1.00%")
        if not self.reduced_risk_pct <= self.standard_risk_pct <= self.exceptional_risk_pct:
            raise ValueError("risk tiers must increase from reduced to exceptional")
        if not self.paper_trading_only or self.live_orders_enabled:
            raise ValueError("intraday engine is paper-only; live orders are disabled")
        try:
            hour, minute = map(int, self.square_off_time.split(":"))
            time(hour, minute)
        except (ValueError, AttributeError):
            raise ValueError("square_off_time must be a valid HH:MM time") from None
        return self

    def snapshot(self) -> dict:
        return asdict(self.validate())


def validate_intraday_bars(frame: pd.DataFrame, *, require_complete: bool = True) -> pd.DataFrame:
    """Normalize and validate an OHLCV frame; observed-only candles are ineligible."""
    required = {"Open", "High", "Low", "Close", "Volume"}
    if not isinstance(frame, pd.DataFrame) or not required.issubset(frame.columns):
        raise ValueError("Intraday bars require Open, High, Low, Close and Volume columns")
    result = frame.copy()
    result.columns = [str(column).strip().title() for column in result.columns]
    if not isinstance(result.index, pd.DatetimeIndex):
        result.index = pd.to_datetime(result.index, errors="coerce")
    if result.index.tz is not None:
        result.index = result.index.tz_convert("Asia/Kolkata")
    if result.index.hasnans or result.index.has_duplicates or not result.index.is_monotonic_increasing:
        raise ValueError("Intraday candle timestamps must be valid, unique and chronological")
    for name in required:
        result[name] = pd.to_numeric(result[name], errors="coerce")
    if result[list(required)].isna().any().any():
        raise ValueError("Intraday OHLCV contains missing or invalid values")
    if (result[["Open", "High", "Low", "Close"]] <= 0).any().any() or (result["Volume"] < 0).any():
        raise ValueError("Intraday OHLCV prices must be positive and volume non-negative")
    invalid = ((result["High"] < result[["Open", "Close", "Low"]].max(axis=1))
               | (result["Low"] > result[["Open", "Close", "High"]].min(axis=1)))
    if invalid.any():
        raise ValueError("Intraday OHLCV contains impossible high/low values")
    if require_complete:
        if "Complete" not in result.columns or not result["Complete"].map(_truthy).all():
            raise ValueError("Tick-observed or incomplete candles are not eligible for strategy evaluation")
        if "Coverage" not in result.columns or not result["Coverage"].astype(str).str.lower().isin(
                {"complete", "historical_complete", "kite_historical_complete"}).all():
            raise ValueError("Intraday candle provenance is not complete historical/market data")
        session_dates = pd.Series(result.index.date, index=result.index)
        for _day, session in result.groupby(session_dates):
            gaps = session.index.to_series().diff().dropna().dt.total_seconds() / 60
            if len(gaps) and gaps.nunique() != 1:
                raise ValueError("Complete historical sessions cannot contain missing or irregular candles")
    return result


def _truthy(value) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "complete"}


def calculate_intraday_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    """Calculate causal VWAP, EMA, opening range, prior-day levels and RVOL."""
    bars = validate_intraday_bars(frame, require_complete=False)
    out = bars.copy()
    day = pd.Index(out.index.date, name="session")
    typical = (out["High"] + out["Low"] + out["Close"]) / 3.0
    volume = out["Volume"].astype(float)
    weighted = typical * volume
    out["VWAP"] = weighted.groupby(day).cumsum() / volume.groupby(day).cumsum().replace(0, np.nan)
    out["VWAP"] = out["VWAP"].fillna(out["Close"])
    out["EMA9"] = out["Close"].groupby(day).transform(lambda values: values.ewm(span=9, adjust=False).mean())
    out["EMA20"] = out["Close"].groupby(day).transform(lambda values: values.ewm(span=20, adjust=False).mean())
    time_slot = pd.Series(out.index.hour * 60 + out.index.minute, index=out.index)
    # Compare each bar only with the same time-of-day slot on prior sessions.
    out["RVOL"] = volume.groupby(time_slot).transform(
        lambda values: values / values.shift(1).rolling(20, min_periods=5).mean().replace(0, np.nan))
    out["ATR14"] = (out["High"].sub(out["Low"]).groupby(day)
                    .transform(lambda values: values.rolling(14, min_periods=5).mean()))
    sessions = pd.Series(day.to_numpy(), index=out.index)
    minute_of_day = pd.Series(out.index.hour * 60 + out.index.minute, index=out.index)
    first_15 = minute_of_day.groupby(sessions).transform("min") + 15
    opening = minute_of_day < first_15
    out["ORH"] = out["High"].where(opening).groupby(sessions).transform("max")
    out["ORL"] = out["Low"].where(opening).groupby(sessions).transform("min")
    daily = out.groupby(sessions).agg(day_high=("High", "max"), day_low=("Low", "min"),
                                      day_close=("Close", "last"))
    daily.index = pd.Index(daily.index, name="session")
    daily["PDH"] = daily["day_high"].shift(1)
    daily["PDL"] = daily["day_low"].shift(1)
    daily["PDC"] = daily["day_close"].shift(1)
    for col in ("PDH", "PDL", "PDC"):
        out[col] = pd.Series(day.to_numpy(), index=out.index).map(daily[col])
    out["SESSION_OPEN"] = out["Open"].groupby(day).transform("first")
    return out


def aggregate_intraday_candles(frame: pd.DataFrame, *, source_interval_minutes: int,
                              target_interval_minutes: int) -> pd.DataFrame:
    """Aggregate complete bars within each NSE session, dropping partial buckets."""
    if (source_interval_minutes not in {1, 3, 5} or target_interval_minutes not in {5, 15}
            or target_interval_minutes <= source_interval_minutes
            or target_interval_minutes % source_interval_minutes):
        raise ValueError("Source and target intervals must form valid 5 or 15-minute bars")
    bars = validate_intraday_bars(frame, require_complete=True)
    ratio = target_interval_minutes // source_interval_minutes
    session_open = 9 * 60 + 15
    minute = pd.Series(bars.index.hour * 60 + bars.index.minute, index=bars.index)
    elapsed = minute - session_open
    in_session = (elapsed >= 0) & (elapsed < (15 * 60 + 30 - session_open))
    data = bars.loc[in_session].copy()
    if data.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume", "Complete", "Coverage"])
    minute = minute.loc[in_session]
    sessions = pd.Series(data.index.date, index=data.index)
    bucket_start = session_open + ((minute - session_open) // target_interval_minutes) * target_interval_minutes
    groups = pd.DataFrame({"session": sessions,
                           "bucket": bucket_start.to_numpy()}, index=data.index)
    data["_session"] = groups["session"]
    data["_bucket"] = groups["bucket"].to_numpy()
    aggregate = data.groupby(["_session", "_bucket"], sort=True).agg(
        Open=("Open", "first"), High=("High", "max"), Low=("Low", "min"),
        Close=("Close", "last"), Volume=("Volume", "sum"), _count=("Close", "size"))
    aggregate = aggregate.loc[aggregate["_count"] == ratio].copy()
    if aggregate.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume", "Complete", "Coverage"])
    timestamps = [pd.Timestamp(f"{day} {int(bucket)//60:02d}:{int(bucket)%60:02d}").tz_localize("Asia/Kolkata")
                  for day, bucket in aggregate.index]
    aggregate.index = pd.DatetimeIndex(timestamps, name="Timestamp")
    aggregate["Complete"] = True
    aggregate["Coverage"] = "historical_complete"
    return aggregate[["Open", "High", "Low", "Close", "Volume", "Complete", "Coverage"]]


def evaluate_candidate(strategy_id: str, frame: pd.DataFrame) -> pd.Series:
    """Return long setup events at completed-bar timestamps, with no future data."""
    if strategy_id not in STRATEGIES:
        raise ValueError(f"Unknown intraday strategy: {strategy_id}")
    bars = validate_intraday_bars(frame, require_complete=True)
    data = calculate_intraday_indicators(bars)
    close = data["Close"]
    prior_close = close.shift(1)
    after_open = pd.Series(data.index.hour * 60 + data.index.minute >= 9 * 60 + 30,
                           index=data.index)
    if strategy_id == "opening_range_breakout":
        signal = after_open & data["ORH"].notna() & (close > data["ORH"]) & (prior_close <= data["ORH"])
    elif strategy_id == "vwap_reclaim_breakout":
        signal = (close > data["VWAP"]) & (prior_close <= data["VWAP"]) & (close > data["Open"])
    elif strategy_id == "first_pullback_trend":
        trend = (data["EMA9"] > data["EMA20"]) & (close > data["EMA20"])
        signal = trend & (data["Low"].shift(1) <= data["EMA9"].shift(1)) & (close > data["High"].shift(1))
    elif strategy_id == "previous_day_breakout":
        signal = data["PDH"].notna() & (close > data["PDH"]) & (prior_close <= data["PDH"])
    elif strategy_id == "relative_volume_momentum":
        prior_high = data["High"].rolling(20, min_periods=10).max().shift(1)
        signal = (close > prior_high) & (data["RVOL"] >= 1.5)
    elif strategy_id == "ema_trend_continuation":
        signal = (data["EMA9"] > data["EMA20"]) & (close > data["EMA9"]) & (prior_close <= data["EMA9"].shift(1))
    elif strategy_id == "intraday_level_breakout":
        resistance = data["High"].groupby(pd.Index(data.index.date)).transform(
            lambda values: values.rolling(30, min_periods=10).max().shift(1))
        signal = (close > resistance) & (prior_close <= resistance)
    else:
        gap = data["SESSION_OPEN"] / data["PDC"] - 1.0
        opening_bar = pd.Series(data.index.hour * 60 + data.index.minute <= 9 * 60 + 35,
                                index=data.index)
        gap_continuation = (gap >= 0.005) & (close > data["VWAP"])
        gap_reversal = (gap <= -0.005) & (close > data["VWAP"]) & (close > data["SESSION_OPEN"])
        signal = (gap_continuation | gap_reversal) & ~opening_bar
    # Avoid signals in the opening auction and after the defined entry cutoff.
    tradable = ((data.index.hour * 60 + data.index.minute) >= 9 * 60 + 30) & \
               ((data.index.hour * 60 + data.index.minute) < 14 * 60 + 45)
    return signal.fillna(False).astype(bool) & tradable


def evaluate_live_forward_signals(symbol: str, live_bars: list[dict]) -> list[dict]:
    """Detect next-tick paper signals from completed WebSocket bars.

    This is deliberately separate from historical validation: the resulting
    events are forward-only experimental evidence and cannot qualify a strategy.
    Strategies needing prior-session or seasonal volume data are omitted.
    """
    if not symbol or not isinstance(live_bars, list):
        return []
    rows = [row for row in live_bars if isinstance(row, dict)
            and str(row.get("symbol") or "").upper() == symbol.upper()
            and row.get("interval_minutes") == 1 and row.get("complete") is True
            and row.get("coverage") == "ticks_observed_only"]
    if len(rows) < 2:
        return []
    rows.sort(key=lambda row: row.get("minute_utc", ""))
    latest = rows[-1]
    try:
        if float(latest.get("volume", 0) or 0) <= 0:
            return []
        stamp = pd.Timestamp(latest["minute_utc"]).tz_convert("Asia/Kolkata")
        frame = pd.DataFrame([{
            "Open": row["open"], "High": row["high"], "Low": row["low"],
            "Close": row["close"], "Volume": row["volume"],
            "AveragePrice": row.get("average_price"),
        } for row in rows], index=pd.DatetimeIndex(
            [pd.Timestamp(row["minute_utc"]).tz_convert("Asia/Kolkata") for row in rows]))
        frame = frame.loc[frame.index.date == stamp.date()]
        if len(frame) < 2 or frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
            return []
        data = calculate_intraday_indicators(frame)
        close, prior_close = data["Close"], data["Close"].shift(1)
        average_vwap = pd.to_numeric(frame["AveragePrice"], errors="coerce")
        average_vwap = average_vwap.where(average_vwap > 0)
        data["VWAP"] = average_vwap
        minute = stamp.hour * 60 + stamp.minute
        if minute < 9 * 60 + 30 or minute >= 14 * 60 + 45:
            return []
        latest_data = data.iloc[-1]
        opening_minutes = frame.index[(frame.index.hour == 9)
                                      & (frame.index.minute >= 15)
                                      & (frame.index.minute < 30)]
        complete_opening_range = (
            len(opening_minutes) == 15
            and list(opening_minutes) == list(pd.date_range(
                stamp.normalize() + pd.Timedelta(hours=9, minutes=15),
                periods=15, freq="min", tz="Asia/Kolkata")))
        orb_high = (float(frame.loc[opening_minutes, "High"].max())
                    if complete_opening_range else None)
        vwap_known = bool(pd.notna(average_vwap.iloc[-1])
                          and pd.notna(average_vwap.iloc[-2]))
        signals = {
            "opening_range_breakout": bool(orb_high is not None
                and close.iloc[-1] > orb_high and prior_close.iloc[-1] <= orb_high),
            "vwap_reclaim_breakout": bool(vwap_known
                and close.iloc[-1] > average_vwap.iloc[-1]
                and prior_close.iloc[-1] <= average_vwap.iloc[-2]
                and close.iloc[-1] > data["Open"].iloc[-1]),
            "ema_trend_continuation": bool(len(data) >= 21
                and latest_data["EMA9"] > latest_data["EMA20"]
                and close.iloc[-1] > latest_data["EMA9"]
                and prior_close.iloc[-1] <= data["EMA9"].iloc[-2]),
        }
        signal_time = (stamp + pd.Timedelta(minutes=1)).isoformat(timespec="seconds")
        result = []
        for strategy_id, confirmed in signals.items():
            if confirmed:
                result.append({"strategy_id": strategy_id, "symbol": symbol.upper(),
                               "signal_timestamp": signal_time,
                               "signal_id": f"{strategy_id}:{symbol.upper()}:{signal_time}",
                               "signal_bar_close": float(close.iloc[-1]),
                               "signal_bar_low": float(data["Low"].iloc[-3:].min()),
                               "signal_vwap": (float(average_vwap.iloc[-1])
                                   if pd.notna(average_vwap.iloc[-1]) else None)})
        return result
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        return []


def qualify_live_entry_v2(strategy_id: str, live_bars: list[dict], signal_timestamp: str) -> dict:
    """Require a later, aligned trend and strong close for experimental v2 entries.

    This is a forward-paper quality gate, not historical validation. Tick-observed
    candles remain incomplete evidence, so the gate also requires consecutive bars.
    """
    if strategy_id not in {"opening_range_breakout", "vwap_reclaim_breakout",
                           "ema_trend_continuation"}:
        return {"qualified": False, "reason": "Strategy has no v2 live confirmation rule"}
    rows = [row for row in live_bars if isinstance(row, dict)
            and row.get("interval_minutes") == 1 and row.get("complete") is True
            and row.get("coverage") == "ticks_observed_only"]
    rows.sort(key=lambda row: row.get("minute_utc", ""))
    if len(rows) < 24:
        return {"qualified": False, "reason": "Needs at least 24 completed one-minute candles"}
    try:
        signal_time = pd.Timestamp(signal_timestamp)
        signal_time = (signal_time.tz_localize("Asia/Kolkata") if signal_time.tzinfo is None
                       else signal_time.tz_convert("Asia/Kolkata"))
        stamp = pd.Timestamp(rows[-1]["minute_utc"]).tz_convert("Asia/Kolkata")
        if signal_time.time() < time(10, 0):
            return {"qualified": False, "reason": "Opening volatility window; entries start at 10:00"}
        if stamp + pd.Timedelta(minutes=1) != signal_time:
            return {"qualified": False, "reason": "Signal candle is no longer the latest completed candle"}
        frame = pd.DataFrame([{
            "Open": row["open"], "High": row["high"], "Low": row["low"],
            "Close": row["close"], "AveragePrice": row.get("average_price"),
        } for row in rows], index=pd.DatetimeIndex(
            [pd.Timestamp(row["minute_utc"]).tz_convert("Asia/Kolkata") for row in rows]))
        frame = frame.loc[frame.index.date == stamp.date()]
        recent = frame.index[-5:]
        if len(recent) != 5 or not all(
                recent[i - 1] + pd.Timedelta(minutes=1) == recent[i] for i in range(1, 5)):
            return {"qualified": False, "reason": "Needs five consecutive completed one-minute candles"}
        close = pd.to_numeric(frame["Close"], errors="coerce")
        vwap = pd.to_numeric(frame["AveragePrice"], errors="coerce")
        if len(frame) < 24 or vwap.iloc[-4:].isna().any() or (vwap.iloc[-4:] <= 0).any():
            return {"qualified": False, "reason": "Current-session VWAP history is incomplete"}
        ema9 = close.ewm(span=9, adjust=False).mean()
        ema20 = close.ewm(span=20, adjust=False).mean()
        latest = frame.iloc[-1]
        candle_range = float(latest["High"] - latest["Low"])
        close_position = ((float(latest["Close"]) - float(latest["Low"])) / candle_range
                          if candle_range > 0 else 0.0)
        checks = {
            "trend_alignment": ema9.iloc[-1] > ema20.iloc[-1]
                and ema20.iloc[-1] > ema20.iloc[-4],
            "price_above_vwap": float(latest["Close"]) > float(vwap.iloc[-1]),
            "vwap_rising": float(vwap.iloc[-1]) > float(vwap.iloc[-4]),
            "strong_green_close": float(latest["Close"]) > float(latest["Open"])
                and close_position >= 0.70,
        }
        failed = [name for name, passed in checks.items() if not passed]
        return {"qualified": not failed,
                "reason": None if not failed else "Failed v2 confirmation: " + ", ".join(failed)}
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        return {"qualified": False, "reason": "Live confirmation data is invalid"}


def evaluate_intraday_market_filters(*, nifty50_change_pct=None,
                                     nifty100_advancing_pct=None,
                                     volatility_pct=None,
                                     stock_change_pct=None,
                                     relative_volume=None,
                                     stock_vwap=None,
                                     stock_price=None,
                                     vwap_slope_pct=None,
                                     opening_gap_pct=None) -> dict:
    """Apply deterministic long-entry market and liquidity filters fail-closed."""
    values = (nifty50_change_pct, nifty100_advancing_pct, volatility_pct,
              stock_change_pct, relative_volume, stock_vwap, stock_price,
              vwap_slope_pct, opening_gap_pct)
    try:
        numbers = [float(value) for value in values]
    except (TypeError, ValueError):
        return {"status": "FILTER_DATA_UNAVAILABLE", "allow_entry": False,
                "risk_mode": "DISABLED", "reasons": ["Required market-filter data is unavailable"]}
    if not all(np.isfinite(value) for value in numbers):
        return {"status": "FILTER_DATA_UNAVAILABLE", "allow_entry": False,
                "risk_mode": "DISABLED", "reasons": ["Market-filter values are not finite"]}
    benchmark, breadth, volatility, stock_change, rvol, vwap, price, vwap_slope, gap = numbers
    if breadth < 0 or breadth > 100 or volatility < 0 or rvol < 0 or vwap <= 0 or price <= 0:
        return {"status": "FILTER_DATA_UNAVAILABLE", "allow_entry": False,
                "risk_mode": "DISABLED", "reasons": ["Market-filter values are outside valid ranges"]}
    reject = []
    reduce = []
    if benchmark <= -0.50:
        reject.append("Nifty 50 direction is materially weak")
    elif benchmark < 0:
        reduce.append("Nifty 50 direction is slightly negative")
    if breadth < 35:
        reject.append("Nifty 100 breadth is weak")
    elif breadth < 50:
        reduce.append("Nifty 100 breadth is mixed")
    if volatility > 3.0:
        reject.append("Market volatility exceeds the entry limit")
    elif volatility > 2.0:
        reduce.append("Market volatility is elevated")
    if stock_change < benchmark:
        reject.append("Stock relative strength is below Nifty 50")
    if rvol < 1.0:
        reject.append("Intraday volume is below its same-time historical baseline")
    if price <= vwap:
        reject.append("Stock price is not above VWAP")
    if vwap_slope <= 0:
        reject.append("VWAP direction is not rising")
    if abs(gap) > 3.0:
        reject.append("Opening gap exceeds the regular setup threshold")
    elif abs(gap) > 2.0:
        reduce.append("Opening gap is extended")
    if reject:
        return {"status": "ENTRY_DISABLED", "allow_entry": False,
                "risk_mode": "DISABLED", "reasons": reject + reduce}
    return {"status": "REDUCED_RISK" if reduce else "STANDARD_RISK",
            "allow_entry": True, "risk_mode": "REDUCED" if reduce else "STANDARD",
            "reasons": reduce}


def summarize_live_market_context(quotes: list[dict], *, universe: set[str]) -> dict:
    """Summarize verifiable live breadth/index context without inventing RVOL."""
    fresh = {str(row.get("symbol", "")).upper(): row for row in quotes
             if isinstance(row, dict) and row.get("fresh") is True
             and row.get("timestamp_basis") == "exchange" and row.get("exchange_timestamp")}
    stocks = [fresh[symbol] for symbol in universe if symbol in fresh]
    changes = []
    gaps = []
    advancing = 0
    comparable = 0
    vwap_count = 0
    for quote in stocks:
        ohlc = quote.get("ohlc") if isinstance(quote.get("ohlc"), dict) else {}
        try:
            price, previous_close = float(quote["last_price"]), float(ohlc["close"])
            if price <= 0 or previous_close <= 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        comparable += 1
        advancing += int(price > previous_close)
        changes.append((price / previous_close - 1) * 100)
        try:
            opening = float(ohlc["open"])
            if opening > 0:
                gaps.append((opening / previous_close - 1) * 100)
        except (KeyError, TypeError, ValueError):
            pass
        try:
            vwap_count += int(float(quote.get("average_price", 0)) > 0)
        except (TypeError, ValueError):
            pass
    benchmark = fresh.get("NIFTY 50", {})
    benchmark_change = benchmark_volatility = None
    index_ohlc = benchmark.get("ohlc") if isinstance(benchmark.get("ohlc"), dict) else {}
    try:
        last, previous_close = float(benchmark["last_price"]), float(index_ohlc["close"])
        if last > 0 and previous_close > 0:
            benchmark_change = (last / previous_close - 1) * 100
        opening, high, low = (float(index_ohlc[key]) for key in ("open", "high", "low"))
        if opening > 0 and high >= low > 0:
            benchmark_volatility = (high - low) / opening * 100
    except (KeyError, TypeError, ValueError):
        pass
    missing = []
    if benchmark_change is None:
        missing.append("fresh Nifty 50 index price versus previous close")
    if comparable == 0:
        missing.append("Nifty 100 constituent breadth")
    if benchmark_volatility is None:
        missing.append("Nifty 50 intraday range")
    # Full-mode ticks provide cumulative volume/current average price, but not a
    # point-in-time same-slot seasonal baseline or a reliable VWAP slope.
    missing.extend(["same-time historical relative-volume baseline", "VWAP direction history"])
    context_missing = any(item in missing for item in (
        "fresh Nifty 50 index price versus previous close", "Nifty 100 constituent breadth",
        "Nifty 50 intraday range"))
    return {
        "status": "FILTER_DATA_UNAVAILABLE" if context_missing else "WAITING_FOR_FILTER_HISTORY",
        "nifty50_change_pct": round(benchmark_change, 4) if benchmark_change is not None else None,
        "nifty50_intraday_range_pct": round(benchmark_volatility, 4) if benchmark_volatility is not None else None,
        "nifty100_advancing_pct": round(100 * advancing / comparable, 2) if comparable else None,
        "nifty100_compared_count": comparable,
        "nifty100_fresh_count": len(stocks),
        "median_stock_change_pct": round(float(np.median(changes)), 4) if changes else None,
        "median_opening_gap_pct": round(float(np.median(gaps)), 4) if gaps else None,
        "stocks_with_live_average_price": vwap_count,
        "missing_inputs": missing,
        "allow_entry": False,
    }


def build_live_stock_analysis(quotes: list[dict], *, universe: set[str],
                             nifty50_change_pct: float | None, limit: int = 10) -> list[dict]:
    """Rank fresh Nifty100 observations by live context, not backtested signals."""
    if not isinstance(limit, int) or limit < 1 or limit > 10:
        raise ValueError("Live analysis limit must be between 1 and 10")
    rows = []
    for quote in quotes:
        if not isinstance(quote, dict) or quote.get("fresh") is not True:
            continue
        symbol = str(quote.get("symbol", "")).upper().strip()
        if symbol not in universe or quote.get("timestamp_basis") != "exchange" or not quote.get("exchange_timestamp"):
            continue
        try:
            price = float(quote["last_price"])
            ohlc = quote.get("ohlc") if isinstance(quote.get("ohlc"), dict) else {}
            previous_close = float(ohlc["close"])
            if min(price, previous_close) <= 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        change = (price / previous_close - 1) * 100
        relative_strength = change - float(nifty50_change_pct) if nifty50_change_pct is not None else None
        try:
            opening = float(ohlc["open"])
            gap = (opening / previous_close - 1) * 100 if opening > 0 else None
        except (KeyError, TypeError, ValueError):
            gap = None
        try:
            high, low = float(ohlc["high"]), float(ohlc["low"])
            range_position = ((price - low) / (high - low) * 100
                              if high >= price >= low and high > low else None)
        except (KeyError, TypeError, ValueError):
            range_position = None
        try:
            average_price = float(quote.get("average_price"))
            if not np.isfinite(average_price) or average_price <= 0:
                average_price = None
        except (TypeError, ValueError):
            average_price = None
        vwap_distance = ((price / average_price - 1) * 100
                         if average_price is not None else None)
        vwap_position = ("ABOVE" if vwap_distance is not None and vwap_distance > 0.03
                         else "BELOW" if vwap_distance is not None and vwap_distance < -0.03
                         else "AT" if vwap_distance is not None else "UNAVAILABLE")
        try:
            volume = max(0, int(quote.get("volume", 0)))
        except (TypeError, ValueError):
            volume = 0
        turnover = price * volume if volume else None
        try:
            bid, ask = float(quote["best_bid"]), float(quote["best_ask"])
            spread = (ask - bid) / ((ask + bid) / 2) * 100 if bid > 0 and ask >= bid else None
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            spread = None
        if relative_strength is None:
            bias = "INDEX_CONTEXT_WAITING"
        elif relative_strength >= 0.25 and vwap_position == "ABOVE" and (range_position or 0) >= 70:
            bias = "POSITIVE_MOMENTUM"
        elif relative_strength > 0 and vwap_position == "ABOVE":
            bias = "POSITIVE_BIAS"
        elif relative_strength < -0.25 or vwap_position == "BELOW":
            bias = "WEAK_BIAS"
        else:
            bias = "MIXED"
        score = ((relative_strength or 0) * 0.45 + change * 0.25
                 + ((vwap_distance or 0) * 0.2)
                 + (((range_position or 0) - 50) / 50) * 0.1)
        rows.append({
            "symbol": symbol, "live_price": round(price, 2),
            "change_pct": round(change, 2),
            "relative_strength_pct": round(relative_strength, 2) if relative_strength is not None else None,
            "vwap_position": vwap_position,
            "vwap_distance_pct": round(vwap_distance, 2) if vwap_distance is not None else None,
            "opening_gap_pct": round(gap, 2) if gap is not None else None,
            "day_range_position_pct": round(range_position, 1) if range_position is not None else None,
            "volume_so_far": volume,
            "traded_value_so_far": round(turnover, 2) if turnover is not None else None,
            "spread_pct": round(spread, 3) if spread is not None else None,
            "analysis": bias, "quote_time": quote.get("exchange_timestamp"),
            "coverage": "LIVE_QUOTE_CONTEXT_ONLY", "paper_entry_eligible": False,
            "_rank_score": score,
        })
    ranked = sorted(rows, key=lambda row: (-row["_rank_score"], row["symbol"]))[:limit]
    for row in ranked:
        row.pop("_rank_score", None)
    return ranked


def qualify_live_instrument(quote: dict, *, universe: set[str],
                            config: IntradayRiskConfig | None = None) -> dict:
    """Reject stale, non-EQ, low-value or wide-spread names before strategy checks."""
    config = (config or IntradayRiskConfig()).validate()
    if not isinstance(quote, dict):
        return {"qualified": False, "reason": "Quote is unavailable"}
    symbol = str(quote.get("symbol", "")).strip().upper()
    if symbol not in universe:
        return {"qualified": False, "reason": "Outside verified Nifty 100 universe"}
    if str(quote.get("series", "")).upper() != "EQ":
        return {"qualified": False, "reason": "Instrument is not an NSE EQ security"}
    if quote.get("suspended") is True or quote.get("fresh") is not True:
        return {"qualified": False, "reason": "Instrument is suspended or quote is stale"}
    if quote.get("timestamp_basis") != "exchange" or not quote.get("exchange_timestamp"):
        return {"qualified": False, "reason": "Exchange-time live quote is unavailable"}
    try:
        price = float(quote["last_price"])
        daily_value = float(quote["average_daily_traded_value"])
        bid, ask = float(quote["best_bid"]), float(quote["best_ask"])
    except (KeyError, TypeError, ValueError):
        return {"qualified": False, "reason": "Price, historical traded value, or best bid/ask is unavailable"}
    if not all(np.isfinite(value) for value in (price, daily_value, bid, ask)) or min(price, bid, ask) <= 0:
        return {"qualified": False, "reason": "Quote or traded-value inputs are invalid"}
    if daily_value < config.minimum_average_daily_traded_value:
        return {"qualified": False, "reason": "Average daily traded value is below the liquidity minimum"}
    if ask < bid:
        return {"qualified": False, "reason": "Bid/ask market is crossed"}
    spread_pct = (ask - bid) / ((ask + bid) / 2) * 100
    if spread_pct > config.maximum_spread_pct:
        return {"qualified": False, "reason": "Bid/ask spread is abnormal"}
    return {"qualified": True, "symbol": symbol, "live_price": price,
            "average_daily_traded_value": daily_value, "spread_pct": spread_pct,
            "reason": None}


def simulate_candidate(strategy_id: str, candles: Mapping[str, pd.DataFrame], *,
                       slippage_bps_per_side: float = 5.0,
                       target_r: float = 1.5,
                       max_trades_per_symbol_day: int = 1) -> list[dict]:
    """Conservative next-bar-open simulator; assumes stop-first on ambiguous bars."""
    if slippage_bps_per_side < 0 or target_r <= 0:
        raise ValueError("Execution assumptions must be non-negative and target_r positive")
    trades = []
    for symbol, raw in candles.items():
        bars = validate_intraday_bars(raw, require_complete=True)
        indicators = calculate_intraday_indicators(bars)
        signals = evaluate_candidate(strategy_id, bars)
        entries_by_day: dict[object, int] = {}
        for location in np.flatnonzero(signals.to_numpy()):
            entry_location = location + 1
            if entry_location >= len(bars):
                continue
            signal_ts = bars.index[location]
            entry_ts = bars.index[entry_location]
            if signal_ts.date() != entry_ts.date():
                continue
            if entries_by_day.get(signal_ts.date(), 0) >= max_trades_per_symbol_day:
                continue
            entry_ref = float(bars.iloc[entry_location]["Open"])
            atr = indicators.iloc[location]["ATR14"]
            if not np.isfinite(atr) or atr <= 0:
                atr = float(bars.iloc[location]["High"] - bars.iloc[location]["Low"])
            risk = max(entry_ref * 0.0025, float(atr))
            stop = entry_ref - risk
            target = entry_ref + target_r * risk
            entry = entry_ref * (1 + slippage_bps_per_side / 10_000)
            exit_price = None
            exit_reason = None
            exit_ts = None
            for j in range(entry_location, len(bars)):
                row = bars.iloc[j]
                if bars.index[j].date() != entry_ts.date():
                    break
                stop_hit = float(row["Low"]) <= stop
                target_hit = float(row["High"]) >= target
                if stop_hit:
                    exit_price, exit_reason, exit_ts = min(float(row["Open"]), stop), "STOP_LOSS", bars.index[j]
                    break
                if target_hit:
                    exit_price, exit_reason, exit_ts = target, "TARGET", bars.index[j]
                    break
                if (bars.index[j].hour, bars.index[j].minute) >= (15, 20):
                    exit_price, exit_reason, exit_ts = float(row["Close"]), "SQUARE_OFF", bars.index[j]
                    break
            if exit_price is None:
                same_day = np.flatnonzero(np.asarray([stamp.date() == entry_ts.date() for stamp in bars.index]))
                if len(same_day):
                    j = int(same_day[-1])
                    exit_price, exit_reason, exit_ts = float(bars.iloc[j]["Close"]), "SESSION_END", bars.index[j]
            if exit_price is None:
                continue
            exit_fill = exit_price * (1 - slippage_bps_per_side / 10_000)
            gross = exit_fill - entry
            charges = calculate_intraday_transaction_costs(entry, exit_fill)
            cost = charges["total"]
            net = gross - cost
            trades.append({"strategy": strategy_id, "symbol": str(symbol).upper(),
                           "signal_time": signal_ts.isoformat(), "entry_time": entry_ts.isoformat(),
                           "exit_time": exit_ts.isoformat(), "entry_price": entry,
                           "exit_price": exit_fill, "stop_loss": stop, "target": target,
                           "exit_reason": exit_reason, "gross_pnl_per_share": gross,
                           "cost_per_share": cost, "costs": charges,
                           "net_pnl_per_share": net,
                           "net_r_multiple": net / risk, "holding_minutes":
                           max(0, int((exit_ts - entry_ts).total_seconds() // 60))})
            entries_by_day[signal_ts.date()] = entries_by_day.get(signal_ts.date(), 0) + 1
    return trades


def summarize_trades(trades: list[dict]) -> dict:
    """Summarize net trade outcomes without presenting win rate as a selector."""
    if not trades:
        return {"trade_count": 0, "win_rate_pct": None, "net_profit_per_share": 0.0,
                "profit_factor": None, "average_win": None, "average_loss": None,
                "expectancy": None, "max_drawdown_per_share": 0.0,
                "average_holding_minutes": None, "stocks_tested": 0}
    frame = pd.DataFrame(trades).sort_values("exit_time", kind="stable")
    outcomes = frame["net_pnl_per_share"].astype(float)
    wins, losses = outcomes[outcomes > 0], outcomes[outcomes < 0]
    equity = outcomes.cumsum()
    drawdown = equity - equity.cummax().clip(lower=0)
    return {"trade_count": int(len(frame)), "win_rate_pct": round(float((outcomes > 0).mean() * 100), 4),
            "net_profit_per_share": round(float(outcomes.sum()), 6),
            "profit_factor": round(float(wins.sum() / abs(losses.sum())), 6) if len(losses) else None,
            "average_win": round(float(wins.mean()), 6) if len(wins) else None,
            "average_loss": round(float(abs(losses.mean())), 6) if len(losses) else None,
            "expectancy": round(float(outcomes.mean()), 6),
            "max_drawdown_per_share": round(float(abs(drawdown.min())), 6),
            "average_holding_minutes": round(float(frame["holding_minutes"].mean()), 4),
            "stocks_tested": int(frame["symbol"].nunique())}


def calculate_intraday_transaction_costs(buy_turnover: float, sell_turnover: float,
                                         cost_model: dict | None = None) -> dict:
    """Estimate brokerage and statutory NSE cash intraday charges per round trip."""
    model = {**DEFAULT_COST_MODEL, **(cost_model or {})}
    buy, sell = float(buy_turnover), float(sell_turnover)
    if not np.isfinite(buy) or not np.isfinite(sell) or buy < 0 or sell < 0 or buy + sell <= 0:
        raise ValueError("At least one positive buy or sell turnover is required")
    brokerage_buy = min(model["brokerage_cap_per_order"], buy * model["brokerage_rate"])
    brokerage_sell = min(model["brokerage_cap_per_order"], sell * model["brokerage_rate"])
    transaction = (buy + sell) * model["nse_transaction_rate"]
    sebi = (buy + sell) * model["sebi_rate"]
    stt = sell * model["stt_sell_rate"]
    stamp = buy * model["stamp_buy_rate"]
    gst = (brokerage_buy + brokerage_sell + transaction + sebi) * model["gst_rate"]
    parts = {"brokerage": brokerage_buy + brokerage_sell, "stt": stt,
             "nse_transaction": transaction, "sebi": sebi, "stamp_duty": stamp,
             "gst": gst}
    return {**{key: round(float(value), 4) for key, value in parts.items()},
            "total": round(float(sum(parts.values())), 4), "cost_model": model["source"]}


def target_price_for_minimum_net_reward_risk(entry: float, stop: float, minimum_net_rr: float,
                                             *, initial_reward_r: float = 2.0,
                                             slippage_bps_per_side: float = 5.0,
                                             tick_size: float = 0.05) -> float:
    """Keep the usual 2R target when it passes costs; otherwise solve for the
    nearest higher tick that satisfies the configured net reward/risk floor.
    """
    values = (entry, stop, minimum_net_rr, initial_reward_r, slippage_bps_per_side, tick_size)
    if any(not np.isfinite(value) for value in values) or entry <= stop or stop <= 0:
        raise ValueError("Entry, stop, reward/risk, slippage and tick inputs must be finite and valid")
    if minimum_net_rr <= 0 or initial_reward_r <= 0 or slippage_bps_per_side < 0 or tick_size <= 0:
        raise ValueError("Reward/risk, tick size and slippage inputs must be positive")

    slippage = slippage_bps_per_side / 10_000
    entry_fill = entry * (1 + slippage)
    stop_exit = stop * (1 - slippage)
    entry_charge = calculate_intraday_transaction_costs(entry_fill, 0)["total"]
    stop_charge = calculate_intraday_transaction_costs(0, stop_exit)["total"]
    risk_per_share = entry_fill + entry_charge - stop_exit + stop_charge
    if risk_per_share <= 0:
        raise ValueError("Cost-adjusted per-share risk must be positive")

    def net_reward_risk(target: float) -> float:
        target_exit = target * (1 - slippage)
        target_charge = calculate_intraday_transaction_costs(0, target_exit)["total"]
        reward_per_share = target_exit - target_charge - entry_fill - entry_charge
        return reward_per_share / risk_per_share

    target = entry + (entry - stop) * initial_reward_r
    if net_reward_risk(target) < minimum_net_rr:
        low = entry
        high = max(target, entry + (entry - stop) * (minimum_net_rr + 1))
        for _ in range(32):
            if net_reward_risk(high) >= minimum_net_rr:
                break
            high = entry + (high - entry) * 2
        else:
            raise ValueError("Could not find a finite target for the configured net reward/risk")
        for _ in range(64):
            midpoint = (low + high) / 2
            if net_reward_risk(midpoint) >= minimum_net_rr:
                high = midpoint
            else:
                low = midpoint
        target = high
    # NSE EQ prices trade in ₹0.05 increments; round upward so rounding never
    # pushes the net reward/risk back below the configured floor.
    return round(np.ceil((target - 1e-10) / tick_size) * tick_size, 2)


def enter_intraday_paper_trade(signal: dict, *, validated_strategy_ids: set[str] | None = None,
                               config: IntradayRiskConfig | None = None,
                               db_path=None, now=None) -> dict:
    """Open an idempotent paper position in the existing forward_trades ledger.

    This function accepts already-confirmed strategy events from the live
    scanner. It never contacts a broker. Unvalidated entries require the
    separate experimental flag, and automatic mode must also be enabled.
    """
    from datetime import datetime
    from pathlib import Path
    from nse_calendar import IST, is_nse_trading_day
    from nifty100_universe import load_nifty100_universe
    from forward_paper import DB_PATH, _connect, sync_canonical_trade_ledger

    config = (config or IntradayRiskConfig()).validate()
    strategy_id = str(signal.get("strategy_id", ""))
    if not config.automatic_paper_trading_enabled:
        return {"accepted": False, "reason": "Automatic intraday paper entries are disabled"}
    is_validated = strategy_id in (validated_strategy_ids or set())
    if not is_validated and not config.allow_unvalidated_experimental:
        return {"accepted": False, "reason": "Strategy has not passed historical validation"}
    if signal.get("entry_confirmed") is not True:
        return {"accepted": False, "reason": "Live entry confirmation is missing"}
    if signal.get("liquidity_qualified") is not True or signal.get("market_filters_passed") is not True:
        return {"accepted": False, "reason": "Liquidity or deterministic market filters did not pass"}
    symbol = str(signal.get("symbol", "")).strip().upper()
    if not symbol or len(symbol) > 32:
        return {"accepted": False, "reason": "Invalid equity symbol"}
    try:
        if symbol not in set(load_nifty100_universe()):
            return {"accepted": False, "reason": "Symbol is outside the verified Nifty 100 EQ universe"}
    except (OSError, ValueError):
        return {"accepted": False, "reason": "Verified Nifty 100 universe is unavailable"}
    try:
        stamp = datetime.fromisoformat(str(signal.get("exchange_timestamp")).replace("Z", "+00:00"))
        price = float(signal["entry_price"])
        stop = float(signal["stop_loss"])
        target = float(signal["target_price"])
        quote_age = float(signal["quote_age_seconds"])
        nse_time = stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)
    except (KeyError, TypeError, ValueError):
        return {"accepted": False, "reason": "Entry price, risk levels, timestamp, or quote freshness is invalid"}
    if (not np.isfinite(price) or not np.isfinite(stop) or not np.isfinite(target)
            or not np.isfinite(quote_age) or not (0 <= quote_age <= 3)
            or not stop < price < target):
        return {"accepted": False, "reason": "Price levels are invalid or live quote is stale"}
    if (not is_nse_trading_day(nse_time.date()) or nse_time.time().replace(tzinfo=None) < time(9, 30)
            or nse_time.time().replace(tzinfo=None) >= time(14, 45)):
        return {"accepted": False, "reason": "New entries are outside the intraday entry window"}
    if signal.get("timestamp_basis") != "exchange":
        return {"accepted": False, "reason": "Exchange timestamp is required for live entry"}

    slippage_rate = 5.0 / 10_000
    entry_fill = price * (1 + slippage_rate)
    stop_exit = stop * (1 - slippage_rate)
    target_exit = target * (1 - slippage_rate)
    entry_charge = calculate_intraday_transaction_costs(entry_fill, 0)["total"]
    stop_charge = calculate_intraday_transaction_costs(0, stop_exit)["total"]
    target_charge = calculate_intraday_transaction_costs(0, target_exit)["total"]
    per_share_risk = entry_fill + entry_charge - stop_exit + stop_charge
    per_share_reward = target_exit - target_charge - entry_fill - entry_charge
    net_rr = per_share_reward / per_share_risk if per_share_risk > 0 else 0
    if net_rr < config.minimum_net_reward_risk:
        return {"accepted": False, "reason": "Cost-adjusted reward-to-risk is below the configured minimum"}
    session_date = nse_time.date().isoformat()
    signal_event = signal.get("signal_timestamp")
    if signal_event:
        try:
            signal_stamp = datetime.fromisoformat(str(signal_event).replace("Z", "+00:00"))
            signal_stamp = signal_stamp.replace(tzinfo=IST) if signal_stamp.tzinfo is None else signal_stamp.astimezone(IST)
        except ValueError:
            return {"accepted": False, "reason": "Signal timestamp is invalid"}
    else:
        signal_stamp = nse_time.replace(second=0, microsecond=0)
    if signal_stamp.date() != nse_time.date() or signal_stamp > nse_time:
        return {"accepted": False, "reason": "Signal must be from the current session and cannot be future-dated"}
    signal_time = signal_stamp.isoformat(timespec="seconds")
    database_path = Path(db_path) if db_path else DB_PATH
    db = _connect(database_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT id FROM forward_trades WHERE symbol=? AND signal_date=? AND trading_mode='intraday'",
                           (symbol, signal_time)).fetchone()
        if prior:
            db.rollback()
            return {"accepted": False, "duplicate": True, "reason": "Duplicate intraday signal"}
        same_symbol_today = db.execute(
            "SELECT id FROM forward_trades WHERE symbol=? AND trading_mode='intraday' "
            "AND substr(signal_date,1,10)=? AND status IN ('OPEN','CLOSED') LIMIT 1",
            (symbol, session_date)).fetchone()
        if same_symbol_today:
            db.rollback()
            return {"accepted": False, "reason": "One intraday entry per symbol per session"}
        open_rows = db.execute("SELECT quantity,entry_price,actual_risk,planned_risk FROM forward_trades WHERE trading_mode='intraday' AND status='OPEN'").fetchall()
        deployment_used = sum(int(row["quantity"] or 0) * float(row["entry_price"] or 0) for row in open_rows)
        aggregate_risk_used = sum(float(row["actual_risk"] or row["planned_risk"] or 0) for row in open_rows)
        day_rows = db.execute("SELECT status,net_pnl,signal_date,exit_date FROM forward_trades WHERE trading_mode='intraday'").fetchall()
        entries_today = sum(str(row["signal_date"])[:10] == session_date for row in day_rows)
        daily_loss_used = sum(abs(float(row["net_pnl"] or 0)) for row in day_rows
                              if row["status"] == "CLOSED" and str(row["exit_date"] or "")[:10] == session_date
                              and float(row["net_pnl"] or 0) < 0)
        available_capital = max(0.0, config.starting_capital - deployment_used)
        tier = str(signal.get("risk_tier", "standard")).strip().lower()
        if tier not in {"reduced", "standard", "exceptional"}:
            db.rollback()
            return {"accepted": False, "reason": "Risk tier is invalid"}
        if signal.get("market_risk_mode") == "REDUCED":
            tier = "reduced"
        tier_pct = {"reduced": config.reduced_risk_pct,
                    "standard": config.standard_risk_pct,
                    "exceptional": config.exceptional_risk_pct}[tier]
        size = size_intraday_position(entry_fill, stop, available_capital=available_capital,
                                      deployment_used=deployment_used,
                                      aggregate_risk_used=aggregate_risk_used,
                                      config=config, risk_pct=tier_pct,
                                      estimated_cost_per_share=entry_charge + stop_charge + stop * slippage_rate,
                                      daily_loss_used=daily_loss_used,
                                      open_positions=len(open_rows), entries_today=entries_today)
        if not size["eligible"]:
            db.rollback()
            return {"accepted": False, "reason": size["reason"]}
        quantity = size["quantity"]
        entry_fees = calculate_intraday_transaction_costs(entry_fill * quantity, 0)["total"]
        entry_slippage = max(0.0, (entry_fill - price) * quantity)
        config_json = json.dumps(config.snapshot(), sort_keys=True, separators=(",", ":"))
        feature_json = json.dumps({"strategy_id": strategy_id, "signal_time": signal_time,
                                   "net_reward_risk": net_rr, "entry_source": "kite_connect_websocket",
                                   "signal_id": signal.get("signal_id")}, sort_keys=True, separators=(",", ":"))
        cursor = db.execute("""INSERT INTO forward_trades(
            symbol,signal_date,signal_rank,confidence_pct,reference_close,stop_loss,target_price,
            status,quantity,planned_quantity,entry_fill_status,unfilled_quantity,entry_date,entry_price,
            strategy_version,risk_profile_version,risk_profile_status,risk_tier,risk_budget,
            planned_risk,actual_risk,fees,slippage,risk_config_json,risk_config_sha256,
            feature_snapshot_json,trading_mode
        ) VALUES(?,?,?,?,?,?,?,'OPEN',?,?, 'FULL',0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'intraday')""",
            (symbol, signal_time, 100.0, float(signal.get("confidence_pct", 0)), price, stop, target,
             quantity, quantity, signal_time, entry_fill, f"intraday:{strategy_id}:v2",
             "intraday_risk_v1", "VALIDATED" if is_validated else "EXPERIMENTAL",
             tier, size["risk_budget"], size["planned_risk"],
             size["planned_risk"], entry_fees, entry_slippage, config_json,
             hashlib.sha256(config_json.encode()).hexdigest(), feature_json))
        trade_id = cursor.lastrowid
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    sync_canonical_trade_ledger(db_path=database_path)
    return {"accepted": True, "trade_id": trade_id, "symbol": symbol,
            "quantity": quantity, "entry_price": entry_fill, "stop_loss": stop,
            "target_price": target, "net_reward_risk": net_rr,
            "trading_mode": "intraday", "live_orders_enabled": False}


def process_intraday_live_quote_observation(observation: dict, *, db_path=None,
                                            config: IntradayRiskConfig | None = None,
                                            now=None, force_square_off: bool = False) -> list[dict]:
    """Apply fresh Kite quotes to intraday paper exits; never fills from stale ticks."""
    from datetime import datetime, timezone
    from pathlib import Path
    from nse_calendar import IST, is_nse_trading_day
    from forward_paper import DB_PATH, _connect, sync_canonical_trade_ledger

    config = (config or IntradayRiskConfig()).validate()
    if not isinstance(observation, dict) or observation.get("source") != "kite_connect_websocket":
        return []
    try:
        symbol = str(observation["symbol"]).strip().upper()
        price = float(observation["last_price"])
        stamp = datetime.fromisoformat(str(observation["exchange_timestamp"]).replace("Z", "+00:00"))
        received = datetime.fromisoformat(str(observation["received_at_utc"]).replace("Z", "+00:00"))
        stamp = stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp
        received = received.replace(tzinfo=timezone.utc) if received.tzinfo is None else received
        nse_time = stamp.astimezone(IST)
        local_now = now or datetime.now(IST)
        local_now = local_now.replace(tzinfo=IST) if local_now.tzinfo is None else local_now.astimezone(IST)
        age = (local_now.astimezone(timezone.utc) - received.astimezone(timezone.utc)).total_seconds()
        exchange_delay = (received.astimezone(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (KeyError, TypeError, ValueError):
        return []
    if (not symbol or not np.isfinite(price) or price <= 0 or not np.isfinite(age)
            or age < -1 or age > 3 or exchange_delay < -1 or exchange_delay > 30
            or not is_nse_trading_day(nse_time.date())
            or not time(9, 15) <= nse_time.time().replace(tzinfo=None) <= time(15, 30)):
        return []
    squareoff_hour, squareoff_minute = map(int, config.square_off_time.split(":"))
    must_square = nse_time.time().replace(tzinfo=None) >= time(squareoff_hour, squareoff_minute)
    database_path = Path(db_path) if db_path else DB_PATH
    db = _connect(database_path)
    closed = []
    try:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT * FROM forward_trades WHERE trading_mode='intraday' AND status='OPEN' AND symbol=?",
                          (symbol,)).fetchall()
        for row in rows:
            try:
                entry_session = datetime.fromisoformat(str(row["entry_date"])).astimezone(IST).date()
            except (TypeError, ValueError):
                entry_session = nse_time.date()
            if entry_session != nse_time.date():
                db.execute("""UPDATE forward_trades SET status='CLOSED',exit_date=?,exit_price=NULL,
                    exit_reason='MISSED_SQUARE_OFF_DATA_GAP',net_pnl=NULL,mark_price=NULL,unrealized_pnl=NULL
                    WHERE id=? AND status='OPEN'""", (nse_time.isoformat(timespec="seconds"), row["id"]))
                closed.append({"trade_id": row["id"], "symbol": symbol,
                               "exit_reason": "MISSED_SQUARE_OFF_DATA_GAP",
                               "exit_price": None, "net_pnl": None,
                               "trading_mode": "intraday"})
                continue
            reason, exit_reference = None, None
            if price <= float(row["stop_loss"]):
                reason, exit_reference = "STOP_LOSS", min(price, float(row["stop_loss"]))
            elif row["target_price"] is not None and price >= float(row["target_price"]):
                reason, exit_reference = "TARGET", float(row["target_price"])
            elif must_square or force_square_off:
                reason, exit_reference = "MANDATORY_INTRADAY_SQUARE_OFF", price
            if reason is None:
                quantity = int(row["quantity"])
                estimated_exit_fill = price * (1 - 5.0 / 10_000)
                estimated_exit_fees = calculate_intraday_transaction_costs(
                    0, estimated_exit_fill * quantity)["total"]
                estimated_net = ((estimated_exit_fill - float(row["entry_price"])) * quantity
                                 - float(row["fees"] or 0) - estimated_exit_fees)
                db.execute("UPDATE forward_trades SET mark_price=?,unrealized_pnl=? WHERE id=? AND status='OPEN'",
                           (price, estimated_net, row["id"]))
                continue
            slippage = 0.0 if reason == "TARGET" else exit_reference * 5.0 / 10_000
            exit_fill = exit_reference if reason == "TARGET" else exit_reference * (1 - 5.0 / 10_000)
            quantity = int(row["quantity"])
            exit_fees = calculate_intraday_transaction_costs(0, exit_fill * quantity)["total"]
            total_fees = float(row["fees"] or 0) + exit_fees
            total_slippage = float(row["slippage"] or 0) + slippage * quantity
            net = (exit_fill - float(row["entry_price"])) * quantity - total_fees
            exit_time = (local_now if force_square_off else nse_time).isoformat(timespec="seconds")
            db.execute("""UPDATE forward_trades SET status='CLOSED',exit_date=?,exit_price=?,
                exit_reason=?,fees=?,slippage=?,net_pnl=?,mark_price=?,unrealized_pnl=0,holding_sessions=0
                WHERE id=? AND status='OPEN'""",
                (exit_time, exit_fill, reason, total_fees, total_slippage, net, exit_fill, row["id"]))
            closed.append({"trade_id": row["id"], "symbol": symbol, "exit_reason": reason,
                           "exit_price": exit_fill, "net_pnl": net, "trading_mode": "intraday"})
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    if closed:
        sync_canonical_trade_ledger(db_path=database_path)
    return closed


def square_off_intraday_positions(quotes: list[dict], *, db_path=None,
                                  config: IntradayRiskConfig | None = None, now=None) -> dict:
    """Close intraday positions at/after cutoff using only a fresh same-session quote."""
    from datetime import datetime, timezone
    from pathlib import Path
    from nse_calendar import IST, is_nse_trading_day
    from forward_paper import DB_PATH, _connect

    config = (config or IntradayRiskConfig()).validate()
    current = now or datetime.now(IST)
    current = current.replace(tzinfo=IST) if current.tzinfo is None else current.astimezone(IST)
    cutoff_hour, cutoff_minute = map(int, config.square_off_time.split(":"))
    if not is_nse_trading_day(current.date()) or current.time().replace(tzinfo=None) < time(cutoff_hour, cutoff_minute):
        return {"closed": [], "pending_symbols": [], "status": "BEFORE_SQUARE_OFF"}
    database_path = Path(db_path) if db_path else DB_PATH
    db = _connect(database_path)
    try:
        rows = db.execute("SELECT DISTINCT symbol FROM forward_trades WHERE trading_mode='intraday' AND status='OPEN'").fetchall()
        symbols = {str(row["symbol"]).upper() for row in rows}
    finally:
        db.close()
    quote_by_symbol = {str(row.get("symbol", "")).upper(): row for row in (quotes or [])}
    closed, pending = [], []
    for symbol in sorted(symbols):
        quote = quote_by_symbol.get(symbol)
        if not quote or quote.get("fresh") is not True:
            pending.append(symbol)
            continue
        try:
            received = datetime.fromisoformat(str(quote["received_at_utc"]).replace("Z", "+00:00"))
            if (current.astimezone(timezone.utc) - received.astimezone(timezone.utc)).total_seconds() > 3:
                pending.append(symbol)
                continue
            stamp = datetime.fromisoformat(str(quote["exchange_timestamp"]).replace("Z", "+00:00"))
            stamp_local = stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)
            if stamp_local.date() != current.date():
                pending.append(symbol)
                continue
        except (KeyError, ValueError, TypeError):
            pending.append(symbol)
            continue
        observation = {**quote, "source": "kite_connect_websocket", "symbol": symbol,
                       "last_price": quote.get("last_price"),
                       "received_at_utc": received.isoformat(),
                       "exchange_timestamp": stamp.isoformat(),
                       "timestamp_basis": "exchange"}
        closed.extend(process_intraday_live_quote_observation(
            observation, db_path=database_path, config=config, now=current, force_square_off=True))
    return {"closed": closed, "pending_symbols": pending,
            "status": "SQUARED_OFF" if not pending else "SQUARE_OFF_PENDING_FRESH_QUOTE"}


def expire_intraday_positions_after_session(*, db_path=None, now=None) -> list[dict]:
    """Close past-session or post-close intraday rows with unknown P&L after a data gap."""
    from datetime import datetime
    from pathlib import Path
    from nse_calendar import IST
    from forward_paper import DB_PATH, _connect, sync_canonical_trade_ledger

    current = now or datetime.now(IST)
    current = current.replace(tzinfo=IST) if current.tzinfo is None else current.astimezone(IST)
    database_path = Path(db_path) if db_path else DB_PATH
    db = _connect(database_path)
    expired = []
    try:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT id,symbol,entry_date FROM forward_trades WHERE trading_mode='intraday' AND status='OPEN'").fetchall()
        for row in rows:
            try:
                entry_session = datetime.fromisoformat(str(row["entry_date"])).astimezone(IST).date()
            except (TypeError, ValueError):
                continue
            past_session = entry_session < current.date()
            missed_same_day_cutoff = (entry_session == current.date()
                                      and current.time().replace(tzinfo=None) >= time(15, 30))
            if not past_session and not missed_same_day_cutoff:
                continue
            db.execute("""UPDATE forward_trades SET status='CLOSED',exit_date=?,exit_price=NULL,
                exit_reason='MISSED_SQUARE_OFF_DATA_GAP',net_pnl=NULL,mark_price=NULL,unrealized_pnl=NULL
                WHERE id=? AND status='OPEN'""", (current.isoformat(timespec="seconds"), row["id"]))
            expired.append({"trade_id": row["id"], "symbol": row["symbol"],
                            "exit_reason": "MISSED_SQUARE_OFF_DATA_GAP", "net_pnl": None})
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    if expired:
        sync_canonical_trade_ledger(db_path=database_path)
    return expired


def _period_trades(trades: list[dict], start, end):
    return [trade for trade in trades if start <= pd.Timestamp(trade["entry_time"]) <= end]


def walk_forward_evaluate(candles: Mapping[str, pd.DataFrame], *,
                          minimum_out_of_sample_trades: int = 100,
                          minimum_out_of_sample_stocks: int = 10,
                          minimum_out_of_sample_sessions: int = 120) -> dict:
    """Evaluate each candidate on chronological 60/20/20 splits; fail closed."""
    normalized = {}
    sessions = set()
    for symbol, frame in candles.items():
        clean = validate_intraday_bars(frame, require_complete=True)
        normalized[symbol] = clean
        sessions.update(clean.index.date)
    ordered_sessions = sorted(sessions)
    if len(ordered_sessions) < 5:
        return {"status": "INSUFFICIENT_DATA", "accepted": [], "results": [],
                "reason": f"Need at least 5 complete sessions; found {len(ordered_sessions)}.",
                "sessions": len(ordered_sessions), "stocks": len(normalized)}
    first = max(1, int(len(ordered_sessions) * 0.60))
    second = max(first + 1, int(len(ordered_sessions) * 0.80))
    second = min(second, len(ordered_sessions) - 1)
    boundaries = {
        "development": (ordered_sessions[0], ordered_sessions[first - 1]),
        "validation": (ordered_sessions[first], ordered_sessions[second - 1]),
        "out_of_sample": (ordered_sessions[second], ordered_sessions[-1]),
    }
    result_rows = []
    accepted = []
    required = {"complete_bars": True, "point_in_time_universe": True,
                "historical_adjustment_verified": True, "representative_regimes": True}
    for strategy_id, label in STRATEGIES.items():
        trades = simulate_candidate(strategy_id, normalized)
        periods = {}
        for name, (begin, end) in boundaries.items():
            selected = [t for t in trades if begin <= pd.Timestamp(t["entry_time"]).date() <= end]
            periods[name] = {"start": begin.isoformat(), "end": end.isoformat(),
                             "metrics": summarize_trades(selected)}
        oos = periods["out_of_sample"]["metrics"]
        status = "REJECTED"
        reasons = []
        if len(ordered_sessions) < minimum_out_of_sample_sessions:
            reasons.append("Insufficient out-of-sample sessions")
        if oos["trade_count"] < minimum_out_of_sample_trades:
            reasons.append("Insufficient out-of-sample completed trades")
        if oos["stocks_tested"] < minimum_out_of_sample_stocks:
            reasons.append("Insufficient out-of-sample stock breadth")
        if oos["expectancy"] is None or oos["expectancy"] <= 0:
            reasons.append("Non-positive out-of-sample net expectancy")
        if oos["profit_factor"] is None or oos["profit_factor"] <= 1:
            reasons.append("Out-of-sample profit factor is not above 1")
        if reasons:
            status = "INSUFFICIENT_DATA" if any("Insufficient" in reason for reason in reasons) else "REJECTED"
        row = {"strategy_id": strategy_id, "strategy_name": label, "status": status,
               "reason": "; ".join(reasons) if reasons else "Passed provisional quantitative gates",
               "periods": periods, "qualification_gates": required,
               "max_drawdown": oos["max_drawdown_per_share"],
               "performance_is_evidence": bool(not reasons)}
        result_rows.append(row)
        if not reasons:
            accepted.append(strategy_id)
    result_rows.sort(key=lambda row: (
        row["status"] != "VALIDATED",
        -(row["periods"]["out_of_sample"]["metrics"]["expectancy"] or float("-inf")),
        row["strategy_id"]))
    # Data provenance gates are explicit inputs, not inferred from a profitable replay.
    coverage = {"sessions": len(ordered_sessions), "stocks": len(normalized),
                "complete_bars": False, "point_in_time_universe": False,
                "historical_adjustment_verified": False, "representative_regimes": False,
                "costs_included": True, "coverage_status": "UNVERIFIED"}
    for row in result_rows:
        if row["status"] == "REJECTED":
            row["status"] = "RESEARCH_ONLY"
            row["reason"] = "Coverage/provenance is not verified; " + row["reason"]
        row["performance_is_evidence"] = False
    return {"status": "RESEARCH_ONLY", "accepted": [], "results": result_rows,
            "coverage": coverage,
            "split": {name: {"start": begin.isoformat(), "end": end.isoformat()}
                      for name, (begin, end) in boundaries.items()},
            "cost_assumptions": {"slippage_bps_per_side": 5.0,
                                 "transaction_cost_model": DEFAULT_COST_MODEL,
                                 "fill_timing": "next_bar_open", "same_bar_conflicts": "stop_first"},
            "message": "Candidates remain research-only until data coverage and provenance gates are satisfied."}


def size_intraday_position(entry: float, stop: float, *, available_capital: float,
                           deployment_used: float = 0.0, aggregate_risk_used: float = 0.0,
                           config: IntradayRiskConfig | None = None,
                           risk_pct: float | None = None, estimated_cost_per_share: float = 0.0,
                           daily_loss_used: float = 0.0, open_positions: int = 0,
                           entries_today: int = 0) -> dict:
    """Risk-based long position sizing under independent intraday account limits."""
    config = (config or IntradayRiskConfig()).validate()
    values = (entry, stop, available_capital, deployment_used, aggregate_risk_used,
              estimated_cost_per_share, daily_loss_used)
    if any(not np.isfinite(value) for value in values) or entry <= stop or stop <= 0:
        return {"eligible": False, "quantity": 0, "reason": "Invalid entry, stop, or capital input"}
    if min(available_capital, deployment_used, aggregate_risk_used,
           estimated_cost_per_share, daily_loss_used) < 0:
        return {"eligible": False, "quantity": 0, "reason": "Capital and risk usage cannot be negative"}
    if open_positions < 0 or entries_today < 0:
        return {"eligible": False, "quantity": 0, "reason": "Position and entry counts cannot be negative"}
    pct = min(float(risk_pct if risk_pct is not None else config.max_risk_per_trade_pct),
              config.max_risk_per_trade_pct)
    if pct <= 0:
        return {"eligible": False, "quantity": 0, "reason": "Risk percentage must be positive"}
    if open_positions >= config.max_positions:
        return {"eligible": False, "quantity": 0, "reason": "Maximum concurrent intraday positions reached"}
    if entries_today >= config.max_entries_per_day:
        return {"eligible": False, "quantity": 0, "reason": "Maximum intraday entries for the day reached"}
    aggregate_room = config.starting_capital * config.max_aggregate_risk_pct / 100 - aggregate_risk_used
    daily_loss_room = config.starting_capital * config.daily_loss_limit_pct / 100 - daily_loss_used
    risk_room = min(config.starting_capital * pct / 100, aggregate_room, daily_loss_room)
    deploy_room = min(config.max_deployment - deployment_used,
                      config.max_position_value, available_capital)
    per_share = entry - stop + max(0.0, estimated_cost_per_share)
    quantity = max(0, int(min(risk_room // per_share, deploy_room // entry))) if risk_room > 0 and deploy_room > 0 else 0
    if quantity < 1:
        return {"eligible": False, "quantity": 0, "reason": "Risk or capital limits leave no affordable share"}
    return {"eligible": True, "quantity": quantity, "position_value": round(quantity * entry, 2),
            "planned_risk": round(quantity * per_share, 2), "risk_budget": round(risk_room, 2),
            "reason": None}


def audit_local_intraday_observations(directory) -> dict:
    """Describe local intraday archive coverage without elevating tick bars."""
    from pathlib import Path

    root = Path(directory)
    files = sorted(root.glob("kite_*m_observations_*.jsonl")) if root.exists() else []
    symbols, sessions, intervals, coverage, sources = set(), set(), set(), set(), set()
    bar_count = malformed = aggregation_windows_closed = 0
    for path in files:
        try:
            source = path.open(encoding="utf-8")
        except OSError:
            malformed += 1
            continue
        with source:
            for line in source:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    stamp = pd.Timestamp(row["minute_utc"])
                    symbols.add(str(row["symbol"]).upper())
                    sessions.add(stamp.date().isoformat())
                    intervals.add(int(row["interval_minutes"]))
                    coverage.add(str(row.get("coverage", "unknown")))
                    sources.add(str(row.get("source", "unknown")))
                    bar_count += 1
                    aggregation_windows_closed += int(_truthy(row.get("complete", False)))
                except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                    malformed += 1
    return {
        "file_count": len(files), "bar_count": bar_count,
        "aggregation_windows_closed": aggregation_windows_closed,
        "symbol_count": len(symbols), "symbols_sample": sorted(symbols)[:20],
        "session_count": len(sessions),
        "coverage_start": min(sessions) if sessions else None,
        "coverage_end": max(sessions) if sessions else None,
        "intervals_minutes": sorted(intervals),
        "coverage_labels": sorted(coverage), "sources": sorted(sources),
        "malformed_rows": malformed,
        "eligible_for_backtest": False,
        "limitation": "Tick-observed bars omit trades between received ticks and are not complete historical candles.",
    }


"""Live confirmation layer for the selected daily swing scanner universe."""
from __future__ import annotations

import csv
import json
import threading
import time
from datetime import datetime, time as day_time, timedelta
from pathlib import Path

from breakout_analyzer import BREAKOUT_VOLUME_THRESHOLD, MAX_EXTENSION_PCT, MIN_CLOSE_POSITION
from backend.app.scan_service import load_latest_scan
from nse_calendar import IST, get_latest_expected_nse_session, is_nse_trading_day
from swing_universe import UNIVERSES, get_active_swing_universe_id, load_swing_universe


class LiveSwingScanner:
    """Read validated daily setups and overlay timestamped Kite observations."""

    def __init__(self, project_dir: str | Path):
        self.project_dir = Path(project_dir)
        self._lock = threading.RLock()
        self._rows: list[dict] = []
        self._freshness: dict = {}
        self._loaded_at: float | None = None
        self._metadata_path: Path | None = None

    def _load_setups(self, force=False):
        with self._lock:
            if not force and self._loaded_at is not None and time.monotonic() - self._loaded_at < 30:
                return list(self._rows), dict(self._freshness)
            expected = get_latest_expected_nse_session()
            freshness = load_latest_scan(self.project_dir, expected)
            rows: list[dict] = []
            metadata_files = sorted((self.project_dir / "data" / "screening_results").glob("scan_metadata_*.json"))
            metadata_path = metadata_files[-1] if metadata_files else None
            if freshness.get("status") == "FRESH" and metadata_path:
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    results_name = metadata.get("results_file", "")
                    if Path(results_name).name == results_name:
                        with (metadata_path.parent / results_name).open(newline="", encoding="utf-8") as source:
                            all_rows = list(csv.DictReader(source))
                        for row in all_rows:
                            status = str(row.get("candidate_status", ""))
                            core_pass = all(_truth(row.get(key)) for key in (
                                "trend_template_pass", "relative_strength_pass", "vcp_sequence_pass"))
                            if core_pass and status in {"SETUP_WATCH", "BREAKOUT_CONFIRMED"}:
                                rows.append(row)
                except (OSError, ValueError, csv.Error, json.JSONDecodeError):
                    freshness = {**freshness, "status": "INVALID_SCAN_RESULTS",
                                 "message": "The latest validated daily setup file cannot be read."}
                    rows = []
            rows.sort(key=lambda row: (
                0 if row.get("candidate_status") == "BREAKOUT_CONFIRMED" else 1,
                -(_number(row.get("setup_quality_score")) or 0),
                -(_number(row.get("relative_strength")) or 0),
                row.get("symbol", ""),
            ))
            self._rows = rows[:10]
            self._freshness = freshness
            self._metadata_path = metadata_path
            self._loaded_at = time.monotonic()
            return list(self._rows), dict(self._freshness)

    def evaluate(self, stream, force_scan_reload=False, now=None):
        rows, freshness = self._load_setups(force=force_scan_reload)
        universe_id = get_active_swing_universe_id()
        universe_label = UNIVERSES[universe_id]["label"]
        try:
            universe_count = len(load_swing_universe(universe_id))
        except (OSError, ValueError):
            universe_count = 0
        quotes = {row["symbol"]: row for row in stream.latest_quotes()}
        now = now or datetime.now(IST)
        market_open = is_nse_trading_day(now.date()) and day_time(9, 15) <= now.time().replace(tzinfo=None) <= day_time(15, 30)
        output = []
        for source in rows:
            row = dict(source)
            symbol = str(row.get("symbol", "")).upper()
            quote = quotes.get(symbol)
            age = quote.get("age_seconds") if quote else None
            valid_quote = bool(quote and quote.get("fresh") and age is not None and age <= 30)
            pivot = _number(row.get("pivot_price")) or _number(row.get("breakout_level"))
            trigger_price = _number(row.get("breakout_level"))
            stop = _number(row.get("stop_loss"))
            target = _number(row.get("target_price"))
            price = _number(quote.get("last_price")) if valid_quote else None
            previous_close = _number((quote.get("ohlc") or {}).get("close")) if valid_quote else None
            volume = _number(quote.get("volume")) if valid_quote else None
            feature = _json_object(row.get("feature_snapshot_json"))
            research = feature.get("research_features") or {}
            breakout = research.get("breakout_features") or {}
            average_volume = _number(breakout.get("average_daily_volume_20d"))
            volume_ratio = volume / average_volume if volume is not None and average_volume and average_volume > 0 else None
            session_fraction = None
            time_adjusted_volume_ratio = None
            try:
                volume_stamp = datetime.fromisoformat(
                    str(quote.get("exchange_timestamp", "")).replace("Z", "+00:00")
                ) if quote else None
                if volume_stamp is not None:
                    volume_stamp = (volume_stamp.replace(tzinfo=IST) if volume_stamp.tzinfo is None
                                    else volume_stamp.astimezone(IST))
                    session_start = volume_stamp.replace(hour=9, minute=15, second=0, microsecond=0)
                    elapsed_minutes = (volume_stamp - session_start).total_seconds() / 60
                    if 0 <= elapsed_minutes <= 375:
                        # The live feed has no historical same-time volume curve. Estimate
                        # expected cumulative volume by linearly scaling the 20-day daily
                        # average across the 375-minute NSE cash session, rather than
                        # demanding 1.5x a full day's volume during an early breakout.
                        session_fraction = max(1 / 375, elapsed_minutes / 375)
                        if volume_ratio is not None:
                            time_adjusted_volume_ratio = volume_ratio / session_fraction
            except (TypeError, ValueError):
                pass
            try:
                completed_bars = stream.intraday_bars(1, include_forming=False, symbol=symbol)
            except TypeError:
                # Keep compatibility with lightweight stream adapters that only
                # expose the latest completed bar.
                latest_bars = stream.latest_completed_bars(1)
                completed_bars = [item for item in latest_bars if item.get("symbol") == symbol]
            completed_bars = sorted(
                (item for item in completed_bars if item.get("complete") is True),
                key=lambda item: item.get("minute_utc", ""),
            )
            bar = completed_bars[-1] if completed_bars else None
            previous_bar = completed_bars[-2] if len(completed_bars) >= 2 else None
            bar_age = None
            close_position = None
            bar_close = None
            previous_bar_close = None
            bar_complete = bool(bar and bar.get("complete"))
            close_at_trigger = False
            crossed_trigger = False
            bar_fresh_for_entry = False
            strong_close = False
            candle_confirmed = False
            if bar:
                try:
                    bar_start = datetime.fromisoformat(bar["minute_utc"]).astimezone(IST)
                    bar_age = max(0.0, (now - bar_start).total_seconds())
                    candle_range = float(bar["high"]) - float(bar["low"])
                    bar_close = float(bar["close"])
                    previous_bar_close = float(previous_bar["close"]) if previous_bar else None
                    close_position = ((float(bar["close"]) - float(bar["low"])) / candle_range) if candle_range > 0 else None
                    close_at_trigger = bool(trigger_price is not None and bar_close >= trigger_price)
                    previous_bar_start = (datetime.fromisoformat(previous_bar["minute_utc"]).astimezone(IST)
                                          if previous_bar else None)
                    previous_bar_adjacent = bool(previous_bar_start is not None
                                                 and previous_bar_start.date() == bar_start.date()
                                                 and previous_bar_start + timedelta(minutes=1) == bar_start)
                    crossed_trigger = bool(trigger_price is not None and previous_bar_adjacent
                                           and previous_bar_close is not None
                                           and previous_bar_close < trigger_price <= bar_close)
                    quote_stamp = datetime.fromisoformat(
                        str(quote.get("exchange_timestamp", "")).replace("Z", "+00:00")
                    ) if quote else None
                    if quote_stamp is not None:
                        quote_stamp = quote_stamp.replace(tzinfo=IST) if quote_stamp.tzinfo is None else quote_stamp.astimezone(IST)
                        seconds_after_close = (quote_stamp - (bar_start + timedelta(minutes=1))).total_seconds()
                        bar_fresh_for_entry = 0 <= seconds_after_close <= 60
                    strong_close = bool(close_position is not None and close_position >= MIN_CLOSE_POSITION)
                    candle_confirmed = bool(bar_complete and crossed_trigger and bar_fresh_for_entry
                                             and close_at_trigger and strong_close)
                except (KeyError, TypeError, ValueError):
                    candle_confirmed = False
            extension = ((price / pivot) - 1) * 100 if price is not None and pivot and pivot > 0 else None
            if freshness.get("status") != "FRESH":
                state = "LIVE_DATA_UNAVAILABLE"
            elif not market_open:
                state = "MARKET_CLOSED"
            elif not valid_quote:
                state = "LIVE_DATA_UNAVAILABLE"
            elif pivot is None or trigger_price is None or stop is None or target is None:
                state = "LIVE_DATA_UNAVAILABLE"
            elif price <= stop:
                state = "ENTRY_NO_LONGER_VALID"
            elif price < trigger_price:
                state = "WAITING_FOR_BREAKOUT"
            elif extension is not None and extension > MAX_EXTENSION_PCT:
                state = "ENTRY_NO_LONGER_VALID"
            elif not candle_confirmed:
                state = ("ENTRY_NO_LONGER_VALID" if close_at_trigger
                         and (not crossed_trigger or not bar_fresh_for_entry)
                         else "WAITING_FOR_CANDLE_CONFIRMATION")
            elif (time_adjusted_volume_ratio is None
                  or time_adjusted_volume_ratio < BREAKOUT_VOLUME_THRESHOLD):
                state = ("WAITING_FOR_VOLUME_CONFIRMATION" if bar_fresh_for_entry
                         else "ENTRY_NO_LONGER_VALID")
            elif price >= target:
                state = "ENTRY_NO_LONGER_VALID"
            else:
                state = "BREAKOUT_CONFIRMED"
            row.update({
                "live_price": price,
                "previous_close": previous_close,
                "change_pct": ((price / previous_close) - 1) * 100 if price and previous_close else None,
                "live_volume": volume,
                "average_daily_volume_20d": average_volume,
                "live_volume_ratio_vs_20d_daily_avg": volume_ratio,
                "session_volume_expectation_fraction": session_fraction,
                "live_volume_ratio_vs_expected_by_now": time_adjusted_volume_ratio,
                "pivot_price": pivot,
                "breakout_level": trigger_price,
                "stop_loss": stop,
                "target_price": target,
                "price_extension_pct": extension,
                "completed_1m_close": bar_close,
                "completed_1m_age_seconds": bar_age,
                "completed_1m_complete": bar_complete,
                "completed_1m_close_at_or_above_trigger": close_at_trigger,
                "completed_1m_crossed_trigger": crossed_trigger,
                "completed_1m_fresh_for_entry": bar_fresh_for_entry,
                "completed_1m_previous_close": previous_bar_close,
                "completed_1m_close_position": close_position,
                "completed_1m_close_strength_pass": strong_close,
                "completed_1m_timestamp": bar.get("minute_utc") if bar else None,
                "quote_age_seconds": age,
                "last_update": (quote.get("exchange_timestamp") or quote.get("received_at_utc")) if valid_quote else None,
                "live_status": state,
                "price_state": "LIVE" if valid_quote and market_open else "STALE_OR_UNAVAILABLE",
                "live_orders_enabled": False,
            })
            output.append(row)
        instrument_health = stream.instrument_health()
        stream_status = stream.status()
        if not market_open:
            live_status = "MARKET_CLOSED"
        elif freshness.get("status") != "FRESH":
            live_status = freshness.get("status") or "DATA_UNAVAILABLE"
        elif stream_status.get("state") != "LIVE" or instrument_health.get("stale_instruments", 0):
            live_status = "LIVE_DATA_DEGRADED"
        else:
            live_status = "LIVE"
        return {
            "status": live_status,
            "market_open": market_open,
            "expected_daily_session": freshness.get("expected_session"),
            "historical_scan_status": freshness.get("status"),
            "historical_scan_message": freshness.get("message"),
            "universe_id": universe_id,
            "universe_label": universe_label,
            "universe_count": universe_count,
            "daily_scan_created_at": self._scan_created_at(),
            "last_historical_sync_at": self._last_historical_sync_at(),
            "stream": {**stream_status, **instrument_health},
            "setup_count": len(output),
            "setups": output,
            "live_orders_enabled": False,
        }

    def _scan_created_at(self):
        with self._lock:
            path = self._metadata_path
        if path is None:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("created_at")
        except (OSError, ValueError):
            return None

    def _last_historical_sync_at(self):
        paths = sorted((self.project_dir / "data" / "kite_market_data" / "history").glob("NSE_*_day_*.manifest.json"))
        if not paths:
            return None
        try:
            return json.loads(paths[-1].read_text(encoding="utf-8")).get("retrieved_at_utc")
        except (OSError, ValueError):
            return None

    def setup_for_symbol(self, symbol: str):
        rows, freshness = self._load_setups()
        if freshness.get("status") != "FRESH":
            return None
        key = str(symbol).strip().upper()
        return next((dict(row) for row in rows if str(row.get("symbol", "")).upper() == key), None)


def _truth(value):
    return str(value).strip().lower() in {"1", "true", "yes"}


def _number(value):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _json_object(value):
    try:
        result = json.loads(value or "{}")
        return result if isinstance(result, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}

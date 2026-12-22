"""Read-only Kite WebSocket lifecycle, tick validation, and local audit trail."""
from __future__ import annotations

from datetime import datetime, timezone
from collections import OrderedDict
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo
import threading
import time
from typing import Callable

from kite_market_data import KiteMarketDataError, get_websocket_credentials

MAX_SUBSCRIPTIONS = 3000
STALE_AFTER_SECONDS = 30
MAX_INTRADAY_HISTORY_SYMBOLS = 200
MAX_INTRADAY_HISTORY_BARS_PER_SYMBOL = 500
BAR_INTERVALS_MINUTES = (1, 5, 15)
NSE_TIMEZONE = ZoneInfo("Asia/Kolkata")


class KiteLiveStreamService:
    """Own one full-mode read-only stream. No order callbacks are registered."""

    def __init__(self, ticker_factory: Callable | None = None, data_dir: Path | None = None,
                 clock: Callable[[], float] = time.time):
        self._ticker_factory = ticker_factory
        self._data_dir = Path(data_dir or Path(__file__).resolve().parent / "data" / "kite_market_data" / "ticks")
        self._clock = clock
        self._lock = threading.RLock()
        self._ticker = None
        self._tokens: set[int] = set()
        self._symbols: dict[int, str] = {}
        self._connected = False
        self._connecting = False
        self._connected_at: float | None = None
        self._last_tick_at: float | None = None
        self._last_exchange_timestamp: dict[int, datetime] = {}
        self._latest_quotes: dict[str, dict] = {}
        self._minute_bars: dict[int, dict] = {}
        self._bars: dict[tuple[int, int], dict] = {}
        self._completed_bars: dict[int, list[dict]] = {minutes: [] for minutes in BAR_INTERVALS_MINUTES}
        self._completed_bars_by_symbol: OrderedDict[tuple[int, str], list[dict]] = OrderedDict()
        self._latest_completed_bars: dict[int, dict[str, dict]] = {minutes: {} for minutes in BAR_INTERVALS_MINUTES}
        self._last_cumulative_volume: dict[int, int] = {}
        self._last_tick_signature: dict[int, tuple] = {}
        self._instrument_last_tick_at: dict[int, float] = {}
        self._last_error: str | None = None
        self._accepted_ticks = 0
        self._reconnect_count = 0
        self._tick_listeners: list[Callable[[dict], None]] = []

    def add_tick_listener(self, listener: Callable[[dict], None]):
        """Register a local observer called after each accepted quote tick."""
        with self._lock:
            if listener not in self._tick_listeners:
                self._tick_listeners.append(listener)

    def add_subscriptions(self, instruments: dict[str, int]):
        """Add symbols to the current full-mode stream without restarting it."""
        normalized = {str(symbol).strip().upper(): int(token) for symbol, token in instruments.items()}
        with self._lock:
            if self._ticker is None:
                raise RuntimeError("Kite stream is not started")
            additions = {symbol: token for symbol, token in normalized.items()
                         if symbol not in self._symbols.values()}
            known_tokens = set(self._symbols)
            if (any(token <= 0 or token in known_tokens for token in additions.values())
                    or len(set(additions.values())) != len(additions)):
                raise ValueError("Instrument tokens must be unique positive integers")
            if len(self._tokens) + len(additions) > MAX_SUBSCRIPTIONS:
                raise ValueError(f"A single Kite WebSocket connection supports at most {MAX_SUBSCRIPTIONS} instruments")
            self._symbols.update({token: symbol for symbol, token in additions.items()})
            self._tokens.update(additions.values())
            ticker = self._ticker
            connected = self._connected
        if additions and connected:
            tokens = sorted(additions.values())
            ticker.subscribe(tokens)
            ticker.set_mode(getattr(ticker, "MODE_FULL", "full"), tokens)
        return self.status()

    def start(self, instruments: dict[str, int]):
        normalized = {str(symbol).strip().upper(): int(token) for symbol, token in instruments.items()}
        if not normalized:
            raise ValueError("At least one NSE EQ instrument is required")
        if len(normalized) > MAX_SUBSCRIPTIONS:
            raise ValueError(f"A single Kite WebSocket connection supports at most {MAX_SUBSCRIPTIONS} instruments")
        if len(set(normalized.values())) != len(normalized) or any(token <= 0 for token in normalized.values()):
            raise ValueError("Instrument tokens must be unique positive integers")
        api_key, access_token = get_websocket_credentials()
        with self._lock:
            if self._ticker is not None:
                self._stop_locked()
            try:
                factory = self._ticker_factory
                if factory is None:
                    from kiteconnect import KiteTicker
                    factory = KiteTicker
                ticker = factory(api_key, access_token, reconnect=True, reconnect_max_tries=50,
                                 reconnect_max_delay=60)
            except ImportError as error:
                raise KiteMarketDataError("DEPENDENCY_MISSING", "Install the configured Kite Connect Python client to use streaming.") from error
            self._tokens = set(normalized.values())
            self._symbols = {token: symbol for symbol, token in normalized.items()}
            self._connected = False
            self._connecting = True
            self._connected_at = None
            self._last_tick_at = None
            self._last_exchange_timestamp.clear()
            self._latest_quotes.clear()
            self._minute_bars.clear()
            self._bars.clear()
            self._completed_bars = {minutes: [] for minutes in BAR_INTERVALS_MINUTES}
            self._completed_bars_by_symbol.clear()
            self._latest_completed_bars = {minutes: {} for minutes in BAR_INTERVALS_MINUTES}
            self._last_cumulative_volume.clear()
            self._last_tick_signature.clear()
            self._instrument_last_tick_at.clear()
            self._last_error = None
            self._accepted_ticks = 0
            self._reconnect_count = 0
            self._ticker = ticker
            self._restore_current_session_ticks()
            ticker.on_connect = self._on_connect
            ticker.on_ticks = self._on_ticks
            ticker.on_close = self._on_close
            ticker.on_error = self._on_error
            ticker.on_reconnect = self._on_reconnect
            ticker.on_noreconnect = self._on_noreconnect
            try:
                ticker.connect(threaded=True)
            except Exception as error:
                self._connecting = False
                self._ticker = None
                self._last_error = "Kite WebSocket could not start. Check local network and Kite session."
                raise KiteMarketDataError("STREAM_UNAVAILABLE", self._last_error) from error
        return self.status()

    def _on_connect(self, ticker, _response):
        with self._lock:
            tokens = sorted(self._tokens)
            self._connecting = False
            self._connected = True
            self._connected_at = self._clock()
            self._last_error = None
        ticker.subscribe(tokens)
        ticker.set_mode(getattr(ticker, "MODE_FULL", "full"), tokens)

    @staticmethod
    def _timestamp(value):
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        if isinstance(value, datetime):
            stamp = value
            # Kite Connect's Python SDK parses epoch timestamps into naive
            # host-local datetimes. Treat those as NSE local time explicitly.
            return (stamp.replace(tzinfo=NSE_TIMEZONE).astimezone(timezone.utc)
                    if stamp.tzinfo is None else stamp.astimezone(timezone.utc))
        return None

    def _on_ticks(self, _ticker, ticks):
        now = self._clock()
        accepted = []
        with self._lock:
            for tick in ticks if isinstance(ticks, list) else []:
                if not isinstance(tick, dict):
                    continue
                try:
                    token = int(tick.get("instrument_token"))
                    price = float(tick.get("last_price"))
                except (TypeError, ValueError):
                    continue
                if token not in self._tokens or not math.isfinite(price) or price <= 0:
                    continue
                exchange_stamp = self._timestamp(
                    tick.get("exchange_timestamp") or tick.get("timestamp") or tick.get("last_trade_time")
                )
                cumulative_volume = tick.get("volume_traded", tick.get("volume"))
                if exchange_stamp is not None:
                    if (exchange_stamp.timestamp() - now > 5) or exchange_stamp < self._last_exchange_timestamp.get(token, datetime.min.replace(tzinfo=timezone.utc)):
                        continue
                    signature = (exchange_stamp.isoformat(), price, cumulative_volume)
                    if self._last_tick_signature.get(token) == signature:
                        continue
                    self._last_exchange_timestamp[token] = exchange_stamp
                    self._last_tick_signature[token] = signature
                # Fall back to receipt time if a provider packet omits timestamps.
                # Use local receipt time for observed bars and paper-window
                # checks, while keeping exchange_timestamp explicitly null.
                stamp = exchange_stamp or datetime.fromtimestamp(now, timezone.utc)
                observed = {
                    "symbol": self._symbols[token], "instrument_token": token,
                    "last_price": price, "exchange_timestamp": exchange_stamp.isoformat() if exchange_stamp else None,
                    "received_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "timestamp_basis": "exchange" if exchange_stamp else "received",
                    "source": "kite_connect_websocket", "mode": "full",
                }
                try:
                    for field, aliases in (
                        ("volume", ("volume_traded", "volume")),
                        ("average_price", ("average_traded_price", "average_price")),
                        ("last_quantity", ("last_traded_quantity", "last_quantity")),
                    ):
                        value = next((tick[name] for name in aliases if tick.get(name) is not None), None)
                        if value is not None and math.isfinite(float(value)):
                            observed[field] = int(value) if field != "average_price" else float(value)
                except (TypeError, ValueError):
                    pass
                ohlc = tick.get("ohlc")
                if isinstance(ohlc, dict):
                    clean_ohlc = {}
                    for field in ("open", "high", "low", "close"):
                        try:
                            value = float(ohlc.get(field))
                            if math.isfinite(value) and value > 0:
                                clean_ohlc[field] = value
                        except (TypeError, ValueError):
                            continue
                    if clean_ohlc:
                        observed["ohlc"] = clean_ohlc
                depth = tick.get("depth")
                if isinstance(depth, dict):
                    for source_key, target_key in (("buy", "best_bid"), ("sell", "best_ask")):
                        levels = depth.get(source_key)
                        if isinstance(levels, list) and levels and isinstance(levels[0], dict):
                            try:
                                level_price = float(levels[0].get("price"))
                                if math.isfinite(level_price) and level_price > 0:
                                    observed[target_key] = level_price
                            except (TypeError, ValueError):
                                continue
                cumulative_volume = observed.get("volume")
                if cumulative_volume is not None:
                    previous_volume = self._last_cumulative_volume.get(token)
                    if previous_volume is not None and cumulative_volume >= previous_volume:
                        observed["volume_delta"] = cumulative_volume - previous_volume
                    elif previous_volume is not None:
                        # A session counter reset is not a negative trade volume.
                        observed["volume_delta"] = None
                    self._last_cumulative_volume[token] = cumulative_volume
                accepted.append(observed)
                self._latest_quotes[self._symbols[token]] = observed
                self._instrument_last_tick_at[token] = now
                self._aggregate_intraday_bars(token, observed, stamp)
            if accepted:
                self._last_tick_at = now
                self._accepted_ticks += len(accepted)
        if accepted:
            self._persist(accepted)
            with self._lock:
                listeners = tuple(self._tick_listeners)
            for row in accepted:
                for listener in listeners:
                    try:
                        listener(dict(row))
                    except Exception:
                        # A paper monitor failure must not interrupt quote ingestion.
                        continue

    @staticmethod
    def _bar_start(stamp: datetime, interval_minutes: int) -> datetime:
        minute = (stamp.minute // interval_minutes) * interval_minutes
        return stamp.replace(minute=minute, second=0, microsecond=0)

    def _aggregate_intraday_bars(self, token: int, tick: dict, stamp: datetime, persist=True):
        price = tick["last_price"]
        for interval in BAR_INTERVALS_MINUTES:
            start = self._bar_start(stamp, interval)
            key = (interval, token)
            current = self._bars.get(key)
            if current is not None and current["minute_utc"] != start.isoformat():
                self._finalize_bar(key, current, persist=persist)
                current = None
            if current is None:
                current = {
                    "symbol": tick["symbol"], "instrument_token": token,
                    "interval_minutes": interval, "minute_utc": start.isoformat(),
                    "open": price, "high": price, "low": price, "close": price,
                    "average_price": tick.get("average_price"),
                    "volume": 0, "volume_known": tick.get("volume_delta") is not None,
                    "tick_count": 1, "first_tick_utc": stamp.isoformat(),
                    "last_tick_utc": stamp.isoformat(),
                    "source": "kite_connect_websocket", "coverage": "ticks_observed_only",
                    "complete": False,
                }
                self._bars[key] = current
            else:
                current["high"] = max(current["high"], price)
                current["low"] = min(current["low"], price)
                current["close"] = price
                if tick.get("average_price") is not None:
                    current["average_price"] = tick["average_price"]
                current["tick_count"] += 1
                current["last_tick_utc"] = stamp.isoformat()
                current["volume_known"] = current["volume_known"] and tick.get("volume_delta") is not None
            delta = tick.get("volume_delta")
            if delta is not None:
                current["volume"] += int(delta)
            if interval == 1:
                self._minute_bars[token] = current

    def _finalize_bar(self, key, current, complete=True, persist=True):
        interval, _token = key
        row = dict(current, complete=bool(complete))
        self._completed_bars[interval].append(row)
        self._completed_bars[interval] = self._completed_bars[interval][-500:]
        history_key = (interval, str(row["symbol"]).upper())
        symbol_rows = self._completed_bars_by_symbol.setdefault(history_key, [])
        symbol_rows.append(row)
        self._completed_bars_by_symbol.move_to_end(history_key)
        if len(symbol_rows) > MAX_INTRADAY_HISTORY_BARS_PER_SYMBOL:
            del symbol_rows[:-MAX_INTRADAY_HISTORY_BARS_PER_SYMBOL]
        while len(self._completed_bars_by_symbol) > MAX_INTRADAY_HISTORY_SYMBOLS * len(BAR_INTERVALS_MINUTES):
            self._completed_bars_by_symbol.popitem(last=False)
        if complete:
            self._latest_completed_bars[interval][row["symbol"]] = row
        if persist:
            self._persist_intraday_bars([row])
        self._bars.pop(key, None)
        if interval == 1:
            self._minute_bars.pop(key[1], None)

    def _persist_intraday_bars(self, rows):
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            for row in rows:
                bar_date = datetime.fromisoformat(row["minute_utc"]).date().isoformat()
                interval = int(row.get("interval_minutes") or 1)
                path = self._data_dir / f"kite_{interval}m_observations_{bar_date}.jsonl"
                with path.open("a", encoding="utf-8") as target:
                    target.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        except OSError:
            with self._lock:
                self._last_error = "Live ticks are flowing, but intraday candles could not be saved."

    def _restore_current_session_ticks(self):
        """Rebuild today's observed bars from the append-only tick journal after restart."""
        path = self._data_dir / f"kite_ticks_{datetime.now(timezone.utc).date().isoformat()}.jsonl"
        if not path.is_file():
            return
        try:
            with path.open(encoding="utf-8") as source:
                rows = [json.loads(line) for line in source if line.strip()]
            rows.sort(key=lambda row: row.get("exchange_timestamp") or row.get("received_at_utc") or "")
            for row in rows:
                token = int(row.get("instrument_token", 0))
                if token not in self._tokens:
                    continue
                stamp = self._timestamp(row.get("exchange_timestamp") or row.get("received_at_utc"))
                price = float(row.get("last_price", 0))
                if stamp is None or price <= 0:
                    continue
                previous = self._last_cumulative_volume.get(token)
                cumulative = row.get("volume")
                if cumulative is not None:
                    cumulative = int(cumulative)
                    row["volume_delta"] = max(0, cumulative - previous) if previous is not None and cumulative >= previous else None
                    self._last_cumulative_volume[token] = cumulative
                signature = (stamp.isoformat(), price, cumulative)
                if self._last_tick_signature.get(token) == signature:
                    continue
                self._last_tick_signature[token] = signature
                self._last_exchange_timestamp[token] = stamp
                self._latest_quotes[self._symbols[token]] = row
                self._aggregate_intraday_bars(token, row, stamp, persist=False)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self._last_error = "Could not restore all current-session tick observations after restart."

    def latest_quotes(self):
        now = self._clock()
        with self._lock:
            result = []
            for quote in self._latest_quotes.values():
                row = dict(quote)
                received = datetime.fromisoformat(row["received_at_utc"]).timestamp()
                row["age_seconds"] = round(max(0.0, now - received), 1)
                row["fresh"] = row["age_seconds"] <= STALE_AFTER_SECONDS
                result.append(row)
            return sorted(result, key=lambda item: item["symbol"])

    def current_minute_bars(self):
        with self._lock:
            return [dict(row) for row in sorted(self._minute_bars.values(), key=lambda item: item["symbol"])]

    def intraday_bars(self, interval_minutes: int, include_forming: bool = True,
                      symbol: str | None = None):
        if interval_minutes not in BAR_INTERVALS_MINUTES:
            raise ValueError("Intraday interval must be 1, 5, or 15 minutes")
        with self._lock:
            if symbol is None:
                source_rows = self._completed_bars[interval_minutes]
            else:
                source_rows = self._completed_bars_by_symbol.get(
                    (interval_minutes, str(symbol).strip().upper()), [])
            rows = [dict(row) for row in source_rows]
            if include_forming:
                rows.extend(dict(row) for (interval, _token), row in self._bars.items() if interval == interval_minutes)
            return sorted(rows, key=lambda row: (row["minute_utc"], row["symbol"]))

    def latest_completed_bars(self, interval_minutes: int):
        if interval_minutes not in BAR_INTERVALS_MINUTES:
            raise ValueError("Intraday interval must be 1, 5, or 15 minutes")
        with self._lock:
            return [dict(row) for row in self._latest_completed_bars[interval_minutes].values()]

    def instrument_health(self):
        now = self._clock()
        with self._lock:
            ages = {symbol: round(max(0.0, now - self._instrument_last_tick_at[token]), 1)
                    if token in self._instrument_last_tick_at else None
                    for token, symbol in self._symbols.items()}
            return {
                "receiving_instruments": sum(age is not None and age <= STALE_AFTER_SECONDS for age in ages.values()),
                "stale_instruments": sum(age is None or age > STALE_AFTER_SECONDS for age in ages.values()),
                "instrument_tick_ages_seconds": ages,
            }

    def _persist(self, rows):
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            path = self._data_dir / f"kite_ticks_{datetime.now(timezone.utc).date().isoformat()}.jsonl"
            with path.open("a", encoding="utf-8") as target:
                for row in rows:
                    target.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        except OSError:
            with self._lock:
                self._last_error = "Live quotes are flowing, but local quote observations could not be saved."

    def _on_close(self, _ticker, code, _reason):
        with self._lock:
            self._connected = False
            self._connecting = False
            if code:
                self._last_error = "Kite WebSocket connection closed; reconnect may be in progress."

    def _on_error(self, _ticker, _code, _reason):
        with self._lock:
            self._last_error = "Kite WebSocket reported a connection error."

    def _on_reconnect(self, _ticker, attempts):
        with self._lock:
            self._reconnect_count = max(self._reconnect_count, int(attempts or 0))
            self._connected = False
            self._connecting = True

    def _on_noreconnect(self, _ticker):
        with self._lock:
            self._connected = False
            self._connecting = False
            self._last_error = "Kite WebSocket reconnect attempts were exhausted. Reconnect Kite and start the stream again."

    def _stop_locked(self):
        ticker, self._ticker = self._ticker, None
        self._connected = False
        self._connecting = False
        self._connected_at = None
        if ticker is not None:
            try:
                ticker.close()
            except Exception:
                self._last_error = "Kite WebSocket could not be closed cleanly."

    def stop(self):
        with self._lock:
            self._stop_locked()
            bars = [(key, dict(row)) for key, row in self._bars.items()]
            self._minute_bars.clear()
            self._bars.clear()
            self._tokens.clear()
            self._symbols.clear()
        for key, row in bars:
            self._finalize_bar(key, row, complete=False)
        return self.status()

    def status(self):
        with self._lock:
            activity_at = self._last_tick_at if self._last_tick_at is not None else self._connected_at
            age = None if activity_at is None else max(0.0, self._clock() - activity_at)
            state = "DISCONNECTED"
            if self._connecting:
                state = "CONNECTING"
            elif self._connected:
                state = "STALE" if age is not None and age > STALE_AFTER_SECONDS else "LIVE"
            return {
                "state": state, "connected": self._connected, "subscribed_symbols": len(self._tokens),
                "stream_started": self._ticker is not None,
                "symbols": sorted(self._symbols.values()), "last_tick_age_seconds": round(age, 1) if age is not None else None,
                "accepted_tick_count": self._accepted_ticks, "reconnect_count": self._reconnect_count,
                "last_error": self._last_error, "source": "kite_connect_websocket",
                "mode": "full", "live_orders_enabled": False,
                **self.instrument_health(),
            }


kite_live_stream = KiteLiveStreamService()

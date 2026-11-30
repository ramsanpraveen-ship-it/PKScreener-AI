"""Read-only Kite WebSocket lifecycle, tick validation, and local audit trail."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import time
from typing import Callable

from kite_market_data import KiteMarketDataError, get_websocket_credentials

MAX_SUBSCRIPTIONS = 3000
STALE_AFTER_SECONDS = 30


class KiteLiveStreamService:
    """Own one quote-mode stream. No order callbacks or order methods are registered."""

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
        self._last_error: str | None = None
        self._accepted_ticks = 0
        self._reconnect_count = 0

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
            self._last_error = None
            self._accepted_ticks = 0
            self._reconnect_count = 0
            self._ticker = ticker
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
        ticker.set_mode(ticker.MODE_QUOTE, tokens)

    @staticmethod
    def _timestamp(value):
        if isinstance(value, datetime):
            stamp = value
            return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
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
                stamp = self._timestamp(tick.get("timestamp") or tick.get("last_trade_time"))
                if stamp is not None:
                    if (stamp.timestamp() - now > 5) or stamp < self._last_exchange_timestamp.get(token, datetime.min.replace(tzinfo=timezone.utc)):
                        continue
                    self._last_exchange_timestamp[token] = stamp
                observed = {
                    "symbol": self._symbols[token], "instrument_token": token,
                    "last_price": price, "exchange_timestamp": stamp.isoformat() if stamp else None,
                    "received_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "source": "kite_connect_websocket", "mode": "quote",
                }
                try:
                    for field in ("volume", "average_price", "last_quantity"):
                        value = tick.get(field)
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
                accepted.append(observed)
                self._latest_quotes[self._symbols[token]] = observed
                if stamp is not None:
                    self._aggregate_minute_bar(token, observed, stamp)
            if accepted:
                self._last_tick_at = now
                self._accepted_ticks += len(accepted)
        if accepted:
            self._persist(accepted)

    def _aggregate_minute_bar(self, token: int, tick: dict, stamp: datetime):
        minute = stamp.replace(second=0, microsecond=0)
        current = self._minute_bars.get(token)
        price = tick["last_price"]
        if current is not None and current["minute_utc"] != minute.isoformat():
            self._persist_minute_bars([current])
            current = None
        if current is None:
            current = {
                "symbol": tick["symbol"], "instrument_token": token,
                "minute_utc": minute.isoformat(), "open": price, "high": price,
                "low": price, "close": price, "tick_count": 1,
                "first_tick_utc": stamp.isoformat(), "last_tick_utc": stamp.isoformat(),
                "source": "kite_connect_websocket", "complete": False,
            }
            self._minute_bars[token] = current
        else:
            current["high"] = max(current["high"], price)
            current["low"] = min(current["low"], price)
            current["close"] = price
            current["tick_count"] += 1
            current["last_tick_utc"] = stamp.isoformat()

    def _persist_minute_bars(self, rows, complete=True):
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            for row in rows:
                completed = dict(row, complete=complete, coverage="ticks_observed_only")
                bar_date = datetime.fromisoformat(row["minute_utc"]).date().isoformat()
                path = self._data_dir / f"kite_1m_observations_{bar_date}.jsonl"
                with path.open("a", encoding="utf-8") as target:
                    target.write(json.dumps(completed, sort_keys=True, separators=(",", ":")) + "\n")
        except OSError:
            with self._lock:
                self._last_error = "Live ticks are flowing, but completed one-minute observations could not be saved."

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
            bars = list(self._minute_bars.values())
            self._minute_bars.clear()
            self._tokens.clear()
            self._symbols.clear()
        if bars:
            self._persist_minute_bars(bars, complete=False)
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
                "symbols": sorted(self._symbols.values()), "last_tick_age_seconds": round(age, 1) if age is not None else None,
                "accepted_tick_count": self._accepted_ticks, "reconnect_count": self._reconnect_count,
                "last_error": self._last_error, "source": "kite_connect_websocket",
                "mode": "quote", "live_orders_enabled": False,
            }


kite_live_stream = KiteLiveStreamService()

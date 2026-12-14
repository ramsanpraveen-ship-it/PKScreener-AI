"""Read-only historical market-data access for Kite Connect.

This module deliberately exposes market data only. It has no order endpoints,
and it does not alter the existing strategy or its backtest inputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import io
import json
import random
import threading
import time as monotonic_time
from pathlib import Path
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from kite_market_data import (
    KITE_API_BASE, KiteMarketDataError, get_authenticated_headers,
    get_auth_state, invalidate_access_token,
)
from nse_calendar import get_expected_nse_sessions, get_latest_expected_nse_session


OHLCV = ("Open", "High", "Low", "Close", "Volume")
SUPPORTED_INTERVALS = {"day", "minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute"}
MAX_CHUNK_DAYS_BY_INTERVAL = {
    "day": 180, "60minute": 30, "30minute": 14, "15minute": 7,
    "10minute": 7, "5minute": 7, "3minute": 3, "minute": 2,
}
HISTORICAL_REQUESTS_PER_SECOND = 3
INSTRUMENT_MASTER_CACHE_SECONDS = 6 * 60 * 60


class MarketDataProvider(Protocol):
    def get_instruments(self) -> pd.DataFrame: ...
    def get_historical_candles(self, symbol: str, interval: str, start: date, end: date) -> pd.DataFrame: ...
    def get_live_quotes(self, symbols: list[str]) -> dict: ...
    def get_provider_health(self) -> dict: ...


class CentralRateLimiter:
    """Thread-safe spacing limiter shared by all historical requests."""

    def __init__(self, requests_per_second: int = HISTORICAL_REQUESTS_PER_SECOND,
                 clock: Callable[[], float] = monotonic_time.monotonic,
                 sleep: Callable[[float], None] = monotonic_time.sleep):
        if requests_per_second <= 0:
            raise ValueError("requests_per_second must be positive")
        self._spacing = 1.0 / requests_per_second
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_request = None

    def acquire(self):
        with self._lock:
            now = self._clock()
            if self._last_request is not None:
                wait = self._spacing - (now - self._last_request)
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()


_HISTORICAL_LIMITER = CentralRateLimiter()


def _validate_ohlcv(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    missing = [column for column in OHLCV if column not in frame.columns]
    if missing:
        raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: missing candle fields {missing}.")
    result = frame.loc[:, list(OHLCV)].copy()
    for column in OHLCV:
        result[column] = pd.to_numeric(result[column], errors="coerce")
    if result[list(OHLCV)].isna().any().any():
        raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: candle values are missing or non-numeric.")
    if (result[["Open", "High", "Low", "Close"]] <= 0).any().any() or (result["Volume"] < 0).any():
        raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: candle prices/volume are outside valid ranges.")
    valid = ((result.High >= result.Low) & (result.High >= result.Open) & (result.High >= result.Close)
             & (result.Low <= result.Open) & (result.Low <= result.Close))
    if not valid.all():
        raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: invalid OHLC relationship.")
    return result


def _local_bound(value, is_end: bool) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    date_only = ((isinstance(value, date) and not isinstance(value, datetime))
                 or (isinstance(value, str) and len(value.strip()) <= 10))
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("Asia/Kolkata")
    else:
        stamp = stamp.tz_convert("Asia/Kolkata")
    if date_only:
        stamp = stamp.normalize()
        if is_end:
            stamp += pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
    return stamp


@dataclass
class KiteDataProvider:
    timeout: tuple[float, float] = (3.05, 20.0)
    retries: int = 4
    limiter: CentralRateLimiter = _HISTORICAL_LIMITER
    request_get: Callable = requests.get
    sleep: Callable[[float], None] = monotonic_time.sleep
    jitter: Callable[[], float] = random.random
    instrument_cache_ttl_seconds: float = INSTRUMENT_MASTER_CACHE_SECONDS
    _instruments_cache: pd.DataFrame | None = field(default=None, init=False, repr=False)
    _instruments_cached_at: float = field(default=0.0, init=False, repr=False)
    _instruments_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def _auth(self):
        return get_authenticated_headers()

    def _request_json(self, url: str, params: dict | None = None, historical: bool = False) -> dict:
        headers = self._auth()
        last_error = None
        for attempt in range(self.retries):
            if historical:
                self.limiter.acquire()
            try:
                response = self.request_get(url, params=params, headers=headers, timeout=self.timeout)
                if response.status_code in (401, 403):
                    invalidate_access_token()
                    raise KiteMarketDataError("AUTH_ERROR", "Kite access token expired or was rejected. Connect Kite again.")
                if response.status_code == 429 or response.status_code >= 500:
                    last_error = KiteMarketDataError("RATE_LIMITED" if response.status_code == 429 else "PROVIDER_UNAVAILABLE",
                        "Kite temporarily rejected the market-data request.")
                elif response.status_code >= 400:
                    raise KiteMarketDataError("PROVIDER_ERROR", f"Kite market data returned HTTP {response.status_code}.")
                else:
                    try:
                        payload = response.json()
                    except ValueError as error:
                        raise KiteMarketDataError("PROVIDER_ERROR", "Kite returned unreadable market data.") from error
                    if not isinstance(payload, dict) or payload.get("status") != "success":
                        error_type = str(payload.get("error_type", "")) if isinstance(payload, dict) else ""
                        if "Token" in error_type:
                            invalidate_access_token()
                            raise KiteMarketDataError("AUTH_ERROR", "Kite access token expired or was rejected. Connect Kite again.")
                        raise KiteMarketDataError("PROVIDER_ERROR", "Kite did not return successful market data.")
                    return payload.get("data") or {}
            except requests.RequestException as error:
                last_error = error
            if attempt + 1 < self.retries:
                self.sleep(min(30.0, 0.5 * (2 ** attempt)) + self.jitter() * 0.25)
        raise KiteMarketDataError("PROVIDER_UNAVAILABLE", "Kite market data remained unavailable after retries.") from last_error

    def get_instruments(self, force_refresh: bool = False) -> pd.DataFrame:
        """Return a cached current master, refreshing at most every six hours.

        The explicit refresh route bypasses the cache. Reusing one provider
        instance across history requests avoids downloading Kite's full CSV for
        every symbol while preserving current-token-only provenance.
        """
        with self._instruments_lock:
            now = monotonic_time.monotonic()
            if (not force_refresh and self._instruments_cache is not None
                    and now - self._instruments_cached_at < self.instrument_cache_ttl_seconds):
                return self._instruments_cache.copy()
            headers = self._auth()
            try:
                response = self.request_get(f"{KITE_API_BASE}/instruments/NSE", headers=headers, timeout=self.timeout)
            except requests.RequestException as error:
                raise KiteMarketDataError("PROVIDER_UNAVAILABLE", "Could not download Kite's NSE instrument master.") from error
            if response.status_code in (401, 403):
                invalidate_access_token()
                raise KiteMarketDataError("AUTH_ERROR", "Kite access token expired or was rejected. Connect Kite again.")
            if response.status_code >= 400:
                raise KiteMarketDataError("PROVIDER_ERROR", f"Kite instrument master returned HTTP {response.status_code}.")
            try:
                frame = pd.read_csv(io.StringIO(response.text))
            except (ValueError, pd.errors.ParserError) as error:
                raise KiteMarketDataError("PROVIDER_ERROR", "Kite returned an invalid instrument master.") from error
            required = {"instrument_token", "exchange", "tradingsymbol", "name", "instrument_type", "segment", "expiry", "strike", "lot_size", "tick_size"}
            if not required.issubset(frame.columns):
                raise KiteMarketDataError("DATA_QUALITY_ERROR", "Kite instrument master is missing required columns.")
            # Keep NSE cash equities and indices. The scanner needs the Nifty
            # 50 index history from the same provider as its constituent data.
            frame = frame.loc[(frame.exchange == "NSE") & (frame.segment.isin({"NSE", "INDICES"}))].copy()
            frame["retrieved_at_utc"] = datetime.now(timezone.utc).isoformat()
            frame["source"] = "kite_connect"
            self._instruments_cache = frame.copy()
            self._instruments_cached_at = monotonic_time.monotonic()
            return frame

    def _resolve_token(self, symbol: str) -> int:
        instruments = self.get_instruments()
        normalized = symbol.strip().upper()
        aliases = {"^NSEI": "NIFTY 50", "NIFTY50": "NIFTY 50"}
        normalized = aliases.get(normalized, normalized)
        match = instruments.loc[instruments.tradingsymbol.astype(str).str.upper() == normalized]
        if len(match) != 1:
            raise KiteMarketDataError("INSTRUMENT_NOT_FOUND", f"No unique current NSE instrument found for {symbol}.")
        return int(match.iloc[0].instrument_token)

    def get_historical_candles(self, symbol: str, interval: str = "day",
                              start: date | datetime | str = None,
                              end: date | datetime | str = None) -> pd.DataFrame:
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError(f"Unsupported Kite interval: {interval}")
        if start is None or end is None:
            raise ValueError("start and end dates are required")
        start_stamp = pd.Timestamp(start)
        end_stamp = pd.Timestamp(end)
        start_dt = start_stamp.to_pydatetime()
        end_dt = end_stamp.to_pydatetime()
        if (isinstance(start, date) and not isinstance(start, datetime)) or (isinstance(start, str) and len(start.strip()) <= 10):
            start_dt = datetime.combine(start_stamp.date(), time.min)
        if (isinstance(end, date) and not isinstance(end, datetime)) or (isinstance(end, str) and len(end.strip()) <= 10):
            end_dt = datetime.combine(end_stamp.date(), time.max.replace(microsecond=0))
        india = ZoneInfo("Asia/Kolkata")
        if start_dt.tzinfo is not None:
            start_dt = start_dt.astimezone(india).replace(tzinfo=None)
        if end_dt.tzinfo is not None:
            end_dt = end_dt.astimezone(india).replace(tzinfo=None)
        if start_dt > end_dt:
            raise ValueError("start must be on or before end")
        token = self._resolve_token(symbol)
        chunk_days = MAX_CHUNK_DAYS_BY_INTERVAL[interval]
        frames = []
        raw_chunks = []
        cursor = start_dt
        while cursor <= end_dt:
            if interval == "day":
                # Kite's daily history ranges are inclusive by session date.
                # Moving a midnight end forward by one second can request that
                # same session again, so advance to the next calendar date.
                chunk_start = datetime.combine(cursor.date(), time.min)
                chunk_end_date = min(cursor.date() + timedelta(days=chunk_days - 1), end_dt.date())
                chunk_end = datetime.combine(chunk_end_date, time(23, 59, 59))
            else:
                chunk_start = cursor
                chunk_end = min(cursor + timedelta(days=chunk_days - 1), end_dt)
            payload = self._request_json(
                f"{KITE_API_BASE}/instruments/historical/{token}/{interval}",
                params={"from": chunk_start.strftime("%Y-%m-%d %H:%M:%S"), "to": chunk_end.strftime("%Y-%m-%d %H:%M:%S")},
                historical=True,
            )
            candles = payload.get("candles", [])
            if not isinstance(candles, list):
                raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: Kite candle response is malformed.")
            chunk = pd.DataFrame(candles, columns=["Timestamp", *OHLCV]) if candles else pd.DataFrame(columns=["Timestamp", *OHLCV])
            if not chunk.empty:
                frames.append(chunk)
            raw_chunks.append({"from": cursor.isoformat(), "to": chunk_end.isoformat(), "candles": candles})
            cursor = (
                datetime.combine(chunk_end.date() + timedelta(days=1), time.min)
                if interval == "day" else chunk_end + timedelta(seconds=1)
            )
        if frames:
            result = pd.concat(frames, ignore_index=True)
        else:
            result = pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([], name="Timestamp"))
            result.attrs.update({"source": "kite_connect", "interval": interval, "adjustment_status": "unadjusted_provider_data"})
            return result
        result["Timestamp"] = pd.to_datetime(result["Timestamp"], utc=True, errors="coerce")
        if result.Timestamp.isna().any():
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: Kite returned an invalid candle timestamp.")
        result = result.set_index("Timestamp").sort_index()
        if result.index.has_duplicates:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: duplicate historical candles returned by Kite.")
        if interval == "day" and not result.empty:
            local_index = result.index.tz_convert("Asia/Kolkata")
            if local_index.max().date() >= datetime.now(ZoneInfo("Asia/Kolkata")).date():
                try:
                    last_completed = get_latest_expected_nse_session()
                except ValueError as error:
                    raise KiteMarketDataError("CALENDAR_UNAVAILABLE", str(error)) from error
                result = result.loc[local_index.date <= last_completed]
        result = _validate_ohlcv(result, symbol)
        result.attrs.update({"source": "kite_connect", "interval": interval,
                             "adjustment_status": "unadjusted_provider_data", "instrument_token": token,
                             "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                             "raw_response": raw_chunks})
        return result

    def get_live_quotes(self, symbols: list[str]) -> dict:
        from kite_market_data import get_live_quotes
        return get_live_quotes(symbols)

    def get_provider_health(self) -> dict:
        auth_state = get_auth_state()
        with self._instruments_lock:
            age = (monotonic_time.monotonic() - self._instruments_cached_at
                   if self._instruments_cache is not None else None)
        return {"provider": "kite_connect", **auth_state, "orders_enabled": False,
                "historical_rate_limit_per_second": HISTORICAL_REQUESTS_PER_SECOND,
                "instrument_master_cache_age_seconds": round(age, 1) if age is not None else None,
                "instrument_master_cache_fresh": age is not None and age < self.instrument_cache_ttl_seconds}


class HistoricalDataService:
    """Incremental range service that reuses already supplied bars."""

    def __init__(self, provider: MarketDataProvider):
        self.provider = provider

    def get_candles(self, symbol: str, interval: str, start, end,
                    existing: pd.DataFrame | None = None) -> pd.DataFrame:
        if existing is None or existing.empty:
            result = self.provider.get_historical_candles(symbol, interval, start, end)
        else:
            current = existing.copy()
            current.index = pd.to_datetime(current.index, utc=True)
            requested_start = _local_bound(start, False)
            requested_end = _local_bound(end, True)
            pieces = []
            local_index = current.index.tz_convert("Asia/Kolkata")
            oldest, newest = local_index.min(), local_index.max()
            if requested_start.normalize() < oldest.normalize():
                left_end = oldest - pd.Timedelta(seconds=1)
                left = self.provider.get_historical_candles(symbol, interval, requested_start, left_end.to_pydatetime())
                pieces.append(left)
            pieces.append(current)
            if requested_end.normalize() > newest.normalize():
                right_start = newest.normalize() + pd.Timedelta(days=1)
                right = self.provider.get_historical_candles(symbol, interval, right_start, requested_end)
                pieces.append(right)
            merged_attrs = {}
            for piece in pieces:
                merged_attrs.update(piece.attrs)
            result = pd.concat(pieces).sort_index()
            result.attrs.update(merged_attrs)
        if result.index.has_duplicates:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol}: duplicate candles found while combining stored and downloaded history.")
        local_index = result.index.tz_convert("Asia/Kolkata")
        start_bound = _local_bound(start, False)
        end_bound = _local_bound(end, True)
        result = result.loc[(local_index >= start_bound) & (local_index <= end_bound)]
        result.attrs.update({"source": "kite_connect", "interval": interval,
                             "adjustment_status": "unadjusted_provider_data"})
        return result


class MarketDataRepository:
    """Archive reproducible raw response JSON and normalized OHLCV CSV files."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else Path(__file__).resolve().parent / "data" / "kite_market_data"

    @staticmethod
    def _safe_symbol(symbol: str) -> str:
        normalized = symbol.strip().upper()
        # Use one filesystem-safe archive key for the Nifty 50 index's
        # aliases while preserving the original spelling for Kite lookup.
        normalized = {"^NSEI": "NIFTY50", "NIFTY 50": "NIFTY50", "NIFTY50": "NIFTY50"}.get(
            normalized, normalized
        )
        if not normalized or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789&.-_" for char in normalized):
            raise ValueError("symbol contains unsupported characters")
        return normalized

    def save(self, symbol: str, interval: str, frame: pd.DataFrame) -> tuple[Path, Path, Path]:
        safe_symbol = self._safe_symbol(symbol)
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError("unsupported interval")
        normalized = _validate_ohlcv(frame, safe_symbol)
        if normalized.index.has_duplicates:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{safe_symbol}: refusing to archive duplicate candles.")
        base = self.root / "history"
        base.mkdir(parents=True, exist_ok=True)
        data_path = base / f"NSE_{safe_symbol}_{interval}.csv"
        provenance = {
            "source": frame.attrs.get("source", "kite_connect"),
            "retrieved_at_utc": frame.attrs.get("retrieved_at_utc", datetime.now(timezone.utc).isoformat()),
            "interval": interval,
            "adjustment_status": frame.attrs.get("adjustment_status", "unadjusted_provider_data"),
            "instrument_token": frame.attrs.get("instrument_token"),
        }
        incoming = normalized.copy()
        incoming.index = pd.to_datetime(incoming.index, utc=True)
        for key, value in provenance.items():
            incoming[key] = value
        if data_path.exists():
            previous = pd.read_csv(data_path, index_col="Timestamp", parse_dates=True)
            previous.index = pd.to_datetime(previous.index, utc=True)
            combined = pd.concat([previous, incoming]).sort_index()
            output = combined.loc[~combined.index.duplicated(keep="last")]
        else:
            output = incoming
        if interval == "day" and len(output):
            local_index = pd.DatetimeIndex(pd.to_datetime(output.index, utc=True)).tz_convert("Asia/Kolkata")
            today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
            if local_index.max().date() >= today_ist:
                try:
                    last_completed = get_latest_expected_nse_session()
                except ValueError as error:
                    raise KiteMarketDataError("CALENDAR_UNAVAILABLE", str(error)) from error
                output = output.loc[local_index.date <= last_completed]
                if output.empty:
                    raise KiteMarketDataError("NO_COMPLETED_CANDLES", "No completed NSE daily candles are available to archive.")
        temporary_data = data_path.with_suffix(".csv.tmp")
        output.to_csv(temporary_data, index=True, index_label="Timestamp")
        temporary_data.replace(data_path)
        raw = frame.attrs.get("raw_response")
        raw_payload = raw if raw is not None else {"representation": "normalized_ohlcv", "records": incoming.reset_index().to_dict(orient="records")}
        stamp = str(provenance["retrieved_at_utc"]).replace(":", "").replace("-", "")
        raw_path = base / f"NSE_{safe_symbol}_{interval}_{stamp}.raw.json"
        temporary_raw = raw_path.with_suffix(".json.tmp")
        temporary_raw.write_text(json.dumps({"provenance": provenance, "response": raw_payload}, default=str), encoding="utf-8")
        temporary_raw.replace(raw_path)
        data_sha256 = hashlib.sha256(data_path.read_bytes()).hexdigest()
        raw_sha256 = hashlib.sha256(raw_path.read_bytes()).hexdigest()
        full_frame = output.loc[:, list(OHLCV)].copy()
        full_frame.index = pd.to_datetime(full_frame.index, utc=True)
        local_dates = full_frame.index.tz_convert("Asia/Kolkata").date
        expected_sessions = None
        calendar_unavailable_reason = None
        if len(local_dates):
            try:
                expected_sessions = get_expected_nse_sessions(min(local_dates), max(local_dates))
            except ValueError as error:
                calendar_unavailable_reason = str(error)
        full_quality = MarketDataQualityService().validate(
            safe_symbol, full_frame, expected_sessions=expected_sessions,
            interval=interval, calendar_unavailable_reason=calendar_unavailable_reason,
        )
        token_values = sorted({str(value) for value in output.get("instrument_token", pd.Series(dtype=object)).dropna().unique()})
        manifest = {
            "schema_version": 1,
            "exchange": "NSE",
            "symbol": safe_symbol,
            "business_key": ["exchange", "tradingsymbol"],
            "interval": interval,
            "source": "kite_connect",
            "retrieved_at_utc": provenance["retrieved_at_utc"],
            "adjustment_status": provenance["adjustment_status"],
            "corporate_actions_status": "not_verified",
            "instrument_mapping_status": "current_master_tokens_only; historical identity unverified",
            "instrument_tokens_observed": token_values,
            "bar_count": len(output),
            "first_bar_utc": pd.Timestamp(output.index.min()).isoformat() if len(output) else None,
            "last_bar_utc": pd.Timestamp(output.index.max()).isoformat() if len(output) else None,
            "normalized_file": data_path.name,
            "normalized_sha256": data_sha256,
            "raw_file": raw_path.name,
            "raw_sha256": raw_sha256,
            "quality": full_quality,
            "backtest_eligible": False,
            "live_orders_enabled": False,
        }
        manifest_path = base / f"NSE_{safe_symbol}_{interval}_{stamp}.manifest.json"
        temporary_manifest = manifest_path.with_suffix(".json.tmp")
        temporary_manifest.write_text(json.dumps(manifest, sort_keys=True, default=str), encoding="utf-8")
        temporary_manifest.replace(manifest_path)
        return data_path, raw_path, manifest_path

    def load(self, symbol: str, interval: str) -> pd.DataFrame | None:
        safe_symbol = self._safe_symbol(symbol)
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError("unsupported interval")
        data_path = self.root / "history" / f"NSE_{safe_symbol}_{interval}.csv"
        if not data_path.is_file():
            return None
        try:
            frame = pd.read_csv(data_path, index_col="Timestamp", parse_dates=True)
        except (OSError, ValueError, pd.errors.ParserError) as error:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"Stored Kite history for {safe_symbol} is unreadable.") from error
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"Stored Kite history for {safe_symbol} has invalid timestamps.")
        if frame.index.has_duplicates:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", f"Stored Kite history for {safe_symbol} contains duplicate candles.")
        _validate_ohlcv(frame, safe_symbol)
        frame.index = pd.to_datetime(frame.index, utc=True)
        for key in ("source", "interval", "adjustment_status", "instrument_token", "retrieved_at_utc"):
            if key in frame.columns and frame[key].notna().any():
                frame.attrs[key] = frame[key].dropna().iloc[-1]
        frame.attrs.update({"source": frame.attrs.get("source", "kite_connect"),
                            "interval": interval,
                            "adjustment_status": frame.attrs.get("adjustment_status", "unadjusted_provider_data")})
        return frame

    def load_latest_manifest(self, symbol: str, interval: str) -> dict | None:
        safe_symbol = self._safe_symbol(symbol)
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError("unsupported interval")
        base = self.root / "history"
        paths = sorted(base.glob(f"NSE_{safe_symbol}_{interval}_*.manifest.json")) if base.is_dir() else []
        if not paths:
            return None
        try:
            return json.loads(paths[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise KiteMarketDataError("DATA_QUALITY_ERROR", "Latest Kite data manifest is unreadable.") from error


class InstrumentMasterService:
    """Daily current-master archive keyed by exchange and trading symbol.

    This does not infer historical universe membership from today's master.
    """

    def __init__(self, provider: MarketDataProvider, root: str | Path | None = None):
        self.provider = provider
        self.root = Path(root) if root is not None else Path(__file__).resolve().parent / "data" / "kite_market_data" / "instruments"

    def refresh(self, retrieved_at: datetime | None = None,
                instruments: pd.DataFrame | None = None) -> Path:
        frame = (instruments if instruments is not None else self.provider.get_instruments()).copy()
        if frame.duplicated(["exchange", "tradingsymbol"]).any():
            raise KiteMarketDataError("DATA_QUALITY_ERROR", "Instrument master has duplicate exchange/symbol keys.")
        timestamp = retrieved_at or datetime.now(timezone.utc)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        stamp = timestamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / f"kite_nse_instruments_{stamp}.csv"
        temporary = target.with_suffix(".csv.tmp")
        frame.to_csv(temporary, index=False)
        temporary.replace(target)
        return target


class MarketDataQualityService:
    """Explicit OHLCV, duplicate, and caller-supplied trading-session checks."""

    def validate(self, symbol: str, frame: pd.DataFrame,
                 expected_sessions=None, interval: str = "day",
                 calendar_unavailable_reason: str | None = None) -> dict:
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("frame must be a pandas DataFrame")
        duplicate_count = int(frame.index.duplicated(keep=False).sum())
        normalized = frame.copy()
        normalized.index = pd.to_datetime(normalized.index, utc=True).tz_convert("Asia/Kolkata").normalize()
        missing = None
        unexpected = None
        coverage_method = "not_checked"
        if expected_sessions is not None:
            missing = []
            expected = pd.DatetimeIndex(pd.to_datetime(list(expected_sessions), utc=True)).tz_convert("Asia/Kolkata").normalize().unique().sort_values()
            observed = normalized.index.unique()
            missing = [value.date().isoformat() for value in expected.difference(observed)]
            unexpected = [value.date().isoformat() for value in observed.difference(expected)]
            coverage_method = "daily_bar_by_expected_session" if interval == "day" else "session_presence_only"
        _validate_ohlcv(normalized, symbol)
        zero_volume_count = int((pd.to_numeric(normalized["Volume"], errors="coerce") == 0).sum())
        prices = pd.to_numeric(normalized["Close"], errors="coerce")
        returns = prices.pct_change().abs()
        discontinuities = [
            {"session": normalized.index[i].date().isoformat(), "absolute_return_pct": round(float(returns.iloc[i] * 100), 2)}
            for i in range(1, len(normalized)) if pd.notna(returns.iloc[i]) and returns.iloc[i] >= 0.20
        ]
        volumes = pd.to_numeric(normalized["Volume"], errors="coerce")
        volume_outliers = []
        if len(volumes) > 1:
            medians = volumes.shift(1).rolling(20, min_periods=10).median()
            for i in range(len(volumes)):
                baseline = medians.iloc[i]
                if pd.notna(baseline) and baseline > 0 and volumes.iloc[i] > 10 * baseline:
                    volume_outliers.append({"session": normalized.index[i].date().isoformat(), "multiple_of_prior_median": round(float(volumes.iloc[i] / baseline), 2)})
        valid = duplicate_count == 0 and (missing is None or not missing) and (unexpected is None or not unexpected)
        return {"symbol": symbol.upper(), "row_count": len(normalized),
                "interval": interval, "duplicate_rows": duplicate_count,
                "missing_sessions": missing, "unexpected_sessions": unexpected,
                "zero_volume_rows": zero_volume_count,
                "price_discontinuities_20pct": discontinuities,
                "volume_spikes_over_10x_prior_median": volume_outliers,
                "session_coverage_verified": expected_sessions is not None,
                "coverage_method": coverage_method,
                "calendar_unavailable_reason": calendar_unavailable_reason,
                "candle_integrity_valid": duplicate_count == 0,
                "session_coverage_valid": valid if expected_sessions is not None else None,
                "backtest_eligible": False,
                "corporate_actions_status": "not_verified",
                "adjustment_status": "unadjusted_provider_data",
                "valid": valid}

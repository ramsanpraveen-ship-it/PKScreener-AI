"""Read-only Kite Connect quote client and local login handshake."""

from datetime import datetime, time as datetime_time, timedelta, timezone
import hashlib
import math
import os
import threading
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests


KITE_API_BASE = "https://api.kite.trade"
KITE_LOGIN_BASE = "https://kite.zerodha.com/connect/login"
# Kite's full quote endpoint supports up to 500 instruments per request.
MAX_SYMBOLS_PER_REQUEST = 500
CACHE_SECONDS = 30
REQUEST_TIMEOUT = (3.05, 10)
LOGIN_STATE_TTL_SECONDS = 300

_lock = threading.RLock()
_pending_state = None
_pending_state_at = 0.0
_access_token = None
_access_token_expires_at = None
_cache = None
_cache_at = 0.0
_cache_key = None


class KiteMarketDataError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _credentials():
    return (
        os.environ.get("KITE_API_KEY", "").strip(),
        os.environ.get("KITE_API_SECRET", "").strip(),
        os.environ.get("KITE_REDIRECT_URL", "http://127.0.0.1:8000/api/kite/callback").strip(),
    )


def is_configured():
    api_key, api_secret, _redirect_url = _credentials()
    return bool(api_key and api_secret)


def begin_login():
    """Create a short-lived, one-time local Kite login state and URL."""
    global _pending_state, _pending_state_at
    api_key, api_secret, redirect_url = _credentials()
    if not api_key or not api_secret:
        raise KiteMarketDataError(
            "NOT_CONFIGURED", "Set KITE_API_KEY and KITE_API_SECRET in the ignored local .env file."
        )
    state = os.urandom(32).hex()
    with _lock:
        _pending_state = state
        _pending_state_at = time.monotonic()
    # Kite requires the same redirect URL to be registered for this API key.
    query = urlencode({"v": "3", "api_key": api_key, "redirect_params": urlencode({"state": state})})
    return {"login_url": f"{KITE_LOGIN_BASE}?{query}", "redirect_url": redirect_url}


def exchange_request_token(request_token, state):
    """Validate the callback state and exchange the one-time request token."""
    global _pending_state, _pending_state_at, _access_token, _access_token_expires_at, _cache
    api_key, api_secret, _redirect_url = _credentials()
    if not api_key or not api_secret:
        raise KiteMarketDataError("NOT_CONFIGURED", "Kite API credentials are not configured locally.")
    with _lock:
        valid = (_pending_state is not None and state == _pending_state
                 and time.monotonic() - _pending_state_at <= LOGIN_STATE_TTL_SECONDS)
        _pending_state = None
        _pending_state_at = 0.0
    if not valid:
        raise KiteMarketDataError("INVALID_LOGIN_STATE", "Kite login expired. Start Connect Kite again.")
    checksum = hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode()).hexdigest()
    try:
        response = requests.post(
            f"{KITE_API_BASE}/session/token",
            data={"api_key": api_key, "request_token": request_token, "checksum": checksum},
            headers={"X-Kite-Version": "3"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as error:
        raise KiteMarketDataError("PROVIDER_UNAVAILABLE", "Could not complete the Kite login exchange.") from error
    try:
        result = response.json()
    except ValueError as error:
        raise KiteMarketDataError("PROVIDER_ERROR", "Kite returned an unreadable login response.") from error
    token = (result.get("data") or {}).get("access_token") if isinstance(result, dict) else None
    if (response.status_code >= 400 or not isinstance(result, dict)
            or result.get("status") != "success" or not token):
        raise KiteMarketDataError("AUTH_ERROR", "Kite login failed. Start Connect Kite and authorize again.")
    with _lock:
        _access_token = token
        _access_token_expires_at = next_token_expiry_utc()
        _cache = None
    return True


def _get_access_token():
    global _access_token, _access_token_expires_at, _cache, _cache_at, _cache_key
    with _lock:
        if (_access_token and _access_token_expires_at is not None
                and datetime.now(timezone.utc) >= _access_token_expires_at):
            _access_token = None
            _access_token_expires_at = None
            _cache = None
            _cache_at = 0.0
            _cache_key = None
        return _access_token


def next_token_expiry_utc(now=None):
    """Kite tokens expire at 06:00 IST on the day after authorization."""
    india = ZoneInfo("Asia/Kolkata")
    current = now or datetime.now(india)
    if current.tzinfo is None:
        current = current.replace(tzinfo=india)
    else:
        current = current.astimezone(india)
    expiry_day = (current + timedelta(days=1)).date()
    return datetime.combine(expiry_day, datetime_time(6), tzinfo=india).astimezone(timezone.utc)


def get_authenticated_headers():
    """Return server-only Kite headers to backend provider implementations."""
    api_key, api_secret, _redirect_url = _credentials()
    token = _get_access_token()
    if not api_key or not token:
        raise KiteMarketDataError("AUTH_REQUIRED", "Connect Kite before requesting market data.")
    return {"X-Kite-Version": "3", "Authorization": f"token {api_key}:{token}"}


def get_websocket_credentials():
    """Return credentials to the server-side KiteTicker only; never serialize them."""
    api_key, _api_secret, _redirect_url = _credentials()
    token = _get_access_token()
    if not api_key or not token:
        raise KiteMarketDataError("AUTH_REQUIRED", "Connect Kite before starting the live stream.")
    return api_key, token


def get_auth_state():
    api_key, api_secret, _redirect_url = _credentials()
    return {"configured": bool(api_key and api_secret), "authenticated": bool(_get_access_token())}


def invalidate_access_token():
    """Forget a token after Kite rejects it; keep credentials out of diagnostics."""
    global _access_token, _access_token_expires_at, _cache, _cache_at, _cache_key
    with _lock:
        _access_token = None
        _access_token_expires_at = None
        _cache = None
        _cache_at = 0.0
        _cache_key = None


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _fetch_quotes(symbols, api_key, access_token):
    all_quotes = {}
    headers = {
        "X-Kite-Version": "3",
        "Authorization": f"token {api_key}:{access_token}",
    }
    for batch in _chunks(symbols, MAX_SYMBOLS_PER_REQUEST):
        # The API accepts one repeated `i` parameter per exchange:symbol pair.
        params = [("i", f"NSE:{symbol}") for symbol in batch]
        try:
            response = requests.get(
                f"{KITE_API_BASE}/quote", params=params, headers=headers, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as error:
            raise KiteMarketDataError(
                "PROVIDER_UNAVAILABLE", "Could not reach Kite market data. Check network and provider status."
            ) from error
        if response.status_code in {401, 403}:
            invalidate_access_token()
            raise KiteMarketDataError("AUTH_ERROR", "Kite access token expired or was rejected. Connect Kite again.")
        if response.status_code == 429:
            raise KiteMarketDataError("RATE_LIMITED", "Kite quote rate limit reached. Wait before refreshing.")
        if response.status_code >= 400:
            raise KiteMarketDataError("PROVIDER_ERROR", f"Kite market data returned HTTP {response.status_code}.")
        try:
            result = response.json()
        except ValueError as error:
            raise KiteMarketDataError("PROVIDER_ERROR", "Kite returned an unreadable quote response.") from error
        if (not isinstance(result, dict) or result.get("status") != "success"
                or not isinstance(result.get("data"), dict)):
            error_type = result.get("error_type", "") if isinstance(result, dict) else ""
            status = "AUTH_ERROR" if "Token" in str(error_type) else "PROVIDER_ERROR"
            if status == "AUTH_ERROR":
                invalidate_access_token()
            message = "Kite access token expired or was rejected. Connect Kite again." if status == "AUTH_ERROR" else "Kite did not return a successful quote response."
            raise KiteMarketDataError(status, message)
        all_quotes.update(result["data"])
    return all_quotes


def get_live_quotes(symbols, force_refresh=False):
    """Fetch/cache Kite quote snapshots; no order endpoints are used here."""
    global _cache, _cache_at, _cache_key
    api_key, api_secret, _redirect_url = _credentials()
    if not api_key or not api_secret:
        return {
            "available": False,
            "status": "NOT_CONFIGURED",
            "message": "Set KITE_API_KEY and KITE_API_SECRET in the ignored local .env file.",
            "quotes": [],
        }
    access_token = _get_access_token()
    if not access_token:
        return {
            "available": False,
            "status": "AUTH_REQUIRED",
            "message": "Connect to Kite to authorize today's read-only market-data session.",
            "quotes": [],
        }
    normalized = sorted({str(symbol).strip().upper() for symbol in symbols if str(symbol).strip()})
    if not normalized:
        return {
            "available": False,
            "status": "NO_SYMBOLS",
            "message": "No symbols are available from the latest validated scan.",
            "quotes": [],
        }
    cache_key = (tuple(normalized), hashlib.sha256(access_token.encode()).hexdigest())
    now = time.monotonic()
    with _lock:
        if (not force_refresh and _cache is not None and _cache_key == cache_key
                and now - _cache_at < CACHE_SECONDS):
            return _cache
        raw_quotes = _fetch_quotes(normalized, api_key, access_token)
        quotes = []
        for symbol in normalized:
            item = raw_quotes.get(f"NSE:{symbol}")
            if not isinstance(item, dict):
                continue
            try:
                ltp = float(item.get("last_price"))
                previous_close = float((item.get("ohlc") or {}).get("close"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(ltp) or ltp <= 0:
                continue
            change_pct = round((ltp / previous_close - 1) * 100, 3) if previous_close > 0 else None
            quotes.append({
                "symbol": symbol,
                "ltp": ltp,
                "previous_close": previous_close if previous_close > 0 else None,
                "change_pct": change_pct,
                "volume": int(item.get("volume") or 0),
                "average_price": float(item.get("average_price") or 0) or None,
                "open": float((item.get("ohlc") or {}).get("open") or 0) or None,
                "high": float((item.get("ohlc") or {}).get("high") or 0) or None,
                "low": float((item.get("ohlc") or {}).get("low") or 0) or None,
                "quote_time": item.get("timestamp") or item.get("last_trade_time"),
            })
        if not quotes:
            raise KiteMarketDataError("NO_QUOTES", "Kite returned no usable NSE equity quotes.")
        result = {
            "available": True,
            "status": "LIVE",
            "provider": "Kite Connect",
            "fetched_at": datetime.now().astimezone().isoformat(),
            "symbol_count": len(quotes),
            "requested_symbol_count": len(normalized),
            "quotes": quotes,
            "live_orders_enabled": False,
        }
        _cache = result
        _cache_at = time.monotonic()
        _cache_key = cache_key
        return result

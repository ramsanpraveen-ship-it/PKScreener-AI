"""Kite-only daily candle adapter for the primary Nifty 100 scanner."""
from __future__ import annotations

import pandas as pd

from kite_data_provider import HistoricalDataService, KiteDataProvider, MarketDataRepository
from kite_market_data import KiteMarketDataError
from nse_calendar import get_latest_expected_nse_session


_PROVIDER = KiteDataProvider()
_REPOSITORY = MarketDataRepository()


def _period_start(period: str, end_date) -> pd.Timestamp:
    text = str(period).strip().lower()
    if text.endswith("y"):
        years = int(text[:-1])
        if years < 1 or years > 10:
            raise ValueError("Kite scanner period must be between 1y and 10y")
        return pd.Timestamp(end_date) - pd.DateOffset(years=years)
    if text.endswith("mo"):
        months = int(text[:-2])
        if months < 1 or months > 120:
            raise ValueError("Kite scanner period must be between 1mo and 120mo")
        return pd.Timestamp(end_date) - pd.DateOffset(months=months)
    raise ValueError("Kite scanner period must use a year or month duration, such as 2y")


def fetch_kite_daily_frame(symbol: str, period: str = "2y", *, provider=None,
                           repository=None, expected_session=None) -> pd.DataFrame:
    """Return completed daily OHLCV indexed by NSE-local, timezone-naive dates.

    The archive is reused and extended incrementally. No alternate data source
    is attempted if Kite authentication, history, or freshness checks fail.
    """
    provider = provider or _PROVIDER
    repository = repository or _REPOSITORY
    expected = expected_session or get_latest_expected_nse_session()
    start = _period_start(period, expected).date()
    existing = repository.load(symbol, "day")
    frame = HistoricalDataService(provider).get_candles(
        symbol, "day", start, expected, existing=existing,
    )
    if frame.empty:
        raise KiteMarketDataError("NO_COMPLETED_CANDLES", f"Kite returned no completed daily candles for {symbol}.")

    local_index = pd.DatetimeIndex(pd.to_datetime(frame.index, utc=True)).tz_convert("Asia/Kolkata")
    completed = frame.loc[local_index.date <= expected].copy()
    completed_local = pd.DatetimeIndex(pd.to_datetime(completed.index, utc=True)).tz_convert("Asia/Kolkata")
    if completed.empty or completed_local[-1].date() != expected:
        actual = completed_local[-1].date() if len(completed_local) else None
        raise KiteMarketDataError("STALE_DATA", f"{symbol} Kite history ends {actual}; expected {expected}.")

    # Save the provider's timestamped raw response and normalized archive.
    # Existing cached bars may be included; repository upsert is idempotent.
    repository.save(symbol, "day", completed)
    completed.index = completed_local.tz_localize(None).normalize()
    completed.index.name = "Date"
    completed["DataSource"] = "Kite Connect daily; unadjusted, corporate actions unverified"
    return completed.sort_index()


def fetch_kite_close_series(symbol: str = "^NSEI", period: str = "2y", **kwargs) -> pd.Series:
    frame = fetch_kite_daily_frame(symbol, period, **kwargs)
    close = pd.to_numeric(frame["Close"], errors="coerce").dropna()
    if close.empty or (close <= 0).any():
        raise KiteMarketDataError("DATA_QUALITY_ERROR", f"{symbol} has no valid Kite daily closes.")
    close.name = symbol
    return close

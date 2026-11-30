
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo


IST = ZoneInfo("Asia/Kolkata")

# Sourced NSE Capital Market holiday calendars. Weekend entries in the annual
# circulars are intentionally omitted here; only weekday closures are needed
# because Saturdays and Sundays are closed unless explicitly listed as special
# trading sessions below.
NSE_HOLIDAYS_BY_YEAR = {
    # NSE/CMTR/42877 (Trading holidays for calendar year 2020).
    2020: {
        date(2020, 2, 21), date(2020, 3, 10), date(2020, 4, 2),
        date(2020, 4, 6), date(2020, 4, 10), date(2020, 4, 14),
        date(2020, 5, 1), date(2020, 5, 25), date(2020, 10, 2),
        date(2020, 11, 16), date(2020, 11, 30), date(2020, 12, 25),
    },
    2021: {
        date(2021, 1, 26), date(2021, 3, 11), date(2021, 3, 29),
        date(2021, 4, 2), date(2021, 4, 14), date(2021, 4, 21),
        date(2021, 5, 13), date(2021, 7, 21), date(2021, 8, 19),
        date(2021, 9, 10), date(2021, 10, 15), date(2021, 11, 4),
        date(2021, 11, 5), date(2021, 11, 19),
    },
    2022: {
        date(2022, 1, 26), date(2022, 3, 1), date(2022, 3, 18),
        date(2022, 4, 14), date(2022, 4, 15), date(2022, 5, 3),
        date(2022, 8, 9), date(2022, 8, 15), date(2022, 8, 31),
        date(2022, 10, 5), date(2022, 10, 24), date(2022, 10, 26),
        date(2022, 11, 8),
    },
    2023: {
        date(2023, 1, 26), date(2023, 3, 7), date(2023, 3, 30),
        date(2023, 4, 4), date(2023, 4, 7), date(2023, 4, 14),
        date(2023, 5, 1), date(2023, 6, 29), date(2023, 8, 15),
        date(2023, 9, 19), date(2023, 10, 2), date(2023, 10, 24),
        date(2023, 11, 14), date(2023, 11, 27), date(2023, 12, 25),
    },
    2024: {
        date(2024, 1, 22), date(2024, 1, 26), date(2024, 3, 8),
        date(2024, 3, 25), date(2024, 3, 29), date(2024, 4, 11),
        date(2024, 4, 17), date(2024, 5, 1), date(2024, 5, 20),
        date(2024, 6, 17), date(2024, 7, 17), date(2024, 8, 15),
        date(2024, 10, 2), date(2024, 11, 1), date(2024, 11, 15),
        date(2024, 11, 20), date(2024, 12, 25),
    },
    2025: {
        date(2025, 2, 26), date(2025, 3, 14), date(2025, 3, 31),
        date(2025, 4, 10), date(2025, 4, 14), date(2025, 4, 18),
        date(2025, 5, 1), date(2025, 8, 15), date(2025, 8, 27),
        date(2025, 10, 2), date(2025, 10, 21), date(2025, 10, 22),
        date(2025, 11, 5), date(2025, 12, 25),
    },
    # NSE/CMTR/71775 (Circular 172/2025), with Jan 15 amendment
    # NSE/CMTR/72260 (Circular 07/2026):
    # https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf
    # https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf
    2026: {
        date(2026, 1, 15), date(2026, 1, 26), date(2026, 3, 3),
        date(2026, 3, 26), date(2026, 3, 31), date(2026, 4, 3),
        date(2026, 4, 14), date(2026, 5, 1), date(2026, 5, 28),
        date(2026, 6, 26), date(2026, 9, 14), date(2026, 10, 2),
        date(2026, 10, 20), date(2026, 11, 10), date(2026, 11, 24),
        date(2026, 12, 25),
    },
}

# Primary circulars and dated amendments that define the records above.
NSE_CALENDAR_SOURCE_URLS = {
    2020: "https://nsearchives.nseindia.com/content/circulars/CMTR42877.pdf",
    2021: "https://archives.nseindia.com/content/circulars/CMTR46623.pdf",
    2022: "https://archives.nseindia.com/content/circulars/CMTR50560.pdf",
    2023: (
        "https://archives.nseindia.com/content/circulars/CMTR54757.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR57285.pdf",
    ),
    2024: (
        "https://nsearchives.nseindia.com/content/circulars/CMTR59722.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR60338.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR61518.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR64960.pdf",
        "https://nsearchives.nseindia.com/content/circulars/MSD60340.pdf",
        "https://nsearchives.nseindia.com/content/circulars/MSD60677.pdf",
        "https://nsearchives.nseindia.com/content/circulars/MSD61893.pdf",
    ),
    2025: (
        "https://nsearchives.nseindia.com/content/circulars/CMTR65587.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR65729.pdf",
    ),
    2026: (
        "https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf",
        "https://nsearchives.nseindia.com/content/circulars/CD71962.pdf",
    ),
}

# Muhurat sessions are trading days despite appearing on the annual holiday
# list. Feb 1, 2026 was a separate Sunday cash-market session for the Union
# Budget (CMTR/72349); Nov 8, 2026 is the Muhurat session (CD71962).
# Annual holiday/special-session dates are recorded in the corresponding
# NSE_CALENDAR_SOURCE_URLS entries above.
NSE_SPECIAL_TRADING_DAYS_BY_YEAR = {
    2020: {date(2020, 11, 14)},
    2021: {date(2021, 11, 4)},
    2022: {date(2022, 10, 24)},
    2023: {date(2023, 11, 12)},
    2024: {date(2024, 1, 20), date(2024, 3, 2), date(2024, 5, 18), date(2024, 11, 1)},
    2025: {date(2025, 2, 1), date(2025, 10, 21)},
    2026: {date(2026, 2, 1), date(2026, 11, 8)},
}

# Consider a daily candle complete only after this time.
DATA_PUBLICATION_TIME = time(16, 0)


def is_nse_trading_day(check_date):
    if check_date.year not in NSE_HOLIDAYS_BY_YEAR:
        raise ValueError(
            f"NSE calendar not configured for {check_date.year}"
        )

    if check_date in NSE_SPECIAL_TRADING_DAYS_BY_YEAR[check_date.year]:
        return True

    if check_date.weekday() >= 5:
        return False

    if check_date in NSE_HOLIDAYS_BY_YEAR[check_date.year]:
        return False

    return True


def get_expected_nse_sessions(start_date, end_date):
    """Return known NSE cash sessions for an inclusive date range.

    Sourced calendar records are available for 2020–2026. Do not infer future
    sessions from weekdays when a year is unavailable; callers should report
    coverage as unverified instead. 2027 remains intentionally unavailable
    until NSE publishes and the calendar is reconciled.
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date")
    years = range(start_date.year, end_date.year + 1)
    unsupported = [year for year in years if year not in NSE_HOLIDAYS_BY_YEAR]
    if unsupported:
        raise ValueError(f"NSE_SESSION_CALENDAR_UNAVAILABLE: no sourced calendar for {unsupported}")
    sessions = []
    current = start_date
    while current <= end_date:
        if is_nse_trading_day(current):
            sessions.append(current)
        current += timedelta(days=1)
    return sessions


def get_latest_expected_nse_session(now=None):

    if now is None:
        now = datetime.now(IST)

    elif now.tzinfo is None:
        now = now.replace(tzinfo=IST)

    else:
        now = now.astimezone(IST)

    candidate = now.date()

    # Before publication time, today's candle
    # is not considered complete.
    if (
        is_nse_trading_day(candidate)
        and now.time() < DATA_PUBLICATION_TIME
    ):
        candidate -= timedelta(days=1)

    while not is_nse_trading_day(candidate):
        candidate -= timedelta(days=1)

    return candidate


def get_latest_data_date(dataframe, label):

    if dataframe is None or dataframe.empty:
        raise ValueError(
            f"{label}: No market data available"
        )

    return dataframe.index[-1].date()


def keep_completed_sessions(dataframe, expected_session=None):
    """Discard rows later than the latest expected completed NSE session.

    Providers may include an in-progress daily candle for the current session.
    That candle is never used: callers must still validate that the last
    retained row is exactly the expected completed session.
    """
    if dataframe is None or dataframe.empty:
        return dataframe

    if expected_session is None:
        expected_session = get_latest_expected_nse_session()

    completed = [
        (stamp.to_pydatetime() if hasattr(stamp, "to_pydatetime") else stamp).date()
        <= expected_session
        for stamp in dataframe.index
    ]
    return dataframe.loc[completed].copy()


def validate_market_data_freshness(
    stock_df,
    benchmark_df,
    now=None
):
    """
    Require stock and benchmark data to end on the
    latest expected completed NSE trading session.

    Raises ValueError when either dataset is stale.
    """

    expected_date = get_latest_expected_nse_session(now)

    stock_date = get_latest_data_date(
        stock_df,
        "Stock"
    )

    benchmark_date = get_latest_data_date(
        benchmark_df,
        "Nifty 50 benchmark"
    )

    if stock_date != benchmark_date:
        raise ValueError(
            "DATA_DATE_MISMATCH: "
            f"Stock={stock_date}, "
            f"Benchmark={benchmark_date}, "
            f"Expected={expected_date}"
        )

    if stock_date != expected_date:
        raise ValueError(
            "STALE_DATA: "
            f"Stock and benchmark latest date={stock_date}, "
            f"Expected NSE session={expected_date}"
        )

    return {
        "status": "FRESH",
        "expected_date": str(expected_date),
        "stock_date": str(stock_date),
        "benchmark_date": str(benchmark_date),
    }


if __name__ == "__main__":

    now = datetime.now(IST)

    expected = get_latest_expected_nse_session(now)

    print("Current IST:", now)
    print("Expected latest completed NSE session:", expected)

    print(
        "Is 26 November a trading day:",
        is_nse_trading_day(date(2026, 11, 26))
    )

    print(
        "Is 24 November a trading day:",
        is_nse_trading_day(date(2026, 11, 24))
    )

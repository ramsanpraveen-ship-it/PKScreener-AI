import unittest
from datetime import date, datetime, timedelta
import tempfile
from unittest.mock import patch

import pandas as pd
from zoneinfo import ZoneInfo

from kite_data_provider import (
    CentralRateLimiter,
    HistoricalDataService,
    InstrumentMasterService,
    MarketDataRepository,
    MarketDataQualityService,
    KiteDataProvider,
    _validate_ohlcv,
)
from kite_market_data import KiteMarketDataError


class Response:
    status_code = 200
    text = "instrument_token,exchange,tradingsymbol,name,instrument_type,segment,expiry,strike,lot_size,tick_size\n123,NSE,INFY,Infosys,EQ,NSE,,,1,0.05\n"

    def __init__(self, data=None):
        self._data = data or {}

    def json(self):
        return {"status": "success", "data": self._data}


class KiteDataProviderTests(unittest.TestCase):
    def provider(self, get=None, limiter=None):
        return KiteDataProvider(
            request_get=get or (lambda *args, **kwargs: Response()),
            limiter=limiter or CentralRateLimiter(clock=lambda: 0, sleep=lambda _seconds: None),
            sleep=lambda _seconds: None,
            jitter=lambda: 0,
        )

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value="token")
    def test_instrument_master_is_reused_until_explicit_refresh(self, _token, _credentials):
        calls = []

        def get(url, **kwargs):
            calls.append(url)
            return Response()

        provider = self.provider(get)
        first = provider.get_instruments()
        first.loc[:, "tradingsymbol"] = "MUTATED"
        second = provider.get_instruments()
        self.assertEqual(len(calls), 1)
        self.assertEqual(second.iloc[0]["tradingsymbol"], "INFY")
        provider.get_instruments(force_refresh=True)
        self.assertEqual(len(calls), 2)

    def test_nifty_index_alias_resolves_from_nse_index_instruments(self):
        provider = self.provider()
        provider._instruments_cache = pd.DataFrame([{
            "instrument_token": 256265, "exchange": "NSE", "tradingsymbol": "NIFTY 50",
            "segment": "INDICES",
        }])
        provider._instruments_cached_at = __import__("time").monotonic()
        self.assertEqual(provider._resolve_token("^NSEI"), 256265)

    def test_nifty_index_aliases_share_a_safe_history_archive_key(self):
        for symbol in ("^NSEI", "NIFTY 50", "NIFTY50"):
            self.assertEqual(MarketDataRepository._safe_symbol(symbol), "NIFTY50")

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value="token")
    def test_historical_candles_are_normalized_and_attributed(self, _token, _credentials):
        def get(url, **kwargs):
            if url.endswith("/instruments/NSE"):
                return Response()
            return Response({"candles": [["2026-11-27T00:00:00+0530", 100, 105, 99, 103, 1200]]})

        frame = self.provider(get).get_historical_candles("INFY", "day", "2026-11-27", "2026-11-27")
        self.assertEqual(list(frame.columns), ["Open", "High", "Low", "Close", "Volume"])
        self.assertEqual(frame.iloc[0].to_dict(), {"Open": 100, "High": 105, "Low": 99, "Close": 103, "Volume": 1200})
        self.assertEqual(frame.attrs["source"], "kite_connect")
        self.assertEqual(frame.attrs["adjustment_status"], "unadjusted_provider_data")

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value="token")
    def test_historical_requests_are_chunked(self, _token, _credentials):
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs.get("params")))
            if url.endswith("/instruments/NSE"):
                return Response()
            return Response({"candles": []})

        self.provider(get).get_historical_candles("INFY", "day", "2026-01-01", "2026-08-01")
        self.assertEqual(len(calls), 3)  # one instrument-master request and two candle chunks
        self.assertIn("historical/123/day", calls[1][0])

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value="token")
    def test_inclusive_daily_chunk_boundaries_do_not_duplicate_sessions(self, _token, _credentials):
        candle_ranges = []

        def get(url, **kwargs):
            if url.endswith("/instruments/NSE"):
                return Response()
            params = kwargs["params"]
            first = datetime.strptime(params["from"], "%Y-%m-%d %H:%M:%S").date()
            last = datetime.strptime(params["to"], "%Y-%m-%d %H:%M:%S").date()
            candle_ranges.append((first, last))
            candles = []
            current = first
            while current <= last:
                candles.append([f"{current.isoformat()}T00:00:00+0530", 100, 102, 99, 101, 100])
                current += timedelta(days=1)
            return Response({"candles": candles})

        frame = self.provider(get).get_historical_candles("INFY", "day", "2026-01-01", "2026-08-01")
        self.assertEqual(len(candle_ranges), 2)
        self.assertEqual(candle_ranges[0][1] + timedelta(days=1), candle_ranges[1][0])
        self.assertFalse(frame.index.has_duplicates)
        self.assertEqual(len(frame), 213)

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value="token")
    @patch("kite_data_provider.get_latest_expected_nse_session")
    def test_in_progress_daily_candle_is_not_returned_as_complete(self, latest_session, _token, _credentials):
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        latest_session.return_value = today - timedelta(days=1)

        def get(url, **kwargs):
            if url.endswith("/instruments/NSE"):
                return Response()
            return Response({"candles": [[f"{today.isoformat()}T00:00:00+0530", 100, 102, 99, 101, 500]]})

        frame = self.provider(get).get_historical_candles("INFY", "day", today, today)
        self.assertTrue(frame.empty)

    @patch("kite_market_data._credentials", return_value=("key", "secret", "http://localhost"))
    @patch("kite_market_data._get_access_token", return_value=None)
    def test_authentication_is_required(self, _token, _credentials):
        with self.assertRaisesRegex(KiteMarketDataError, "Connect Kite"):
            self.provider().get_historical_candles("INFY", "day", "2026-01-01", "2026-01-02")

    def test_invalid_ohlc_is_rejected(self):
        frame = pd.DataFrame({"Open": [100], "High": [99], "Low": [98], "Close": [99], "Volume": [2]})
        with self.assertRaises(KiteMarketDataError):
            _validate_ohlcv(frame, "INFY")

    def test_limiter_spaces_requests(self):
        clock = [0.0]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        limiter = CentralRateLimiter(clock=lambda: clock[0], sleep=sleep)
        limiter.acquire()
        limiter.acquire()
        self.assertAlmostEqual(sleeps[0], 1 / 3)

    def test_incremental_service_fetches_only_extension(self):
        class Provider:
            def __init__(self):
                self.calls = []

            def get_historical_candles(self, symbol, interval, start, end):
                self.calls.append((start, end))
                return pd.DataFrame({"Close": [4]}, index=pd.DatetimeIndex(["2026-01-04"], tz="UTC"))

        provider = Provider()
        existing = pd.DataFrame({"Close": [1, 2]}, index=pd.DatetimeIndex(["2026-01-01", "2026-01-02"], tz="UTC"))
        result = HistoricalDataService(provider).get_candles("INFY", "day", "2026-01-01", "2026-01-04", existing)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(len(result), 3)

    def test_repository_archives_normalized_and_raw_representations(self):
        frame = pd.DataFrame(
            {"Open": [100], "High": [102], "Low": [99], "Close": [101], "Volume": [50]},
            index=pd.DatetimeIndex(["2026-11-27T03:45:00Z"], name="Timestamp"),
        )
        frame.attrs.update({"source": "kite_connect", "interval": "day", "adjustment_status": "unadjusted_provider_data",
                            "instrument_token": 123,
                            "raw_response": [{"candles": [["2026-11-27T09:15:00+0530", 100, 102, 99, 101, 50]]}]})
        with tempfile.TemporaryDirectory() as directory:
            normalized, raw, manifest_path = MarketDataRepository(directory).save("INFY", "day", frame)
            self.assertTrue(normalized.exists())
            self.assertTrue(raw.exists())
            self.assertTrue(manifest_path.exists())
            stored = pd.read_csv(normalized)
            self.assertEqual(stored.loc[0, "source"], "kite_connect")
            self.assertEqual(stored.loc[0, "adjustment_status"], "unadjusted_provider_data")
            import json
            manifest = json.loads(manifest_path.read_text())
            self.assertFalse(manifest["backtest_eligible"])
            self.assertEqual(manifest["corporate_actions_status"], "not_verified")
            self.assertEqual(len(manifest["normalized_sha256"]), 64)

    def test_repository_preserves_token_changes_per_bar(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = MarketDataRepository(directory)
            for session, token in (("2026-11-26T03:45:00Z", 111), ("2026-11-27T03:45:00Z", 222)):
                frame = pd.DataFrame(
                    {"Open": [100], "High": [102], "Low": [99], "Close": [101], "Volume": [50]},
                    index=pd.DatetimeIndex([session], name="Timestamp"),
                )
                frame.attrs.update({"instrument_token": token, "retrieved_at_utc": f"{session[:10]}T12:00:00+00:00"})
                repository.save("INFY", "day", frame)
            stored = repository.load("INFY", "day")
            self.assertEqual(stored["instrument_token"].dropna().astype(int).tolist(), [111, 222])
            manifest = repository.load_latest_manifest("INFY", "day")
            self.assertEqual(manifest["instrument_tokens_observed"], ["111", "222"])

    def test_instrument_master_is_archived_as_timestamped_snapshot(self):
        class Provider:
            def get_instruments(self):
                return pd.DataFrame({"exchange": ["NSE"], "tradingsymbol": ["INFY"], "instrument_token": [123]})

        with tempfile.TemporaryDirectory() as directory:
            path = InstrumentMasterService(Provider(), directory).refresh(datetime(2026, 11, 27))
            self.assertTrue(path.exists())
            self.assertIn("20261127T000000000000Z", path.name)

    def test_quality_reports_missing_sessions_and_zero_volume(self):
        frame = pd.DataFrame(
            {"Open": [100], "High": [101], "Low": [99], "Close": [100], "Volume": [0]},
            index=pd.DatetimeIndex(["2026-11-27T09:15:00+05:30"]),
        )
        report = MarketDataQualityService().validate(
            "INFY", frame, ["2026-11-27", "2026-11-30"]
        )
        self.assertEqual(report["missing_sessions"], ["2026-11-30"])
        self.assertEqual(report["zero_volume_rows"], 1)
        self.assertFalse(report["valid"])

    def test_quality_flags_price_jumps_and_volume_spikes(self):
        index = pd.date_range("2026-01-05", periods=12, freq="B", tz="Asia/Kolkata")
        closes = [100] * 11 + [130]
        volumes = [100] * 11 + [1500]
        frame = pd.DataFrame({"Open": closes, "High": [value + 1 for value in closes],
                              "Low": [value - 1 for value in closes], "Close": closes,
                              "Volume": volumes}, index=index)
        report = MarketDataQualityService().validate("INFY", frame)
        self.assertEqual(len(report["price_discontinuities_20pct"]), 1)
        self.assertEqual(len(report["volume_spikes_over_10x_prior_median"]), 1)
        self.assertIsNone(report["session_coverage_valid"])

    def test_session_calendar_includes_special_day_and_rejects_unknown_year(self):
        from nse_calendar import get_expected_nse_sessions
        self.assertIn(date(2020, 11, 14), get_expected_nse_sessions(date(2020, 11, 14), date(2020, 11, 14)))
        self.assertNotIn(date(2020, 11, 16), get_expected_nse_sessions(date(2020, 11, 16), date(2020, 11, 16)))
        self.assertIn(date(2023, 6, 28), get_expected_nse_sessions(date(2023, 6, 28), date(2023, 6, 29)))
        self.assertNotIn(date(2023, 6, 29), get_expected_nse_sessions(date(2023, 6, 28), date(2023, 6, 29)))
        self.assertNotIn(date(2023, 11, 14), get_expected_nse_sessions(date(2023, 11, 14), date(2023, 11, 14)))
        for special in (date(2024, 1, 20), date(2024, 3, 2), date(2024, 5, 18), date(2025, 2, 1)):
            self.assertIn(special, get_expected_nse_sessions(special, special))
        self.assertNotIn(date(2024, 11, 20), get_expected_nse_sessions(date(2024, 11, 20), date(2024, 11, 20)))
        sessions = get_expected_nse_sessions(date(2026, 11, 7), date(2026, 11, 10))
        self.assertIn(date(2026, 11, 8), sessions)
        self.assertIn(date(2026, 2, 1), get_expected_nse_sessions(date(2026, 2, 1), date(2026, 2, 1)))
        self.assertNotIn(date(2026, 1, 15), get_expected_nse_sessions(date(2026, 1, 15), date(2026, 1, 15)))
        self.assertNotIn(date(2024, 1, 22), get_expected_nse_sessions(date(2024, 1, 22), date(2024, 1, 22)))
        self.assertIn(date(2024, 1, 23), get_expected_nse_sessions(date(2024, 1, 22), date(2024, 1, 23)))
        self.assertIn(date(2025, 1, 1), get_expected_nse_sessions(date(2025, 1, 1), date(2025, 1, 1)))
        with self.assertRaisesRegex(ValueError, "CALENDAR_UNAVAILABLE"):
            get_expected_nse_sessions(date(2027, 1, 1), date(2027, 1, 10))


if __name__ == "__main__":
    unittest.main()

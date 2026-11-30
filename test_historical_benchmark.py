import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from historical_benchmark import HistoricalBenchmarkError, HistoricalBenchmarkService


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, price_dates=None, price_values=None):
        self.headers = {}
        self.price_dates = price_dates or ["01 Jan 2021", "04 Jan 2021"]
        self.price_values = price_values or [100, 101]
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url, json, timeout))
        if "getHistoricaldatatabletoString" in url:
            return FakeResponse([{"HistoricalDate": d, "CLOSE": self.price_values[i]} for i, d in enumerate(self.price_dates)])
        return FakeResponse([{"Date": d, "TotalReturnsIndex": 200 + i} for i, d in enumerate(self.price_dates)])


class HistoricalBenchmarkTests(unittest.TestCase):
    def test_fetch_requests_both_official_series_and_checks_matching_dates(self):
        session = FakeSession()
        price, tri = HistoricalBenchmarkService(session).fetch("2021-01-01", "2021-01-31")
        self.assertTrue(price.index.equals(tri.index))
        self.assertEqual(len(session.calls), 2)
        self.assertIn("01/01/2021", session.calls[0][1]["cinfo"])
        self.assertIn("01/31/2021", session.calls[1][1]["cinfo"])

    def test_calendar_mismatch_fails_closed(self):
        service = HistoricalBenchmarkService(FakeSession())
        original = service._fetch
        def mismatched(endpoint, start, end, kind):
            series = original(endpoint, start, end, kind)
            return series.iloc[:-1] if kind == "TRI" else series
        service._fetch = mismatched
        with self.assertRaisesRegex(HistoricalBenchmarkError, "sessions differ"):
            service.fetch("2021-01-01", "2021-01-31")

    def test_nonfinite_benchmark_values_fail_closed(self):
        service = HistoricalBenchmarkService(FakeSession(price_values=[100, float("inf")]))
        with self.assertRaisesRegex(HistoricalBenchmarkError, "invalid values"):
            service.fetch("2021-01-01", "2021-01-31")

    def test_archive_writes_hash_manifest_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "bundle"
            _, manifest = HistoricalBenchmarkService(FakeSession()).archive("2021-01-01", "2021-01-31", target)
            self.assertEqual(manifest["session_count"], 2)
            self.assertEqual(manifest["price_sha256"], hashlib.sha256((target / "nifty50_price.csv").read_bytes()).hexdigest())
            saved = json.loads((target / "benchmark_manifest.json").read_text())
            self.assertFalse(saved["session_calendar_verified"])
            with self.assertRaisesRegex(FileExistsError, "Refusing to overwrite"):
                HistoricalBenchmarkService(FakeSession()).archive("2021-01-01", "2021-01-31", target)

    def test_archive_splits_long_ranges_into_nonoverlapping_bounded_requests(self):
        class ChunkService(HistoricalBenchmarkService):
            def __init__(self):
                self.ranges = []

            def fetch(self, start_date, end_date):
                self.ranges.append((start_date, end_date))
                index = pd.DatetimeIndex([pd.Timestamp(start_date), pd.Timestamp(end_date)])
                return pd.Series([100.0, 101.0], index=index, name="Close"), pd.Series(
                    [200.0, 201.0], index=index, name="Total Return Index"
                )

        service = ChunkService()
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "bundle"
            _, manifest = service.archive("2021-01-01", "2022-01-05", target)
        self.assertGreater(len(service.ranges), 1)
        for start, end in service.ranges:
            self.assertLessEqual((end - start).days, 364)
        for (_, previous_end), (next_start, _) in zip(service.ranges, service.ranges[1:]):
            self.assertEqual(next_start, previous_end + pd.Timedelta(days=1))
        self.assertEqual(len(manifest["request_chunks"]), len(service.ranges))
        self.assertFalse(manifest["session_calendar_verified"])


if __name__ == "__main__":
    unittest.main()

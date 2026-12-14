import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from backend.app.scan_service import load_latest_scan
from nifty100_universe import SOURCE_PAGE_URL, SOURCE_URL, _normalized_csv


class ScanServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.output = self.root / "data" / "screening_results"
        self.output.mkdir(parents=True)
        self.universe_dir = self.root / "data" / "universe"
        self.universe_dir.mkdir(parents=True)
        self.symbols = [f"SYM{index:03d}" for index in range(100)]
        normalized = _normalized_csv(self.symbols)
        raw = ("Symbol,Series\n" + "".join(f"{symbol},EQ\n" for symbol in self.symbols)).encode()
        (self.universe_dir / "source.csv").write_bytes(raw)
        (self.universe_dir / "nifty100_constituents.csv").write_bytes(normalized)
        self.manifest = {
            "schema_version": 1, "index": "NIFTY 100", "expected_constituents": 100,
            "constituent_count": 100, "series": "EQ",
            "source_url": SOURCE_URL, "response_url": SOURCE_URL,
            "source_page_url": SOURCE_PAGE_URL,
            "raw_archive": "source.csv",
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
        }
        (self.universe_dir / "nifty100_manifest.json").write_text(json.dumps(self.manifest))

    def tearDown(self):
        self.temp.cleanup()

    def rows(self, qualified_count=0):
        return [{
            "analysis_date": "2026-11-27", "symbol": symbol,
            "candidate_status": "BREAKOUT_CONFIRMED" if index < qualified_count else "SETUP_WATCH",
            "eligible_for_paper": "true" if index < qualified_count else "false",
            "rank": str(index + 1) if index < qualified_count else "",
        } for index, symbol in enumerate(self.symbols)]

    def write_scan(self, stamp="20261127_100000", rows=None, metadata_updates=None):
        rows = self.rows() if rows is None else rows
        results_name = f"screening_results_{stamp}.csv"
        with (self.output / results_name).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        metadata = {
            "schema_version": 3, "universe_id": "NIFTY100", "universe_count": 100,
            "universe_snapshot_sha256": self.manifest["normalized_sha256"],
            "freshness_status": "FRESH", "expected_session": "2026-11-27",
            "benchmark_date": "2026-11-27",
            "stock_dates": {symbol: "2026-11-27" for symbol in self.symbols},
            "has_analysis_errors": False, "results_file": results_name,
        }
        metadata.update(metadata_updates or {})
        (self.output / f"scan_metadata_{stamp}.json").write_text(json.dumps(metadata))

    def test_no_metadata_never_surfaces_old_csvs(self):
        (self.output / "screening_results_20261127_000000.csv").write_text("symbol\nTEST\n")
        payload = load_latest_scan(self.root, "2026-11-27")
        self.assertEqual(payload["status"], "NO_VALIDATED_SCAN")
        self.assertEqual(payload["candidates"], [])

    def test_fresh_scan_exposes_only_up_to_ten_qualified_stocks(self):
        self.write_scan(rows=self.rows(qualified_count=12))
        payload = load_latest_scan(self.root, "2026-11-27")
        self.assertEqual(payload["status"], "FRESH")
        self.assertEqual(len(payload["candidates"]), 10)
        self.assertTrue(all(row["candidate_status"] == "BREAKOUT_CONFIRMED" for row in payload["candidates"]))

    def test_old_nifty500_scan_does_not_pass_the_new_universe_gate(self):
        self.write_scan(metadata_updates={"schema_version": 1, "universe_id": "NIFTY500"})
        payload = load_latest_scan(self.root, "2026-11-27")
        self.assertEqual(payload["status"], "STALE_OR_PARTIAL_DATA")
        self.assertEqual(payload["candidates"], [])

    def test_stale_latest_run_does_not_fall_back_to_older_fresh_run(self):
        self.write_scan("20261127_090000")
        self.write_scan("20261127_100000", metadata_updates={
            "freshness_status": "PARTIAL_OR_STALE", "benchmark_date": "2026-11-26",
        })
        payload = load_latest_scan(self.root, "2026-11-27")
        self.assertEqual(payload["status"], "STALE_OR_PARTIAL_DATA")
        self.assertEqual(payload["candidates"], [])

    def test_partial_dates_or_changed_universe_hide_all_rows(self):
        dates = {symbol: "2026-11-27" for symbol in self.symbols}
        dates[self.symbols[0]] = "2026-11-26"
        self.write_scan(metadata_updates={"stock_dates": dates})
        self.assertEqual(load_latest_scan(self.root, "2026-11-27")["status"], "STALE_OR_PARTIAL_DATA")

        self.write_scan("20261127_110000", metadata_updates={"universe_snapshot_sha256": "b" * 64})
        self.assertEqual(load_latest_scan(self.root, "2026-11-27")["status"], "STALE_OR_PARTIAL_DATA")


if __name__ == "__main__":
    unittest.main()

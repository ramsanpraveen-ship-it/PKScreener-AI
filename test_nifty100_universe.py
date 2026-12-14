import csv
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from nifty100_universe import (
    EXPECTED_CONSTITUENTS,
    SOURCE_URL,
    _normalized_csv,
    _parse_source,
    load_nifty100_universe,
)


def source_csv(count=EXPECTED_CONSTITUENTS, extra_rows=()):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Company Name", "Symbol", "Series"))
    for index in range(count):
        writer.writerow((f"Company {index}", f"SYM{index:03d}", "EQ"))
    writer.writerows(extra_rows)
    return output.getvalue()


class Nifty100UniverseTests(unittest.TestCase):
    def test_parser_keeps_only_unique_eq_constituents_and_canonicalizes(self):
        symbols = _parse_source(source_csv(extra_rows=(("ETF", "FUND", "BE"),)))
        self.assertEqual(len(symbols), 100)
        self.assertEqual(symbols, sorted(symbols))

    def test_parser_rejects_wrong_count_and_duplicate_eq_symbols(self):
        with self.assertRaisesRegex(ValueError, "Expected 100"):
            _parse_source(source_csv(count=99))
        with self.assertRaisesRegex(ValueError, "Duplicate EQ symbol"):
            _parse_source(source_csv(extra_rows=(("Duplicate", "SYM000", "EQ"),)))

    def test_parser_rejects_missing_columns_and_invalid_symbol(self):
        with self.assertRaisesRegex(ValueError, "Symbol and Series"):
            _parse_source("Symbol,Company Name\nABC,Company\n")
        text = source_csv()
        text = text.replace("SYM000,EQ", "BAD SYMBOL,EQ")
        with self.assertRaisesRegex(ValueError, "Invalid EQ symbol"):
            _parse_source(text)

    def test_loader_verifies_official_source_and_normalized_content_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "constituents.csv"
            manifest_path = root / "manifest.json"
            normalized = _normalized_csv(_parse_source(source_csv()))
            raw = source_csv().encode("utf-8")
            archive = root / "source.csv"
            archive.write_bytes(raw)
            snapshot.write_bytes(normalized)
            manifest_path.write_text(json.dumps({
                "schema_version": 1,
                "index": "NIFTY 100",
                "expected_constituents": 100,
                "constituent_count": 100,
                "series": "EQ",
                "source_url": SOURCE_URL,
                "response_url": SOURCE_URL,
                "source_page_url": "https://betanseapi.nseindia.com/static/products-services/indices-nifty100-index",
                "raw_archive": archive.name,
                "raw_sha256": hashlib.sha256(raw).hexdigest(),
                "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
            }))
            self.assertEqual(load_nifty100_universe(snapshot, manifest_path), _parse_source(source_csv()))
            snapshot.write_text("Symbol,Series\nBAD,EQ\n")
            with self.assertRaisesRegex(ValueError, "does not match"):
                load_nifty100_universe(snapshot, manifest_path)

    def test_loader_fails_closed_without_snapshot_and_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(FileNotFoundError, "Verified Nifty 100 snapshot"):
                load_nifty100_universe(Path(temporary) / "missing.csv", Path(temporary) / "missing.json")


if __name__ == "__main__":
    unittest.main()

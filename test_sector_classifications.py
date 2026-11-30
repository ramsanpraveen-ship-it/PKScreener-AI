import hashlib
import tempfile
import unittest
from pathlib import Path

from sector_classifications import SectorClassificationError, SectorClassificationService


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        return None


class SectorClassificationTests(unittest.TestCase):
    def test_refresh_archives_source_and_current_eq_industry_mapping(self):
        content = (b"Company Name,Industry,Symbol,Series,ISIN Code\n"
                   b"Example Bank,Financial Services,EXBANK,EQ,INE000A01000\n"
                   b"Example ETF,Index Fund,EXETF,EQ,INF000A01000\n"
                   b"Example SME,Technology,EXSME,SM,INE000B01000\n")
        with tempfile.TemporaryDirectory() as directory:
            service = SectorClassificationService(Path(directory), request_get=lambda *a, **kw: FakeResponse(content))
            normalized, manifest_path = service.refresh()
            mappings, manifest = service.load_latest()
            self.assertEqual(set(mappings), {"EXBANK", "EXETF"})
            self.assertEqual(mappings["EXBANK"]["sector"], "Financial Services")
            self.assertEqual(mappings["EXBANK"]["correlation_method"], "nse_indices_industry_proxy_not_empirical_correlation")
            self.assertFalse(manifest["historical_backtest_eligible"])
            self.assertEqual(hashlib.sha256(normalized.read_bytes()).hexdigest(), manifest["normalized_sha256"])
            self.assertEqual(manifest_path.parent, normalized.parent)

    def test_missing_columns_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            service = SectorClassificationService(Path(directory), request_get=lambda *a, **kw: FakeResponse(b"Symbol,Industry\nABC,IT\n"))
            with self.assertRaises(SectorClassificationError):
                service.refresh()

    def test_modified_archive_is_rejected(self):
        content = (b"Company Name,Industry,Symbol,Series,ISIN Code\n"
                   b"Example,IT,ABC,EQ,INE000A01000\n")
        with tempfile.TemporaryDirectory() as directory:
            service = SectorClassificationService(Path(directory), request_get=lambda *a, **kw: FakeResponse(content))
            normalized, _manifest = service.refresh()
            normalized.write_text("corrupt\n")
            with self.assertRaises(SectorClassificationError):
                service.load_latest()


if __name__ == "__main__":
    unittest.main()

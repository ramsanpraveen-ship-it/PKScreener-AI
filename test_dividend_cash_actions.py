import tempfile
import unittest
from pathlib import Path

from dividend_cash_actions import import_dividend_actions, read_dividend_actions_csv


class DividendCashActionTests(unittest.TestCase):
    def test_import_is_idempotent_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            csv_path = root / "actions.csv"
            csv_path.write_text(
                "symbol,ex_date,dividend_per_share,source,source_url\n"
                "INFY,2026-11-30,10,NSE,https://www.nseindia.com/actions.csv\n",
                encoding="utf-8",
            )
            first = import_dividend_actions(csv_path, root / "paper.sqlite3")
            second = import_dividend_actions(csv_path, root / "paper.sqlite3")
            self.assertEqual((first["inserted"], second["inserted"]), (1, 0))
            self.assertEqual(first["coverage_status"], "UNVERIFIED")

    def test_rejects_bad_amount_or_unattributed_action(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "actions.csv"
            path.write_text(
                "symbol,ex_date,dividend_per_share,source,source_url\n"
                "INFY,2026-11-30,nan,NSE,https://www.nseindia.com/actions.csv\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "finite positive"):
                read_dividend_actions_csv(path)
            path.write_text(
                "symbol,ex_date,dividend_per_share,source,source_url\n"
                "INFY,2026-11-30,10,,not-a-url\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "named source"):
                read_dividend_actions_csv(path)


if __name__ == "__main__":
    unittest.main()

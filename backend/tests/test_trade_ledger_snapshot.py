import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy.exc import SQLAlchemyError

from backend.app.main import get_trade_ledger


class TradeLedgerSnapshotTests(unittest.TestCase):
    def test_returns_forward_book_and_legacy_projection_together(self):
        session = MagicMock()
        session.scalars.return_value.all.return_value = []
        factory = MagicMock()
        factory.return_value.__enter__.return_value = session
        forward_book = {"summary": {"open_trades": 2}, "trades": []}
        with patch("backend.app.main.get_forward_book", return_value=forward_book), \
             patch("backend.app.main.SessionLocal", factory), \
             patch("backend.app.main.sync_canonical_trade_ledger", return_value=[{"id": "forward_paper:1"}]) as sync:
            result = get_trade_ledger()
        self.assertEqual(result["forward_book"], forward_book)
        self.assertEqual(result["records"], [{"id": "forward_paper:1"}])
        self.assertTrue(result["legacy_records_refreshed"])
        sync.assert_called_once_with([])

    def test_postgres_outage_keeps_ledger_snapshot_and_forward_book_available(self):
        class BrokenSession:
            def __enter__(self):
                raise SQLAlchemyError("offline")

            def __exit__(self, *_args):
                return False

        retained = [{"id": "legacy_paper_trades:7", "status": "CLOSED"}]
        with patch("backend.app.main.get_forward_book", return_value={"summary": {}, "trades": []}), \
             patch("backend.app.main.SessionLocal", return_value=BrokenSession()), \
             patch("backend.app.main.sync_canonical_trade_ledger", return_value=retained) as sync:
            result = get_trade_ledger()
        self.assertFalse(result["legacy_records_refreshed"])
        self.assertEqual(result["records"], retained)
        sync.assert_called_once_with([])


if __name__ == "__main__":
    unittest.main()

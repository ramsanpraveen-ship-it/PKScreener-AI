import unittest
from datetime import date
from types import SimpleNamespace

from backend.app.trade_ledger import normalize_legacy_records


class LegacyTradeLedgerTests(unittest.TestCase):
    def test_manual_stores_map_without_fabricating_net_pnl_or_mutating_records(self):
        paper = SimpleNamespace(id=7, symbol="INFY", quantity=3, entry_price=100.0,
            stop_loss=90.0, target_price=120.0, opened_on=date(2026, 1, 2),
            status="CLOSED", exit_price=110.0, closed_on=date(2026, 1, 8))
        position = SimpleNamespace(id=7, symbol="TCS", quantity=2, entry_price=200.0,
            stop_loss=180.0, target_price=None, opened_on=date(2026, 1, 5),
            status="OPEN", exit_price=None, closed_on=None)
        duplicate_position = SimpleNamespace(id=8, symbol="INFY", quantity=3, entry_price=100.0,
            stop_loss=90.0, target_price=120.0, opened_on=date(2026, 1, 2),
            status="CLOSED", exit_price=109.0, closed_on=date(2026, 1, 8))
        rows = normalize_legacy_records([paper], [position, duplicate_position])
        closed = next(row for row in rows if row["id"] == "legacy_paper_trades:7")
        opened = next(row for row in rows if row["id"] == "legacy_portfolio_positions:7")
        self.assertEqual(closed["id"], "legacy_paper_trades:7")
        self.assertEqual(closed["gross_pnl_before_costs"], 30.0)
        self.assertIsNone(closed["net_pnl"])
        self.assertIsNone(closed["fees"])
        self.assertEqual(closed["accounting_basis"], "GROSS_BEFORE_COSTS")
        self.assertEqual(opened["status"], "OPEN")
        self.assertIsNone(opened["gross_pnl_before_costs"])
        self.assertIsNone(opened["actual_risk"])
        self.assertEqual(paper.status, "CLOSED")
        self.assertEqual(position.status, "OPEN")
        self.assertEqual(len(rows), 3)
        self.assertTrue(closed["possible_duplicate_across_legacy_stores"])
        self.assertEqual(closed["possible_duplicate_ids"], ["legacy_portfolio_positions:8"])
        self.assertEqual(closed["duplicate_conflict_fields"], ["exit_price"])
        duplicate = next(row for row in rows if row["id"] == "legacy_portfolio_positions:8")
        self.assertTrue(duplicate["possible_duplicate_across_legacy_stores"])
        self.assertEqual(duplicate["duplicate_conflict_fields"], ["exit_price"])


if __name__ == "__main__":
    unittest.main()

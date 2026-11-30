import unittest

from nifty500_membership import membership_on_as_of, validate_membership_events


class Nifty500MembershipTests(unittest.TestCase):
    def test_reverses_inclusions_and_exclusions_by_effective_date(self):
        events = [
            {"symbol": "NEW", "effective_date": "2025-09-30", "action": "INCLUDE",
             "source_url": "https://www.niftyindices.com/Press_Release/review.pdf"},
            {"symbol": "OLD", "effective_date": "2025-09-30", "action": "EXCLUDE",
             "source_url": "https://www.niftyindices.com/Press_Release/review.pdf"},
        ]
        current = {"NEW", "BASE"}
        self.assertEqual(membership_on_as_of(current, events, "2025-09-29"), {"OLD", "BASE"})
        self.assertEqual(membership_on_as_of(current, events, "2025-09-30"), current)

    def test_reverses_multiple_changes_in_descending_effective_date_order(self):
        events = [
            {"symbol": "X", "effective_date": "2024-09-30", "action": "EXCLUDE",
             "source_url": "https://www.niftyindices.com/Press_Release/old.pdf"},
            {"symbol": "X", "effective_date": "2025-09-30", "action": "INCLUDE",
             "source_url": "https://www.niftyindices.com/Press_Release/new.pdf"},
        ]
        self.assertEqual(membership_on_as_of({"X"}, events, "2024-09-29"), {"X"})
        self.assertEqual(membership_on_as_of({"X"}, events, "2025-01-01"), set())

    def test_invalid_or_unattributed_events_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "official NSE Indices"):
            validate_membership_events([{"symbol": "X", "effective_date": "2025-09-30",
                                         "action": "INCLUDE", "source_url": "https://example.com/source"}])
        with self.assertRaisesRegex(ValueError, "Duplicate membership event"):
            validate_membership_events([
                {"symbol": "X", "effective_date": "2025-09-30", "action": "INCLUDE", "source_url": "https://www.niftyindices.com/a"},
                {"symbol": "X", "effective_date": "2025-09-30", "action": "EXCLUDE", "source_url": "https://www.niftyindices.com/b"},
            ])


if __name__ == "__main__":
    unittest.main()

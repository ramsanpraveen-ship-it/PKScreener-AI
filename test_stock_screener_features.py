import unittest

from stock_screener import rank_results


def feature_snapshot():
    return {
        "status": "MEASURED", "as_of": "2026-11-30",
        "trend": {"conditions_passed": 8, "total_conditions": 9},
        "vcp": {
            "depths_strictly_decreasing": True, "higher_lows": True,
            "newest_to_oldest_contraction_atr_ratio": 0.8,
            "average_contraction_volume_ratio": 0.6, "base_duration_sessions": 60,
        },
        "relative_strength_features": {},
        "breakout_features": {
            "relative_volume_20d": 1.8, "breakout_close_position": 0.82,
            "extension_from_pivot_pct": 1.5, "overhead_resistance_distance_pct": 6,
            "average_traded_value_20d": 600_000_000,
        },
        "sector_classification": None, "correlation_group": None,
    }


class StockScreenerFeatureTests(unittest.TestCase):
    def test_current_scan_rank_is_explicitly_cross_sectional_and_feature_snapshot_is_saved(self):
        rows = [
            {"symbol": "A", "analysis_date": "2026-11-30", "candidate_status": "BREAKOUT_CONFIRMED",
             "relative_strength": 10, "trend_conditions_passed": 8, "research_features": feature_snapshot(),
             "market_regime": "BULLISH"},
            {"symbol": "B", "analysis_date": "2026-11-30", "candidate_status": "SETUP_WATCH",
             "relative_strength": 0, "trend_conditions_passed": 7, "research_features": feature_snapshot(),
             "market_regime": "BULLISH"},
            {"symbol": "C", "analysis_date": "2026-11-30", "candidate_status": "NOT_QUALIFIED",
             "relative_strength": -10, "trend_conditions_passed": 6, "research_features": feature_snapshot(),
             "market_regime": "BULLISH"},
        ]
        ranked = rank_results(rows, {"A": {"sector": "IT", "industry": "Software",
                                           "correlation_group": "INDUSTRY:SOFTWARE",
                                           "correlation_method": "industry_proxy"}},
                              {"as_of_date": "2026-11-30", "normalized_sha256": "abc123"})
        by_symbol = {row["symbol"]: row for row in ranked}
        self.assertEqual(by_symbol["A"]["relative_strength_percentile"], 83.33)
        self.assertEqual(by_symbol["B"]["relative_strength_rank_universe_count"], 3)
        self.assertEqual(by_symbol["A"]["setup_quality_status"], "COMPLETE")
        self.assertIn('"strategy_version":"baseline_v1"', by_symbol["A"]["feature_snapshot_json"])
        self.assertEqual(by_symbol["A"]["sector_classification"], "IT")
        self.assertEqual(by_symbol["A"]["correlation_method"], "industry_proxy")
        self.assertIsNone(by_symbol["B"]["sector_classification"])

    def test_tied_rs_uses_midrank(self):
        rows = [{"symbol": x, "candidate_status": "NOT_QUALIFIED", "relative_strength": 1,
                 "trend_conditions_passed": 0, "research_features": {}}
                for x in ("A", "B")]
        ranked = rank_results(rows)
        self.assertEqual([row["relative_strength_percentile"] for row in ranked], [50, 50])
        self.assertTrue(all(row["setup_quality_status"] == "INCOMPLETE" for row in ranked))

    def test_only_top_ten_confirmed_candidates_are_eligible(self):
        rows = [{
            "symbol": f"S{index:03d}", "analysis_date": "2026-11-30",
            "candidate_status": "BREAKOUT_CONFIRMED", "relative_strength": index,
            "trend_conditions_passed": 8, "planned_quantity": 1,
            "minimum_net_reward_risk_pass": True,
            "research_features": feature_snapshot(),
        } for index in range(12)]
        ranked = rank_results(rows)
        eligible = [row for row in ranked if row["eligible_for_paper"]]
        self.assertEqual(len(eligible), 10)
        self.assertEqual([row["rank"] for row in eligible], list(range(1, 11)))
        self.assertEqual(eligible[0]["symbol"], "S011")
        self.assertFalse(next(row for row in ranked if row["symbol"] == "S001")["eligible_for_paper"])


if __name__ == "__main__":
    unittest.main()

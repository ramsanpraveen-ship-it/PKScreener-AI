import unittest

from trade_economics import calculate_net_reward_risk_for_fill, calculate_trade_plan


class TradeEconomicsTests(unittest.TestCase):
    def test_cost_adjusted_two_gross_r_target_fails_two_net_r_minimum(self):
        plan = calculate_trade_plan(100, 95, 110, "2026-11-27", "BREAKOUT_CONFIRMED")
        self.assertLess(plan["expected_net_reward_risk"], 2.0)
        self.assertFalse(plan["minimum_net_reward_risk_pass"])
        self.assertFalse(plan["eligible_for_paper"])
        self.assertGreater(plan["risk_per_share_after_costs"], 5)

    def test_net_rr_sizing_uses_costs_and_position_cap(self):
        plan = calculate_trade_plan(100, 95, 112, "2026-11-27", "BREAKOUT_CONFIRMED")
        self.assertGreaterEqual(plan["expected_net_reward_risk"], 2.0)
        self.assertTrue(plan["eligible_for_paper"])
        self.assertGreater(plan["planned_quantity"], 0)
        self.assertLessEqual(plan["capital_allocation"], 20_000)
        self.assertEqual(plan["entry_trigger_status"], "NEXT_SESSION_LIMIT_PENDING")
        self.assertEqual(plan["estimated_entry_fill"], 100.0)
        self.assertEqual(plan["entry_range_high"], 100.0)

    def test_unconfirmed_and_invalid_prices_cannot_qualify(self):
        watching = calculate_trade_plan(100, 95, 112, "2026-11-27", "SETUP_WATCH")
        invalid = calculate_trade_plan(100, 101, 112, "2026-11-27", "BREAKOUT_CONFIRMED")
        self.assertFalse(watching["eligible_for_paper"])
        self.assertEqual(watching["entry_trigger_status"], "WAITING_FOR_BREAKOUT")
        self.assertFalse(invalid["eligible_for_paper"])
        self.assertIsNone(invalid["expected_net_reward_risk"])

    def test_limit_plan_does_not_model_impossible_above_limit_entry(self):
        signal_plan = calculate_trade_plan(100, 95, 112, "2026-11-27", "BREAKOUT_CONFIRMED")
        self.assertTrue(signal_plan["eligible_for_paper"])
        self.assertLessEqual(signal_plan["estimated_entry_fill"], signal_plan["entry_range_high"])


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

from adaptive_risk import (
    AdaptiveRiskConfig, calculate_actual_fill_risk, calculate_adaptive_trade_plan,
    load_config, save_config,
)


class AdaptiveRiskTests(unittest.TestCase):
    def setUp(self):
        self.config = AdaptiveRiskConfig()
        self.candidate = {
            "symbol": "INFY", "vcp_pass": True, "relative_strength_pass": True,
            "breakout_confirmed": True, "liquidity_pass": True,
            "setup_quality_score": 88, "relative_strength_percentile": 90,
            "market_regime": "BULLISH", "exceptional_checks_pass": True,
            "entry_price": 100, "stop_loss": 96, "target_price": 110,
            "entry_trigger": "Daily close above pivot", "stop_reason": "Structural swing low",
            "target_reason": "Resistance and measured move", "sector": "IT",
            "correlation_group": "TECH", "average_daily_volume": 100_000,
            "invalidation_conditions": ["Close below stop"],
        }
        self.account = {"equity": 100_000, "deployed_capital": 0,
                        "available_cash": 100_000, "aggregate_open_risk": 0}

    def test_exceptional_tier_sizes_with_costs_liquidity_and_stress(self):
        result = calculate_adaptive_trade_plan(self.candidate, self.account, config=self.config)
        self.assertTrue(result["approved"])
        self.assertEqual(result["risk_tier"], "EXCEPTIONAL")
        self.assertEqual(result["risk_pct"], 0.75)
        self.assertLessEqual(result["quantity"], 250)
        self.assertGreater(result["risk_per_share_including_costs"], 4)
        self.assertGreater(result["stress_loss_at_gap_stop"], result["risk_budget"])
        self.assertFalse(result["live_orders_enabled"])
        self.assertEqual(len(result["risk_config_sha256"]), 64)

    def test_neutral_regime_caps_risk_at_standard(self):
        self.candidate["market_regime"] = "NEUTRAL"
        result = calculate_adaptive_trade_plan(self.candidate, self.account, config=self.config)
        self.assertTrue(result["approved"])
        self.assertEqual(result["risk_tier"], "STANDARD")
        self.assertEqual(result["risk_budget"], 500)

    def test_bearish_regime_and_missing_quality_inputs_fail_closed(self):
        self.candidate["market_regime"] = "BEARISH"
        self.assertFalse(calculate_adaptive_trade_plan(self.candidate, self.account)["approved"])
        self.candidate["market_regime"] = "BULLISH"
        self.candidate.pop("sector")
        self.assertFalse(calculate_adaptive_trade_plan(self.candidate, self.account)["approved"])

    def test_aggregate_risk_sector_correlation_and_cash_limits_apply(self):
        self.account["aggregate_open_risk"] = 250
        positions = [{"risk": 250, "market_value": 10_000, "sector": "BANKS", "correlation_group": "FINANCE"}]
        result = calculate_adaptive_trade_plan(self.candidate, self.account, positions, self.config)
        self.assertTrue(result["approved"])
        self.assertEqual(result["risk_budget"], 750)
        positions[0]["sector"] = "IT"
        rejected = calculate_adaptive_trade_plan(self.candidate, self.account, positions, self.config)
        self.assertFalse(rejected["approved"])
        self.assertIn("sector", rejected["reason"])

    def test_unrealistic_net_reward_risk_rejects_without_moving_target(self):
        self.candidate["target_price"] = 108
        result = calculate_adaptive_trade_plan(self.candidate, self.account, config=self.config)
        self.assertFalse(result["approved"])
        self.assertIn("reward-to-risk", result["reason"])

    def test_config_round_trip_and_invalid_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = save_config(self.config, Path(directory) / "risk.json")
            self.assertEqual(load_config(path), self.config)
            self.assertEqual(json.loads(path.read_text())["version"], "adaptive_risk_v1")
        with self.assertRaises(ValueError):
            AdaptiveRiskConfig(exceptional_risk_pct=1.0).validate()
        with self.assertRaises(ValueError):
            AdaptiveRiskConfig(allow_live_orders=True).validate()
        with self.assertRaises(ValueError):
            AdaptiveRiskConfig(automatic_paper_trading_enabled="false").validate()
        with self.assertRaises(ValueError):
            AdaptiveRiskConfig(maximum_holding_sessions=21).validate()
        with self.assertRaises(ValueError):
            AdaptiveRiskConfig(minimum_holding_sessions=1).validate()

    def test_current_equity_and_malformed_score_are_required(self):
        self.account.pop("equity")
        self.assertFalse(calculate_adaptive_trade_plan(self.candidate, self.account)["approved"])
        self.account["equity"] = 100_000
        self.candidate["setup_quality_score"] = float("nan")
        self.assertFalse(calculate_adaptive_trade_plan(self.candidate, self.account)["approved"])

    def test_actual_fill_recalculates_risk_and_never_widens_stop(self):
        within = calculate_actual_fill_risk(100, 96, 100, 500, self.config)
        self.assertTrue(within["allowed_to_open"])
        self.assertFalse(within["stop_widened"])
        breach = calculate_actual_fill_risk(101, 96, 130, 500, self.config)
        self.assertFalse(breach["allowed_to_open"])
        self.assertEqual(breach["status"], "RISK_BUDGET_BREACH")
        self.assertIn("cancel", breach["reason"])


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from fastapi import HTTPException

from adaptive_risk import AdaptiveRiskConfig
from backend.app.main import update_forward_paper_risk_config


class PaperRiskConfigApiTests(unittest.TestCase):
    def test_updates_are_validated_saved_and_audited(self):
        config = AdaptiveRiskConfig().validate()
        with patch("backend.app.main.load_adaptive_risk_config", return_value=config), \
             patch("backend.app.main.save_adaptive_risk_config") as save, \
             patch("backend.app.main.log_risk_config_change") as audit:
            result = update_forward_paper_risk_config({"daily_loss_limit_pct": 1.5, "max_entries_per_day": 2,
                                                       "automatic_paper_trading_enabled": False})
        self.assertEqual(result["daily_loss_limit_pct"], 1.5)
        self.assertEqual(result["max_entries_per_day"], 2)
        self.assertFalse(result["automatic_paper_trading_enabled"])
        self.assertFalse(result["allow_live_orders"])
        save.assert_called_once()
        audit.assert_called_once()

    def test_invalid_limits_and_live_order_activation_are_rejected(self):
        config = AdaptiveRiskConfig().validate()
        with patch("backend.app.main.load_adaptive_risk_config", return_value=config):
            with self.assertRaises(HTTPException) as invalid:
                update_forward_paper_risk_config({"daily_loss_limit_pct": 0})
            with self.assertRaises(HTTPException) as live:
                update_forward_paper_risk_config({"allow_live_orders": True})
            with self.assertRaises(HTTPException) as long_horizon:
                update_forward_paper_risk_config({"maximum_holding_sessions": 21})
        self.assertEqual(invalid.exception.status_code, 422)
        self.assertEqual(live.exception.status_code, 422)
        self.assertEqual(long_horizon.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()

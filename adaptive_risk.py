"""Independent, deterministic adaptive risk planner for research and paper use.

This module intentionally does not replace the frozen baseline risk path. It
requires explicit setup and portfolio evidence and returns a complete sizing
record that callers can persist with the trade.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any


CONFIG_VERSION = "adaptive_risk_v1"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "adaptive_risk_config.json"


@dataclass(frozen=True)
class AdaptiveRiskConfig:
    starting_capital: float = 100_000.0
    max_deployment: float = 60_000.0
    max_positions: int = 3
    max_position_value: float = 20_000.0
    reduced_risk_pct: float = 0.25
    standard_risk_pct: float = 0.50
    exceptional_risk_pct: float = 0.75
    max_risk_per_trade_pct: float = 0.75
    max_aggregate_open_risk_pct: float = 1.50
    daily_loss_limit_pct: float = 2.0
    max_drawdown_limit_pct: float = 10.0
    max_entries_per_day: int = 3
    minimum_net_reward_risk: float = 2.0
    minimum_holding_sessions: int = 2
    maximum_holding_sessions: int = 20
    slippage_bps_per_side: float = 5.0
    buy_cost_rate: float = 0.001
    sell_cost_rate: float = 0.001
    maximum_volume_participation_pct: float = 1.0
    maximum_sector_positions: int = 1
    maximum_correlation_group_positions: int = 1
    gap_stress_pct: float = 2.0
    minimum_setup_quality_score: float = 50.0
    exceptional_score_minimum: float = 85.0
    standard_score_minimum: float = 65.0
    require_sector_classification: bool = True
    require_correlation_group: bool = True
    automatic_paper_trading_enabled: bool = True
    allow_live_orders: bool = False
    paper_trading_only: bool = True
    require_manual_approval: bool = False

    def validate(self) -> "AdaptiveRiskConfig":
        numeric_positive = (
            "starting_capital", "max_deployment", "max_position_value",
            "minimum_net_reward_risk", "maximum_volume_participation_pct",
            "gap_stress_pct", "standard_score_minimum", "exceptional_score_minimum",
            "minimum_setup_quality_score",
            "daily_loss_limit_pct", "max_drawdown_limit_pct",
        )
        for name in numeric_positive:
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"{name} must be a finite positive number")
        pct_values = (
            "reduced_risk_pct", "standard_risk_pct", "exceptional_risk_pct",
            "max_risk_per_trade_pct", "max_aggregate_open_risk_pct",
            "maximum_volume_participation_pct", "gap_stress_pct",
            "daily_loss_limit_pct", "max_drawdown_limit_pct",
        )
        for name in pct_values:
            value = float(getattr(self, name))
            if not math.isfinite(value) or not 0 < value <= 100:
                raise ValueError(f"{name} must be greater than 0 and at most 100 percent")
        if not (self.reduced_risk_pct <= self.standard_risk_pct <= self.exceptional_risk_pct
                <= self.max_risk_per_trade_pct):
            raise ValueError("risk tiers must be ordered and capped by max_risk_per_trade_pct")
        if self.max_aggregate_open_risk_pct < self.max_risk_per_trade_pct:
            raise ValueError("aggregate open risk must allow at least one maximum-sized trade")
        if self.max_deployment > self.starting_capital or self.max_position_value > self.max_deployment:
            raise ValueError("deployment and position limits cannot exceed starting capital/deployment")
        if self.max_positions < 1 or self.maximum_sector_positions < 1 or self.maximum_correlation_group_positions < 1:
            raise ValueError("position limits must be positive integers")
        if isinstance(self.max_entries_per_day, bool) or not isinstance(self.max_entries_per_day, int) or self.max_entries_per_day < 1:
            raise ValueError("max_entries_per_day must be a positive integer")
        if (self.minimum_holding_sessions < 2 or self.maximum_holding_sessions < self.minimum_holding_sessions
                or self.maximum_holding_sessions > 20):
            raise ValueError("swing holding limits must be between 2 and 20 sessions")
        if not math.isfinite(self.slippage_bps_per_side) or self.slippage_bps_per_side < 0:
            raise ValueError("slippage_bps_per_side must be finite and nonnegative")
        for name in ("buy_cost_rate", "sell_cost_rate"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0 or value >= 1:
                raise ValueError(f"{name} must be finite and between 0 and 1")
        if self.exceptional_score_minimum <= self.standard_score_minimum:
            raise ValueError("exceptional score threshold must exceed standard threshold")
        if not isinstance(self.require_manual_approval, bool):
            raise ValueError("require_manual_approval must be a boolean")
        if not isinstance(self.automatic_paper_trading_enabled, bool):
            raise ValueError("automatic_paper_trading_enabled must be a boolean")
        if self.allow_live_orders or not self.paper_trading_only:
            raise ValueError("adaptive risk config must remain paper-only with no live orders")
        return self

    def to_dict(self) -> dict[str, Any]:
        return {"version": CONFIG_VERSION, **asdict(self)}

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def save_config(config: AdaptiveRiskConfig, path: str | Path = DEFAULT_CONFIG_PATH) -> Path:
    config.validate()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(config.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return target


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> AdaptiveRiskConfig:
    source = Path(path)
    if not source.exists():
        return AdaptiveRiskConfig().validate()
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("version") != CONFIG_VERSION:
        raise ValueError("Unsupported adaptive risk configuration version")
    known = set(AdaptiveRiskConfig.__dataclass_fields__)
    if set(payload) - {"version"} - known:
        raise ValueError("Adaptive risk configuration contains unknown fields")
    config = AdaptiveRiskConfig(**{key: value for key, value in payload.items() if key != "version"})
    return config.validate()


def _finite(value, name, minimum=None):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be finite") from error
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        raise ValueError(f"{name} is outside its valid range")
    return result


def reject(reason: str, config: AdaptiveRiskConfig) -> dict[str, Any]:
    return {
        "approved": False, "status": "REJECTED", "reason": reason,
        "quantity": 0, "strategy_version": CONFIG_VERSION,
        "risk_config": config.to_dict(), "risk_config_sha256": config.fingerprint,
        "live_orders_enabled": False,
    }


def _select_tier(candidate: dict, config: AdaptiveRiskConfig) -> tuple[str, float] | None:
    required_checks = ("vcp_pass", "relative_strength_pass", "breakout_confirmed", "liquidity_pass")
    if any(candidate.get(key) is not True for key in required_checks):
        return None
    regime = str(candidate.get("market_regime", "")).upper()
    if regime not in {"BULLISH", "NEUTRAL", "BEARISH"} or regime == "BEARISH":
        return None
    score = _finite(candidate.get("setup_quality_score"), "setup_quality_score")
    if score < config.minimum_setup_quality_score or score > 100:
        return None
    rs = _finite(candidate.get("relative_strength_percentile"), "relative_strength_percentile", 0)
    if rs > 100:
        return None
    if (score >= config.exceptional_score_minimum and rs >= 80 and regime == "BULLISH"
            and candidate.get("exceptional_checks_pass") is True):
        return "EXCEPTIONAL", config.exceptional_risk_pct
    if score >= config.standard_score_minimum and regime in {"BULLISH", "NEUTRAL"}:
        return "STANDARD", config.standard_risk_pct
    return "REDUCED", config.reduced_risk_pct


def calculate_adaptive_trade_plan(
    candidate: dict,
    account: dict,
    open_positions: list[dict] | None = None,
    config: AdaptiveRiskConfig | None = None,
) -> dict[str, Any]:
    """Return a constrained, cost-aware plan or a reasoned fail-closed rejection.

    `account.equity` must be current account equity. Open position records need
    `risk`, `market_value`, `sector`, and `correlation_group` to enforce exposure.
    Candidate sector/correlation data and 20-session average volume are required
    by default; unavailable classifications never silently pass the gates.
    """
    config = (config or AdaptiveRiskConfig()).validate()
    if not isinstance(candidate, dict) or not isinstance(account, dict):
        raise ValueError("candidate and account must be dictionaries")
    try:
        tier = _select_tier(candidate, config)
    except ValueError as error:
        return reject(str(error), config)
    if tier is None:
        return reject("Required setup checks, supported market regime, or risk-tier evidence is missing", config)
    tier_name, tier_pct = tier
    required_candidate = ("entry_price", "stop_loss", "target_price", "sector", "correlation_group",
                         "average_daily_volume", "entry_trigger", "stop_reason", "target_reason")
    if any(candidate.get(key) in (None, "") for key in required_candidate):
        return reject("Entry, structural stop, realistic target, sector, correlation, and liquidity inputs are required", config)
    sector = str(candidate["sector"]).strip().upper()
    group = str(candidate["correlation_group"]).strip().upper()
    if (config.require_sector_classification and not sector) or (config.require_correlation_group and not group):
        return reject("Sector and correlation classification are unavailable", config)
    if not sector or not group:
        return reject("Sector and correlation classifications must be nonempty", config)
    try:
        equity = _finite(account.get("equity"), "current equity", 0.01)
        deployed = _finite(account.get("deployed_capital"), "deployed capital", 0)
        available_cash = _finite(account.get("available_cash"), "available cash", 0)
        aggregate_open_risk = _finite(account.get("aggregate_open_risk"), "aggregate open risk", 0)
        entry = _finite(candidate.get("entry_price"), "entry price", 0.01)
        stop = _finite(candidate.get("stop_loss"), "stop loss", 0.01)
        target = _finite(candidate.get("target_price"), "target price", 0.01)
        average_volume = _finite(candidate.get("average_daily_volume"), "average daily volume", 0.01)
    except ValueError as error:
        return reject(str(error), config)
    if not (stop < entry < target):
        return reject("Require a long entry above the structural stop and below a market-supported target", config)
    positions = open_positions or []
    if not isinstance(positions, list):
        return reject("Open positions must be supplied as a list", config)
    if len(positions) >= config.max_positions:
        return reject("Maximum open positions reached", config)
    if any(not isinstance(position, dict) or not {"risk", "market_value", "sector", "correlation_group"}.issubset(position)
           for position in positions):
        return reject("Open-position risk, value, sector, or correlation records are incomplete", config)
    if sum(str(p["sector"]).upper() == sector for p in positions) >= config.maximum_sector_positions:
        return reject("Maximum sector exposure reached", config)
    if sum(str(p["correlation_group"]).upper() == group for p in positions) >= config.maximum_correlation_group_positions:
        return reject("Maximum correlated exposure reached", config)
    try:
        if any(_finite(p["risk"], "open position risk", 0) < 0 or _finite(p["market_value"], "open market value", 0) < 0 for p in positions):
            return reject("Open-position exposure cannot be negative", config)
    except ValueError as error:
        return reject(str(error), config)
    measured_risk = sum(float(p["risk"]) for p in positions)
    if abs(measured_risk - aggregate_open_risk) > max(1.0, 0.001 * equity):
        return reject("Account aggregate risk does not reconcile to open-position records", config)
    risk_cap = min(equity * config.max_risk_per_trade_pct / 100, equity * tier_pct / 100)
    aggregate_cap = equity * config.max_aggregate_open_risk_pct / 100
    risk_budget = min(risk_cap, max(0.0, aggregate_cap - aggregate_open_risk))
    deployment_cap = min(config.max_deployment, equity)
    deployed_value = sum(float(p["market_value"]) for p in positions)
    deploy_capacity = min(deployment_cap - max(deployed, deployed_value), available_cash)
    if risk_budget <= 0 or deploy_capacity <= 0:
        return reject("No remaining aggregate-risk, cash, or deployment capacity", config)
    slippage = config.slippage_bps_per_side / 10_000
    risk_per_share = entry * (1 + slippage + config.buy_cost_rate) - stop * (1 - slippage - config.sell_cost_rate)
    reward_per_share = target * (1 - slippage - config.sell_cost_rate) - entry * (1 + slippage + config.buy_cost_rate)
    if risk_per_share <= 0 or reward_per_share <= 0:
        return reject("Estimated costs make the trade risk or reward invalid", config)
    net_rr = reward_per_share / risk_per_share
    if net_rr < config.minimum_net_reward_risk:
        return reject("Market-supported target does not meet minimum net reward-to-risk", config)
    quantity_by_risk = math.floor(risk_budget / risk_per_share)
    allocation_limit = min(config.max_position_value, deploy_capacity)
    quantity_by_allocation = math.floor(allocation_limit / (entry * (1 + slippage + config.buy_cost_rate)))
    quantity_by_liquidity = math.floor(average_volume * config.maximum_volume_participation_pct / 100)
    quantity = min(quantity_by_risk, quantity_by_allocation, quantity_by_liquidity)
    if quantity <= 0:
        return reject("Risk, capital, or liquidity limits cannot fund one share", config)
    investment = quantity * entry * (1 + slippage + config.buy_cost_rate)
    actual_risk = quantity * risk_per_share
    estimated_charges = quantity * entry * config.buy_cost_rate + quantity * target * config.sell_cost_rate
    stress_stop = stop * (1 - config.gap_stress_pct / 100)
    stress_risk_per_share = entry * (1 + slippage + config.buy_cost_rate) - stress_stop * (1 - slippage - config.sell_cost_rate)
    stress_loss = quantity * max(0.0, stress_risk_per_share)
    if actual_risk > risk_budget + 1e-9 or investment > allocation_limit + 1e-9:
        raise ArithmeticError("Adaptive sizing exceeded a configured risk or allocation limit")
    return {
        "approved": True, "status": "SIZED", "reason": None,
        "strategy_version": CONFIG_VERSION, "symbol": candidate.get("symbol"),
        "risk_tier": tier_name, "risk_pct": tier_pct,
        "entry_trigger": candidate.get("entry_trigger"), "entry_price": round(entry, 4),
        "stop_loss": round(stop, 4), "stop_reason": candidate.get("stop_reason"),
        "target_price": round(target, 4), "target_reason": candidate.get("target_reason"),
        "gross_reward_risk": round((target - entry) / (entry - stop), 4),
        "net_reward_risk": round(net_rr, 4), "risk_budget": round(risk_budget, 2),
        "risk_per_share_including_costs": round(risk_per_share, 6),
        "quantity": int(quantity), "capital_allocation": round(investment, 2),
        "estimated_charges": round(estimated_charges, 2),
        "slippage_bps_per_side": config.slippage_bps_per_side,
        "setup_quality_score": _finite(candidate["setup_quality_score"], "setup quality score"),
        "market_regime": str(candidate["market_regime"]).upper(),
        "sector": sector, "correlation_group": group,
        "invalidation_conditions": candidate.get("invalidation_conditions", []),
        "stress_gap_pct": config.gap_stress_pct,
        "stress_loss_at_gap_stop": round(stress_loss, 2),
        "minimum_holding_sessions": config.minimum_holding_sessions,
        "maximum_holding_sessions": config.maximum_holding_sessions,
        "risk_config": config.to_dict(), "risk_config_sha256": config.fingerprint,
        "manual_approval_required": config.require_manual_approval,
        "live_orders_enabled": False,
    }


def calculate_actual_fill_risk(fill_price: float, stop_loss: float, quantity: int,
                               planned_risk_budget: float,
                               config: AdaptiveRiskConfig | None = None) -> dict[str, Any]:
    """Recalculate cost-adjusted exposure at the actual simulated fill.

    A worse fill that breaks the saved budget is rejected for paper entry. The
    function never widens a stop to make the new fill appear acceptable.
    """
    config = (config or AdaptiveRiskConfig()).validate()
    try:
        fill = _finite(fill_price, "actual fill price", 0.01)
        stop = _finite(stop_loss, "structural stop", 0.01)
        budget = _finite(planned_risk_budget, "planned risk budget", 0)
    except ValueError as error:
        return {"allowed_to_open": False, "status": "INVALID_FILL", "reason": str(error),
                "quantity": 0, "live_orders_enabled": False}
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0 or stop >= fill:
        return {"allowed_to_open": False, "status": "INVALID_FILL", "reason": "Fill, stop, or quantity is invalid",
                "quantity": 0, "live_orders_enabled": False}
    slip = config.slippage_bps_per_side / 10_000
    per_share = fill * (1 + config.buy_cost_rate) - stop * (1 - slip - config.sell_cost_rate)
    actual_risk = max(0.0, per_share * quantity)
    stress_stop = stop * (1 - config.gap_stress_pct / 100)
    stress_per_share = fill * (1 + config.buy_cost_rate) - stress_stop * (1 - slip - config.sell_cost_rate)
    stress_risk = max(0.0, stress_per_share * quantity)
    within_budget = actual_risk <= budget + 1e-9
    return {
        "allowed_to_open": within_budget,
        "status": "FILL_WITHIN_BUDGET" if within_budget else "RISK_BUDGET_BREACH",
        "reason": None if within_budget else "Actual fill exceeds the saved planned risk budget; cancel the paper entry",
        "actual_fill_price": round(fill, 4), "structural_stop": round(stop, 4),
        "quantity": quantity, "actual_risk_including_costs": round(actual_risk, 2),
        "planned_risk_budget": round(budget, 2), "stress_gap_pct": config.gap_stress_pct,
        "stress_loss_at_gap_stop": round(stress_risk, 2),
        "stop_widened": False, "live_orders_enabled": False,
    }

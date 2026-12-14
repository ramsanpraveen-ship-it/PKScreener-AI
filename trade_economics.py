"""Signal-close paper trade estimates using the backtest cost assumptions."""

import math

import pandas as pd

from backtest_engine import BacktestConfig, _fee_rate
from risk_manager import MAX_POSITION_VALUE, MAX_RISK_PER_TRADE


SLIPPAGE_BPS_PER_SIDE = 5.0
MIN_NET_REWARD_RISK = 2.0


def _finite_positive(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def calculate_net_reward_risk_for_fill(entry_fill, stop_loss, target_price, day, config=None):
    """Estimate net risk/reward for an already slipped entry fill price."""
    entry = _finite_positive(entry_fill)
    stop = _finite_positive(stop_loss)
    target = _finite_positive(target_price)
    if not all((entry, stop, target)) or not stop < entry < target:
        return None
    config = config or BacktestConfig(slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE)
    slip = config.slippage_bps_per_side / 10_000
    buy_rate = _fee_rate(pd.Timestamp(day), "buy", config)
    sell_rate = _fee_rate(pd.Timestamp(day), "sell", config)
    entry_outlay = entry * (1 + buy_rate)
    stop_proceeds = stop * (1 - slip) * (1 - sell_rate)
    target_proceeds = target * (1 - slip) * (1 - sell_rate)
    risk = entry_outlay - stop_proceeds
    reward = target_proceeds - entry_outlay
    if risk <= 0:
        return None
    return {
        "risk_per_share": risk,
        "reward_per_share": reward,
        "reward_risk": reward / risk,
    }


def calculate_trade_plan(entry_reference, stop_loss, target_price, signal_date,
                         candidate_status, risk_budget=MAX_RISK_PER_TRADE,
                         position_value_limit=MAX_POSITION_VALUE,
                         minimum_net_reward_risk=MIN_NET_REWARD_RISK,
                         slippage_bps_per_side=SLIPPAGE_BPS_PER_SIDE):
    """Estimate net R:R and sizing for a one-session buy limit at the reference.

    This is a signal-close estimate. The forward paper engine must recalculate
    quantity and enforce price, freshness, account, and aggregate-risk checks
    against the actual next-session limit fill.
    """
    reference = _finite_positive(entry_reference)
    stop = _finite_positive(stop_loss)
    target = _finite_positive(target_price)
    result = {
        "entry_trigger_status": "NEXT_SESSION_LIMIT_PENDING" if candidate_status == "BREAKOUT_CONFIRMED" else (
            "WAITING_FOR_BREAKOUT" if candidate_status == "SETUP_WATCH" else "NOT_QUALIFIED"
        ),
        "entry_range_low": None,
        "entry_range_high": None,
        "risk_budget": float(risk_budget),
        "risk_per_share_after_costs": None,
        "expected_net_reward_risk": None,
        "minimum_net_reward_risk": float(minimum_net_reward_risk),
        "minimum_net_reward_risk_pass": False,
        "planned_quantity": 0,
        "capital_allocation": 0.0,
        "estimated_entry_fill": None,
        "estimated_stop_fill": None,
        "estimated_target_fill": None,
        "cost_assumption": "One-session buy limit capped at signal close; 5 bps/side on market exits, effective-dated statutory delivery charges; brokerage ₹0",
        "entry_logic": "Breakout is evaluated on the signal close; submit a one-session buy limit at that close. Opening below the limit fills at the open with adverse slippage capped at the limit; otherwise fill only on a limit touch. Untouched orders expire.",
        "stop_logic": "baseline_v1 stop: recent confirmed structural swing low minus 0.25 ATR.",
        "target_logic": "baseline_v1 target: 2R from the signal-close reference before costs; net reward-to-risk is calculated separately.",
        "invalidation_conditions": "Reject stale or incomplete data; no next-session limit touch; fill at/below stop or at/above target; net reward-to-risk below minimum; or any capital, position, or portfolio-risk limit.",
        "eligible_for_paper": False,
        "qualification_reason": "Entry, stop, or target is unavailable or invalid.",
    }
    if not all((reference, stop, target)) or not stop < reference < target:
        return result

    try:
        day = pd.Timestamp(signal_date)
        if pd.isna(day):
            return result
    except (TypeError, ValueError):
        return result
    config = BacktestConfig(slippage_bps_per_side=float(slippage_bps_per_side))
    slip = config.slippage_bps_per_side / 10_000
    buy_rate = _fee_rate(day, "buy", config)
    entry_fill = reference
    stop_fill = stop * (1 - slip)
    target_fill = target * (1 - slip)
    entry_outlay_per_share = entry_fill * (1 + buy_rate)
    economics = calculate_net_reward_risk_for_fill(entry_fill, stop, target, day, config)
    risk_per_share = economics["risk_per_share"] if economics else None
    net_rr = economics["reward_risk"] if economics else None

    quantity = 0
    if risk_per_share and risk_per_share > 0 and risk_budget > 0 and position_value_limit > 0:
        quantity = min(
            math.floor(float(risk_budget) / risk_per_share),
            math.floor(float(position_value_limit) / entry_outlay_per_share),
        )
    net_rr_pass = net_rr is not None and net_rr >= float(minimum_net_reward_risk)
    qualified_signal = candidate_status == "BREAKOUT_CONFIRMED"
    eligible = qualified_signal and quantity > 0 and net_rr_pass
    if not qualified_signal:
        reason = "Breakout is not confirmed at the signal close."
    elif net_rr is None:
        reason = "Cost-adjusted risk could not be calculated."
    elif not net_rr_pass:
        reason = f"Estimated net reward-to-risk {net_rr:.2f} is below the {float(minimum_net_reward_risk):.2f} minimum."
    elif quantity < 1:
        reason = "Risk and allocation limits cannot fund one share."
    else:
        reason = "Passes signal-close, net reward-to-risk, and indicative sizing checks; actual fill and portfolio checks remain pending."

    result.update({
        "entry_range_low": round(stop, 2),
        "entry_range_high": round(reference, 2),
        "risk_per_share_after_costs": round(risk_per_share, 4) if risk_per_share is not None else None,
        "expected_net_reward_risk": round(net_rr, 4) if net_rr is not None else None,
        "minimum_net_reward_risk_pass": net_rr_pass,
        "planned_quantity": max(0, quantity),
        "capital_allocation": round(max(0, quantity) * entry_outlay_per_share, 2),
        "estimated_entry_fill": round(entry_fill, 4),
        "estimated_stop_fill": round(stop_fill, 4),
        "estimated_target_fill": round(target_fill, 4),
        "entry_logic": "Breakout is evaluated on the signal close; submit a one-session buy limit at that close. Opening below the limit fills at the open with adverse slippage capped at the limit; otherwise fill only on a limit touch. Untouched orders expire.",
        "stop_logic": "baseline_v1 stop: recent confirmed structural swing low minus 0.25 ATR.",
        "target_logic": "baseline_v1 target: 2R from the signal-close reference before costs; net reward-to-risk is calculated separately.",
        "invalidation_conditions": "Reject stale or incomplete data; no next-session limit touch; fill at/below stop or at/above target; net reward-to-risk below minimum; or any capital, position, or portfolio-risk limit.",
        "eligible_for_paper": eligible,
        "qualification_reason": reason,
    })
    return result

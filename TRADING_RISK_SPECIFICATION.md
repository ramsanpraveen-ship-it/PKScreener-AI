# Trading Risk Specification

## Scope and boundaries

NSE cash equities, long-only swing research, no leverage, shorting, futures, or options. The AI may explain deterministic Python results but cannot set prices, stops, targets, eligibility, or quantity. All current trading workflows are paper/manual records; actual broker orders are disabled.

## Configured research account

| Control | Value | Current enforcement |
| --- | ---: | --- |
| Starting capital | ₹100,000 | sizing config |
| Maximum deployment | ₹60,000 | sizing and paper entry |
| Maximum risk per position | ₹500 | sizing and paper entry |
| Concurrent positions | 3 | sizing and paper entry |
| Maximum allocation per position | ₹20,000 | sizing and paper entry |
| Aggregate open risk | ₹1,500 | derived as 3 × ₹500; enforced in Python sizing and forward simulator |
| Holding guide | 2–20 sessions | strategy guidance; simulator time exit at 20 sessions |
| Minimum reward/risk | 2:1 intended | candidate target uses 2R reference; not a guarantee |

Aggregate open risk for sizing is calculated as the sum of each open position's quantity multiplied by entry-to-stop distance. The simulator uses a cost-adjusted per-share risk estimate for newly opened positions. This is an approximation; gaps, slippage, fees, halts, and stop execution can cause losses beyond planned risk.

## Missing controls (release blockers for live use)

Daily loss, weekly loss, portfolio drawdown, maximum order count, maximum notional, allowed price deviation, failed-attempt cap, sector concentration, pending-order exposure, available-cash reconciliation, and broker-confirmed positions are not comprehensively enforced. Their defaults are not silently invented in this release. Live entries must remain unavailable until these controls are specified, implemented, and tested.

## Adaptive risk planner (`adaptive_risk_v1`)

An independent deterministic planner now lives in `adaptive_risk.py`, with
validated defaults in `adaptive_risk_config.json`. It uses current equity and
three risk tiers (0.25%, 0.50%, 0.75%), subject to a 0.75% per-trade cap and
1.50% aggregate cap. Tier selection uses deterministic setup checks, regime,
quality score, and cross-sectional RS percentile; the highest tier requires a
bullish regime and an explicit exceptional-check pass. AI confidence is not an
input.

The planner includes configured entry/exit costs and slippage, position and
deployment limits, average-volume participation, sector and correlation caps,
minimum net reward/risk, and a 2% gap-through-stop stress estimate. It requires
sector and correlation classification plus reconciled open-position exposure;
missing evidence rejects a plan. It returns the full risk configuration and a
SHA-256 fingerprint for storage with each planned trade. `calculate_actual_fill_risk`
rechecks the actual paper fill against the saved budget and cancels an over-
budget entry without widening its structural stop.

The scanner now saves the as-of feature snapshot used by the forward paper
journal. The journal supports an explicit `adaptive_risk_v1` profile; the
default remains `baseline_fixed_v1`. Adaptive plans persist their feature
snapshot, configuration fingerprint, tier, planned risk budget, and rejection
reason. Each requires manual paper approval, and next-session fills are
rechecked against the saved cost-adjusted budget and portfolio caps. This
integration is not a performance validation: the historical replay still
does not have date-aligned sector inputs and the adaptive profile has not yet
been compared independently in walk-forward evaluation.

The archived NSE Nifty 500 classification currently provides industry labels
for live/current scans. Its industry grouping is only a coarse correlation
proxy; it is not empirical return correlation and is marked ineligible for
historical replay. The default fixed-risk profile remains active until the
adaptive profile passes independent evaluation. Current daily/weekly loss,
drawdown, and order-rate controls are also still required before any live use.

## Fail-closed rules

- Missing/mismatched scan freshness metadata blocks paper-book advancement.
- Stale or inconsistent market data blocks candidates.
- Invalid/non-finite prices are rejected.
- Positions exceeding configured caps are rejected by Python.
- Unknown or unverified broker/account state must reject any future live order.
- Any future risk-limit breach blocks new entries and requires explicit review.

## Limitations

Risk budgets are planning constraints, not loss guarantees. Stop gaps, liquidity, exchange outages, corporate actions, model/data defects, and broker execution may cause substantially different outcomes. Never increase limits automatically, and never infer profitability from passing risk tests.

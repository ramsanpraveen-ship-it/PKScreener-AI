# Separate Intraday Engine — Audit and Implementation Plan

## Architecture audit

| Area | Existing component to reuse | Intraday gap / guardrail |
| --- | --- | --- |
| Product boundary | `backend/app/main.py`, five-page React navigation in `frontend/src/App.tsx` | Scanner currently presents the swing workflow. Add a Swing/Intraday selector inside Scanner and keep the five tabs. Do not change swing strategy identifiers, scan contracts, or risk settings. |
| Universe | `nifty100_universe.py`, archived `data/universe/nifty100_constituents.csv` and manifest | Reuse only the verified Nifty 100 snapshot and current NSE EQ instrument map; fail closed on invalid/suspended instruments, stale quotes, and insufficient liquidity. |
| Live data | `kite_live_stream.py` and `kite_data_provider.py` | Reuse the shared Kite stream. Existing stream bars are explicitly `ticks_observed_only`, sampled from received ticks, and cannot be promoted to complete execution candles. Build intraday analysis as an isolated consumer and require fresh, ordered observations. |
| Technical analysis | `technical_engine.py`, `relative_strength.py`, `trade_economics.py` | Daily/swing indicators and sizing are not intraday strategy evidence. Add isolated intraday indicators and candidate rules with common no-lookahead interfaces. |
| Backtesting | `backtest_engine.py`, `data/backtest/results/` | Existing engine is daily swing-only. No local complete 1m/5m history was found in the repository inventory. Intraday candidates must report insufficient coverage and remain research-only until reproducible historical coverage exists. |
| Paper trading and risk | `forward_paper.py`, `adaptive_risk.py`, `trade_economics.py`, `canonical_trade_ledger` projection | Preserve `forward_trades` as the sole active paper journal and canonical history projection. Add a distinct intraday risk configuration and intraday execution path, tag records by mode/strategy, and never route intraday signals through swing scan processing. No broker order calls. |
| API | Protected FastAPI routes in `backend/app/main.py` | Add read-only research/scanner/status endpoints and validated intraday settings endpoints. Share Kite connection; do not create another stream or ledger. |
| UI | Five tabs and `frontend/src/ProductPages.tsx` | Put the mode selector in Scanner; add separate intraday qualified signals, strategy leaderboard/rejections, and intraday settings within existing pages. Existing swing views remain separately filtered. |
| Existing worktree | Many tracked modifications and untracked swing/ledger files already exist | All implementation must be additive and preserve these user changes. No reset, checkout, or rewriting of swing history. |

## Staged implementation

1. **Audit and fail-closed research foundation:** add independently testable intraday indicators, eight candidate signal evaluators, cost-aware event simulation, chronological walk-forward reports, and explicit coverage/qualification decisions. Publish zero accepted strategies when adequate intraday data is absent; do not fabricate results.
2. **Shared live-data scanner:** consume verified Nifty 100 EQ symbols and existing Kite stream observations; qualify data health/liquidity before emitting a maximum of 10 setups. Tick-observed bars remain provisional unless complete-bar provenance is established.
3. **Automatic paper execution:** use the existing `forward_trades` and canonical ledger; add isolated intraday settings and position sizing, idempotency, stop/target/invalidations, and mandatory square-off. Automatic entries stay disabled for unvalidated strategies unless explicitly marked experimental in settings.
4. **Product integration:** Scanner mode selector, filtered trade history/calendar/analytics, intraday leaderboard and rejection reasons, and separate risk settings in the current five-page shell.
5. **Validation and limits:** add mocked deterministic tests for indicators, signals, simulator bias, risk, idempotency, exits, stream health, ledger separation and P&L. Report historical coverage separately from test results. Real-market validation requires complete historical intraday data and authenticated live-session observation.

## Initial evidence / release gates

- Current strategy and migration documentation explicitly reports zero validated swing versions and incomplete long-range source data. This does not establish intraday coverage.
- Existing WebSocket aggregator has 1/5/15-minute tick-observed-only bars and reconnect behavior; these bars are not proof of complete market candles.
- Eight candidate families are research candidates only. Until representative multi-regime 1m/5m histories, point-in-time constituents, transaction-cost assumptions, and sufficient out-of-sample trade counts are available, the accepted list is **zero** and auto-entry is **off**.
- Nifty 100 live subscription must respect existing stream capacity and health limits; a full-universe live run remains conditional on an authenticated Kite account and valid instrument snapshot.

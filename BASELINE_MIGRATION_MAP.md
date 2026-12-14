# Baseline and Migration Map

Inspected 6 December 2026. This is an implementation reference for `FOCUSED_SWING_APP_PLAN.md`; it does not change trading behavior.

## Existing contracts

### Scanner

- Entry point: `stock_screener.run_stock_screener`; default input: `data/filtered_universe_final.csv` (currently produced by the Nifty 500 filter flow).
- Output is timestamped CSV plus `scan_metadata_*.json`. Metadata schema version 1 records expected/benchmark/stock dates, source, errors, strategy `baseline_v1`, and feature snapshot `setup_quality_v1`.
- Candidate fields include symbol, latest price, entry reference, stop, target, breakout level, planned quantity, confidence score, eligibility/status, relative strength, setup quality, feature snapshot, and rejection reasons.
- `rank_results` places confirmed breakouts first and orders by relative strength and trend count. It assigns ranks to every `BREAKOUT_CONFIRMED`; there is no top-10 cap.
- `backend.app.scan_service.load_latest_scan` intentionally hides all candidates unless the latest complete scan is fresh and fully aligned to the expected NSE session.

### Paper trades and records

- Canonical forward workflow in `forward_paper.py`: SQLite `forward_trades`, keyed idempotently by `(symbol, signal_date)`, plus `paper_sessions`, settings, dividend actions and credits. States include queued/approval/open/closed/cancelled paths; full schema is in code and the existing local database.
- `process_fresh_scan` validates freshness, advances open trades from daily bars, executes queued signals on the next session, checks deployment/risk, and is session-idempotent. Its configured mode defaults to `ask`; adaptive-risk plans require manual approval. Broker orders are absent/disabled.
- Legacy manual `PaperTrade` and `PortfolioPosition` SQLAlchemy tables and endpoints remain separate from the forward journal. They do not provide the requested canonical automated-trade history.
- Settings currently live partly in Python constants (`risk_manager.py`), partly in JSON/config, and partly in `paper_settings`; consolidate behind a validated settings contract before changing defaults.

### P&L and analytics

- `forward_paper._close_trade` and open marking use the backtest fee helper and 5 bps/side slippage, with imported dividend cash where present. `get_forward_book` separately summarizes wins/losses and a trade-sequence drawdown from a hardcoded ₹100,000 base.
- `backtest_engine.py` has its own realization and portfolio-metric logic, including fees, slippage, dividends, equity curve and drawdown.
- `paper_trading.py` summarizes the separate manual paper-trade table with a before-costs P&L contract.
- Consequence: calendar/history/analytics should be backed by one canonical ledger and explicit shared accounting functions; do not combine the three current result populations silently.

### API and UI

- API: FastAPI `backend/app/main.py`. Product data currently centers on `/api/dashboard`, `/api/backtest`, `/api/strategy-intelligence`, `/api/forward-paper`, and legacy manual portfolio/paper-trade routes. Additional `/api/kite/*` routes expose read-only data, health, history, stream status and observations. Local token and loopback checks are middleware-enforced; health reports `orders_enabled: false`.
- UI: `frontend/src/App.tsx` is a single long dashboard. It mounts `LiveMarket`, `ForwardTrading`, `HistoricalReplay`, and `StrategyIntelligence`, plus manual watchlist/portfolio controls. There are no dedicated calendar, trade-history, settings or strategy analytics routes/pages.
- Preserve Kite diagnostics as supporting state, not as a competing product page. Keep order placement disabled.

## Frozen research artifacts

`STRATEGY_BASELINE_SNAPSHOT.json` identifies `pkscreener-vcp-baseline-2026-11-27` and marks the comparison immutable. It documents baseline gates and the exploratory six-month result (12 trades; 58.33% wins; +1.31% net; max drawdown −1.13%; Nifty 50 TRI +9.04%). Its own policy says experiments must write elsewhere.

SHA-256 manifest observed before implementation:

| Artifact | SHA-256 |
| --- | --- |
| `STRATEGY_BASELINE_SNAPSHOT.json` | `76d4a18b6ddc5e7d66e0c808f81c0c360d918b6ca1cdac612df259e5299c888e` |
| `data/backtest/results/backtest_assumptions.json` | `630dbe34c00bf5772489d7e42bc1c2c0358fc2f1b88d60dc05c5bb2fe6274610` |
| `data/backtest/results/backtest_equity_curve.csv` | `dce2bc03257bcb6e9ae3ea2a256c744058e991556db8eeb072b1c3a1637eb8ad` |
| `data/backtest/results/backtest_metrics.json` | `24c24bcb0b46eb948b532bcc0db400ac62f0c7fe33eaba1037ed02deead0cb6f` |
| `data/backtest/results/backtest_trades.csv` | `44327efc26df231c29ec7c3ffbc287b76f3ca19b7b1eb9174c26536ed8c206c5` |

The forward paper database exists locally. Only its table schemas were inspected; no trade rows were copied into this document.

## Verification entry points

- Python suite declared in README: `.venv/bin/python -m unittest discover -v` (test files also exist at repository root and in `backend/tests`).
- Backend tests: `backend/tests/`.
- Frontend production build declared in `frontend/package.json`: `cd frontend && npm run build` (`tsc -b && vite build`).
- No tests were run during this baseline inventory.

## First universe-source check

The [official NSE Nifty 100 page](https://betanseapi.nseindia.com/static/products-services/indices-nifty100-index) links its list to `https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv` and displayed an update date of 28 October 2026. The source CSV was retrieved on 6 December 2026, parsed to exactly 100 unique EQ symbols, and archived with raw and normalized hashes under `data/universe/`. The checked-in manifest describes this as a current snapshot only; it is not point-in-time membership history.

Phase 1 now loads the verified snapshot as the default primary scanner universe, adds an explicit refresh script, ranks confirmed setups by deterministic setup quality/relative strength/trend/symbol tie-break, and makes only up to 10 quantity- and net-R:R-eligible rows available to paper execution and the scanner API. The CSV/API plan includes fill state/range, costs, indicative budget/quantity/allocation, rationale and invalidation rules. The paper engine rechecks signal eligibility and next-session net R:R. The API rejects old Nifty 500 scans, a changed universe hash, incomplete membership dates, or result rows that do not match all 100 current symbols. A full fresh 100-symbol runtime scan remains outstanding.

The attempted fresh scan on 6 December 2026 failed before scanning any stocks: Yahoo Finance could not resolve its host for the Nifty 50 benchmark, and `relative_strength.fetch_close_prices` stopped with `DATA_DOWNLOAD_FAILED`. This is a data-provider/network failure, not valid scan output. Re-run after provider connectivity is restored; confirm benchmark and all 100 stock sessions match the expected NSE session before treating output as current.

## Scanner provider follow-up

The primary scanner now uses `kite_scanner_data.py` for both Nifty 100 daily bars and the Nifty 50 benchmark. The adapter incrementally extends the existing Kite history archive, requires the latest expected NSE session for every requested symbol, records raw and normalized provenance, and converts UTC provider timestamps to NSE-local session dates. It has no Yahoo fallback. Kite index instrument resolution supports the `^NSEI` alias through the current NSE index instrument master. The local Kite provider currently reports `configured=false` and `authenticated=false`; therefore a live 100-stock scan remains unverified until read-only Kite credentials/session are set up. Kite data manifests explicitly retain `unadjusted_provider_data` and `corporate_actions_status=not_verified`; these candles are not accepted as backtest-eligible.

Paper next-session fills now cap the simulated fill quantity using the signal-date 20-session average volume and configured participation limit, not the entry day's final volume. A partial fill records filled and expired quantities; old trades keep unknown fill status through a nullable additive migration. This daily capacity model is deterministic and avoids lookahead, but it is not a live quote, order book, or limit-touch fill model.

The API now idempotently syncs `forward_trades`, legacy `paper_trades`, and legacy `portfolio_positions` into an additive `canonical_trade_ledger` table with stable source IDs. This table is a materialized projection; the existing stores remain authoritative and unchanged. Legacy gross P&L is retained as `gross_pnl_before_costs`; `net_pnl`, charges, slippage, strategy and risk fields remain unknown. Forward rows with missing slippage are labeled as cost-unverified. Calendar net totals and strategy analytics exclude records without verified costs, while Trade History reads the canonical ledger and shows source/accounting labels. Matching legacy records across old stores are flagged as possible duplicates but kept, pending manual reconciliation. A single canonical write source has not yet replaced the three existing stores.

## Strategy evidence inventory

- `backtest_engine._strategy_signal` is the sole signal implementation used by the backtest. It gates on minimum price and liquidity, the trend template, relative strength, decreasing VCP contractions and a confirmed breakout; `entry_exit_analyzer` supplies the structural stop.
- `simulate_signals` supplies the 2R target, next-session open entry, costs and slippage, position/deployment/risk limits, stop-first same-bar ambiguity, adverse gap-through-stop fills, and a maximum 20-session holding period.
- The breakout/pullback candidates named in the brief do not exist as independently versioned backtest strategies. Do not infer their performance from scanner features or `baseline_v1`.
- The preserved six-month baseline has 12 trades, +1.31% net return, ₹108.85 expectancy, 2.69 profit factor, −1.13% max drawdown, and Nifty 50 TRI +9.04%. Its 95% Wilson interval for win rate is 31.95%–80.67%. This low-sample exploratory result underperformed the benchmark and is not out-of-sample validation.
- Five-year Nifty 100 point-in-time membership, price series adjusted and mapped to historical identities, sourced complete corporate actions, and a fresh point-in-time universe replay are not available. Current constituents must not be back-projected as a proxy. Strategy selection remains zero pending evidence.

## Compatibility rules for upcoming phases

1. Do not modify frozen baseline artifacts in place.
2. Add schema migrations and preserve all existing paper-trade rows.
3. Keep legacy manual records distinguishable until they are explicitly reconciled into the canonical ledger.
4. Version strategy and risk settings on each trade; never merge metrics from different versions.
5. Preserve scan freshness fail-closed behavior and keep Kite read-only.

## Phase 3 automatic paper progress

- New paper journals default to automatic mode. Existing local `ask`/`manual` preferences are migrated to `auto` on the next journal access; the migration leaves every trade row and its status untouched. The active local preference now reads `auto`.
- New fixed and adaptive eligible signals are queued without a manual approval step. Manual approval UI was removed and the legacy approval endpoint returns HTTP 410; old pending rows remain inert and visible as legacy pending records.
- The adaptive risk config is paper-only, has live orders disabled, and defaults `require_manual_approval` to false. Signal and fill checks still enforce Nifty100 scanner eligibility, freshness, net R:R, current available funds, position count, allocation, and aggregate risk.
- This is not the complete portfolio-risk phase: daily loss/drawdown/entries-per-day circuit breakers, a unified canonical ledger, full fill edge-case simulation, and settings audit history remain unimplemented.

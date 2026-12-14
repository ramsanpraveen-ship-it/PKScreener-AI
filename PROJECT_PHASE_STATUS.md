# PKScreener-AI phase status

Updated 1 December 2026 (IST). This is a local NSE cash-equity research and decision-support project. Python owns calculations and risk rules; the local language model only explains them. No F&O, leverage, paid API, or automated order placement is enabled.

| Phase | Status | Evidence / remaining work |
| --- | --- | --- |
| 1. Market data and universe | Partial | The inspected universe contains 496 raw symbols and 461 qualified symbols. NSE cash calendars are sourced for 2020–2026; 2027 remains incomplete. The separate official Nifty 50 price/TRI archive contains 1,487 aligned sessions (26 Nov 2020–26 Nov 2026). Five-year point-in-time membership, stock history, and corporate actions remain incomplete. |
| 2. Technical analysis | Built | Swing, VCP, trend, relative strength, breakout, and entry/exit modules are implemented. |
| 3. Risk management | Fixed baseline active by default; adaptive profile integrated into forward paper | `adaptive_risk_v1` consumes as-of scan feature snapshots and the current official Nifty 500 industry map, journals config/hash/tier/budget/features, requires manual approval, and rechecks cost-adjusted actual fill plus portfolio caps. Missing classification/correlation inputs reject plans. Correlation is an industry proxy, not measured return correlation. The forward journal has two sessions and no completed adaptive trades, so no adaptive-vs-fixed outcome comparison is yet supported. Independent walk-forward comparison and daily/weekly loss, drawdown, and order-rate limits remain open. |
| 4. Reliable full-universe screener | Live validation passed | Completed-session guard, bounded retries/backoff, OHLCV validation, one benchmark download per scan, recent-window Yahoo retry, safe completed-session cache, and official NSE bhavcopy fallback. Full 461-symbol scan passed freshness for 27 Nov 2026 with zero analysis errors. Seven newer listings were explicitly excluded for fewer than 253 aligned sessions. |
| 5. Historical backtest | Six-month exploratory replay completed; five-year remains pending | Built a dated 524-symbol EQ bundle and ran 26 May–26 Nov 2026: 12 trades, +1.31% net, 58.3% wins, 2.69 profit factor, −1.13% max drawdown. Nifty 50 TRI returned +9.04%. Evidence is low confidence (95% Wilson win-rate interval 31.95%–80.67%). This does not satisfy the five-year validation phase. |
| 6. Local AI analyst | Implemented | Ollama/Qwen explanations are guarded by deterministic Python results; malformed AI values are replaced or rejected. |
| 7. Dashboard and alerts | Implemented; local authorization added | Dashboard renders freshness, forward paper book/history, and the read-only historical replay metrics/trade ledger. API access requires a local token and loopback peer. PostgreSQL is currently unavailable, so the separate manual watchlist/portfolio panel is disabled. The paper book uses SQLite. Telegram is unconfigured; real orders are disabled. |
| 8. Paper trading | Forward simulator, adaptive profile, dividend accounting, and dashboard implemented; evaluation pending | Daily fresh scans feed an idempotent local journal with fixed/adaptive risk profiles, next-session entries, automated exits, saved risk/feature provenance, cost-aware scorecard, and history. Sourced ex-date actions can be imported and are credited only to prior-close holders. No action history is currently imported; completeness remains unverified. Adaptive plans require manual approval and actual-fill risk rechecks. The LaunchAgent is installed for weekdays at 17:30 IST. One previously recorded fresh session (27 Nov) produced zero eligible trades; accumulate at least one month of completed sessions. Kite orders remain disabled. |

## Latest full-universe run

Run: 27 November 2026 at 17:20 IST  
Expected completed NSE session: 27 November 2026  
Freshness: `FRESH`  
Universe: 461 qualified symbols; all stock rows and the benchmark aligned to 27 November  
Source mix: 461 Yahoo Finance auto-adjusted OHLCV rows  
Analysis errors: 0  
Insufficient-history exclusions: 7  
Setup watch: 9; risk-eligible confirmed breakouts: 0

The forward paper book recorded session 1 (27 November), with zero queued, opened, or closed trades. The setup-watch names were not promoted to trades.

Artifacts:
- `screening_results_20261127_172010.csv`
- `breakout_candidates_20261127_172010.csv`
- `scan_metadata_20261127_172010.json`

## Verification

- Python deterministic suite: 52 passed, including completed-session trimming, stale/mismatched data, invalid OHLCV, risk caps, paper freshness/idempotency/concurrency, retry bounds, fallback behavior, win/loss metrics, and assumptions-file output.
- Backend suite: 9 passed, including local-token authorization, loopback enforcement, finite numeric validation, and scan-service freshness behavior.
- Frontend production build: passed.
- Local API health and dashboard endpoints returned HTTP 200; health reports `FRESH`, database available, `local_only=true`, `orders_enabled=false`, and Telegram unconfigured.
- Browser-rendered dashboard verified `FRESH · 2026-11-27`, one paper session, zero eligible setups, and zero trades.
- Python syntax compilation and frontend production build passed after the paper workflow changes. The build reports a non-blocking ~502 kB JavaScript chunk warning.
- `GET /api/forward-paper` returned HTTP 200 with the 27 Nov session and zero trades. The weekday 17:30 LaunchAgent is loaded; today’s run was started manually before its scheduled trigger.
- No live orders or Telegram alerts were sent.
- Frontend API token is stored in tab-scoped session storage. `scripts/run_local_api.sh` creates a local token in ignored `.env` on first run.

## Data source and assumptions

- Yahoo Finance remains the primary free source. It can omit or delay bars, so it is not treated as authoritative.
- Official NSE daily security bhavcopy is the fallback for completed daily EQ bars. It does not provide a free live intraday feed. Scans are therefore completed-session research scans, not live quotes.
- Zerodha Kite Connect market-data access is paid. Read-only OAuth succeeded on 30 November 2026, and a current 10,371-row NSE instrument-master snapshot is archived. A six-year TCS daily archive contains 1,487 bars with no duplicate timestamps and exact calendar-session coverage, but its prices are unadjusted and historical instrument identity is unverified, so it is not backtest eligible. The local API now runs the current calendar and stream code; the read-only WebSocket reached LIVE for TCS, INFY, and RELIANCE with three accepted ticks. A fresh instrument-master refresh is rate-limited with HTTP 429, blocking bulk ingestion; order placement remains disabled.
- A read-only Kite WebSocket monitor is implemented for explicitly selected current NSE EQ symbols. It enforces the documented per-connection cap, reconnects/resubscribes through Zerodha's client, tracks stale ticks, saves quote observations, and now produces separate tick-observed one-minute bars plus fresh-quote open-paper threshold alerts. These do not affect strategy signals, paper accounting, or daily history.
- The 16:00 IST daily publication cutoff is a heuristic. Sourced NSE calendars now cover 2020–2026, including dated holiday amendments, 2024 disaster-recovery Saturday sessions, and the February 2025/2026 budget sessions. Calendar dates match the six-year Kite sample and benchmark exactly. 2027 remains fail-closed pending official publication.
- Corporate-action adjustment continuity is guarded, but complete historical adjustment provenance still needs validation before long-window backtests.

## Historical evaluation work

- Verified that the local market cache is not a backtest bundle: representative bars begin in November 2024, contain auto-adjusted OHLCV, and do not include the required dividend-action column or sourced point-in-time membership.
- Added average net winning trade, average absolute net losing trade, their ratio, and explicit win/loss counts alongside profit factor.
- Each saved run now writes a separate assumptions JSON with the metrics, trades, and equity curve.
- Focused deterministic backtest tests: 11 passed.
- Attempted the requested 26 Nov 2021–26 Nov 2026 run; it stopped before simulation because the five-year bundle was absent.
- Official Nifty Indices historical reports expose Nifty 50 price and Total Return Index reports. `historical_benchmark.py` now retrieves bounded, non-overlapping slices and joins them with date checks. A separate archive at `data/historical_archives/nifty50_2020-11-26_2026-11-26/` contains 1,487 aligned price/TRI sessions from 26 November 2020 through 26 November 2026; the official series match the sourced calendar exactly. The frozen six-month bundle was not overwritten.
- The Nifty 500 page exposes a current constituent download, while the official press-release archive documents reconstitution changes. A complete, reconciled point-in-time history still needs to be assembled; daily security bars and cash actions also need complete coverage and provenance before the engine can be certified.

### Six-month exploratory replay (26 May–26 November 2026)

- Built `data/backtest/` with 524 historical EQ symbols, 525 dated membership intervals, 410 Nifty 50 price/TRI sessions, and stock history covering the indicator warm-up.
- Used official NSE daily bhavcopies for dated series checks and replay execution bars; Yahoo Finance supplies longer split-adjusted history and action fields. Merger-delisted JBCHEPHARM history was recovered from NSE daily reports and its in-window dividend action from NSE corporate actions.
- NSE held a live cash session on Sunday 1 February 2026. Yahoo omitted it, so the missing warm-up session was reconciled to the NSE report; absent EQ rows are explicitly represented as flat zero-volume no-trade bars.
- Result: ₹1,00,000 to ₹1,01,306.16; +1.31% net versus Nifty 50 TRI +9.04%; 12 trades (7 wins, 5 losses); 58.33% win rate; 95% Wilson interval 31.95%–80.67%; profit factor 2.69; average win/loss 1.92; expectancy ₹108.85/trade; maximum drawdown −1.13%.
- This is exploratory evidence with a small trade count, not a validated success rate, forecast, or five-year backtest. The rule confidence score is not calibrated as a probability of profit.
- Saved metrics, assumptions, trade ledger, and daily equity curve under `data/backtest/results/`. Added a read-only `/api/backtest` route and historical replay section in the local dashboard.

## Remaining phases

1. Extend sourced point-in-time EQ history, corporate actions, sector classifications, and benchmark from six months to five years plus indicator warm-up; then run and review survivorship-safe walk-forward evaluation.
2. Accumulate at least one month of fresh paper sessions and compare adaptive risk independently with the fixed baseline. Review net expectancy, win/loss, drawdown, risk rejection, fill slippage, and score calibration.
3. Assemble and verify complete sourced dividend action history, import it into the forward paper ledger, and validate coverage before interpreting paper performance as total return. Cash-credit accounting is implemented; action completeness is not.
4. Add the sourced 2027 NSE holiday/special-session calendar after NSE publishes it. Until then, calendar lookups intentionally fail closed for 2027. The official 2026 circular is [NSE/CMTR/71775](https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf); no 2027 circular was found as of 30 November 2026.
5. Continue validating tick aggregation and paper-position monitoring on live sessions. The stream now archives observed one-minute OHLC bars and reports current quote levels against open paper stops/targets; these observations are incomplete by nature and do not alter paper fills. Keep live signals and orders disabled.
6. Keep Kite market-data ingestion separate from baseline strategy inputs until its adjustment, calendar, historical-identity, and coverage gates pass. Any future broker-order workflow requires a separate review; order placement remains disabled.

## Five-year data phase progress

- The available bundle contains 524 symbol files, 525 membership intervals, and 410 aligned Nifty benchmark sessions. Its documented span is 1 April 2025 through 26 November 2026, so it cannot cover a five-year test plus warm-up.
- Added `historical_benchmark.py` and `scripts/fetch_historical_benchmarks.py` to retrieve aligned official Nifty 50 price and TRI data into a new, non-overwriting, hash-manifested archive. Price/TRI session mismatches fail closed, and the manifest leaves session-calendar verification false until checked separately.
- The initial long-range download attempt could not resolve the NSE host; a later bounded official fetch succeeded. The six-year archive is hash-manifested and kept separate from the frozen bundle.
- Added `nifty500_membership.py` with source-attributed, date-effective include/exclude events and reverse application from a later official constituent snapshot. The existing six-month bundle builder now uses this event logic for the September/July 2026 changes instead of bespoke date conditionals.
- Official NSE Indices publishes a [semi-annual Nifty 500 reconstitution schedule](https://www.niftyindices.com/resources/index-rebalancing-schedule), with changes announced by dated [press releases](https://www.niftyindices.com/press-release). Added `nifty500_review_events.py`, a source-attributed ledger of 660 symbol/date changes from 35 official core Nifty 500 review notices (31 March 2021–30 September 2026), plus 15 standalone exclusions. The ledger is separate from the six-month replay inputs and is explicitly not backtest eligible yet: symbol identity, EQ-series treatment, and the as-of constituent snapshot still need reconciliation.
- The latest five-year data audit remains `INCOMPLETE`: benchmark price/TRI each have 1,487 sessions and match the sourced calendar; the current OHLCV bundle has 524 symbols but begins 1 April 2025; the actual membership intervals begin 25 May 2026 (the manifest’s 1 April 2025 date is the stock warm-up start); complete corporate-action provenance is unverified. The partial Kite candidate-union trial added 1,487-session archives (26 November 2020–26 November 2026) for 360ONE, 3MINDIA, AARTIDRUGS, AARTIIND, AAVAS, and ABB, in addition to TCS. ABBOTINDIA has 242 sessions and ABCAPITAL 181; INFY has 249, RELIANCE 63, and HDFCBANK 127. All 12 sampled archive date sets independently match the sourced NSE calendar, but the series remain unadjusted/current-token mapped and are not backtest eligible.
- Latest local API operational check (1 December 2026): the serving process was restarted from current source, and the declared `kiteconnect==5.2.2` dependency was installed in the project virtual environment. After user sign-in, health reported `authenticated=true`, `orders_enabled=false`. A read-only WebSocket subscribed to TCS, INFY, and RELIANCE and reached `LIVE` with 3 accepted ticks and 0 reconnects; no order endpoint was called. Instrument-master refresh continues to return Kite HTTP 429, so the cache is not fresh and bulk OHLCV ingestion cannot resume safely. Existing Kite histories remain unadjusted and current-token mapped. A live-tick observation validates connectivity only; it does not validate five-year history, corporate actions, or historical instrument identity.
- Added `scripts/ingest_kite_universe_history.py`, a resumable driver for the protected local Kite history API. A 773-symbol candidate union from the dated review ledger and current six-month membership was used for a bounded trial; it is not reconciled for EQ treatment or symbol identity and is not accepted as the five-year universe. The run stopped after 176 of 19,295 range requests (157 saved, 19 failed): 12 HTTP 503 responses reported instrument-master HTTP 429, and 7 returned internal HTTP 500. The checkpoint and partial report are retained under ignored `data/kite_market_data/`. The API was downloading the full instrument master on every request. Current source now caches that master for six hours on a shared provider instance, preserves explicit refresh, and the bulk driver verifies authentication, disabled orders, and a fresh cache before it proceeds. The serving process still needs to load this source before resuming; results remain unadjusted and ineligible for replay.

## Increment completed (30 November 2026): scan features and adaptive paper risk

- The scanner now stores as-of trend, VCP, relative-strength, breakout/liquidity features and a transparent 0–100 rule quality score. RS ranks are cross-sectional within the scan universe; scores are not probabilities and do not change baseline eligibility.
- Added an archived, hash-verified current Nifty 500 industry classification snapshot with freshness checks and a protected refresh action in the dashboard. This file is current-only; it is not valid for historical replay. Industry is only a coarse correlation proxy.
- The forward paper journal now supports explicit `baseline_fixed_v1` (default) and `adaptive_risk_v1` profiles. Adaptive plans save their inputs, config fingerprint, tier, planned budget and reasons; they require manual paper approval and are rejected if portfolio, classification or cost-adjusted checks fail. Next-session fills are rechecked against the saved budget and portfolio limits.
- The dashboard exposes risk-profile selection, setup quality, tier/budget, rejection counts and risk provenance in history. No live order path was added.
- Verification: 100 root Python tests, 13 backend tests, and frontend production build passed. Network access was unavailable in the execution environment, so the official classification refresh endpoint was not exercised against NSE during this increment.
- Remaining in phase 3: historical point-in-time sector inputs, independent adaptive-vs-fixed walk-forward evaluation, and broader portfolio loss/drawdown/order controls.

## Follow-up validation (1 December 2026)

- The latest read-only Kite stream is live for TCS, INFY, and RELIANCE (three accepted ticks, zero reconnects); broker orders remain disabled. Kite instrument-master refresh is still rate-limited with HTTP 429, leaving the six-hour provider cache empty. The resumable historical OHLCV ingestion has therefore not resumed.
- Re-ran `scripts/audit_five_year_data_foundation.py`: result remains `INCOMPLETE` with five blockers. Benchmark price/TRI and the sourced 2020–2026 session calendar cover the requested window, but point-in-time constituents only cover 25 May–26 November 2026, stock history starts 1 April 2025, corporate-action completeness is unverified, and the Kite archives are not economically adjusted or mapped to historical identities.
- Attempted the requested 26 November 2021–26 November 2026 backtest. `backtest_engine.py` correctly stopped at `Universe manifest coverage does not include indicator warm-up`; no five-year results were written.
- Adaptive-vs-fixed performance comparison remains unsupported by outcomes: the forward paper journal has two processed sessions, one queued baseline trade, zero closed trades, and no adaptive-profile trade. The saved six-month exploratory baseline has 12 trades but lacks adaptive tier/feature snapshots, so rescaling its P&L would not be a valid adaptive comparison.


## Paper workflow implementation (27 November 2026)

- Added a persistent SQLite forward paper book that advances only after a fully fresh scan; it is idempotent by NSE session.
- Confirmed, risk-sized breakout setups store entry reference, structural stop, 2R target, planned quantity, and deterministic rule confidence. Only these eligible setups appear in the trade panel.
- Added manual, ask-on-low-confidence, and paper-auto modes. All modes remain simulated; manual approvals queue next-session simulation only.
- Entries use next-session open with adverse slippage; exits apply gap/stop/target/time rules, with stop-first handling when both levels are touched. Forward fills use raw official NSE EQ bars, and displayed plan levels are scaled into raw-price units. Statutory delivery charges are estimated; brokerage is assumed ₹0 and must be changed for a broker-specific comparison.
- Added trade-history and scorecard endpoints/UI and a weekday 17:30 macOS LaunchAgent installer. The screener default is now the full qualified universe.
- Live Kite execution remains disabled pending the requested month of paper evaluation.
- Historical 2021–present performance remains blocked: `data/backtest/` still lacks the required point-in-time universe and complete sourced history. The current-universe cache is not presented as a historical result.
- The owner-provided Kaggle dataset version 2 was downloaded and inspected in ignored local storage. It is not accepted for backtesting: it ends in June 2026, lacks dated index membership and TRI benchmark series, and contains 65,279 fully missing OHLCV rows plus 2,131 zero-volume rows in the “complete” file. See `KAGGLE_DATASET_ASSESSMENT.md`.

## Strategy intelligence and signal-quality review (28 November 2026)

- Fingerprinted the saved six-month baseline in `STRATEGY_BASELINE_SNAPSHOT.json`, including hashes of its metrics, assumptions, trade ledger, and equity curve. The new report generator fails if those source artifacts change and writes only to a unique experiment directory.
- Added deterministic, as-of-date-safe, non-gating measurements for VCP structure/volume, relative strength, breakout context, Nifty regime, and eligible-universe breadth. Added synthetic tests for date cutoffs and measurement behavior.
- Generated descriptive diagnostics for the existing 12 trades: MFE/MAE, 1R/2R and stop touches, regime, feature snapshots, and overlapping loss tags. These observations are exploratory and do not establish causes.
- Added a local-token-protected read-only `/api/strategy-intelligence` endpoint and dashboard panel. Backtest, forward-paper, and broker results remain distinct; no broker execution capability was introduced.
- **Validation outcome:** no strategy change passed validation. Retest/consolidation entries, alternate exits, feature ablations, and five-year walk-forward remain untested or blocked because the six-month sample has already been inspected and the data bundle lacks five-year point-in-time coverage plus warm-up. No win-rate improvement is claimed.
- Details: `STRATEGY_INTELLIGENCE_IMPLEMENTATION_PLAN.md`, `STRATEGY_FAILURE_ANALYSIS.md`, and `STRATEGY_EXPERIMENT_COMPARISON.md`.

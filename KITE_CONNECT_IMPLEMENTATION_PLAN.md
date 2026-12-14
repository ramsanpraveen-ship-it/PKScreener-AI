# Kite Connect implementation plan

**Scope:** staged, read-only NSE cash-equity market-data integration. Broker
order placement remains disabled. Python strategy and risk calculations remain
authoritative.

## Repository audit and preserved baseline

- Branch: `main`, at `caf6430` (`Add paper trading safeguards and strategy diagnostics`).
- Existing workspace edits include a partial read-only Kite quote panel. Those
  edits were present before the historical-data work in this increment.
- Strategy version: `baseline_v1`, fingerprinted in
  `STRATEGY_BASELINE_SNAPSHOT.json`.
- Frozen replay: 26 May–26 November 2026, 12 trades, +1.31% net return,
  +9.04% Nifty 50 TRI, 58.33% win rate (95% Wilson interval 31.95%–80.67%),
  2.69 profit factor, and −1.13% maximum drawdown. This small, inspected
  sample is exploratory evidence, not validation.
- The four frozen result artifacts still match the SHA-256 values in the
  snapshot. New Kite data is kept under ignored `data/kite_market_data/` and
  does not feed the baseline backtest automatically.
- The existing strategy, risk, backtest, and forward-paper modules remain
  separate. The backtest requires sourced point-in-time membership, dividends,
  and benchmark TRI; today's instrument master is not an acceptable substitute.

## File-level delivery plan

| Increment | Files | Scope |
| --- | --- | --- |
| Read-only Kite authentication and history | `kite_market_data.py`, `kite_data_provider.py`, `backend/app/main.py`, `backend/app/schemas.py`, tests | Server-side session handling; protected API health, instrument refresh and bounded candle ingestion; provider contract; shared historical request limiter; retries; OHLCV validation; timestamped instrument snapshots; raw and normalized local archives. |
| Data integrity and provenance | `kite_data_provider.py`, `market_data.py`, `backtest_engine.py`, new focused tests | Expected-session checks, duplicate and gap reports, corporate-action manifest, historical symbol mapping, adjustment policy, and explicit backtest input manifests. Keep current and adjusted series separate. |
| Live stream | New Kite WebSocket service, `backend/app/main.py`, frontend live-market components, tests | Reconnect/resubscribe, stale-feed health, quote observation persistence, safe tick aggregation, and open-position monitoring. Closed daily bars remain canonical for swing signals. |
| Adaptive planning | `risk_manager.py`, `paper_trading.py`, `forward_paper.py`, `backtest_engine.py`, configuration and tests | Configurable percentage risk tiers, costs/slippage, position/sector/correlation limits, target feasibility, persisted risk configuration, and actual fill-to-stop exposure. Compare independently with frozen baseline. |
| Walk-forward and journal | `backtest_engine.py`, `forward_paper.py`, report tooling and tests | Rolling chronological evaluation, full required metrics, trade feature snapshots, MFE/MAE, failure tags, and experiment isolation. Do not use the inspected 2026 sample as untouched OOS evidence. |
| Dashboard and operations | `backend/app/`, `frontend/src/`, docs | Regime, scanner explanations, plans, risk calculator, journal, walk-forward, data health, provider health, and exact strategy/data versions. Preserve local-only authorization and no-order guarantees. |

## Current increment

`kite_data_provider.py` implements the provider interface and historical daily
data foundation. The protected local API exposes `/api/kite/health`,
`POST /api/kite/instruments/refresh`, and `POST /api/kite/historical`. Requests
are bounded by interval, chunked, limited centrally to three per second,
retried with exponential backoff and jitter, and rejected on auth or candle
integrity errors. Stored data carries source, retrieval time, interval, token,
and the explicit `unadjusted_provider_data` status. Raw provider candles are
archived separately from normalized OHLCV. Existing bars can be extended
incrementally, and current NSE instrument-master downloads receive timestamped
snapshots keyed by exchange and trading symbol. The endpoint reports session
coverage as unverified when no expected-session calendar was supplied.
The live-market dashboard now exposes connection health, current-master refresh,
and a bounded historical candle form with recent bars and explicit
adjustment/coverage labels.

The API now shares one `KiteDataProvider` instance across health, instrument
refresh, and historical-ingestion routes. Its current instrument master is
cached for six hours to avoid downloading the large NSE master once per symbol;
the protected refresh route bypasses that cache and archives a fresh snapshot.
The resumable universe-history driver preflights authenticated, orders-disabled
health and refuses bulk work until the serving process reports a fresh cache.
An initial candidate-union trial was stopped after repeated instrument-master
429 responses; 157 of 176 attempted ranges were saved and its checkpoint remains
available for resume after the API reloads the cache change. The source-side
cache and provider tests pass, but runtime adoption still requires a controlled
restart and fresh health check.

Each normalized series now has a timestamped manifest with hashes for the raw
and normalized files, observed instrument tokens, OHLCV/session diagnostics,
corporate-action status, and historical-identity status. Daily bars are trimmed
to the latest completed session where the sourced NSE calendar can establish
that boundary. Sourced NSE cash-market calendars now cover 2020–2026, including
dated amendments, Muhurat sessions, and special Saturday/Sunday sessions. The
official six-year Nifty 50 price/TRI archive and a six-year TCS Kite archive
each contain 1,487 sessions matching the calendar exactly. Kite bars remain
unadjusted and current-token mapped; the TCS series is not backtest eligible.
The local API now runs the calendar and stream source updates. The read-only
WebSocket reached LIVE for TCS, INFY, and RELIANCE with three accepted ticks
and zero reconnects; broker orders remain disabled. A fresh instrument-master
refresh currently returns HTTP 429, so bulk history requests remain gated and
the six-hour provider cache is not yet populated. 2027 remains unsupported
until its official calendar is published and reconciled.

Kite's current master is a current listing snapshot only. It cannot recover
delisted instruments or point-in-time membership. Provider candles are kept
unadjusted; the quality layer can flag large gaps and unusual volume but cannot
resolve splits, bonuses, dividends, symbol changes, or historical membership.
These data remain outside the existing strategy/backtest.

The read-only WebSocket monitor subscribes the verified Nifty 100 and paper
positions in full mode, with SDK reconnect/resubscribe, timestamp validation,
per-instrument stale-feed health, and a local JSONL tick audit trail. Kite's
full-mode exchange timestamps and cumulative volume feed separate observed
one-, five-, and fifteen-minute OHLCV bars; incomplete bars flushed on stop
remain explicitly incomplete. A stale daily scan starts a background refresh
of the full two-year Nifty 100 and Nifty 50 history through Kite Historical API.
Live daily setups and one-minute confirmations can advance the paper journal;
intraday bars remain tick-observed rather than exchange-authoritative candles.
Current Kite historical archives remain unadjusted and ineligible for
historical backtesting.

The `adaptive_risk_v1` planner defines configurable 0.25%,
0.50%, and 0.75% risk tiers with cost-aware sizing, current-equity budgets,
portfolio/sector/correlation/liquidity caps, net reward/risk checks, and gap
stress estimates. The active scanner now saves as-of feature snapshots, and
the forward paper book can select the adaptive profile explicitly. Plans store
the full config fingerprint, are manually approved, and face actual-fill risk
and portfolio rechecks. The fixed baseline remains the default. Current NSE
industry labels provide only a current, coarse correlation proxy and are not
valid historical replay inputs. Independent walk-forward comparison remains
open.

## Next acceptance gates

1. Test read-only authentication, token expiry, retry exhaustion, incremental
   updates, duplicate/missing sessions, and instrument-token changes.
2. Add a persistent historical mapping and corporate-action source with
   independent raw and adjusted records. Never infer old symbols from today's
   master.
3. Add the official 2027 NSE calendar when published, add corporate-action
   and historical-symbol sources, and require complete provenance before replay
   use. Quality alerts do not certify economic adjustment correctness.
4. Keep `STRATEGY_BASELINE_SNAPSHOT.json` and all four baseline result files
   byte-identical throughout these changes.
5. Extend the calendar and verify corporate-action and historical-symbol
   sources before admitting any Kite series to a replay.
6. Add safe intraday bar aggregation and position-monitor hooks as separate
   increments; keep all broker order endpoints disabled.

The five-year data phase now has a separate official benchmark acquisition
utility at `scripts/fetch_historical_benchmarks.py`. It writes a new archive
with price/TRI hashes only when both official series have identical session
dates. Session-calendar verification remains a separate gate, and benchmark
coverage alone cannot certify the required point-in-time constituent history.
On 30 November 2026, read-only OAuth succeeded and the local API reported
`authenticated=true`, `orders_enabled=false`. The current NSE instrument master
was archived (10,371 rows). A bounded INFY request returned 11 daily candles
for 26 November–10 December 2021; those candles are explicitly unadjusted,
calendar coverage was unverified, and they are not backtest eligible. Attempts
to extend across the 180-day chunk boundaries exposed repeated daily candles.
The chunk cursor now advances by calendar date for daily bars. On 1 December,
the current local API was restarted, the declared `kiteconnect==5.2.2` client
was installed in the project virtual environment, and an authenticated
read-only WebSocket was verified with live ticks. Instrument-master refresh
still receives HTTP 429, so the full-range ingest cannot safely resume yet.

The existing 2026 membership reversal now uses source-attributed dated events
in `nifty500_membership.py`; older semi-annual and ad-hoc changes still need to
be reconciled from NSE Indices releases before the point-in-time universe is
complete.

## Verification record

The 90-test Python suite, 13-test backend API suite, frozen baseline hash guard,
and frontend production build pass locally. They run with
`./.venv/bin/python -m unittest test_adaptive_risk test_kite_data_provider
test_kite_market_data test_kite_live_stream test_strategy_baseline -v`,
`./.venv/bin/python -m unittest discover -s
backend/tests -v`, and `npm run build` from `frontend/`. The system Python does
not include pandas; use the repository virtual environment. No live Kite
credentials or provider requests are needed by the tests.

## Live swing analysis increment (7 December 2026)

- File audit: `kite_market_data.py` owns secure daily Kite auth; `kite_data_provider.py` owns bounded REST history and instrument mapping; `kite_live_stream.py` already handled quote WebSocket lifecycle and open-position exit callbacks; `technical_engine.py`/`stock_screener.py` use completed daily candles only; `forward_paper.py` writes `forward_trades`; `frontend/src/App.tsx` preserves the five existing navigation pages.
- Gap found: manual stream defaulted to three symbols, intraday bars were one-minute observations only, the Nifty 100 was not auto-subscribed, and scanner strategy inputs excluded live prices. Queued limit touches were recorded but did not create live paper fills.
- Implemented: automatic Nifty 100 EQ subscriptions reuse the current instrument snapshot; WebSocket ticks now aggregate 1/5/15-minute OHLC and cumulative-volume deltas, reject duplicate/out-of-order ticks, persist observations and restore the current session after a restart; instrument-level freshness feeds live health.
- Implemented: protected `/api/live-swing` overlays live quotes and completed one-minute candle/volume checks on up to 10 core-qualified daily setups. The existing Scanner page shows feed/auth/subscription health, live price, pivot, volume, status and timestamps. Live queued fills and confirmed `SETUP_WATCH` fills write to the existing forward book after configured risk/capital/idempotency gates; stop/target quote exits continue using the same ledger. No broker order endpoints were enabled.
- Runtime gate: the latest local full-universe scan is still dated 30 November 2026 while the expected completed session is 4 December. The live scanner therefore fails closed until a fresh daily full-universe scan is available. New code still requires a backend restart, authenticated Nifty 100 live-feed verification, a paper-entry/exit scenario, full test suites and frontend build before live-session acceptance can be claimed.

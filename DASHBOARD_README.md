# Local Nifty 100 paper-trading dashboard

The React dashboard is served by a loopback-only FastAPI service. Its main navigation is:

1. **Scanner** — up to 10 fresh, qualified Nifty 100 daily setups, live paper status, and market-data controls.
2. **P&L Calendar** — realized net P&L by exit session; records with unknown costs remain visible in date detail but are excluded from net totals.
3. **Trade History** — daily, weekly, monthly, and custom filters; strategy/status/outcome filters; trade details and Kite daily-chart context.
4. **Strategy Analytics** — version-separated forward results and the frozen historical baseline.
5. **Settings** — validated risk defaults, entry pause, risk profile, audit history, and provider health.

No strategy is currently validated for untouched out-of-sample trading. `baseline_v1` remains exploratory, and the dashboard labels that status. Do not interpret paper results as proof of historical profitability.

## Safety and freshness

- Scanner rows appear only when the newest scan metadata proves every Nifty 100 symbol and the benchmark match the expected completed NSE session.
- A newer stale or partial run hides candidates. The API does not fall back to an older fresh scan.
- The automatic paper engine requires a fresh, complete daily scan before identifying the session's setup. During the next session, fresh Kite ticks and a completed one-minute candle may confirm the setup and create a risk-checked paper fill.
- Fill quantity is bounded by signal-date liquidity and the configured participation limit. Risk, deployment, position, daily-loss, drawdown, and daily-entry limits are checked again at execution.
- Stop, target, and time exits update the paper journal. Fresh in-session Kite quote ticks can trigger simulated stop/target exits for open positions subscribed to the stream.
- Kite is read-only. There is no live-order toggle or broker order placement.
- Pausing automatic entries does not stop monitoring or exiting existing paper positions.

## Start locally

From the repository root:

```sh
.venv/bin/pip install -r backend/requirements.txt
./scripts/run_local_api.sh
```

The script creates a random `PKSCREENER_API_TOKEN` in the ignored `.env` on first run and binds the API to `127.0.0.1:8000`. In another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open <http://127.0.0.1:5173> and enter the token from `.env`. Requests require that token and non-loopback clients are rejected. Keep `.env`, access tokens, scans, and local databases out of Git.

PostgreSQL is optional for refreshing retained legacy history and the old watchlist endpoints. New automatic paper trading is stored in `data/forward_paper.sqlite3` and continues without PostgreSQL. When the legacy database is unavailable, the unified history API uses retained ledger snapshots and reports that legacy refresh is unavailable.

## Connect Kite

1. Add the Kite app credentials and callback to the ignored `.env`:

   ```text
   KITE_API_KEY=your-api-key
   KITE_API_SECRET=your-api-secret
   KITE_REDIRECT_URL=http://127.0.0.1:8000/api/kite/callback
   ```

2. Restart the API and choose **Settings → Kite connection and market-data tools → Connect Kite**.
3. Refresh the current NSE instrument master when the page reports it is missing or old.

Kite’s access token is held in API-process memory; reconnect after expiry or an API restart. The backend checks every 15 seconds and keeps the verified Nifty 100 plus open/queued paper symbols on one reconnecting **full-mode** stream using the current NSE EQ instrument master. The full-mode packets provide exchange timestamps and cumulative traded volume; market-depth fields are not retained in the observation journal. The Scanner screen can refresh the 2-year, 100-stock daily setup scan from Kite Historical API, including the Nifty 50 benchmark, with strict per-symbol and benchmark session freshness checks. Live-qualified setups require a completed one-minute candle closing above the breakout level with at least 70% close strength, a 1.5× current-session volume threshold versus the 20-day full-session average, and extension within the existing 5% cap. A stale quote, missing candle, missing volume baseline, or failed daily freshness gate cannot trigger an entry. Live entries use the existing `forward_trades` ledger and saved risk controls. Open positions use fresh tick triggers for simulated stop/target exits. Manual subscriptions remain available for observation. Intraday archives are tick-observed only; current Kite historical archives remain unadjusted and ineligible for historical backtesting.

If Kite is unconfigured, unauthenticated, disconnected, or stale, live setup confirmation and quote-triggered entries/exits are marked unavailable. The daily swing scan still uses completed-session candles and stays fail-closed on stale or partial data.

## Automatic paper execution assumptions

- Signals queue once per fresh session and execute only on the immediately following NSE session.
- The entry limit is the saved reference. If the session opens below the limit, the simulator uses the open with configured slippage capped at the limit. A higher open requires the daily low to touch the limit; no touch cancels the entry. Same-day target touches after a higher open are not credited when OHLC cannot prove ordering.
- Partial fills are limited using the signal-date 20-session average volume; the entry session’s final volume is not used to decide fill capacity.
- A quote-triggered stop uses the observed Kite quote as a simulated market exit with configured adverse slippage and estimated fees. A quote-triggered target uses a limit fill at the target, with applicable fees and no adverse exit slippage. Stale and out-of-session quotes are ignored.
- Daily bars continue to provide stop, target, gap, and time-exit handling. Kite quote exits are persisted as trigger events. None of these actions place broker orders.
- Limits in Settings are validated and saved with an audit record. Defaults are research starting points, not optimized settings.

The active write model is the SQLite `forward_trades` table. `canonical_trade_ledger` is a merged, read-only history projection. Existing Postgres manual trade/position rows remain preserved and are shown with their source and unknown costs. Legacy create/close endpoints return `410 Gone`; duplicate candidates show peer IDs and conflicts for review, without deduplication.

## Daily scan schedule

The optional macOS LaunchAgent runs the daily paper scan at 17:30 local time on weekdays:

```sh
./scripts/install_daily_paper_agent.sh
./scripts/uninstall_daily_paper_agent.sh
```

The runner skips dates not recognized by the configured NSE calendar, duplicate sessions, and dates without an expected completed session. The Mac user session and machine must be available. Logs are under `data/logs/`. Check the Scanner freshness badge before relying on a run; a failed scan does not advance paper state.

## Useful API endpoints

- `GET /api/health` — local API, database, expected scan, and order-disabled status.
- `GET /api/dashboard` — dashboard freshness and risk limits.
- `GET /api/forward-paper` — automatic paper journal, settings, and summary.
- `GET /api/trade-ledger` — forward-book summary plus canonical merged history snapshot.
- `GET /api/forward-paper/live-monitor` — quote freshness and stop/target status.
- `GET /api/live-swing` — up to 10 daily-qualified setups with live price, pivot, volume, confirmation state, market/feed health, and freshness.
- `GET /api/kite/stream/intraday?interval_minutes=1|5|15` — tick-observed candles with completed/forming flags.
- `GET /api/kite/health`, `GET /api/kite/stream`, `GET /api/kite/stream/observations` — read-only provider state.
- `POST /api/kite/historical` — fetch/cache daily or intraday history for chart context and diagnostics. Results are not backtest eligible by default.

Older `POST /api/portfolio`, `/api/paper-trades`, and manual close routes return `410 Gone`. Their `GET` history routes remain for backward compatibility and legacy records are preserved.

## Research data and backtests

The latest five-year foundation audit is incomplete: 524 stock archives span 1 April 2025–26 November 2026; point-in-time membership spans 25 May–26 November 2026; action completeness is unverified; and current Kite history is unadjusted. Do not substitute current constituents for historical membership or call the six-month 12-trade baseline validated. See [FOCUSED_SWING_APP_PLAN.md](FOCUSED_SWING_APP_PLAN.md), [BASELINE_MIGRATION_MAP.md](BASELINE_MIGRATION_MAP.md), and [BACKTEST_README.md](BACKTEST_README.md).

## Verification

```sh
.venv/bin/python -m unittest discover -v
.venv/bin/python -m unittest discover -s backend/tests -v
cd frontend && npm run build
```

# Phase 7: local dashboard

The forward paper panel supports two risk profiles: fixed baseline (default)
and adaptive risk. The adaptive profile records its setup score, selected
tier, cost-adjusted budget, actual fill risk, sector/industry group and any
risk rejection reason. New adaptive plans require manual approval; a fill that
exceeds the saved budget or aggregate portfolio checks is cancelled. The
quality score is a deterministic feature score, not a probability. Current
NSE industry classifications can be refreshed in Live Market; they are
current-only and the industry correlation group is a proxy, so they are not
used for historical replay.

The dashboard is a React + TypeScript + MUI app backed by a loopback FastAPI
service. The manual portfolio uses PostgreSQL; the automated forward paper book
uses a local SQLite journal so it remains available independently of PostgreSQL.
Kite Connect integration is read-only; no real order-placement route exists.

## Safety behavior

- Candidate data is shown only when the newest scan metadata proves that the
  benchmark and every stock row match the expected NSE session.
- A newer stale or partial run hides all candidate rows; the API never falls
  back to an older apparently fresh scan.
- Portfolio mark prices and unrealized P&L are shown only from a fresh scan.
- Python supplies the displayed risk limits. The dashboard does not calculate
  trade size or submit orders.
- PostgreSQL downtime leaves the freshness display available while watchlist
  and portfolio editing are disabled.

## Local setup

1. Create a local PostgreSQL database named `pkscreener_ai`, and set
   `DATABASE_URL`, for example:

   ```sh
   export DATABASE_URL='postgresql+psycopg://localhost/pkscreener_ai'
   ```

2. Install the API dependencies and start the API from the project root. On first launch, the script creates a random local token in ignored `.env`:

   ```sh
   .venv/bin/pip install -r backend/requirements.txt
   ./scripts/run_local_api.sh
   ```

3. In a second terminal, install and start the dashboard:

   ```sh
   cd frontend
   npm install
   npm run dev
   ```

The frontend is served at `http://127.0.0.1:5173`; API requests are proxied to
`127.0.0.1:8000`. Enter the token from `.env` when the dashboard prompts. The API
also rejects non-loopback peers and authenticated routes require that token.

## API routes

- `GET /api/health` — local API, database, and scan status.
- `GET /api/dashboard` — freshness status, risk limits, watchlist, and positions.
- `GET /api/watchlist`, `POST /api/watchlist`, `DELETE /api/watchlist/{symbol}`.
- `GET /api/portfolio`, `POST /api/portfolio`,
  `POST /api/portfolio/{id}/close` for manually recorded positions.
- `GET /api/forward-paper` — daily simulated positions, pending setups, scorecard, and history.
- `PUT /api/forward-paper/mode` — `manual`, `ask`, or `auto`; all modes control simulation only.
- `POST /api/forward-paper/{id}/approve` — confirm a pending setup for next-session simulated entry.
- `GET /api/paper-trades`, `POST /api/paper-trades`,
  `POST /api/paper-trades/{id}/close` for the older manual simulation journal.

Paper-trade limits use the deterministic Python risk configuration. The
journal reports realized P&L, win rate, and profit factor before costs; it does
not claim a validated strategy result or send orders. Historical evaluation
still requires the separate, provenance-checked backtest data bundle.

Telegram alerts are off unless `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are
set in the local API process environment. The dashboard sends only after a
manual confirmation and only when a fresh validated scan has candidates. The
alert sends candidate symbols/statuses and the scan date to Telegram, so using
this optional feature transmits those details outside the device. Never place
the bot token in source files or commit it. No alert is sent by default.


## Forward paper tracking

The installed LaunchAgent runs the full qualified-universe scan at 17:30 local
time on weekdays. A session is recorded only when all stock rows and the
benchmark pass the NSE freshness gate. Install/reload it with
`./scripts/install_daily_paper_agent.sh`; remove it with
`./scripts/uninstall_daily_paper_agent.sh`. Logs are written under
`data/logs/`. The Mac user session must be active and the machine available.

`manual` waits for a click before each simulated next-session entry. `ask`
automatically queues deterministic rule scores of at least 90% and waits for
confirmation below 90%. `auto` queues every eligible setup for simulated
next-session execution. The displayed score is not a probability estimate.
The paper journal is `data/forward_paper.sqlite3`. P&L estimates statutory
charges and 5 bps per-side slippage, and assumes zero broker brokerage. Sourced
dividend actions can be imported with
`python scripts/import_dividend_actions.py path/to/dividend_actions.csv` using
columns `symbol`, `ex_date` (YYYY-MM-DD), `dividend_per_share`, `source`, and
`source_url` (HTTPS). The importer is idempotent and backfills positions held
through an already processed ex-date; an action file does not prove complete
dividend coverage. The dashboard reports credited cash and keeps
total-return status unverified until coverage is independently established.
# Strategy intelligence

The dashboard includes a read-only strategy intelligence panel backed by
`GET /api/strategy-intelligence`. It presents non-gating feature measurements
and descriptive MFE/MAE and loss-tag summaries for the saved baseline trades.
The panel keeps these exploratory observations separate from historical
backtest and forward-paper performance. The current 12-trade sample is not an
untouched validation set; no win-rate improvement is claimed. See
`STRATEGY_INTELLIGENCE_IMPLEMENTATION_PLAN.md` and
`STRATEGY_EXPERIMENT_COMPARISON.md` for the data limitations and blocked tests.

## Optional Kite Connect live quotes

The dashboard can display current NSE quote snapshots for the local Nifty 500
universe, ranked by change from the previous close and enriched with volume and
estimated turnover. This lets the live panel surface active stocks without
waiting for the daily Yahoo-based technical scan. The historical strategy scan
still uses adjusted Yahoo candles; this live quote panel does not replace that
history, create strategy signals, or advance paper trades. Live market data
requires the Connect plan selected in the Kite developer console; the free
Personal API plan does not include real-time market data. Kite access tokens
expire at 06:00 IST the next day.

1. Create/subscribe to a Kite Connect app and register this redirect URL:
   `http://127.0.0.1:8000/api/kite/callback`
2. Add its API key and secret to the ignored local `.env`:

   ```sh
   KITE_API_KEY=your-api-key
   KITE_API_SECRET=your-api-secret
   KITE_REDIRECT_URL=http://127.0.0.1:8000/api/kite/callback
   ```

3. Restart `./scripts/run_local_api.sh`, then click **Connect Kite** in the live
   market panel and authorize the local session. The short-lived access token is
   held in the backend process memory and is not written to Git or `.env`.
   Reconnect after the daily expiry or after restarting the backend.

The dashboard requests read-only quotes for the Nifty 500 list once per minute.
Quotes do not change EOD signal rules or advance paper trades; no Kite order API
is called. A separate WebSocket monitor accepts up to 3,000 explicitly selected
current NSE EQ symbols, saves validated quote observations to local JSONL, and
reports reconnect and stale-feed state. Refresh the current instrument master
before starting the stream. The stream does not aggregate intraday bars or feed
signals, paper trades, or position monitoring. See the
[Kite WebSocket documentation](https://kite.trade/docs/connect/v3/websocket/)
for provider limits and message behavior.
See [Kite quote docs](https://kite.trade/docs/connect/v3/market-quotes/),
[Kite authentication docs](https://kite.trade/docs/connect/v3/user/), and
[Kite API pricing](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-are-the-charges-for-kite-apis).

### Kite historical candles (local API)

The live-market dashboard shows Kite connection health, current instrument
snapshot status, and a form for fetching and archiving historical NSE candles.
The protected local API provides:

- `GET /api/kite/health` — local configuration, authorization, and archive status.
- `GET /api/kite/quality?symbol=INFY&interval=day` — validate an archived series
  and read its latest provenance manifest.
- `GET /api/kite/stream` — read the WebSocket state and latest tick freshness.
- `POST /api/kite/stream/start` — subscribe to symbols in the latest instrument
  snapshot, for example `{"symbols":["INFY","RELIANCE"]}`.
- `POST /api/kite/stream/stop` — disconnect and clear subscriptions.
- `POST /api/kite/instruments/refresh` — download and archive the current NSE
  instrument master. It does not reconstruct past universe membership.
- `POST /api/kite/historical` — fetch and persist candles. Send JSON such as:

  ```json
  {"symbol":"INFY","interval":"day","start_date":"2026-01-01","end_date":"2026-11-27"}
  ```

  Include the local API bearer token in the `Authorization` header. Daily
  history is bounded to ten years per request; intraday intervals have shorter
  limits. The response includes candle rows and archive filenames.

Each ingestion writes normalized candles, a raw response archive, and a
timestamped SHA-256 provenance manifest. The manifest records corporate actions
and historical symbol identity as unverified and always marks the series
ineligible for backtesting. The API checks expected sessions only where the
repository has a sourced calendar (currently 2026); coverage outside that year
is explicitly unverified. It also flags duplicate/unexpected sessions, zero
volume, large price gaps, and volume spikes. Do not use these records as
backtest inputs until corporate actions, historical symbol mappings,
point-in-time universe coverage, and benchmark provenance pass their separate
integrity gates. The endpoints are read-only with respect to the broker; no
order-placement API is called.

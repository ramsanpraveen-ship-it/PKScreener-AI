# PKScreener-AI

Local research and automatic paper-trading dashboard for NSE Nifty 100 swing setups. The product focuses on five pages: Scanner, P&L Calendar, Trade History, Strategy Analytics, and Settings. Python owns signal qualification, sizing, costs, and risk decisions; optional language-model explanations cannot change them.

> Research software only. Kite access is read-only. No live broker order placement is enabled.

## Current research status

- The scanner is limited to the verified current Nifty 100 snapshot and returns at most 10 qualified candidates. It fails closed when the latest scan does not prove complete, fresh stock and benchmark dates.
- `baseline_v1` is exploratory. There are currently zero strategies validated for untouched out-of-sample trading; the UI labels this limitation.
- The saved baseline replay has 12 trades over six months. It is not evidence of a profitable strategy.
- The five-year data audit is incomplete: stock archives cover 1 April 2025–26 November 2026, and point-in-time membership intervals cover 25 May–26 November 2026. Corporate-action completeness and Kite adjustment provenance are also unverified.
- As checked on 7 December 2026, the latest completed session before the close is 4 December. The Scanner screen can start a full Nifty 100 daily refresh from Kite Historical API when the validated scan is stale. The live layer subscribes the verified universe in full mode for exchange timestamps and traded volume; the resulting daily setups are still gated by the per-symbol and benchmark freshness manifest.

## Paper execution

Qualified fresh daily signals queue automatically without manual approval. On the following session, a fresh Kite tick can trigger a risk-checked simulated limit fill; quote timestamp and fill assumptions are recorded in the existing `forward_trades` ledger. The completed daily bar reconciles same-session stop/target behavior at the close. Live-qualified `SETUP_WATCH` rows require a completed one-minute candle, strong close, volume threshold, and extension limit before they can create a paper fill.

Open positions continue through stop, target, and maximum-holding rules. When Kite is authenticated, the API subscribes the verified Nifty 100 universe plus eligible paper positions on one reconnecting read-only stream. Fresh stop quotes include configured adverse slippage; target limits fill at the target without adverse exit slippage. Stale, delayed, or out-of-session ticks cannot create a fill. If Kite is unavailable, live entries and quote exits pause; completed daily-bar processing remains separate.

Defaults include ₹100,000 starting capital, ₹60,000 maximum deployment, three positions, ₹20,000 maximum position value, 0.75% maximum risk per trade, 1.5% aggregate open risk, 2% daily loss limit, 10% drawdown limit, three entries per day, minimum 2.0 net reward-to-risk, and a 20-session maximum hold. These are research defaults, not optimized settings. Settings changes are validated and audit logged. Pausing new entries does not stop monitoring of open positions.

The SQLite `forward_trades` table is the only active paper-trade write model. `canonical_trade_ledger` is a read-only history projection that preserves legacy Postgres records. Legacy manual trade and portfolio create/close APIs return `410 Gone`; their existing records and read paths are retained. Possible cross-store duplicate rows are flagged for human review and are never silently merged.

## Local setup

Requirements: Python 3.10+, Node.js 20+, and npm. PostgreSQL is optional and is used only to refresh retained legacy history and serve older watchlist data; the forward paper book is local SQLite.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -r backend/requirements.txt
cd frontend && npm ci
```

Start the API from the repository root. On first start, the script creates a random local bearer token in the ignored `.env` file and binds only to loopback:

```sh
./scripts/run_local_api.sh
```

In another terminal, start the dashboard:

```sh
cd frontend
npm run dev
```

Open <http://127.0.0.1:5173> and enter `PKSCREENER_API_TOKEN` from `.env`. The API rejects non-loopback clients and protects authenticated routes with that token. See [DASHBOARD_README.md](DASHBOARD_README.md) for operating details.

## Kite setup

Add the Kite app key, secret, and loopback callback to the ignored `.env` file, restart the API, and use **Connect Kite** in Settings → Kite connection and market-data tools. The callback is `http://127.0.0.1:8000/api/kite/callback`. The access token is held in backend memory and expires; reconnect after expiry or an API restart. Refresh the current NSE instrument master before using the WebSocket monitor. After Kite connects, the Scanner automatically starts a two-year daily Nifty 100 and Nifty 50 scan from Kite Historical API when the latest validated scan is stale. The stream uses Kite full mode for live exchange timestamps and volume. Kite data remains read-only and its current historical archives are not accepted as backtest inputs.

## Daily paper scan

For scheduled runs on macOS, install the optional LaunchAgent with `./scripts/install_daily_paper_agent.sh`. It runs `scripts/run_daily_paper.sh` on weekdays after the configured session cutoff. The runner skips weekends, holidays, duplicate sessions, and sessions not covered by the NSE calendar. Logs are written under `data/logs/`. Remove it with `./scripts/uninstall_daily_paper_agent.sh`.

Before interpreting a scan, confirm the Scanner page reports `FRESH` for the expected NSE session. A stale or partial scan hides candidates and does not advance the paper journal. Never use an older scan as a substitute for the expected date.

## Validation

```sh
.venv/bin/python -m unittest discover -v
.venv/bin/python -m unittest discover -s backend/tests -v
cd frontend && npm run build
```

See [FOCUSED_SWING_APP_PLAN.md](FOCUSED_SWING_APP_PLAN.md) for phases, evidence, and remaining gates; [BASELINE_MIGRATION_MAP.md](BASELINE_MIGRATION_MAP.md) for the repository audit; and [BACKTEST_README.md](BACKTEST_README.md) for historical replay requirements. Do not call the current strategy validated or profitable until point-in-time membership, adjusted price/action history, and untouched walk-forward evaluation pass.

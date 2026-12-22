from contextlib import asynccontextmanager
import asyncio
import csv
from datetime import datetime, time as datetime_time
import json
import logging
from pathlib import Path
import re
import os
import secrets
import threading
import time

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nse_calendar import IST, get_expected_nse_sessions, get_latest_expected_nse_session, is_nse_trading_day
from .db import SessionLocal, get_db, initialize_database
from .models import PaperTrade, PortfolioPosition, WatchlistItem
from .trade_ledger import normalize_legacy_records
from .scan_service import load_latest_scan
from swing_universe import (
    UNIVERSES, available_swing_universes, get_active_swing_universe_id,
    load_swing_universe, refresh_swing_universe, set_active_swing_universe_id,
    swing_universe_status,
)
from nifty100_universe import get_verified_nifty100_manifest, load_nifty100_universe
from .schemas import (
    KiteHistoricalRequest, KiteStreamRequest, ManualCloseRequest, ManualPositionRequest,
    PaperTradeCloseRequest, PaperTradeRequest, TelegramAlertRequest,
    WatchlistRequest, SwingUniverseRequest,
)
from paper_trading import summarize_paper_trades
from telegram_alerts import send_telegram_alert, telegram_configured
from forward_paper import (
    get_forward_book, get_mode, set_mode, sync_canonical_trade_ledger,
    get_risk_profile, set_risk_profile, log_risk_config_change, get_risk_config_audit,
    process_live_quote_observation, _next_nse_session,
)
from adaptive_risk import AdaptiveRiskConfig, load_config as load_adaptive_risk_config, save_config as save_adaptive_risk_config
from kite_market_data import KiteMarketDataError, begin_login as begin_kite_login, get_auth_state as get_kite_auth_state
from kite_market_data import exchange_request_token, get_live_quotes
from kite_data_provider import (
    HistoricalDataService, InstrumentMasterService, KiteDataProvider,
    MarketDataQualityService, MarketDataRepository,
)
from kite_live_stream import kite_live_stream
from live_swing import LiveSwingScanner
from intraday_engine import (
    STRATEGIES as INTRADAY_STRATEGIES, IntradayRiskConfig,
    audit_local_intraday_observations, process_intraday_live_quote_observation,
    build_live_stock_analysis, evaluate_live_forward_signals, summarize_live_market_context,
    enter_intraday_paper_trade, target_price_for_minimum_net_reward_risk,
    qualify_live_entry_v2,
    square_off_intraday_positions,
    expire_intraday_positions_after_session,
)
from sector_classifications import SectorClassificationError, SectorClassificationService


PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIVE_SWING_SCANNER = LiveSwingScanner(PROJECT_ROOT)
PAPER_STREAM_SUBSCRIPTION_LOCK = threading.RLock()
DAILY_SCAN_REFRESH_LOCK = threading.RLock()
DAILY_SCAN_REFRESH_STATE = {"status": "IDLE", "started_at": None, "completed_at": None,
                            "expected_session": None, "error": None}
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&._-]{1,32}$")
KITE_MAX_HISTORY_DAYS = {
    "day": 3650, "60minute": 90, "30minute": 60, "15minute": 30,
    "10minute": 30, "5minute": 14, "3minute": 7, "minute": 3,
}
KITE_DATA_PROVIDER = KiteDataProvider()
logger = logging.getLogger(__name__)
_STREAM_UNIVERSE_ID = get_active_swing_universe_id()
_STREAM_UNIVERSE_SYMBOLS = None
_STREAM_RECOVERY_LAST_ATTEMPT = 0.0
_INTRADAY_SIGNAL_CHECK_LOCK = threading.RLock()
_INTRADAY_LAST_SIGNAL_CHECK_MINUTE = {}

kite_live_stream.add_tick_listener(process_live_quote_observation)


def _process_live_intraday_quote(observation):
    if not isinstance(observation, dict) or observation.get("source") != "kite_connect_websocket":
        return
    try:
        path = PROJECT_ROOT / "data" / "intraday_risk_config.json"
        config = IntradayRiskConfig(**json.loads(path.read_text(encoding="utf-8"))).validate() if path.is_file() else IntradayRiskConfig().validate()
        process_intraday_live_quote_observation(observation, config=config)
        if not config.automatic_paper_trading_enabled or not config.allow_unvalidated_experimental:
            return
        symbol = str(observation.get("symbol", "")).upper()
        if observation.get("timestamp_basis") != "exchange" or not observation.get("exchange_timestamp"):
            return
        quote_time = datetime.fromisoformat(str(observation["exchange_timestamp"]).replace("Z", "+00:00"))
        bar_minute = quote_time.astimezone(IST).strftime("%Y-%m-%dT%H:%M")
        with _INTRADAY_SIGNAL_CHECK_LOCK:
            if _INTRADAY_LAST_SIGNAL_CHECK_MINUTE.get(symbol) == bar_minute:
                return
            _INTRADAY_LAST_SIGNAL_CHECK_MINUTE[symbol] = bar_minute
            if len(_INTRADAY_LAST_SIGNAL_CHECK_MINUTE) > 5000:
                _INTRADAY_LAST_SIGNAL_CHECK_MINUTE.clear()
        universe = set(load_nifty100_universe())
        if symbol not in universe:
            return
        quote = next((row for row in kite_live_stream.latest_quotes()
                      if row.get("symbol") == symbol and row.get("fresh") is True), None)
        if not quote:
            return
        all_quotes = kite_live_stream.latest_quotes()
        context = summarize_live_market_context(all_quotes, universe=universe)
        try:
            benchmark_change = float(context["nifty50_change_pct"])
            breadth = float(context["nifty100_advancing_pct"])
            price = float(observation["last_price"])
            previous_close = float(quote["ohlc"]["close"])
            gap = (float(quote["ohlc"]["open"]) / previous_close - 1.0) * 100
            volume = float(quote.get("volume") or 0)
            turnover = price * volume
            spread = float(quote["best_ask"]) - float(quote["best_bid"])
            spread_pct = spread / ((float(quote["best_ask"]) + float(quote["best_bid"])) / 2) * 100
            if not all(map(lambda value: value == value and abs(value) != float("inf"),
                           (benchmark_change, breadth, price, previous_close, gap,
                            turnover, spread_pct))) or previous_close <= 0:
                return
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return
        # Entry qualification is stock-specific. Broad-market direction and
        # breadth still size the risk below, but must not veto an individual
        # Nifty 100 breakout when that stock passes its own liquidity/gap rules.
        if (abs(gap) > 3.0 or spread_pct > config.maximum_spread_pct
                or turnover < config.minimum_average_daily_traded_value):
            return
        bars = kite_live_stream.intraday_bars(1, include_forming=False, symbol=symbol)
        signals = evaluate_live_forward_signals(symbol, bars)
        for event in signals:
            event_time = datetime.fromisoformat(event["signal_timestamp"])
            event_time = event_time.replace(tzinfo=IST) if event_time.tzinfo is None else event_time
            # A symbol's first tick in the next minute may arrive late. The
            # quote itself still has the stricter three-second freshness gate.
            if not 0 <= (quote_time.astimezone(IST) - event_time.astimezone(IST)).total_seconds() <= 60:
                continue
            if not qualify_live_entry_v2(event["strategy_id"], bars, event["signal_timestamp"])["qualified"]:
                continue
            try:
                live_vwap = float(quote.get("average_price") or 0)
            except (TypeError, ValueError):
                live_vwap = 0.0
            if (event["strategy_id"] == "vwap_reclaim_breakout"
                    and (live_vwap <= 0 or price <= live_vwap)):
                continue
            stop = min(event["signal_bar_low"], price * 0.995)
            if stop <= 0 or stop >= price:
                continue
            target = target_price_for_minimum_net_reward_risk(
                price, stop, config.minimum_net_reward_risk)
            signal = {
                **event, "entry_confirmed": True, "entry_price": price,
                "signal_vwap": live_vwap,
                "stop_loss": stop,
                "target_price": target,
                "exchange_timestamp": observation["exchange_timestamp"],
                "timestamp_basis": "exchange",
                "quote_age_seconds": float(quote.get("age_seconds", 99)),
                "liquidity_qualified": True, "market_filters_passed": True,
                "market_risk_mode": "REDUCED" if benchmark_change < 0 or breadth < 50 else "STANDARD",
                "confidence_pct": 0,
            }
            enter_intraday_paper_trade(signal, config=config)
    except Exception as error:
        logger.warning("Intraday paper exit monitor failed for %s (%s)",
                       observation.get("symbol", "unknown"), type(error).__name__)


kite_live_stream.add_tick_listener(_process_live_intraday_quote)


def _square_off_due_intraday_positions():
    path = PROJECT_ROOT / "data" / "intraday_risk_config.json"
    config = (IntradayRiskConfig(**json.loads(path.read_text(encoding="utf-8"))).validate()
              if path.is_file() else IntradayRiskConfig().validate())
    return square_off_intraday_positions(kite_live_stream.latest_quotes(), config=config)


def _process_live_swing_entry(observation):
    if not isinstance(observation, dict) or observation.get("source") != "kite_connect_websocket":
        return
    setup = LIVE_SWING_SCANNER.setup_for_symbol(observation.get("symbol", ""))
    if setup is None or setup.get("candidate_status") != "SETUP_WATCH":
        return
    try:
        state = LIVE_SWING_SCANNER.evaluate(kite_live_stream)
        live_setup = next((row for row in state.get("setups", [])
                           if row.get("symbol") == observation.get("symbol")), None)
        if live_setup and live_setup.get("live_status") == "BREAKOUT_CONFIRMED":
            from forward_paper import process_live_setup_entry
            process_live_setup_entry(observation, live_setup)
    except Exception as error:
        logger.warning("Live swing paper entry check failed for %s (%s)",
                       observation.get("symbol", "unknown"), type(error).__name__)


kite_live_stream.add_tick_listener(_process_live_swing_entry)


async def _automatic_paper_quote_subscriptions():
    """Keep live paper monitoring and stale daily analysis active without UI polling."""
    while True:
        if get_kite_auth_state().get("authenticated"):
            try:
                await asyncio.to_thread(ensure_paper_position_stream)
            except Exception as error:
                detail = getattr(error, "detail", str(error))
                logger.warning("Automatic paper quote subscription check failed (%s): %s",
                               type(error).__name__, detail)
            try:
                await asyncio.to_thread(_start_daily_scan_refresh, _expected_session())
            except Exception as error:
                logger.warning("Automatic Kite historical scan check failed (%s)", type(error).__name__)
        try:
            squareoff = await asyncio.to_thread(_square_off_due_intraday_positions)
            if squareoff.get("pending_symbols"):
                logger.error("Intraday square-off is waiting for fresh quotes for: %s",
                             ", ".join(squareoff["pending_symbols"]))
            expired = await asyncio.to_thread(expire_intraday_positions_after_session)
            if expired:
                logger.error("Prior-session intraday positions expired without realized P&L: %s",
                             ", ".join(row["symbol"] for row in expired))
        except Exception as error:
            logger.warning("Intraday square-off reconciliation failed (%s)", type(error).__name__)
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app):
    try:
        initialize_database()
        app.state.database_initialized = True
    except Exception:
        # Keep read-only scanner status available while the local database is configured.
        app.state.database_initialized = False
    subscription_task = asyncio.create_task(_automatic_paper_quote_subscriptions())
    yield
    subscription_task.cancel()
    try:
        await subscription_task
    except asyncio.CancelledError:
        pass
    kite_live_stream.stop()


app = FastAPI(
    title="PKScreener-AI Local API",
    version="1.0.0",
    description="Local NSE cash-equity research API. It does not submit orders.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.middleware("http")
async def require_local_api_token(request, call_next):
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "localhost"}:
        return JSONResponse({"detail": "Local API access only"}, status_code=403)
    if request.url.path in {"/api/health", "/api/kite/callback"}:
        return await call_next(request)
    configured = os.environ.get("PKSCREENER_API_TOKEN", "")
    supplied = request.headers.get("Authorization", "")
    expected = f"Bearer {configured}" if configured else ""
    if not configured:
        return JSONResponse({"detail": "Local API token is not configured"}, status_code=503)
    if not secrets.compare_digest(supplied, expected):
        return JSONResponse({"detail": "Authentication required"}, status_code=401)
    return await call_next(request)


def _expected_session():
    return str(get_latest_expected_nse_session())


def _scan(universe_id=None):
    return load_latest_scan(PROJECT_ROOT, _expected_session(), universe_id=universe_id)


def _run_daily_scan_refresh(expected_session, universe_id):
    try:
        from stock_screener import run_stock_screener
        run_stock_screener(universe_id=universe_id)
        scan = _scan(universe_id)
        if scan.get("status") != "FRESH" or scan.get("expected_session") != expected_session:
            raise RuntimeError(scan.get("message") or "Kite historical data did not produce a fresh full-universe scan.")
        result = {"status": "FRESH", "completed_at": datetime.now(IST).isoformat(),
                  "expected_session": expected_session, "error": None,
                  "universe_id": universe_id,
                  "qualified_candidates": len(scan.get("candidates", []))}
    except Exception as error:
        result = {"status": "FAILED", "completed_at": datetime.now(IST).isoformat(),
                  "expected_session": expected_session,
                  "universe_id": universe_id,
                  "error": str(error)[:320] or type(error).__name__}
    with DAILY_SCAN_REFRESH_LOCK:
        DAILY_SCAN_REFRESH_STATE.update(result)


def _daily_scan_refresh_status():
    with DAILY_SCAN_REFRESH_LOCK:
        state = dict(DAILY_SCAN_REFRESH_STATE)
    scan = _scan()
    state["historical_scan_status"] = scan.get("status")
    state["latest_data_date"] = scan.get("latest_data_date")
    selected_universe_id = get_active_swing_universe_id()
    if state.get("status") == "RUNNING" and state.get("universe_id") != selected_universe_id:
        state["queued_universe_id"] = selected_universe_id
    return state


def _start_daily_scan_refresh(expected_session, retry_failed=False):
    scan = _scan()
    if scan.get("status") == "FRESH" and scan.get("expected_session") == expected_session:
        return {**_daily_scan_refresh_status(), "status": "FRESH"}
    with DAILY_SCAN_REFRESH_LOCK:
        current = DAILY_SCAN_REFRESH_STATE
        if current.get("status") == "RUNNING":
            state = dict(current)
            selected_universe_id = get_active_swing_universe_id()
            if state.get("universe_id") != selected_universe_id:
                state["queued_universe_id"] = selected_universe_id
            return state
        if (current.get("status") == "FAILED" and current.get("expected_session") == expected_session
                and current.get("universe_id") == get_active_swing_universe_id()
                and not retry_failed):
            return dict(current)
        current.update({
            "status": "RUNNING", "started_at": datetime.now(IST).isoformat(),
            "completed_at": None, "expected_session": expected_session, "error": None,
            "universe_id": get_active_swing_universe_id(),
        })
        universe_id = get_active_swing_universe_id()
        worker = threading.Thread(target=_run_daily_scan_refresh, args=(expected_session, universe_id),
                name=f"kite-{get_active_swing_universe_id().lower()}-daily-scan", daemon=True)
        worker.start()
        return dict(current)


def _clean_symbol(value):
    symbol = (value or "").strip().upper()
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise HTTPException(status_code=422, detail="Enter a valid NSE cash-equity symbol")
    return symbol


def _position_payload(position, scan):
    mark = None
    if scan["status"] == "FRESH":
        for row in scan["candidates"]:
            if row.get("symbol", "").strip().upper() == position.symbol:
                try:
                    mark = float(row["latest_price"])
                except (TypeError, ValueError):
                    mark = None
                break
    unrealized = ((mark - position.entry_price) * position.quantity
                  if mark is not None and position.status == "OPEN" else None)
    return {
        "id": position.id,
        "symbol": position.symbol,
        "quantity": position.quantity,
        "entry_price": position.entry_price,
        "stop_loss": position.stop_loss,
        "target_price": position.target_price,
        "opened_on": position.opened_on.isoformat(),
        "status": position.status,
        "mark_price": mark,
        "unrealized_pnl": unrealized,
        "exit_price": position.exit_price,
        "closed_on": position.closed_on.isoformat() if position.closed_on else None,
        "manual_record_only": True,
    }


@app.get("/api/health")
def health():
    database_available = False
    try:
        with SessionLocal() as session:
            session.execute(select(1))
        database_available = True
    except SQLAlchemyError:
        pass
    return {
        "status": "ok",
        "database_available": database_available,
        "scan_status": _scan()["status"],
        "local_only": True,
        "orders_enabled": False,
        "telegram_configured": telegram_configured(
            os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        ),
    }


@app.get("/api/backtest")
def historical_backtest():
    """Read the latest local historical paper replay output bundle."""
    results = PROJECT_ROOT / "data" / "backtest" / "results"
    metrics_path = results / "backtest_metrics.json"
    assumptions_path = results / "backtest_assumptions.json"
    manifest_path = PROJECT_ROOT / "data" / "backtest" / "universe_manifest.json"
    trades_path = results / "backtest_trades.csv"
    curve_path = results / "backtest_equity_curve.csv"
    if not all(path.is_file() for path in (metrics_path, assumptions_path, trades_path)):
        return {"available": False, "metrics": None, "assumptions": {}, "trades": [], "equity_curve": []}
    try:
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        assumptions = json.loads(assumptions_path.read_text(encoding="utf-8"))
        data_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        with trades_path.open(newline="", encoding="utf-8") as stream:
            trades = list(csv.DictReader(stream))
        equity_curve = []
        if curve_path.is_file():
            with curve_path.open(newline="", encoding="utf-8") as stream:
                equity_curve = list(csv.DictReader(stream))
    except (OSError, json.JSONDecodeError, csv.Error) as error:
        raise HTTPException(status_code=503, detail=f"Historical replay output is incomplete: {error}")
    return {
        "available": True,
        "metrics": metrics,
        "assumptions": assumptions,
        "data_manifest": data_manifest,
        "trades": trades,
        "equity_curve": equity_curve,
        "live_orders_placed": False,
    }


@app.get("/api/strategy-intelligence")
def strategy_intelligence():
    """Read the newest non-gating baseline feature/failure diagnostic artifact."""
    experiment_root = PROJECT_ROOT / "data" / "backtest" / "experiments"
    reports = sorted(experiment_root.glob("strategy_intelligence_*/diagnostics.json"))
    if not reports:
        return {"available": False, "live_orders_enabled": False}
    path = reports[-1]
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=503, detail=f"Strategy diagnostic is unavailable: {error}")
    trades = [{
        "symbol": item["symbol"],
        "signal_date": item["signal_date"],
        "net_pnl": item["net_pnl"],
        "exit_reason": item["exit_reason"],
        "market_regime": item["market_regime"]["classification"],
        "rs_percentile": item["relative_strength"]["internal_cross_sectional_relative_percentile"],
        "contraction_depths_pct": item["vcp_features"]["contraction_depths_pct_oldest_to_newest"],
        "higher_lows": item["vcp_features"]["higher_lows"],
        "contraction_volume_ratio": item["vcp_features"]["average_contraction_volume_ratio"],
        "breakout_relative_volume": item["breakout_features"]["relative_volume_20d"],
        "breakout_close_position": item["breakout_features"]["breakout_close_position"],
        "mfe_r": item["excursion"]["mfe_r"],
        "mae_r": item["excursion"]["mae_r"],
        "first_threshold": item["excursion"]["first_threshold"],
        "loss_tags": item["descriptive_loss_tags"],
        "censored_at_test_end": item["censored_at_test_end"],
    } for item in report.get("trades", [])]
    return {
        "available": True,
        "baseline_id": report.get("baseline_id"),
        "generated_at": report.get("generated_at"),
        "performance_window": report.get("performance_window"),
        "trade_count": report.get("trade_count"),
        "baseline_metrics": report.get("baseline_metrics"),
        "diagnostic_summary": report.get("diagnostic_summary"),
        "loss_tag_counts": report.get("loss_tag_counts", {}),
        "feature_semantics": report.get("feature_semantics", {}),
        "experiment_status": report.get("experiment_status"),
        "limitations": report.get("limitations", []),
        "trades": trades,
        "live_orders_enabled": False,
    }


@app.get("/api/dashboard")
def dashboard():
    scan = _scan()
    active_risk_config = load_adaptive_risk_config()
    watchlist = []
    positions = []
    database_available = False
    try:
        with SessionLocal() as session:
            session.execute(select(1))
            database_available = True
            watchlist = [
                {"symbol": item.symbol, "added_at": item.added_at.isoformat()}
                for item in session.scalars(select(WatchlistItem).order_by(WatchlistItem.symbol)).all()
            ]
            positions = [
                _position_payload(item, scan)
                for item in session.scalars(
                    select(PortfolioPosition).order_by(PortfolioPosition.opened_on.desc())
                ).all()
            ]
    except SQLAlchemyError:
        database_available = False

    return {
        "as_of": datetime.now().astimezone().isoformat(),
        "freshness": scan,
        "swing_universe": swing_universe_status(),
        "risk_config": {
            "total_capital": active_risk_config.starting_capital,
            "max_deployment": active_risk_config.max_deployment,
            "max_risk_per_trade": active_risk_config.starting_capital * active_risk_config.max_risk_per_trade_pct / 100,
            "max_open_positions": active_risk_config.max_positions,
            "max_position_value": active_risk_config.max_position_value,
            "max_aggregate_open_risk": active_risk_config.starting_capital * active_risk_config.max_aggregate_open_risk_pct / 100,
            "holding_sessions": [active_risk_config.minimum_holding_sessions, active_risk_config.maximum_holding_sessions],
        },
        "watchlist": watchlist,
        "portfolio": positions,
        "database_available": database_available,
        "local_only": True,
        "orders_enabled": False,
        "telegram_configured": telegram_configured(
            os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        ),
    }


@app.get("/api/swing-universe")
def swing_universe():
    return {**swing_universe_status(), "available_universes": available_swing_universes()}


@app.put("/api/swing-universe")
def update_swing_universe(body: SwingUniverseRequest):
    try:
        previous = get_active_swing_universe_id()
        if previous != body.universe_id:
            try:
                load_swing_universe(body.universe_id)
            except (OSError, ValueError):
                try:
                    refresh_swing_universe(body.universe_id)
                except Exception as refresh_error:
                    # Keep a valid archived snapshot usable when NSE is temporarily unavailable.
                    try:
                        load_swing_universe(body.universe_id)
                    except Exception as cache_error:
                        raise RuntimeError(f"NSE refresh failed ({refresh_error}); cached snapshot unavailable ({cache_error})") from refresh_error
        selected = set_active_swing_universe_id(body.universe_id)
    except (OSError, ValueError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail=f"Could not verify {UNIVERSES[body.universe_id]['label']} constituents: {error}") from error
    LIVE_SWING_SCANNER.evaluate(kite_live_stream, force_scan_reload=True)
    stream_result = None
    subscription_error = None
    try:
        stream_result = ensure_paper_position_stream()
    except (HTTPException, KiteMarketDataError, RuntimeError, ValueError) as error:
        subscription_error = str(getattr(error, "detail", error))
    refresh = None
    if get_kite_auth_state().get("authenticated"):
        refresh = _start_daily_scan_refresh(_expected_session(), retry_failed=True)
    message = "Universe selected. A fresh full-universe scan is required before paper entries."
    if refresh and refresh.get("queued_universe_id") == selected:
        previous_label = UNIVERSES.get(refresh.get("universe_id"), {}).get("label", "current universe")
        message = f"{UNIVERSES[selected]['label']} selected. The {previous_label} scan is finishing; the new universe is queued next."
    return {**swing_universe_status(), "changed": previous != selected,
            "daily_scan_refresh": refresh, "stream": stream_result,
            "subscription_error": subscription_error,
            "message": message}


@app.get("/api/live-market")
def live_market(force: bool = False):
    """Return Kite live quotes for the local Nifty 500 universe."""
    universe_path = PROJECT_ROOT / "data" / "nifty500_symbols.csv"
    try:
        with universe_path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            symbols = list(dict.fromkeys(
                str(row.get("Symbol", "")).strip().upper()
                for row in reader
                if SYMBOL_PATTERN.fullmatch(str(row.get("Symbol", "")).strip().upper())
            ))
    except OSError:
        symbols = []
    if not symbols:
        return {
            "available": False,
            "status": "UNIVERSE_NOT_AVAILABLE",
            "message": "The local Nifty 500 symbol file is missing or empty.",
            "quotes": [],
            "live_orders_enabled": False,
        }
    try:
        result = get_live_quotes(symbols, force_refresh=force)
    except KiteMarketDataError as error:
        return {
            "available": False,
            "status": error.status,
            "message": str(error),
            "quotes": [],
            "live_orders_enabled": False,
        }
    result["universe_label"] = "Nifty 500"
    return result


@app.get("/api/kite/health")
def kite_health():
    """Return local Kite configuration and archive health without contacting Kite."""
    provider = KITE_DATA_PROVIDER
    instrument_dir = PROJECT_ROOT / "data" / "kite_market_data" / "instruments"
    snapshots = sorted(instrument_dir.glob("kite_nse_instruments_*.csv")) if instrument_dir.is_dir() else []
    latest_snapshot = snapshots[-1] if snapshots else None
    try:
        sector_records, sector_manifest = SectorClassificationService().load_latest()
        sector_status = sector_manifest.get("status", "AVAILABLE") if sector_manifest else "NOT_ARCHIVED"
    except SectorClassificationError:
        sector_records, sector_manifest = {}, None
        sector_status = "ARCHIVE_INVALID"
    return {
        **provider.get_provider_health(),
        "instrument_snapshot_count": len(snapshots),
        "latest_instrument_snapshot": latest_snapshot.name if latest_snapshot else None,
        "historical_archive_available": (PROJECT_ROOT / "data" / "kite_market_data" / "history").is_dir(),
        "stream": kite_live_stream.status(),
        "sector_classification_status": sector_status,
        "sector_classification_count": len(sector_records),
        "sector_classification_as_of": sector_manifest.get("as_of_date") if sector_manifest else None,
        "sector_classification_manifest": sector_manifest.get("normalized_sha256") if sector_manifest else None,
        "sector_correlation_method": "industry_proxy_not_empirical_correlation",
        "live_orders_enabled": False,
    }


@app.post("/api/kite/classifications/refresh")
def refresh_kite_classifications():
    """Archive the official current NSE Indices Nifty 500 sector file."""
    try:
        path, manifest_path = SectorClassificationService().refresh()
        _records, manifest = SectorClassificationService().load_latest()
    except SectorClassificationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {
        "status": "ARCHIVED_CURRENT_CLASSIFICATION",
        "snapshot": path.name,
        "manifest": manifest_path.name,
        "symbol_count": manifest["nse_eq_symbol_count"],
        "as_of_date": manifest["as_of_date"],
        "historical_backtest_eligible": False,
        "correlation_method": manifest["correlation_scope"],
        "live_orders_enabled": False,
    }


@app.get("/api/kite/stream")
def kite_stream_status():
    """Return WebSocket state and freshness without exposing credentials."""
    return kite_live_stream.status()


@app.get("/api/kite/stream/observations")
def kite_stream_observations():
    """Expose current forming bars and quote observations for monitoring only."""
    return {"current_minute_bars": kite_live_stream.current_minute_bars(),
            "latest_quotes": kite_live_stream.latest_quotes(), "canonical_strategy_input": False}


@app.get("/api/forward-paper/live-monitor")
def forward_paper_live_monitor():
    """Compare fresh read-only Kite quotes with open paper risk levels."""
    book = get_forward_book()
    quotes = {row["symbol"]: row for row in kite_live_stream.latest_quotes()}
    positions = []
    for trade in book["trades"]:
        if trade.get("status") != "OPEN":
            continue
        quote = quotes.get(trade["symbol"])
        price = quote.get("last_price") if quote and quote.get("fresh") else None
        state = "NO_FRESH_QUOTE"
        if price is not None:
            if price <= float(trade["stop_loss"]):
                state = "STOP_EXIT_SIMULATED"
            elif price >= float(trade["target_price"]):
                state = "TARGET_EXIT_SIMULATED"
            else:
                state = "BETWEEN_LEVELS"
        positions.append({
            "symbol": trade["symbol"], "quantity": trade["quantity"],
            "entry_price": trade["entry_price"], "stop_loss": trade["stop_loss"],
            "target_price": trade["target_price"], "last_price": price,
            "quote_age_seconds": quote.get("age_seconds") if quote else None,
            "state": state,
        })
    return {"positions": positions, "quote_state": kite_live_stream.status()["state"],
            "automatic_paper_exits": True, "quote_crossings_are_simulated_fills": True,
            "fill_model": "stop market at observed quote with configured exit slippage; target limit at target price without exit slippage",
            "live_orders_enabled": False}


@app.post("/api/kite/stream/start")
def start_kite_stream(body: KiteStreamRequest):
    """Add observation symbols to the managed read-only NSE cash EQ stream."""
    symbols = list(dict.fromkeys(_clean_symbol(value) for value in body.symbols))
    instrument_dir = PROJECT_ROOT / "data" / "kite_market_data" / "instruments"
    snapshots = sorted(instrument_dir.glob("kite_nse_instruments_*.csv")) if instrument_dir.is_dir() else []
    if not snapshots:
        raise HTTPException(status_code=409, detail="Refresh the Kite NSE instrument master before starting a stream")
    try:
        with snapshots[-1].open("r", newline="", encoding="utf-8") as source:
            rows = csv.DictReader(source)
            token_by_symbol = {
                str(row.get("tradingsymbol", "")).strip().upper(): int(row["instrument_token"])
                for row in rows
                if row.get("exchange") == "NSE" and row.get("segment") == "NSE"
                and row.get("instrument_type") == "EQ" and row.get("instrument_token", "").isdigit()
            }
        missing = [symbol for symbol in symbols if symbol not in token_by_symbol]
        if missing:
            raise HTTPException(status_code=422, detail=f"Symbols are not current NSE EQ instruments: {', '.join(missing[:10])}")
        current = kite_live_stream.status()
        additions = {symbol: token_by_symbol[symbol] for symbol in symbols
                     if symbol not in set(current.get("symbols", []))}
        if current.get("stream_started") and current.get("state") != "DISCONNECTED":
            return kite_live_stream.add_subscriptions(additions) if additions else current
        if current.get("stream_started"):
            kite_live_stream.stop()
        return kite_live_stream.start({symbol: token_by_symbol[symbol] for symbol in symbols})
    except KiteMarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=503, detail="Could not read the archived Kite instrument master") from error


@app.post("/api/kite/stream/stop")
def stop_kite_stream():
    return kite_live_stream.stop()


@app.post("/api/kite/stream/ensure-paper-positions")
def ensure_paper_position_stream():
    with PAPER_STREAM_SUBSCRIPTION_LOCK:
        return _ensure_paper_position_stream()


def _ensure_paper_position_stream():
    """Keep swing, intraday Nifty 100, and paper positions on one read-only Kite stream."""
    global _STREAM_UNIVERSE_ID, _STREAM_UNIVERSE_SYMBOLS, _STREAM_RECOVERY_LAST_ATTEMPT
    trades = get_forward_book()["trades"]
    today = datetime.now(IST).date()
    position_symbols = {str(trade["symbol"]).strip().upper()
                        for trade in trades if trade.get("status") == "OPEN"}
    entry_symbols = set()
    for trade in trades:
        if trade.get("status") != "QUEUED":
            continue
        try:
            if _next_nse_session(datetime.fromisoformat(str(trade["signal_date"])).date()) == today:
                entry_symbols.add(str(trade["symbol"]).strip().upper())
        except (TypeError, ValueError):
            continue
    universe_id = get_active_swing_universe_id()
    try:
        universe_symbols = set(load_swing_universe(universe_id))
    except (OSError, ValueError):
        universe_symbols = set()
    try:
        intraday_symbols = set(load_nifty100_universe())
    except (OSError, ValueError):
        intraday_symbols = set()
    if _STREAM_UNIVERSE_SYMBOLS is None:
        _STREAM_UNIVERSE_SYMBOLS = set(universe_symbols)
    existing = kite_live_stream.status()
    already = set(existing.get("symbols", []))
    extra_symbols = already - set(_STREAM_UNIVERSE_SYMBOLS)
    required_symbols = position_symbols | entry_symbols
    symbols = sorted(universe_symbols | intraday_symbols | required_symbols | extra_symbols | {"NIFTY 50"})
    if not symbols:
        return {**kite_live_stream.status(), "paper_position_symbols": [], "paper_entry_symbols": [],
                "automatic_monitoring": True, "universe_subscription_status": "UNIVERSE_UNAVAILABLE"}
    instrument_dir = PROJECT_ROOT / "data" / "kite_market_data" / "instruments"
    snapshots = sorted(instrument_dir.glob("kite_nse_instruments_*.csv")) if instrument_dir.is_dir() else []
    if not snapshots:
        raise HTTPException(status_code=409, detail="Refresh the Kite NSE instrument master before monitoring paper positions")
    try:
        with snapshots[-1].open("r", newline="", encoding="utf-8") as source:
            token_by_symbol = {
                str(row.get("tradingsymbol", "")).strip().upper(): int(row["instrument_token"])
                for row in csv.DictReader(source)
                if row.get("exchange") == "NSE"
                and ((row.get("segment") == "NSE" and row.get("instrument_type") == "EQ")
                     or (row.get("segment") == "INDICES" and row.get("tradingsymbol") == "NIFTY 50"))
                and row.get("instrument_token", "").isdigit()
            }
        missing = sorted(required_symbols - set(token_by_symbol))
        if missing:
            raise HTTPException(status_code=422, detail=f"Symbols are absent from the current NSE EQ master: {', '.join(missing[:10])}")
        qualified_universe_symbols = universe_symbols & set(token_by_symbol)
        qualified_intraday_symbols = intraday_symbols & set(token_by_symbol)
        market_benchmark_symbols = {"NIFTY 50"} & set(token_by_symbol)
        symbols = sorted(required_symbols | extra_symbols | qualified_universe_symbols
                         | qualified_intraday_symbols | market_benchmark_symbols)
        existing = kite_live_stream.status()
        already = set(existing.get("symbols", []))
        instruments = {symbol: token_by_symbol[symbol] for symbol in symbols if symbol not in already}
        universe_changed = _STREAM_UNIVERSE_ID != universe_id
        now_local = datetime.now(IST)
        market_open = (is_nse_trading_day(now_local.date())
                       and datetime_time(9, 15) <= now_local.time().replace(tzinfo=None) <= datetime_time(15, 30))
        tick_age = existing.get("last_tick_age_seconds")
        stale_after_wake = (market_open and existing.get("state") == "STALE"
                            and tick_age is not None and tick_age >= 60)
        reconnect_exhausted = (existing.get("stream_started")
                               and existing.get("state") == "DISCONNECTED")
        recovery_requested = stale_after_wake or reconnect_exhausted
        recovery_allowed = time.monotonic() - _STREAM_RECOVERY_LAST_ATTEMPT >= 60
        if universe_changed and existing.get("stream_started"):
            kite_live_stream.stop()
            status = kite_live_stream.start({symbol: token_by_symbol[symbol] for symbol in symbols})
        elif recovery_requested and recovery_allowed:
            cause = "stale ticks after sleep" if stale_after_wake else "disconnected Kite stream"
            logger.warning("Restarting Kite quote stream after %s", cause)
            _STREAM_RECOVERY_LAST_ATTEMPT = time.monotonic()
            kite_live_stream.stop()
            status = kite_live_stream.start({symbol: token_by_symbol[symbol] for symbol in symbols})
        elif recovery_requested:
            status = existing
        elif existing.get("stream_started") and existing.get("state") != "DISCONNECTED":
            status = kite_live_stream.add_subscriptions(instruments) if instruments else existing
        else:
            if existing.get("stream_started"):
                kite_live_stream.stop()
            status = kite_live_stream.start({symbol: token_by_symbol[symbol] for symbol in symbols})
        _STREAM_UNIVERSE_ID = universe_id
        _STREAM_UNIVERSE_SYMBOLS = set(universe_symbols)
        return {**status, "paper_position_symbols": sorted(position_symbols),
                "paper_entry_symbols": sorted(entry_symbols), "automatic_monitoring": True,
                "universe_subscription_status": "SUBSCRIBED",
                "universe_id": universe_id, "universe_symbols": len(universe_symbols),
                "intraday_universe_symbols": len(qualified_intraday_symbols),
                "market_benchmark_subscribed": bool(market_benchmark_symbols)}
    except KiteMarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except (OSError, ValueError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Could not subscribe open paper positions to Kite quotes") from error


@app.get("/api/live-swing")
def live_swing_scan():
    """Return daily-qualified setups from the selected universe with live confirmation."""
    subscription_error = None
    try:
        ensure_paper_position_stream()
    except HTTPException as error:
        subscription_error = str(error.detail)
    except (KiteMarketDataError, RuntimeError, ValueError) as error:
        subscription_error = str(error)
        # The result still reports unavailable quotes and scanner freshness.
        pass
    result = LIVE_SWING_SCANNER.evaluate(kite_live_stream)
    result["kite_auth"] = get_kite_auth_state()
    if (result.get("historical_scan_status") != "FRESH"
            and result["kite_auth"].get("authenticated")):
        _start_daily_scan_refresh(_expected_session())
    result["subscription_error"] = subscription_error
    result["daily_scan_refresh"] = _daily_scan_refresh_status()
    return result


@app.post("/api/live-swing/refresh-daily")
def refresh_live_swing_daily_scan():
    """Refresh the validated selected-universe daily scan from Kite history."""
    auth = get_kite_auth_state()
    if not auth.get("authenticated"):
        raise HTTPException(status_code=409, detail="Connect Kite before refreshing daily historical analysis.")
    return _start_daily_scan_refresh(_expected_session(), retry_failed=True)


@app.get("/api/kite/stream/intraday")
def kite_stream_intraday(interval_minutes: int = 1):
    """Expose observed 1, 5, or 15-minute bars and their forming status."""
    if interval_minutes not in {1, 5, 15}:
        raise HTTPException(status_code=422, detail="interval_minutes must be 1, 5, or 15")
    return {"interval_minutes": interval_minutes,
            "bars": kite_live_stream.intraday_bars(interval_minutes),
            "coverage": "ticks_observed_only", "live_orders_enabled": False}


def _intraday_config_path():
    return PROJECT_ROOT / "data" / "intraday_risk_config.json"


def _load_intraday_risk_config():
    path = _intraday_config_path()
    if not path.is_file():
        return IntradayRiskConfig().validate()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return IntradayRiskConfig(**raw).validate()
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=503, detail="Intraday risk configuration is invalid") from error


@app.get("/api/intraday/research")
def intraday_research():
    """Publish candidate families and current evidence gaps, without invented metrics."""
    coverage = audit_local_intraday_observations(PROJECT_ROOT / "data" / "kite_market_data" / "ticks")
    results = [{
        "strategy_id": strategy_id, "strategy_name": name,
        "status": "INSUFFICIENT_DATA", "validation_status": "RESEARCH_ONLY",
        "reason": "No eligible complete historical intraday candle bundle with point-in-time universe and verified price adjustments.",
        "total_trades": None, "win_rate_pct": None, "net_profit": None,
        "profit_factor": None, "average_win": None, "average_loss": None,
        "expectancy": None, "maximum_drawdown": None,
        "out_of_sample": None, "stocks_tested": None,
    } for strategy_id, name in INTRADAY_STRATEGIES.items()]
    return {"status": "INSUFFICIENT_DATA", "accepted": [], "maximum_accepted": 5,
            "coverage": coverage, "leaderboard": results,
            "live_orders_enabled": False}


@app.get("/api/intraday/scanner")
def intraday_scanner():
    """Dedicated scanner status; unqualified symbols are never backfilled."""
    try:
        universe = set(load_nifty100_universe())
        manifest = get_verified_nifty100_manifest()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return {"status": "INVALID_UNIVERSE", "message": str(error), "candidates": [],
                "live_analysis": [], "qualified_count": 0, "maximum_results": 10,
                "live_orders_enabled": False}
    stream = kite_live_stream.status()
    all_quotes = kite_live_stream.latest_quotes()
    fresh_ltp_by_symbol = {
        str(quote.get("symbol", "")).upper(): float(quote["last_price"])
        for quote in all_quotes
        if quote.get("fresh") is True and quote.get("last_price") is not None
        and quote.get("age_seconds") is not None and float(quote["age_seconds"]) <= 3
    }
    quotes = [quote for quote in all_quotes
              if quote.get("symbol") in universe and quote.get("fresh") is True
              and quote.get("exchange_timestamp")]
    market_filters = summarize_live_market_context(all_quotes, universe=universe)
    live_analysis = build_live_stock_analysis(
        quotes, universe=universe,
        nifty50_change_pct=market_filters.get("nifty50_change_pct"), limit=10)
    session_bars = {symbol: kite_live_stream.intraday_bars(
        1, include_forming=False, symbol=symbol) for symbol in universe}
    readiness = {"opening_range_breakout": 0, "vwap_reclaim_breakout": 0,
                 "ema_trend_continuation": 0}
    for bars in session_bars.values():
        if not bars:
            continue
        first_stamp = datetime.fromisoformat(bars[0]["minute_utc"]).astimezone(IST)
        opening = [row for row in bars if (lambda stamp: stamp.hour == 9 and 15 <= stamp.minute < 30)(
            datetime.fromisoformat(row["minute_utc"]).astimezone(IST))]
        if first_stamp.hour == 9 and first_stamp.minute == 15 and len(opening) == 15:
            readiness["opening_range_breakout"] += 1
        if (len(bars) >= 2 and all(float(row.get("average_price") or 0) > 0 for row in bars[-2:])):
            readiness["vwap_reclaim_breakout"] += 1
        if len(bars) >= 21:
            readiness["ema_trend_continuation"] += 1
    strategy_readiness = [{
        "strategy_id": strategy_id, "strategy_name": INTRADAY_STRATEGIES[strategy_id],
        "ready_symbols": ready_count, "universe_symbols": len(universe),
        "readiness_note": ("Needs complete 09:15–09:29 opening candles" if strategy_id == "opening_range_breakout"
                           else "Needs current session VWAP snapshots" if strategy_id == "vwap_reclaim_breakout"
                           else "Needs at least 21 completed one-minute candles"),
    } for strategy_id, ready_count in readiness.items()]
    risk_config = _load_intraday_risk_config()
    intraday_book = get_forward_book(trading_mode="intraday")
    strategy_groups = {}
    for trade in intraday_book["trades"]:
        version = str(trade.get("strategy_version") or "")
        strategy_id = version.split(":", 2)[1] if version.startswith("intraday:") else "unknown"
        rule_version = version.rsplit(":", 1)[-1] if version.startswith("intraday:") else "unknown"
        strategy_groups.setdefault((strategy_id, rule_version), []).append(trade)
    strategy_performance = []
    for (strategy_id, rule_version), trades in sorted(strategy_groups.items()):
        closed = [trade for trade in trades if trade.get("status") == "CLOSED"
                  and trade.get("net_pnl") is not None]
        wins = [float(trade["net_pnl"]) for trade in closed if float(trade["net_pnl"]) > 0]
        losses = [float(trade["net_pnl"]) for trade in closed if float(trade["net_pnl"]) < 0]
        strategy_performance.append({
            "strategy_id": f"{strategy_id}:{rule_version}",
            "strategy_name": f"{INTRADAY_STRATEGIES.get(strategy_id, strategy_id)} ({rule_version.upper()})",
            "trade_count": len(trades), "closed_count": len(closed),
            "win_rate_pct": round(100 * len(wins) / len(closed), 2) if closed else None,
            "net_pnl": round(sum(float(trade["net_pnl"]) for trade in closed), 2),
            "profit_factor": round(sum(wins) / abs(sum(losses)), 3) if losses else ("infinite" if wins else None),
            "forward_only": True, "historically_validated": False,
        })
    return {
        "status": "NO_VALIDATED_STRATEGIES" if quotes else "WAITING_FOR_LIVE_DATA",
        "message": ("Live quotes are available, but no candidate has passed historical validation."
                    if quotes else "Waiting for fresh Nifty 100 Kite quotes; no stocks are filled in without qualification."),
        "universe": "NIFTY100_EQ", "universe_count": len(universe),
        "universe_snapshot_sha256": manifest.get("normalized_sha256"),
        "stream_state": stream.get("state"), "stream_connected": stream.get("connected"),
        "fresh_live_quote_count": len(quotes),
        "market_filters": market_filters,
        "live_analysis": live_analysis,
        "paper_trial": {
            "enabled": risk_config.automatic_paper_trading_enabled
                and risk_config.allow_unvalidated_experimental,
            "automatic_entries_enabled": risk_config.automatic_paper_trading_enabled,
            "experimental_strategies_enabled": risk_config.allow_unvalidated_experimental,
            "summary": intraday_book["summary"],
            "strategy_performance": strategy_performance,
            "strategy_readiness": strategy_readiness,
            "trades": [{**trade, "ltp": fresh_ltp_by_symbol.get(str(trade.get("symbol", "")).upper())}
                       for trade in intraday_book["trades"][:20]],
            "live_orders_enabled": False,
        },
        "subscribed_universe_quote_count": sum(1 for quote in all_quotes
                                                  if quote.get("symbol") in universe),
        "market_benchmark_quote_available": any(
            quote.get("symbol") == "NIFTY 50" and quote.get("fresh") is True
            for quote in all_quotes),
        "accepted_strategies": [], "candidates": [], "qualified_count": 0,
        "maximum_results": 10, "last_updated": datetime.now(IST).isoformat(),
        "live_orders_enabled": False,
    }


@app.get("/api/intraday/risk-config")
def get_intraday_risk_config():
    return _load_intraday_risk_config().snapshot()


@app.put("/api/intraday/risk-config")
def update_intraday_risk_config(body: dict):
    current = _load_intraday_risk_config().snapshot()
    if not isinstance(body, dict) or set(body) - set(current):
        raise HTTPException(status_code=422, detail="Unknown intraday risk setting")
    merged = {**current, **body}
    try:
        config = IntradayRiskConfig(**merged).validate()
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    path = _intraday_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(config.snapshot(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return config.snapshot()


@app.post("/api/kite/instruments/refresh")
def refresh_kite_instruments():
    """Download and archive the current NSE master; it is not historical membership."""
    provider = KITE_DATA_PROVIDER
    try:
        frame = provider.get_instruments(force_refresh=True)
        path = InstrumentMasterService(provider).refresh(instruments=frame)
    except KiteMarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {
        "status": "ARCHIVED_CURRENT_MASTER",
        "snapshot": path.name,
        "instrument_count": len(frame),
        "business_key": ["exchange", "tradingsymbol"],
        "historical_universe_coverage": False,
        "live_orders_enabled": False,
    }


@app.post("/api/kite/historical")
def ingest_kite_history(body: KiteHistoricalRequest):
    """Fetch and persist read-only NSE cash-equity candles for a bounded date range."""
    symbol = _clean_symbol(body.symbol)
    if body.end_date < body.start_date:
        raise HTTPException(status_code=422, detail="end_date must be on or after start_date")
    requested_days = (body.end_date - body.start_date).days + 1
    max_days = KITE_MAX_HISTORY_DAYS[body.interval]
    if requested_days > max_days:
        raise HTTPException(status_code=422, detail=f"{body.interval} history is limited to {max_days} calendar days per request")

    provider = KITE_DATA_PROVIDER
    repository = MarketDataRepository()
    try:
        existing = repository.load(symbol, body.interval)
        candles = HistoricalDataService(provider).get_candles(
            symbol, body.interval, body.start_date, body.end_date, existing=existing
        )
        if body.interval == "day" and not candles.empty:
            local_index = candles.index.tz_convert(IST)
            if local_index.max().date() >= datetime.now(IST).date():
                try:
                    last_completed = get_latest_expected_nse_session()
                except ValueError as error:
                    raise HTTPException(status_code=503, detail=str(error)) from error
                candles = candles.loc[local_index.date <= last_completed].copy()
        if candles.empty:
            raise HTTPException(status_code=404, detail="Kite returned no candles for this symbol and date range")
        expected_sessions = None
        calendar_reason = None
        try:
            latest_completed = get_latest_expected_nse_session()
        except ValueError as error:
            latest_completed = None
            calendar_reason = str(error)
        quality_end = min(body.end_date, latest_completed) if latest_completed and body.start_date <= latest_completed else None
        if quality_end is None and calendar_reason is None:
            calendar_reason = "Requested range is after the latest completed NSE session."
        elif quality_end is not None:
            try:
                expected_sessions = get_expected_nse_sessions(body.start_date, quality_end)
            except ValueError as error:
                calendar_reason = str(error)
        quality = MarketDataQualityService().validate(
            symbol, candles, expected_sessions=expected_sessions,
            interval=body.interval, calendar_unavailable_reason=calendar_reason,
        )
        data_path, raw_path, manifest_path = repository.save(symbol, body.interval, candles)
    except KiteMarketDataError as error:
        status_code = 404 if error.status == "INSTRUMENT_NOT_FOUND" else 503
        raise HTTPException(status_code=status_code, detail=str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    india_index = candles.index.tz_convert("Asia/Kolkata")
    rows = []
    for timestamp, row in candles.iterrows():
        rows.append({
            "timestamp": timestamp.isoformat(),
            "open": float(row["Open"]), "high": float(row["High"]),
            "low": float(row["Low"]), "close": float(row["Close"]),
            "volume": int(row["Volume"]),
        })
    return {
        "status": "INGESTED",
        "symbol": symbol,
        "exchange": "NSE",
        "interval": body.interval,
        "start_date": india_index.min().date().isoformat(),
        "end_date": india_index.max().date().isoformat(),
        "candle_count": len(rows),
        "candles": rows,
        "source": "kite_connect",
        "adjustment_status": candles.attrs.get("adjustment_status", "unadjusted_provider_data"),
        "session_coverage_verified": quality["session_coverage_verified"],
        "missing_sessions": quality["missing_sessions"],
        "unexpected_sessions": quality["unexpected_sessions"],
        "coverage_method": quality["coverage_method"],
        "calendar_unavailable_reason": quality["calendar_unavailable_reason"],
        "duplicate_rows": quality["duplicate_rows"],
        "zero_volume_rows": quality["zero_volume_rows"],
        "price_discontinuities_20pct": quality["price_discontinuities_20pct"],
        "volume_spikes_over_10x_prior_median": quality["volume_spikes_over_10x_prior_median"],
        "corporate_actions_status": quality["corporate_actions_status"],
        "backtest_eligible": False,
        "normalized_archive": data_path.name,
        "raw_archive": raw_path.name,
        "manifest": manifest_path.name,
        "live_orders_enabled": False,
    }


@app.get("/api/kite/quality")
def kite_data_quality(symbol: str, interval: str = "day"):
    """Assess archived candles without implying corporate-action completeness."""
    symbol = _clean_symbol(symbol)
    if interval not in {"day", "minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute"}:
        raise HTTPException(status_code=422, detail="Unsupported Kite candle interval")
    repository = MarketDataRepository()
    try:
        candles = repository.load(symbol, interval)
        if candles is None:
            raise HTTPException(status_code=404, detail="No archived Kite candles found")
        local_index = candles.index.tz_convert(IST)
        first = local_index.min().date()
        last = local_index.max().date()
        expected_sessions = None
        calendar_reason = None
        try:
            latest_completed = get_latest_expected_nse_session()
            covered_end = min(last, latest_completed)
            if first <= covered_end:
                expected_sessions = get_expected_nse_sessions(first, covered_end)
            else:
                calendar_reason = "No archived sessions fall on or before the latest completed NSE session."
        except ValueError as error:
            calendar_reason = str(error)
        report = MarketDataQualityService().validate(
            symbol, candles, expected_sessions=expected_sessions,
            interval=interval, calendar_unavailable_reason=calendar_reason,
        )
        manifest = repository.load_latest_manifest(symbol, interval)
    except KiteMarketDataError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {**report, "manifest": manifest, "backtest_eligible": False, "live_orders_enabled": False}


@app.get("/api/kite/connect")
def kite_connect():
    """Return the Kite login URL; credentials and token exchange remain server-side."""
    try:
        return begin_kite_login()
    except KiteMarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/kite/callback", response_class=HTMLResponse)
def kite_callback(request_token: str = "", state: str = "", status: str = ""):
    """Loopback-only OAuth callback; login state is single-use and short-lived."""
    success = False
    message = "Kite login failed. Close this window and try Connect Kite again."
    if status == "success" and request_token and state:
        try:
            exchange_request_token(request_token, state)
            success = True
            message = "Kite is connected for today's read-only live quotes."
        except KiteMarketDataError as error:
            message = str(error)
    event_success = "true" if success else "false"
    safe_message = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'><title>Kite connection</title></head>"
        f"<body><p>{safe_message}</p><script>if(window.opener){{window.opener.postMessage("
        f"{{type:'kite-auth-complete',success:{event_success}}},'*');window.close();}}</script></body></html>"
    )


@app.get("/api/watchlist")
def get_watchlist(db: Session = Depends(get_db)):
    return [
        {"symbol": item.symbol, "added_at": item.added_at.isoformat()}
        for item in db.scalars(select(WatchlistItem).order_by(WatchlistItem.symbol)).all()
    ]


@app.post("/api/watchlist", status_code=201)
def add_watchlist_item(body: WatchlistRequest, db: Session = Depends(get_db)):
    symbol = _clean_symbol(body.symbol)
    existing = db.scalar(select(WatchlistItem).where(WatchlistItem.symbol == symbol))
    if existing:
        return {"symbol": existing.symbol, "created": False}
    item = WatchlistItem(symbol=symbol)
    db.add(item)
    db.commit()
    return {"symbol": symbol, "created": True}


@app.delete("/api/watchlist/{symbol}", status_code=204)
def delete_watchlist_item(symbol: str, db: Session = Depends(get_db)):
    symbol = _clean_symbol(symbol)
    item = db.scalar(select(WatchlistItem).where(WatchlistItem.symbol == symbol))
    if item:
        db.delete(item)
        db.commit()
    return None


@app.get("/api/portfolio")
def get_portfolio(db: Session = Depends(get_db)):
    scan = _scan()
    items = db.scalars(select(PortfolioPosition).order_by(PortfolioPosition.opened_on.desc())).all()
    return [_position_payload(item, scan) for item in items]


@app.post("/api/portfolio", status_code=201)
def add_manual_position(body: ManualPositionRequest, db: Session = Depends(get_db)):
    raise HTTPException(status_code=410, detail="Manual portfolio writes are retired; legacy records remain available in read-only history")


@app.post("/api/portfolio/{position_id}/close")
def close_manual_position(position_id: int, body: ManualCloseRequest, db: Session = Depends(get_db)):
    raise HTTPException(status_code=410, detail="Manual portfolio writes are retired; legacy records remain unchanged")


@app.get("/api/forward-paper")
def get_forward_paper(trading_mode: str = "all"):
    if trading_mode not in {"all", "swing", "intraday"}:
        raise HTTPException(status_code=422, detail="trading_mode must be all, swing, or intraday")
    book = get_forward_book(trading_mode=trading_mode)
    book["summary"]["mode"] = get_mode()
    book["summary"]["risk_profile"] = get_risk_profile()
    return book


@app.put("/api/forward-paper/risk-profile")
def update_forward_paper_risk_profile(body: dict):
    try:
        profile = set_risk_profile(str(body.get("risk_profile", "")))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"risk_profile": profile, "live_orders_enabled": False,
            "manual_approval_required": False}


@app.get("/api/forward-paper/risk-config")
def get_forward_paper_risk_config():
    config = load_adaptive_risk_config()
    return {key: getattr(config, key) for key in AdaptiveRiskConfig.__dataclass_fields__}


@app.put("/api/forward-paper/risk-config")
def update_forward_paper_risk_config(body: dict):
    current = load_adaptive_risk_config()
    if body.get("allow_live_orders", False) is not False or body.get("paper_trading_only", True) is not True:
        raise HTTPException(status_code=422, detail="Risk settings must remain paper-only with broker orders disabled")
    if body.get("require_manual_approval", False) is not False:
        raise HTTPException(status_code=422, detail="New qualified paper entries are automatic")
    known = set(AdaptiveRiskConfig.__dataclass_fields__)
    unknown = set(body) - known
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown risk settings: {', '.join(sorted(unknown))}")
    values = {key: getattr(current, key) for key in known}
    values.update(body)
    try:
        config = AdaptiveRiskConfig(**values).validate()
        save_adaptive_risk_config(config)
        log_risk_config_change(current.to_dict(), config.to_dict(), source="settings_api")
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {key: getattr(config, key) for key in AdaptiveRiskConfig.__dataclass_fields__}


@app.get("/api/forward-paper/risk-config/audit")
def forward_paper_risk_config_audit():
    return {"changes": get_risk_config_audit()}


@app.put("/api/forward-paper/mode")
def update_forward_paper_mode(body: dict):
    try:
        mode = set_mode(str(body.get("mode", "")))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"mode": mode, "live_orders_enabled": False}


@app.post("/api/forward-paper/{trade_id}/approve")
def approve_forward_paper_trade(trade_id: int, body: dict):
    raise HTTPException(status_code=410, detail="Manual approval is retired; new qualified paper signals queue automatically")


@app.get("/api/paper-trades")
def get_paper_trades(db: Session = Depends(get_db)):
    trades = db.scalars(select(PaperTrade).order_by(PaperTrade.opened_on.desc())).all()
    rows = [{
        "id": item.id, "symbol": item.symbol, "quantity": item.quantity,
        "entry_price": item.entry_price, "stop_loss": item.stop_loss,
        "target_price": item.target_price, "opened_on": item.opened_on.isoformat(),
        "status": item.status, "exit_price": item.exit_price,
        "closed_on": item.closed_on.isoformat() if item.closed_on else None,
        "realized_pnl_before_costs": ((item.exit_price - item.entry_price) * item.quantity
                                       if item.status == "CLOSED" else None),
    } for item in trades]
    return {"summary": summarize_paper_trades(rows), "trades": rows}


@app.get("/api/trade-ledger")
def get_trade_ledger():
    """Return one product snapshot: forward book plus additive legacy history projection."""
    book = get_forward_book()
    legacy_available = True
    try:
        with SessionLocal() as db:
            paper_trades = db.scalars(select(PaperTrade).order_by(PaperTrade.opened_on.desc())).all()
            positions = db.scalars(select(PortfolioPosition).order_by(PortfolioPosition.opened_on.desc())).all()
            legacy_records = normalize_legacy_records(paper_trades, positions)
    except SQLAlchemyError:
        legacy_available = False
        legacy_records = []
    records = sync_canonical_trade_ledger(legacy_records)
    return {"records": records, "record_count": len(records),
            "legacy_records_net_pnl_included": False, "live_orders_placed": False,
            "legacy_records_refreshed": legacy_available, "forward_book": book}


@app.post("/api/paper-trades", status_code=201)
def add_paper_trade(body: PaperTradeRequest, db: Session = Depends(get_db)):
    raise HTTPException(status_code=410, detail="Manual paper-trade writes are retired; qualified signals execute automatically in the forward-paper engine")


@app.post("/api/paper-trades/{trade_id}/close")
def close_paper_trade(trade_id: int, body: PaperTradeCloseRequest, db: Session = Depends(get_db)):
    raise HTTPException(status_code=410, detail="Manual paper-trade writes are retired; exits are simulated by the automatic paper engine")


@app.post("/api/alerts/telegram")
def send_manual_telegram_alert(body: TelegramAlertRequest):
    if body.manual_confirmation is not True:
        raise HTTPException(status_code=422, detail="Confirm that you want to send a Telegram alert")
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not telegram_configured(token, chat_id):
        raise HTTPException(status_code=503, detail="Telegram alerts are not configured")
    try:
        result = send_telegram_alert(_scan(), token, chat_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {**result, "external_service": "Telegram", "order_placed": False}

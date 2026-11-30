from contextlib import asynccontextmanager
import csv
from datetime import datetime
import json
from pathlib import Path
import re
import os
import secrets

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import HTMLResponse, JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nse_calendar import IST, get_expected_nse_sessions, get_latest_expected_nse_session
from risk_manager import (
    TOTAL_CAPITAL,
    MAX_DEPLOYMENT,
    MAX_RISK_PER_TRADE,
    MAX_OPEN_POSITIONS,
    MAX_POSITION_VALUE,
    MAX_AGGREGATE_OPEN_RISK,
)
from .db import SessionLocal, get_db, initialize_database
from .models import PaperTrade, PortfolioPosition, WatchlistItem
from .scan_service import load_latest_scan
from .schemas import (
    KiteHistoricalRequest, KiteStreamRequest, ManualCloseRequest, ManualPositionRequest,
    PaperTradeCloseRequest, PaperTradeRequest, TelegramAlertRequest,
    WatchlistRequest,
)
from paper_trading import summarize_paper_trades, validate_paper_entry
from telegram_alerts import send_telegram_alert, telegram_configured
from forward_paper import (
    get_forward_book, get_mode, set_mode, approve_signal,
    get_risk_profile, set_risk_profile,
)
from kite_market_data import KiteMarketDataError, begin_login as begin_kite_login
from kite_market_data import exchange_request_token, get_live_quotes
from kite_data_provider import (
    HistoricalDataService, InstrumentMasterService, KiteDataProvider,
    MarketDataQualityService, MarketDataRepository,
)
from kite_live_stream import kite_live_stream
from sector_classifications import SectorClassificationError, SectorClassificationService


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&._-]{1,32}$")
KITE_MAX_HISTORY_DAYS = {
    "day": 3650, "60minute": 90, "30minute": 60, "15minute": 30,
    "10minute": 30, "5minute": 14, "3minute": 7, "minute": 3,
}
KITE_DATA_PROVIDER = KiteDataProvider()


@asynccontextmanager
async def lifespan(app):
    try:
        initialize_database()
        app.state.database_initialized = True
    except Exception:
        # Keep read-only scanner status available while the local database is configured.
        app.state.database_initialized = False
    yield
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


def _scan():
    return load_latest_scan(PROJECT_ROOT, _expected_session())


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
    trades_path = results / "backtest_trades.csv"
    curve_path = results / "backtest_equity_curve.csv"
    if not all(path.is_file() for path in (metrics_path, assumptions_path, trades_path)):
        return {"available": False, "metrics": None, "assumptions": {}, "trades": [], "equity_curve": []}
    try:
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        assumptions = json.loads(assumptions_path.read_text(encoding="utf-8"))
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
        "risk_config": {
            "total_capital": TOTAL_CAPITAL,
            "max_deployment": MAX_DEPLOYMENT,
            "max_risk_per_trade": MAX_RISK_PER_TRADE,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "max_position_value": MAX_POSITION_VALUE,
        "max_aggregate_open_risk": MAX_AGGREGATE_OPEN_RISK,
            "holding_sessions": [2, 20],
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
                state = "AT_OR_BELOW_STOP"
            elif price >= float(trade["target_price"]):
                state = "AT_OR_ABOVE_TARGET"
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
            "read_only": True, "thresholds_are_alerts_not_fills": True,
            "live_orders_enabled": False}


@app.post("/api/kite/stream/start")
def start_kite_stream(body: KiteStreamRequest):
    """Subscribe only to NSE cash EQ symbols in the latest archived master."""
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
        return kite_live_stream.start({symbol: token_by_symbol[symbol] for symbol in symbols})
    except KiteMarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=503, detail="Could not read the archived Kite instrument master") from error


@app.post("/api/kite/stream/stop")
def stop_kite_stream():
    return kite_live_stream.stop()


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
    db.execute(text("SELECT pg_advisory_xact_lock(505051)"))
    if body.manual_recorded is not True:
        raise HTTPException(status_code=422, detail="Confirm this is a manually recorded existing position")
    symbol = _clean_symbol(body.symbol)
    if body.stop_loss >= body.entry_price:
        raise HTTPException(status_code=422, detail="Stop loss must be below entry price for a long cash position")
    if body.target_price is not None and body.target_price <= body.entry_price:
        raise HTTPException(status_code=422, detail="Target reference must be above entry price")
    planned_risk = (body.entry_price - body.stop_loss) * body.quantity
    investment = body.entry_price * body.quantity
    if planned_risk > MAX_RISK_PER_TRADE:
        raise HTTPException(status_code=422, detail="Recorded position exceeds the ₹500 planned risk limit")
    if investment > MAX_POSITION_VALUE:
        raise HTTPException(status_code=422, detail="Recorded position exceeds the ₹20,000 per-position limit")
    open_items = db.scalars(select(PortfolioPosition).where(PortfolioPosition.status == "OPEN")).all()
    aggregate_risk = sum((item.entry_price - item.stop_loss) * item.quantity for item in open_items)
    if aggregate_risk + planned_risk > MAX_AGGREGATE_OPEN_RISK:
        raise HTTPException(status_code=422, detail="Recorded positions would exceed the ₹1,500 aggregate risk limit")
    if len(open_items) >= MAX_OPEN_POSITIONS:
        raise HTTPException(status_code=422, detail="Maximum three open positions reached")
    deployed = sum(item.entry_price * item.quantity for item in open_items)
    if deployed + investment > MAX_DEPLOYMENT or deployed + investment > TOTAL_CAPITAL:
        raise HTTPException(status_code=422, detail="Recorded positions would exceed deployment limits")
    position = PortfolioPosition(
        symbol=symbol,
        quantity=body.quantity,
        entry_price=body.entry_price,
        stop_loss=body.stop_loss,
        target_price=body.target_price,
        opened_on=body.opened_on,
        status="OPEN",
    )
    db.add(position)
    db.commit()
    db.refresh(position)
    return {"id": position.id, "symbol": symbol, "manual_record_only": True, "order_placed": False}


@app.post("/api/portfolio/{position_id}/close")
def close_manual_position(position_id: int, body: ManualCloseRequest, db: Session = Depends(get_db)):
    if body.manual_confirmation is not True:
        raise HTTPException(status_code=422, detail="Confirm that this position was closed manually")
    position = db.get(PortfolioPosition, position_id)
    if position is None:
        raise HTTPException(status_code=404, detail="Position not found")
    if position.status != "OPEN":
        raise HTTPException(status_code=409, detail="Position is already closed")
    position.status = "CLOSED"
    position.exit_price = body.exit_price
    position.closed_on = body.closed_on
    db.commit()
    return {"id": position.id, "symbol": position.symbol, "status": "CLOSED", "order_placed": False}


@app.get("/api/forward-paper")
def get_forward_paper():
    book = get_forward_book()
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
            "manual_approval_required": profile == "adaptive_risk_v1"}


@app.put("/api/forward-paper/mode")
def update_forward_paper_mode(body: dict):
    try:
        mode = set_mode(str(body.get("mode", "")))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"mode": mode, "live_orders_enabled": False}


@app.post("/api/forward-paper/{trade_id}/approve")
def approve_forward_paper_trade(trade_id: int, body: dict):
    if body.get("manual_confirmation") is not True:
        raise HTTPException(status_code=422, detail="Confirm this simulated trade for next-session paper entry")
    if not approve_signal(trade_id):
        raise HTTPException(status_code=409, detail="Trade is no longer awaiting approval")
    return {"id": trade_id, "status": "QUEUED", "simulated_only": True, "order_placed": False}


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


@app.post("/api/paper-trades", status_code=201)
def add_paper_trade(body: PaperTradeRequest, db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(505051)"))
    if body.simulation_confirmation is not True:
        raise HTTPException(status_code=422, detail="Confirm this is a simulated paper trade")
    symbol = _clean_symbol(body.symbol)
    if body.target_price is not None and body.target_price <= body.entry_price:
        raise HTTPException(status_code=422, detail="Target reference must be above entry price")
    open_items = db.scalars(select(PaperTrade).where(PaperTrade.status == "OPEN")).all()
    deployed = sum(item.entry_price * item.quantity for item in open_items)
    aggregate_risk = sum((item.entry_price - item.stop_loss) * item.quantity for item in open_items)
    try:
        validate_paper_entry(body.entry_price, body.stop_loss, body.quantity, len(open_items), deployed, aggregate_risk)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    trade = PaperTrade(
        symbol=symbol, quantity=body.quantity, entry_price=body.entry_price,
        stop_loss=body.stop_loss, target_price=body.target_price,
        opened_on=body.opened_on, status="OPEN",
    )
    db.add(trade)
    db.commit()
    db.refresh(trade)
    return {"id": trade.id, "symbol": symbol, "status": "OPEN", "simulated_only": True, "order_placed": False}


@app.post("/api/paper-trades/{trade_id}/close")
def close_paper_trade(trade_id: int, body: PaperTradeCloseRequest, db: Session = Depends(get_db)):
    if body.simulation_confirmation is not True:
        raise HTTPException(status_code=422, detail="Confirm this is a simulated close")
    trade = db.get(PaperTrade, trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="Paper trade not found")
    if trade.status != "OPEN":
        raise HTTPException(status_code=409, detail="Paper trade is already closed")
    trade.status = "CLOSED"
    trade.exit_price = body.exit_price
    trade.closed_on = body.closed_on
    db.commit()
    return {"id": trade.id, "symbol": trade.symbol, "status": "CLOSED", "simulated_only": True, "order_placed": False}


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

#!/usr/bin/env python3
"""Resumable, read-only Kite daily-history ingestion through the local API.

The input symbol file must be an explicitly reviewed union of historical
research-universe symbols. The script never derives a historical universe from
today's instrument master, and downloaded Kite bars remain research-only until
identity, adjustment, corporate-action, and session-coverage gates pass.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from zoneinfo import ZoneInfo

import requests


DEFAULT_START = date(2020, 11, 26)
DEFAULT_END = date(2026, 11, 26)
# Keep chunks below the observed stale-runtime failure at 180 days. The
# current provider implementation supports 180-day chunks; 90-day requests
# are also safe against that still-running older process.
CHUNK_DAYS = 90


def read_symbols(path: Path) -> list[str]:
    import csv

    values = []
    with path.open(newline="", encoding="utf-8-sig") as source:
        sample = source.read(4096)
        source.seek(0)
        if "," in sample:
            reader = csv.DictReader(source)
            fields = {str(name).strip().lower(): name for name in (reader.fieldnames or [])}
            key = fields.get("symbol") or fields.get("tradingsymbol")
            if key is None:
                raise ValueError("CSV must contain a symbol or tradingsymbol column")
            values.extend(str(row.get(key, "")).strip().upper() for row in reader)
        else:
            values.extend(line.strip().upper() for line in source)
    symbols = sorted({value for value in values if value and value.lower() != "symbol"})
    if not symbols:
        raise ValueError("The symbol file contains no symbols")
    if any(not all(char.isalnum() or char in "&.-_" for char in symbol) for symbol in symbols):
        raise ValueError("The symbol file contains an unsupported symbol")
    return symbols


def chunks(start: date, end: date):
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=CHUNK_DAYS - 1), end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)


def existing_bounds(path: Path) -> tuple[date, date] | None:
    """Read local-date bounds from a normalized Kite archive without pandas."""
    import csv
    from datetime import datetime

    if not path.is_file():
        return None
    dates = []
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if "Timestamp" not in (reader.fieldnames or []):
            raise ValueError(f"Existing Kite archive has no Timestamp column: {path}")
        for row in reader:
            stamp = datetime.fromisoformat(row["Timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError(f"Existing Kite archive has a timezone-free timestamp: {path}")
            dates.append(stamp.astimezone(ZoneInfo("Asia/Kolkata")).date())
    return (min(dates), max(dates)) if dates else None


def request_windows(symbol: str, start: date, end: date, archive_root: Path):
    """Expand existing histories outward in adjacent chunks, avoiding huge gaps."""
    archive = archive_root / f"NSE_{symbol}_day.csv"
    bounds = existing_bounds(archive)
    if bounds is None:
        return list(chunks(start, end))
    oldest, newest = bounds
    windows = []
    cursor = oldest
    while cursor > start:
        left = max(start, cursor - timedelta(days=CHUNK_DAYS))
        windows.append((left, cursor - timedelta(days=1)))
        cursor = left
    cursor = newest + timedelta(days=1)
    while cursor <= end:
        right = min(cursor + timedelta(days=CHUNK_DAYS - 1), end)
        windows.append((cursor, right))
        cursor = right + timedelta(days=1)
    return windows


def prepare_api(session: requests.Session, base: str) -> dict:
    """Check auth/orders and require the cached-master runtime before bulk work."""
    response = session.get(f"{base}/api/kite/health", timeout=(5, 20))
    if not response.ok:
        raise RuntimeError(f"Kite health check failed with HTTP {response.status_code}")
    health = response.json()
    if health.get("authenticated") is not True:
        raise RuntimeError("Kite is not authenticated; connect a read-only session first")
    if health.get("orders_enabled") is not False or health.get("live_orders_enabled") is not False:
        raise RuntimeError("Kite health did not confirm that broker orders are disabled")
    if health.get("instrument_master_cache_fresh") is not True:
        refresh = session.post(f"{base}/api/kite/instruments/refresh", timeout=(5, 60))
        if not refresh.ok:
            raise RuntimeError(f"Instrument-master refresh failed with HTTP {refresh.status_code}")
        response = session.get(f"{base}/api/kite/health", timeout=(5, 20))
        if not response.ok:
            raise RuntimeError(f"Kite health recheck failed with HTTP {response.status_code}")
        health = response.json()
    if health.get("instrument_master_cache_fresh") is not True:
        raise RuntimeError(
            "The serving API has not loaded the cached instrument-master change; "
            "restart it before bulk ingestion to avoid repeated master downloads and Kite 429s"
        )
    return health


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols-file", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--end", type=date.fromisoformat, default=DEFAULT_END)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--state", type=Path, default=Path("data/kite_market_data/universe_ingestion_state.json"))
    parser.add_argument("--report", type=Path, default=Path("data/kite_market_data/universe_ingestion_report.json"))
    parser.add_argument("--retry-delay", type=float, default=2.0)
    parser.add_argument("--workers", type=int, default=3,
                        help="Concurrent symbol workers; the API enforces its shared Kite rate limit")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.retry_delay < 0:
        parser.error("--retry-delay must be nonnegative")
    if not 1 <= args.workers <= 3:
        parser.error("--workers must be between 1 and 3")
    symbols = read_symbols(args.symbols_file)
    archive_root = Path("data/kite_market_data/history")
    plan_by_symbol = {symbol: request_windows(symbol, args.start, args.end, archive_root)
                      for symbol in symbols}
    plan = [(symbol, left, right) for symbol, windows in plan_by_symbol.items()
            for left, right in windows]
    input_hash = hashlib.sha256("\n".join(symbols).encode()).hexdigest()
    if args.dry_run:
        print(json.dumps({"symbols": len(symbols), "requests": len(plan), "start": str(args.start),
                          "end": str(args.end), "symbols_sha256": input_hash,
                          "api_url": args.api_url}, indent=2))
        return 0

    token = os.environ.get("PKSCREENER_API_TOKEN", "").strip()
    if not token:
        parser.error("PKSCREENER_API_TOKEN is required in the environment")

    args.state.parent.mkdir(parents=True, exist_ok=True)
    identity = {"symbols_sha256": input_hash, "start": str(args.start), "end": str(args.end),
                "interval": "day", "chunk_days": CHUNK_DAYS}
    if args.state.exists():
        state = json.loads(args.state.read_text(encoding="utf-8"))
        if state.get("identity") != identity:
            parser.error("State file belongs to a different symbol list or date range; choose another --state path")
    else:
        state = {"identity": identity, "completed": {}, "failures": {}}

    # A prior API 429/5xx may leave a gap inside an otherwise wide archive
    # interval. Re-add retryable checkpoints even when current min/max bounds
    # would otherwise make that interval look covered.
    for key, error in state["failures"].items():
        if "HTTP 404" in error:
            continue
        try:
            symbol, left_text, right_text = key.split(":", 2)
            left, right = date.fromisoformat(left_text), date.fromisoformat(right_text)
        except ValueError:
            continue
        if symbol in plan_by_symbol and key not in state["completed"]:
            if (left, right) not in plan_by_symbol[symbol]:
                plan_by_symbol[symbol].append((left, right))
    plan = [(symbol, left, right) for symbol, windows in plan_by_symbol.items()
            for left, right in windows]

    base = args.api_url.rstrip("/")
    preflight_session = requests.Session()
    preflight_session.headers.update({"Authorization": f"Bearer {token}"})
    try:
        runtime_health = prepare_api(preflight_session, base)
    except (requests.RequestException, ValueError, RuntimeError) as error:
        parser.error(str(error))
    finally:
        preflight_session.close()
    state_lock = threading.Lock()
    console_lock = threading.Lock()
    progress = {"finished": 0}

    def save_state():
        temporary = args.state.with_suffix(args.state.suffix + ".tmp")
        temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(args.state)

    def ingest_symbol(symbol):
        for left, right in plan_by_symbol[symbol]:
            key = f"{symbol}:{left}:{right}"
            with state_lock:
                if key in state["completed"]:
                    continue
            response = None
            error = None
            for attempt in range(3):
                try:
                    response = requests.post(
                        f"{base}/api/kite/historical",
                        json={"symbol": symbol, "interval": "day", "start_date": str(left), "end_date": str(right)},
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=(5, 180),
                    )
                    if response.ok:
                        break
                    error = f"HTTP {response.status_code}: {response.text[:300]}"
                    if response.status_code < 500 and response.status_code != 429:
                        break
                except requests.RequestException as exc:
                    error = f"{type(exc).__name__}: {exc}"
                if attempt < 2:
                    time.sleep(args.retry_delay * (attempt + 1))
            with state_lock:
                if response is not None and response.ok:
                    try:
                        payload = response.json()
                        state["completed"][key] = {
                            "status": payload.get("status"), "candle_count": payload.get("candle_count"),
                            "start_date": payload.get("start_date"), "end_date": payload.get("end_date"),
                            "session_coverage_verified": payload.get("session_coverage_verified"),
                            "adjustment_status": payload.get("adjustment_status"),
                        }
                        state["failures"].pop(key, None)
                    except (ValueError, AttributeError) as exc:
                        state["failures"][key] = f"Invalid API response: {exc}"
                else:
                    state["failures"][key] = error or "No response from local API"
                save_state()
                progress["finished"] += 1
                outcome = "saved" if key in state["completed"] else "failed"
                with console_lock:
                    print(f"[{progress['finished']}/{len(plan)}] {symbol} {left}..{right}: {outcome}", flush=True)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(ingest_symbol, symbol) for symbol in symbols]
        for future in as_completed(futures):
            future.result()

    with state_lock:
        temporary = args.state.with_suffix(args.state.suffix + ".tmp")
        temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(args.state)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": 1, "source": "kite_connect", "interval": "day",
        "requested_start": str(args.start), "requested_end": str(args.end),
        "symbols_file": str(args.symbols_file), "symbols_sha256": input_hash,
        "symbol_count": len(symbols), "request_count": len(plan) + len(state["completed"]),
        "completed_request_count": len(state["completed"]), "failed_request_count": len(state["failures"]),
        "completed": state["completed"], "failures": state["failures"],
        "runtime_preflight": {
            "authenticated": runtime_health.get("authenticated"),
            "orders_enabled": runtime_health.get("orders_enabled"),
            "instrument_master_cache_fresh": runtime_health.get("instrument_master_cache_fresh"),
        },
        "adjustment_status": "unadjusted_provider_data",
        "historical_instrument_identity": "unverified_current_master_mapping",
        "corporate_actions_status": "not_verified", "backtest_eligible": False,
        "live_orders_enabled": False,
    }
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"completed_requests": report["completed_request_count"],
                      "failed_requests": report["failed_request_count"],
                      "report": str(args.report)}, indent=2))
    return 1 if state["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())

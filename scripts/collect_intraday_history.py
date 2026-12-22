#!/usr/bin/env python3
"""Collect read-only Kite 5-minute candles for future intraday evaluation.

The collector writes raw, explicitly unverified archives. It does not label
them backtest-eligible or derive historical Nifty 100 membership from today's
universe snapshot.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nifty100_universe import load_nifty100_universe, get_verified_nifty100_manifest  # noqa: E402
from nse_calendar import get_latest_expected_nse_session  # noqa: E402

DATA_DIR = ROOT / "data" / "intraday_history"
CHUNK_DAYS = 12
EXCHANGE_TZ = ZoneInfo("Asia/Kolkata")


def _timestamp(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Kite historical candle timestamp must include a timezone")
    return stamp.astimezone(EXCHANGE_TZ).isoformat(timespec="seconds")


def merge_candles(path: Path, candles: list[dict]) -> int:
    """Merge rows idempotently by timestamp while retaining unverified provenance."""
    rows = {}
    if path.is_file():
        with path.open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                rows[row["Timestamp"]] = row
    for candle in candles:
        stamp = _timestamp(candle["timestamp"])
        clean = {"Timestamp": stamp}
        for source, target in (("open", "Open"), ("high", "High"), ("low", "Low"),
                               ("close", "Close"), ("volume", "Volume")):
            value = float(candle[source]) if target != "Volume" else int(candle[source])
            if value < 0 or (target != "Volume" and value <= 0):
                raise ValueError(f"Invalid Kite candle value: {target}")
            clean[target] = value
        if clean["High"] < max(clean["Open"], clean["Close"], clean["Low"]) or clean["Low"] > min(clean["Open"], clean["Close"], clean["High"]):
            raise ValueError("Kite returned impossible intraday OHLC values")
        clean["Complete"] = True
        clean["Coverage"] = "kite_historical_unverified"
        rows[stamp] = clean
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, fieldnames=["Timestamp", "Open", "High", "Low", "Close",
                                                     "Volume", "Complete", "Coverage"])
        writer.writeheader()
        for stamp in sorted(rows):
            writer.writerow(rows[stamp])
    return len(candles)


def request_chunks(start: date, end: date):
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=CHUNK_DAYS - 1), end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)


def collect(api_url: str, token: str, symbols: list[str], start: date, end: date,
            output_dir: Path, delay_seconds: float = 0.25,
            interval: str = "5minute"):
    if not token:
        raise ValueError("PKSCREENER_API_TOKEN must be set in the environment")
    if (end - start).days >= 14:
        raise ValueError("Kite local API allows at most 14 calendar days per 5-minute request")
    session = requests.Session()
    headers = {"Authorization": f"Bearer {token}"}
    counts, failures = {}, {}
    for symbol in symbols:
        archive = output_dir / f"NSE_{symbol}_{interval}.csv"
        total = 0
        for left, right in request_chunks(start, end):
            try:
                response = session.post(
                    f"{api_url.rstrip('/')}/api/kite/historical", headers=headers,
                    json={"symbol": symbol, "interval": interval,
                          "start_date": left.isoformat(), "end_date": right.isoformat()},
                    timeout=60)
            except requests.RequestException as exc:
                failures[symbol] = {"status": "REQUEST_FAILED", "message": str(exc)[:240]}
                break
            if response.status_code != 200:
                failures[symbol] = {"status": response.status_code,
                                    "message": "Local Kite history request failed"}
                break
            try:
                result = response.json()
            except ValueError:
                failures[symbol] = {"status": "INVALID_JSON",
                                    "message": "Historical endpoint returned invalid JSON"}
                break
            if result.get("status") != "INGESTED" or result.get("source") != "kite_connect":
                failures[symbol] = {"status": "INVALID_RESPONSE",
                                    "message": "Historical endpoint did not return a Kite history result"}
                break
            total += merge_candles(archive, result.get("candles") or [])
            time.sleep(max(0, delay_seconds))
        counts[symbol] = total
    manifest = {
        "generated_at_utc": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "source": "Kite Connect historical candles via protected local API",
        "interval": interval, "coverage_start_requested": start.isoformat(),
        "coverage_end_requested": end.isoformat(), "symbols": symbols,
        "universe_snapshot": "current Nifty 100 EQ only; not point-in-time membership",
        "universe_manifest_sha256": hashlib.sha256(
            json.dumps(get_verified_nifty100_manifest(), sort_keys=True).encode()).hexdigest(),
        "candle_adjustment_status": "unadjusted_provider_data",
        "historical_session_completeness_verified": False,
        "point_in_time_universe_verified": False,
        "backtest_eligible": False, "live_orders_enabled": False,
        "candle_rows_written": counts, "failures": failures,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "collection_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default=os.environ.get("PKSCREENER_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat,
                        default=get_latest_expected_nse_session())
    parser.add_argument("--output-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--delay-seconds", type=float, default=0.25)
    parser.add_argument("--interval", choices=("minute", "5minute", "15minute"),
                        default="5minute")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    symbols = load_nifty100_universe()
    start = args.start or args.end
    if start > args.end or (args.end - start).days >= 14:
        parser.error("Choose a valid 1–14 calendar-day window")
    if args.dry_run:
        print(json.dumps({"symbols": len(symbols), "start": str(start), "end": str(args.end),
                          "requests": len(symbols) * len(list(request_chunks(start, args.end))),
                          "source": "protected local Kite API", "backtest_eligible": False}, indent=2))
        return
    report = collect(args.api_url, os.environ.get("PKSCREENER_API_TOKEN", "").strip(),
                     symbols, start, args.end, args.output_dir, args.delay_seconds,
                     args.interval)
    print(json.dumps({"symbols": len(symbols), "written_rows": sum(report["candle_rows_written"].values()),
                      "failed_symbols": len(report["failures"]), "backtest_eligible": False}, indent=2))


if __name__ == "__main__":
    main()

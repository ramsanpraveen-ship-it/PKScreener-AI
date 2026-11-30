#!/usr/bin/env python3
"""Write a fail-closed coverage report for the five-year backtest inputs."""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nse_calendar import NSE_HOLIDAYS_BY_YEAR  # noqa: E402
from nifty500_membership import NIFTY500_EVENTS  # noqa: E402

TARGET_START = date(2021, 11, 26)
TARGET_END = date(2026, 11, 26)
WARMUP_START = date(2020, 11, 26)
OHLCV_COLUMNS = {"Open", "High", "Low", "Close", "Volume"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def csv_date_summary(path: Path, date_column: str | None = None) -> dict:
    if not path.exists():
        return {"exists": False, "rows": 0, "start": None, "end": None}
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        columns = reader.fieldnames or []
        date_col = date_column or next((c for c in columns if c.lower() == "date"), None)
        dates = []
        invalid = 0
        for row in reader:
            try:
                dates.append(date.fromisoformat(str(row[date_col])[:10]))
            except (TypeError, ValueError, KeyError):
                invalid += 1
    return {
        "exists": True,
        "columns": columns,
        "rows": len(dates),
        "invalid_date_rows": invalid,
        "start": min(dates).isoformat() if dates else None,
        "end": max(dates).isoformat() if dates else None,
        "sha256": sha256(path),
    }


def stock_archive_summary(stocks_dir: Path) -> dict:
    files = sorted(stocks_dir.glob("*.csv"))
    starts, ends = [], []
    missing_columns, invalid_rows = [], 0
    dividend_columns = split_columns = nonzero_dividend_rows = nonzero_split_rows = 0
    for path in files:
        summary = csv_date_summary(path)
        columns = set(summary.get("columns", []))
        missing = sorted(({"Date"} | OHLCV_COLUMNS) - columns)
        if missing:
            missing_columns.append({"symbol": path.stem, "missing": missing})
        if "Dividends" in columns:
            dividend_columns += 1
        if "Stock Splits" in columns:
            split_columns += 1
        invalid_rows += summary.get("invalid_date_rows", 0)
        if summary.get("start"):
            starts.append(date.fromisoformat(summary["start"]))
        if summary.get("end"):
            ends.append(date.fromisoformat(summary["end"]))
        with path.open(newline="", encoding="utf-8-sig") as source:
            for row in csv.DictReader(source):
                try:
                    nonzero_dividend_rows += float(row.get("Dividends") or 0) != 0
                    nonzero_split_rows += float(row.get("Stock Splits") or 0) != 0
                except (TypeError, ValueError):
                    invalid_rows += 1
    return {
        "file_count": len(files),
        "earliest_symbol_start": min(starts).isoformat() if starts else None,
        "latest_symbol_end": max(ends).isoformat() if ends else None,
        "files_missing_required_ohlcv_columns": missing_columns,
        "invalid_rows": invalid_rows,
        "files_with_dividend_column": dividend_columns,
        "files_with_split_column": split_columns,
        "nonzero_dividend_rows": nonzero_dividend_rows,
        "nonzero_split_rows": nonzero_split_rows,
        "covers_warmup_and_target": bool(starts and ends and min(starts) <= WARMUP_START and max(ends) >= TARGET_END),
        # Fields being present do not prove complete action sourcing.
        "corporate_action_completeness": "UNVERIFIED",
    }


def build_report(data_dir: Path) -> dict:
    manifest_path = data_dir / "universe_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    price_path, tri_path = data_dir / "nifty50_price.csv", data_dir / "nifty50_tri.csv"
    price = csv_date_summary(price_path)
    tri = csv_date_summary(tri_path)
    price_dates = set()
    tri_dates = set()
    for path, target in ((price_path, price_dates), (tri_path, tri_dates)):
        if path.exists():
            with path.open(newline="", encoding="utf-8-sig") as source:
                for row in csv.DictReader(source):
                    try:
                        target.add(date.fromisoformat(str(row.get("date") or row.get("Date"))[:10]))
                    except (TypeError, ValueError):
                        pass

    stock = stock_archive_summary(data_dir / "stocks")
    universe_path = data_dir / "universe_history.csv"
    universe = csv_date_summary(universe_path, "valid_from")
    universe_rows = 0
    universe_sources_missing = 0
    if universe_path.exists():
        with universe_path.open(newline="", encoding="utf-8-sig") as source:
            for row in csv.DictReader(source):
                universe_rows += 1
                universe_sources_missing += not bool((row.get("source_url") or "").strip())

    calendar_years = sorted(NSE_HOLIDAYS_BY_YEAR)
    membership_dates = sorted({event["effective_date"] for event in NIFTY500_EVENTS})
    kite_manifests = sorted((ROOT / "data" / "kite_market_data" / "history").glob("*.manifest.json"))
    kite_series = []
    for path in kite_manifests:
        item = json.loads(path.read_text(encoding="utf-8"))
        kite_series.append({
            "symbol": item.get("symbol"), "interval": item.get("interval"),
            "bar_count": item.get("bar_count"), "first_bar_utc": item.get("first_bar_utc"),
            "last_bar_utc": item.get("last_bar_utc"),
            "adjustment_status": item.get("adjustment_status"),
            "corporate_actions_status": item.get("corporate_actions_status"),
            "backtest_eligible": item.get("backtest_eligible", False),
            "manifest_sha256": sha256(path),
        })

    price_tri_match = bool(price_dates and price_dates == tri_dates)
    benchmark_covers = bool(
        price.get("start") and price.get("end")
        and date.fromisoformat(price["start"]) <= WARMUP_START
        and date.fromisoformat(price["end"]) >= TARGET_END
    )
    universe_start = manifest.get("coverage_start")
    universe_end = manifest.get("coverage_end")
    universe_covers = bool(
        universe_start and universe_end
        and date.fromisoformat(universe_start) <= WARMUP_START
        and date.fromisoformat(universe_end) >= TARGET_END
    )
    calendar_covers_warmup = min(calendar_years) <= WARMUP_START.year
    blockers = []
    if not benchmark_covers:
        blockers.append("Official Nifty 50 price/TRI files do not cover the required warm-up and five-year window.")
    if not price_tri_match:
        blockers.append("Price and TRI dates are missing or do not match exactly.")
    if not calendar_covers_warmup:
        blockers.append("The sourced NSE calendar does not cover the 2020 warm-up year.")
    if not universe_covers:
        blockers.append("Point-in-time membership coverage does not span the required warm-up and five-year window.")
    if not stock["covers_warmup_and_target"]:
        blockers.append("Stock OHLCV files do not cover the required warm-up and five-year window.")
    if stock["files_missing_required_ohlcv_columns"]:
        blockers.append("One or more stock files lack required OHLCV columns.")
    blockers.append("Corporate-action and dividend source completeness is unverified.")
    blockers.append("Kite historical sample(s) are unadjusted and explicitly not backtest eligible.")
    blockers.append("Historical Nifty 500 membership events before 2026 are not reconciled.")

    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": "INCOMPLETE" if blockers else "READY_FOR_REVIEW",
        "live_orders_enabled": False,
        "requested_period": {
            "performance_start": TARGET_START.isoformat(),
            "performance_end": TARGET_END.isoformat(),
            "warmup_start": WARMUP_START.isoformat(),
        },
        "benchmark": {
            "price": price, "tri": tri,
            "price_tri_dates_match": price_tri_match,
            "covers_required_window": benchmark_covers,
            "source": manifest.get("benchmark_source"),
        },
        "calendar": {
            "sourced_years": calendar_years,
            "warmup_start_year_covered": calendar_covers_warmup,
            "2027_status": "NOT_VERIFIED",
        },
        "universe": {
            "manifest_coverage_start": universe_start,
            "manifest_coverage_end": universe_end,
            "manifest_claims_point_in_time_complete": manifest.get("complete_point_in_time_history"),
            "covers_required_window": universe_covers,
            "membership_interval_rows": universe_rows,
            "membership_rows_missing_source": universe_sources_missing,
            "membership_event_count": len(NIFTY500_EVENTS),
            "membership_event_earliest_effective_date": membership_dates[0] if membership_dates else None,
            "membership_event_latest_effective_date": membership_dates[-1] if membership_dates else None,
        },
        "stock_ohlcv": stock,
        "kite_historical_archives": kite_series,
        "blockers": blockers,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data" / "backtest")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "backtest" / "reports" / "five_year_foundation_audit.json")
    parser.add_argument("--overwrite", action="store_true", help="Replace only the report output path")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() and not args.overwrite:
        parser.error(f"Refusing to overwrite existing report: {output}")
    report = build_report(args.data_dir.resolve())
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "overall_status": report["overall_status"],
                      "blocker_count": len(report["blockers"])}, sort_keys=True))


if __name__ == "__main__":
    main()

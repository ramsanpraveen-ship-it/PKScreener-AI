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
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nse_calendar import NSE_HOLIDAYS_BY_YEAR, get_expected_nse_sessions  # noqa: E402
from nifty500_membership import NIFTY500_EVENTS  # noqa: E402
from nifty500_review_events import (  # noqa: E402
    NIFTY500_REVIEW_EVENTS,
    NIFTY500_REVIEW_NOTICE_COUNT,
    NIFTY500_STANDALONE_EXCLUSION_EVENTS,
)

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
    result = {
        "exists": True,
        "columns": columns,
        "rows": len(dates),
        "invalid_date_rows": invalid,
        "start": min(dates).isoformat() if dates else None,
        "end": max(dates).isoformat() if dates else None,
        "sha256": sha256(path),
    }
    if dates:
        try:
            expected = set(get_expected_nse_sessions(min(dates), max(dates)))
            actual = set(dates)
            result.update({
                "calendar_session_count": len(expected),
                "missing_calendar_sessions": len(expected - actual),
                "unexpected_calendar_sessions": len(actual - expected),
                "calendar_matches_archive": expected == actual,
            })
        except ValueError as error:
            result.update({"calendar_matches_archive": False, "calendar_unavailable_reason": str(error)})
    return result


def kite_csv_summary(path: Path) -> dict:
    if not path.exists():
        return {"exists": False}
    required = {"Timestamp", *OHLCV_COLUMNS}
    dates, stamps = [], set()
    duplicates = invalid = 0
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        columns = set(reader.fieldnames or [])
        for row in reader:
            try:
                stamp = datetime.fromisoformat(row["Timestamp"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    raise ValueError("timestamp lacks timezone")
                local_day = stamp.astimezone(ZoneInfo("Asia/Kolkata")).date()
                key = stamp.isoformat()
                duplicates += key in stamps
                stamps.add(key)
                dates.append(local_day)
            except (TypeError, ValueError, KeyError):
                invalid += 1
    result = {
        "exists": True,
        "columns_missing": sorted(required - columns),
        "rows": len(dates),
        "duplicate_timestamps": duplicates,
        "invalid_rows": invalid,
        "local_start": min(dates).isoformat() if dates else None,
        "local_end": max(dates).isoformat() if dates else None,
        "sha256": sha256(path),
    }
    if dates:
        try:
            expected = set(get_expected_nse_sessions(min(dates), max(dates)))
            actual = set(dates)
            result.update({
                "calendar_session_count": len(expected),
                "missing_calendar_sessions": len(expected - actual),
                "unexpected_calendar_sessions": len(actual - expected),
                "calendar_matches_archive": expected == actual,
            })
        except ValueError as error:
            result.update({"calendar_matches_archive": False, "calendar_unavailable_reason": str(error)})
    return result


def membership_interval_summary(path: Path) -> dict:
    if not path.exists():
        return {"exists": False, "interval_rows": 0, "coverage_start": None, "coverage_end": None}
    starts, ends = [], []
    symbols, sources = set(), set()
    invalid = missing_source = 0
    intervals = []
    with path.open(newline="", encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            try:
                start = date.fromisoformat(str(row["valid_from"])[:10])
                end = date.fromisoformat(str(row["valid_to"])[:10])
                if end < start:
                    raise ValueError("interval ends before it starts")
            except (TypeError, ValueError, KeyError):
                invalid += 1
                continue
            starts.append(start)
            ends.append(end)
            symbols.add(str(row.get("symbol") or "").strip().upper())
            source_url = str(row.get("source_url") or "").strip()
            missing_source += not bool(source_url)
            if source_url:
                sources.add(source_url)
            intervals.append((start, end))

    start = min(starts) if starts else None
    end = max(ends) if ends else None
    session_counts = {}
    if start and end:
        try:
            sessions = get_expected_nse_sessions(start, end)
            session_counts = {session: 0 for session in sessions}
            for interval_start, interval_end in intervals:
                for session in get_expected_nse_sessions(interval_start, interval_end):
                    session_counts[session] = session_counts.get(session, 0) + 1
        except ValueError:
            session_counts = {}
    count_values = list(session_counts.values())
    return {
        "exists": True,
        "interval_rows": len(intervals),
        "invalid_intervals": invalid,
        "coverage_start": start.isoformat() if start else None,
        "coverage_end": end.isoformat() if end else None,
        "distinct_symbols": len(symbols - {""}),
        "unique_source_urls": len(sources),
        "rows_missing_source": missing_source,
        "nse_session_count": len(session_counts),
        "sessions_without_any_member": sum(value == 0 for value in count_values),
        "min_members_per_session": min(count_values) if count_values else None,
        "max_members_per_session": max(count_values) if count_values else None,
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


def build_report(data_dir: Path, benchmark_dir: Path | None = None) -> dict:
    manifest_path = data_dir / "universe_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    if benchmark_dir is None:
        candidate = ROOT / "data" / "historical_archives" / f"nifty50_{WARMUP_START}_{TARGET_END}"
        benchmark_dir = candidate if candidate.is_dir() else data_dir
    benchmark_manifest_path = benchmark_dir / "benchmark_manifest.json"
    benchmark_manifest = json.loads(benchmark_manifest_path.read_text(encoding="utf-8")) if benchmark_manifest_path.exists() else {}
    price_path, tri_path = benchmark_dir / "nifty50_price.csv", benchmark_dir / "nifty50_tri.csv"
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
    universe = membership_interval_summary(universe_path)

    calendar_years = sorted(NSE_HOLIDAYS_BY_YEAR)
    membership_dates = sorted({event["effective_date"] for event in NIFTY500_EVENTS})
    history_dir = ROOT / "data" / "kite_market_data" / "history"
    latest_manifests: dict[tuple[str, str], tuple[Path, dict]] = {}
    for path in sorted(history_dir.glob("*.manifest.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        key = (item.get("symbol", ""), item.get("interval", ""))
        prior = latest_manifests.get(key)
        if prior is None or item.get("retrieved_at_utc", "") > prior[1].get("retrieved_at_utc", ""):
            latest_manifests[key] = (path, item)
    kite_series = []
    for (symbol, interval), (path, item) in sorted(latest_manifests.items()):
        normalized = history_dir / item.get("normalized_file", "")
        kite_series.append({
            "symbol": symbol, "interval": interval,
            "bar_count": item.get("bar_count"), "first_bar_utc": item.get("first_bar_utc"),
            "last_bar_utc": item.get("last_bar_utc"),
            "adjustment_status": item.get("adjustment_status"),
            "corporate_actions_status": item.get("corporate_actions_status"),
            "instrument_mapping_status": item.get("instrument_mapping_status"),
            "backtest_eligible": item.get("backtest_eligible", False),
            "provider_latest_request_session_coverage_verified": item.get("quality", {}).get("session_coverage_verified", False),
            "calendar_unavailable_reason": item.get("quality", {}).get("calendar_unavailable_reason"),
            "quality": item.get("quality"),
            "archive": kite_csv_summary(normalized),
            "manifest_sha256": sha256(path),
        })

    price_tri_match = bool(price_dates and price_dates == tri_dates)
    benchmark_covers = bool(
        price.get("start") and price.get("end")
        and date.fromisoformat(price["start"]) <= WARMUP_START
        and date.fromisoformat(price["end"]) >= TARGET_END
    )
    universe_start = universe.get("coverage_start")
    universe_end = universe.get("coverage_end")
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
    blockers.append(
        "The official review and standalone-removal event candidates are not fully "
        "reconciled for symbol identity, EQ-series treatment, and the current constituent snapshot."
    )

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
            "source": benchmark_manifest.get("price_source") or manifest.get("benchmark_source"),
            "archive_manifest_sha256": sha256(benchmark_manifest_path) if benchmark_manifest_path.exists() else None,
            "session_calendar_verified": benchmark_manifest.get("session_calendar_verified", False),
            "calendar_validation": benchmark_manifest.get("calendar_validation"),
        },
        "calendar": {
            "sourced_years": calendar_years,
            "warmup_start_year_covered": calendar_covers_warmup,
            "2027_status": "NOT_VERIFIED",
        },
        "universe": {
            "membership_file_coverage_start": universe_start,
            "membership_file_coverage_end": universe_end,
            "manifest_data_coverage_start": manifest.get("coverage_start"),
            "manifest_data_coverage_end": manifest.get("coverage_end"),
            "manifest_performance_start": manifest.get("performance_start"),
            "manifest_performance_end": manifest.get("performance_end"),
            "manifest_claims_point_in_time_complete": manifest.get("complete_point_in_time_history"),
            "covers_required_window": universe_covers,
            "membership_interval_rows": universe.get("interval_rows", 0),
            "membership_rows_missing_source": universe.get("rows_missing_source", 0),
            "membership_interval_validation": universe,
            "membership_event_count": len(NIFTY500_EVENTS),
            "membership_event_earliest_effective_date": membership_dates[0] if membership_dates else None,
            "membership_event_latest_effective_date": membership_dates[-1] if membership_dates else None,
            "official_core_review_ledger": {
                "event_count": len(NIFTY500_REVIEW_EVENTS),
                "notice_count": NIFTY500_REVIEW_NOTICE_COUNT,
                "earliest_effective_date": min(event["effective_date"] for event in NIFTY500_REVIEW_EVENTS),
                "latest_effective_date": max(event["effective_date"] for event in NIFTY500_REVIEW_EVENTS),
                "unique_source_pdf_count": len({event["source_url"] for event in NIFTY500_REVIEW_EVENTS}),
                "standalone_exclusion_event_count": len(NIFTY500_STANDALONE_EXCLUSION_EVENTS),
                "candidate_event_count": len(NIFTY500_REVIEW_EVENTS) + len(NIFTY500_STANDALONE_EXCLUSION_EVENTS),
                "symbol_identity_mappings_with_separate_source": sum(
                    "symbol_source_url" in event for event in NIFTY500_STANDALONE_EXCLUSION_EVENTS
                ),
                "accepted_for_backtest": False,
            },
        },
        "stock_ohlcv": stock,
        "kite_historical_archives": kite_series,
        "blockers": blockers,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data" / "backtest")
    parser.add_argument("--benchmark-dir", type=Path, help="Official benchmark archive directory; defaults to the five-year archive when present")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "backtest" / "reports" / "five_year_foundation_audit.json")
    parser.add_argument("--overwrite", action="store_true", help="Replace only the report output path")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() and not args.overwrite:
        parser.error(f"Refusing to overwrite existing report: {output}")
    report = build_report(args.data_dir.resolve(), args.benchmark_dir.resolve() if args.benchmark_dir else None)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "overall_status": report["overall_status"],
                      "blocker_count": len(report["blockers"])}, sort_keys=True))


if __name__ == "__main__":
    main()

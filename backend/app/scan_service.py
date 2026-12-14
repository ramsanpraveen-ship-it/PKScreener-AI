"""Fail-closed reader for completed screener outputs."""

import csv
import json
from pathlib import Path
from swing_universe import (
    UNIVERSES, get_active_swing_universe_id, get_swing_universe_manifest, load_swing_universe,
)


def load_latest_scan(project_dir, expected_session, universe_id=None):
    output_dir = Path(project_dir) / "data" / "screening_results"
    metadata_files = sorted(output_dir.glob("scan_metadata_*.json"))
    empty = {
        "status": "NO_VALIDATED_SCAN",
        "expected_session": str(expected_session),
        "latest_data_date": None,
        "message": "Run the screener after its freshness checks pass.",
        "candidates": [],
    }
    if not metadata_files:
        return empty

    # Never fall back to an older fresh scan if the latest scan is partial/stale.
    metadata_path = metadata_files[-1]
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {**empty, "status": "INVALID_SCAN_METADATA", "message": "Latest scan metadata cannot be read."}

    expected = str(expected_session)
    universe_id = universe_id or get_active_swing_universe_id()
    universe_config = UNIVERSES[universe_id]
    expected_schema_versions = {4} if universe_id != "NIFTY100" else {3, 4}
    dates = metadata.get("stock_dates")
    latest_date = max((str(value) for value in (dates or {}).values()), default=None)
    try:
        current_universe = load_swing_universe(universe_id, project_dir=project_dir)
        current_manifest = get_swing_universe_manifest(universe_id, project_dir=project_dir)
    except (OSError, ValueError, json.JSONDecodeError):
        return {**empty, "status": "INVALID_UNIVERSE", "message": f"The verified {universe_config['label']} snapshot is unavailable."}
    if (metadata.get("schema_version") not in expected_schema_versions
            or metadata.get("universe_id") != universe_id
            or metadata.get("universe_count") != current_manifest.get("constituent_count")
            or metadata.get("universe_snapshot_sha256") != current_manifest.get("normalized_sha256")
            or metadata.get("freshness_status") != "FRESH"
            or metadata.get("expected_session") != expected
            or metadata.get("benchmark_date") != expected
            or metadata.get("has_analysis_errors") is not False
            or not dates
            or set(dates) != set(current_universe)
            or any(str(value) != expected for value in dates.values())):
        return {
            **empty,
            "status": "STALE_OR_PARTIAL_DATA",
            "latest_data_date": latest_date,
            "message": f"Latest scan did not prove matching fresh data for every {universe_config['label']} stock and benchmark.",
        }

    results_name = metadata.get("results_file")
    if not isinstance(results_name, str) or Path(results_name).name != results_name:
        return {**empty, "status": "INVALID_SCAN_METADATA", "message": "Latest scan results path is invalid."}
    results_path = output_dir / results_name
    if not results_path.is_file():
        return {**empty, "status": "MISSING_SCAN_RESULTS", "message": "Latest validated scan result file is missing."}
    try:
        with results_path.open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
    except (OSError, csv.Error):
        return {**empty, "status": "INVALID_SCAN_RESULTS", "message": "Latest scan result file cannot be read."}
    if not rows or any(row.get("analysis_date") != expected for row in rows):
        return {
            **empty,
            "status": "STALE_OR_PARTIAL_DATA",
            "latest_data_date": latest_date,
            "message": "The scan result rows do not all match the expected NSE session.",
        }
    if (len(rows) != len(current_universe)
            or {row.get("symbol") for row in rows} != set(current_universe)):
        return {
            **empty,
            "status": "STALE_OR_PARTIAL_DATA",
            "latest_data_date": latest_date,
            "message": f"The latest scan rows do not match the verified {universe_config['label']} snapshot.",
        }
    qualified = [
        row for row in rows
        if row.get("candidate_status") == "BREAKOUT_CONFIRMED"
        and str(row.get("eligible_for_paper", "")).strip().lower() in {"true", "1", "yes"}
    ]
    qualified.sort(key=lambda row: (int(row.get("rank") or 999), row.get("symbol", "")))
    return {
        "status": "FRESH",
        "expected_session": expected,
        "latest_data_date": latest_date,
        "message": "All recorded stock and benchmark dates match the expected NSE session.",
        "scan_created_at": metadata.get("created_at"),
        "universe_id": universe_id,
        "universe_label": universe_config["label"],
        "universe_count": current_manifest.get("constituent_count"),
        "candidates": qualified[:10],
    }

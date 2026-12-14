
import csv
import json
from datetime import datetime
from pathlib import Path
import time

from technical_engine import run_technical_analysis
from relative_strength import INDEX_SYMBOL
from kite_scanner_data import fetch_kite_close_series
from nse_calendar import (
    get_latest_expected_nse_session,
    get_latest_data_date,
)
from market_regime import analyze_market_regime
from strategy_features import score_setup_quality
from sector_classifications import SectorClassificationService
from nifty100_universe import SNAPSHOT_FILE
from swing_universe import (
    get_active_swing_universe_id, get_swing_universe_manifest, load_swing_universe,
)
from trade_economics import calculate_trade_plan
from adaptive_risk import load_config as load_paper_risk_config


# ==========================================
# CONFIGURATION
# ==========================================

DEFAULT_PERIOD = "2y"

PROJECT_DIR = Path(__file__).resolve().parent

UNIVERSE_FILE = SNAPSHOT_FILE

OUTPUT_DIR = PROJECT_DIR / "data" / "screening_results"

# First test: scan only 10 stocks.
# Later increase to 50 and then None for all stocks.
SCAN_LIMIT = None


# ==========================================
# LOAD STOCK UNIVERSE
# ==========================================

def load_universe(csv_file=None):

    # The default scanner universe follows the persisted Settings selection.
    if csv_file is None:
        return load_swing_universe()

    csv_file = Path(csv_file)
    if not csv_file.exists():
        raise FileNotFoundError(
            f"Universe file not found: {csv_file}"
        )

    symbols = []
    seen = set()

    with open(
        csv_file,
        mode="r",
        newline="",
        encoding="utf-8-sig"
    ) as file:

        reader = csv.DictReader(file)

        if not reader.fieldnames:
            raise ValueError("Universe CSV has no header")

        symbol_column = next(
            (
                column
                for column in reader.fieldnames
                if column.strip().lower() == "symbol"
            ),
            None
        )

        if symbol_column is None:
            raise ValueError(
                "CSV must contain a 'symbol' column"
            )

        for row in reader:

            symbol = (row.get(symbol_column) or "").strip().upper()

            if not symbol:
                continue

            qualified = str(
                row.get("qualified", "true")
            ).strip().lower()

            if qualified not in ("true", "1", "yes"):
                continue

            if symbol not in seen:
                symbols.append(symbol)
                seen.add(symbol)

    if not symbols:
        raise ValueError(
            "No qualified stock symbols found in universe CSV"
        )

    return symbols


# ==========================================
# REJECTION REASONS
# ==========================================

def explain_decision(result):

    summary = result.get("screening_summary", {})
    breakout = result.get("breakout_analysis", {})

    if summary.get("candidate_status") == "INSUFFICIENT_HISTORY":
        info = result.get("data_info", {})
        available = info.get("aligned_sessions", 0)
        return [f"Only {available} aligned sessions; 253 are required by the current rules"]

    reasons = []

    if not summary.get("trend_template_pass", False):
        reasons.append(
            "Trend template conditions not satisfied"
        )

    if not summary.get("relative_strength_pass", False):
        reasons.append(
            "Relative strength conditions not satisfied"
        )

    if not summary.get("vcp_sequence_pass", False):
        reasons.append(
            "VCP contraction sequence not satisfied"
        )

    if not summary.get("breakout_confirmed", False):

        breakout_status = breakout.get(
            "status", "UNKNOWN"
        )

        breakout_reasons = {
            "BELOW_PIVOT":
                "Price is below the breakout pivot",

            "ABOVE_PIVOT_NOT_FRESH":
                "Price is above pivot but no fresh breakout",

            "UNCONFIRMED_LOW_VOLUME":
                "Breakout volume confirmation failed",

            "UNCONFIRMED_WEAK_CLOSE":
                "Breakout candle closing strength is insufficient",

            "OVEREXTENDED":
                "Price is too extended above the pivot",

            "UNKNOWN":
                "Breakout confirmation unavailable",
        }

        reasons.append(
            breakout_reasons.get(
                breakout_status,
                f"Breakout not confirmed: {breakout_status}"
            )
        )

    if not reasons:
        reasons.append(
            "No rejection reason identified by current screening rules"
        )

    return reasons


# ==========================================
# RESULT EXTRACTION
# ==========================================

def extract_screening_row(result, risk_config=None):

    trend = result.get("trend_analysis", {})
    relative_strength = result.get(
        "relative_strength_analysis", {}
    )
    breakout = result.get("breakout_analysis", {})
    feature_snapshot = result.get("research_features", {})
    summary = result.get("screening_summary", {})
    levels = result.get("entry_exit_analysis", {})
    entry = levels.get("entry_price")
    stop = levels.get("stop_loss")
    target = levels.get("target_reference_2r")
    candidate_status = summary.get("candidate_status")
    risk_config = risk_config or load_paper_risk_config()
    plan = calculate_trade_plan(
        entry, stop, target, result.get("analysis_date"), candidate_status,
        risk_budget=risk_config.starting_capital * risk_config.max_risk_per_trade_pct / 100,
        position_value_limit=risk_config.max_position_value,
        minimum_net_reward_risk=risk_config.minimum_net_reward_risk,
        slippage_bps_per_side=risk_config.slippage_bps_per_side,
    )
    trend_count = trend.get("conditions_passed") or 0
    confidence = round((float(trend_count) / 9 * 50) + (20 if summary.get("relative_strength_pass") else 0) + (15 if summary.get("vcp_sequence_pass") else 0) + (15 if summary.get("breakout_confirmed") else 0), 1)

    rejection_reasons = explain_decision(result)

    return {
        "analysis_date": result.get("analysis_date"),
        "symbol": result.get("symbol"),
        "latest_price": result.get("latest_price"),
        "entry_reference": entry,
        "entry_range_low": plan["entry_range_low"],
        "entry_range_high": plan["entry_range_high"],
        "entry_trigger_status": plan["entry_trigger_status"],
        "stop_loss": stop,
        "target_price": target,
        "pivot_price": (breakout.get("pivot") or {}).get("pivot_price"),
        "breakout_level": breakout.get("breakout_level"),
        "risk_budget": plan["risk_budget"],
        "risk_per_share_after_costs": plan["risk_per_share_after_costs"],
        "expected_net_reward_risk": plan["expected_net_reward_risk"],
        "minimum_net_reward_risk": plan["minimum_net_reward_risk"],
        "minimum_net_reward_risk_pass": plan["minimum_net_reward_risk_pass"],
        "planned_quantity": plan["planned_quantity"],
        "capital_allocation": plan["capital_allocation"],
        "estimated_entry_fill": plan["estimated_entry_fill"],
        "estimated_stop_fill": plan["estimated_stop_fill"],
        "estimated_target_fill": plan["estimated_target_fill"],
        "cost_assumption": plan["cost_assumption"],
        "entry_logic": plan["entry_logic"],
        "stop_logic": plan["stop_logic"],
        "target_logic": plan["target_logic"],
        "invalidation_conditions": plan["invalidation_conditions"],
        "confidence_pct": confidence,
        "eligible_for_paper": plan["eligible_for_paper"],
        "qualification_reason": plan["qualification_reason"],
        "pattern": "VCP breakout" if summary.get("vcp_sequence_pass") else "Trend breakout",
        "market_data_source": result.get("data_info", {}).get("latest_bar_source"),

        "candidate_status": candidate_status,

        "trend_conditions_passed":
            trend.get("conditions_passed"),

        "trend_template_pass":
            summary.get("trend_template_pass"),

        "relative_strength":
            relative_strength.get(
                "weighted_relative_performance"
            ),

        "relative_strength_pass":
            summary.get("relative_strength_pass"),

        "vcp_sequence_pass":
            summary.get("vcp_sequence_pass"),

        "breakout_status":
            breakout.get("status"),

        "breakout_confirmed":
            summary.get("breakout_confirmed"),

        "research_features": feature_snapshot,

        "rejection_reasons":
            " | ".join(rejection_reasons),

        "error": "",
        "rank": "",
    }


# ==========================================
# RANKING
# ==========================================

def rank_results(results, sector_classifications=None, sector_manifest=None, max_candidates=10):

    status_priority = {
        "BREAKOUT_CONFIRMED": 0,
        "SETUP_WATCH": 1,
        "NOT_QUALIFIED": 2,
        "INSUFFICIENT_HISTORY": 3,
        "ERROR": 4,
    }

    def numeric_value(value, default=-999999):

        try:
            number = float(value)

            if number != number:
                return default

            return number

        except (TypeError, ValueError):
            return default

    rs_rows = []
    for row in results:
        try:
            value = float(row.get("relative_strength"))
            if value == value and abs(value) != float("inf"):
                rs_rows.append((row, value))
        except (TypeError, ValueError):
            continue
    for row, value in rs_rows:
        below = sum(other < value for _candidate, other in rs_rows)
        equal = sum(other == value for _candidate, other in rs_rows)
        row["relative_strength_percentile"] = round(100 * (below + 0.5 * equal) / len(rs_rows), 2)
        row["relative_strength_rank_universe_count"] = len(rs_rows)

    for row in results:
        features = row.get("research_features") or {}
        classification = (sector_classifications or {}).get(str(row.get("symbol", "")).upper())
        if classification:
            features["sector_classification"] = classification.get("sector")
            features["industry"] = classification.get("industry")
            features["correlation_group"] = classification.get("correlation_group")
            features["correlation_method"] = classification.get("correlation_method")
            features["classification_as_of"] = (sector_manifest or {}).get("as_of_date")
            features["classification_manifest_sha256"] = (sector_manifest or {}).get("normalized_sha256")
            row["sector_classification"] = classification.get("sector")
            row["industry"] = classification.get("industry")
            row["correlation_group"] = classification.get("correlation_group")
            row["correlation_method"] = classification.get("correlation_method")
            row["classification_as_of"] = (sector_manifest or {}).get("as_of_date")
            row["classification_manifest_sha256"] = (sector_manifest or {}).get("normalized_sha256")
        else:
            features["sector_classification"] = None
            features["sector_unavailable_reason"] = "No current NSE Indices classification snapshot covers this symbol"
            features["correlation_group"] = None
            features["correlation_unavailable_reason"] = "No empirical correlation group is available"
            row["sector_classification"] = None
            row["industry"] = None
            row["correlation_group"] = None
            row["correlation_method"] = None
            row["classification_as_of"] = None
            row["classification_manifest_sha256"] = None
        quality = score_setup_quality(
            features.get("trend", {}), features.get("vcp", {}),
            row.get("relative_strength_percentile"), features.get("breakout_features", {}),
        )
        row["setup_quality_score"] = quality["score"]
        row["setup_quality_status"] = quality["status"]
        row["setup_quality_components"] = quality["components"]
        row["setup_quality_missing_measurements"] = quality["missing_measurements"]
        row["feature_snapshot_json"] = json.dumps({
            "schema_version": 1,
            "strategy_version": "baseline_v1",
            "research_feature_version": "setup_quality_v1",
            "as_of": row.get("analysis_date"),
            "market_regime": row.get("market_regime"),
            "relative_strength_percentile": row.get("relative_strength_percentile"),
            "relative_strength_rank_universe_count": row.get("relative_strength_rank_universe_count"),
            "research_features": features,
            "quality_score": quality,
        }, sort_keys=True, separators=(",", ":"), default=str)

    results.sort(
        key=lambda row: (
            status_priority.get(
                row.get("candidate_status"), 4
            ),
            -numeric_value(row.get("setup_quality_score"), 0),
            -numeric_value(
                row.get("relative_strength")
            ),
            -numeric_value(
                row.get("trend_conditions_passed"), 0
            ),
            str(row.get("symbol") or ""),
        )
    )

    rank = 0

    for row in results:

        is_qualified = (
            row.get("candidate_status") == "BREAKOUT_CONFIRMED"
            and numeric_value(row.get("planned_quantity"), 0) > 0
            and row.get("minimum_net_reward_risk_pass") is True
        )
        if is_qualified and rank < max_candidates:
            rank += 1
            row["rank"] = rank
        else:
            row["rank"] = ""
        row["eligible_for_paper"] = bool(is_qualified and row.get("rank"))

    return results


# ==========================================
# CSV EXPORT
# ==========================================

def save_results(results):

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    fieldnames = [
        "rank",
        "analysis_date",
        "symbol",
        "latest_price",
        "entry_reference",
        "entry_range_low",
        "entry_range_high",
        "entry_trigger_status",
        "stop_loss",
        "target_price",
        "pivot_price",
        "breakout_level",
        "risk_budget",
        "risk_per_share_after_costs",
        "expected_net_reward_risk",
        "minimum_net_reward_risk",
        "minimum_net_reward_risk_pass",
        "planned_quantity",
        "capital_allocation",
        "estimated_entry_fill",
        "estimated_stop_fill",
        "estimated_target_fill",
        "cost_assumption",
        "entry_logic",
        "stop_logic",
        "target_logic",
        "invalidation_conditions",
        "confidence_pct",
        "eligible_for_paper",
        "qualification_reason",
        "pattern",
        "market_data_source",
        "candidate_status",
        "trend_conditions_passed",
        "trend_template_pass",
        "relative_strength",
        "relative_strength_pass",
        "vcp_sequence_pass",
        "breakout_status",
        "breakout_confirmed",
        "market_regime",
        "market_regime_as_of",
        "market_regime_source",
        "market_breadth_available",
        "research_features",
        "relative_strength_percentile",
        "relative_strength_rank_universe_count",
        "setup_quality_score",
        "setup_quality_status",
        "setup_quality_components",
        "setup_quality_missing_measurements",
        "sector_classification",
        "industry",
        "correlation_group",
        "correlation_method",
        "classification_as_of",
        "classification_manifest_sha256",
        "feature_snapshot_json",
        "rejection_reasons",
        "error",
    ]

    # Complete screening results.
    all_file = OUTPUT_DIR / (
        f"screening_results_{timestamp}.csv"
    )

    with open(
        all_file,
        mode="w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames
        )

        writer.writeheader()
        export_rows = [
            {
                **row,
                # Preserve the structured features as valid JSON in the CSV.
                "research_features": json.dumps(
                    row.get("research_features") or {},
                    sort_keys=True,
                    separators=(",", ":"),
                    default=str,
                ),
            }
            for row in results
        ]
        writer.writerows(export_rows)

    # Only confirmed breakout candidates.
    candidates = [
        row for row in results
        if row.get("eligible_for_paper")
    ]

    candidate_file = OUTPUT_DIR / (
        f"breakout_candidates_{timestamp}.csv"
    )

    with open(
        candidate_file,
        mode="w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames
        )

        writer.writeheader()
        writer.writerows(
            row for row in export_rows if row.get("eligible_for_paper")
        )

    return all_file, candidate_file


def save_scan_metadata(all_file, candidate_file, expected_date,
                       benchmark_date, results, universe_manifest=None, universe_id=None):
    """Persist the freshness evidence the dashboard needs before showing a scan."""
    expected_text = str(expected_date)
    stock_dates = {
        row.get("symbol"): (
            None if row.get("candidate_status") == "ERROR"
            else row.get("analysis_date")
        )
        for row in results
    }
    stock_sources = {
        row.get("symbol"): (
            None if row.get("candidate_status") == "ERROR"
            else row.get("market_data_source")
        )
        for row in results
    }
    has_errors = any(row.get("candidate_status") == "ERROR" for row in results)
    insufficient_history = [
        row.get("symbol") for row in results
        if row.get("candidate_status") == "INSUFFICIENT_HISTORY"
    ]
    all_stock_dates_match = bool(stock_dates) and all(
        value == expected_text for value in stock_dates.values()
    )
    fresh = str(benchmark_date) == expected_text and all_stock_dates_match and not has_errors
    timestamp = all_file.stem.removeprefix("screening_results_")
    metadata_file = OUTPUT_DIR / f"scan_metadata_{timestamp}.json"
    metadata = {
        "schema_version": 4,
        "created_at": datetime.now().astimezone().isoformat(),
        "freshness_status": "FRESH" if fresh else "PARTIAL_OR_STALE",
        "expected_session": expected_text,
        "benchmark_date": str(benchmark_date),
        "stock_dates": stock_dates,
        "stock_data_sources": stock_sources,
        "insufficient_history_symbols": insufficient_history,
        "has_analysis_errors": has_errors,
        "results_file": all_file.name,
        "candidates_file": candidate_file.name,
        "strategy_version": "baseline_v1",
        "feature_snapshot_version": "setup_quality_v1",
        "market_regime": next((row.get("market_regime") for row in results if row.get("market_regime")), None),
        "market_regime_as_of": next((row.get("market_regime_as_of") for row in results if row.get("market_regime_as_of")), None),
        "market_breadth_available": False,
        "rs_rank_universe_count": max((int(row.get("relative_strength_rank_universe_count") or 0) for row in results), default=0),
        "sector_classification_as_of_retrieval": next((row.get("classification_as_of") for row in results if row.get("classification_as_of")), None),
        "sector_classification_manifest_sha256": next((row.get("classification_manifest_sha256") for row in results if row.get("classification_manifest_sha256")), None),
        "sector_classification_scope": "current snapshot only; not used for historical replay",
        "correlation_method": "NSE Indices industry proxy only; empirical correlation unavailable",
        "universe_id": universe_id if universe_manifest else "CUSTOM_OR_UNVERIFIED",
        "universe_count": universe_manifest.get("constituent_count") if universe_manifest else None,
        "universe_snapshot_sha256": universe_manifest.get("normalized_sha256") if universe_manifest else None,
    }
    temporary_file = metadata_file.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    temporary_file.replace(metadata_file)
    return metadata_file


# ==========================================
# STOCK SCREENER
# ==========================================

def run_stock_screener(
    symbols=None,
    period=DEFAULT_PERIOD,
    limit=SCAN_LIMIT,
    universe_id=None,
):

    universe_manifest = None
    risk_config = load_paper_risk_config()
    if symbols is None:
        universe_id = universe_id or get_active_swing_universe_id()
        symbols = load_swing_universe(universe_id)
        universe_manifest = get_swing_universe_manifest(universe_id)

    # Remove duplicates while preserving order.
    symbols = list(dict.fromkeys(
        symbol.strip().upper()
        for symbol in symbols
        if symbol and symbol.strip()
    ))

    if limit is not None:
        symbols = symbols[:limit]

    if not symbols:
        raise ValueError("No stocks available for screening")

    print("\n======================================")
    print("NSE FULL UNIVERSE TECHNICAL SCREENER")
    print("======================================")

    print(f"Stocks to scan: {len(symbols)}")
    print(f"Historical period: {period}")
    print(f"Universe: {universe_manifest.get('index') if universe_manifest else 'custom/unverified'}")

    # Fetch benchmark once.
    print("\nFetching Nifty 50 benchmark data...")

    benchmark_df = fetch_kite_close_series(INDEX_SYMBOL, period=period)

    if benchmark_df is None or benchmark_df.empty:
        raise ValueError(
            "Unable to fetch Nifty 50 benchmark data"
        )
    # ==========================================
    # MARKET DATA FRESHNESS GATE
    # ==========================================

    expected_date = get_latest_expected_nse_session()

    benchmark_date = get_latest_data_date(
        benchmark_df,
        "Nifty 50 benchmark"
    )

    print("\n========== DATA FRESHNESS CHECK ==========")

    print("Expected NSE session:", expected_date)
    print("Nifty latest candle:", benchmark_date)

    if benchmark_date != expected_date:
        raise RuntimeError(
            "STALE_DATA: Nifty 50 benchmark is outdated. "
            f"Expected={expected_date}, "
            f"Received={benchmark_date}. "
            "Screening stopped."
        )

    print("Benchmark freshness: PASSED")
    print(
        f"Nifty benchmark loaded: {len(benchmark_df)} candles"
    )
    regime = analyze_market_regime(benchmark_df, [], {}, as_of=expected_date)
    sector_classifications, sector_manifest = SectorClassificationService().load_latest()

    results = []

    # Analyse each stock.
    for index, symbol in enumerate(symbols, start=1):

        print("\n--------------------------------------")
        print(f"[{index}/{len(symbols)}] Analysing {symbol}")
        print("--------------------------------------")

        try:

            technical_result = run_technical_analysis(
                symbol=symbol,
                period=period,
                benchmark_df=benchmark_df
            )

            row = extract_screening_row(
                technical_result, risk_config=risk_config
            )
            row["market_regime"] = regime["classification"]
            row["market_regime_as_of"] = regime["as_of"]
            row["market_regime_source"] = regime["benchmark"]
            row["market_breadth_available"] = False

            results.append(row)

            print(
                f"\n{symbol}: {row['candidate_status']}"
            )

            if row["rejection_reasons"]:
                print("Reasons:")

                for reason in row["rejection_reasons"].split(" | "):
                    print(f"  - {reason}")

        except Exception as error:

            print(
                f"ERROR analysing {symbol}: {error}"
            )

            results.append({
                "analysis_date": None,

                "symbol": symbol,
                "latest_price": None,
                "candidate_status": "ERROR",
                "trend_conditions_passed": None,
                "trend_template_pass": None,
                "relative_strength": None,
                "relative_strength_pass": None,
                "vcp_sequence_pass": None,
                "breakout_status": "ERROR",
                "breakout_confirmed": False,
                "market_regime": regime["classification"],
                "market_regime_as_of": regime["as_of"],
                "market_regime_source": regime["benchmark"],
                "market_breadth_available": False,
                "research_features": {},
                "rejection_reasons":
                    f"Analysis error: {error}",
                "error": str(error),
                "rank": "",
            })

    # Rank results.
    results = rank_results(results, sector_classifications, sector_manifest)

    # Save output files.
    all_file, candidate_file = save_results(results)
    metadata_file = save_scan_metadata(
        all_file, candidate_file, expected_date, benchmark_date, results,
        universe_manifest=universe_manifest,
        universe_id=universe_id,
    )

    # Advance the local simulated trade book only on a fully fresh scan.
    if json.loads(metadata_file.read_text(encoding="utf-8")).get("freshness_status") == "FRESH":
        try:
            from forward_paper import process_fresh_scan
            paper_result = process_fresh_scan(all_file, expected_date, metadata_file)
            print("Forward paper book:", paper_result)
        except Exception as error:
            print("Forward paper book did not advance:", error)

    # Final summary.
    print("\n======================================")
    print("SCREENER SUMMARY")
    print("======================================")

    for row in results:

        print(
            f"{str(row['rank']):<5}"
            f"{row['symbol']:<15}"
            f"{str(row['candidate_status']):<22}"
            f"RS: {row['relative_strength']}"
        )

    qualified_count = sum(
        1 for row in results
        if row.get("candidate_status") == "BREAKOUT_CONFIRMED"
    )

    watch_count = sum(
        1 for row in results
        if row.get("candidate_status") == "SETUP_WATCH"
    )

    rejected_count = sum(
        1 for row in results
        if row.get("candidate_status") == "NOT_QUALIFIED"
    )

    error_count = sum(
        1 for row in results
        if row.get("candidate_status") == "ERROR"
    )

    print("\nTotal stocks scanned:", len(results))
    print("Confirmed breakouts:", qualified_count)
    print("Setup watch:", watch_count)
    print("Not qualified:", rejected_count)
    print("Analysis errors:", error_count)

    print("\nComplete results:", all_file)
    print("Breakout candidates:", candidate_file)
    print("Freshness metadata:", metadata_file)

    return results


# ==========================================
# MAIN
# ==========================================

if __name__ == "__main__":

    run_stock_screener()

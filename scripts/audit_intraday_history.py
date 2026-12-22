#!/usr/bin/env python3
"""Audit local tick-observed intraday archives without treating them as history."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from intraday_engine import STRATEGIES, audit_local_intraday_observations  # noqa: E402


def build_report(data_dir=None):
    coverage = audit_local_intraday_observations(
        data_dir or ROOT / "data" / "kite_market_data" / "ticks")
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "INSUFFICIENT_DATA",
        "universe": "NIFTY100_EQ",
        "accepted_strategies": [],
        "coverage": coverage,
        "strategies": [{"strategy_id": strategy_id, "strategy_name": name,
                         "status": "INSUFFICIENT_DATA", "total_trades": None,
                         "out_of_sample_metrics": None,
                         "reason": "No complete sourced historical intraday candle bundle with point-in-time constituents, adjustment, and regime coverage."}
                        for strategy_id, name in STRATEGIES.items()],
        "live_orders_enabled": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path,
                        default=ROOT / "data" / "kite_market_data" / "ticks")
    parser.add_argument("--output", type=Path,
                        help="Optional path for a JSON copy of the report")
    args = parser.parse_args()
    report = build_report(args.data_dir)
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()

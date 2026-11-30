#!/usr/bin/env python3
"""Fetch official Nifty 50 price and TRI series into a new archive directory."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from historical_benchmark import HistoricalBenchmarkService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, help="Inclusive YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Inclusive YYYY-MM-DD")
    parser.add_argument("--output", type=Path, required=True, help="New output directory; existing paths are never overwritten")
    args = parser.parse_args()
    try:
        output, manifest = HistoricalBenchmarkService().archive(args.start, args.end, args.output)
    except Exception as error:
        parser.exit(1, f"Historical benchmark refresh failed: {error}\n")
    print(f"Archived {manifest['session_count']} aligned price/TRI sessions: {manifest['observed_start']} to {manifest['observed_end']}")
    print(f"Output: {output}")
    if manifest["session_calendar_verified"]:
        print("NSE session-calendar coverage verified for the archived date range.")
    else:
        print("NSE session-calendar coverage is unverified; review before replay use.")


if __name__ == "__main__":
    main()

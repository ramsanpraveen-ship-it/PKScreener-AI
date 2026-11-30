#!/usr/bin/env python3
"""Import sourced ex-date cash distributions into the local paper journal."""
import argparse
from pathlib import Path

from dividend_cash_actions import import_dividend_actions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="CSV with symbol, ex_date, dividend_per_share, source, source_url")
    parser.add_argument("--database", type=Path, default=Path(__file__).resolve().parents[1] / "data" / "forward_paper.sqlite3")
    args = parser.parse_args()
    result = import_dividend_actions(args.csv, args.database)
    print(f"Imported {result['inserted']} of {result['read']} actions; {result['duplicates']} already existed.")
    print("Coverage status: UNVERIFIED. An event file alone does not prove that every dividend is present.")


if __name__ == "__main__":
    main()

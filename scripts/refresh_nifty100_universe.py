#!/usr/bin/env python3
"""Retrieve and verify the latest official NSE Indices Nifty 100 list."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nifty100_universe import refresh_nifty100_snapshot


if __name__ == "__main__":
    symbols = refresh_nifty100_snapshot()
    print(f"Archived {len(symbols)} official Nifty 100 EQ constituents.")

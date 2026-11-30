#!/usr/bin/env python3
"""Fetch and archive the current NSE Indices Nifty 500 industry file."""
import json

from sector_classifications import SectorClassificationService


if __name__ == "__main__":
    path, manifest_path = SectorClassificationService().refresh()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(json.dumps({
        "snapshot": path.name,
        "manifest": manifest_path.name,
        "as_of_date": manifest["as_of_date"],
        "eq_symbols": manifest["nse_eq_symbol_count"],
        "historical_backtest_eligible": manifest["historical_backtest_eligible"],
    }, indent=2))

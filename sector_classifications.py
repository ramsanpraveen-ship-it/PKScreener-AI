"""Current-only NSE Indices sector/industry archive with explicit provenance."""
from __future__ import annotations

from datetime import datetime, timezone
from datetime import date
import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Callable

import requests


SOURCE_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"
DEFAULT_ROOT = Path(__file__).resolve().parent / "data" / "market_reference" / "nifty500_classifications"
REQUIRED_COLUMNS = {"Company Name", "Industry", "Symbol", "Series", "ISIN Code"}
MAX_AGE_DAYS = 45


class SectorClassificationError(RuntimeError):
    pass


class SectorClassificationService:
    def __init__(self, root: str | Path = DEFAULT_ROOT, request_get: Callable = requests.get):
        self.root = Path(root)
        self.request_get = request_get

    def refresh(self) -> tuple[Path, Path]:
        try:
            response = self.request_get(
                SOURCE_URL,
                headers={"User-Agent": "PKScreener-AI local research tool", "Accept": "text/csv,*/*"},
                timeout=(4, 20),
            )
            response.raise_for_status()
        except requests.RequestException as error:
            raise SectorClassificationError("Could not fetch NSE Indices current Nifty 500 classifications") from error
        raw = response.content
        try:
            frame = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            headers = set(frame[0]) if frame else set()
        except (UnicodeDecodeError, csv.Error) as error:
            raise SectorClassificationError("NSE Indices returned an unreadable classification file") from error
        if not REQUIRED_COLUMNS.issubset(headers):
            raise SectorClassificationError("NSE Indices classification file is missing required columns")
        rows = {}
        for row in frame:
            symbol = str(row.get("Symbol", "")).strip().upper()
            industry = str(row.get("Industry", "")).strip()
            series = str(row.get("Series", "")).strip().upper()
            isin = str(row.get("ISIN Code", "")).strip().upper()
            if series != "EQ":
                continue
            if not symbol or not industry or not isin:
                raise SectorClassificationError("An NSE EQ row lacks its symbol, industry, or ISIN")
            normalized = {
                "exchange": "NSE", "symbol": symbol, "isin": isin,
                "company_name": str(row.get("Company Name", "")).strip(),
                "sector": industry, "industry": industry,
                # Conservative proxy only; it is not a measured return correlation.
                "correlation_group": f"INDUSTRY:{industry.upper()}",
                "correlation_method": "nse_indices_industry_proxy_not_empirical_correlation",
                "classification_scope": "current_snapshot_only",
            }
            if symbol in rows and rows[symbol] != normalized:
                raise SectorClassificationError(f"NSE Indices file has conflicting duplicate rows for {symbol}")
            rows[symbol] = normalized
        if not rows:
            raise SectorClassificationError("NSE Indices file contains no NSE EQ classifications")
        retrieved = datetime.now(timezone.utc)
        stamp = retrieved.strftime("%Y%m%dT%H%M%SZ")
        self.root.mkdir(parents=True, exist_ok=True)
        raw_path = self.root / f"nifty500_classifications_raw_{stamp}.csv"
        normalized_path = self.root / f"nifty500_classifications_{stamp}.csv"
        manifest_path = self.root / f"nifty500_classifications_{stamp}.json"
        raw_path.write_bytes(raw)
        columns = ["exchange", "symbol", "isin", "company_name", "sector", "industry",
                   "correlation_group", "correlation_method", "classification_scope"]
        with normalized_path.open("w", newline="", encoding="utf-8") as target:
            writer = csv.DictWriter(target, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows[symbol] for symbol in sorted(rows))
        manifest = {
            "schema_version": 1,
            "source": "NSE Indices Nifty 500 constituent file",
            "source_url": SOURCE_URL,
            "retrieved_at_utc": retrieved.isoformat(),
            "as_of_date": retrieved.date().isoformat(),
            "membership_scope": "current constituents only; not point-in-time history",
            "classification_scope": "current classifications only",
            "correlation_scope": "industry proxy; empirical correlation not measured",
            "nse_eq_symbol_count": len(rows),
            "raw_file": raw_path.name,
            "normalized_file": normalized_path.name,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "normalized_sha256": hashlib.sha256(normalized_path.read_bytes()).hexdigest(),
            "historical_backtest_eligible": False,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return normalized_path, manifest_path

    def load_latest(self) -> tuple[dict[str, dict], dict | None]:
        manifests = sorted(self.root.glob("nifty500_classifications_*.json")) if self.root.is_dir() else []
        if not manifests:
            return {}, None
        manifest_path = manifests[-1]
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            normalized_path = self.root / manifest["normalized_file"]
            raw_path = self.root / manifest["raw_file"]
            if hashlib.sha256(normalized_path.read_bytes()).hexdigest() != manifest["normalized_sha256"]:
                raise SectorClassificationError("Archived classification hash does not match its manifest")
            if hashlib.sha256(raw_path.read_bytes()).hexdigest() != manifest["raw_sha256"]:
                raise SectorClassificationError("Archived source file hash does not match its manifest")
            with normalized_path.open(newline="", encoding="utf-8") as source:
                rows = list(csv.DictReader(source))
            records = {row["symbol"]: row for row in rows}
            if len(records) != len(rows):
                raise SectorClassificationError("Archived classification has duplicate symbols")
            if manifest.get("historical_backtest_eligible") is not False:
                raise SectorClassificationError("Current sector snapshot cannot be used as historical backtest data")
            age = (date.today() - date.fromisoformat(manifest["as_of_date"])).days
            if age < 0:
                raise SectorClassificationError("Classification archive date is in the future")
            if age > MAX_AGE_DAYS:
                return {}, {**manifest, "status": "STALE", "age_days": age}
            manifest = {**manifest, "status": "AVAILABLE", "age_days": age}
            return records, manifest
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise SectorClassificationError("Archived classification snapshot is incomplete") from error

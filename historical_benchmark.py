"""Download and archive aligned official Nifty 50 price and TRI benchmark series."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

import pandas as pd
import requests


NIFTY_REPORTS_URL = "https://www.niftyindices.com/reports/historical-data"
INDEX_ORIGIN = "https://www.niftyindices.com"
PRICE_ENDPOINT = "/BackPage/getHistoricaldatatabletoString"
TRI_ENDPOINT = "/BackPage/getTotalReturnIndexString"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126 Safari/537.36",
    "Accept": "text/csv,application/json,*/*",
}


class HistoricalBenchmarkError(ValueError):
    pass


def _parse_response(payload, kind):
    if isinstance(payload, dict) and "d" in payload:
        payload = json.loads(payload["d"]) if isinstance(payload["d"], str) else payload["d"]
    if not isinstance(payload, list) or not payload:
        raise HistoricalBenchmarkError(f"Official Nifty 50 {kind} response was empty or malformed")
    frame = pd.DataFrame(payload)
    if kind == "price":
        date_column, value_column, date_format, name = "HistoricalDate", "CLOSE", "%d %b %Y", "Close"
    else:
        date_column, value_column, date_format, name = "Date", "TotalReturnsIndex", "%d %b %Y", "Total Return Index"
    if date_column not in frame or value_column not in frame:
        raise HistoricalBenchmarkError(f"Official Nifty 50 {kind} response lacks {date_column}/{value_column}")
    dates = pd.to_datetime(frame[date_column], format=date_format, errors="coerce")
    values = pd.to_numeric(frame[value_column], errors="coerce")
    result = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(dates).normalize(), name=name).sort_index()
    if result.index.isna().any() or result.index.has_duplicates:
        raise HistoricalBenchmarkError(f"Official Nifty 50 {kind} response has invalid or duplicate dates")
    if result.isna().any() or not result.map(math.isfinite).all() or (result <= 0).any():
        raise HistoricalBenchmarkError(f"Official Nifty 50 {kind} response has invalid values")
    return result


class HistoricalBenchmarkService:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.update({
            **HEADERS, "Referer": NIFTY_REPORTS_URL, "Origin": INDEX_ORIGIN,
            "Content-Type": "application/json; charset=utf-8",
        })

    def _fetch(self, endpoint, start: date, end: date, kind):
        cinfo = ("{'name':'NIFTY 50','startDate':'" + start.strftime("%m/%d/%Y")
                 + "','endDate':'" + end.strftime("%m/%d/%Y") + "','indexName':'Nifty 50'}")
        try:
            response = self.session.post(f"{INDEX_ORIGIN}{endpoint}", json={"cinfo": cinfo}, timeout=60)
        except requests.RequestException as error:
            raise HistoricalBenchmarkError(f"Could not retrieve official Nifty 50 {kind} history: {error}") from error
        response.raise_for_status()
        try:
            return _parse_response(response.json(), kind)
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            if isinstance(error, HistoricalBenchmarkError):
                raise
            raise HistoricalBenchmarkError(f"Could not parse official Nifty 50 {kind} response") from error

    def fetch(self, start_date, end_date):
        start = date.fromisoformat(str(start_date)) if not isinstance(start_date, date) else start_date
        end = date.fromisoformat(str(end_date)) if not isinstance(end_date, date) else end_date
        if start >= end:
            raise HistoricalBenchmarkError("Benchmark start_date must be before end_date")
        price = self._fetch(PRICE_ENDPOINT, start, end, "price")
        tri = self._fetch(TRI_ENDPOINT, start, end, "TRI")
        price = price.loc[(price.index.date >= start) & (price.index.date <= end)]
        tri = tri.loc[(tri.index.date >= start) & (tri.index.date <= end)]
        if price.empty or tri.empty:
            raise HistoricalBenchmarkError("Official benchmark has no sessions in the requested date range")
        if not price.index.equals(tri.index):
            only_price = price.index.difference(tri.index)
            only_tri = tri.index.difference(price.index)
            raise HistoricalBenchmarkError(
                f"Nifty 50 price/TRI sessions differ (price-only={len(only_price)}, TRI-only={len(only_tri)})"
            )
        return price, tri

    def archive(self, start_date, end_date, output_dir):
        output = Path(output_dir).resolve()
        if output.exists():
            raise FileExistsError(f"Refusing to overwrite existing benchmark archive: {output}")
        price, tri = self.fetch(start_date, end_date)
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
        try:
            price_path = staging / "nifty50_price.csv"
            tri_path = staging / "nifty50_tri.csv"
            price.to_frame().to_csv(price_path, index_label="Date")
            tri.to_frame().to_csv(tri_path, index_label="Date")
            manifest = {
                "schema_version": 1,
                "requested_start": str(start_date), "requested_end": str(end_date),
                "observed_start": price.index[0].date().isoformat(),
                "observed_end": price.index[-1].date().isoformat(),
                "session_count": int(len(price)),
                "price_source": NIFTY_REPORTS_URL, "tri_source": NIFTY_REPORTS_URL,
                "price_endpoint": PRICE_ENDPOINT, "tri_endpoint": TRI_ENDPOINT,
                "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "price_sha256": hashlib.sha256(price_path.read_bytes()).hexdigest(),
                "tri_sha256": hashlib.sha256(tri_path.read_bytes()).hexdigest(),
                "price_tri_dates_match": True,
                "session_calendar_verified": False,
                "live_orders_enabled": False,
            }
            (staging / "benchmark_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            os.replace(staging, output)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return output, manifest

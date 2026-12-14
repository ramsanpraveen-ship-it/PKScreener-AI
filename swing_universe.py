"""Verified current NSE Indices universes for the swing scanner."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from nifty100_universe import (
    PROJECT_DIR, load_nifty100_universe, get_verified_nifty100_manifest,
    refresh_nifty100_snapshot,
)

UNIVERSES = {
    "NIFTY50": {"label": "Nifty 50", "count": 50, "stem": "nifty50",
                "source_urls": ["https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
                                "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"]},
    "NIFTY100": {"label": "Nifty 100", "count": 100, "stem": "nifty100",
                 "source_url": "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv"},
    "NIFTY500": {"label": "Nifty 500", "count": 500, "stem": "nifty500",
                 "source_urls": ["https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                                 "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"],
                 "minimum_eq_count": 480, "minimum_source_rows": 495, "maximum_source_rows": 505},
}
CONFIG_FILE = PROJECT_DIR / "data" / "universe" / "active_swing_universe.json"
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&._-]{1,32}$")
LEGACY_LOCAL_CACHE = "LEGACY_LOCAL_NIFTY500_CACHE"
LEGACY_CACHE_MAX_AGE_DAYS = 30
NIFTY500_CURRENT_EXCLUSION_NOTICE = {
    "symbols": ("DUMMYHEG", "HEGRAPHITE"),
    "effective_date": "2026-12-07",
    "notice_url": "https://www.niftyindices.com/Press_Release/ind_prs03122026.pdf",
    "reason": "NSE Indices excluded HEG Graphite from Nifty 500 after its interim DUMMYHEG listing symbol was listed as HEGRAPHITE.",
}


def _paths(universe_id, project_dir=PROJECT_DIR):
    item = UNIVERSES[universe_id]
    directory = Path(project_dir) / "data" / "universe"
    return directory / f"{item['stem']}_constituents.csv", directory / f"{item['stem']}_manifest.json"


def _parse(text, universe_id):
    item = UNIVERSES[universe_id]
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = {str(name).strip().lower(): name for name in (reader.fieldnames or [])}
    if "symbol" not in columns or "series" not in columns:
        raise ValueError(f"{item['label']} constituent CSV must contain Symbol and Series columns")
    source_rows = list(reader)
    if universe_id == "NIFTY500" and not (item["minimum_source_rows"] <= len(source_rows) <= item["maximum_source_rows"]):
        raise ValueError(f"Nifty 500 source must contain 495–505 index members; received {len(source_rows)}")
    symbols = []
    seen = set()
    for line, row in enumerate(source_rows, start=2):
        if str(row.get(columns["series"]) or "").strip().upper() != "EQ":
            continue
        symbol = str(row.get(columns["symbol"]) or "").strip().upper()
        if not SYMBOL_PATTERN.fullmatch(symbol):
            raise ValueError(f"Invalid EQ symbol on CSV row {line}")
        if symbol in seen:
            raise ValueError(f"Duplicate EQ symbol in {item['label']} CSV: {symbol}")
        symbols.append(symbol)
        seen.add(symbol)
    if universe_id == "NIFTY500":
        if not (item["minimum_eq_count"] <= len(symbols) <= item["count"]):
            raise ValueError(f"Expected 480–500 Nifty 500 EQ constituents, received {len(symbols)}")
    elif len(symbols) != item["count"]:
        raise ValueError(f"Expected {item['count']} EQ constituents for {item['label']}, received {len(symbols)}")
    return sorted(symbols)


def _normalized(symbols):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("Symbol", "Series"))
    writer.writerows((symbol, "EQ") for symbol in symbols)
    return output.getvalue().encode("utf-8")


def _apply_current_official_membership_notices(universe_id, symbols):
    symbols = set(symbols)
    adjustments = []
    if universe_id == "NIFTY500":
        for symbol in NIFTY500_CURRENT_EXCLUSION_NOTICE["symbols"]:
            if symbol in symbols:
                symbols.remove(symbol)
                adjustments.append({
                    "symbol": symbol,
                    "effective_date": NIFTY500_CURRENT_EXCLUSION_NOTICE["effective_date"],
                    "notice_url": NIFTY500_CURRENT_EXCLUSION_NOTICE["notice_url"],
                })
    return sorted(symbols), adjustments


def refresh_swing_universe(universe_id):
    if universe_id == "NIFTY100":
        refresh_nifty100_snapshot()
        return load_swing_universe(universe_id)
    item = UNIVERSES.get(universe_id)
    if item is None:
        raise ValueError("Choose Nifty 50, Nifty 100, or Nifty 500")
    errors = []
    raw = None
    source_url = None
    source_response_url = None
    for candidate_url in item["source_urls"]:
        try:
            response = requests.get(candidate_url, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
                "Accept": "text/csv,text/plain,*/*", "Referer": "https://www.niftyindices.com/",
            }, timeout=(4, 20))
            response.raise_for_status()
            candidate_raw, response_url = response.content, response.url
            if urlparse(response_url).hostname not in {urlparse(url).hostname for url in item["source_urls"]}:
                raise ValueError("source redirected outside official NSE Indices domains")
            _parse(candidate_raw.decode("utf-8-sig"), universe_id)
            raw, source_url, source_response_url = candidate_raw, candidate_url, response_url
            break
        except Exception as error:
            errors.append(f"{candidate_url}: {error}")
    if raw is None:
        if universe_id == "NIFTY500":
            return _refresh_nifty500_from_legacy_cache("; ".join(errors))
        raise RuntimeError(f"Could not download verified {item['label']} constituents from official NSE sources: {'; '.join(errors)}")
    symbols = _parse(raw.decode("utf-8-sig"), universe_id)
    return _write_snapshot(universe_id, raw, source_url, source_response_url, symbols, "OFFICIAL_NSE_DOWNLOAD")


def _write_snapshot(universe_id, raw, source_url, response_url, symbols, source_type, retrieved_at=None):
    item = UNIVERSES[universe_id]
    symbols, official_adjustments = _apply_current_official_membership_notices(universe_id, symbols)
    normalized = _normalized(symbols)
    snapshot, manifest_path = _paths(universe_id)
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    archive = snapshot.with_name(f"{snapshot.stem}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_source.csv")
    archive.write_bytes(raw)
    snapshot.write_bytes(normalized)
    retrieved_at = retrieved_at or datetime.now(timezone.utc)
    manifest = {
        "schema_version": 1, "universe_id": universe_id, "index": item["label"].upper(),
        "expected_constituents": item["count"], "constituent_count": len(symbols), "series": "EQ",
        "source_url": source_url, "response_url": response_url, "source_type": source_type,
        "retrieved_at_utc": retrieved_at.isoformat(timespec="seconds"),
        "raw_archive": archive.name, "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
        "membership_scope": "current snapshot only; not point-in-time history",
        "official_membership_adjustments": official_adjustments,
    }
    temporary = manifest_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest_path)
    return symbols


def _refresh_nifty500_from_legacy_cache(download_errors):
    """Migrate the existing official-source cache when NSE endpoints are unreachable."""
    raw_path = PROJECT_DIR / "data" / "nifty500_constituents_raw.csv"
    if not raw_path.is_file():
        raise RuntimeError(f"Could not download verified Nifty 500 constituents: {download_errors}")
    modified_at = datetime.fromtimestamp(raw_path.stat().st_mtime, timezone.utc)
    age_days = (datetime.now(timezone.utc) - modified_at).total_seconds() / 86400
    if age_days > LEGACY_CACHE_MAX_AGE_DAYS:
        raise RuntimeError(f"NSE is unavailable and the cached Nifty 500 source is {age_days:.0f} days old (maximum {LEGACY_CACHE_MAX_AGE_DAYS})")
    raw = raw_path.read_bytes()
    symbols = _parse(raw.decode("utf-8-sig"), "NIFTY500")
    return _write_snapshot("NIFTY500", raw, LEGACY_LOCAL_CACHE, LEGACY_LOCAL_CACHE, symbols,
                            "LEGACY_OFFICIAL_DOWNLOADER_CACHE_SOURCE_URL_UNRECORDED", modified_at)


def get_active_swing_universe_id():
    try:
        value = json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("universe_id")
    except (OSError, ValueError, AttributeError):
        value = "NIFTY100"
    return value if value in UNIVERSES else "NIFTY100"


def set_active_swing_universe_id(universe_id):
    if universe_id not in UNIVERSES:
        raise ValueError("Choose Nifty 50, Nifty 100, or Nifty 500")
    # Verify or refresh before changing the active scanner, so a bad source
    # cannot leave the app pointed at an unusable universe.
    load_swing_universe(universe_id, refresh_missing=True)
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_FILE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"universe_id": universe_id}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(CONFIG_FILE)
    return universe_id


def load_swing_universe(universe_id=None, refresh_missing=False, project_dir=PROJECT_DIR):
    universe_id = universe_id or get_active_swing_universe_id()
    if universe_id not in UNIVERSES:
        raise ValueError("Unknown swing scanner universe")
    if universe_id == "NIFTY100":
        snapshot, manifest = _paths(universe_id, project_dir)
        try:
            return load_nifty100_universe(snapshot, manifest)
        except (OSError, ValueError, json.JSONDecodeError):
            if refresh_missing and Path(project_dir) == PROJECT_DIR:
                refresh_nifty100_snapshot(snapshot, manifest)
                return load_nifty100_universe(snapshot, manifest)
            raise
    snapshot, manifest_path = _paths(universe_id, project_dir)
    if not snapshot.exists() or not manifest_path.exists():
        if refresh_missing:
            return refresh_swing_universe(universe_id)
        raise FileNotFoundError(f"Verified {UNIVERSES[universe_id]['label']} snapshot is missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    content = snapshot.read_bytes()
    archive_name = manifest.get("raw_archive")
    archive = manifest_path.parent / archive_name if isinstance(archive_name, str) else None
    item = UNIVERSES[universe_id]
    manifest_count = manifest.get("constituent_count")
    if (manifest.get("schema_version") != 1 or manifest.get("universe_id") != universe_id
            or manifest.get("index") != item["label"].upper()
            or manifest.get("expected_constituents") != item["count"]
            or not isinstance(manifest_count, int)
            or (universe_id == "NIFTY500" and not (item["minimum_eq_count"] <= manifest_count <= item["count"]))
            or (universe_id != "NIFTY500" and manifest_count != item["count"])
            or manifest.get("source_url") not in {*item["source_urls"], LEGACY_LOCAL_CACHE}
            or manifest.get("response_url") != manifest.get("source_url")
            or (manifest.get("source_url") == LEGACY_LOCAL_CACHE
                and (manifest.get("source_type") != "LEGACY_OFFICIAL_DOWNLOADER_CACHE_SOURCE_URL_UNRECORDED"
                     or (datetime.now(timezone.utc) - datetime.fromisoformat(manifest.get("retrieved_at_utc")).astimezone(timezone.utc)).days > LEGACY_CACHE_MAX_AGE_DAYS))
            or manifest.get("normalized_sha256") != hashlib.sha256(content).hexdigest()
            or not archive_name or Path(archive_name).name != archive_name or archive is None or not archive.is_file()
            or manifest.get("raw_sha256") != hashlib.sha256(archive.read_bytes()).hexdigest()):
        raise ValueError(f"Verified {item['label']} snapshot manifest is missing, invalid, or does not match")
    symbols = _parse(content.decode("utf-8-sig"), universe_id)
    archived_symbols = _parse(archive.read_bytes().decode("utf-8-sig"), universe_id)
    archived_symbols, expected_adjustments = _apply_current_official_membership_notices(universe_id, archived_symbols)
    if manifest.get("official_membership_adjustments", []) != expected_adjustments:
        raise ValueError(f"{item['label']} manifest does not record the current official membership adjustments")
    if len(symbols) != manifest_count:
        raise ValueError(f"NSE {item['label']} snapshot count does not match its manifest")
    if archived_symbols != symbols or symbols != sorted(symbols):
        raise ValueError(f"Archived NSE source and normalized {item['label']} snapshot disagree")
    return symbols


def get_swing_universe_manifest(universe_id=None, project_dir=PROJECT_DIR):
    universe_id = universe_id or get_active_swing_universe_id()
    load_swing_universe(universe_id, project_dir=project_dir)
    if universe_id == "NIFTY100":
        if Path(project_dir) == PROJECT_DIR:
            return get_verified_nifty100_manifest()
        _, manifest = _paths(universe_id, project_dir)
    else:
        _, manifest = _paths(universe_id, project_dir)
    return json.loads(manifest.read_text(encoding="utf-8"))


def swing_universe_status():
    universe_id = get_active_swing_universe_id()
    item = UNIVERSES[universe_id]
    try:
        symbols = load_swing_universe(universe_id)
        manifest = get_swing_universe_manifest(universe_id)
        return {"universe_id": universe_id, "label": item["label"], "constituent_count": len(symbols),
                "verified": True, "retrieved_at_utc": manifest.get("retrieved_at_utc"),
                "source_type": manifest.get("source_type", "OFFICIAL_NSE_DOWNLOAD"),
                "membership_effective_date": max((event["effective_date"] for event in manifest.get("official_membership_adjustments", [])), default=None)}
    except (OSError, ValueError, json.JSONDecodeError):
        return {"universe_id": universe_id, "label": item["label"], "constituent_count": 0,
                "verified": False, "retrieved_at_utc": None, "source_type": None,
                "membership_effective_date": None}


def available_swing_universes():
    return [{"universe_id": key, "label": item["label"], "constituent_count": item["count"]}
            for key, item in UNIVERSES.items()]

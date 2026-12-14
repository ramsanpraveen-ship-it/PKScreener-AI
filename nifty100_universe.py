"""Verified current Nifty 100 constituent snapshot.

The primary scanner fails closed when the official snapshot is missing or its
manifest does not match. Historical membership remains a separate backtest
input and must not be inferred from this current list.
"""

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


PROJECT_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = PROJECT_DIR / "data" / "universe"
SNAPSHOT_FILE = SNAPSHOT_DIR / "nifty100_constituents.csv"
MANIFEST_FILE = SNAPSHOT_DIR / "nifty100_manifest.json"
SOURCE_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv"
SOURCE_PAGE_URL = "https://betanseapi.nseindia.com/static/products-services/indices-nifty100-index"
EXPECTED_CONSTITUENTS = 100
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&._-]{1,32}$")


def _parse_source(source_text):
    reader = csv.DictReader(io.StringIO(source_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("Nifty 100 constituent CSV has no header")
    columns = {str(name).strip().lower(): name for name in reader.fieldnames}
    if "symbol" not in columns or "series" not in columns:
        raise ValueError("Nifty 100 CSV must contain Symbol and Series columns")

    symbols = []
    seen = set()
    for row_number, row in enumerate(reader, start=2):
        symbol = str(row.get(columns["symbol"]) or "").strip().upper()
        series = str(row.get(columns["series"]) or "").strip().upper()
        if series != "EQ":
            continue
        if not SYMBOL_PATTERN.fullmatch(symbol):
            raise ValueError(f"Invalid EQ symbol on CSV row {row_number}")
        if symbol in seen:
            raise ValueError(f"Duplicate EQ symbol in Nifty 100 CSV: {symbol}")
        symbols.append(symbol)
        seen.add(symbol)

    if len(symbols) != EXPECTED_CONSTITUENTS:
        raise ValueError(
            f"Expected {EXPECTED_CONSTITUENTS} EQ constituents, received {len(symbols)}"
        )
    return sorted(symbols)


def _normalized_csv(symbols):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("Symbol", "Series"))
    writer.writerows((symbol, "EQ") for symbol in symbols)
    return output.getvalue().encode("utf-8")


def refresh_nifty100_snapshot(snapshot_file=SNAPSHOT_FILE, manifest_file=MANIFEST_FILE):
    """Fetch and archive NSE Indices' current list with source hashes."""
    request = Request(
        SOURCE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; PKScreener-AI/1.0)",
            "Accept": "text/csv,text/plain,*/*",
            "Referer": "https://www.nseindia.com/",
        },
    )
    with urlopen(request, timeout=30) as response:
        raw = response.read()
        response_url = response.geturl()
    if response_url != SOURCE_URL:
        raise ValueError("Nifty 100 source redirected away from the official NSE archive URL")
    source_text = raw.decode("utf-8-sig")
    symbols = _parse_source(source_text)
    normalized = _normalized_csv(symbols)
    retrieved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    snapshot_file = Path(snapshot_file)
    manifest_file = Path(manifest_file)
    archive_file = snapshot_file.with_name(
        f"{snapshot_file.stem}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_source.csv"
    )
    for path in (snapshot_file, manifest_file, archive_file):
        path.parent.mkdir(parents=True, exist_ok=True)
    archive_file.write_bytes(raw)
    snapshot_file.write_bytes(normalized)
    manifest = {
        "schema_version": 1,
        "index": "NIFTY 100",
        "expected_constituents": EXPECTED_CONSTITUENTS,
        "constituent_count": len(symbols),
        "series": "EQ",
        "source_url": SOURCE_URL,
        "response_url": response_url,
        "source_page_url": SOURCE_PAGE_URL,
        "retrieved_at_utc": retrieved_at,
        "raw_archive": archive_file.name,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
        "membership_scope": "current snapshot only; not point-in-time history",
    }
    temporary = manifest_file.with_suffix(manifest_file.suffix + ".tmp")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest_file)
    return symbols


def load_nifty100_universe(snapshot_file=SNAPSHOT_FILE, manifest_file=MANIFEST_FILE):
    """Load only a 100-EQ snapshot whose manifest verifies its normalized hash."""
    snapshot_file = Path(snapshot_file)
    manifest_file = Path(manifest_file)
    if not snapshot_file.is_file() or not manifest_file.is_file():
        raise FileNotFoundError(
            "Verified Nifty 100 snapshot is missing; refresh it from the official NSE Indices CSV"
        )
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    content = snapshot_file.read_bytes()
    archive_name = manifest.get("raw_archive")
    archive_path = manifest_file.parent / archive_name if isinstance(archive_name, str) else None
    if (manifest.get("schema_version") != 1
            or manifest.get("index") != "NIFTY 100"
            or manifest.get("expected_constituents") != EXPECTED_CONSTITUENTS
            or manifest.get("source_url") != SOURCE_URL
            or manifest.get("response_url") != SOURCE_URL
            or manifest.get("source_page_url") != SOURCE_PAGE_URL
            or manifest.get("series") != "EQ"
            or manifest.get("constituent_count") != EXPECTED_CONSTITUENTS
            or manifest.get("normalized_sha256") != hashlib.sha256(content).hexdigest()
            or not archive_name or Path(archive_name).name != archive_name
            or archive_path is None or not archive_path.is_file()
            or manifest.get("raw_sha256") != hashlib.sha256(archive_path.read_bytes()).hexdigest()):
        raise ValueError("Nifty 100 snapshot manifest is missing, invalid, or does not match")
    symbols = _parse_source(content.decode("utf-8-sig"))
    archived_symbols = _parse_source(archive_path.read_bytes().decode("utf-8-sig"))
    if archived_symbols != symbols:
        raise ValueError("Archived NSE source and normalized Nifty 100 snapshot disagree")
    if symbols != sorted(symbols):
        raise ValueError("Nifty 100 snapshot is not in canonical symbol order")
    return symbols


def get_verified_nifty100_manifest(snapshot_file=SNAPSHOT_FILE, manifest_file=MANIFEST_FILE):
    """Return provenance only after both normalized and raw hashes verify."""
    load_nifty100_universe(snapshot_file, manifest_file)
    return json.loads(Path(manifest_file).read_text(encoding="utf-8"))

"""Validate and import sourced ex-date dividend cash actions for paper accounting."""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from urllib.parse import urlparse


REQUIRED_FIELDS = {"symbol", "ex_date", "dividend_per_share", "source", "source_url"}


def validate_dividend_action(row):
    missing = REQUIRED_FIELDS - set(row)
    if missing:
        raise ValueError(f"Dividend action is missing fields: {', '.join(sorted(missing))}")
    symbol = str(row["symbol"]).strip().upper()
    if not symbol or len(symbol) > 32:
        raise ValueError("Dividend action symbol is invalid")
    try:
        ex_date = date.fromisoformat(str(row["ex_date"]).strip()).isoformat()
        amount = float(row["dividend_per_share"])
    except (TypeError, ValueError) as error:
        raise ValueError("Dividend action date or per-share amount is invalid") from error
    if amount <= 0 or amount != amount or amount == float("inf"):
        raise ValueError("Dividend per share must be a finite positive amount")
    source = str(row["source"]).strip()
    source_url = str(row["source_url"]).strip()
    parsed = urlparse(source_url)
    if not source or parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Dividend action requires a named source and HTTPS source URL")
    return {"symbol": symbol, "ex_date": ex_date, "dividend_per_share": amount,
            "source": source, "source_url": source_url}


def read_dividend_actions_csv(path):
    source_path = Path(path)
    with source_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not REQUIRED_FIELDS.issubset(reader.fieldnames):
            raise ValueError(f"Dividend CSV must include: {', '.join(sorted(REQUIRED_FIELDS))}")
        rows = [validate_dividend_action(row) for row in reader]
    if not rows:
        raise ValueError("Dividend CSV contains no actions")
    return rows


def import_dividend_actions(path, db_path):
    """Idempotently import validated positive per-share ex-date distributions."""
    rows = read_dividend_actions_csv(path)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # Reuse the paper-journal initializer so additive migrations exist even
    # when this utility is run before the API has opened the database.
    from forward_paper import _connect
    db = _connect(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        before = db.total_changes
        db.executemany("""INSERT OR IGNORE INTO dividend_actions
            (symbol,ex_date,dividend_per_share,source,source_url) VALUES(?,?,?,?,?)""",
            [(r["symbol"], r["ex_date"], r["dividend_per_share"], r["source"], r["source_url"]) for r in rows])
        inserted = db.total_changes - before
        processed_through = db.execute("SELECT MAX(session_date) FROM paper_sessions").fetchone()[0]
        credits_inserted = credited_amount = 0
        if processed_through:
            actions = db.execute("SELECT * FROM dividend_actions WHERE ex_date<=? ORDER BY ex_date,id",
                                 (processed_through,)).fetchall()
            for action in actions:
                positions = db.execute("""SELECT * FROM forward_trades WHERE symbol=?
                    AND entry_date<? AND (exit_date IS NULL OR exit_date>=?)""",
                    (action["symbol"], action["ex_date"], action["ex_date"])).fetchall()
                for position in positions:
                    quantity = int(position["quantity"])
                    amount = round(float(action["dividend_per_share"]) * quantity, 2)
                    cursor = db.execute("""INSERT OR IGNORE INTO forward_dividend_credits
                        (trade_id,dividend_action_id,quantity,amount) VALUES(?,?,?,?)""",
                        (position["id"], action["id"], quantity, amount))
                    if cursor.rowcount:
                        db.execute("""UPDATE forward_trades SET dividend_cash=dividend_cash+?,
                            net_pnl=CASE WHEN status='CLOSED' THEN COALESCE(net_pnl,0)+? ELSE net_pnl END,
                            unrealized_pnl=CASE WHEN status='OPEN' THEN COALESCE(unrealized_pnl,0)+? ELSE unrealized_pnl END
                            WHERE id=?""", (amount, amount, amount, position["id"]))
                        credits_inserted += 1
                        credited_amount += amount
        db.commit()
        return {"read": len(rows), "inserted": inserted, "duplicates": len(rows) - inserted,
                "credits_backfilled": credits_inserted, "cash_backfilled": round(credited_amount, 2),
                "coverage_status": "UNVERIFIED"}
    finally:
        db.close()

"""Normalized, read-only representation of legacy manual paper records.

These rows have no saved fee/slippage contract, so their before-costs P&L is
kept separate from net forward-paper results.
"""


def _date_text(value):
    return value.isoformat() if value is not None else None


def _legacy_record(item, source, strategy):
    opened = _date_text(item.opened_on)
    raw_status = str(item.status or "").upper()
    closed = raw_status == "CLOSED"
    gross = ((float(item.exit_price) - float(item.entry_price)) * int(item.quantity)
             if closed and item.exit_price is not None else None)
    return {
        "id": f"{source}:{item.id}",
        "record_source": source,
        "accounting_basis": "GROSS_BEFORE_COSTS" if closed else "LEGACY_COSTS_UNKNOWN",
        "signal_date": opened,
        "signal_date_is_entry_proxy": True,
        "symbol": item.symbol,
        "signal_rank": 0,
        "confidence_pct": 0,
        "strategy_version": strategy,
        "market_regime": None,
        "reference_close": float(item.entry_price),
        "stop_loss": float(item.stop_loss),
        "target_price": float(item.target_price) if item.target_price is not None else None,
        "status": raw_status if raw_status in {"OPEN", "CLOSED"} else "UNKNOWN",
        "quantity": int(item.quantity),
        "planned_quantity": int(item.quantity),
        "entry_fill_status": None,
        "unfilled_quantity": None,
        "entry_date": opened,
        "entry_price": float(item.entry_price),
        "exit_date": _date_text(item.closed_on),
        "exit_price": float(item.exit_price) if item.exit_price is not None else None,
        "exit_reason": "MANUAL_LEGACY_RECORD" if closed else None,
        "fees": None,
        "slippage": None,
        "net_pnl": None,
        "gross_pnl_before_costs": gross,
        "mark_price": None,
        "unrealized_pnl": None,
        "holding_sessions": None,
        "risk_profile_version": "LEGACY_MANUAL",
        "risk_profile_status": "COSTS_AND_RISK_PROVENANCE_UNKNOWN",
        "risk_tier": None,
        "risk_budget": None,
        "planned_risk": None,
        "actual_risk": None,
        "setup_quality_score": None,
        "sector": None,
        "correlation_group": None,
        "dividend_cash": None,
    }


def normalize_legacy_records(paper_trades=(), portfolio_positions=()):
    """Combine old manual stores into a stable display model without rewriting them."""
    records = [
        _legacy_record(item, "legacy_paper_trades", "LEGACY_MANUAL_PAPER")
        for item in paper_trades
    ]
    records.extend(
        _legacy_record(item, "legacy_portfolio_positions", "LEGACY_MANUAL_POSITION")
        for item in portfolio_positions
    )
    matching_groups = {}
    for row in records:
        key = (row["symbol"], row["entry_date"], row["quantity"], round(row["entry_price"], 4))
        matching_groups.setdefault(key, []).append(row)
    for row in records:
        key = (row["symbol"], row["entry_date"], row["quantity"], round(row["entry_price"], 4))
        group = matching_groups[key]
        peers = [candidate for candidate in group if candidate["record_source"] != row["record_source"]]
        row["possible_duplicate_across_legacy_stores"] = bool(peers)
        row["possible_duplicate_ids"] = sorted(candidate["id"] for candidate in peers)
        conflict_fields = []
        for field in ("status", "exit_date", "exit_price", "stop_loss", "target_price"):
            values = {round(candidate[field], 4) if isinstance(candidate[field], (int, float)) else candidate[field]
                      for candidate in group}
            if len(values) > 1:
                conflict_fields.append(field)
        row["duplicate_conflict_fields"] = conflict_fields if peers else []
    return sorted(records, key=lambda row: (row["signal_date"] or "", row["id"]), reverse=True)

"""Source-attributed Nifty 500 membership events and point-in-time reversal."""
from __future__ import annotations

from datetime import date
from urllib.parse import urlparse


NIFTY500_EVENTS = [
    *[{"symbol": symbol, "effective_date": "2026-09-30", "action": "INCLUDE",
       "source_url": "https://www.niftyindices.com/Press_Release/ind_prs10082026.pdf"}
      for symbol in "AETHER AVANTIFEED AZAD BHARATCOAL BBOX CMPDI CLEANMAX CUPID FRACTAL INOXINDIA KIRLOSBROS KSB MTARTECH PRIVISCL RUBICON SANSERA SHRIPISTON STLTECH TDPOWERSYS THANGAMAYIL VAML VISL VOGL VEDPOWER".split()],
    *[{"symbol": symbol, "effective_date": "2026-09-30", "action": "EXCLUDE",
       "source_url": "https://www.niftyindices.com/Press_Release/ind_prs10082026.pdf"}
      for symbol in "3MINDIA ABFRL ABLBL BAYERCROP BIKAJI BLUEDART BLUEJET BBTC MAPMYINDIA CHALET DCMSHRIRAM ERIS GODIGIT INDGN JSWDULUX JUBLPHARMA LATENTVIEW THELEELA NEWGEN NIVABUPA PFIZER SAPPHIRE SAREGAMA SBFC SONATSOFTW SPLPETRO TRAVELFOOD".split()],
    {"symbol": "PFOCUS", "effective_date": "2026-07-17", "action": "INCLUDE",
     "source_url": "https://www.niftyindices.com/Press_Release/ind_prs13072026_1.pdf"},
    {"symbol": "JBCHEPHARM", "effective_date": "2026-07-17", "action": "EXCLUDE",
     "source_url": "https://www.niftyindices.com/Press_Release/ind_prs13072026_1.pdf"},
]


def validate_membership_events(events):
    validated = []
    keys = set()
    for event in events:
        symbol = str(event.get("symbol", "")).strip().upper()
        action = str(event.get("action", "")).strip().upper()
        effective = str(event.get("effective_date", "")).strip()
        source_url = str(event.get("source_url", "")).strip()
        try:
            date.fromisoformat(effective)
        except ValueError as error:
            raise ValueError(f"Invalid membership effective date for {symbol or '(blank)'}") from error
        parsed = urlparse(source_url)
        if not symbol or len(symbol) > 32 or action not in {"INCLUDE", "EXCLUDE"}:
            raise ValueError("Membership events need a valid symbol and INCLUDE/EXCLUDE action")
        if parsed.scheme != "https" or not parsed.hostname or not (
            parsed.hostname == "niftyindices.com" or parsed.hostname.endswith(".niftyindices.com")
        ):
            raise ValueError(f"Membership event {symbol} must cite an official NSE Indices URL")
        key = (symbol, effective)
        if key in keys:
            raise ValueError(f"Duplicate membership event for {symbol} on {effective}")
        keys.add(key)
        validated.append({"symbol": symbol, "effective_date": effective,
                          "action": action, "source_url": source_url})
    return validated


def membership_on_as_of(current_members, events, as_of):
    """Reverse post-as-of changes from a later official constituent snapshot."""
    day = date.fromisoformat(str(as_of)) if not isinstance(as_of, date) else as_of
    members = {str(symbol).strip().upper() for symbol in current_members}
    for event in sorted(validate_membership_events(events), key=lambda item: item["effective_date"], reverse=True):
        if day >= date.fromisoformat(event["effective_date"]):
            continue
        if event["action"] == "INCLUDE":
            members.discard(event["symbol"])
        else:
            members.add(event["symbol"])
    return members

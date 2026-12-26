"""The one set of bilateral-trade rules, shared by the crude mirror layer and the bilateral pairs
that /api/global-trade/bilateral serves: source precedence, aggregate-market membership, partner basis and mass units.
Everything is driven by config/trade_mirror.json; nothing here reads data.
"""

import hashlib
import json

# Customs mass units normalized to metric tonnes. Volumes and currencies are not mass and are never converted here.
TONNES_PER = {
    "t": 1.0,
    "tonne": 1.0,
    "tonnes": 1.0,
    "kg": 0.001,
    "100kg": 0.1,
    "kt": 1000.0,
}


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def basis_class(text):
    text = (text or "").lower()
    if text.startswith("country of consignment"):
        return "consignment"
    if "unverified" in text:
        return "unverified"
    if "origin" in text:
        return "origin"
    if "destination" in text:
        return "destination"
    return "unknown"


def market_of(reporter, aggregates):
    """(market, member): an aggregate's member reports belong to the aggregate market (EU27_2020)."""
    for market, members in aggregates.items():
        if reporter == market:
            return market, None
        if reporter in members:
            return market, reporter
    return reporter, None


def precedence_rank(source, reporter, precedence):
    return (
        precedence.index(source) if source in precedence else len(precedence),
        reporter,
    )


def reporter_month_source(sources, precedence):
    """The one source that represents a reporter's flow in a month: the highest-precedence source that published it.
    Other sources' partner rows for that reporter-month are alternatives, never mixed in: sources can attribute the same
    cargo to different partners (India TradeStat by consignment, UN Comtrade by origin), so a union double counts."""
    return min(sources, key=lambda source: precedence_rank(source, "", precedence))


def select(candidates, precedence):
    """Pick one numeric source per market-month; fall back to the first non-numeric candidate."""
    ordered = sorted(
        candidates,
        key=lambda o: precedence_rank(o["source"], o["reporting_country"], precedence),
    )
    return next((o for o in ordered if o["value"] is not None), ordered[0])


def to_tonnes(value, unit):
    factor = TONNES_PER.get((unit or "").strip().lower())
    return None if factor is None or value is None else value * factor

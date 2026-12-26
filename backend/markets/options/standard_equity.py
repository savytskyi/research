"""Standard OCC equity options on identified US listings."""

from decimal import Decimal
import re

from .chain_collection import ListingTerms

IBKR_PRIMARY = {
    "XNAS": {"NASDAQ", "NASDAQ.NMS", "NASDAQ.NGM", "NASDAQ.NCM", "ISLAND"},
    "XNYS": {"NYSE"},
    "ARCX": {"ARCA"},
    "XASE": {"AMEX", "NYSEAMER"},
    "BATS": {"BATS", "CBOE"},
}
SAXO_PRIMARY = {
    "XNAS": {"NASDAQ", "XNAS"},
    "XNYS": {"NYSE", "XNYS"},
    "ARCX": {"AMEX", "ARCA", "NYSEARCA", "ARCX"},
    "XASE": {"AMEX", "NYSEAMERICAN", "XASE"},
    "BATS": {"BATS", "BZX", "BATSUS"},
}


def occ_root(symbol):
    if re.fullmatch(r"[A-Z]{1,6}", symbol):
        return symbol
    if re.fullmatch(r"[A-Z]{1,5}[ .-][A-Z]", symbol):
        return symbol[:-2] + symbol[-1]
    return None


def standard_terms(item, *, primary=None):
    root = occ_root(item.symbol)
    if (
        item.kind not in {"stock", "etf"}
        or item.currency != "USD"
        or item.venue not in {*IBKR_PRIMARY, "US"}
        or root is None
    ):
        return None
    return ListingTerms(
        "OPRA",
        f"{root}@{primary}" if item.venue == "US" and primary else root,
        Decimal(100),
        "USD",
        "american",
        "physical",
        "100-standard-shares",
    )


def symbol_listing(identifier):
    """A watchlist ticker qualified on demand against the broker's US listings."""
    from backend.markets.equities.catalog import Instrument

    match = re.fullmatch(r"(symbol|fund)-us-([a-z]{1,6}|[a-z]{1,5}-[a-z])", identifier)
    if not match:
        return None
    kind, symbol = match.groups()
    return Instrument(
        identifier,
        symbol.upper().replace("-", " "),
        symbol.upper().replace("-", " "),
        "etf" if kind == "fund" else "stock",
        "US",
        "USD",
        "America/New_York",
        {},
    )


def option_instrument(catalog, identifier):
    return catalog.get(identifier) or symbol_listing(identifier)


def primary_venue(exchange, venues):
    matches = [venue for venue, aliases in venues.items() if exchange in aliases]
    return matches[0] if len(matches) == 1 else None

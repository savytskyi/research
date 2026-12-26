"""Read-only, connector-neutral historical session interface."""

from dataclasses import dataclass
from datetime import date


SECOND = 1_000_000_000
MAX_WINDOW_NS = 25 * 60 * 60 * SECOND
DETAIL_WINDOW_NS = 30 * 60 * SECOND
MAX_PRICE_TICKS = 512
OVERVIEW_PRICE_TICKS = 2048
MAX_BINS = 900


@dataclass(frozen=True)
class Source:
    id: str
    connector: str
    label: str


SOURCES = (Source("depth_archive", "depth_archive", "Depth Archive"),)


# Underlying class for contracts that share the same futures exchange.
EQUITY_INDEX_ROOTS = frozenset({"ES", "MES", "NQ", "MNQ", "YM", "MYM", "RTY", "M2K"})
COMMODITY_ROOTS = frozenset(
    {
        "CL",
        "MCL",
        "BZ",
        "QM",
        "NG",
        "MNG",
        "QG",
        "HO",
        "RB",
        "GC",
        "MGC",
        "SI",
        "SIL",
        "HG",
        "MHG",
        "PL",
        "PA",
        "ZC",
        "ZW",
        "KE",
        "ZS",
        "ZM",
        "ZL",
        "ZO",
        "ZR",
        "HE",
        "LE",
        "GF",
    }
)


def asset_class(exchange, root, kind):
    """Classify from instrument evidence, including index futures in Equities."""
    kind = (kind or "").upper()
    if "BINANCEFUTURES" in kind:
        return "crypto"
    if kind.split("@", 1)[0] in {"STK", "STOCK", "EQUITY", "ETF"}:
        return "equities"
    if exchange in {"CME", "CBOT"} and root in EQUITY_INDEX_ROOTS:
        return "equities"
    if exchange in {"CME", "CBOT", "COMEX", "NYMEX"} and root in COMMODITY_ROOTS:
        return "commodities"
    return None


@dataclass(frozen=True)
class Contract:
    id: str
    root: str
    symbol: str
    exchange: str
    delivery_code: str | None
    latest_date: date
    asset_class: str | None = None
    instrument_type: str | None = None


@dataclass(frozen=True)
class SessionKey:
    contract: str
    trading_date: date


@dataclass(frozen=True)
class Window:
    """Half-open epoch-ns range with optional inclusive price tick bounds."""

    start_ns: int
    end_ns: int
    bins: int = 600
    low_tick: int | None = None
    high_tick: int | None = None

    def __post_init__(self):
        if not 0 < self.end_ns - self.start_ns <= MAX_WINDOW_NS:
            raise ValueError("Choose a positive chart window of at most 25 hours")
        if not 1 <= self.bins <= min(MAX_BINS, self.end_ns - self.start_ns):
            raise ValueError(f"Use 1–{MAX_BINS} time bins")
        if self.low_tick is None and self.high_tick is None:
            return
        if (
            self.low_tick is None
            or self.high_tick is None
            or not 1 <= self.high_tick - self.low_tick + 1 <= self.price_limit
        ):
            raise ValueError(f"Choose a price range of 1–{self.price_limit} ticks")

    @property
    def price_limit(self):
        return (
            MAX_PRICE_TICKS
            if self.end_ns - self.start_ns <= DETAIL_WINDOW_NS
            else OVERVIEW_PRICE_TICKS
        )

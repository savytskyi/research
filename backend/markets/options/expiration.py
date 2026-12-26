"""Resolve option trading and valuation horizons from exchange series and listed dates."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from backend.markets.instruments import FUTURES, INDEX_OPTIONS, future_options
from backend.markets.pricing.cme_calendar import is_session
from .volatility.sessions import Sessions

ET = ZoneInfo("America/New_York")
DAY = timedelta(days=1)
CASH_SESSION = Sessions("XNYS")


MONTHLY_CLASS = {
    product: spec.options.monthly_class
    for product, spec in FUTURES.items()
    if spec.options
}

_FUTURE_BY_SERIES = {
    (spec.exchange, series): product
    for product, spec in FUTURES.items()
    if spec.options
    for series in spec.options.series
}

STOCKS = {
    "AAPL",
    "AMD",
    "AMZN",
    "AVGO",
    "BABA",
    "BAC",
    "F",
    "GOOG",
    "GOOGL",
    "HOOD",
    "INTC",
    "META",
    "MRVL",
    "MSFT",
    "MU",
    "NFLX",
    "NOK",
    "NVDA",
    "ORCL",
    "PFE",
    "PLTR",
    "SNDK",
    "SPCX",
    "TSLA",
    "TSM",
}
# Extended RTH classes in the Nasdaq options hours list. Standard US fund
# shares outside these classes use the published 16:00 regular close.
LATE_ETFS = {
    "DBA",
    "DBB",
    "DBC",
    "DBO",
    "DIA",
    "DRAM",
    "EEM",
    "EFA",
    "EWY",
    "EWZ",
    "FXI",
    "GLD",
    "HYG",
    "IBIT",
    "IEF",
    "IVV",
    "IWM",
    "IWN",
    "IWO",
    "IYR",
    "KBE",
    "KRE",
    "KWEB",
    "LQD",
    "MDY",
    "MOO",
    "OEF",
    "QQQ",
    "RSP",
    "SLV",
    "SMH",
    "SOXL",
    "SOXX",
    "SPY",
    "SVIX",
    "SVXY",
    "TIP",
    "TLT",
    "UNG",
    "UUP",
    "UVIX",
    "UVXY",
    "VIXM",
    "VIXY",
    "VOO",
    "VXX",
    "VXZ",
    "XHB",
    "XLB",
    "XLC",
    "XLE",
    "XLF",
    "XLI",
    "XLK",
    "XLP",
    "XLRE",
    "XLU",
    "XLV",
    "XLY",
    "XME",
    "XOP",
    "XRT",
}
CBOE_CURB_START = date(2026, 10, 19)
CBOE_CURB_EARLY_CLOSE_START = date(2026, 11, 16)

# Product-specific 2026 holiday notices. The general CME calendar uses a
# common abbreviated close and cannot resolve these expiration sessions.
CME_SHORT_SESSIONS = {
    date(2026, 11, 27): {
        **{
            symbol: FUTURES[symbol].options.last_trade_et
            for symbol in ("CL", "MCL", "NG", "GC", "SI", "HG")
        },
        "ZC": time(13, 5),
        "ZW": time(13, 5),
        "ZS": time(13, 5),
    },
    date(2026, 12, 24): {
        "CL": time(13, 30),
        "MCL": time(13, 30),
        "NG": time(13, 30),
        "GC": time(12, 30),
        "SI": time(12, 25),
        "HG": time(12),
        "ZC": time(13, 5),
        "ZW": time(13, 5),
        "ZS": time(13, 5),
    },
}


@dataclass(frozen=True)
class Expiration:
    last_trade: datetime
    expiration_date: date
    valuation_at: datetime


def listed_date(value):
    """The provider's exact date, accepting OCC/ISO and compact IBKR dates."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


@lru_cache(maxsize=4096)
def futures_expiration(product, series, expiry, *, venue=None, expiration_date=None):
    """The archived futures-chain date is the provider's last trading date."""
    spec = FUTURES.get(product)
    rule = future_options(product)
    day = listed_date(expiry)
    if (
        rule is None
        or day is None
        or series not in rule.series
        or venue not in (None, spec.exchange)
    ):
        return None
    if not is_session(day):
        return None
    class_cutoffs = dict(rule.class_cutoffs_et)
    cutoff = datetime.combine(day, class_cutoffs.get(series, rule.last_trade_et), ET)
    session = Sessions(spec.session_calendar).bounds(day)
    if session is None:
        return None
    override = CME_SHORT_SESSIONS.get(day, {}).get(product)
    if override is not None:
        cutoff = datetime.combine(day, override, ET)
    elif session[1].astimezone(ET).hour < 17 and spec.exchange != "CME":
        # A generic calendar close is insufficient evidence of this series' cutoff.
        return None
    if series in class_cutoffs and session[1] < cutoff:
        return None
    return Expiration(cutoff, listed_date(expiration_date) or day, cutoff)


def broker_last_trade(contract):
    """IBKR's own last trading instant, which covers unreviewed weekly classes and early closes."""
    if contract.last_trade_time and contract.time_zone:
        try:
            return datetime.combine(
                datetime.strptime(contract.expiry, "%Y%m%d").date(),
                time.fromisoformat(contract.last_trade_time),
                ZoneInfo(contract.time_zone),
            )
        except (ValueError, KeyError):
            pass
    return futures_last_trade(contract.symbol, contract.trading_class, contract.expiry)


def futures_last_trade(product, series, expiry):
    timing = futures_expiration(product, series, expiry)
    return timing.last_trade if timing else None


@lru_cache(maxsize=4096)
def listed_expiration(venue, series, day, *, product=None, kind=None):
    if product:
        return futures_expiration(product, series, day, venue=venue)
    session = CASH_SESSION.bounds(day)
    if session is None:
        return None
    opening, closing = (instant.astimezone(ET) for instant in session)
    index = INDEX_OPTIONS.get(series)
    if index and index.exchange == venue:
        clock = index.previous_close_et
        if clock is None:
            return Expiration(closing, day, closing)
        previous = day - DAY
        while not (prior := CASH_SESSION.bounds(previous)):
            previous -= DAY
        prior_close = prior[1].astimezone(ET)
        # Cboe's early-close schedule has no index Curb session.
        cutoff = datetime.combine(previous, clock, ET)
        if prior_close.hour == 13:
            cutoff = prior_close + timedelta(minutes=15)
        return Expiration(cutoff, day, opening)
    if venue == "OPRA" and kind in {"stock", "etf"}:
        # The underlying reference used for exercise and valuation is the cash close.
        curb_start = (
            CBOE_CURB_EARLY_CLOSE_START if closing.hour == 13 else CBOE_CURB_START
        )
        extra = (
            15 if series in LATE_ETFS or (series in STOCKS and day >= curb_start) else 0
        )
        return Expiration(closing + timedelta(minutes=extra), day, closing)
    return None


def next_cash_session(day):
    return next(iter(CASH_SESSION.dates(day + DAY, day + 7 * DAY)), None)


def contract_expiration(contract, *, product=None):
    if contract.underlying.kind == "future" and product is None:
        # Normalized IDs carry the root and exact delivery. Older identities
        # without a delivery key can still resolve by venue and series.
        root, separator, _ = contract.underlying.id.partition(":")
        product = (
            root
            if separator
            else _FUTURE_BY_SERIES.get((contract.venue, contract.series))
        )
        if product is None:
            return None
    if product:
        return futures_expiration(
            product,
            contract.series,
            contract.last_trade_date or contract.expiration,
            venue=contract.venue,
            expiration_date=contract.expiration,
        )
    return listed_expiration(
        contract.venue,
        contract.series.split("@", 1)[0],
        contract.expiration,
        kind=contract.underlying.kind
        if contract.deliverable == "100-standard-shares"
        else None,
    )


def row_last_trade(row, product):
    return futures_last_trade(
        row.get("symbol", product), row.get("trading_class"), row["option_expiry"]
    )


def cutoff_clock(instants):
    """Eastern wall-clock times for resolved cutoffs, including mixed selections."""
    clocks = {f"{at.astimezone(ET):%H:%M}" for at in instants if at is not None}
    return ", ".join(sorted(clocks)) if clocks else None


def cutoff_label(instants):
    clock = cutoff_clock(instants)
    return f"{clock} {ET.key}" if clock else "Unverified last trading time"

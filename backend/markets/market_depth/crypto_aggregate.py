"""Aggregate observable crypto liquidity at explicit collector-receipt cutoffs."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from statistics import median

from backend.markets.crypto.model import EXCHANGES, USD_REFERENCES

MAX_LISTINGS = 24
MAX_AGE_MS = 30_000
MAX_CLOCK_DIFFERENCE_MS = 10_000
# A prompt book can carry an exchange time slightly ahead of a slow local clock.
MAX_CLOCK_LEAD_MS = 1000
ZERO = Decimal(0)
BPS = Decimal(10_000)
MARKETS = ("spot", "perp", "future")
PREFERRED_FX = {item.base: item.id for item in USD_REFERENCES}


@dataclass(frozen=True)
class Book:
    received: int | None
    bids: tuple
    asks: tuple
    event: int | None = None
    status: str | None = None
    source: str = "sampled"
    sequence: int | None = None


@dataclass(frozen=True)
class Settings:
    mode: str
    bucket: Decimal
    adjustment: str = "proportional"
    reference: str | None = None
    max_age: int = 10_000
    strict: bool = True

    def __post_init__(self):
        if (
            self.mode not in ("absolute", "relative", "basis")
            or self.adjustment not in ("additive", "proportional")
            or not self.bucket.is_finite()
            or not Decimal("0.00000001") <= self.bucket <= 1_000_000
            or not 1_000 <= self.max_age <= MAX_AGE_MS
        ):
            raise ValueError("Invalid depth aggregation settings")


def decimal(value):
    return value if isinstance(value, Decimal) else Decimal(str(value))


def fx_sources(catalog, quotes):
    return {
        item.id: item
        for item in (*USD_REFERENCES, *catalog)
        if item.exchange in EXCHANGES
        and item.market == "spot"
        and item.quote == "USD"
        and item.base in quotes
    }


def fx_rank(currency, stamp, instrument):
    return stamp, instrument == PREFERRED_FX.get(currency), instrument


def quantity_terms(item):
    """Return base units or USD face value per native order-book unit."""
    if item.volume_unit == item.base:
        # The catalog's base-denominated feeds already express order sizes in base.
        return decimal(1), ZERO
    if item.volume_unit == "contracts" and item.usd_face_value is not None:
        return ZERO, decimal(item.usd_face_value)
    if item.volume_unit == "contracts" and item.specs.get("baseUnitsPerContract"):
        return decimal(item.specs["baseUnitsPerContract"]), ZERO
    return ZERO, ZERO


def inspect_book(item, book, fx, cutoff, settings):
    row = dict(id=item.id, status="unavailable")
    if book is None:
        return row, None
    if book.received is None:
        row["status"] = book.status or "unavailable"
        return row, None
    age = cutoff - book.received
    event_age = None if book.event is None else cutoff - book.event
    row.update(
        age_ms=age,
        event_age_ms=event_age,
        source=book.source,
        levels=[len(book.bids), len(book.asks)],
        sequence=book.sequence,
    )
    if book.status:
        row["status"] = book.status
    elif age < 0:
        row["status"] = "future_receipt"
    elif age >= settings.max_age:
        row["status"] = "stale"
    elif event_age is not None and (
        event_age < -MAX_CLOCK_LEAD_MS or abs(event_age - age) > MAX_CLOCK_DIFFERENCE_MS
    ):
        row["status"] = "exchange_clock"
    elif settings.strict and book.source == "legacy_sample":
        row["status"] = "continuity_unverified"
    elif not book.bids or not book.asks or book.bids[0][0] >= book.asks[0][0]:
        row["status"] = "invalid_book"
    else:
        multiplier, face = quantity_terms(item)
        if (
            not (multiplier.is_finite() and face.is_finite())
            or max(multiplier, face) <= 0
        ):
            row["status"] = "unknown_quantity_units"
        elif fx is None:
            row["status"] = "missing_usd_rate"
        else:
            mid = (book.bids[0][0] + book.asks[0][0]) / 2
            row.update(
                status="included",
                mid_usd=mid * fx[0],
                quote_usd=fx[0],
                fx_age_ms=None if fx[1] is None else cutoff - fx[1],
                fx_instrument=fx[2],
                distance_bps=[
                    (levels[-1][0] / mid - 1) * BPS for levels in (book.bids, book.asks)
                ],
            )
            return row, (mid, fx[0], multiplier, face)
    return row, None


def price_ratio(price, mid, rate, reference, settings):
    if settings.mode == "relative":
        return (price - mid) * BPS, mid
    if settings.mode == "absolute":
        return price * rate, Decimal(1)
    if settings.adjustment == "additive":
        return (price - mid) * rate + reference, Decimal(1)
    return price * reference, mid


def price_bucket(price, mid, rate, reference, settings):
    # Divide only once, at the bucket boundary. Rounding an adjusted price
    # before bucketing can move an exact boundary into the preceding bucket.
    with localcontext() as context:
        context.prec = 84
        numerator, denominator = price_ratio(price, mid, rate, reference, settings)
        width = denominator * settings.bucket
        return int(numerator // width) - int(numerator < 0 and numerator % width != 0)


def merge_amount(total, base, usd):
    total[0] += base
    total[1] += usd


def aggregate(items, books, rates, cutoff, settings, *, references=(), detail=False):
    """Compute one as-of snapshot. Keep side and listing identity on every cell."""

    def inspect(item):
        return inspect_book(
            item,
            books.get(item.id),
            (decimal(1), None, None) if item.quote == "USD" else rates.get(item.quote),
            cutoff,
            settings,
        )

    inspected = [inspect(item) for item in items]
    reference_rows = [inspect(item)[0] for item in references]
    eligible = [row for row in reference_rows if row["status"] == "included"]
    reference = median([row["mid_usd"] for row in eligible]) if eligible else None
    totals = [[ZERO, ZERO], [ZERO, ZERO]]
    cells = defaultdict(lambda: [ZERO, ZERO])
    contributions = defaultdict(list)
    for index, (row, terms) in enumerate(inspected):
        if terms is None:
            continue
        if settings.mode == "basis" and reference is None:
            row["status"] = "missing_reference"
            continue
        book = books[row["id"]]
        mid, rate, multiplier, face = terms

        def axis(price):
            numerator, denominator = price_ratio(price, mid, rate, reference, settings)
            return numerator / denominator

        row["coverage"] = [
            sorted((axis(levels[0][0]), axis(levels[-1][0])))
            for levels in (book.bids, book.asks)
        ]
        listing_totals = [[ZERO, ZERO], [ZERO, ZERO]]
        row["totals"] = listing_totals
        for side, levels in enumerate((book.bids, book.asks)):
            listing_cells = defaultdict(lambda: [ZERO, ZERO])
            for price, size in levels:
                usd_price = price * rate
                base = size * multiplier if multiplier else size * face / usd_price
                usd = size * face if face else base * usd_price
                cell = price_bucket(price, mid, rate, reference, settings)
                merge_amount(listing_cells[cell], base, usd)
            for cell, (base, usd) in listing_cells.items():
                key = (side, cell)
                merge_amount(cells[key], base, usd)
                merge_amount(listing_totals[side], base, usd)
                merge_amount(totals[side], base, usd)
                if detail:
                    contributions[key].append([index, base, usd])
    included = sum(row["status"] == "included" for row, _ in inspected)
    return dict(
        at=cutoff,
        reference=reference,
        included=included,
        partial=included < len(items)
        or any(
            row.get("source") == "legacy_sample" and row["status"] == "included"
            for row, _ in inspected
        ),
        totals=totals,
        books=[row for row, _ in inspected] if detail else None,
        references=reference_rows if detail else None,
        statuses=[row["status"] for row, _ in inspected],
        cells=[
            [side, cell, *totals, *([contributions[side, cell]] if detail else [])]
            for (side, cell), totals in sorted(cells.items())
        ],
    )

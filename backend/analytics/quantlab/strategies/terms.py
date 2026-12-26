"""Contract terms of an instrument: what one unit is worth and how it can be traded."""

from dataclasses import asdict, dataclass

import backend.storage as storage
from backend.markets.crypto import catalog
from backend.markets.instruments import FUTURES

from ..signals import sources
from ..signals.model import Unavailable

FRACTION = 1e-8
# What a position in each kind of instrument is.
POSITIONS = dict(future="dated future", perp="perpetual future", spot="spot")


@dataclass(frozen=True)
class Terms:
    """``point_value`` converts a price move of 1.0 into money for one unit."""

    instrument: str
    kind: str
    unit: str
    currency: str
    quote_unit: str
    point_value: float
    tick: float | None
    lot: float
    minimum: float
    defaults: dict
    limits: tuple[tuple[str, str], ...] = ()
    short_limit: str | None = None

    def describe(self):
        return dict(
            asdict(self),
            position=POSITIONS.get(self.kind, self.kind),
            limits=[list(row) for row in self.limits],
        )


def _futures(instrument, product, archive=False):
    spec = FUTURES.get(product)
    if spec is None:
        raise Unavailable(f"{product} has no reviewed contract terms")
    limits = [
        (
            "info",
            "Margin and interest on cash are not modeled. Exposure is limited by contract value instead.",
        )
    ]
    if archive:
        limits.append(
            (
                "warning",
                "Recorded sessions are incomplete. Positions across unrecorded time are marked, and stops inside it cannot be checked.",
            )
        )
    return Terms(
        instrument=instrument,
        kind="future",
        unit="contract",
        currency=spec.currency,
        quote_unit=spec.quote_unit,
        point_value=spec.multiplier / spec.price_magnifier,
        tick=spec.tick_size,
        lot=1.0,
        minimum=1.0,
        defaults=dict(per_unit=2.5, bps=0.0, slippage_ticks=1.0, slippage_bps=0.0),
        limits=tuple(limits),
    )


def _equity(root, instrument, listing):
    db = storage.for_root(root).database("equities")
    kind = None
    if db.path.exists():
        with db.read() as con:
            row = con.execute(
                "SELECT kind FROM equity_instruments WHERE id=?", [listing]
            ).fetchone()
            kind = row and row[0]
    limits = [
        (
            "warning",
            "Prices are split-adjusted, so share counts and per-share costs differ from the original trades. Dividends are not modeled.",
        )
    ]
    if kind == "index":
        limits.insert(
            0,
            (
                "insufficient",
                "An index cannot be traded. Treat this as a study of the index level, not as an executable strategy.",
            ),
        )
    return Terms(
        instrument=instrument,
        kind=kind or "equity",
        unit="share",
        currency="USD",
        quote_unit="USD",
        point_value=1.0,
        # A cent of today's shares is not a cent of the shares traded before a split.
        tick=None,
        lot=1.0,
        minimum=1.0,
        defaults=dict(per_unit=0.005, bps=0.0, slippage_ticks=0.0, slippage_bps=2.0),
        limits=tuple(limits),
        short_limit="A short position needs borrowed shares. Borrowing costs are not modeled.",
    )


def _positive(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _crypto(root, instrument):
    _, market, symbol = instrument.split(":", 2)
    item = catalog.instruments(root).get(instrument)
    if item is None and market != "spot":
        raise Unavailable(
            f"{instrument} is not in the stored listings, so its contract size and settlement are unknown."
        )
    specs = item.specs if item else {}
    if item and (item.inverse or item.usd_face_value or item.volume_unit == "contracts"):  # fmt: skip
        raise Unavailable(
            f"{instrument} is not a linear contract in its base asset. Its profit and loss are not supported."
        )
    decimals = specs.get("quantityDecimals")
    step = _positive(specs.get("marketOrderStep")) or _positive(specs.get("quantityStep"))  # fmt: skip
    if step is None and decimals is not None:
        step = 10.0 ** -int(decimals)
    tick = _positive(specs.get("tickSize"))
    limits = []
    if step is None or tick is None:
        limits.append(
            (
                "info",
                "The exchange's price or quantity step is not stored, so it is not applied.",
            )
        )
    if market != "spot":
        limits.append(
            ("warning", "Margin and liquidation are not modeled. Exposure is limited by position value instead, and an exchange can close a leveraged position earlier.")
        )  # fmt: skip
    return Terms(
        instrument=instrument,
        kind=market,
        unit=item.base if item else symbol,
        currency=item.quote if item else "quote currency",
        quote_unit=item.quote if item else "",
        point_value=1.0,
        tick=tick,
        lot=step or FRACTION,
        minimum=_positive(specs.get("minimumQuantity")) or step or FRACTION,
        defaults=dict(per_unit=0.0, bps=10.0, slippage_ticks=0.0, slippage_bps=2.0),
        limits=tuple(limits),
        short_limit="A short spot position needs borrowed coins. Borrowing costs are not modeled."
        if market == "spot"
        else None,
    )


def load(root, instrument):
    source = sources.source_of(instrument)
    parts = instrument.split(":")
    if source == "ibkr":
        return _futures(instrument, parts[1])
    if source == "depth":
        return _futures(instrument, parts[2], archive=True)
    if source == "equity":
        return _equity(root, instrument, parts[1])
    return _crypto(root, instrument)

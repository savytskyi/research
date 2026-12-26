"""Shared instrument and observation types, with defaults for the existing watchlist."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import NamedTuple

MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
VOLUME_SCALE = 24


@dataclass(frozen=True)
class Instrument:
    exchange: str
    market: str
    symbol: str
    base: str
    quote: str
    volume_unit: str
    oi_unit: str = ""
    status: str = "trading"
    ws_symbol: str = ""
    alt_symbol: str = ""
    family: str = ""
    specs: dict = field(default_factory=dict)
    listed_at: int | None = None

    @property
    def stream_symbol(self):
        return self.ws_symbol or self.symbol

    @property
    def active(self):
        return self.status in (
            "trading",
            "online",
            "post_only",
            "limit_only",
            "cancel_only",
            "reduce_only",
        )

    @property
    def inverse(self):
        return self.family == "coin-m"

    @property
    def usd_face_value(self):
        if self.quote == "USD" and (
            self.inverse
            or (self.exchange == "kraken" and self.symbol.startswith("PI_"))
        ):
            return self.specs.get("contractSize")
        return None

    @property
    def id(self):
        return f"{self.exchange}:{self.market}:{self.symbol}"


INSTRUMENTS = tuple(
    instrument
    for base, kraken_spot, kraken_perp in [
        ("BTC", "XXBTZUSD", "PF_XBTUSD"),
        ("ETH", "XETHZUSD", "PF_ETHUSD"),
    ]
    for instrument in (
        Instrument("binance", "spot", base + "USDT", base, "USDT", base),
        Instrument("binance", "perp", base + "USDT", base, "USDT", base, base),
        Instrument(
            "kraken", "spot", kraken_spot, base, "USD", base, ws_symbol=f"{base}/USD"
        ),
        Instrument("kraken", "perp", kraken_perp, base, "USD", base, base),
        Instrument("hyperliquid", "perp", base, base, "USD", base, base),
    )
) + (
    Instrument("hyperliquid", "spot", "@107", "HYPE", "USDC", "HYPE"),
    Instrument("hyperliquid", "perp", "HYPE", "HYPE", "USD", "HYPE", "HYPE"),
)

USD_REFERENCES = (
    Instrument(
        "kraken", "spot", "USDTZUSD", "USDT", "USD", "USDT", ws_symbol="USDT/USD"
    ),
    Instrument(
        "kraken", "spot", "USDCUSD", "USDC", "USD", "USDC", ws_symbol="USDC/USD"
    ),
)
EXCHANGES = ("binance", "kraken", "hyperliquid")


class Observation(NamedTuple):
    time_ms: int
    values: tuple[Decimal | None, ...]


def dec(value, scale=18):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"Invalid market-data decimal: {value!r}") from error
    if number.is_finite() and number.adjusted() < 38 - scale:
        # Some sources pad exact values beyond the storage scale. Strip padding without rounding.
        if number.as_tuple().exponent >= -scale:
            return number
        with localcontext() as ctx:
            ctx.prec = 38
            scaled = number.quantize(Decimal(f"1e-{scale}"))
        if scaled == number:
            return scaled
    raise ValueError(f"Unsupported market-data decimal: {value}")


def bar(t, o, h, low, c, volume):
    prices = (*map(dec, (o, h, low, c)), dec(volume, VOLUME_SCALE))
    if t % MINUTE or any(value is None for value in prices):
        raise ValueError("Malformed minute candle")
    o, h, low, c, volume = prices
    if not (0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0):
        raise ValueError("Invalid OHLCV values")
    return Observation(t, prices)


def funding(t, rate, mark=None, premium=None, interval=None):
    if rate is None:
        raise ValueError("Missing settled funding rate")
    return Observation(t, tuple(map(dec, (rate, mark, premium, interval))))


def interest(t, amount):
    amount = dec(amount)
    if amount is None or amount < 0:
        raise ValueError("Invalid open interest")
    return Observation(t, (amount,))


def context(t, mark, index, indicated, oi=None):
    return Observation(t, tuple(map(dec, (mark, index, indicated, oi))))


def iso_ms(value):
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("Provider timestamp requires a time zone")
    return (timestamp - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(
        milliseconds=1
    )


def derivative(t, *values):
    return Observation(t, tuple(dec(value) for value in values))


class Liquidation(NamedTuple):
    id: str
    time_ms: int
    side: str
    price: Decimal
    quantity: Decimal


def liquidation(event_id, t, side, price, quantity):
    price, quantity = dec(price), dec(quantity)
    if (
        side not in ("buy", "sell")
        or price is None
        or quantity is None
        or min(price, quantity) <= 0
    ):
        raise ValueError("Malformed liquidation fill")
    return Liquidation(
        str(event_id), t, "long" if side == "sell" else "short", price, quantity
    )

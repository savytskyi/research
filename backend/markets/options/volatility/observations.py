"""Daily volatility history types shared by source adapters and DuckDB readers."""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from typing import Literal

from ..domain import Underlying, require_aware

VolatilityKind = Literal["implied", "realized", "volatility_index"]


@dataclass(frozen=True)
class VolatilitySeries:
    """One comparable series. Keep source, method, tenor and source series distinct."""

    underlying: Underlying
    provider: str
    kind: VolatilityKind
    method: str
    reference: str
    tenor_days: int | None = None

    def __post_init__(self):
        if not all(
            value.strip() for value in (self.provider, self.method, self.reference)
        ):
            raise ValueError(
                "Volatility series require a provider, method and reference"
            )
        if self.kind not in ("implied", "realized", "volatility_index"):
            raise ValueError("Unsupported volatility series kind")
        if self.tenor_days is not None and (
            type(self.tenor_days) is not int or self.tenor_days <= 0
        ):
            raise ValueError(
                "A specified volatility tenor must be a positive number of days"
            )


@dataclass(frozen=True)
class VolatilityObservation:
    """Annualized decimal volatility for a session, with verified availability."""

    series: VolatilitySeries
    session_date: date
    available_at: datetime
    close: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    observed_at: datetime | None = None
    collected_at: datetime | None = None
    provenance: str | None = None

    def __post_init__(self):
        require_aware(self.available_at)
        if self.observed_at is not None:
            require_aware(self.observed_at)
            if self.observed_at > self.available_at:
                raise ValueError(
                    "Volatility cannot be available before it was observed"
                )
        if self.collected_at is not None:
            require_aware(self.collected_at)
        if not isinstance(self.session_date, date) or isinstance(
            self.session_date, datetime
        ):
            raise ValueError("Volatility session must be an exchange-local date")
        if not isfinite(self.close) or self.close < 0:
            raise ValueError("Closing volatility must be finite and nonnegative")
        for value in (self.open, self.high, self.low):
            if value is not None and (not isfinite(value) or value < 0):
                raise ValueError("Volatility values must be finite and nonnegative")
        prices = (self.close,) if self.open is None else (self.open, self.close)
        if (self.low is not None and self.low > min(prices)) or (
            self.high is not None and self.high < max(prices)
        ):
            raise ValueError("Volatility OHLC values are inconsistent")

"""Capabilities composed by native options services, with no broker SDK dependency."""

from collections.abc import Sequence
from datetime import date, datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .domain import (
    ContractMapping,
    MarginEstimate,
    MarginOrder,
    Underlying,
)
from .volatility.observations import VolatilityObservation, VolatilitySeries


if TYPE_CHECKING:
    from .chain_collection import ChainFilter, ChainListings, QuoteBatch, ScanDeadline


class ScanCancelled(RuntimeError):
    """Raised at cooperative cancellation checkpoints."""


class CollectionUnavailable(RuntimeError):
    """A provider is temporarily unavailable or cannot fulfill this request."""


@dataclass(frozen=True)
class ProviderCapabilities:
    discovery: bool
    quote_fields: frozenset[str] = frozenset()
    limitations: tuple[str, ...] = ()
    listing_series: frozenset[str] | None = None


class CollectionProvider(Protocol):
    def capabilities(self, underlying: Underlying) -> ProviderCapabilities: ...

    def discover_options(
        self, underlying: Underlying, filters: "ChainFilter", deadline: "ScanDeadline"
    ) -> "ChainListings": ...

    def quote_options(
        self, mappings: Sequence[ContractMapping], deadline: "ScanDeadline"
    ) -> "QuoteBatch": ...


class VolatilityProvider(Protocol):
    def volatility_history(
        self, series: VolatilitySeries, *, start: date, end: date, as_of: datetime
    ) -> Sequence[VolatilityObservation]:
        """Retrieve sessions in the inclusive date window, available by the cutoff."""
        ...


class MarginEstimator(Protocol):
    def supports_margin(self, order: MarginOrder) -> bool:
        """Whether the provider can preview this whole order shape."""
        ...

    def estimate_margin(
        self, order: MarginOrder, *, deadline: "ScanDeadline"
    ) -> MarginEstimate:
        """Estimate the whole candidate with a preview-only operation."""
        ...

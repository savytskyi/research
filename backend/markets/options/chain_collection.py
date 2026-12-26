"""One in-memory collection session for a research scan."""

from contextlib import contextmanager
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import isfinite
from time import monotonic

from .domain import (
    ContractMapping,
    OptionChain,
    OptionContract,
    OptionGreeks,
    OptionQuote,
    Underlying,
)
from .expiration import contract_expiration
from .providers import CollectionProvider, ProviderCapabilities, CollectionUnavailable

QUOTE_FIELDS = frozenset(
    {"bid", "ask", "last", "volume", "open_interest"}
    | {field.name for field in fields(OptionGreeks) if field.name != "source"}
)


@dataclass(frozen=True)
class StrikeTarget:
    """Sampling preference only. Actual delta and strategy eligibility use quotes."""

    first_expiry: date
    last_expiry: date
    right: str
    delta: float | None = None
    otm: float | None = None
    wing_cash: float | None = None


@dataclass(frozen=True)
class ChainFilter:
    first_expiry: date
    last_expiry: date
    min_strike: Decimal | None = None
    max_strike: Decimal | None = None
    rights: frozenset[str] = frozenset({"C", "P"})
    series: frozenset[str] = frozenset()
    expiry_windows: tuple[tuple[date, date], ...] = ()
    strike_targets: tuple[StrikeTarget, ...] = ()
    as_of_date: date | None = None

    def __post_init__(self):
        if self.first_expiry > self.last_expiry:
            raise ValueError("Expiration window is reversed")
        if any(
            not self.first_expiry <= low <= high <= self.last_expiry
            for low, high in self.expiry_windows
        ):
            raise ValueError("Invalid expiration sub-window")
        bounds = (self.min_strike, self.max_strike)
        if any(value is not None and not value.is_finite() for value in bounds):
            raise ValueError("Strike limits must be finite")
        if all(value is not None for value in bounds) and bounds[0] > bounds[1]:
            raise ValueError("Strike window is reversed")
        if not self.rights or not self.rights <= {"C", "P"}:
            raise ValueError("Option rights must be C or P")

    def accepts_expiry(self, expiry, *, lookback=timedelta(0)):
        windows = self.expiry_windows or ((self.first_expiry, self.last_expiry),)
        return any(first - lookback <= expiry <= last for first, last in windows)

    def accepts(self, expiry, strike, right, series, *, lookback=timedelta(0)):
        return (
            self.accepts_expiry(expiry, lookback=lookback)
            and (self.min_strike is None or strike >= self.min_strike)
            and (self.max_strike is None or strike <= self.max_strike)
            and right in self.rights
            and (not self.series or series in self.series)
        )

    def includes(self, other):
        return (
            self.first_expiry
            <= other.first_expiry
            <= other.last_expiry
            <= self.last_expiry
            and (not self.expiry_windows or self.expiry_windows == other.expiry_windows)
            and (
                self.min_strike is None
                or other.min_strike is not None
                and self.min_strike <= other.min_strike
            )
            and (
                self.max_strike is None
                or other.max_strike is not None
                and self.max_strike >= other.max_strike
            )
            and self.strike_targets == other.strike_targets
            and self.as_of_date == other.as_of_date
            and other.rights <= self.rights
            and (not self.series or bool(other.series) and other.series <= self.series)
        )

    def matches(self, contract: OptionContract) -> bool:
        return self.accepts(
            contract.expiration, contract.strike, contract.right, contract.series
        )


@dataclass(frozen=True)
class ListingTerms:
    """Reviewed exchange terms shared by all bindings for the same economic series."""

    venue: str
    series: str
    multiplier: Decimal
    currency: str
    exercise_style: str
    settlement: str
    deliverable: str

    def contract(self, underlying, expiry, strike, right):
        return OptionContract(
            underlying,
            self.venue,
            self.series,
            expiry,
            strike,
            right,
            self.multiplier,
            self.currency,
            self.currency,
            self.exercise_style,
            self.settlement,
            self.currency,
            self.deliverable,
        )


@dataclass(frozen=True)
class ChainListings:
    mappings: tuple[ContractMapping, ...]
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuoteBatch:
    quotes: tuple[OptionQuote, ...]
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class CollectionAttempt:
    provider: str
    status: str
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class CollectedChain:
    chain: OptionChain | None
    mappings: tuple[ContractMapping, ...]
    attempts: tuple[CollectionAttempt, ...]

    @property
    def status(self):
        if self.chain is not None:
            return next(
                attempt.status
                for attempt in self.attempts
                if attempt.provider == self.chain.provider
            )
        statuses = {attempt.status for attempt in self.attempts}
        for status in ("partial", "unavailable", "empty"):
            if status in statuses:
                return status
        return "unsupported"


class ScanDeadline:
    def __init__(
        self, timeout_seconds, *, check_cancel: Callable[[], None] | None = None
    ):
        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Scan timeout must be finite and positive")
        self.end = monotonic() + timeout_seconds
        self.check_cancel = check_cancel

    @contextmanager
    def pause(self):
        """Keep work with its own deadline outside this scan's time budget."""
        start = monotonic()
        try:
            yield
        finally:
            self.end += monotonic() - start

    def remaining(self):
        if self.check_cancel is not None:
            self.check_cancel()
        remaining = self.end - monotonic()
        if remaining <= 0:
            raise CollectionUnavailable("Option scan timed out")
        return remaining


class OptionChainScan:
    """Use one instance sequentially per scan. Live observations stay in memory."""

    def __init__(
        self,
        providers: Mapping[str, CollectionProvider],
        *,
        timeout_seconds=90,
        check_cancel: Callable[[], None] | None = None,
    ):
        self.providers = dict(providers)
        self.deadline = ScanDeadline(timeout_seconds, check_cancel=check_cancel)
        self.listings = {}
        self.quotes = {}

    def capabilities(self, underlying: Underlying) -> dict[str, ProviderCapabilities]:
        return {
            name: provider.capabilities(underlying)
            for name, provider in self.providers.items()
        }

    def collect(
        self,
        underlying: Underlying,
        filters: ChainFilter,
        *,
        provider: str,
        fallback: Sequence[str] = (),
        include_quotes: bool = True,
        required_fields: frozenset[str] = frozenset(),
        max_quote_age: timedelta | None = None,
        as_of: datetime | None = None,
    ) -> CollectedChain:
        """Fall back as a whole chain. Requirements apply to every selected listing."""
        if (
            not required_fields <= QUOTE_FIELDS
            or (not include_quotes and (required_fields or max_quote_age is not None))
            or (max_quote_age is not None and max_quote_age <= timedelta(0))
        ):
            raise ValueError("Invalid option quote requirements")
        names = tuple(dict.fromkeys((provider, *fallback)))
        if any(name not in self.providers for name in names):
            raise ValueError("Unknown options provider")

        attempts = []
        partial = None
        for name in names:
            adapter = self.providers[name]
            caps = adapter.capabilities(underlying)
            if (
                filters.series
                and caps.listing_series is not None
                and filters.series.isdisjoint(caps.listing_series)
            ):
                attempts.append(
                    CollectionAttempt(
                        name,
                        "unsupported",
                        (
                            "Provider has no reviewed binding for the requested option series",
                        ),
                    )
                )
                continue
            if (
                not caps.discovery
                or required_fields - caps.quote_fields
                or (include_quotes and not caps.quote_fields)
            ):
                attempts.append(
                    CollectionAttempt(
                        name,
                        "unsupported",
                        caps.limitations
                        + (
                            "Provider does not support the requested listing or quote fields",
                        ),
                    )
                )
                continue
            try:
                listings = self._discover(name, adapter, underlying, filters)
                if as_of is not None:
                    live = []
                    unknown = 0
                    for mapping in listings.mappings:
                        timing = contract_expiration(mapping.contract)
                        if timing is None:
                            unknown += 1
                        elif as_of < timing.last_trade:
                            live.append(mapping)
                    issues = listings.issues
                    if unknown:
                        issues += (
                            f"Last trading time is unverified for {unknown} listings",
                        )
                    if listings.mappings and not live and not unknown:
                        issues += (
                            "The selected listings have passed their last trading cutoff",
                        )
                    listings = ChainListings(tuple(live), issues)
                if not listings.mappings:
                    attempts.append(
                        CollectionAttempt(
                            name,
                            "partial" if listings.issues else "empty",
                            listings.issues,
                        )
                    )
                    continue
                if partial is not None:
                    expected = set(partial[0].contracts)
                    available = {mapping.contract for mapping in listings.mappings}
                    if not expected <= available:
                        attempts.append(
                            CollectionAttempt(
                                name,
                                "incompatible",
                                (
                                    "Fallback did not discover every exact contract in the preferred chain",
                                ),
                            )
                        )
                        continue
                    listings = replace(
                        listings,
                        mappings=tuple(
                            mapping
                            for mapping in listings.mappings
                            if mapping.contract in expected
                        ),
                    )
                batch = (
                    self._quotes(name, adapter, listings.mappings)
                    if include_quotes
                    else QuoteBatch(())
                )
            except CollectionUnavailable as exc:
                attempts.append(CollectionAttempt(name, "unavailable", (str(exc),)))
                continue

            now = datetime.now(UTC)
            chain = OptionChain(
                underlying,
                name,
                now,
                tuple(mapping.contract for mapping in listings.mappings),
                batch.quotes,
            )
            issues = listings.issues + batch.issues
            if include_quotes:
                usable = sum(
                    required_fields.isdisjoint(quote.missing_fields)
                    and (
                        max_quote_age is None
                        or quote.tick_at is not None
                        and timedelta(0) <= now - quote.tick_at <= max_quote_age
                    )
                    for quote in batch.quotes
                )
                if usable < len(chain.contracts):
                    issues += (
                        f"{usable} of {len(chain.contracts)} listings met quote requirements",
                    )
            attempts.append(
                CollectionAttempt(name, "partial" if issues else "ok", issues)
            )
            if not issues:
                return CollectedChain(chain, listings.mappings, tuple(attempts))
            if partial is None:
                partial = chain, listings.mappings
        chain, mappings = partial or (None, ())
        return CollectedChain(chain, mappings, tuple(attempts))

    def _discover(self, name, adapter, underlying, filters):
        candidates = self.listings.setdefault((name, underlying), {})
        for covered, listings in candidates.items():
            if covered.includes(filters):
                return replace(
                    listings,
                    mappings=tuple(
                        mapping
                        for mapping in listings.mappings
                        if filters.matches(mapping.contract)
                    ),
                )
        self.deadline.remaining()
        listings = adapter.discover_options(underlying, filters, self.deadline)
        contracts, references = set(), set()
        for mapping in listings.mappings:
            if (
                mapping.reference.provider != name
                or mapping.contract.underlying != underlying
                or not filters.matches(mapping.contract)
                or mapping.contract in contracts
                or mapping.reference in references
            ):
                raise ValueError("Invalid or ambiguous provider contract mapping")
            contracts.add(mapping.contract)
            references.add(mapping.reference)
        if not listings.issues:
            candidates[filters] = listings
        return listings

    def _quotes(self, name, adapter, mappings):
        pending = tuple(mapping for mapping in mappings if mapping not in self.quotes)
        if pending:
            try:
                self.deadline.remaining()
                batch = adapter.quote_options(pending, self.deadline)
            except CollectionUnavailable as exc:
                batch = QuoteBatch((), (str(exc),))
            quoted = {quote.contract: quote for quote in batch.quotes}
            contracts = {mapping.contract for mapping in pending}
            if len(quoted) != len(batch.quotes) or any(
                quote.provider != name or quote.contract not in contracts
                for quote in batch.quotes
            ):
                raise ValueError(
                    "Provider returned quotes outside its exact contract mappings"
                )
            for mapping in pending:
                self.quotes[mapping] = quoted.get(mapping.contract), batch.issues
        return QuoteBatch(
            tuple(
                self.quotes[mapping][0]
                for mapping in mappings
                if self.quotes[mapping][0] is not None
            ),
            tuple(
                dict.fromkeys(
                    issue for mapping in mappings for issue in self.quotes[mapping][1]
                )
            ),
        )


def unambiguous_mappings(mappings):
    """Collapse routing duplicates and exclude conflicts in either direction."""
    by_contract, by_reference = {}, {}
    for mapping in mappings:
        by_contract.setdefault(mapping.contract, set()).add(mapping)
        by_reference.setdefault(mapping.reference, set()).add(mapping)
    unique = tuple(
        next(iter(matches))
        for matches in by_contract.values()
        if len(matches) == 1 and len(by_reference[next(iter(matches)).reference]) == 1
    )
    issues = (
        ("Ambiguous provider listings were excluded",)
        if len(unique) != len(by_contract)
        else ()
    )
    return ChainListings(unique, issues)

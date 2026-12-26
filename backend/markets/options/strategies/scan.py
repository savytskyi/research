"""Resolve a configured universe, collect each chain once and rank results in memory."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import isfinite
from types import MappingProxyType
from typing import Literal
from zoneinfo import ZoneInfo

from ..chain_collection import (
    ChainFilter,
    CollectionAttempt,
    OptionChainScan,
    StrikeTarget,
)
from ..domain import MarginOrder, Underlying, require_aware
from ..margin import MarginConfig, MarginMode, MarginSession
from ..providers import CollectionUnavailable, ScanCancelled
from ..volatility.service import LOOKBACKS
from .config import (
    DEFAULT_MODES,
    MODES,
    StrategyRules,
    VolatilityRegime,
    strategy_rules,
)
from .economics import leg_price, two_sided, underlying_mark
from .engine import Evaluation, EvaluatedCandidate, StrategyEngine
from .history import ResearchContext, VolatilityContext


@dataclass(frozen=True)
class InstrumentSelection:
    key: str
    min_strike: Decimal | None = None
    max_strike: Decimal | None = None
    series: frozenset[str] = frozenset()
    next_earnings: date | None = None

    def __post_init__(self):
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("Select an instrument by its catalog key")
        if any(
            value is not None
            and (not isinstance(value, Decimal) or not value.is_finite())
            for value in (self.min_strike, self.max_strike)
        ) or (
            self.min_strike is not None
            and self.max_strike is not None
            and self.min_strike > self.max_strike
        ):
            raise ValueError("Invalid strike bounds")
        if not isinstance(self.series, frozenset) or any(
            not isinstance(value, str) or not value.strip() for value in self.series
        ):
            raise ValueError("Series must be a set of listing identities")
        if self.next_earnings is not None and type(self.next_earnings) is not date:
            raise ValueError("Earnings requires an exchange-local date")


@dataclass(frozen=True)
class ScanConfig:
    instruments: tuple[InstrumentSelection, ...]
    strategies: tuple[str, ...] = DEFAULT_MODES
    overrides: Mapping[str, StrategyRules] = field(default_factory=dict)
    provider: str = "ibkr"
    fallback: tuple[str, ...] = ()
    timeout_seconds: float | None = None
    volatility_lookback: str = "1Y"
    rv_returns: int = 30
    volatility_regime: VolatilityRegime = VolatilityRegime.MID
    margin: MarginConfig | None = None

    def __post_init__(self):
        if self.margin is not None and not isinstance(self.margin, MarginConfig):
            raise ValueError("Provide typed margin settings")
        if not self.instruments or not all(
            isinstance(item, InstrumentSelection) for item in self.instruments
        ):
            raise ValueError("Select at least one instrument")
        if len({item.key for item in self.instruments}) != len(self.instruments):
            raise ValueError("Instrument keys must be unique")
        if not self.strategies or len(set(self.strategies)) != len(self.strategies):
            raise ValueError("Select one or more distinct strategies")
        if set(self.strategies) - MODES.keys():
            raise ValueError("Unknown strategy")
        for key, rules in self.overrides.items():
            if key not in self.strategies or not isinstance(rules, StrategyRules):
                raise ValueError("Provide typed overrides for selected strategies")
            if (rules.far_min_dte is None) != (MODES[key].rules.far_min_dte is None):
                raise ValueError(f"{key} has incompatible expiration bounds")
        names = (self.provider, *self.fallback)
        if any(
            not isinstance(value, str) or not value.strip() for value in names
        ) or len(set(names)) != len(names):
            raise ValueError("Provider names must be nonempty and distinct")
        if self.timeout_seconds is None:
            # One bounded chain per instrument and room for a shared-line wait.
            per_instrument = 75 if self.fallback else 55
            object.__setattr__(
                self,
                "timeout_seconds",
                min(3600, 180 + per_instrument * len(self.instruments)),
            )
        if (
            type(self.timeout_seconds) not in (int, float)
            or not isfinite(self.timeout_seconds)
            or not 0 < self.timeout_seconds <= 3600
            or self.volatility_lookback not in LOOKBACKS
            or type(self.rv_returns) is not int
            or not 2 <= self.rv_returns <= 252
        ):
            raise ValueError("Invalid collection timeout or volatility window")
        object.__setattr__(
            self, "volatility_regime", VolatilityRegime(self.volatility_regime)
        )
        object.__setattr__(self, "instruments", tuple(self.instruments))
        object.__setattr__(self, "strategies", tuple(self.strategies))
        object.__setattr__(self, "fallback", tuple(self.fallback))
        object.__setattr__(self, "overrides", MappingProxyType(dict(self.overrides)))

    def rules_for(self, mode_id: str) -> StrategyRules:
        return self.overrides.get(mode_id) or strategy_rules(
            mode_id, regime=self.volatility_regime
        )


@dataclass(frozen=True)
class ScanInstrument:
    underlying: Underlying
    timezone: ZoneInfo


@dataclass(frozen=True)
class Progress:
    stage: Literal[
        "resolving", "collecting", "evaluating", "margin", "complete", "cancelled"
    ]
    completed: int
    total: int
    instrument: str | None = None
    strategy: str | None = None


@dataclass(frozen=True)
class InstrumentResult:
    instrument: Underlying
    status: str
    collected_at: datetime | None
    volatility: VolatilityContext
    evaluations: Mapping[str, Evaluation]
    attempts: tuple[CollectionAttempt, ...] = ()


@dataclass(frozen=True)
class ScanResult:
    status: Literal["complete", "cancelled"]
    instruments: tuple[InstrumentResult, ...]
    # Rows are ranked within each strategy and currency across the selected universe.
    candidates: tuple[EvaluatedCandidate, ...]


def resolve_universe(selections, resolve, check):
    resolved = []
    for selection in selections:
        check()
        resolved.append((selection, resolve(selection.key)))
    if len({item.underlying for _, item in resolved}) != len(resolved):
        raise ValueError("The universe references the same underlying more than once")
    return resolved


def chain_filter(config, selection, today):
    rights, windows, targets = set(), [], []
    for mode_id in config.strategies:
        mode = MODES[mode_id]
        rules = config.rules_for(mode_id)
        sides = (mode.right,) if mode.right else ("C", "P")
        rights.update(sides)
        mode_windows = [(rules.min_dte, rules.max_dte, rules.max_delta)]
        if rules.far_min_dte is not None:
            mode_windows.append(
                (rules.far_min_dte, rules.far_max_dte, rules.max_far_delta)
            )
        for low, high, max_delta in mode_windows:
            windows.append((low, high))
            delta = None
            if rules.select_by != "strike" and (
                rules.min_delta is not None or max_delta is not None
            ):
                delta = (
                    (rules.min_delta + max_delta) / 2
                    if rules.min_delta is not None and max_delta is not None
                    else (rules.min_delta if max_delta is None else 0.9 * max_delta)
                )
            otm = rules.min_otm if rules.select_by != "delta" or delta is None else None
            width = rules.min_width or rules.max_width
            wing_cash = (
                100 * width
                if width
                and mode.family in {"credit", "debit", "iron_condor", "iron_butterfly"}
                else None
            )
            targets.extend(
                StrikeTarget(
                    today + timedelta(days=low),
                    today + timedelta(days=high),
                    right,
                    delta,
                    otm,
                    wing_cash,
                )
                for right in sides
            )
    merged = []
    for start, end in sorted(windows):
        first, last = today + timedelta(days=start), today + timedelta(days=end)
        if merged and (first - merged[-1][1]).days <= 1:
            merged[-1] = merged[-1][0], max(merged[-1][1], last)
        else:
            merged.append((first, last))
    return ChainFilter(
        merged[0][0],
        merged[-1][1],
        selection.min_strike,
        selection.max_strike,
        frozenset(rights),
        selection.series,
        tuple(merged) if len(merged) > 1 else (),
        tuple(dict.fromkeys(targets)),
        today,
    )


def rank_results(results, strategies):
    order = {mode: i for i, mode in enumerate(strategies)}
    rows = [
        row
        for result in results
        for evaluation in result.evaluations.values()
        for row in evaluation.candidates
    ]
    # Stable ties preserve explicit universe order. Larger scores take priority.
    rows.sort(key=lambda row: row.ranking, reverse=True)
    rows.sort(key=lambda row: (order[row.candidate.strategy], row.premium.currency))
    return tuple(rows)


class StrategyScanner:
    def __init__(
        self,
        resolve: Callable[[str], ScanInstrument],
        create_collection: Callable[[ScanConfig, Callable[[], None]], OptionChainScan],
        history: Callable[[ScanInstrument, datetime, ScanConfig], ResearchContext],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        create_margin=None,
    ):
        self.resolve = resolve
        self.create_collection = create_collection
        self.history = history
        self.clock = clock
        self.create_margin = create_margin or (
            lambda settings, _collector, check: MarginSession(
                settings, {}, check=check, clock=self.clock
            )
        )

    def scan(
        self,
        config: ScanConfig,
        *,
        on_progress=None,
        on_instrument=None,
        cancelled=None,
    ) -> ScanResult:
        results = []
        total = len(config.instruments)

        def check():
            if cancelled is not None and cancelled():
                raise ScanCancelled

        def progress(stage, instrument=None, strategy=None):
            if on_progress is not None:
                on_progress(Progress(stage, len(results), total, instrument, strategy))

        try:
            progress("resolving")
            resolved = resolve_universe(config.instruments, self.resolve, check)
            check()
            collector = self.create_collection(config, check)
            margin = (
                self.create_margin(config.margin, collector, check)
                if config.margin
                else None
            )
            for selection, instrument in resolved:
                progress("collecting", selection.key)
                check()
                try:
                    results.append(
                        self._scan_instrument(
                            config,
                            selection,
                            instrument,
                            collector,
                            margin,
                            check,
                            progress,
                        )
                    )
                except CollectionUnavailable as error:
                    results.append(
                        InstrumentResult(
                            instrument.underlying,
                            "unavailable",
                            None,
                            VolatilityContext(),
                            {},
                            (
                                CollectionAttempt(
                                    config.provider, "unavailable", (str(error),)
                                ),
                            ),
                        )
                    )
                if on_instrument is not None:
                    on_instrument(results[-1])
            check()
        except ScanCancelled:
            progress("cancelled")
            return ScanResult(
                "cancelled", tuple(results), rank_results(results, config.strategies)
            )
        progress("complete")
        return ScanResult(
            "complete", tuple(results), rank_results(results, config.strategies)
        )

    def _scan_instrument(
        self, config, selection, instrument, collector, margin, check, progress
    ):
        now = self.clock()
        require_aware(now)
        today = now.astimezone(instrument.timezone).date()
        filters = chain_filter(config, selection, today)
        collected = collector.collect(
            instrument.underlying,
            filters,
            provider=config.provider,
            fallback=config.fallback,
            as_of=now,
        )
        check()
        chain = collected.chain
        if chain is None:
            return InstrumentResult(
                instrument.underlying,
                collected.status,
                None,
                VolatilityContext(),
                {},
                collected.attempts,
            )
        context = self.history(instrument, chain.captured_at, config)
        context = replace(
            context, next_earnings=selection.next_earnings or context.next_earnings
        )
        if (
            context.reference_close is None
            and any(not MODES[mode].diagnostic for mode in config.strategies)
            and underlying_mark(chain)[0] is None
        ):
            provider = collector.providers.get(chain.provider)
            reference = getattr(provider, "underlying_reference_price", None)
            contract = next((q.contract for q in chain.quotes if two_sided(q)), None)
            if (
                reference is not None
                and contract is not None
                and len({c.strike_currency for c in chain.contracts}) == 1
            ):
                try:
                    spot = reference(contract, collector.deadline)
                except CollectionUnavailable:
                    spot = None
                if spot is not None:
                    chain = replace(chain, underlying_price=spot)
        engine = StrategyEngine(
            chain, chain.captured_at.astimezone(instrument.timezone).date(), context
        )
        evaluations = {}
        for mode in config.strategies:
            progress("evaluating", selection.key, mode)
            check()
            rules = config.rules_for(mode)
            if margin is None or MODES[mode].diagnostic:
                evaluations[mode] = engine.evaluate(mode, rules, check=check)
                continue
            shortlist = rules.limit
            if margin.config.mode != MarginMode.THEORETICAL:
                shortlist = margin.config.shortlist_per_strategy
                filters = margin.config.filters
                if (
                    filters.max_initial_capital is None
                    and filters.min_return_on_margin is None
                ):
                    shortlist = min(shortlist, rules.limit)
            evaluation = engine.evaluate(
                mode, replace(rules, limit=shortlist), check=check
            )
            if evaluation.candidates:
                progress("margin", selection.key, mode)
                with collector.deadline.pause():
                    evaluation = apply_margin(
                        evaluation, engine, rules.limit, margin, check
                    )
            evaluations[mode] = evaluation
        check()
        return InstrumentResult(
            instrument.underlying,
            collected.status,
            chain.captured_at,
            context.volatility,
            evaluations,
            collected.attempts,
        )


def apply_margin(evaluation, engine, limit, margin, check):
    counts = {}
    selected = []
    issues = list(evaluation.issues)
    for row in evaluation.candidates:
        check()
        currency = row.premium.currency
        if counts.get(currency, 0) >= limit:
            continue
        prices = tuple(
            leg_price(engine.quotes[leg.contract], leg.quantity, row.pricing)
            for leg in row.candidate.legs
        )
        if any(price is None or price <= 0 for price in prices):
            issues.append("A consistent positive execution price was unavailable")
            continue
        comparison = margin.compare(MarginOrder(row.candidate, prices), engine.today)
        if margin.passes_filters(comparison):
            counts[currency] = counts.get(currency, 0) + 1
            selected.append(replace(row, margin=comparison))
        else:
            issues.append(
                "Some candidates did not meet the margin filters or had unavailable estimates"
            )
    return replace(
        evaluation, candidates=tuple(selected), issues=tuple(dict.fromkeys(issues))
    )

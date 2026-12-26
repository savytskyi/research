"""Signal and outcome definitions and the arrays exchanged with the research engine."""

from collections.abc import Callable
from dataclasses import dataclass, field
import math

import numpy as np

from backend.analytics.events.reactions.study import StudyError

EVENT, STATE, FEATURE = "event", "state", "feature"
KINDS = (EVENT, STATE, FEATURE)
STRICT, RECONSTRUCTED = "strict", "reconstructed"
NEVER = np.iinfo(np.int64).max


class Unavailable(StudyError):
    """The requested history does not exist or lacks the evidence this mode requires."""


@dataclass(frozen=True)
class Param:
    name: str
    default: object
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple = ()

    @property
    def type(self):
        if self.choices:
            return "choice"
        if isinstance(self.default, str):
            return "string"
        return "integer" if isinstance(self.default, int) else "number"

    def parse(self, value):
        kind = self.type
        if kind in ("choice", "string"):
            if (
                not isinstance(value, str)
                or len(value) > 160
                or (self.choices and value not in self.choices)
            ):
                raise StudyError(f"Invalid {self.name}")
            return value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or (kind == "integer" and int(value) != value)
            or (self.minimum is not None and value < self.minimum)
            or (self.maximum is not None and value > self.maximum)
        ):
            raise StudyError(f"{self.name} is outside its supported range")
        return int(value) if kind == "integer" else float(value)

    def describe(self):
        return dict(
            name=self.name,
            type=self.type,
            default=self.default,
            minimum=self.minimum,
            maximum=self.maximum,
            choices=list(self.choices),
            description=self.description,
        )


def resolve_params(definition, raw):
    raw = raw or {}
    if not isinstance(raw, dict) or set(raw) - {p.name for p in definition.params}:
        raise StudyError(f"Unknown parameter for {definition.id}")
    return {p.name: p.parse(raw.get(p.name, p.default)) for p in definition.params}


@dataclass(frozen=True)
class Signal:
    """One registered measurement.

    ``evaluate(history, request)`` returns every observation of the requested range
    as one ``Observations`` batch. ``timeframes`` is empty when the source has its
    own clock, for example a publication calendar.
    """

    id: str
    kind: str
    category: str
    description: str
    evaluate: Callable
    params: tuple[Param, ...] = ()
    timeframes: tuple[str, ...] = ()
    instruments: tuple[str, ...] = ()  # empty means any instrument with the inputs
    unit: str = ""
    dependencies: tuple[str, ...] = ()
    availability: str = "Close of the last bar used"
    history: str = "Limited by the stored bars of the instrument"
    evaluation: tuple[str, ...] = ("historical", "current")
    version: int = 1

    def describe(self):
        return dict(
            id=self.id,
            kind=self.kind,
            category=self.category,
            description=self.description,
            output=dict(
                type={EVENT: "occurrence", STATE: "boolean", FEATURE: "number"}[
                    self.kind
                ],
                unit=self.unit,
            ),
            parameters=[p.describe() for p in self.params],
            timeframes=list(self.timeframes),
            instruments=list(self.instruments),
            dependencies=list(self.dependencies),
            availability=self.availability,
            history=self.history,
            evaluation=list(self.evaluation),
            version=self.version,
        )


@dataclass(frozen=True)
class Outcome:
    """One forward measurement: ``evaluate(history, anchors, request) -> OutcomeValues``."""

    id: str
    description: str
    evaluate: Callable
    params: tuple[Param, ...] = ()
    unit: str = ""
    requires_target: bool = False
    version: int = 1

    def describe(self):
        return dict(
            id=self.id,
            description=self.description,
            parameters=[p.describe() for p in self.params],
            unit=self.unit,
            requires_target=self.requires_target,
            version=self.version,
        )


@dataclass(frozen=True)
class Order:
    """One simulated fill request of a backtest.

    ``price`` is the bar price at which the order triggered: the open for ``market``,
    the stop level or a worse open for ``stop``, the target or a better open for
    ``limit``. ``bar`` indexes ``path``. ``terms`` holds the contract terms.
    """

    instrument: str
    kind: str
    side: int  # +1 buys, -1 sells
    quantity: float
    price: float
    time: int
    path: object
    bar: int
    terms: object
    params: dict


@dataclass(frozen=True)
class ExecutionModel:
    """How simulated orders fill: ``price(history, order)`` returns the fill price.

    None refuses an entry. An exit must fill.
    """

    id: str
    description: str
    price: Callable
    params: tuple[Param, ...] = ()
    version: int = 1

    def describe(self):
        return dict(
            id=self.id,
            description=self.description,
            parameters=[p.describe() for p in self.params],
            version=self.version,
        )


@dataclass(frozen=True)
class Request:
    """Resolved evaluation request. Times are UTC nanoseconds, ``end`` exclusive."""

    instrument: str
    timeframe: str | None
    params: dict
    start: int
    end: int
    horizon: str | None = None


@dataclass
class Observations:
    """A batch of source observations.

    ``event_time`` is the source instant (a bar close or a report period).
    ``available`` is the first instant at which every input was usable.
    ``computed`` is when the value could be calculated, at or after ``available``.
    ``expires`` ends the validity of each row, exclusively.
    ``value`` is 0 or 1 for events and states. NaN means unknown, never false.
    ``coverage`` optionally lists [start, end) spans in which the absence of an event
    is itself an observation. Dense event batches with a 0 row per bar omit it.
    ``targets`` optionally gives each event row an identity and original price:
    ``{"id": ..., "price": ..., ...}`` or None.
    """

    event_time: np.ndarray
    available: np.ndarray
    value: np.ndarray
    expires: np.ndarray | None = None
    computed: np.ndarray | None = None
    coverage: list | None = None
    targets: list | None = None
    provenance: dict = field(default_factory=dict)

    def validated(self, signal):
        """Check a batch before the engine trusts it, and order it by knowledge time."""

        def stamps(values, default=None):
            values = np.asarray(default if values is None else values)
            if values.size and values.dtype.kind not in "iu":
                raise StudyError(f"{signal.id} returned non-integer timestamps")
            return values.astype(np.int64)

        event_time, available = stamps(self.event_time), stamps(self.available)
        computed = stamps(self.computed, available)
        expires = stamps(self.expires, np.full(len(event_time), NEVER))
        value = np.asarray(self.value, float)
        count = len(event_time)
        if any(len(row) != count for row in (available, computed, expires, value)) or (
            self.targets is not None and len(self.targets) != count
        ):
            raise StudyError(f"{signal.id} returned columns of different lengths")
        if (available < event_time).any() or (computed < available).any():
            raise StudyError(f"{signal.id} claims a value before it was available")
        value = np.where(np.isfinite(value), value, np.nan)
        if (
            signal.kind != FEATURE
            and not np.isin(value[~np.isnan(value)], (0, 1)).all()
        ):
            raise StudyError(f"{signal.id} must return 0, 1 or NaN")
        order = np.lexsort((event_time, computed))
        return Observations(
            event_time[order],
            available[order],
            value[order],
            expires[order],
            computed[order],
            self.coverage,
            [self.targets[i] for i in order] if self.targets is not None else None,
            self.provenance,
        )


@dataclass(frozen=True)
class Anchors:
    """Research instants with their frozen reference and first executable prices.

    ``path`` holds the forward price bars. ``entry`` indexes the first path bar that
    starts at or after each instant, or -1. Prices are raw quotes of the contract
    held at entry. ``targets`` are copies made when the event was observed.
    """

    time: np.ndarray
    reference: np.ndarray
    reference_time: np.ndarray
    entry: np.ndarray
    entry_price: np.ndarray
    entry_time: np.ndarray
    path: object
    targets: list
    sign: int

    def __len__(self):
        return len(self.time)


@dataclass
class OutcomeValues:
    """Values with the instant each became known and a reason for every missing one."""

    value: np.ndarray
    resolved: np.ndarray
    reason: np.ndarray

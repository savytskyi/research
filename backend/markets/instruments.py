"""Load the immutable exchange terms shared by collectors, analytics and charts."""

from dataclasses import dataclass
from datetime import time
from importlib.resources import files
import json
from types import MappingProxyType


GLOBEX_ROLLOVER_HOUR_ET = 18


@dataclass(frozen=True)
class FuturesOptions:
    monthly_class: str
    last_trade_et: time
    tick_size: float | None = None
    weekly_patterns: tuple[str, ...] = ()
    other_classes: tuple[str, ...] = ()
    class_cutoffs_et: tuple[tuple[str, time], ...] = ()
    exercise_style: str = "american"
    class_exercise_styles: tuple[tuple[str, str], ...] = ()
    settlement: str = "physical"
    deliverable: str = "one-underlying-futures-contract"

    def exercise_style_of(self, series):
        if series not in self.series:
            return None
        return dict(self.class_exercise_styles).get(series, self.exercise_style)

    @property
    def series(self):
        return frozenset(
            (self.monthly_class, *self.other_classes)
            + tuple(series for series, _ in self.class_cutoffs_et)
            + tuple(
                pattern.replace("#", str(number))
                for pattern in self.weekly_patterns
                for number in range(1, 6)
            )
        )


@dataclass(frozen=True)
class FutureSpec:
    name: str
    exchange: str
    multiplier: float
    quote_unit: str
    tick_size: float
    currency: str = "USD"
    price_magnifier: int = 1
    calendar: str | None = None
    rollover_hour_et: int = GLOBEX_ROLLOVER_HOUR_ET
    session_close_et: time | None = None
    options: FuturesOptions | None = None

    @property
    def session_calendar(self):
        return self.calendar or self.exchange


@dataclass(frozen=True)
class IndexOptionSpec:
    exchange: str
    previous_close_et: time | None
    multiplier: int = 100
    currency: str = "USD"
    quote_unit: str = "index points"
    exercise_style: str = "european"
    settlement: str = "cash"
    tick_size: float | None = None  # Premium and class can determine the increment.

    @property
    def deliverable(self):
        return (
            "opening-settlement-value"
            if self.previous_close_et
            else "closing-settlement-value"
        )


def _future(values, sessions):
    fields = dict(values)
    session = sessions.get(fields.pop("session", None), {})
    for key in ("calendar", "rollover_hour_et"):
        if key in session:
            fields.setdefault(key, session[key])
    close = session.get("session_close_et")
    if close:
        fields["session_close_et"] = time.fromisoformat(close)
    if options := fields.get("options"):
        fields["options"] = FuturesOptions(
            **{
                **options,
                "last_trade_et": time.fromisoformat(
                    options.get("last_trade_et") or close or session["settlement_et"]
                ),
                "weekly_patterns": tuple(options.get("weekly_patterns", ())),
                "other_classes": tuple(options.get("other_classes", ())),
                "class_cutoffs_et": tuple(
                    (series, time.fromisoformat(cutoff))
                    for series, cutoff in options.get("class_cutoffs_et", {}).items()
                ),
                "class_exercise_styles": tuple(
                    options.get("class_exercise_styles", {}).items()
                ),
            }
        )
    return FutureSpec(**fields)


_data = json.loads(files(__package__).joinpath("instrument_specs.json").read_text())
NYMEX_ENERGY_CLOSE = time.fromisoformat(
    _data["sessions"]["cme_energy"]["settlement_et"]
)
FUTURES = MappingProxyType(
    {
        root: _future(values, _data["sessions"])
        for root, values in _data["futures"].items()
    }
)
INDEX_OPTIONS = MappingProxyType(
    {
        series: IndexOptionSpec(
            **{
                **values,
                "previous_close_et": time.fromisoformat(close)
                if (close := values["previous_close_et"])
                else None,
            }
        )
        for series, values in _data["index_options"].items()
    }
)


def future_options(symbol):
    spec = FUTURES.get(symbol)
    return spec.options if spec else None


def futures_multiplier_conflict(symbol, multiplier):
    spec = FUTURES.get(symbol)
    return multiplier_conflict(multiplier, spec.multiplier) if spec else None


def futures_option_multiplier(symbol, trading_class):
    spec = FUTURES.get(symbol)
    if spec and spec.options and trading_class in spec.options.series:
        return spec.multiplier
    return None


def multiplier_conflict(multiplier, expected):
    if expected is not None and multiplier not in (None, ""):
        submitted = float(multiplier)
        if submitted != expected:
            return f"Multiplier {submitted} conflicts with the reviewed contract size ({expected:g})"
    return None

"""Typed scan settings and the native strategy inventory."""

from dataclasses import dataclass, fields, replace
from enum import StrEnum
from math import isfinite
from types import MappingProxyType
from typing import Literal


class Pricing(StrEnum):
    MIDPOINT = "midpoint"
    NATURAL = "bid_ask"


class VolatilityRegime(StrEnum):
    LOW = "low_iv"
    MID = "mid_iv"
    HIGH = "high_iv"


@dataclass(frozen=True)
class StrategyRules:
    """Ratios are fractions. Cash caps are per structure in cash_currency.

    Wing width is expressed in 100-multiplier equivalents (e.g. 5 means
    500 settlement currency units of strike difference per contract).
    """

    min_dte: int = 25
    max_dte: int = 45
    far_min_dte: int | None = None
    far_max_dte: int | None = None
    limit: int = 2
    size: int = 1
    ratio: int = 2
    pricing: Pricing = Pricing.MIDPOINT
    premium_side: Literal["credit", "debit"] | None = None
    cash_currency: str = "USD"
    min_credit: float | None = None
    max_debit: float | None = None
    max_loss: float | None = None
    min_return_on_risk: float | None = None
    min_credit_on_width: float | None = None
    min_debit_roi: float | None = None
    max_gross_width: float | None = None
    min_expiry_ratio: float | None = None
    min_credit_on_loss: float | None = None
    ma_tolerance: float = 0.05
    recent_high_discount: float = 0.05
    projected_band_move: float = 0.80
    min_projected_roi: float | None = None
    min_width: float | None = None
    max_width: float | None = None
    min_delta: float | None = None
    max_delta: float | None = None
    max_far_delta: float | None = None
    min_otm: float | None = None
    require_otm: bool = False
    select_by: Literal["delta", "strike", "both", "either"] = "delta"
    max_strike_below: float | None = None
    max_strike_above: float | None = None
    max_bullish_center: float | None = None
    min_strangle_width: float | None = None
    max_strangle_width: float | None = None
    min_credit_fraction: float | None = None
    max_debit_fraction: float | None = None
    min_leg_credit: float | None = None
    min_breakeven_move: float | None = None
    max_breakeven_move: float | None = None
    min_price_ratio: float | None = None
    max_price_ratio: float | None = None
    min_near_iv: float | None = None
    min_far_iv: float | None = None
    max_far_iv: float | None = None
    min_iv_rank: float | None = None
    max_iv_rank: float | None = None
    min_iv_percentile: float | None = None
    max_iv_percentile: float | None = None
    min_realized_volatility: float | None = None
    max_realized_volatility: float | None = None
    max_spread_fraction: float | None = None
    min_volume: int | None = None
    min_open_interest: int | None = None
    max_quote_age_seconds: int | None = None
    live_only: bool = False
    require_natural_sign: bool = False
    move_percentile: float | None = None
    move_buffer: float = 1.0
    history_min_samples: int = 20
    max_band_tightness: float | None = None
    aggressive_delta: float | None = None
    risky_ma_distance: float = 0.02
    use_technical_filters: bool = True
    require_history: bool = False
    avoid_earnings: bool = False
    earnings_buffer_days: int = 14
    min_price_edge: float = 0.05
    min_relative_price_edge: float = 0.02
    round_trip_cost: float = 2

    def __post_init__(self):
        if self.pricing not in tuple(Pricing) or self.premium_side not in (
            None,
            "credit",
            "debit",
        ):
            raise ValueError("Invalid premium or pricing convention")
        if self.select_by not in ("delta", "strike", "both", "either"):
            raise ValueError("Invalid strike selection policy")
        if (
            not isinstance(self.cash_currency, str)
            or len(self.cash_currency) != 3
            or not self.cash_currency.isascii()
            or not self.cash_currency.isalpha()
            or not self.cash_currency.isupper()
        ):
            raise ValueError("Cash thresholds require an uppercase currency code")
        required_integers = {
            "min_dte",
            "max_dte",
            "size",
            "limit",
            "ratio",
            "earnings_buffer_days",
            "history_min_samples",
        }
        optional_integers = {
            "far_min_dte",
            "far_max_dte",
            "min_volume",
            "min_open_interest",
            "max_quote_age_seconds",
        }
        booleans = {
            "require_otm",
            "live_only",
            "require_natural_sign",
            "require_history",
            "use_technical_filters",
            "avoid_earnings",
        }
        for field in fields(self):
            name, value = field.name, getattr(self, field.name)
            if name in booleans:
                if type(value) is not bool:
                    raise ValueError(f"{name} must be a boolean")
            elif name in required_integers or (
                name in optional_integers and value is not None
            ):
                if type(value) is not int or value < 0:
                    raise ValueError(f"{name} must be a nonnegative integer")
            elif (
                name not in {"pricing", "premium_side", "cash_currency", "select_by"}
                and value is not None
            ):
                if (
                    type(value) not in (int, float)
                    or not isfinite(value)
                    or (value < 0 and name != "min_otm")
                ):
                    raise ValueError(f"{name} is outside its numeric range")
                if ("delta" in name and value > 1) or (
                    ("percentile" in name or "iv_rank" in name) and value > 100
                ):
                    raise ValueError(f"{name} is outside its valid range")
        if (
            min(self.limit, self.size, self.min_dte, self.history_min_samples) < 1
            or self.ratio < 2
        ):
            raise ValueError(
                "Use positive limits, sizes and DTE, and a ratio of at least two"
            )
        if self.max_dte > 3650 or (
            self.far_max_dte is not None and self.far_max_dte > 3650
        ):
            raise ValueError("Expiration window exceeds ten years")
        if (self.far_min_dte is None) != (self.far_max_dte is None):
            raise ValueError("Supply both far expiration bounds")
        if self.far_min_dte is not None and self.far_min_dte <= self.min_dte:
            raise ValueError(
                "Far expiration window must start after the first near expiration"
            )
        if self.max_quote_age_seconds == 0:
            raise ValueError("Quote age limit must be positive")
        for low, high in (
            ("min_dte", "max_dte"),
            ("far_min_dte", "far_max_dte"),
            ("min_width", "max_width"),
            ("min_delta", "max_delta"),
            ("min_price_ratio", "max_price_ratio"),
            ("min_far_iv", "max_far_iv"),
            ("min_strangle_width", "max_strangle_width"),
            ("min_breakeven_move", "max_breakeven_move"),
            ("min_iv_rank", "max_iv_rank"),
            ("min_iv_percentile", "max_iv_percentile"),
            ("min_realized_volatility", "max_realized_volatility"),
        ):
            a, b = getattr(self, low), getattr(self, high)
            if a is not None and b is not None and a > b:
                raise ValueError(f"{low} exceeds {high}")
        for name in (
            "move_buffer",
            "ma_tolerance",
            "recent_high_discount",
            "projected_band_move",
            "risky_ma_distance",
            "min_price_edge",
            "min_relative_price_edge",
            "round_trip_cost",
        ):
            if getattr(self, name) is None:
                raise ValueError(f"{name} requires a value")


@dataclass(frozen=True)
class Mode:
    family: str
    rules: StrategyRules
    right: Literal["C", "P"] | None = None
    diagnostic: bool = False


def inventory():
    modes = {}

    def add(family, sides=False, diagnostic=False, **settings):
        rules = StrategyRules(**settings)
        if sides:
            for suffix, right in (("call", "C"), ("put", "P")):
                modes[f"{family}_{suffix}"] = Mode(family, rules, right)
        else:
            modes[family] = Mode(family, rules, diagnostic=diagnostic)

    credit = dict(premium_side="credit")
    debit = dict(premium_side="debit")
    wings = dict(min_width=15, max_width=23)
    directional = dict(min_otm=0.20)
    short_atm = dict(max_strike_below=0.02, max_strike_above=0.07)
    long_atm = dict(max_strike_below=0.05, max_strike_above=0.05)
    long_window = dict(min_dte=46, max_dte=90)
    long_volatility_window = dict(min_dte=45, max_dte=120)
    calendar = dict(min_dte=30, max_dte=45, far_min_dte=150, far_max_dte=250)
    two_expiries = dict(far_min_dte=46, far_max_dte=90)
    add(
        "naked",
        True,
        **credit,
        **directional,
        max_delta=0.30,
        require_otm=True,
        min_credit=50,
        aggressive_delta=0.50,
    )
    add(
        "long",
        True,
        **debit,
        **long_window,
        min_delta=0.15,
        max_delta=0.70,
        min_otm=0.10,
        max_debit_fraction=0.10,
        min_projected_roi=1,
    )
    add(
        "credit",
        True,
        **credit,
        **wings,
        **directional,
        min_credit=150,
        max_delta=0.25,
        aggressive_delta=0.40,
        max_gross_width=2000,
        min_credit_on_width=0.30,
    )
    add(
        "debit",
        True,
        **debit,
        **directional,
        min_width=5,
        max_width=23,
        max_delta=0.50,
        max_debit=300,
        max_gross_width=2000,
        min_debit_roi=2.5,
        min_projected_roi=2.5,
    )
    add(
        "short_straddle",
        **credit,
        **short_atm,
        min_credit_fraction=0.20,
        min_breakeven_move=0.20,
        require_natural_sign=True,
    )
    add(
        "long_straddle",
        **debit,
        **long_volatility_window,
        **long_atm,
        # The legacy 10% reference move / debit > 1.25 imposes an 8% cap.
        max_debit_fraction=0.08,
        max_breakeven_move=0.20,
        move_percentile=60,
        move_buffer=1.25,
    )
    add(
        "short_strangle",
        **credit,
        min_delta=0.22,
        max_delta=0.50,
        min_credit=200,
        min_leg_credit=100,
        min_strangle_width=0.20,
    )
    add(
        "long_strangle",
        **debit,
        **long_volatility_window,
        min_delta=0.10,
        max_delta=0.49,
        max_strangle_width=0.10,
        max_debit_fraction=0.15,
        move_percentile=60,
        move_buffer=1.25,
    )
    add(
        "iron_condor",
        **credit,
        **wings,
        max_delta=0.25,
        min_otm=0.20,
        min_credit=250,
        max_gross_width=2000,
        min_credit_on_width=0.35,
        max_bullish_center=0.05,
        move_percentile=50,
        require_natural_sign=True,
    )
    add(
        "iron_butterfly",
        **credit,
        **wings,
        **short_atm,
        min_credit=250,
        max_gross_width=2000,
        min_credit_on_width=0.80,
        move_percentile=50,
        require_natural_sign=True,
    )
    add(
        "ratio_spread",
        True,
        **credit,
        **directional,
        min_width=5,
        max_width=23,
        max_delta=0.45,
        min_credit=150,
        require_natural_sign=True,
    )
    add(
        "ratio_backspread",
        True,
        **credit,
        min_dte=45,
        max_dte=160,
        min_otm=-0.15,
        min_width=2,
        max_width=23,
        max_delta=0.65,
        min_credit=30,
        min_credit_fraction=0.01,
        max_gross_width=2000,
        min_credit_on_width=0.05,
        min_credit_on_loss=0.15,
        require_natural_sign=True,
        move_percentile=60,
        move_buffer=1.10,
    )
    add(
        "butterfly",
        True,
        **long_atm,
        min_width=5,
        max_width=20,
        max_debit=500,
        max_loss=2000,
        min_return_on_risk=3,
    )
    add(
        "short_butterfly",
        True,
        **credit,
        **long_atm,
        min_width=5,
        max_width=20,
        min_credit=100,
        max_gross_width=2000,
        min_return_on_risk=0.25,
        max_band_tightness=0.02,
    )
    add(
        "calendar",
        True,
        **debit,
        **calendar,
        min_otm=0.13,
        max_debit=1500,
        max_price_ratio=3,
    )
    add(
        "double_calendar",
        **debit,
        **calendar,
        min_otm=0.13,
        max_debit=2500,
        max_price_ratio=2.5,
    )
    add(
        "ratio_calendar",
        True,
        **credit,
        **calendar,
        min_credit=1000,
        max_price_ratio=1.9,
    )
    add(
        "reverse_calendar",
        True,
        **credit,
        **calendar,
        min_otm=0,
        min_price_ratio=2,
        min_near_iv=0.80,
        min_far_iv=0.80,
        min_credit=150,
    )
    add(
        "diagonal",
        True,
        **debit,
        **calendar,
        max_strike_below=0.10,
        max_strike_above=0.20,
        max_price_ratio=1.9,
        min_expiry_ratio=2.2,
        min_near_iv=0.70,
        max_far_iv=0.60,
    )
    add(
        "calendar_straddle",
        **debit,
        **two_expiries,
        **short_atm,
        max_debit=500,
        max_price_ratio=1.5,
    )
    add(
        "diagonal_butterfly",
        **credit,
        **two_expiries,
        **short_atm,
        max_far_delta=0.49,
        min_price_ratio=1.5,
        min_credit_on_width=1,
    )
    add(
        "overpriced_options",
        diagnostic=True,
        min_dte=25,
        max_dte=120,
        pricing=Pricing.NATURAL,
        max_spread_fraction=0.35,
        min_width=1,
        max_width=20,
    )
    add("put_call_ratio", diagnostic=True, min_dte=25, max_dte=120)
    return MappingProxyType(modes)


MODES = inventory()
DEFAULT_MODES = (
    "naked_put",
    "credit_put",
    "credit_call",
    "naked_call",
    "short_strangle",
    "short_straddle",
    "iron_condor",
    "overpriced_options",
    "long_strangle",
    "long_straddle",
    "debit_call",
    "debit_put",
)


def strategy_rules(
    mode: str, *, regime: VolatilityRegime = VolatilityRegime.MID, **overrides
) -> StrategyRules:
    """Build validated overrides without replacing unspecified mode defaults."""
    selected = MODES.get(mode)
    if selected is None:
        raise ValueError(f"Unknown strategy mode {mode}")
    regime = VolatilityRegime(regime)
    adjusted = {
        ("credit", VolatilityRegime.LOW): 0.25,
        ("iron_condor", VolatilityRegime.LOW): 0.30,
        ("iron_condor", VolatilityRegime.HIGH): 0.40,
    }.get((selected.family, regime))
    if adjusted is not None:
        overrides.setdefault("min_credit_on_width", adjusted)
    rules = replace(selected.rules, **overrides)
    if (rules.far_min_dte is None) != (selected.rules.far_min_dte is None):
        raise ValueError("The mode determines whether a far expiration is needed")
    return rules

"""Point-in-time context consumed by the pure evaluators."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from statistics import mean, pstdev

from backend.common.stats import midpoint_percentile

from ..domain import Underlying
from ..volatility.observations import VolatilitySeries
from .economics import expiration_value


@dataclass(frozen=True)
class VolatilityContext:
    series: VolatilitySeries | None = None
    status: str = "missing"
    iv: float | None = None
    rank: float | None = None
    percentile: float | None = None
    realized: float | None = None
    observations: int = 0
    iv_session: date | None = None
    realized_underlying: Underlying | None = None
    realized_returns: int | None = None
    implied_minus_realized_variance: float | None = None
    shorter_ranking: dict | None = None


@dataclass(frozen=True)
class ResearchContext:
    volatility: VolatilityContext = VolatilityContext()
    closes: tuple[tuple[date, float], ...] = ()
    next_earnings: date | None = None
    reference_close: tuple[date, float] | None = None


class HistoricalSignals:
    """Cache same-horizon close moves across all candidates in an evaluation."""

    def __init__(self, closes, as_of):
        self.closes = sorted(
            {
                day: value for day, value in closes if day < as_of and isfinite(value)
            }.items()
        )
        self.days = [day for day, _ in self.closes]
        self.moves = {}

    def move_percentile(self, dte, move, minimum):
        if dte not in self.moves:
            observations = []
            for j, (day, close) in enumerate(self.closes):
                i = bisect_right(self.days, day - timedelta(days=dte)) - 1
                if i < 0 or (day - self.days[i]).days > dte + 4:
                    continue
                start = self.closes[i][1]
                if start:
                    observations.append(abs((close - start) / start))
            self.moves[dte] = sorted(observations)
        sample = self.moves[dte]
        return midpoint_percentile(move, sample, minimum, ordered=True)

    def bands(self):
        prices = [value for _, value in self.closes[-20:]]
        if len(prices) != 20:
            return None
        center = mean(prices)
        half = 2 * pstdev(prices)
        return center, center - half, center + half


def chart_filter(mode, shape, spot, cash, risk, signals, bands):
    """Apply the legacy technical setup when comparable daily history is present."""
    family, rules = mode.family, mode.rules
    if not rules.use_technical_filters:
        return True, None
    if bands is None or spot is None or spot <= 0:
        return not rules.require_history, None
    center, lower, upper = bands
    current = float(spot)
    bottom_mid, top_mid = (center + lower) / 2, (center + upper) / 2
    contracts = [leg.contract for leg in shape.legs]
    strikes = [float(c.strike) for c in contracts]
    low, high = min(strikes), max(strikes)
    if family in {"long", "debit"} and risk.kind == "expiration":
        recent = [value for _, value in signals.closes[-10:]]
        recent_high = max(recent)
        if family == "long" and mode.right == "C":
            target = recent_high * (1 - rules.recent_high_discount)
            accepted = current < min(target, center * (1 + rules.ma_tolerance))
        elif family == "long":
            target = top_mid
            accepted = current > max(upper, recent_high) * (1 - rules.ma_tolerance)
        elif mode.right == "C":
            target = current + (upper - center) * rules.projected_band_move
            accepted = current < top_mid and high < min(
                upper, max(v for _, v in signals.closes[-60:])
            )
        else:
            target = center
            accepted = current > upper
        projected = (
            (cash + expiration_value(shape.legs, target)) / -cash if cash < 0 else None
        )
        return accepted and (
            rules.min_projected_roi is None
            or projected is not None
            and projected >= rules.min_projected_roi
        ), projected
    if family == "short_strangle":
        return low < bottom_mid < current < top_mid < high, None
    if family == "iron_condor":
        shorts = [float(leg.contract.strike) for leg in shape.legs if leg.quantity < 0]
        return lower < current < upper and min(shorts) < lower and max(
            shorts
        ) > upper, None
    if family == "iron_butterfly":
        return lower < current < upper and bottom_mid < low <= high < top_mid, None
    if family == "ratio_spread":
        if mode.right == "C":
            return current > top_mid and high > max(
                v for _, v in signals.closes[-60:]
            ), None
        return current < center and low < min(v for _, v in signals.closes[-60:]), None
    if family == "ratio_backspread":
        return (current < top_mid if mode.right == "C" else current > top_mid), None
    if family == "ratio_calendar":
        strike = strikes[0]
        return (strike > top_mid if mode.right == "C" else strike < bottom_mid), None
    if family == "short_butterfly":
        roots = risk.breakevens
        return (
            bottom_mid < low <= high < top_mid
            and len(roots) == 2
            and bottom_mid < roots[0] <= roots[1] < top_mid
            and (
                rules.max_band_tightness is None
                or (upper - lower) / current < rules.max_band_tightness
            )
        ), None
    if family == "butterfly":
        return low < bottom_mid and high > top_mid and all(
            cash + expiration_value(shape.legs, level) > 0
            for level in (bottom_mid, top_mid)
        ), None
    return True, None

"""Deterministic per-observation statistics. No look-ahead, no filling, no resampling.

Every statistic for period t uses only observations dated before t (the current
value is compared against them, never included). Values come from one vintage
(the catalog's current revisions), so the latest value and its comparison
periods are as simultaneously published as the source allows.

All periods of a series are computed in one pass when the series is loaded:
trailing windows slide forward over sorted lists, and seasonal comparisons
gather prior-year anchors through precomputed index arrays.
"""

from bisect import bisect_left, insort
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
import math

import numpy as np

from backend.common.seasonal_dates import shift_year, weekly_anniversary
from backend.common.stats import midpoint_percentile, quantile
from backend.markets.energy.time import shift

PERIODS_PER_YEAR = {
    "daily": 252,
    "weekly": 52,
    "monthly": 12,
    "quarterly": 4,
    "annual": 1,
}
IQR_SCALE = 1.349  # IQR -> standard deviation under normality
SEASONAL_SAMPLE_MIN = {"weekly": 15, "monthly": 6}


@dataclass(frozen=True)
class Point:
    period: str
    value: float | None
    revision_id: int | None = None
    recorded_at: str | None = None
    raw_sha256: str | None = None


def normal_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def z_score_to_rarity(z):
    """Two-sided share of a normal distribution less extreme than |z|, 0-100."""
    return None if z is None else (2 * normal_cdf(abs(z)) - 1) * 100


def period_end(period, frequency):
    d = date.fromisoformat(period[:10])
    if frequency == "monthly":
        return d.replace(day=monthrange(d.year, d.month)[1])
    if frequency == "quarterly":
        month = ((d.month - 1) // 3 + 1) * 3
        return d.replace(month=month, day=monthrange(d.year, month)[1])
    if frequency == "annual":
        return d.replace(month=12, day=31)
    return d


def years_before(d, years):
    whole = int(years)
    result = shift_year(d, whole)
    return result - timedelta(days=round((years - whole) * 365.25))


def months_before(d, months):
    """Same day n calendar months earlier, clamped to the month's last day (31 Mar -> 28/29 Feb)."""
    year, month = divmod(d.year * 12 + d.month - 1 - months, 12)
    month += 1
    return date(year, month, min(d.day, monthrange(year, month)[1]))


def _clean(x):
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _sliding(values, starts, *, absolute=False):
    """Trailing-window statistics of values[start_i:i] for every i (NaN values skipped).

    starts must be non-decreasing. Returns per-i (count, mean, sd, median, q25, q75,
    percentile of values[i], percentile of |values[i]| among |window|).
    """
    n = len(values)
    out = {
        k: [None] * n
        for k in ("count", "mean", "sd", "median", "q25", "q75", "pct", "abs_pct")
    }
    window, abs_window = [], []
    shift_ = next(
        (float(v) for v in values if not math.isnan(v)), 0.0
    )  # recentre running sums
    total = squares = 0.0
    lo = hi = 0
    for i in range(n):
        start = starts[i]
        while hi < i:
            x = values[hi]
            if not math.isnan(x):
                insort(window, x)
                if absolute:
                    insort(abs_window, abs(x))
                total += x - shift_
                squares += (x - shift_) ** 2
            hi += 1
        while lo < min(start, i):
            x = values[lo]
            if not math.isnan(x):
                del window[bisect_left(window, x)]
                if absolute:
                    del abs_window[bisect_left(abs_window, abs(x))]
                total -= x - shift_
                squares -= (x - shift_) ** 2
            lo += 1
        m = len(window)
        out["count"][i] = m
        if not m:
            continue
        mean = total / m
        out["mean"][i] = mean + shift_
        # The running sums keep rounding residue of values that left the window.
        out["sd"][i] = (
            math.sqrt(max(squares / m - mean * mean, 0.0) * m / (m - 1))
            if window[0] != window[-1]
            else 0.0
        )
        out["median"][i] = quantile(window, 0.5)
        out["q25"][i], out["q75"][i] = quantile(window, 0.25), quantile(window, 0.75)
        x = values[i]
        if not math.isnan(x):
            out["pct"][i] = midpoint_percentile(x, window, ordered=True)
            if absolute:
                out["abs_pct"][i] = midpoint_percentile(
                    abs(x), abs_window, ordered=True
                )
    return out


class SeriesStats:
    """Prepared arrays for one series and the statistics of any of its observations."""

    def __init__(
        self,
        points,
        frequency,
        window,
        *,
        irregular=False,
        cot=False,
        percentile_years=None,
        breaks=frozenset(),
    ):
        self.frequency = frequency
        self.irregular = irregular
        self.window = window
        self.percentile_years = percentile_years
        self.breaks = breaks
        self.points = [
            p for p in points if p.value is not None and math.isfinite(p.value)
        ]
        self.missing = {p.period[:10] for p in points if p.value is None}
        self.dates = [p.period[:10] for p in self.points]
        self.ords = np.array(
            [date.fromisoformat(d).toordinal() for d in self.dates], dtype=np.int64
        )
        self.values = np.array([p.value for p in self.points], dtype=float)
        self.index = {d: i for i, d in enumerate(self.dates)}
        self.cot_weeks = (
            {(o - 1) // 7: i for i, o in enumerate(self.ords)} if cot else {}
        )
        self.prev = [self._previous(i) for i in range(len(self.points))]
        self.changes = np.array(
            [
                self.values[i] - self.values[j] if j is not None else np.nan
                for i, (j, _) in enumerate(self.prev)
            ],
            dtype=float,
        )
        self._years = {}
        self._weekly_anchors = {}
        self._windows = {}
        self._level = self._distribution(self.values, percentile_years)
        self._change = self._distribution(self.changes, None, absolute=True)
        self._seasonal = (
            self._seasonal_arrays() if frequency in ("weekly", "monthly") else None
        )

    # ---------------------------------------------------------------- lookups
    def _previous(self, i):
        """(index of previous comparable observation, reason when there is none)."""
        if i == 0:
            return None, "no earlier observation"
        if self.dates[i] in self.breaks:
            return (
                None,
                "contract roll since the previous observation; levels across a roll are not comparable",
            )
        if self.cot_weeks and self.dates[i] >= "2026-12-14":
            if (self.ords[i] - 1) // 7 - (self.ords[i - 1] - 1) // 7 != 1:
                return None, "previous reporting week missing"
            return i - 1, None
        tolerance = self.window["previous_tolerance_days"]
        if tolerance:
            gap = int(self.ords[i] - self.ords[i - 1])
            return (
                (i - 1, None)
                if gap <= tolerance
                else (
                    None,
                    f"previous observation {self.dates[i - 1]} is {gap} days earlier (limit {tolerance})",
                )
            )
        expected = shift(self.dates[i], self.frequency, -1)
        if expected in self.index:
            return self.index[expected], None
        if expected in self.missing:
            return None, f"previous period {expected} has no reported value"
        return (
            None,
            f"previous period {expected} is absent (nearest earlier: {self.dates[i - 1]})",
        )

    def lookup(self, target, tolerance):
        """Index of the observation at target, or the latest one at most tolerance days before it."""
        if target is None:
            return None
        if not tolerance:
            return self.index.get(target)
        t = date.fromisoformat(target).toordinal()
        j = bisect_left(self.ords, t + 1) - 1
        return j if j >= 0 and t - self.ords[j] <= tolerance else None

    def _nearest(self, targets, tolerance):
        """Vectorized lookup for target ordinals: index or -1."""
        j = np.searchsorted(self.ords, targets, side="right") - 1
        ok = (j >= 0) & (targets - self.ords[np.maximum(j, 0)] <= tolerance)
        indices = np.where(ok, j, -1)
        if self.cot_weeks:
            for i, d in enumerate(self.dates):
                if d >= "2026-12-14":
                    indices[i] = self.cot_weeks.get((targets[i] - 1) // 7, -1)
        return indices

    def year_index(self, n):
        """Index of the same period n years earlier for every observation (-1 when absent)."""
        if n not in self._years:
            tol = self.window["lookup_tolerance_days"]
            if self.frequency == "daily":
                targets = np.array(
                    [
                        years_before(date.fromisoformat(d), n).toordinal()
                        for d in self.dates
                    ],
                    dtype=np.int64,
                )
                self._years[n] = self._nearest(targets, tol)
            elif self.frequency == "weekly":
                # Year-over-year changes retain the documented 52-week lag.
                self._years[n] = self._nearest(self.ords - 364 * n, tol)
            else:  # calendar periods start on day 1: replace the year exactly
                self._years[n] = np.array(
                    [
                        self.index.get(f"{int(d[:4]) - n:04d}{d[4:]}", -1)
                        for d in self.dates
                    ]
                )
        return self._years[n]

    def seasonal_targets(self, years):
        if years not in self._weekly_anchors:
            self._weekly_anchors[years] = np.array(
                [
                    weekly_anniversary(date.fromisoformat(d), years).toordinal()
                    for d in self.dates
                ],
                dtype=np.int64,
            )
        return self._weekly_anchors[years]

    def seasonal_index(self, years):
        if self.frequency == "weekly":
            return self._nearest(
                self.seasonal_targets(years), self.window["lookup_tolerance_days"]
            )
        return self.year_index(years)

    def at_offset(self, i, kind, n=1):
        """Index of the comparison observation n units before i: 'week', 'month' or 'year'."""
        d = self.dates[i]
        tol = self.window["lookup_tolerance_days"]
        if self.cot_weeks and d >= "2026-12-14" and kind in ("week", "month"):
            lag = n if kind == "week" else n * 4
            return self.cot_weeks.get((self.ords[i] - 1) // 7 - lag)
        if kind == "year":
            j = int(self.year_index(n)[i])
            return None if j < 0 else j
        if kind == "week":
            if self.frequency == "weekly":
                return (
                    self.prev[i][0]
                    if n == 1
                    else self.lookup(
                        (date.fromisoformat(d) - timedelta(days=7 * n)).isoformat(), tol
                    )
                )
            if self.frequency == "daily":
                return self.lookup(
                    (date.fromisoformat(d) - timedelta(days=7 * n)).isoformat(), tol
                )
            return None
        if kind == "month":
            if self.frequency == "monthly":
                return (
                    self.prev[i][0]
                    if n == 1
                    else self.lookup(shift(d, "monthly", -n), 0)
                )
            if self.frequency == "weekly":
                return self.lookup(
                    (date.fromisoformat(d) - timedelta(days=28 * n)).isoformat(), tol
                )
            if self.frequency == "daily":
                return self.lookup(
                    months_before(date.fromisoformat(d), n).isoformat(), tol
                )
            return None
        raise ValueError(kind)

    # --------------------------------------------------------------- windows
    def _window_bounds(self, years):
        """Per-observation window starts and (start index, None) or (None, reason) availability."""
        if years in self._windows:
            return self._windows[years]
        n = len(self.dates)
        if self.frequency == "annual":  # all prior history
            minimum = self.window["min_count"]
            starts = [0] * n
            bounds = [
                (0, None)
                if i >= minimum
                else (None, f"{i} prior annual observations; {minimum} required")
                for i in range(n)
            ]
        else:
            span = years or self.window["years"]
            cutoffs = np.array(
                [
                    years_before(date.fromisoformat(d), span).toordinal()
                    for d in self.dates
                ],
                dtype=np.int64,
            )
            starts = (
                np.searchsorted(self.ords, cutoffs, side="left").tolist() if n else []
            )
            required = math.ceil(
                self.window["min_coverage"] * PERIODS_PER_YEAR[self.frequency] * span
            )
            bounds = []
            for i in range(n):
                if self.ords[0] > cutoffs[i]:
                    bounds.append(
                        (
                            None,
                            f"history starts {self.dates[0]}; a full {span:g}-year window is required",
                        )
                    )
                elif i - starts[i] < required:
                    bounds.append(
                        (
                            None,
                            f"{i - starts[i]} observations in the {span:g}-year window; {required} required",
                        )
                    )
                else:
                    bounds.append((starts[i], None))
        self._windows[years] = starts, bounds
        return starts, bounds

    def _distribution(self, values, years, *, absolute=False):
        starts, bounds = self._window_bounds(years)
        stats = _sliding(values, starts, absolute=absolute)
        stats["bounds"] = bounds
        return stats

    def _seasonal_arrays(self):
        """Same-season prior-year changes for every observation, as matrices (NaN = missing)."""
        n = len(self.dates)
        changes = np.append(self.changes, np.nan)  # index -1 -> NaN

        def gather(index):
            return changes[np.where(index >= 0, index, n)]

        exact = (
            np.vstack([gather(self.seasonal_index(y)) for y in range(1, 6)])
            if n
            else np.empty((5, 0))
        )
        if self.frequency == "weekly":
            tol = self.window["lookup_tolerance_days"]
            sample = (
                np.vstack(
                    [
                        gather(self._nearest(self.seasonal_targets(y) + 7 * k, tol))
                        for y in range(1, 6)
                        for k in range(-2, 3)
                    ]
                )
                if n
                else np.empty((25, 0))
            )
        else:
            sample = (
                np.vstack([gather(self.year_index(y)) for y in range(1, 11)])
                if n
                else np.empty((10, 0))
            )
        counts = (~np.isnan(sample)).sum(axis=0)
        mean = np.full(n, np.nan)
        sd = np.full(n, np.nan)
        enough = counts >= 2
        if enough.any():
            filled = np.where(np.isnan(sample), 0.0, sample)
            total = filled.sum(axis=0)
            mean[enough] = total[enough] / counts[enough]
            dev = np.where(np.isnan(sample), 0.0, sample - mean)
            sd[enough] = np.sqrt(
                (dev[:, enough] ** 2).sum(axis=0) / (counts[enough] - 1)
            )
        return dict(exact=exact, sample_n=counts, sample_mean=mean, sample_sd=sd)

    # ------------------------------------------------------------- statistics
    def comparison(self, i, j, basis, pct_meaningful):
        if j is None:
            return dict(basis=basis, available=False)
        a, b = float(self.values[i]), float(self.values[j])
        pct = (a - b) / abs(b) * 100 if pct_meaningful and b != 0 else None
        return dict(
            basis=basis,
            available=True,
            reference_period=self.dates[j],
            reference_value=b,
            change=a - b,
            pct_change=_clean(pct),
        )

    def seasonal_level(self, i, years=5, pct_meaningful=True):
        anchors = [int(self.seasonal_index(n)[i]) for n in range(1, years + 1)]
        if any(a < 0 for a in anchors):
            found = sum(a >= 0 for a in anchors)
            return dict(
                available=False,
                years_found=found,
                reason=f"{found} of {years} prior-year comparison periods available; all {years} required",
            )
        values = self.values[anchors]
        average = float(values.mean())
        value = float(self.values[i])
        return dict(
            available=True,
            years=years,
            periods=[self.dates[a] for a in anchors],
            average=average,
            minimum=float(values.min()),
            maximum=float(values.max()),
            deviation=value - average,
            deviation_pct=_clean((value - average) / abs(average) * 100)
            if average and pct_meaningful
            else None,
        )

    def seasonal_change(self, i):
        """Same-season changes in prior years: the 5-year exact-period mean (the seasonal norm) and
        a widened sample (+/-2 weeks over 5 years, or the same month over 10 years) for the z-score."""
        if self._seasonal is None:
            return dict(
                available=False,
                reason="seasonal change comparison applies to weekly/monthly changes only",
            )
        if np.isnan(self.changes[i]):
            return dict(available=False, reason="current change unavailable")
        s = self._seasonal
        change = float(self.changes[i])
        exact = [None if np.isnan(v) else float(v) for v in s["exact"][:, i]]
        result = dict(available=True, norm_years=5)
        if all(v is not None for v in exact):
            norm = sum(exact) / 5
            result.update(norm_change=norm, norm_changes=exact, deviation=change - norm)
        else:
            result.update(
                norm_change=None,
                norm_reason=f"{sum(v is not None for v in exact)} of 5 prior-year "
                "same-period changes available; all 5 required",
            )
        count, minimum = int(s["sample_n"][i]), SEASONAL_SAMPLE_MIN[self.frequency]
        if count >= minimum:
            mean, sd = float(s["sample_mean"][i]), float(s["sample_sd"][i])
            result.update(
                sample_n=count,
                sample_mean=mean,
                sample_std=sd,
                z=_clean((change - mean) / sd) if sd > 0 else None,
            )
        else:
            result.update(
                sample_n=count,
                z=None,
                z_reason=f"{count} same-season changes; {minimum} required",
            )
        if result.get("norm_change") is None and result.get("z") is None:
            result["available"] = False
            result["reason"] = result.get("norm_reason")
        return result

    def level_distribution(self, i):
        s = self._level
        start, reason = s["bounds"][i]
        if start is None:
            return dict(available=False, reason=reason)
        value, mean, sd = float(self.values[i]), s["mean"][i], s["sd"][i]
        return dict(
            available=True,
            n=s["count"][i],
            start=self.dates[start],
            end=self.dates[i - 1],
            percentile=s["pct"][i],
            mean=mean,
            std=sd,
            z=_clean((value - mean) / sd) if sd > 0 else None,
            median=s["median"][i],
        )

    def change_distribution(self, i):
        if np.isnan(self.changes[i]):
            return dict(available=False, reason="current change unavailable")
        s = self._change
        start, reason = s["bounds"][i]
        if start is None:
            return dict(available=False, reason=reason)
        # Gaps break comparability; require most of the window's observations to have a comparable change.
        count, required = s["count"][i], max(8, math.ceil(0.8 * (i - start)))
        if count < required:
            return dict(
                available=False,
                reason=f"{count} comparable prior changes; {required} required",
            )
        change = float(self.changes[i])
        median, iqr = s["median"][i], s["q75"][i] - s["q25"][i]
        mean, sd = s["mean"][i], s["sd"][i]
        return dict(
            available=True,
            n=count,
            start=self.dates[start],
            median=median,
            iqr=iqr,
            mean=mean,
            std=sd,
            robust_z=_clean((change - median) / (iqr / IQR_SCALE)) if iqr > 0 else None,
            z=_clean((change - mean) / sd) if sd > 0 else None,
            abs_change_percentile=s["abs_pct"][i],
        )

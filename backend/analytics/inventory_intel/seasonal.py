"""Seasonal statistics for one inventory series. Deterministic, no look-ahead, no filling.

Alignment: a weekly observation dated d is compared with the observation of year y-k whose week-ending date is
nearest to the same calendar date (within +/- align_tolerance_days, default 3). Because EIA weeks end on the same
weekday, exactly one week can match; 53-week years therefore never shift the season by a week, which a fixed
52-week (364-day) offset would after a few years. Monthly observations compare the same calendar month.
Percentiles and change z-scores use a wider same-season sample: the aligned week +/- 2 weeks, or the month +/- 1.

Every statistic for an observation uses only earlier years of the same series (k >= 1), so nothing published after
the observation enters its comparison. History before the latest definition break is excluded.
"""

from bisect import bisect_left
from datetime import date, timedelta
import math

from backend.common.seasonal_dates import shift_year as shift_year
from backend.common.stats import midpoint_percentile, quantile

MEDIAN_PS = (10, 25, 50, 75, 90)


def rank_percentile(values, x):
    return midpoint_percentile(x, values)


def mean(values):
    return sum(values) / len(values)


def stdev(values):
    if len(values) < 2:
        return None
    m = mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def _z(x, m, sd):
    return (x - m) / sd if sd else None


class SeasonalSeries:
    def __init__(
        self, points, frequency, *, breaks=(), tolerance_days=3, neighbour_weeks=2
    ):
        if frequency not in ("weekly", "monthly"):
            raise ValueError("seasonal statistics need weekly or monthly observations")
        self.frequency = frequency
        self.tolerance = tolerance_days
        self.neighbours = neighbour_weeks
        cut = max((b["period"] for b in breaks), default=None)
        self.excluded_before = cut
        kept = [p for p in points if cut is None or p.period >= cut]
        self.points = kept
        self.dates = [date.fromisoformat(p.period) for p in kept]
        self.values = [p.value for p in kept]
        self.ords = [d.toordinal() for d in self.dates]
        self.index = {d: i for i, d in enumerate(self.dates)}

    # ------------------------------------------------------------------ lookups
    def find(self, target):
        """Index of the observation for target: nearest within the tolerance (weekly) or the same month."""
        if self.frequency == "monthly":
            return self.index.get(target.replace(day=1))
        t = target.toordinal()
        j = bisect_left(self.ords, t - self.tolerance)
        best = None
        while j < len(self.ords) and self.ords[j] <= t + self.tolerance:
            if best is None or abs(self.ords[j] - t) < abs(self.ords[best] - t):
                best = j
            j += 1
        return best

    def back(self, d, steps):
        """Date `steps` periods before d."""
        if self.frequency == "weekly":
            return d - timedelta(days=7 * steps)
        y, m = divmod(d.year * 12 + d.month - 1 - steps, 12)
        return date(y, m + 1, 1)

    def previous(self, i):
        """The exact prior period, or None when it is missing (never the nearest earlier observation)."""
        if i <= 0:
            return None
        return self.index.get(self.back(self.dates[i], 1))

    def change(self, i, periods=1):
        if i is None or any(
            self.back(self.dates[i], step) not in self.index
            for step in range(1, periods + 1)
        ):
            return None
        return (
            self.values[i] - self.values[self.index[self.back(self.dates[i], periods)]]
        )

    def change_at(self, d, periods=1):
        return self.change(self.find(d), periods)

    def same_season(self, d, years):
        """[(year offset, index or None)] for the same period in each of the prior `years` years."""
        return [(k, self.find(shift_year(d, k))) for k in range(1, years + 1)]

    def neighbour_dates(self, d, years):
        """Same-season sample: the aligned period +/- neighbour weeks (weekly) or +/- 1 month (monthly) in each
        prior year."""
        out = []
        for k in range(1, years + 1):
            anchor = shift_year(d, k)
            if self.frequency == "weekly":
                out.extend(
                    anchor + timedelta(days=7 * w)
                    for w in range(-self.neighbours, self.neighbours + 1)
                )
            else:
                out.extend(self.back(anchor.replace(day=1), -w) for w in (-1, 0, 1))
        return out

    @property
    def sample_per_year(self):
        return 2 * self.neighbours + 1 if self.frequency == "weekly" else 3

    # --------------------------------------------------------------- statistics
    def seasonal_level(self, d, value, years):
        anchors = self.same_season(d, years)
        found = [(k, j) for k, j in anchors if j is not None]
        if len(found) < years:
            return dict(
                available=False,
                years=years,
                years_found=len(found),
                reason=f"{len(found)} of {years} prior-year comparison periods available; all {years} required",
            )
        values = [self.values[j] for _, j in found]
        avg, sd = mean(values), stdev(values)
        return dict(
            available=True,
            years=years,
            periods=[self.dates[j].isoformat() for _, j in found],
            values=values,
            average=avg,
            minimum=min(values),
            maximum=max(values),
            std=sd,
            deviation=value - avg,
            deviation_pct=(value - avg) / abs(avg) * 100 if avg else None,
            z=_z(value, avg, sd),
        )

    def seasonal_percentile(self, d, value, years, completed_years=False):
        """Rank of value in the same-season sample. With completed_years, the sample is limited to the `years` calendar
        years before d's year: around New Year the +/- window otherwise reaches into d's own (incomplete) year or a
        sixth year back."""
        indexes = [
            j
            for j in (self.find(t) for t in self.neighbour_dates(d, years))
            if j is not None
        ]
        if completed_years:
            indexes = [
                j for j in indexes if d.year - years <= self.dates[j].year < d.year
            ]
        sample = [self.values[j] for j in indexes]
        expected = years * self.sample_per_year
        required = math.ceil(0.8 * expected)
        if len(sample) < required:
            return dict(
                available=False,
                n=len(sample),
                reason=f"{len(sample)} same-season observations; {required} required",
            )
        basis = (
            f"same week +/- {self.neighbours} weeks in each of the prior {years} years"
            if self.frequency == "weekly"
            else f"same month +/- 1 month in each of the prior {years} years"
        )
        result = dict(
            available=True,
            n=len(sample),
            percentile=rank_percentile(sample, value),
            basis=basis,
        )
        if completed_years:
            result.update(
                basis=f"{basis} ({d.year - years}–{d.year - 1})",
                minimum=min(sample),
                maximum=max(sample),
            )
        return result

    def seasonal_change(self, d, change, years, sample_min, periods=1):
        """Norm = mean of the same-period changes over `years` prior years (all required); z against the wider
        same-season sample of changes (+/- neighbour weeks, or +/- 1 month)."""
        if change is None:
            return dict(available=False, reason="current change unavailable")
        exact = [self.change_at(shift_year(d, k), periods) for k in range(1, years + 1)]
        result = dict(available=True, years=years, periods=periods)
        if all(v is not None for v in exact):
            norm = mean(exact)
            result.update(norm=norm, norm_values=exact, deviation=change - norm)
        else:
            result.update(
                norm=None,
                norm_reason=f"{sum(v is not None for v in exact)} of {years} prior-year "
                "same-period changes available; all required",
            )
        sample = [
            c
            for c in (
                self.change_at(t, periods) for t in self.neighbour_dates(d, years)
            )
            if c is not None
        ]
        if len(sample) >= sample_min:
            m, sd = mean(sample), stdev(sample)
            result.update(
                sample_n=len(sample), sample_mean=m, sample_std=sd, z=_z(change, m, sd)
            )
        else:
            result.update(
                sample_n=len(sample),
                z=None,
                z_reason=f"{len(sample)} same-season changes; {sample_min} required",
            )
        if result.get("norm") is None and result.get("z") is None:
            result.update(available=False, reason=result["norm_reason"])
        return result

    # -------------------------------------------------------------------- chart
    def slots(self, year):
        """Period dates of `year` on the series' own calendar (weekday of the week-ending date)."""
        if self.frequency == "monthly":
            return [date(year, m, 1) for m in range(1, 13)]
        if not self.dates:
            return []
        anchor = self.dates[-1]
        first = date(year, 1, 1)
        first += timedelta(days=(anchor.weekday() - first.weekday()) % 7)
        out = []
        while first.year == year:
            out.append(first)
            first += timedelta(days=7)
        return out

    def chart(self, year, years, quantile_min_years):
        """Current year, previous year and the same-season distribution of the `years` prior years per slot."""
        rows, short = [], 0
        for slot in self.slots(year):
            i = self.find(slot)
            current = (
                self.values[i] if i is not None and self.dates[i].year == year else None
            )
            prev = self.find(shift_year(slot, 1))
            history = [
                self.values[j]
                for _, j in self.same_season(slot, years)
                if j is not None
            ]
            row = dict(
                slot=slot.isoformat(),
                label=slot.strftime("%b %d")
                if self.frequency == "weekly"
                else slot.strftime("%b"),
                week=(slot.timetuple().tm_yday - 1) // 7 + 1
                if self.frequency == "weekly"
                else slot.month,
                current=current,
                current_period=self.dates[i].isoformat()
                if current is not None
                else None,
                previous_year=self.values[prev] if prev is not None else None,
                n=len(history),
            )
            if len(history) == years:
                s = sorted(history)
                row.update(mean=mean(s), min=s[0], max=s[-1])
                if years >= quantile_min_years:
                    row.update({f"p{p}": quantile(s, p / 100) for p in MEDIAN_PS})
            else:
                short += 1
            rows.append(row)
        return rows, short

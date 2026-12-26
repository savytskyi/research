"""Statistics of forward outcomes under overlap, dependence and repeated testing.

Every sample is a set of positions on one price path. Two instants that share an
entry bar are one observation. Intervals use Newey-West errors of the influence of
each observation on the estimate, spread over the path, so clustered signals and
overlapping windows widen them.
"""

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from backend.analytics.positioning_research.stats import (
    independent_count,
    quantiles,
    wilson,
)
from backend.common.regression import ols_hac, p_normal

from ..studies import MIN_DISJOINT, mean_effect
from .timeline import DAY

Z95 = 1.96
SMALL_SAMPLE = 30
MIN_CONTROLS = 5
VOLATILITY_BARS = 20
HISTOGRAM_BINS = 30


@dataclass
class Sample:
    """Outcomes by entry position. ``chosen`` marks the observations with the signal."""

    entry: np.ndarray
    value: np.ndarray
    chosen: np.ndarray
    index: np.ndarray  # row of each observation in the arrays it came from
    bars: int  # path bars in the longest forward window

    def take(self, mask):
        return Sample(
            self.entry[mask], self.value[mask], self.chosen[mask], self.index[mask], self.bars
        )  # fmt: skip


def sample(entry, value, chosen, bars):
    """One row per entry bar with a known outcome. A signal wins a shared bar."""
    index = np.flatnonzero((entry >= 0) & ~np.isnan(value))
    index = index[np.lexsort((~chosen[index], entry[index]))]
    index = index[np.diff(entry[index], prepend=-1) > 0]
    return Sample(entry[index], value[index], chosen[index], index, max(1, bars))


def describe(values, independent):
    if not len(values):
        return dict(n=0, independent=0)
    n, positive, negative = len(values), values > 0, values < 0
    low, high = wilson(positive.mean() * independent, independent)
    return dict(
        n=n,
        independent=independent,
        mean=float(values.mean()),
        median=float(np.median(values)),
        std=float(values.std(ddof=1)) if n > 1 else None,
        positive=100 * float(positive.mean()),
        negative=100 * float(negative.mean()),
        positive_ci95=[100 * low, 100 * high] if independent >= MIN_DISJOINT else None,
        percentiles=quantiles(values),
    )


def effect(estimate, positions, influence, grid, bars, independent):
    """The interval and p-value of an estimate from the influence of each observation."""
    contributions = None
    if independent >= MIN_DISJOINT:
        first, last = grid
        contributions = np.zeros(last - first + 1)
        np.add.at(contributions, positions - first, influence)
        contributions *= len(contributions)
    interval = mean_effect(estimate, contributions, bars)["ci95"]
    if interval is None:
        return dict(value=estimate, ci95=None, p=None)
    error = (interval[1] - interval[0]) / (2 * Z95)
    margin, p = student(estimate / error, independent - 1)
    return dict(
        value=estimate, ci95=[estimate - margin * error, estimate + margin * error], p=p
    )


def student(t, freedom):
    """(95% critical value, two-sided p) of Student's t by Wallace's normal approximation.

    A normal reference is too confident with 10 to 30 independent outcomes. The
    approximation is within 0.002 of the exact values from 9 degrees of freedom.
    """
    scale = (8 * freedom + 1) / (8 * freedom + 3)
    critical = np.sqrt(freedom * np.expm1((Z95 / scale) ** 2 / freedom))
    z = scale * np.sqrt(freedom * np.log1p(t * t / freedom))
    return float(critical), p_normal(z)


def excess(rows, value, independent):
    """Mean of the chosen observations minus the mean of all observations."""
    chosen = rows.chosen
    picked = value[chosen]
    if not len(picked) or len(picked) == len(value):
        return None  # Without other observations there is no contrast.
    mean, overall = picked.mean(), value.mean()
    influence = -(value - overall) / len(value)
    influence[chosen] += (picked - mean) / len(picked)
    return effect(
        float(mean - overall),
        rows.entry,
        influence,
        (int(rows.entry[0]), int(rows.entry[-1])),
        rows.bars,
        independent,
    )


def matched(rows, strata):
    """The chosen observations against others in the same stratum, weighted alike.

    Strata without enough comparison observations are left out and reported.
    """
    known = strata >= 0
    chosen, control = rows.chosen & known, ~rows.chosen & known
    if not chosen.any() or not control.any():
        return None
    size = int(strata.max()) + 1
    count = np.bincount(strata[control], minlength=size)
    total = np.bincount(strata[control], rows.value[control], minlength=size)
    wins = np.bincount(strata[control], rows.value[control] > 0, minlength=size)
    enough = count >= MIN_CONTROLS
    chosen &= enough[np.maximum(strata, 0)]
    control &= enough[np.maximum(strata, 0)]
    if not chosen.any():
        return None
    centre = np.divide(total, count, out=np.zeros(size), where=enough)
    share = np.divide(wins, count, out=np.zeros(size), where=enough)
    held = strata[chosen]
    weight = np.bincount(held, minlength=size) / chosen.sum()
    difference = rows.value[chosen] - centre[held]
    estimate = float(difference.mean())
    influence = np.zeros(len(rows.value))
    influence[chosen] = (difference - estimate) / chosen.sum()
    held = strata[control]
    influence[control] = -weight[held] * (rows.value[control] - centre[held]) / count[held]  # fmt: skip
    return dict(
        mean=float((weight * centre).sum()),
        positive=100 * float((weight * share).sum()),
        matched=int(chosen.sum()),
        unmatched=int(rows.chosen.sum() - chosen.sum()),
        controls=int(control.sum()),
        excess=effect(
            estimate,
            rows.entry,
            influence,
            (int(rows.entry[0]), int(rows.entry[-1])),
            rows.bars,
            independent_count(rows.entry[chosen].tolist(), rows.bars),
        ),
    )


def compare(rows, strata=None):
    """The signal, its two baselines and the differences for one horizon."""
    picked = rows.value[rows.chosen]
    independent = independent_count(rows.entry[rows.chosen].tolist(), rows.bars)
    result = dict(
        signal=describe(picked, independent),
        baseline=describe(
            rows.value, independent_count(rows.entry.tolist(), rows.bars)
        ),
        excess=None,
        excess_positive=None,
        matched=None,
    )
    if not len(picked):
        return result
    grid = int(rows.entry[0]), int(rows.entry[-1])
    result["signal"]["ci95"] = effect(
        float(picked.mean()),
        rows.entry[rows.chosen],
        (picked - picked.mean()) / len(picked),
        grid,
        rows.bars,
        independent,
    )["ci95"]
    result["excess"] = excess(rows, rows.value, independent)
    result["excess_positive"] = excess(rows, 100.0 * (rows.value > 0), independent)
    if strata is not None:
        result["matched"] = matched(rows, strata)
    return result


def distribution(rows):
    """Shares of the signal and of all observations in common bins."""
    if not rows.chosen.any() or len(rows.value) < MIN_DISJOINT:
        return None
    low, high = np.percentile(rows.value, [0.5, 99.5])
    if not low < high:
        return None
    edges = np.linspace(low, high, HISTOGRAM_BINS + 1)

    def shares(values):
        return (100 * np.histogram(np.clip(values, low, high), edges)[0] / len(values)).tolist()  # fmt: skip

    return dict(
        edges=edges.tolist(),
        signal=shares(rows.value[rows.chosen]),
        baseline=shares(rows.value),
        note="The outer bins include everything beyond them.",
    )


def surroundings(path, entry, step):
    """Strata of comparable market conditions, known before entry.

    Time of day (four-hour New York blocks) or weekday, crossed with the third of
    trailing volatility. -1 where the volatility is unknown.
    """
    result = np.full(len(entry), -1)
    before = entry - 1
    known = before >= VOLATILITY_BARS
    known[known] = path.segment[before[known]] == path.segment[before[known] - VOLATILITY_BARS]  # fmt: skip
    if not known.any():
        return result
    close = path.adjusted("close")
    change = np.diff(close, prepend=np.nan)
    base = path.close - change
    moves = np.divide(change, base, out=np.full(len(change), np.nan), where=base > 0)
    trailing = pd.Series(moves).rolling(VOLATILITY_BARS).std().to_numpy()
    level = trailing[np.maximum(before, 0)]
    known &= np.isfinite(level)
    if not known.any():
        return result
    third = np.searchsorted(np.percentile(level[known], [100 / 3, 200 / 3]), level)
    local = pd.to_datetime(path.start[entry], utc=True).tz_convert("America/New_York")
    clock = np.zeros(len(entry), np.int64)
    if step < DAY:
        clock = local.hour.to_numpy() // 4
    elif step == DAY:
        clock = local.weekday.to_numpy()
    result[known] = (clock * 3 + third)[known]
    return result


def event_path(path, entry, chosen, sign, width):
    """Average cumulative change around entry, from windows that are complete.

    Offset 0 is the entry price. Offset k is the close of the k-th bar after it, and
    -k the close k bars before the last close known at entry. Using the same windows
    at every offset keeps the composition of the average constant.
    """
    for bars in (width, width // 2, width // 4):
        inside = (entry - 1 - bars >= 0) & (entry + bars - 1 < len(path))
        inside[inside] = path.segment[entry[inside] - 1 - bars] == path.segment[entry[inside] + bars - 1]  # fmt: skip
        inside &= path.open[np.maximum(entry, 0)] > 0
        if (inside & chosen).sum() >= MIN_DISJOINT:
            break
    else:
        return None
    entry, chosen = entry[inside], chosen[inside]
    order = np.argsort(entry, kind="stable")
    entry, chosen = entry[order], chosen[order]
    close, level = path.adjusted("close"), path.adjusted("open")[entry]
    scale = sign * 100 / path.open[entry]
    grid = int(entry[0]), int(entry[-1])
    points = []
    for offset in range(-bars, bars + 1):
        if offset == 0:
            points.append(dict(offset=0, mean=0.0, low=0.0, high=0.0, baseline=0.0))
            continue
        index = entry + offset - 1
        change = (close[index] - level) * scale
        picked = change[chosen]
        measured = effect(
            float(picked.mean()),
            entry[chosen],
            (picked - picked.mean()) / len(picked),
            grid,
            abs(offset),
            independent_count(entry[chosen].tolist(), abs(offset)),
        )
        low, high = measured["ci95"] or (None, None)
        points.append(
            dict(
                offset=offset,
                mean=measured["value"],
                low=low,
                high=high,
                baseline=float(change.mean()),
            )
        )
    return dict(
        timeframe=path.timeframe,
        windows=int(chosen.sum()),
        baseline_windows=int(len(entry)),
        points=points,
    )


def bin_edges(values, bins):
    """Inner edges of fixed, equal-width or quantile bins."""
    values = values[np.isfinite(values)]
    if bins["type"] == "edges":
        return list(bins["edges"])
    if not len(values):
        return []
    if bins["type"] == "quantile":
        cuts = np.percentile(values, np.linspace(0, 100, bins["count"] + 1)[1:-1])
    else:
        cuts = np.linspace(values.min(), values.max(), bins["count"] + 1)[1:-1]
    # Ties can merge neighbouring quantiles. Equal cuts would leave empty bins.
    return np.unique(cuts).tolist()


def binned(rows, feature, edges):
    """Outcome statistics per bin of the feature, each against every observation."""
    place = np.searchsorted(np.asarray(edges, float), feature, "right")
    bounds = [None, *edges, None]
    result = []
    for number in range(len(edges) + 1):
        part = replace(rows, chosen=place == number)
        result.append(
            dict(low=bounds[number], high=bounds[number + 1], **compare(part))
        )
    return result


def association(rows, feature):
    """Rank correlation of the feature with the outcome, with an overlap-robust p-value.

    Newey-West errors are far too small on a few long windows, so the p-value needs as many
    windows without overlap as a small sample has observations.
    """
    if len(feature) < SMALL_SAMPLE:
        return None
    x, y = (pd.Series(v).rank().to_numpy() for v in (feature, rows.value))
    if x.std() == 0 or y.std() == 0:
        return None
    x, y = (x - x.mean()) / x.std(), (y - y.mean()) / y.std()
    following = np.searchsorted(rows.entry, rows.entry + rows.bars)
    overlap = int((following - np.arange(len(following))).max())
    fit = ols_hac(y, x, max(5, 2 * overlap - 1))
    if fit is None:
        return None
    independent = independent_count(rows.entry.tolist(), rows.bars)
    known = independent >= SMALL_SAMPLE and np.isfinite(fit["t"][1])
    p = student(float(fit["t"][1]), independent - 1)[1] if known else None
    return dict(rho=float(fit["beta"][1]), p=p, n=len(x), independent=independent)


def warnings(row):
    """Codes for what a reader must know before using one row."""
    signal, codes = row["signal"], []
    if not signal["n"]:
        return ["no_outcomes"]
    if signal["independent"] < MIN_DISJOINT:
        codes.append("insufficient_sample")
    elif signal["independent"] < SMALL_SAMPLE:
        codes.append("small_sample")
    if signal["independent"] < signal["n"] / 2:
        codes.append("overlapping")
    if signal["positive"] > 50 and signal["positive"] < row["baseline"]["positive"]:
        codes.append("below_baseline_rate")
    return codes

"""Surprise and move statistics. Pure functions; every input is in the metric's units.

surprise   actual - expected. Never computed without an entered expectation.
pct        100 * surprise / |expected| for level metrics only: a percentage of an expected
           *change* (inventories, utilization points) explodes near zero and means nothing.
z          surprise / sample std of the PRIOR surprises of the same metric (no look-ahead),
           the usual event-study standardization; None until enough history exists.
percentile share of prior |surprises| at or below this |surprise|.
move       how unusual the actual itself is versus the metric's own prior weekly values.
           It is not a surprise and is labelled separately.
"""

import math
import statistics


def surprise(actual, expected, basis):
    if actual is None or expected is None:
        return None, None
    value = round(actual - expected, 9)
    pct = None
    if basis == "level" and expected != 0:
        pct = round(100.0 * value / abs(expected), 6)
    return value, pct


def _finite(values):
    return [float(v) for v in values if v is not None and math.isfinite(float(v))]


def standardized(value, prior, min_history, *, demean=False):
    """(z, percentile, n) of value against prior observations; z is None below min_history or zero spread."""
    prior = _finite(prior)
    n = len(prior)
    if value is None or not math.isfinite(float(value)) or n < max(min_history, 2):
        return None, None, n
    spread = statistics.stdev(prior)
    centre = statistics.fmean(prior) if demean else 0.0
    z = None if spread == 0 else round((value - centre) / spread, 6)
    if demean:
        rank = sum(1 for v in prior if v <= value)
    else:
        rank = sum(1 for v in prior if abs(v) <= abs(value))
    return z, round(100.0 * rank / n, 3), n


def surprise_stats(value, prior_surprises, min_history):
    return standardized(value, prior_surprises, min_history, demean=False)


def move_stats(value, prior_values, min_history):
    return standardized(value, prior_values, min_history, demean=True)

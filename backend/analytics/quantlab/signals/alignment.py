"""As-of joins. An unknown, late or expired observation is missing, never false."""

import numpy as np

from .timeline import Intervals

TRUE, FALSE, MISSING = 1, 0, -1
NO_OBSERVATION, EXPIRED, UNDEFINED = "no_observation", "expired", "undefined"
REASONS = ("", NO_OBSERVATION, EXPIRED, UNDEFINED)


def latest(event_time, computed, at):
    """Index of the newest source event known at each instant, or -1.

    Rows are ordered by ``computed``. A late backfill of an older event does not
    displace a newer one. A later edition of the same event does.
    """
    if not len(event_time):
        return np.full(len(at), -1)
    newest = event_time >= np.maximum.accumulate(event_time)
    holder = np.maximum.accumulate(np.where(newest, np.arange(len(event_time)), 0))
    index = np.searchsorted(computed, at, "right") - 1
    return np.where(index >= 0, holder[np.maximum(index, 0)], -1)


def current(observations, at):
    """(value, index, reason code) of the observation in force at each instant."""
    index = latest(observations.event_time, observations.computed, at)
    held = np.maximum(index, 0)
    if not len(observations.value):
        return np.full(len(at), np.nan), index, np.ones(len(at), np.int8)
    value = observations.value[held]
    reason = np.select(
        [index < 0, at >= observations.expires[held], np.isnan(value)], [1, 2, 3], 0
    )
    return np.where(reason == 0, value, np.nan), index, reason.astype(np.int8)


def occurred(observations, at, window):
    """Whether an event became known in (at - window, at].

    An event that was already expired when it became known is ignored. "No event"
    needs evidence for the whole window, from declared coverage or from rows whose
    validity periods join without a hole.
    """
    timely = observations.computed < observations.expires
    computed = observations.computed[timely]
    value = observations.value[timely]
    rows = np.flatnonzero(timely)
    low = np.searchsorted(computed, at - window, "right")
    high = np.searchsorted(computed, at, "right")

    def count(mask):
        total = np.concatenate([[0], np.cumsum(mask)])
        return total[high] - total[low]

    hits, unknown = count(value == 1), count(np.isnan(value))
    fired = np.flatnonzero(value == 1)
    position = np.searchsorted(fired, high) - 1
    index = np.where(hits > 0, rows[fired[position]] if len(fired) else -1, -1)
    if observations.coverage is None:
        spans = Intervals(zip(computed.tolist(), observations.expires[timely].tolist()))
        reason = current(observations, at)[2]
    else:
        spans = Intervals(observations.coverage)
        reason = np.zeros(len(at), np.int8)
    covered = spans.between(at - window + 1, at + 1) >= window
    reason = np.where((reason == 0) & ~covered, 1, reason)
    reason = np.where(unknown > 0, 3, reason)
    reason = np.where(hits > 0, 0, reason)
    truth = np.where(hits > 0, TRUE, np.where(reason == 0, FALSE, MISSING))
    return truth, index, reason.astype(np.int8)

"""Reconcile revisions to a provider's split-adjusted daily price basis."""

from bisect import bisect_right
from datetime import date
import json
from fractions import Fraction
from math import isclose, prod
from uuid import uuid4
from zoneinfo import ZoneInfo

from .actions import split_ratio
from .valuation_basis import splits_by_date
from .providers import DAY, PRICE_FIELDS, Unavailable, windows
from .sessions import regular_hours, session_dates
from .store import SERIES_FILTER, series_identity

# Compare revisions of the same sessions. Allow rounding in provider OHLC.
SCALE_TOLERANCE = 0.0075
MIN_SCALE_CHANGE = 0.02
MIN_REVISED_SESSIONS = 3


def adjusted_daily(series):
    return series.interval == "1d" and series.basis == "split_adjusted"


def ohlc(bar):
    return tuple(getattr(bar, field) for field in PRICE_FIELDS)


def price_scale(before, after):
    if min(*before, *after) <= 0:
        return None
    scale = after[-1] / before[-1]
    if all(
        isclose(new / old, scale, rel_tol=SCALE_TOLERANCE)
        for old, new in zip(before, after)
    ):
        return scale
    return None


def systematic_revision(overlap, incoming):
    ratios = {}
    confirmed = {}
    for day, *prices in overlap:
        scale = price_scale(prices, ohlc(incoming[day]))
        if scale is None or isclose(scale, 1, rel_tol=MIN_SCALE_CHANGE):
            ratios.clear()
            continue
        if ratios and not isclose(
            scale, next(iter(ratios.values())), rel_tol=SCALE_TOLERANCE
        ):
            ratios.clear()
        ratios[day.isoformat()] = scale
        if len(ratios) == MIN_REVISED_SESSIONS:
            confirmed.update(ratios)
        elif len(ratios) > MIN_REVISED_SESSIONS:
            confirmed[day.isoformat()] = scale
    return confirmed


def refresh_state(con, key):
    return con.execute(
        f"SELECT generation, pending, actions, evidence FROM equity_adjustment_refresh WHERE {SERIES_FILTER}",
        key,
    ).fetchone() or (None, False, [], "{}")


def generation(store, item, ref, series, now):
    if not adjusted_daily(series):
        return None
    key = series_identity(item, ref, series)
    # Quarantine before provider I/O. Empty or interrupted attempts must leave
    # the archive hidden and preserve the original evidence across retries.
    with store.db.write() as con:
        token, pending, acknowledged, evidence = refresh_state(con, key)
        actions = new_actions(con, key, item, now, acknowledged)
        saved = json.loads(evidence)
        required = set(saved.get("required", []))
        required_days = {identity.split(":")[0] for identity in required}
        # If a price revision established the hold, a later issuer report is
        # a cross-check. Do not pin contradictory terms from a failed retry.
        inferred = bool(saved.keys() - {"required", "unresolved"})
        additions = {
            identity
            for identity, (day, scale) in actions.items()
            if scale and not inferred and str(day) not in required_days
        }
        # Remember unresolved dates too. Dropping a malformed split on retry
        # is not evidence that the archive has a coherent basis.
        unresolved = set(saved.get("unresolved", []))
        missing = {
            str(day)
            for day, scale in actions.values()
            if day and (scale is None or inferred)
        }
        if (actions and not pending) or additions or missing - unresolved:
            saved["unresolved"] = sorted(unresolved | missing)
            saved["required"] = sorted(required | additions)
            return hold(con, key, saved)
        return token


def acknowledged_segments(acknowledged):
    segments = {}
    for identity in acknowledged:
        day, terms = identity.split(":", 1)
        ratio = Fraction(*split_ratio(terms))
        segments[date.fromisoformat(day)] = float(1 / ratio)
    return segments


def new_actions(con, key, item, now, acknowledged):
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    rows = con.execute(
        """
        SELECT action_date, details FROM equity_company_actions
        WHERE instrument_id = ? AND kind = 'split'
        """,
        [item.id],
    ).fetchall()
    splits = splits_by_date(
        [
            dict(json.loads(details), kind="split", date=str(stated))
            for stated, details in rows
        ],
        cutoff=today,
    )
    actions = {}
    previous = acknowledged_segments(acknowledged)
    for day, (ratio, known) in splits.items():
        if day is not None and day > today:
            continue
        if not day or not known or known > today or regular_hours(item, day) == ():
            ratio = None
        identity = (
            f"{day}:{ratio.numerator}:{ratio.denominator}"
            if ratio
            else f"{day}:unknown"
        )
        if day in previous:
            if not ratio or previous[day] != float(1 / ratio):
                actions[identity] = (day, None)
            continue
        prior = con.execute(
            f"""
            SELECT 1 FROM equity_bar_observations
            WHERE {SERIES_FILTER} AND session_date < ?
              AND timezone(?, observed_at)::DATE < ? AND origin = 'historical'
            LIMIT 1
            """,
            [*key, day or today, item.timezone, day or today],
        ).fetchone()
        if prior:
            actions[identity] = (day, float(1 / ratio) if ratio else None)
    for day in previous.keys() - splits.keys():
        actions[f"{day}:missing"] = (day, None)
    return actions


def pending_series(store):
    return store.read_rows(
        """
        SELECT instrument_id, provider, reference, interval, basis, session
        FROM equity_adjustment_refresh WHERE pending ORDER BY ALL
        """,
        [],
    )


def needs_refresh(store, item, sources, now):
    sources = [(ref, series) for _, ref, series in sources if adjusted_daily(series)]
    if not sources:
        return False
    with store.db.read() as con:
        for ref, series in sources:
            key = series_identity(item, ref, series)
            _, pending, actions, _ = refresh_state(con, key)
            if pending or new_actions(con, key, item, now, actions):
                return True
    return False


def hold(con, key, evidence):
    token = uuid4()
    con.execute(
        """
        INSERT INTO equity_adjustment_refresh (
            instrument_id, provider, reference, interval, basis, session, generation, pending, evidence
        ) VALUES (?, ?, ?, ?, ?, ?, ?, true, ?)
        ON CONFLICT (instrument_id, provider, reference, interval, basis, session)
        DO UPDATE SET generation = excluded.generation, pending = true, evidence = excluded.evidence
        """,
        [*key, token, json.dumps(evidence)],
    )
    return token


def quarantine(store, item, ref, series):
    with store.db.write() as con:
        key = series_identity(item, ref, series)
        if not refresh_state(con, key)[1]:
            hold(con, key, {})


def action_baselines(con, key, item, effective_dates):
    # Use the last raw observation from before the first applicable action.
    # An edition collected later may already contain part of the adjustment.
    rows = con.execute(
        f"""
        SELECT session_date, open, high, low, close
        FROM equity_bar_observations
        ASOF JOIN (SELECT unnest(?::DATE[]) AS effective) actions
          ON session_date < effective
        WHERE {SERIES_FILTER} AND origin = 'historical'
          AND timezone(?, observed_at)::DATE < effective
        QUALIFY row_number() OVER (
            PARTITION BY session_date ORDER BY observed_at DESC, revision_id DESC
        ) = 1
        """,
        [effective_dates, *key, item.timezone],
    ).fetchall()
    return {day: prices for day, *prices in rows}


def verify_actions(segments, baselines, refreshed, last_archived):
    effective_dates = sorted(segments)
    for day in sorted(refreshed):
        # Reconcile the retained range, including dates filled in by the refresh.
        if day > last_archived:
            break
        segment = bisect_right(effective_dates, day)
        if segment == len(effective_dates):
            break
        if day not in baselines:
            raise Unavailable(
                f"provider history lacks split comparison evidence on {day}"
            )
        scale = price_scale(baselines[day], ohlc(refreshed[day]))
        expected = prod(segments[effective] for effective in effective_dates[segment:])
        if scale is None or not isclose(scale, expected, rel_tol=SCALE_TOLERANCE):
            raise Unavailable(f"provider history has incompatible split basis on {day}")


def verify_revision(revised, archived, refreshed, actions):
    """Retain the original overlap constraint even if issuer evidence arrives later."""
    baseline = {day: prices for day, *prices in archived}
    last = date.fromisoformat(max(revised))
    for day, bar in refreshed.items():
        if day > last:
            continue
        expected = revised.get(str(day))
        if expected is None:
            if any(day < effective for effective, _ in actions.values()):
                continue  # Separately verified from pre-action observations.
            expected = revised[min(revised)]
        scale = price_scale(baseline[day], ohlc(bar)) if day in baseline else None
        if scale is None or not isclose(scale, expected, rel_tol=SCALE_TOLERANCE):
            raise Unavailable(
                "provider history no longer confirms the overlap revision"
            )


def publish(store, item, ref, series, bars, now, clock, fetch, generation):
    """Publish ordinary overlap or atomically replace an incompatible archive."""
    if not adjusted_daily(series):
        return store.append(item, ref, series, bars, clock()), False
    key = series_identity(item, ref, series)
    incoming = {bar.start_at.date(): bar for bar in bars}
    with store.db.write(priority="bulk") as con:
        token, pending, acknowledged, evidence = refresh_state(con, key)
        if token != generation:
            raise Unavailable("provider response predates an adjustment refresh")
        actions = new_actions(con, key, item, now, acknowledged)
        overlap = con.execute(
            f"""
            SELECT session_date, open, high, low, close FROM equity_latest_observed_bars
            WHERE {SERIES_FILTER} AND origin = 'historical'
              AND session_date BETWEEN ? AND ? AND session_date IN (SELECT unnest(?))
            ORDER BY session_date
            """,
            [*key, min(incoming), max(incoming), list(incoming)],
        ).fetchall()
        revised = systematic_revision(overlap, incoming)
        previous = acknowledged_segments(acknowledged)
        changed_prefix = previous and any(
            day < max(previous) and prices != list(ohlc(incoming[day]))
            for day, *prices in overlap
        )
        if not (pending or actions or revised or changed_prefix):
            return store.append(item, ref, series, bars, clock()), False
        saved = json.loads(evidence)
        required_actions = saved.pop("required", [])
        unresolved = saved.pop("unresolved", [])
        if saved:
            revised = saved
        elif actions or changed_prefix:
            # Explicit terms supply the expected scale for each segment.
            revised = {}
        if not pending or (revised and not saved):
            token = hold(
                con,
                key,
                dict(revised, required=required_actions, unresolved=unresolved),
            )
        archived = con.execute(
            f"""
            SELECT session_date, open, high, low, close
            FROM equity_latest_observed_bars
            WHERE {SERIES_FILTER} AND origin = 'historical'
            ORDER BY session_date
            """,
            key,
        ).fetchall()

        segments = previous | dict(actions.values())
        if segments and None not in segments.values():
            baselines = action_baselines(con, key, item, sorted(segments))

    if (
        None in segments.values()
        or not set(required_actions) <= actions.keys()
        or not set(unresolved) <= set(map(str, segments))
    ):
        raise Unavailable("missing or contradictory split evidence")
    required = incoming.keys() | {row[0] for row in archived}
    refreshed = {}
    previous_end = None
    # Common sessions detect a provider changing basis between bounded requests.
    for window in windows(min(required), max(required) + DAY, "1d", overlap_days=7):
        if all(regular_hours(item, day) == () for day in session_dates(window)):
            continue
        batch = {bar.start_at.date(): bar for bar in fetch(window)}
        common = batch.keys() & refreshed.keys()
        if (
            previous_end
            and not common
            and any(window.start <= day < previous_end for day in required)
        ):
            raise Unavailable(
                "historical refresh omitted the shared sessions between windows"
            )
        if any(refreshed[day] != batch[day] for day in common):
            raise Unavailable("provider history changed during the adjustment refresh")
        refreshed.update(batch)
        previous_end = window.end
    if not required <= refreshed.keys():
        raise Unavailable("historical refresh omitted previously observed sessions")
    if any(ohlc(refreshed[day]) != ohlc(bar) for day, bar in incoming.items()):
        raise Unavailable("refreshed history disagrees with the incoming overlap")
    if revised:
        verify_revision(revised, archived, refreshed, actions)
    if segments:
        verify_actions(segments, baselines, refreshed, archived[-1][0])

    with store.db.write(priority="bulk") as con:
        if refresh_state(con, key)[:2] != (token, True):
            raise Unavailable("adjustment refresh was superseded")
        if new_actions(con, key, item, now, acknowledged) != actions:
            raise Unavailable("split evidence changed during the adjustment refresh")
        observed_at = clock()
        if con.execute(
            f"SELECT 1 FROM equity_latest_observed_bars WHERE {SERIES_FILTER} AND origin = 'historical' AND observed_at > ? LIMIT 1",
            [*key, observed_at],
        ).fetchone():
            raise Unavailable("adjustment refresh predates archived observations")
        written = store.append(
            item,
            ref,
            series,
            [refreshed[day] for day in sorted(refreshed)],
            observed_at,
        )
        con.execute(
            f"""
            UPDATE equity_adjustment_refresh
            SET generation = uuid(), pending = false, reconciled_at = ?,
                actions = ?, evidence = '{{}}'
            WHERE {SERIES_FILTER}
            """,
            [observed_at, sorted(set(acknowledged) | actions.keys()), *key],
        )
    return written, True

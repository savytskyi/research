"""Collection policy, durable backfill cursors and session-level repair."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from . import adjustment
from .broker import BrokerDeferred
from .providers import MINUTE, Unavailable, Window
from .sessions import gaps, regular_hours
import json
from zoneinfo import ZoneInfo

DAY = timedelta(days=1)
INTERVALS = ("1d", "1m")
SETTINGS = (
    "instrument_id",
    "enabled",
    "intervals",
    "priority",
    "stream_quotes",
    "stream_minutes",
)
JOBS = (
    "instrument_id",
    "provider",
    "interval",
    "requested_from",
    "end_date",
    "cursor_date",
    "floor_date",
    "status",
    "error",
    "updated_at",
)


def default_policies(root):
    path = root / "config/equities.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    return {
        **dict.fromkeys(config.get("overview_daily", []), ["1d"]),
        **config.get("scheduled", {}),
    }


def default_settings(root, instrument_id, defaults=None):
    if defaults is None:
        defaults = default_policies(root)
    intervals = defaults.get(instrument_id, [])
    return dict(
        instrument_id=instrument_id,
        enabled=bool(intervals),
        intervals=intervals,
        priority=0,
        stream_quotes=False,
        stream_minutes=False,
    )


def settings(store, *, con=None):
    return {
        row[0]: dict(zip(SETTINGS, row))
        for row in store.read_rows(
            "SELECT " + ", ".join(SETTINGS) + " FROM equity_collection_settings",
            [],
            con=con,
        )
    }


def put_settings(store, row):
    from backend.storage import ingest

    with store.db.write() as con:
        ingest.upsert(con, "equity_collection_settings", [row], keys=["instrument_id"])


def jobs(store, instrument_id=None, *, con=None):
    query = "SELECT " + ", ".join(JOBS) + " FROM equity_backfills"
    if instrument_id:
        query += " WHERE instrument_id = ?"
    return [
        dict(zip(JOBS, row))
        for row in store.read_rows(
            query, [instrument_id] if instrument_id else [], con=con
        )
    ]


def queue(store, item, interval, start, end, now):
    job = dict(
        instrument_id=item.id,
        provider="ibkr",
        interval=interval,
        requested_from=start,
        end_date=end,
        cursor_date=end,
        floor_date=None,
        status="queued",
        error=None,
        updated_at=now,
    )
    with store.db.write() as con:
        # Keep the original cursor when the same request is submitted again.
        con.execute(
            """
            INSERT INTO equity_backfills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (instrument_id, provider, interval) DO UPDATE SET
                requested_from = excluded.requested_from, end_date = excluded.end_date,
                cursor_date = excluded.cursor_date, floor_date = NULL, status = 'queued',
                error = NULL, updated_at = excluded.updated_at
            WHERE (equity_backfills.requested_from, equity_backfills.end_date)
                IS DISTINCT FROM (excluded.requested_from, excluded.end_date)
        """,
            [job[key] for key in JOBS],
        )


def save_job(store, job, now, **changes):
    with store.db.write() as con:
        # A concurrent admin request for a different range supersedes this worker.
        matched = con.execute(
            """
            UPDATE equity_backfills SET cursor_date = ?, floor_date = ?, status = ?, error = ?, updated_at = ?
            WHERE instrument_id = ? AND provider = ? AND interval = ? AND updated_at = ?
            RETURNING instrument_id
        """,
            [
                changes.get("cursor_date", job["cursor_date"]),
                changes.get("floor_date", job["floor_date"]),
                changes.get("status", job["status"]),
                changes.get("error"),
                now,
                job["instrument_id"],
                job["provider"],
                job["interval"],
                job["updated_at"],
            ],
        ).fetchone()
    if matched is None:
        return False
    job.update(changes, updated_at=now, error=changes.get("error"))
    return True


def record_gaps(store, item, ref, series, window, now):
    """Check the reconciled archive, across revisions and overlapping responses."""
    from .providers import Window
    from .sessions import PUBLICATION_GRACE, gaps, regular_hours, session_dates

    rows = store.read_rows(
        """
        SELECT DISTINCT session_date, start_at FROM equity_bar_observations
        WHERE instrument_id = ? AND provider = ? AND reference = ? AND interval = ? AND basis = ?
          AND session = ? AND origin = 'historical' AND session_date >= ? AND session_date < ?
    """,
        [
            item.id,
            series.provider,
            ref.value,
            series.interval,
            series.basis,
            series.session,
            window.start,
            window.end,
        ],
    )
    by_day = {}
    for day, at in rows:
        by_day.setdefault(day, set()).add(at.astimezone(UTC))
    updates, cleared = [], []
    for day in session_dates(window):
        hours = regular_hours(item, day)
        if not hours or hours[1] + PUBLICATION_GRACE > now:
            continue
        missing = sum(
            gaps(
                item, series, Window(day, day + DAY), by_day.get(day, set()), now
            ).values()
        )
        if missing:
            updates.append(
                dict(
                    instrument_id=item.id,
                    provider=series.provider,
                    interval=series.interval,
                    session_date=day,
                    missing=missing,
                    next_attempt=now + timedelta(days=1),
                )
            )
        else:
            cleared.append(day)
    if updates or cleared:
        with store.db.write() as con:
            if cleared:
                con.execute(
                    """
                    DELETE FROM equity_gaps WHERE instrument_id = ? AND provider = ? AND interval = ?
                      AND session_date IN (SELECT unnest(?::DATE[]))
                """,
                    [item.id, series.provider, series.interval, cleared],
                )
            if updates:
                con.executemany(
                    """
                    INSERT INTO equity_gaps (instrument_id, provider, interval, session_date, missing, next_attempt)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (instrument_id, provider, interval, session_date)
                    DO UPDATE SET missing = excluded.missing
                """,
                    [tuple(row.values()) for row in updates],
                )


def work_backfill(store, item, job, feed, *, budget, clock=lambda: datetime.now(UTC)):
    """Work newest-to-oldest. Missing sessions can be retried independently of the cursor."""
    from .providers import Unavailable, Window
    from .sessions import regular_hours, session_dates

    ref = item.references["ibkr"]
    interval = job["interval"]
    series = next(feed.series(item, interval))
    sources = [(feed, ref, series)]
    now = clock()
    floor = job["floor_date"]
    used = 0
    if floor is None:
        floor = job["requested_from"]
        if floor is None:
            try:
                head = feed.head(item, ref)
                used += 1
                floor = head.astimezone(ZoneInfo(item.timezone)).date()
            except Unavailable as exc:
                save_job(store, job, clock(), status="waiting", error=str(exc))
                return 1, []
        if not save_job(store, job, clock(), floor_date=floor, status="running"):
            return used, []
    results = []
    step = timedelta(days=365 if interval == "1d" else 1)
    while job["cursor_date"] > floor and used < budget:
        end = job["cursor_date"]
        window = Window(max(floor, end - step), end)
        if any(regular_hours(item, day) != () for day in session_dates(window)):
            used += 1
            result = fetch_window(store, item, interval, window, sources, now, clock)
            results.append(
                dict(result, start=str(window.start), end_exclusive=str(window.end))
            )
            if result["status"] == "unavailable":
                save_job(
                    store,
                    job,
                    clock(),
                    status="waiting",
                    error=result["attempts"][-1].get("reason"),
                )
                return used, results
            record_gaps(store, item, ref, series, window, now)
        if not save_job(
            store, job, clock(), cursor_date=window.start, status="running"
        ):
            return used, results
    if job["cursor_date"] <= floor:
        save_job(store, job, clock(), status="scanned")
    return used, results


def repair_one(store, item, interval, feed, now):
    from .providers import Window

    rows = store.read_rows(
        """
        SELECT session_date, attempts FROM equity_gaps WHERE instrument_id = ? AND provider = 'ibkr'
          AND interval = ? AND next_attempt <= ? ORDER BY next_attempt, session_date LIMIT 1
    """,
        [item.id, interval, now],
    )
    if not rows:
        return None
    day, attempts = rows[0]
    window = Window(day, day + DAY)
    ref = item.references["ibkr"]
    series = next(feed.series(item, interval))
    result = fetch_window(
        store, item, interval, window, [(feed, ref, series)], now, lambda: now
    )
    if result["status"] != "unavailable":
        record_gaps(store, item, ref, series, window, now)
    with store.db.write() as con:
        delay = (
            timedelta(hours=1)
            if result["status"] == "unavailable"
            else timedelta(days=2 ** min(attempts, 5))
        )
        con.execute(
            """
            UPDATE equity_gaps SET next_attempt = ?, attempts = attempts + 1
            WHERE instrument_id = ? AND provider = 'ibkr' AND interval = ? AND session_date = ?
        """,
            [now + delay, item.id, interval, day],
        )
    return dict(result, start=str(day), end_exclusive=str(window.end))


def load_bars(feed, item, ref, series, window, now):
    zone = ZoneInfo(item.timezone)
    bars = {}
    for row in feed.fetch(item, ref, series, window, now):
        at = row.start_at
        if series.interval == "1d":
            day = at.date()
        else:
            if at.utcoffset() is None:
                raise Unavailable("missing offset in minute timestamp")
            at = at.astimezone(UTC)
            day = at.astimezone(zone).date()
            row = replace(row, start_at=at)
            if at + MINUTE > now or at.second or at.microsecond:
                continue
        if not window.start <= day < window.end:
            continue
        if series.interval == "1d" and regular_hours(item, day) == ():
            raise Unavailable("daily bar outside the exchange calendar")
        if series.interval == "1m" and series.session == "regular":
            hours = regular_hours(item, day)
            if hours is not None and (not hours or not hours[0] <= at < hours[1]):
                raise Unavailable("minute outside the exchange regular session")
        if at in bars and (bars[at] != row or bars[at].raw != row.raw):
            raise Unavailable("conflicting bars for the same timestamp")
        bars[at] = row
    return bars


def publish_bars(store, item, feed, ref, series, bars, now, clock, generation=None):
    def fetch(window):
        start = max(window.start, ref.valid_from) if ref.valid_from else window.start
        if start >= window.end:
            return []
        return load_bars(
            feed, item, ref, series, Window(start, window.end), now
        ).values()

    return adjustment.publish(
        store, item, ref, series, bars, now, clock, fetch, generation
    )


def fetch_window(store, item, interval, window, sources, now, clock):
    from .store import series_identity

    attempts = []
    for feed, ref, series in sources:
        start = max(window.start, ref.valid_from) if ref.valid_from else window.start
        provider = series.provider
        if start >= window.end:
            attempts.append(dict(provider=provider, status="outside catalog binding"))
            continue
        generation = adjustment.generation(store, item, ref, series, now)
        try:
            bars = load_bars(feed, item, ref, series, Window(start, window.end), now)
        except Unavailable as exc:
            attempt = dict(provider=provider, status="unavailable", reason=str(exc))
            if isinstance(exc, BrokerDeferred):
                attempt["deferred"] = True
            attempts.append(attempt)
            continue
        except (ValueError, KeyError, TypeError, IndexError, OverflowError):
            attempts.append(
                dict(
                    provider=provider,
                    status="unavailable",
                    reason="invalid provider payload",
                )
            )
            continue
        if not bars:
            attempts.append(dict(provider=provider, status="empty"))
            continue
        ordered = [bars[at] for at in sorted(bars)]
        try:
            inserted, refreshed = publish_bars(
                store, item, feed, ref, series, ordered, now, clock, generation
            )
        except (
            Unavailable,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            OverflowError,
        ) as exc:
            reason = (
                str(exc) if isinstance(exc, Unavailable) else "invalid provider payload"
            )
            attempts.append(
                dict(provider=provider, status="unavailable", reason=reason)
            )
            if adjustment.adjusted_daily(series):
                with store.db.read() as con:
                    pending = adjustment.refresh_state(
                        con, series_identity(item, ref, series)
                    )[1]
                if pending:
                    return dict(
                        status="unavailable", adjustment_pending=True, attempts=attempts
                    )
            continue
        return dict(
            status="ok",
            attempts=attempts,
            provider=provider,
            basis=series.basis,
            session=series.session,
            bars=len(ordered),
            revisions_written=inserted,
            **({"adjustment_refreshed": True} if refreshed else {}),
            through=ordered[-1].start_at.isoformat(),
            gaps=gaps(item, series, Window(start, window.end), bars, now),
        )
    status = "unavailable" if any(a["status"] != "empty" for a in attempts) else "empty"
    return dict(status=status, attempts=attempts)

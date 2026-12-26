"""Publish the collector summary consumed by Data Sources and synchronization monitoring."""

from datetime import datetime, timezone

from backend.common.common import atomic_write_json, load_json

from .store import existing


def utc_ms(t):
    return (
        datetime.fromtimestamp(t / 1000, timezone.utc).isoformat()
        if t is not None
        else None
    )


def coverage(db):
    """Summarize physical history and the number of distinct observation keys in each stream."""
    with existing(db) as con:
        if con is None:
            return []
        rows = con.execute("""
            SELECT instrument, feed, first_ms, last_ms, records, revisions
            FROM crypto_stream_counts ORDER BY instrument, feed
        """).fetchall()
    return [
        dict(
            instrument=instrument,
            feed=feed,
            first=utc_ms(first),
            last=utc_ms(last),
            records=records,
            revisions=revisions,
        )
        for instrument, feed, first, last, records, revisions in rows
    ]


def publish(root, st, exchange, *, failures=(), recurring=False, refresh=True):
    path = root / "state" / f"crypto_{exchange}_health.json"
    try:
        previous = load_json(path)
    except (FileNotFoundError, ValueError):
        previous = {}
    now = datetime.now(timezone.utc).isoformat()
    streams = (
        coverage(st.database_for(exchange)) if refresh else previous.get("streams", [])
    )
    # Price freshness measures completed candles. Current context or funding can remain available while bars fail.
    last_bar = max(
        (row["last"] for row in streams if row["feed"] == "bars"), default=None
    )
    summary = dict(
        status="partial" if failures and streams else "failed" if failures else "ok",
        generated_at=now,
        last_attempt_at=now,
        last_success_at=now
        if recurring and not failures
        else previous.get("last_success_at"),
        first=min((row["first"] for row in streams), default=None),
        last=max((row["last"] for row in streams), default=None),
        last_bar_at=last_bar,
        records=sum(row["records"] for row in streams),
        records_label="Market observations",
        counts={
            feed: sum(row["records"] for row in streams if row["feed"] == feed)
            for feed in sorted({row["feed"] for row in streams})
        },
        errors=[
            {"item": item.split(": ", 1)[0], "error": item.split(": ", 1)[-1]}
            for item in failures
        ],
        streams=streams,
    )
    atomic_write_json(summary, path)

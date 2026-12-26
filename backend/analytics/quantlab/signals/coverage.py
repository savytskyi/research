"""What the stored history of an instrument supports, measured rather than assumed."""

from datetime import date


from backend.markets.crypto.flow_storage import FlowStorage

from . import sources
from .engine import path_coverage
from .model import Unavailable
from .timeline import HOUR, TIMEFRAMES, iso


def report(history, instrument, start, end):
    """Bars, order books and executed trades of one instrument in the requested range."""
    instrument = history.resolve(instrument)
    source = sources.source_of(instrument)
    stored = [name for name in history.timeframes(instrument) if name != "1w"]
    bars = {}
    for timeframe in dict.fromkeys((stored[0], stored[-1])):
        try:
            path = history.bars(instrument, timeframe, start, end)
            bars[timeframe] = dict(path_coverage(path), **_observed(path))
        except Unavailable as error:
            bars[timeframe] = dict(bars=0, reason=str(error))
    result = dict(
        instrument=instrument,
        availability=history.availability,
        timeframes=list(history.timeframes(instrument)),
        bars=bars,
    )
    if source == "crypto":
        result["archives"] = _crypto_days(history.root, instrument.split(":")[0])
    if source == "depth":
        result["archives"] = _depth_days(history, instrument)
    return result


def _observed(path):
    if not len(path) or path.observed is None:
        return {}
    first, last = int(path.start[0]), int(path.end[-1])
    missing = int(path.missing(first, last))
    observed = int(path.observed.between(first, last))
    return dict(
        observed_hours=round(observed / HOUR, 1),
        missing_open_hours=round(missing / HOUR, 1),
        bar_hours=round(len(path) * TIMEFRAMES[path.timeframe] / HOUR, 1),
    )


def _crypto_days(root, exchange):
    """Days with stored files per feed of the venue. A day may still contain gaps."""
    base = FlowStorage(root).directory(exchange)
    feeds = {}
    for feed in ("books", "trades"):
        folders = (base / feed).glob("????-??-??")
        days = sorted(
            folder.name for folder in folders if any(folder.glob("*.parquet"))
        )
        feeds[feed] = dict(
            days=len(days),
            first=days[0] if days else None,
            last=days[-1] if days else None,
            absent_days=(
                date.fromisoformat(days[-1]) - date.fromisoformat(days[0])
            ).days
            + 1
            - len(days)
            if days
            else 0,
        )
    return feeds


def _depth_days(history, instrument):
    """Recorded sessions of every delivery. Books and trades come from the same recordings."""
    _, exchange, product = instrument.split(":")
    try:
        archive = sources.depth_archive(history.root, history.as_of)
    except Unavailable as error:
        return dict(reason=str(error))
    symbols = sorted(
        {
            row["symbol"]
            for _, _, _, row, _, _ in sources.depth_captures(archive, exchange, product)
        }
    )
    with archive.catalog() as con:
        days, first, last, observed, missing = con.execute(
            """SELECT count(DISTINCT session_date), min(session_date), max(session_date),
                sum(observed_ns), sum(missing_ns)
            FROM coverage_daily WHERE exchange=? AND symbol IN (SELECT unnest(?))""",
            [exchange, symbols],
        ).fetchone()
    return dict(
        contracts=symbols,
        sessions=days,
        first=str(first) if first else None,
        last=str(last) if last else None,
        observed_hours=round(float(observed or 0) / HOUR, 1),
        missing_hours=round(float(missing or 0) / HOUR, 1),
        published_at=archive.publication["published_at"],
    )


def summary(history, instruments, start, end):
    rows = {}
    for instrument in instruments:
        try:
            rows[instrument] = report(history, instrument, start, end)
        except Unavailable as error:
            rows[instrument] = dict(reason=str(error))
    return dict(
        start=iso(start), end=iso(end), as_of=iso(history.as_of), instruments=rows
    )

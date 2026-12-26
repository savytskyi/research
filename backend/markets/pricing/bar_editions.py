"""Point-in-time access to the full-session IBKR daily-bar editions."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from backend.markets.energy.pit import timestamp

NY = ZoneInfo("America/New_York")


def day_cutoff(day):
    """Exclusive end of a New York research date, including during DST changes."""
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), time.min, NY)


def known(versions, cutoff, *, inclusive=True):
    """Select the last edition observable at a timezone-aware cutoff."""
    bisect = bisect_right if inclusive else bisect_left
    i = bisect(versions, cutoff, key=lambda version: version[0])
    return versions[i - 1] if i else None


def read(con, product, *, first="0001-01-01", last="9999-12-31"):
    """Read editions in knowledge order. A pending migration provides no strict evidence."""
    table = con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name='futures_daily_bar_editions'"
    ).fetchone()
    if not table:
        return {}
    rows = con.execute(
        """SELECT con_id, session_date, first_seen_at, "open", high, low, "close"
        FROM futures_daily_bar_editions
        WHERE product=? AND what_to_show='TRADES' AND use_rth=0
          AND session_date BETWEEN ? AND ?
        ORDER BY con_id, session_date, first_seen_at, revision""",
        [product, first, last],
    ).fetchall()
    versions = defaultdict(list)
    for cid, day, at, op, hi, lo, close in rows:
        versions[(cid, day)].append((at, op, hi, lo, close))
    return dict(versions)


def encode(versions):
    return [
        [cid, day, [[at.isoformat(), *values] for at, *values in rows]]
        for (cid, day), rows in versions.items()
    ]


def decode(encoded):
    return {
        (cid, day): [(timestamp(at), *values) for at, *values in rows]
        for cid, day, rows in encoded
    }

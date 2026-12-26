"""WTI moves around dated events, read-only from the dashboard's existing IBKR CL daily bars.

Source: ``futures_daily_bars`` in ibkr.duckdb (storage layer, docs/storage.md), read with ``storage.read('ibkr')``;
nothing is written and no other project module is imported. MI_PRICE_DB (formerly the path of
data/options/options.sqlite3) only selects the application root whose storage holds the bars (:func:`price_root`).
One contract per event: the earliest CL delivery month whose last trade day is after the event's session, so both
closes in a window belong to the same contract (no roll).

An event's session is its CME trade date (New York time, rolling at 18:00 ET); a weekend event falls in the next
session. Windows: ``1d`` = prior session close -> event session close; ``3d`` = prior session close -> close two
sessions after the event session. These are price moves over the window, not attributions to the event.
"""

from datetime import datetime, timedelta
import bisect
import os
from pathlib import Path

import duckdb

import backend.storage as storage

from .db import root_from_legacy_path

try:
    from zoneinfo import ZoneInfo

    NEW_YORK = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - tzdata missing
    NEW_YORK = None

DEFAULT_PRICE_DB = (
    "data/options/options.sqlite3"  # legacy location; only used to select a root
)
PRICE_DATABASE = "ibkr"


def price_root(root):
    """Application root whose ibkr.duckdb holds the CL bars.

    MI_PRICE_DB (an override the web server may inherit) is a legacy SQLite path: ``<root>/data/options/<file>``
    selects ``<root>``; any other value cannot name a storage root and is ignored."""
    override = os.environ.get("MI_PRICE_DB")
    if override:
        legacy = root_from_legacy_path(override, DEFAULT_PRICE_DB)
        p = Path(override).expanduser()
        if legacy is None and p.parent.parts[-2:] == ("data", "options"):
            legacy = p.parent.parent.parent
        if legacy is not None:
            return legacy
    return Path(root)


def trade_date(published_at):
    dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    local = dt.astimezone(NEW_YORK) if NEW_YORK else dt - timedelta(hours=5)
    if local.hour >= 18:
        local += timedelta(days=1)
    return local.date().isoformat()


class WtiBars:
    def __init__(self, contracts):
        # {delivery_month: (local_symbol, expiration_date, [session dates], [closes])}
        self.contracts = contracts
        self.through = max((c[2][-1] for c in contracts.values() if c[2]), default=None)

    @classmethod
    def load(cls, root, since=None):
        """CL daily bars of ``root``'s ibkr.duckdb. None when the database or table is missing or unreadable (the
        UI then shows no WTI moves); a missing database file is never created by this reader."""
        st = storage.for_root(root)
        if not st.database(PRICE_DATABASE).path.exists():
            return None
        try:
            with st.read(PRICE_DATABASE) as con:
                rows = con.execute(
                    """
                    SELECT delivery_month, local_symbol, expiration_date, session_date, "close" FROM futures_daily_bars
                    WHERE product = 'CL' AND what_to_show = 'TRADES' AND use_rth = 0 AND session_date >= ?
                    ORDER BY delivery_month, session_date""",
                    [since or "0000"],
                ).fetchall()
        except (duckdb.Error, storage.StorageError, storage.LockTimeout):
            return None
        contracts = {}
        for month, symbol, expiry, session, close in rows:
            c = contracts.setdefault(month, (symbol, expiry, [], []))
            c[2].append(session)
            c[3].append(close)
        return cls(contracts)

    def move(self, published_at):
        session = trade_date(published_at)
        for month in sorted(self.contracts):
            symbol, expiry, dates, closes = self.contracts[month]
            if expiry <= session:
                continue
            i = bisect.bisect_left(
                dates, session
            )  # first session on/after the event's trade date
            if i == 0 or i > len(dates):
                return None
            base_date, base = dates[i - 1], closes[i - 1]
            out = {
                "contract": symbol,
                "base_date": base_date,
                "base_close": base,
                "session": session,
            }
            for label, offset in (("1d", 0), ("3d", 2)):
                j = i + offset
                out[label] = (
                    {
                        "date": dates[j],
                        "close": closes[j],
                        "change": round(closes[j] - base, 2),
                        "pct": round((closes[j] / base - 1) * 100, 2)
                        if base > 0
                        else None,
                    }
                    if j < len(dates) and base is not None
                    else None
                )
            return out
        return None

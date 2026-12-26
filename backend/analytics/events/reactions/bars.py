"""Local cache of IBKR historical bars and contract identities (fundamentals.duckdb tables contracts, bar_requests,
bars; formerly data/event_reactions/bars.sqlite3).

Every historical request is recorded in bar_requests under its cache key (conId, bar size,
what_to_show, session). A key that completed (status ok or empty) is never requested again, so
re-running studies or re-computing reactions issues no IBKR traffic. Bars are upserted by
(conId, bar size, what_to_show, start), so overlapping requests never duplicate them.

Intraday keys are one CME trading session; daily keys are 'through:<YYYY-MM-DD>' and cover
every session up to that date.
"""

from datetime import date, datetime, timezone
import tempfile

import pyarrow as pa

from backend.markets.energy.db import Database, root_from_legacy_path
from backend.markets.options.models import FutureContract
from backend.markets.pricing.ibkr_history import Pacer as Pacer, iso
from backend.storage import ingest

# Schema: storage/schema/fundamentals/events/0001_events.sql (contracts, bar_requests, bars).
LEGACY_PATH = "data/event_reactions/bars.sqlite3"
DONE = ("ok", "empty")
BAR_SCHEMA = pa.schema(
    [
        ("con_id", pa.int64()),
        ("bar_size", pa.string()),
        ("what_to_show", pa.string()),
        ("start", pa.string()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        ("wap", pa.float64()),
        ("trades", pa.int64()),
    ]
)


def parse(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


class BarCache:
    def __init__(self, path):
        """``path``: the former SQLite location (``<root>/data/event_reactions/bars.sqlite3`` -> that root's
        fundamentals database; another file path -> its directory as a self-contained root; ':memory:' -> a
        temporary root removed by close()). Holds no connection between operations."""
        self._temporary = (
            tempfile.TemporaryDirectory(prefix="bars_")
            if str(path) == ":memory:"
            else None
        )
        self.root = root_from_legacy_path(
            path, LEGACY_PATH, temporary=lambda: self._temporary.name
        )
        self.db = Database(self.root, "events.reactions")

    def close(self):
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    # Contracts -----------------------------------------------------------------------------------
    def upsert_contracts(self, product, futures, seen_at):
        with self.db:
            for f in futures:
                self.db.execute(
                    "INSERT INTO contracts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(con_id) DO UPDATE SET "
                    "local_symbol=excluded.local_symbol, contract_month=excluded.contract_month, "
                    "last_trade_date=excluded.last_trade_date, real_expiration_date=excluded.real_expiration_date, "
                    "last_trade_time=excluded.last_trade_time, time_zone=excluded.time_zone",
                    (
                        f.con_id,
                        product,
                        f.symbol,
                        f.local_symbol,
                        f.exchange,
                        f.currency,
                        f.trading_class,
                        str(f.contract_month)[:6],
                        f.last_trade_date,
                        f.real_expiration_date,
                        f.last_trade_time,
                        f.time_zone,
                        f.multiplier,
                        iso(seen_at),
                    ),
                )

    def catalog(self):
        """{product: [FutureContract]} of every cached identity, expired ones included."""
        result = {}
        for r in self.db.execute(
            "SELECT * FROM contracts ORDER BY product, contract_month"
        ):
            result.setdefault(r["product"], []).append(
                FutureContract(
                    con_id=r["con_id"],
                    symbol=r["symbol"],
                    local_symbol=r["local_symbol"],
                    exchange=r["exchange"],
                    currency=r["currency"],
                    contract_month=r["contract_month"],
                    last_trade_date=r["last_trade_date"],
                    multiplier=r["multiplier"],
                    trading_class=r["trading_class"],
                    real_expiration_date=r["real_expiration_date"] or "",
                    last_trade_time=r["last_trade_time"] or "",
                    time_zone=r["time_zone"] or "",
                )
            )
        return result

    def contract_exchange(self, con_id):
        row = self.db.execute(
            "SELECT exchange FROM contracts WHERE con_id=?", (con_id,)
        ).fetchone()
        return row["exchange"] if row else None

    # Requests ------------------------------------------------------------------------------------
    def request(self, con_id, bar_size, what, session):
        row = self.db.execute(
            "SELECT * FROM bar_requests WHERE con_id=? AND bar_size=? AND what_to_show=? AND session=?",
            (con_id, bar_size, what, session),
        ).fetchone()
        return dict(row) if row else None

    def is_cached(self, con_id, bar_size, what, session, retry=()):
        """Completed keys are never re-requested; 'empty'/'not_entitled' only when named in ``retry``."""
        row = self.request(con_id, bar_size, what, session)
        return (
            row is not None
            and row["status"] in DONE + ("not_entitled",)
            and row["status"] not in retry
        )

    def daily_covered(self, con_id, bar_size, what, through):
        """True when a completed daily request already covers sessions up to ``through``."""
        rows = self.db.execute(
            "SELECT session FROM bar_requests WHERE con_id=? AND bar_size=? AND what_to_show=? "
            "AND status IN ('ok', 'empty') AND session LIKE 'through:%'",
            (con_id, bar_size, what),
        )
        return any(r["session"][len("through:") :] >= str(through) for r in rows)

    def record(
        self,
        con_id,
        bar_size,
        what,
        session,
        status,
        bars,
        *,
        end_at=None,
        duration=None,
        error=None,
        now=None,
    ):
        """Store one request outcome and its bars atomically. bars: [{start, open, high, low, close, volume, wap, trades}]."""
        now = now or datetime.now(timezone.utc)
        with self.db:
            previous = self.request(con_id, bar_size, what, session)
            attempts = (previous["attempts"] + 1) if previous else 1
            self.db.execute(
                "INSERT OR REPLACE INTO bar_requests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    con_id,
                    bar_size,
                    what,
                    session,
                    status,
                    end_at,
                    duration,
                    len(bars),
                    error,
                    attempts,
                    iso(now),
                ),
            )
            if bars:  # set-based upsert; a start repeated in one batch keeps its last bar, as INSERT OR REPLACE did
                with self.db.write() as con:
                    ingest.upsert(
                        con.con,
                        "bars",
                        pa.Table.from_pylist(
                            [
                                dict(
                                    con_id=con_id,
                                    bar_size=bar_size,
                                    what_to_show=what,
                                    start=b["start"],
                                    open=b.get("open"),
                                    high=b.get("high"),
                                    low=b.get("low"),
                                    close=b["close"],
                                    volume=b.get("volume"),
                                    wap=b.get("wap"),
                                    trades=b.get("trades"),
                                )
                                for b in bars
                            ],
                            schema=BAR_SCHEMA,
                        ),
                        keys=["con_id", "bar_size", "what_to_show", "start"],
                    )

    # Reads ---------------------------------------------------------------------------------------
    def intraday(self, con_id, bar_size, what, start, end):
        """[(start datetime UTC, close, volume)] with start in [start, end)."""
        rows = self.db.execute(
            "SELECT start, close, volume FROM bars WHERE con_id=? AND bar_size=? AND what_to_show=? "
            "AND start>=? AND start<? ORDER BY start",
            (con_id, bar_size, what, iso(start), iso(end)),
        )
        return [(parse(r["start"]), r["close"], r["volume"] or 0.0) for r in rows]

    def intraday_many(self, con_ids, bar_size, what, start, end):
        """{con_id: [(start datetime UTC, close, volume)]} for all ``con_ids`` with start in [start, end)."""
        ids = sorted(set(con_ids))
        result = {cid: [] for cid in ids}
        if not ids:
            return result
        rows = self.db.execute(
            "SELECT con_id, start, close, volume FROM bars "
            "WHERE con_id = ANY(?::BIGINT[]) AND bar_size=? AND what_to_show=? "
            "AND start>=? AND start<? ORDER BY con_id, start",
            (ids, bar_size, what, iso(start), iso(end)),
        )
        for r in rows:
            result[r["con_id"]].append(
                (parse(r["start"]), r["close"], r["volume"] or 0.0)
            )
        return result

    def daily(self, con_id, bar_size, what):
        """{session date: close}."""
        rows = self.db.execute(
            "SELECT start, close FROM bars WHERE con_id=? AND bar_size=? AND what_to_show=?",
            (con_id, bar_size, what),
        )
        return {date.fromisoformat(r["start"][:10]): r["close"] for r in rows}

    def daily_many(self, con_ids, bar_size, what):
        """{con_id: {session date: close}} for all ``con_ids``."""
        ids = sorted(set(con_ids))
        result = {cid: {} for cid in ids}
        if not ids:
            return result
        rows = self.db.execute(
            "SELECT con_id, start, close FROM bars "
            "WHERE con_id = ANY(?::BIGINT[]) AND bar_size=? AND what_to_show=?",
            (ids, bar_size, what),
        )
        for r in rows:
            result[r["con_id"]][date.fromisoformat(r["start"][:10])] = r["close"]
        return result

    def summary(self):
        counts = {
            f"{r['bar_size']}/{r['status']}": r["n"]
            for r in self.db.execute(
                "SELECT bar_size, status, COUNT(*) n FROM bar_requests GROUP BY bar_size, status"
            )
        }
        return dict(
            contracts=self.db.execute("SELECT COUNT(*) FROM contracts").fetchone()[0],
            bars=self.db.execute("SELECT COUNT(*) FROM bars").fetchone()[0],
            requests=counts,
            errors=[
                dict(r)
                for r in self.db.execute(
                    "SELECT con_id, bar_size, session, status, error, attempts FROM bar_requests "
                    "WHERE status NOT IN ('ok', 'empty') ORDER BY requested_at DESC LIMIT 20"
                )
            ],
        )

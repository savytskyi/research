"""The read-only historical inputs offered to signals and outcomes."""

from pathlib import Path

import numpy as np

from backend.markets.crypto import book_validity, market_history
from backend.markets.crypto.flow_api import analytical_connection
from backend.markets.crypto.flow_storage import FlowStorage

from . import sources
from .bars import receipt_grace, resample, weekly
from .model import NEVER, STRICT, Unavailable
from .timeline import DAY, HOUR, TIMEFRAMES

MS = 1_000_000


class History:
    """Inputs known by ``as_of`` under one availability mode, cached for a single run.

    ``strict`` dates every input by recorded receipt or publication evidence.
    ``reconstructed`` assumes a market bar was usable at its close.
    """

    def __init__(self, root, *, availability=STRICT, as_of, cache=None):
        self.root = Path(root)
        self.availability = availability
        self.as_of = as_of
        self.cache = Path(cache) if cache else None
        self._bars = {}
        self._cache = {}

    @property
    def strict(self):
        return self.availability == STRICT

    def cached(self, key, load):
        """Share an expensive input between signals of the same run."""
        if key not in self._cache:
            self._cache[key] = load()
        return self._cache[key]

    @staticmethod
    def resolve(instrument):
        """Expand a short name to the venue-specific instrument it stands for."""
        return sources.ALIASES.get(instrument, instrument)

    def timeframes(self, instrument):
        return sources.NATIVE[sources.source_of(self.resolve(instrument))]

    def bars(self, instrument, timeframe, start, end):
        """Completed bars that start at or after ``start`` and end by ``end``."""
        instrument = self.resolve(instrument)
        if timeframe not in self.timeframes(instrument):
            raise Unavailable(
                f"{instrument} has no {timeframe} bars. "
                f"Choose {', '.join(self.timeframes(instrument))}."
            )
        end = min(end, self.as_of)
        key = instrument, timeframe
        if timeframe == "1d" and sources.source_of(instrument) in ("equity", "ibkr"):
            # These loaders read every session at once.
            wanted_from, wanted_to = 0, self.as_of
        else:
            wanted_from, wanted_to = start, end
        held = self._bars.get(key)
        if held is None or wanted_from < held[0] or wanted_to > held[1]:
            low = wanted_from if held is None else min(wanted_from, held[0])
            high = wanted_to if held is None else max(wanted_to, held[1])
            held = self._bars[key] = low, high, self._load(*key, low, high)
        bars = held[2]
        first = np.searchsorted(bars.start, start)
        return bars.take(slice(first, np.searchsorted(bars.end, end, "right")))

    def _load(self, instrument, timeframe, start, end):
        source = sources.source_of(instrument)
        step = TIMEFRAMES[timeframe]
        if timeframe == "1w":
            return weekly(
                self.bars(instrument, "1d", start - step, end),
                receipt_grace(step, self.strict),
            )
        if source == "equity":
            return sources.equity_daily(
                self.root, instrument.split(":", 1)[1], self.strict, self.as_of
            )
        if source == "crypto":
            return sources.crypto_bars(
                self.root, instrument, timeframe, start, end, self.strict, self.as_of
            )
        if source == "ibkr" and timeframe == "1d":
            return sources.futures_daily(
                self.root, instrument.split(":")[1], self.strict, self.as_of
            )
        base = "15m" if source == "ibkr" else "1m"
        if timeframe != base:
            lower = start // step * step
            return resample(
                self.bars(instrument, base, lower, end),
                timeframe,
                step,
                receipt_grace(step, self.strict),
            )
        if source == "ibkr":
            return sources.futures_intraday(
                self.root, instrument.split(":")[1], self.strict, self.as_of
            )
        return sources.depth_minutes(
            self.root, instrument, start, end, self.strict, self.as_of, self.cache
        )

    def _flow(self, instrument, start, end, limit):
        instrument = self.resolve(instrument)
        if sources.source_of(instrument) != "crypto":
            raise Unavailable("Read recorded futures depth with archive()")
        if not start < end or end - start > limit:
            raise Unavailable("Request a shorter window and read a long range in steps")
        store = FlowStorage(self.root)
        return instrument, store, min(end, self.as_of)

    def trades(self, instrument, start, end):
        """Executed crypto trades in one window of up to a day, one row per venue ID.

        ``available`` is the first recorded receipt, or NEVER for a backfilled print
        without one. ``side`` is +1 for an aggressive buy, -1 for a sell, 0 if unknown.
        """
        instrument, store, end = self._flow(instrument, start, end, DAY)
        exchange = instrument.split(":")[0]
        with store.read_lock((exchange,)), analytical_connection() as con:
            files = store.files(exchange, "trades", start // MS, -(-end // MS))
            if not files:
                raise Unavailable(f"{instrument} has no recorded trades in this window")
            con.from_parquet(files, union_by_name=True).create_view("prints")
            receipt = (
                "received_ms"
                if "received_ms" in con.table("prints").columns
                else "NULL::BIGINT"
            )
            rows = con.execute(
                f"""SELECT min(time_us) * 1000 AS time,
                    CASE WHEN min({receipt}) IS NULL THEN {NEVER}
                        ELSE greatest(min({receipt}) * {MS}, min(time_us) * 1000) END AS available,
                    arg_min(price, time_us)::DOUBLE AS price,
                    arg_min(quantity, time_us)::DOUBLE AS quantity,
                    CASE any_value(side) WHEN 'buy' THEN 1 WHEN 'sell' THEN -1 ELSE 0 END AS side,
                    id
                FROM prints WHERE instrument=? AND time_us>=? AND time_us<?
                GROUP BY id ORDER BY time, id""",
                [instrument, start // 1000, -(-end // 1000)],
            ).fetchnumpy()
        return {
            name: np.asarray(values, object) if name == "id" else np.asarray(values)
            for name, values in rows.items()
        }

    def books(self, instrument, start, end, step=5000, raw=False):
        """The last validated crypto book in each ``step`` milliseconds, up to six hours.

        Each row is ``{time, available, bids, asks, state}`` with [price, quantity] levels
        from the best price outward. A step without a usable book has no row: compare
        ``time`` with the evaluation instant and never carry a book across a gap.

        Books that were stale when saved, or whose age is unknown, are left out. A window
        that holds only such books raises Unavailable, which differs from an empty list.
        ``raw`` returns the books as archived, each with its ``state``
        (``backend.markets.crypto.book_validity``). It is for inspection, not for signals.
        """
        instrument, store, end = self._flow(instrument, start, end, 6 * HOUR)
        if step < 1000:
            raise Unavailable("Books are sampled at one second or longer")
        exchange = instrument.split(":")[0]
        with store.read_lock((exchange,)), analytical_connection() as con:
            files = store.files(exchange, "books", start // MS, -(-end // MS))
            if not files:
                raise Unavailable(f"{instrument} has no recorded books in this window")
            con.from_parquet(files, union_by_name=True).create_view("books")
            columns = con.table("books").columns
            receipt = "available_ms" if "available_ms" in columns else "NULL::BIGINT"
            state = book_validity.book_state(columns, instrument)
            valid = "TRUE" if raw else f"state='{book_validity.VALIDATED}'"

            def levels(side):
                return f"list_transform({side}, lambda x: [x.price::DOUBLE, x.quantity::DOUBLE])"

            rows = con.execute(
                f"""SELECT time_ms, {receipt}, {levels("bids")}, {levels("asks")}, {state} AS state
                FROM books WHERE instrument=? AND time_ms>=? AND time_ms<?
                  AND {valid} AND len(bids)>0 AND len(asks)>0
                QUALIFY row_number() OVER (PARTITION BY time_ms // ? ORDER BY time_ms DESC)=1
                ORDER BY time_ms""",
                [instrument, -(-start // MS), -(-end // MS), step],
            ).fetchall()
            if not rows and not raw:
                refused = con.execute(
                    f"""SELECT {state} AS state, count(*) FROM books
                    WHERE instrument=? AND time_ms>=? AND time_ms<? GROUP BY 1 ORDER BY 2 DESC""",
                    [instrument, -(-start // MS), -(-end // MS)],
                ).fetchall()
                refused = [row for row in refused if row[0] != book_validity.VALIDATED]
                if refused:
                    raise Unavailable(
                        f"{instrument} has no usable book in this window. Recorded but not used: "
                        + ", ".join(
                            f"{count} {book_validity.WORDS.get(name, name)}"
                            for name, count in refused
                        )
                    )
        return [
            dict(
                time=stamp * MS,
                available=max(received, stamp) * MS if received is not None else NEVER,
                bids=bids,
                asks=asks,
                state=state,
            )
            for stamp, received, bids, asks, state in rows
        ]

    def archive(self, operation, **request):
        """The existing archive commands (docs/plugins.md), bounded by the research cutoff.

        ``market-depth-events`` and ``market-depth-book`` replay futures recordings.
        ``incremental-events`` returns every recorded book change of a crypto listing.
        """
        if operation.startswith("market-depth-"):
            request["cutoff_ns"] = min(request.get("cutoff_ns", self.as_of), self.as_of)
        elif max(request.get("stop") or 0, request.get("cutoff") or 0) * MS > self.as_of:  # fmt: skip
            raise Unavailable("The request extends past the research cutoff")
        return market_history.query(self.root, operation, request)

"""Bar loaders over the existing futures, crypto and Market Depth stores."""

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from uuid import uuid4

from exchange_calendars import get_calendar
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

import backend.storage as storage
from backend.common.testguard import check_write_path
from backend.markets.crypto import store as crypto_store
from backend.markets.crypto.model import EXCHANGES
from backend.markets.energy.db import Connection
from backend.markets.energy.pit import timestamp
from backend.markets.market_depth import coverage as depth_coverage
from backend.markets.market_depth import selection
from backend.markets.market_depth.api import _withheld_sql
from backend.markets.market_depth.archive_queries import event_db
from backend.markets.market_depth.depth_archive import DepthArchive
from backend.markets.market_depth.depth_import import (
    CatalogError,
    NotConfigured,
    host_config,
)
from backend.markets.pricing import contract_editions
from backend.markets.pricing.clprices import ROLL_DAYS
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION, sessions
from backend.markets.pricing.contracts import source_config
from backend.markets.pricing.futures_history import known_identities

from ..futures_roll import DELIVERY_MONTHS, VerifiedRollSchedule
from .bars import Bars, assemble, receipt_grace, runs
from .model import NEVER, Unavailable
from .timeline import (
    DAY,
    HOUR,
    MINUTE,
    SECOND,
    TIMEFRAMES,
    Intervals,
    globex_closures,
    nanoseconds,
    new_york,
)
from backend.common.common import finite_float

MS = 1_000_000
QUIET = HOUR  # IBKR returns no bar for a quarter hour without trades
CACHE_VERSION = 1
BAR_FIELDS = ("open", "high", "low", "close", "volume")
NATIVE = {
    "ibkr": ("15m", "30m", "1h", "2h", "4h", "1d", "1w"),
    "depth": ("1m", "5m", "15m", "30m", "1h", "2h", "4h"),
    "crypto": tuple(TIMEFRAMES),
    "equity": ("1d", "1w"),
}


def futures_spec(root, product):
    found = (s for s in source_config(root)["sources"] if s["type"] == "ibkr")
    spec = next(found, {"products": {}})["products"].get(product)
    if spec is None:
        raise Unavailable(f"{product} has no stored listed futures bars")
    return spec


def _database(root, name):
    db = storage.for_root(root).database(name)
    if not db.path.exists():
        raise Unavailable(f"The {name} history database is not available")
    return db


def futures_daily(root, product, strict, as_of):
    """Listed contract sessions joined at the existing verified roll."""
    spec = futures_spec(root, product)
    if product not in DELIVERY_MONTHS:
        raise Unavailable(f"{product} has no verified delivery schedule")
    with _database(root, "ibkr").read() as con:
        if strict:
            editions = contract_editions.read(
                Connection(con), product, spec, require_last_trade=True
            )
            rows = con.execute(
                """SELECT con_id, session_date, "open", high, low, "close", volume, first_seen_at
                FROM futures_daily_bar_editions
                WHERE product=? AND what_to_show='TRADES' AND use_rth=0
                QUALIFY row_number() OVER (PARTITION BY con_id, session_date
                    ORDER BY first_seen_at, revision)=1""",
                [product],
            ).fetchall()
        else:
            contracts = known_identities(
                Connection(con), product, spec, require_last_trade=True
            )
            rows = con.execute(
                """SELECT con_id, session_date, "open", high, low, "close", volume, NULL
                FROM futures_daily_bars
                WHERE product=? AND what_to_show='TRADES' AND use_rth=0""",
                [product],
            ).fetchall()
    if not rows:
        raise Unavailable(f"{product} has no stored daily bars")
    marks = {(row[0], row[1]): row[2:] for row in rows}
    seen = {}
    for _, day, *_, at in rows:
        if at is not None:
            seen[day] = min(seen.get(day, at), at)
    days = sessions(min(row[1] for row in rows), max(row[1] for row in rows))
    history = contract_editions.ContractHistory(editions) if strict else None
    schedules = {}

    def schedule(day):
        if not strict:
            return schedules.setdefault(0, VerifiedRollSchedule(contracts, product))
        if day not in seen:
            return None
        catalog = history.at(seen[day] + timedelta(microseconds=1))
        return schedules.setdefault(id(catalog), VerifiedRollSchedule(catalog, product))

    return _join_sessions(product, days, marks, schedule, as_of, strict)


def _join_sessions(product, days, marks, schedule, as_of, strict):
    rows, held, previous, segment, offset = [], None, None, 0, 0.0
    names = {}
    for position, day in enumerate(days):
        plan = schedule(day)
        contract = plan.contract_at(day) if plan else None
        mark = marks.get((contract, day))
        if mark is None or any(finite_float(value) is None for value in mark[:4]):
            continue
        close = new_york(date.fromisoformat(day), 17)
        available = max(close, nanoseconds(mark[5])) if mark[5] is not None else close
        joined, leaving = previous == position - 1, np.nan
        if joined and contract != held:
            outgoing = marks.get((held, day))
            level = finite_float(outgoing[3]) if outgoing else None
            if level is None or not plan.adjacent(held, contract):
                joined = False
            else:
                offset += level - finite_float(mark[3])
                leaving = (
                    np.nan
                    if finite_float(outgoing[0]) is None
                    else finite_float(outgoing[0])
                )
                if outgoing[5] is not None:
                    available = max(available, nanoseconds(outgoing[5]))
        if not joined:
            segment, offset = segment + 1, 0.0
        names[contract] = plan.months[contract]
        held, previous = contract, position
        if available > as_of:
            # Not received by the cutoff. The bars around it are not consecutive then.
            previous = None
            continue
        rows.append((close, available, *map(finite_float, mark[:5]), offset, segment, f"{product} {names[contract]}", leaving))  # fmt: skip
    if not rows:
        raise Unavailable(f"{product} has no verified daily bars by the cutoff")
    (
        end,
        available,
        op,
        high,
        low,
        close,
        volume,
        offsets,
        segments,
        contract,
        leaving,
    ) = (np.array(column, object) for column in zip(*rows))
    end = end.astype(np.int64)
    closed = globex_closures(int(end[0]) - 10 * DAY, int(end[-1]) + 15 * DAY)
    calendar = sessions(days[0], str(date.fromisoformat(days[-1]) + timedelta(days=14)))
    closes = np.array([new_york(date.fromisoformat(day), 17) for day in calendar])
    index = np.searchsorted(closes, end)
    opening = np.append(end[0] - DAY, closes)[index]
    return Bars(
        start=closed.leave(opening),
        end=end,
        available=available.astype(np.int64),
        open=op.astype(float),
        high=high.astype(float),
        low=low.astype(float),
        close=close.astype(float),
        volume=np.array([np.nan if v is None else v for v in volume], float),
        offset=offsets.astype(float),
        segment=segments.astype(np.int64),
        contract=contract,
        expires=closes[np.minimum(index + 1, len(closes) - 1)]
        + receipt_grace(DAY, strict),
        timeframe="1d",
        closed=closed,
        roll_open=leaving.astype(float),
        provenance=dict(
            source="IBKR listed futures sessions",
            venue=None,
            roll=f"{ROLL_DAYS} sessions before last trade",
            roll_method_version=LISTED_ROLL_VERSION,
            availability="first collected edition"
            if strict
            else "17:00 New York session close, assumed",
        ),
    )


def futures_intraday(root, product, strict, as_of):
    """Front-contract quarter-hour bars. No stored close joins two contracts."""
    futures_spec(root, product)
    with _database(root, "ibkr").read() as con:
        rows = con.execute(
            """SELECT bar_time, delivery_month, "open", high, low, "close", volume, fetched_at
            FROM futures_intraday_bars
            WHERE product=? AND bar_size='15 mins' AND what_to_show='TRADES'
            QUALIFY row_number() OVER (PARTITION BY bar_time ORDER BY expiration_date)=1
            ORDER BY bar_time""",
            [product],
        ).fetchall()
        receipts = con.execute(
            """WITH fetches AS (
                SELECT DISTINCT con_id, fetched_at FROM futures_intraday_bars
                WHERE product=? AND bar_size='15 mins' AND what_to_show='TRADES'
            ), following AS (
                SELECT fetched_at, lead(fetched_at) OVER (PARTITION BY con_id ORDER BY fetched_at) AS later
                FROM fetches
            )
            SELECT f.fetched_at, max(f.later), min(r.finished_at) FROM following f
            LEFT JOIN futures_intraday_runs r
                ON r.started_at <= f.fetched_at AND r.finished_at >= f.fetched_at
            GROUP BY f.fetched_at""",
            [product],
        ).fetchall()
    if not rows:
        raise Unavailable(f"{product} has no stored 15-minute bars")
    # fetched_at is when the request began. The run's end bounds the receipt, and so
    # does the next request for the same contract once the run log is trimmed.
    known = {
        fetched: nanoseconds(timestamp(finished or later))
        if finished or later
        else NEVER
        for fetched, later, finished in receipts
    }
    start = np.array([nanoseconds(timestamp(row[0])) for row in rows], np.int64)
    step = TIMEFRAMES["15m"]
    available = np.array([known[row[7]] if strict else 0 for row in rows], np.int64)
    keep = np.maximum(available, start + step) <= as_of
    columns = {
        name: np.array([np.nan if row[i] is None else row[i] for row in rows], float)[
            keep
        ]
        for i, name in enumerate(BAR_FIELDS, 2)
    }
    start = start[keep]
    if not len(start):
        raise Unavailable(f"{product} has no 15-minute bars by the cutoff")
    closed = globex_closures(int(start[0]) - 5 * DAY, int(start[-1]) + 10 * DAY)
    return assemble(
        dict(
            columns,
            start=start,
            available=available[keep],
            contract=np.array([f"{product} {row[1]}" for row in rows], object)[keep],
        ),
        step,
        "15m",
        closed,
        runs(start, step, closed, QUIET),
        receipt_grace(step, strict),
        dict(
            source="IBKR 15-minute trades",
            venue=None,
            roll="front contract until last trade, without a price join",
            availability="collection run end" if strict else "bar close, assumed",
        ),
    )


@lru_cache(maxsize=8)
def equity_sessions(first, last):
    """(opens, closes) of the regular US equity sessions between two dates."""
    calendar = get_calendar("XNYS", start=first, end=last)
    return tuple(
        column.astype("datetime64[ns, UTC]").astype("int64").to_numpy()
        for column in (calendar.schedule["open"], calendar.schedule["close"])
    )


def equity_daily(root, listing, strict, as_of):
    """Regular sessions of one US listing or index, on the latest split-adjusted basis."""
    if strict:
        raise Unavailable(
            "Equity bars are restated after splits, so their first editions are not comparable. "
            "Choose reconstructed availability."
        )
    with _database(root, "equities").read() as con:
        rows = con.execute(
            """WITH daily AS (
                SELECT b.*, max(session_date) OVER (
                    PARTITION BY provider, reference, basis, session) AS latest
                FROM equity_latest_bars b JOIN equity_instruments i ON i.id = b.instrument_id
                WHERE instrument_id=? AND interval='1d' AND origin='historical'
                  AND basis IN ('split_adjusted', 'index_level')
                  AND timezone IN ('America/New_York', 'America/Chicago')
            )
            SELECT session_date, "open", high, low, "close", volume, provider, basis FROM daily
            QUALIFY dense_rank() OVER (ORDER BY latest DESC, provider <> 'ibkr',
                provider, basis, session, reference)=1
            ORDER BY session_date""",
            [listing],
        ).fetchall()
    rows = [
        row
        for row in rows
        if all(finite_float(value) is not None for value in row[1:5])
    ]
    if not rows:
        raise Unavailable(f"equity:{listing} has no stored daily bars")
    opens, closes = equity_sessions(
        str(rows[0][0] - timedelta(days=10)), str(rows[-1][0] + timedelta(days=30))
    )
    days = {stamp // DAY: i for i, stamp in enumerate(closes.tolist())}
    epoch = date(1970, 1, 1)
    held = [(days.get((row[0] - epoch).days), row) for row in rows]
    held = [(i, row) for i, row in held if i is not None and closes[i] <= as_of]
    if not held:
        raise Unavailable(f"equity:{listing} has no daily bars by the cutoff")
    order = np.array([i for i, _ in held])
    columns = {
        name: np.array([np.nan if row[k] is None else row[k] for _, row in held], float)
        for k, name in enumerate(BAR_FIELDS, 1)
    }
    return Bars(
        start=opens[order],
        end=closes[order],
        available=closes[order],
        **columns,
        offset=np.zeros(len(order)),
        segment=np.cumsum(np.diff(order, prepend=order[0]) > 1),
        contract=np.full(len(order), f"equity:{listing}", object),
        expires=closes[order + 1],
        timeframe="1d",
        closed=Intervals(zip(closes[:-1], opens[1:])),
        sessions=closes,
        provenance=dict(
            source="Regular-session daily bars",
            venue=None,
            provider=held[0][1][6],
            basis=held[0][1][7],
            availability="session close, assumed",
        ),
    )


def crypto_bars(root, instrument, timeframe, start, end, strict, as_of):
    """Venue candles. A bucket needs every one-minute bar."""
    exchange = instrument.split(":", 1)[0]
    if exchange not in EXCHANGES:
        raise Unavailable(f"{instrument} has no stored candles")
    step = TIMEFRAMES[timeframe]
    lower, upper = start // step * step // MS, min(end, as_of) // MS
    # Venue-closed candles can arrive up to a second early by the local clock. Anything
    # earlier was still forming. Availability is never before the candle's end.
    chosen = f"""SELECT * FROM crypto_observations
        WHERE instrument=? AND feed='bars' AND time_ms>=? AND time_ms<? AND received_ns<=?
          AND received_ns >= (time_ms + 59000) * 1000000
        QUALIFY row_number() OVER (PARTITION BY time_ms
            ORDER BY received_ns {"ASC" if strict else "DESC"})=1"""
    params = [instrument, lower, upper, as_of]
    size = step // MS
    with crypto_store.existing(storage.for_root(root).database_for(exchange)) as con:
        if con is None:
            raise Unavailable(f"{exchange} history is not available")
        rows = con.execute(
            f"""SELECT time_ms // {size} * {size} * {MS} AS start, count(*) AS n,
                arg_min("open", time_ms)::DOUBLE AS "open", max(high)::DOUBLE AS high,
                min(low)::DOUBLE AS low, arg_max("close", time_ms)::DOUBLE AS "close",
                sum(volume)::DOUBLE AS volume, max(received_ns) AS available
            FROM ({chosen}) GROUP BY 1 ORDER BY 1""",
            params,
        ).fetchnumpy()
        spans = con.execute(
            f"""SELECT min(time_ms) * {MS}, (max(time_ms) + 60000) * {MS} FROM (
                SELECT time_ms, time_ms - 60000 * row_number() OVER (ORDER BY time_ms) AS island
                FROM ({chosen}))
            GROUP BY island ORDER BY 1""",
            params,
        ).fetchall()
    complete = np.asarray(rows.pop("n")) == step // MINUTE
    rows = {name: np.asarray(values)[complete] for name, values in rows.items()}
    count = int(complete.sum())
    if not strict:
        rows["available"] = np.zeros(count, np.int64)
    rows["contract"] = np.full(count, instrument, object)
    return assemble(
        rows,
        step,
        timeframe,
        Intervals(),
        Intervals(spans),
        receipt_grace(step, strict, 5 * MINUTE),
        dict(
            source=f"{exchange} one-minute candles",
            venue=exchange,
            incomplete_buckets=int((~complete).sum()),
            availability="first receipt" if strict else "bar close, assumed",
        ),
    )


def depth_archive(root, as_of):
    try:
        archive = DepthArchive(host_config(root), state=Path(root) / "state")
    except (NotConfigured, CatalogError, OSError) as error:
        raise Unavailable("The Depth Archive is not available") from error
    published = archive.publication.get("published_at")
    if not published or nanoseconds(published) > as_of:
        raise Unavailable("The Depth Archive was published after the research cutoff")
    return archive


def depth_captures(archive, exchange, product):
    """Published recordings of one futures root, with contract and expiry."""
    captures = []
    for source, recording in sorted(archive.recordings.items()):
        published = archive.publication["sources"].get(source)
        if recording["status"] != "complete" or not published or not published.get("spans"):  # fmt: skip
            continue
        for row in (recording.get("coverage") or {}).get("instruments", ()):
            kind = row.get("instrument_type") or ""
            if row.get("exchange") != exchange or not kind.startswith("FUT"):
                continue
            latest = datetime.fromtimestamp(
                row["max_timestamp_ns"] // SECOND, timezone.utc
            ).date()
            contract = archive.contract(exchange, row["symbol"], kind, latest)
            delivery = selection.delivery_month(contract)
            if contract.root != product or delivery is None:
                continue
            last = selection.last_trading_date(contract, selection.expiry(contract))
            captures.append((source, recording, published, row, delivery, last))
    return captures


def _prints(cache, archive, source, aliases):
    """One-minute trade summaries of an immutable recording, computed once.

    A recording can hold several deliveries. One scan summarizes all of them.
    """
    recording = archive.recordings[source]
    published = archive.publication["sources"][source]
    windows = [w for w in published.get("withheld", []) if w["alias"] in aliases]
    identity = repr(
        (
            CACHE_VERSION,
            recording["output_sha256"],
            aliases,
            published["spans"],
            windows,
        )
    )
    path = cache and cache / f"{sha256(identity.encode()).hexdigest()}.parquet"
    if path and path.is_file():
        return pq.read_table(path)
    spans = " OR ".join(
        f"(sequence >= {int(a)} AND sequence < {int(b)})" for a, b in published["spans"]
    )
    raw = str(archive.raw_path(recording))
    with event_db(threads=2) as con:
        # An instrument whose tick or size changes inside a recording has no single unit.
        con.execute(
            """CREATE TEMP TABLE units AS
            SELECT alias, any_value(pips) AS tick, any_value(size) AS size FROM (
                SELECT DISTINCT alias, pips, coalesce(size_multiplier, 1) AS size
                FROM read_parquet($raw)
                WHERE tag=0 AND alias IN (SELECT unnest($aliases))
            ) GROUP BY alias HAVING count(*)=1 AND min(pips)>0 AND min(size)>0""",
            dict(raw=raw, aliases=aliases),
        )
        table = con.sql(
            f"""WITH minutes AS (
                SELECT alias, timestamp_ns // {MINUTE} * {MINUTE} AS start,
                    min(timestamp_ns) AS first, max(timestamp_ns) AS last,
                    arg_min(price_ticks, sequence) AS "open", max(price_ticks) AS high,
                    min(price_ticks) AS low, arg_max(price_ticks, sequence) AS "close",
                    sum(quantity) AS volume
                FROM read_parquet($raw)
                WHERE tag=1 AND alias IN (SELECT alias FROM units)
                  AND NOT coalesce(is_otc, FALSE) AND isfinite(price_ticks) AND quantity > 0
                  AND ({spans}) AND NOT {_withheld_sql(windows)}
                GROUP BY ALL
            )
            SELECT alias, start, first, last, "open" * tick AS "open", high * tick AS high,
                low * tick AS low, "close" * tick AS "close", volume / size AS volume
            FROM minutes JOIN units USING (alias) ORDER BY alias, start""",
            params=dict(raw=raw),
        ).to_arrow_table()
    if path:
        check_write_path(path, "QuantLab trade bars")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            pq.write_table(table, temporary, compression="zstd")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return table


def _capture_span(archive, gaps, source, published, row):
    lost = [
        (start, end)
        for start, end, reason in gaps.get((source, row["alias"]), ())
        if reason in depth_coverage.MISSING
    ]
    lost.extend(
        (w["start_ns"], w["end_ns"])
        for w in published.get("withheld", [])
        if w["alias"] == row["alias"]
    )
    return depth_coverage.subtract(
        [(row["min_timestamp_ns"], row["max_timestamp_ns"])], lost
    )


def depth_minutes(root, instrument, start, end, strict, as_of, cache):
    """Minute bars from recorded trades of the nearest recorded delivery per session."""
    _, exchange, product = instrument.split(":")
    archive = depth_archive(root, as_of)
    captures = [
        item
        for item in depth_captures(archive, exchange, product)
        if item[3]["min_timestamp_ns"] < end and item[3]["max_timestamp_ns"] > start
    ]
    if not captures:
        raise Unavailable(f"{instrument} has no published recordings in this range")
    with archive.catalog() as con:
        gaps = {
            key: [row[2:] for row in rows]
            for key, rows in groupby(
                con.execute(
                    """SELECT source, alias, start_ns, end_ns, reason FROM coverage_gaps
                    WHERE exchange=? ORDER BY source, alias, start_ns""",
                    [exchange],
                ).fetchall(),
                key=lambda row: row[:2],
            )
        }
    low = min(item[3]["min_timestamp_ns"] for item in captures)
    high = max(item[3]["max_timestamp_ns"] for item in captures)
    closed = globex_closures(low - 5 * DAY, high + 10 * DAY)
    aliases = {}
    for source, _, _, row, _, _ in depth_captures(archive, exchange, product):
        aliases.setdefault(source, set()).add(row["alias"])
    prints = {
        source: _prints(cache, archive, source, sorted(aliases[source]))
        for source in dict.fromkeys(item[0] for item in captures)
    }
    contracts = {}
    for source, _, published, row, (year, month), last in captures:
        item = contracts.setdefault(
            f"{year}-{month:02}",
            dict(expires=new_york(last, 17), spans=[], tables=[]),
        )
        item["spans"].extend(_capture_span(archive, gaps, source, published, row))
        rows = prints[source]
        item["tables"].append(rows.filter(pc.equal(rows["alias"], row["alias"])))
    return _front_minutes(
        instrument, product, contracts, closed, low, high, start, end, strict, archive
    )


def _front_minutes(
    instrument, product, contracts, closed, low, high, start, end, strict, archive
):
    first = datetime.fromtimestamp(low // SECOND, timezone.utc).date()
    last = datetime.fromtimestamp(high // SECOND, timezone.utc).date()
    ends = np.array(
        [
            new_york(first + timedelta(days=i), 17)
            for i in range((last - first).days + 3)
        ],
        np.int64,
    )
    chosen = {}
    ranked = sorted(contracts.items(), key=lambda item: item[1]["expires"])
    for name, item in ranked:
        item["observed"] = Intervals(item["spans"]).without(closed)
        present = item["observed"].between(ends - DAY, ends) > 0
        for day in np.flatnonzero(present & (ends - DAY < item["expires"])):
            chosen.setdefault(int(day), name)
    parts, observed = [], []
    for name, item in ranked:
        days = [day for day, front in chosen.items() if front == name]
        spans = Intervals((ends[day] - DAY, ends[day]) for day in days)
        held = Intervals(depth_coverage.intersect(item["observed"].pairs, spans.pairs))
        observed.extend(held.pairs)
        rows = _merge_minutes(item["tables"])
        if rows is None:
            continue
        begin = rows["start"]
        whole = held.between(begin, begin + MINUTE) == MINUTE
        rows["contract"] = np.full(len(begin), f"{product} {name}", object)
        parts.append({key: values[whole] for key, values in rows.items()})
    if not parts:
        raise Unavailable(f"{instrument} has no fully observed trade minutes")
    rows = {key: np.concatenate([part[key] for part in parts]) for key in parts[0]}
    order = np.argsort(rows["start"], kind="stable")
    rows = {key: values[order] for key, values in rows.items()}
    keep = (rows["start"] >= start) & (rows["start"] + MINUTE <= end)
    rows = {key: values[keep] for key, values in rows.items()}
    published = nanoseconds(archive.publication["published_at"])
    rows["available"] = np.full(len(rows["start"]), published if strict else 0)
    return assemble(
        rows,
        MINUTE,
        "1m",
        closed,
        Intervals(observed),
        receipt_grace(MINUTE, strict),
        dict(
            source="Depth Archive trades",
            venue=instrument.split(":")[1],
            publication=archive.revision,
            roll="nearest recorded delivery per session, without a price join",
            availability="archive publication" if strict else "bar close, assumed",
        ),
    )


def _merge_minutes(tables):
    tables = [table for table in tables if table.num_rows]
    if not tables:
        return None
    table = pa.concat_tables(tables)
    data = {
        name: table[name].to_numpy() for name in table.column_names if name != "alias"
    }
    order = np.lexsort((data["first"], data["start"]))
    data = {name: values[order] for name, values in data.items()}
    first = np.flatnonzero(np.append(True, np.diff(data["start"]) != 0))
    latest = np.lexsort((data["last"], data["start"]))
    stop = np.append(first[1:], len(order)) - 1
    return dict(
        start=data["start"][first],
        open=data["open"][first],
        high=np.maximum.reduceat(data["high"], first),
        low=np.minimum.reduceat(data["low"], first),
        close=data["close"][latest][stop],
        volume=np.add.reduceat(data["volume"].astype(float), first),
    )


ALIASES = dict(
    CL="futures:CL",
    NG="futures:NG",
    GC="futures:GC",
    SI="futures:SI",
    ES="depth:CME:ES",
    BTC="binance:spot:BTCUSDT",
    ETH="binance:spot:ETHUSDT",
)


def source_of(instrument):
    parts = instrument.split(":")
    if parts[0] == "futures" and len(parts) == 2:
        return "ibkr"
    if parts[0] == "equity" and len(parts) == 2:
        return "equity"
    if parts[0] == "depth" and len(parts) == 3:
        return "depth"
    if len(parts) == 3 and all(parts):
        return "crypto"
    raise Unavailable(f"Unknown instrument: {instrument}")

"""Read the shared Crypto recordings without a collector or scanner subscription."""

from dataclasses import dataclass, replace
from math import ceil, isfinite
from pathlib import Path

import numpy as np

from backend.markets.crypto.book_validity import undated_part
from backend.markets.crypto.continuous_books import Recorder, viewport_replay
from backend.markets.crypto.flow_api import analytical_connection, base_quantity
from backend.markets.crypto.flow_rollup import (
    BLOCK,
    cache_folder,
    files_by_block,
    matching_blocks,
    prepare_prints,
)
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import DAY, MINUTE
from . import crypto_cells, crypto_profiles, crypto_tiles, crypto_wide
from .coverage import intersect
from .heatmap import (
    HEIGHT,
    WIDTH,
    _merge,
    display_levels,
    level_records,
    quantities,
    MAX_DETAIL_LEVELS,
)

NS = 1_000_000
TRADE_LIMIT = 2500
RAW_TRADE_WINDOW = 6 * 60 * MINUTE
RAW_PROFILE_WINDOW = 2 * 60 * MINUTE
COMBINED_AVERAGE_WINDOW = 60 * MINUTE


@dataclass(frozen=True)
class Viewport:
    """Half-open UTC millisecond window, optional inclusive bounds in native prices."""

    start: int
    end: int
    low: float | None = None
    high: float | None = None
    columns: int = WIDTH
    rows: int = HEIGHT
    method: str = "latest"
    recorded: bool = False
    trade_seconds: int = 0
    column_ms: int | None = None

    def __post_init__(self):
        if not 0 <= self.start < self.end or self.end - self.start > 31 * DAY:
            raise ValueError("Choose a positive window of at most 31 days")
        if not 1 <= self.columns <= WIDTH or not 2 <= self.rows <= HEIGHT:
            raise ValueError("Invalid viewport resolution")
        if (self.low is not None or self.high is not None) and (
            self.low is None
            or self.high is None
            or not isfinite(self.low)
            or not isfinite(self.high)
            or self.high <= self.low
        ):
            raise ValueError("Choose finite increasing price bounds")
        if (
            self.method not in ("average", "latest", "maximum")
            or not 0 <= self.trade_seconds <= 86400
        ):
            raise ValueError("Invalid aggregation")
        if self.recorded and (
            self.end - self.start > 15 * MINUTE or self.method != "latest"
        ):
            raise ValueError(
                "Use latest liquidity and a window up to 15 minutes for incremental replay"
            )
        if self.method == "maximum" and self.end - self.start > 2 * DAY:
            raise ValueError("Use a window up to two days for peak sampled liquidity")

    @property
    def tiled(self):
        return (
            not self.recorded
            and self.method == "latest"
            and self.end - self.start > RAW_TRADE_WINDOW
        )

    @property
    def profiled(self):
        """Read hourly profiles unless a deep price zoom needs native increments."""
        if self.recorded or self.method != "average":
            return False
        span = self.end - self.start
        if span <= RAW_PROFILE_WINDOW:
            return False
        if self.low is None or span > RAW_TRADE_WINDOW:
            return True
        unit = crypto_profiles.price_unit(max(self.high, 1e-12))
        return self.high - self.low >= 100 * unit

    @property
    def step(self):
        if self.column_ms is not None:
            return self.column_ms
        if self.profiled:
            ideal = ceil((self.end - self.start) / max(1, self.columns - 1))
            steps = crypto_profiles.STEPS
            native = max(step for step in steps if step <= max(ideal, steps[0]))
            return ceil(ideal / native) * native
        if not self.tiled:
            return max(
                5000, ceil((self.end - self.start) / (self.columns * 5000)) * 5000
            )
        ideal = ceil((self.end - self.start) / max(1, self.columns - 1))
        native = max(
            step
            for step in crypto_tiles.STEPS
            if step <= max(ideal, crypto_tiles.STEPS[0])
        )
        return ceil(ideal / native) * native

    @property
    def origin(self):
        aligned = self.tiled or self.profiled
        return self.start // self.step * self.step if aligned else self.start


def compatible_spot(item, other):
    """Same base asset and quote currency, with native base quantities at both venues."""
    return (
        item.exchange != other.exchange
        and item.market == other.market == "spot"
        and item.quote == other.quote
        and item.base == other.base == item.volume_unit == other.volume_unit
    )


def _read_books(con, store, item, view, *, state=None, table="books", sync=False):
    tiled = state is not None and view.tiled
    start, end = view.start, view.end
    if tiled:
        # Capture both complete boundary hours in the same immutable file listing.
        span = crypto_tiles.SPAN
        start, end = start // span * span, ceil(end / span) * span
    files = store.files(item.exchange, "books", start, end)
    if not files:
        return []
    if tiled:
        crypto_tiles.read(con, state, store, item, view, files)
    elif view.method != "latest" and not sync:
        con.execute(
            """
            INSERT INTO books SELECT time_ms, bids, asks FROM read_parquet(?, union_by_name=true)
            WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
                AND len(bids)>0 AND len(asks)>0
        """,
            [files, item.id, view.start, view.end],
        )
    else:
        relation = con.from_parquet(files, union_by_name=True)
        evidence = crypto_tiles.sample_columns(relation)
        relation.create_view("viewport_observations", replace=True)
        con.execute(
            f"""
            INSERT INTO {table} SELECT time_ms, bids, asks FROM (
                SELECT time_ms, bids, asks, {evidence}
                FROM viewport_observations WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
                QUALIFY row_number() OVER (
                    PARTITION BY (time_ms - ?) // ?
                    ORDER BY {crypto_tiles.LATEST_ORDER}
                ) = 1
            ) WHERE len(bids) > 0 AND len(asks) > 0
        """,
            [
                item.id,
                view.start,
                view.end,
                0 if sync else view.origin,
                1000 if sync else view.step,
            ],
        )

    return files


def _sample_minutes(con, files, item, view):
    if not files:
        return []
    return [
        minute
        for (minute,) in con.execute(
            """
            SELECT DISTINCT time_ms // 60000 FROM read_parquet(?, union_by_name=true)
            WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
                AND len(bids)>0 AND len(asks)>0
            ORDER BY 1
            """,
            [files, item.id, view.start, view.end],
        ).fetchall()
    ]


def _recorded_books(con, store, item, view):
    if item.id not in Recorder.instruments:
        raise ValueError("This listing has no incremental recording")
    samples, verified, gaps = viewport_replay(
        store, item.id, view.start, view.end, view.step
    )
    if samples:
        con.executemany(
            "INSERT INTO books VALUES (?, ?, ?)", [row for row, _ in samples.values()]
        )
    # A column may straddle a break. Clip it to the verified span containing
    # its selected state, so a post-reset state cannot color a pre-reset span.
    spans = iter(verified)
    span = next(spans, None)
    depth, unchanged = [], []
    for col, ((stamp, _, _), held) in sorted(samples.items()):
        while span is not None and span[1] <= stamp:
            span = next(spans, None)
        if span is not None and span[0] <= stamp:
            left = max(span[0], view.start + col * view.step)
            right = min(span[1], view.start + (col + 1) * view.step)
            depth.append((left * NS, right * NS))
            if held:
                unchanged.append(depth[-1])
    return _merge(depth), _merge(unchanged), verified, gaps, len(unchanged)


def _read_consolidated(con, store, item, other, view):
    # Both venues must have an observation in the same UTC second. A whole
    # matched state then competes for latest or maximum inside the display bin.
    for table, listing in (("primary_books", item), ("other_books", other)):
        con.execute(f"CREATE TEMP TABLE {table} AS SELECT * FROM books LIMIT 0")
        _read_books(con, store, listing, view, table=table, sync=True)
    latest = (
        ""
        if view.method != "latest"
        else """
        QUALIFY row_number() OVER (PARTITION BY (greatest(a.time_ms, b.time_ms) - $1) // $2
                                   ORDER BY greatest(a.time_ms, b.time_ms) DESC) = 1
    """
    )
    con.execute(
        f"""
        INSERT INTO books
        WITH matched AS (
            SELECT greatest(a.time_ms, b.time_ms) AS time_ms,
                   list_concat(a.bids, b.bids) AS bids, list_concat(a.asks, b.asks) AS asks
            FROM primary_books a JOIN other_books b ON a.time_ms // 1000 = b.time_ms // 1000
            WHERE len(a.bids) > 0 AND len(a.asks) > 0 AND len(b.bids) > 0 AND len(b.asks) > 0
            {latest}
        ), levels AS (
            SELECT time_ms, side, level.price AS price, sum(level.quantity) AS quantity
            FROM matched, LATERAL (
                SELECT 0 AS side, unnest(bids) AS level
                UNION ALL SELECT 1, unnest(asks)
            ) GROUP BY 1,2,3
        )
        SELECT time_ms, list(struct_pack(price := price, quantity := quantity) ORDER BY price DESC)
                            FILTER (WHERE side=0),
                        list(struct_pack(price := price, quantity := quantity) ORDER BY price)
                            FILTER (WHERE side=1)
        FROM levels GROUP BY time_ms
    """,
        [view.origin, view.step] if latest else [],
    )


def _read_prints(con, store, items, view):
    # Keep one deduplication pass for the common single-venue request.
    if len(items) == 1:
        (item,) = items
        files = store.files(item.exchange, "trades", view.start, view.end)
        if files:
            prepare_prints(con, files, item, [(view.start, view.end)])
        else:
            con.execute(
                """CREATE TEMP TABLE prints(time_us BIGINT, id VARCHAR, side VARCHAR, px DOUBLE, qty DOUBLE)"""
            )
        return
    con.execute("""
        CREATE TEMP TABLE combined_prints(time_us BIGINT, id VARCHAR, side VARCHAR, px DOUBLE, qty DOUBLE)
    """)
    for item in items:
        files = store.files(item.exchange, "trades", view.start, view.end)
        if not files:
            continue
        prepare_prints(con, files, item, [(view.start, view.end)])
        con.execute(
            """INSERT INTO combined_prints
            SELECT time_us, ? || ':' || id, side, px, qty FROM prints
        """,
            [item.exchange],
        )
    con.execute("DROP TABLE IF EXISTS prints")
    con.execute("ALTER TABLE combined_prints RENAME TO prints")


def _read_cached_prints(con, state, store, items, view):
    """Use whole trade rollup blocks and exact raw edges. Report unprepared blocks."""
    con.execute("""CREATE TEMP TABLE summaries (
        time_us BIGINT, id VARCHAR, side VARCHAR, px DOUBLE, qty DOUBLE)""")
    con.execute("""CREATE TEMP TABLE last_prints (
        time_us BIGINT, id VARCHAR, px DOUBLE, n BIGINT)""")
    coverage = []
    pending = []
    for item in items:
        files = store.files(item.exchange, "trades", view.start, view.end)
        groups = files_by_block(files, view.start // BLOCK, (view.end - 1) // BLOCK)
        cached = matching_blocks(
            cache_folder(state / "crypto_flow_rollups", item),
            groups,
            view.start,
            view.end,
        )
        blocks = {block for block, _ in cached}
        observed = []
        for block, edge_files in groups.items():
            if block in blocks:
                continue
            left, right = (
                max(view.start, block * BLOCK),
                min(view.end, (block + 1) * BLOCK),
            )
            if left == block * BLOCK and right == (block + 1) * BLOCK:
                # A filename can contain other listings. This marks preparation
                # work, separate from confirmed trade observations.
                pending.append((left * NS, right * NS))
                continue
            prepare_prints(con, edge_files, item, [(left, right)])
            con.execute(
                "INSERT INTO summaries SELECT time_us, id, side, px, qty FROM prints"
            )
            con.execute("""
                INSERT INTO last_prints
                SELECT time_us, id, px, 1 FROM prints
            """)
            if con.execute("SELECT EXISTS(SELECT 1 FROM prints)").fetchone()[0]:
                observed.append((left, right))
        if not cached:
            coverage.append(
                [item.id, _merge((left * NS, right * NS) for left, right in observed)]
            )
            continue
        paths = [path for _, path in cached]
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE depth_rollup AS
            SELECT block, kind, t, id, n, px, buy, sell, qty
            FROM read_parquet(?) WHERE kind IN ('minute', 'price')
            """,
            [paths],
        )
        con.execute(
            """
            INSERT INTO last_prints SELECT t, ? || ':' || id, px, n
            FROM depth_rollup WHERE kind = 'minute'
            """,
            [item.exchange],
        )
        observed.extend(
            (block * BLOCK, (block + 1) * BLOCK)
            for (block,) in con.execute(
                "SELECT DISTINCT block FROM depth_rollup WHERE kind = 'minute'"
            ).fetchall()
        )
        coverage.append(
            [item.id, _merge((left * NS, right * NS) for left, right in observed)]
        )
        face = float(item.usd_face_value or 0)
        con.execute(
            """
            INSERT INTO summaries
            SELECT (block * $1 + $1 // 2) * 1000, NULL, side, px,
                   CASE WHEN $2 > 0 AND side <> 'unknown' THEN volume * px / $2 ELSE volume END
            FROM (
                SELECT block, px, unnest(['buy', 'sell', 'unknown']) AS side,
                       unnest([buy, sell, qty]) AS volume
                FROM depth_rollup WHERE kind = 'price'
            )
            WHERE volume > 0
            """,
            [BLOCK, face],
        )
    con.execute("DROP TABLE IF EXISTS prints")
    con.execute("ALTER TABLE summaries RENAME TO prints")
    return coverage, _merge(pending)


def _profile(item, row):
    if row is None:
        return None
    stamp, bids, asks = row
    if not bids or not asks:
        return None
    for level in (*bids[:20], *asks[:20]):
        level["base_quantity"] = base_quantity(
            item, float(level["price"]), float(level["quantity"])
        )
    return dict(timestamp_ms=stamp, bids=bids[:20], asks=asks[:20])


def _book_cells(con, view, grid, samples, cols):
    """Resting quantity per side, row and column.

    An average divides by the books whose recorded range reached that row, so a
    price outside the retained depth never counts as an empty level.
    """
    values = np.zeros((2, grid.rows, cols), dtype=np.float32)
    low, high = grid.bounds
    row = grid.sql("price")
    rows = con.execute(
        f"""
        WITH cells AS (
            SELECT (time_ms - $1) // $2 AS col, time_ms, side, {row} AS price_row, quantity
            FROM depth_bins WHERE price BETWEEN $3 AND $4
        ), by_sample AS (
            SELECT col, time_ms, price_row, side, sum(quantity) AS qty
            FROM cells WHERE price_row BETWEEN 0 AND $5 - 1 GROUP BY ALL
        )
        SELECT col, price_row, side, {"sum" if view.method == "average" else "max"}(qty) AS qty
        FROM by_sample GROUP BY ALL
        """,
        [view.origin, view.step, low, high, grid.rows],
    ).fetchnumpy()
    values[rows["side"], rows["price_row"], rows["col"]] = rows["qty"]
    if view.method == "average":
        exposure = crypto_cells.row_exposure(samples, view, grid, cols)
        np.divide(values, exposure, out=values, where=exposure > 0)
    return values


def _native_levels(con, view, grid, samples, tick, unit):
    """Individual levels, or price bins once several increments share a row."""
    size = max(unit or 0, tick or 0) if unit and grid.step >= unit else tick
    price = f"floor(price / {size!r} + 0.5) * {size!r}" if size else "price"
    low, high = grid.bounds
    columns = con.execute(
        f"""
        SELECT ((time_ms - $1) // $2) * 2 + side AS key, {price} AS price, sum(quantity) AS quantity
        FROM depth_bins WHERE price BETWEEN $3 AND $4 GROUP BY 1, 2
        """,
        [view.origin, view.step, low, high],
    ).fetchnumpy()
    key, prices, amounts = columns["key"], columns["price"], columns["quantity"]
    if len(key) > MAX_DETAIL_LEVELS:
        return None
    if view.method == "average":
        exposure = crypto_cells.level_exposure(samples, view, key, prices, size)
        amounts = amounts / np.maximum(exposure, 1)
    return display_levels(level_records(key // 2 * 4 + key % 2, prices, amounts), size)


def _trades(con, view, grid, step, *, aligned):
    low, high = grid.bounds
    return con.execute(
        f"""
        WITH cells AS (
            SELECT (time_us - $6) // $2 AS bucket,
                   least($3 - 1, greatest(0, {grid.sql("px")})) AS price_row,
                   CASE side WHEN 'sell' THEN 0 WHEN 'buy' THEN 1 ELSE 2 END AS aggressor,
                   sum(qty) AS volume, sum(qty * px) / sum(qty) AS price,
                   max(time_us) AS stamp
            FROM prints WHERE px BETWEEN $4 AND $5 AND qty > 0 GROUP BY 1, 2, 3
        )
        SELECT (stamp - $1) / 1e6, price, aggressor, volume, count(*) OVER ()
        FROM cells ORDER BY volume DESC, bucket, price_row, aggressor LIMIT 2500
    """,
        [
            view.origin * 1000,
            step * 1000,
            grid.rows,
            low,
            high,
            0 if aligned else view.origin * 1000,
        ],
    ).fetchall()


def trade_events(root: Path, item, start: int, end: int, *, after=None, limit=5000):
    """Native Decimal prices/sizes, UTC microseconds and venue trade identity.

    Use the last returned (time_us, id) as the next cursor with the same window.
    The input archive has event time but no per-print publication cutoff.
    """
    if not 0 <= start < end <= start + 10 * MINUTE or not 1 <= limit <= 5000:
        raise ValueError(
            "Choose a trade window up to ten minutes and at most 5,000 rows"
        )
    store = FlowStorage(root)
    with store.read_lock((item.exchange,)), analytical_connection() as con:
        con.execute("SET threads=1")
        files = store.files(item.exchange, "trades", start, end)
        if not files:
            return []
        prepare_prints(con, files, item, [(start, end)], native=True)
        predicate, params = (
            ("", []) if after is None else ("WHERE (time_us, id) > (?, ?)", list(after))
        )
        return con.execute(
            f"""SELECT time_us, id, side, px, qty, fills FROM prints
                {predicate} ORDER BY time_us, id LIMIT ?""",
            [*params, limit],
        ).fetchall()


def _describe_books(con, wide=False):
    """Expose stored books in the shape shared with the prepared profiles."""
    con.execute(
        f"CREATE TEMP VIEW depth_bins AS {crypto_wide.levels_sql('books', wide)}"
    )
    con.execute(f"INSERT INTO samples {crypto_wide.samples_sql('books', wide)}")


def _wide_unit(con, store, item, view):
    """Load any depth summaries for the view and return their price step."""
    if not crypto_wide.applies(item, view):
        return None
    files = store.files(item.exchange, "depth", view.start, view.end)
    return crypto_wide.load(con, files, item, view.start, view.end) if files else None


def _touch(profile):
    if profile is None or not profile[1] or not profile[2]:
        return None
    return profile[1][0]["price"], profile[2][0]["price"]


def viewport(root: Path, item, view: Viewport, *, other=None, state=None):
    """Return display aggregates. Raw states and trade events remain in the existing archive readers."""
    if other is not None and (
        not compatible_spot(item, other) or view.recorded or view.end - view.start > DAY
    ):
        raise ValueError(
            "Combine compatible spot venues over a sampled window of at most one day"
        )
    if (
        other is not None
        and view.method == "average"
        and view.end - view.start > COMBINED_AVERAGE_WINDOW
    ):
        raise ValueError("Average combined venues over a window of at most one hour")
    state = root / "state" if state is None else state
    items = (item,) if other is None else (item, other)
    store = FlowStorage(root)
    with (
        store.read_lock(entry.exchange for entry in items),
        analytical_connection() as con,
    ):
        con.execute("SET threads=1")
        con.execute("""CREATE TEMP TABLE books (
            time_ms BIGINT, bids STRUCT(price DECIMAL(38,18), quantity DECIMAL(38,18))[],
            asks STRUCT(price DECIMAL(38,18), quantity DECIMAL(38,18))[])""")
        con.execute("""CREATE TEMP TABLE samples (
            time_ms BIGINT, bid_low DOUBLE, bid DOUBLE, ask DOUBLE, ask_high DOUBLE)""")
        verified, unchanged, gaps = [], [], []
        profiles = observed_minutes = bin_unit = None
        carried = 0
        if view.recorded:
            depth, unchanged, verified, gaps, carried = _recorded_books(
                con, store, item, view
            )
        elif other is None and view.profiled:
            con.execute("""CREATE TEMP TABLE depth_bins (
                time_ms BIGINT, side INTEGER, price DOUBLE, quantity DOUBLE)""")
            profiles = crypto_profiles.read(con, state, store, item, view)
            bin_unit = profiles.unit
        elif other is None:
            files = _read_books(con, store, item, view, state=state)
            if view.method == "latest":
                # The selected books omit the other minutes of a wide column.
                observed_minutes = _sample_minutes(con, files, item, view)
            bin_unit = _wide_unit(con, store, item, view)
        else:
            _read_consolidated(con, store, item, other, view)
        if profiles is None:
            _describe_books(con, wide=bin_unit is not None)
        samples = crypto_cells.sample_array(con)
        if view.method == "average" and profiles is None and other is None:
            view = replace(
                view, column_ms=crypto_cells.cadence_step(samples[:, 0], view)
            )
        cols = ceil((view.end - view.origin) / view.step)
        wide = view.end - view.start > RAW_TRADE_WINDOW
        if wide:
            trade_coverage, trade_pending = _read_cached_prints(
                con, state, store, items, view
            )
        else:
            _read_prints(con, store, items, view)
            trade_coverage, trade_pending = None, []
        trade_step = max(view.step, view.trade_seconds * 1000)
        if wide:
            trade_step = ceil(trade_step / BLOCK) * BLOCK
        quotes = con.execute(
            """
            SELECT max(time_ms), arg_max(bid, time_ms), arg_max(ask, time_ms), count(*)
            FROM samples GROUP BY (time_ms - ?) // ? ORDER BY 1
        """,
            [view.origin, view.step],
        ).fetchall()
        relation, count = ("last_prints", "sum(n)") if wide else ("prints", "count(*)")
        prints = con.execute(
            f"""
            SELECT max(time_us), arg_max(px, (time_us, id)), {count}
            FROM {relation} GROUP BY (time_us - ?) // ? ORDER BY 1
        """,
            [view.origin * 1000, view.step * 1000],
        ).fetchall()
        profile = con.execute(
            "SELECT * FROM books ORDER BY time_ms DESC LIMIT 1"
        ).fetchone()
        low, high = view.low, view.high
        if low is None:
            low, high = crypto_cells.default_range(
                samples,
                con.execute("SELECT min(px), max(px) FROM prints").fetchone(),
            )
            if low is not None and low == high:
                margin = max(abs(low) * 0.0001, 1e-12)
                low, high = low - margin, high + margin
        tick = (
            crypto_cells.tick_size(item, *profile_touch)
            if (profile_touch := _touch(profile))
            else None
        )
        unit = bin_unit
        if unit is None and low is not None and high > 0:
            unit = crypto_profiles.price_unit(high)
        grid = (
            crypto_cells.Grid.fit(low, high, view.rows, bin_unit or tick)
            if low is not None
            else None
        )
        trade_totals = con.execute("""
            SELECT CASE side WHEN 'sell' THEN 0 WHEN 'buy' THEN 1 ELSE 2 END AS aggressor,
                   sum(qty) FROM prints WHERE qty > 0 GROUP BY 1 ORDER BY 1
        """).fetchall()
        values = None
        trades = []
        liquidity = None
        if grid is not None:
            values = _book_cells(con, view, grid, samples, cols)
            trades = _trades(con, view, grid, trade_step, aligned=wide)
            if view.method != "maximum" and other is None:
                liquidity = _native_levels(con, view, grid, samples, tick, unit)

    start = view.origin
    step = view.step

    def columns(times):
        return _merge(
            (
                max(view.start, start + col * step) * NS,
                min(view.end, start + (col + 1) * step) * NS,
            )
            for col in times
        )

    if observed_minutes is None:
        observed_minutes = np.unique(samples[:, 0] // MINUTE).astype(int).tolist()
    sampled_minutes = _merge(
        (
            max(view.start, minute * MINUTE) * NS,
            min(view.end, (minute + 1) * MINUTE) * NS,
        )
        for minute in observed_minutes
    )
    pending = profiles.preparing if profiles else []
    if not view.recorded:
        depth = columns((stamp - start) // step for stamp, *_ in quotes)
        if other is None and step >= MINUTE:
            # At coarse resolutions, preserve empty UTC minutes within a
            # populated column. Depth remains a latest/peak column summary.
            depth = _merge(intersect(depth, sampled_minutes))
    market = columns((stamp // 1000 - start) // step for stamp, *_ in prints)
    last = [None] * cols
    for stamp, price, _ in prints:
        last[(stamp // 1000 - start) // step] = [(stamp - start * 1000) / 1e6, price]
    return dict(
        start_ns=start * NS,
        end_ns=(start + cols * step) * NS,
        bin_seconds=step // 1000,
        range_start_ns=view.start * NS,
        range_end_ns=view.end * NS,
        columns=cols,
        progress=dict(
            ready=int(bool(quotes or prints)), preparing=len(pending), unavailable=0
        ),
        coverage=dict(
            ready=_merge(depth + market),
            preparing=_merge((left * NS, right * NS) for left, right in pending),
            unavailable=[],
        ),
        depth=depth,
        market=market,
        gaps=[[left * NS, right * NS, reason] for left, right, reason in gaps],
        book_coverage=dict(
            sampled_minutes=sampled_minutes,
            observed_minutes=len(observed_minutes)
            if other is None and not view.recorded
            else None,
            total_minutes=(view.end - 1) // MINUTE - view.start // MINUTE + 1,
            verified=[[left * NS, right * NS] for left, right in verified],
            unchanged=unchanged,
            observed_columns=len(quotes) - carried,
            unchanged_columns=carried,
        ),
        storage="reconstructed" if view.recorded else "sampled",
        aggregation=view.method,
        # The view shows the archive as recorded. This names the part that no analysis uses.
        undated=undated_part(item.id, view.start),
        quantity_unit=item.volume_unit,
        price_unit=item.quote,
        rows=grid.rows if grid else None,
        low_price=grid.low if grid else None,
        price_step=grid.step if grid else None,
        quantities=quantities(*values) if grid else None,
        recorded_depth=crypto_cells.recorded_reach(samples),
        column_reach=crypto_cells.column_reach(samples, view),
        liquidity=liquidity,
        liquidity_status=(
            "aggregation"
            if other is not None or view.method == "maximum"
            else "zoom"
            if grid is not None and liquidity is None
            else None
        ),
        channels=["bid", "ask"],
        last=last,
        quotes=[[(stamp - start) / 1000, bid, ask] for stamp, bid, ask, _ in quotes],
        trade_points=[point[:4] for point in trades],
        trade_cells_omitted=max(0, trades[0][4] - TRADE_LIMIT) if trades else 0,
        trade_count=sum(row[2] for row in prints),
        trade_bin_seconds=trade_step // 1000,
        profile=_profile(item, profile),
        venues=[entry.exchange for entry in items],
        trade_coverage=trade_coverage,
        trade_pending=trade_pending,
        trade_totals=trade_totals,
        base_unit=item.base
        if item.usd_face_value or item.volume_unit == item.base
        else None,
        observed_books=len(quotes) - carried,
    )

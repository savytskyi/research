"""Sparse latest-snapshot tiles in the shared Market Depth preparation cache."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.common.testguard import check_write_path
from backend.markets.crypto.flow_rollup import BLOCK, files_by_block
from backend.markets.crypto.model import DAY, HOUR
from .archive_heatmap import CACHE
from .heatmap import LEVELS

# Hourly tiles leave only a short raw frontier as data arrives.
SPAN = HOUR
STEPS = tuple(seconds * 1000 for seconds in LEVELS[1:])
FOLDER = "crypto-sampled-v1"
LATEST_ORDER = (
    "time_ms DESC, coalesce(status <> 'sample', false) DESC, "
    "available_ms DESC NULLS LAST, bids DESC, asks DESC"
)


def parts(start, end):
    for base in range(start // SPAN * SPAN, end, SPAN):
        yield base, max(start, base), min(end, base + SPAN)


def tile_path(state, item, base, files, storage_root, *, folder=FOLDER):
    # Raw batches are immutable. Compaction replaces their names and late
    # batches change the signature, so either invalidates just this tile.
    digest = sha256()
    digest.update(item.id.encode())
    for name in files:
        digest.update(b"\0")
        digest.update(str(Path(name).relative_to(storage_root)).encode())
    return state / CACHE / folder / f"{base}-{digest.hexdigest()[:24]}"


def sample_columns(relation):
    """Old samples and tiles have receipt time but no clock or gap evidence."""
    names = set(relation.columns)
    return ", ".join(
        name if name in names else f"NULL::{kind} AS {name}"
        for name, kind in (
            ("available_ms", "BIGINT"),
            ("event_ms", "BIGINT"),
            ("status", "VARCHAR"),
        )
    )


def freshness_windows(cutoffs, lookback):
    windows = []
    for cutoff in sorted(set(cutoffs)):
        start = cutoff - lookback
        if windows and start <= windows[-1][1] + 1:
            windows[-1] = windows[-1][0], cutoff
        else:
            windows.append((start, cutoff))
    return windows


def asof_samples(con, files, pairs, lookback, *, tile_listings=None):
    """Reduce only the trailing freshness window of each listing and cutoff."""
    ids, cutoffs = map(list, zip(*pairs))
    windows = freshness_windows(cutoffs, lookback)
    # Independent constant predicates let Parquet skip row groups between the
    # cutoff windows before reading the much larger nested book columns.
    parameters = dict(ids=ids, cutoffs=cutoffs, lookback=lookback, files=files)
    time_filters = []
    for index, (start, end) in enumerate(windows):
        first, last = f"start{index}", f"end{index}"
        time_filters.append(f"(time_ms BETWEEN ${first} AND ${last})")
        parameters.update({first: start, last: end})
    time_filter = " OR ".join(time_filters)
    source = "archive"
    if tile_listings is None:
        keys = {f"id{index}": key for index, key in enumerate(sorted(set(ids)))}
        parameters.update(keys)
        instrument_filter = (
            f"AND instrument IN ({', '.join('$' + key for key in keys)})"
        )
        availability_filter = "AND coalesce(available_ms,time_ms) <= cutoff"
    else:
        parameters["paths"], parameters["listings"] = map(
            list, zip(*tile_listings.items())
        )
        source += """ JOIN (
            SELECT unnest($paths::VARCHAR[]) AS filename,
                   unnest($listings::VARCHAR[]) AS instrument
        ) USING (filename)"""
        instrument_filter = availability_filter = ""
    # The empty branch provides typed columns for legacy files. Keeping the
    # read in this statement binds the archive once, including schema discovery.
    return con.execute(
        f"""
        WITH archive AS (
            SELECT * FROM read_parquet($files, union_by_name = true, filename = {tile_listings is not None})
            UNION ALL BY NAME
            SELECT NULL::BIGINT AS available_ms, NULL::BIGINT AS event_ms, NULL::VARCHAR AS status
            WHERE false
        ),
        grid AS (
            SELECT unnest($ids::VARCHAR[]) AS instrument, unnest($cutoffs::BIGINT[]) AS cutoff
        ),
        observations AS (
            SELECT instrument, time_ms, bids, asks, available_ms, event_ms, status
            FROM {source}
            WHERE ({time_filter}) {instrument_filter}
        )
        SELECT instrument, cutoff, sample.time_ms, sample.event_ms, sample.status,
               sample.bids, sample.asks, sample.available_ms
        FROM (
            SELECT instrument, cutoff, arg_max(
                struct_pack(time_ms := time_ms, event_ms := event_ms, status := status,
                            bids := bids, asks := asks, available_ms := available_ms),
                (time_ms, coalesce(status <> 'sample', false), coalesce(available_ms,time_ms), bids, asks)
            ) AS sample
            FROM observations JOIN grid USING (instrument)
            WHERE time_ms BETWEEN cutoff - $lookback AND cutoff {availability_filter}
            GROUP BY instrument, cutoff
        )
        """,
        parameters,
    ).fetchall()


def synchronized_samples(con, state, store, items, cutoffs, lookback):
    """Reuse prepared 30-second tails and scan each remaining venue batch once."""
    exchange = items[0].exchange
    days = {}
    available = {}
    raw, tile_cutoffs = [], []
    tiles = {}

    def discover(left, stop):
        paths = set()
        for day in range(left // DAY * DAY, stop, DAY):
            if day not in days:
                files = store.files(exchange, "books", day, day + DAY)
                days[day] = files_by_block(
                    files, day // BLOCK, (day + DAY) // BLOCK - 1
                )
            first, last = max(left, day) // BLOCK, (min(stop, day + DAY) - 1) // BLOCK
            for block in range(first, last + 1):
                paths.update(days[day].get(block, ()))
        return sorted(paths)

    for item in items:
        for cutoff in cutoffs:
            if (cutoff + 1) % STEPS[0]:
                raw.append((item.id, cutoff))
                continue
            base = cutoff // SPAN * SPAN
            if base not in available:
                available[base] = discover(base, base + SPAN)
            files = available[base]
            if not files:
                continue
            path = tile_path(state, item, base, files, store.directory(exchange))
            tile = path / f"{STEPS[0]}.parquet"
            if tile.is_file():
                tiles[str(tile)] = item.id
                tile_cutoffs.append((item.id, cutoff))
            else:
                raw.append((item.id, cutoff))

    if tiles:
        for row in asof_samples(
            con, sorted(tiles), tile_cutoffs, lookback, tile_listings=tiles
        ):
            if row[-1] is not None and row[-1] > row[1]:
                raw.append(row[:2])
            else:
                yield row
    if raw:
        files = sorted(
            {
                path
                for cutoff in {at for _, at in raw}
                for path in discover(cutoff - lookback, cutoff + 1)
            }
        )
        if files:
            yield from asof_samples(con, files, raw, lookback)


def prepare_tile(con, state, store, item, base, files):
    path = tile_path(state, item, base, files, store.directory(item.exchange))
    marker = path / "metadata.json"
    if marker.is_file():
        return path
    check_write_path(path, "Crypto Market Depth tiles")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        output = Path(temp) / "tile"
        output.mkdir()
        relation = con.from_parquet(files, union_by_name=True)
        evidence = sample_columns(relation)
        relation.create_view("depth_observations", replace=True)
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE depth_tile AS
            SELECT time_ms, bids, asks, {evidence}
            FROM depth_observations WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
            QUALIFY row_number() OVER (
                PARTITION BY time_ms // ? ORDER BY {LATEST_ORDER}
            ) = 1
            """,
            [item.id, base, base + SPAN, STEPS[0]],
        )
        for step in STEPS:
            con.execute(
                """
                COPY (SELECT * FROM depth_tile
                    QUALIFY row_number() OVER (
                        PARTITION BY time_ms // ? ORDER BY time_ms DESC
                    ) = 1 ORDER BY time_ms)
                TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
                """,
                [step, str(output / f"{step}.parquet")],
            )
        marker = output / "metadata.json"
        marker.write_text("{}\n")
        output.rename(path)
    return path


def read(con, state, store, item, view, files):
    """Combine exact interior samples and raw boundary fragments in one reduction."""
    origin = view.origin
    native = max(step for step in STEPS if view.step % step == 0)
    tiles, raw, fallback = [], [], set()
    directory = store.directory(item.exchange)
    first_hour = view.start // SPAN * SPAN
    last_hour = (view.end - 1) // SPAN * SPAN
    groups = files_by_block(files, first_hour // BLOCK, (last_hour + SPAN) // BLOCK - 1)

    def within(left, right):
        return sorted(
            {
                path
                for block in range(left // BLOCK, (right - 1) // BLOCK + 1)
                for path in groups.get(block, ())
            }
        )

    for base, left, right in parts(view.start, view.end):
        selected = within(left, right)
        if not selected:
            continue
        complete = (
            selected
            if left == base and right == base + SPAN
            else within(base, base + SPAN)
        )
        path = tile_path(state, item, base, complete, directory) / f"{native}.parquet"
        first = (left + native - 1) // native * native
        stop = right // native * native
        if first < stop and path.is_file():
            tiles.append((str(path), first, stop))
            fragments = [(left, first), (stop, right)]
        else:
            fragments = [(left, right)]
        for a, b in fragments:
            if a < b:
                if raw and raw[-1][1] == a:
                    raw[-1] = (raw[-1][0], b)
                else:
                    raw.append((a, b))
                fallback.update(within(a, b))

    if not tiles and not raw:
        return
    con.execute("CREATE TEMP TABLE candidates AS SELECT * FROM books LIMIT 0")
    if tiles:
        paths, starts, stops = map(list, zip(*tiles))
        con.execute(
            """
            INSERT INTO candidates
            SELECT time_ms, bids, asks FROM read_parquet(?, filename=true)
            JOIN (SELECT unnest(?) AS filename, unnest(?) AS first, unnest(?) AS stop)
            USING (filename) WHERE time_ms >= first AND time_ms < stop
            """,
            [paths, paths, starts, stops],
        )
    if raw:
        # Keep one scan per missing source file even when several fragments
        # refer to the same compacted UTC day.
        first, stop = zip(*raw)
        relation = con.from_parquet(sorted(fallback), union_by_name=True)
        evidence = sample_columns(relation)
        relation.create_view("viewport_fragments", replace=True)
        con.execute(
            f"""
            INSERT INTO candidates SELECT time_ms, bids, asks FROM (
                SELECT time_ms, bids, asks, {evidence}
                FROM viewport_fragments WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
                    AND EXISTS (
                        SELECT 1 FROM (SELECT unnest(?) AS first, unnest(?) AS stop)
                        WHERE time_ms >= first AND time_ms < stop
                    )
                QUALIFY row_number() OVER (
                    PARTITION BY (time_ms - ?) // ? ORDER BY {LATEST_ORDER}
                ) = 1
            )
            """,
            [
                item.id,
                first[0],
                stop[-1],
                list(first),
                list(stop),
                origin,
                view.step,
            ],
        )
    con.execute(
        """
        INSERT INTO books SELECT * FROM (
            SELECT * FROM candidates QUALIFY row_number() OVER (
                PARTITION BY (time_ms - ?) // ? ORDER BY time_ms DESC,
                    (len(bids) = 0 OR len(asks) = 0) DESC, bids DESC, asks DESC
            ) = 1
        ) WHERE len(bids) > 0 AND len(asks) > 0
        """,
        [origin, view.step],
    )

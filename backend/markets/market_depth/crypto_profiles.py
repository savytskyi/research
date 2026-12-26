"""Hourly summaries of every sampled book, for views too wide to read raw.

A column of a multi-day chart spans many five-second books. These tiles keep the
summed resting quantity per price bin together with the recorded price range of each
book, so a reader can average over exactly the books that could have shown a price.
"""

from dataclasses import dataclass, field
import json
from math import ceil, floor, isfinite, log10
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from backend.common.testguard import check_write_path
from backend.markets.crypto.catalog import now_ms
from backend.markets.crypto.flow_rollup import BLOCK, files_by_block
from backend.markets.crypto.model import DAY, MINUTE
from . import crypto_wide
from .crypto_tiles import SPAN, parts, tile_path

STEPS = (MINUTE, 5 * MINUTE, SPAN)
FOLDER = "crypto-profile-v1"
# A quarter of a basis point stays below one chart row for multi-hour price ranges.
BIN_FRACTION = 2.5e-5
BATCH_HOURS = 6
READ_SECONDS = 8
SETTLE = 5 * MINUTE


def price_unit(price):
    """Largest 1, 2 or 5 multiple of a power of ten within the bin fraction."""
    target = price * BIN_FRACTION
    if not isfinite(target) or target <= 0:
        raise ValueError("A price bin needs a positive price")
    scale = 10.0 ** floor(log10(target))
    unit = next(m for m in (5, 2, 1) if m * scale <= target * (1 + 1e-9)) * scale
    return float(f"{unit:.6g}")


def _path(state, item, base, files, root):
    return tile_path(state, item, base, files, root, folder=FOLDER)


def _load(con, item, files, depth_files, start, end):
    """Expose the books of a batch, widened by any summary taken at the same time."""
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE profile_books AS
        SELECT time_ms, bids, asks FROM read_parquet(?, union_by_name=true)
        WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
            AND len(bids) > 0 AND len(asks) > 0
        """,
        [files, item.id, start, end],
    )
    wide = bool(depth_files)
    if wide:
        crypto_wide.load(con, depth_files, item, start, end)
    for name, sql in (
        ("samples", crypto_wide.samples_sql),
        ("levels", crypto_wide.levels_sql),
    ):
        con.execute(
            f"CREATE OR REPLACE TEMP VIEW profile_{name} AS {sql('profile_books', wide)}"
        )
    return wide


def _write(con, base, output, wide):
    """Summarize one hour of the loaded books into an empty directory."""
    output.mkdir()
    window = [base, base + SPAN]
    mid = con.execute(
        """SELECT arg_min((bids[1].price + asks[1].price)::DOUBLE / 2, time_ms)
           FROM profile_books WHERE time_ms >= ? AND time_ms < ?""",
        window,
    ).fetchone()[0]
    unit = price_unit(mid) if mid else None
    if unit and wide:
        step = con.execute(
            "SELECT max(unit) FROM wide_books WHERE time_ms >= ? AND time_ms < ?",
            window,
        ).fetchone()[0]
        unit = max(unit, step or 0)
    if unit:
        con.execute(
            """
            COPY (
                SELECT * FROM profile_samples
                WHERE time_ms >= ? AND time_ms < ? ORDER BY time_ms
            ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
            """,
            [*window, str(output / "samples.parquet")],
        )
        con.execute(
            """
            COPY (
                SELECT time_ms, bids[:20] AS bids, asks[:20] AS asks
                FROM profile_books WHERE time_ms >= ? AND time_ms < ?
                ORDER BY time_ms DESC LIMIT 1
            ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
            """,
            [*window, str(output / "book.parquet")],
        )
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE profile_bins AS
            SELECT time_ms // ? * ? AS time_ms, side,
                   floor(price / ? + 0.5)::BIGINT AS bin, sum(quantity) AS quantity
            FROM profile_levels WHERE time_ms >= ? AND time_ms < ?
            GROUP BY 1, 2, 3
            """,
            [STEPS[0], STEPS[0], unit, *window],
        )
        for step in STEPS:
            con.execute(
                """
                COPY (
                    SELECT time_ms // ? * ? AS time_ms, side, bin, sum(quantity) AS quantity
                    FROM profile_bins GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
                ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
                """,
                [step, step, str(output / f"{step}.parquet")],
            )
    (output / "metadata.json").write_text(json.dumps(dict(unit=unit)) + "\n")


def _hours(state, store, item, start, end, wide):
    """Yield newest-first (hour, tile path, book files, summary files).

    An hour without summaries has the same tile in a wide and an exact view.
    """
    first, last = start // SPAN * SPAN, ceil(end / SPAN) * SPAN
    root = store.directory(item.exchange)
    books, depth = (
        files_by_block(
            store.files(item.exchange, feed, first, last) if used else [],
            first // BLOCK,
            last // BLOCK - 1,
        )
        for feed, used in (("books", True), ("depth", wide))
    )

    def within(groups, base):
        blocks = range(base // BLOCK, (base + SPAN) // BLOCK)
        return sorted({path for block in blocks for path in groups.get(block, ())})

    for base in reversed([base for base, _, _ in parts(first, last)]):
        files, summaries = within(books, base), within(depth, base)
        if files:
            path = _path(state, item, base, files + summaries, root)
            yield base, path, files, summaries


def _batches(missing):
    """Join neighbouring hours of a UTC day, which share a compacted file."""
    batch = []
    for entry in missing:
        if batch and (
            len(batch) == BATCH_HOURS
            or batch[-1][0] - entry[0] != SPAN
            or batch[-1][0] // DAY != entry[0] // DAY
        ):
            yield batch
            batch = []
        batch.append(entry)
    if batch:
        yield batch


def _build(con, item, batch, scratch):
    """Publish settled hours. Return the directory holding each hour."""
    files, summaries = (
        sorted({path for entry in batch for path in entry[index]}) for index in (2, 3)
    )
    wide = _load(
        con,
        item,
        files,
        summaries,
        batch[-1][0],
        batch[0][0] + SPAN,
    )
    settled = now_ms() - SETTLE
    built = []
    for base, target, *_ in batch:
        if base + SPAN > settled:
            output = Path(scratch) / str(base)
            _write(con, base, output, wide)
            built.append(output)
            continue
        check_write_path(target, "Crypto Market Depth profiles")
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent) as temp:
            output = Path(temp) / "tile"
            _write(con, base, output, wide)
            try:
                output.rename(target)
            except OSError:
                # Another reader published the same immutable sources first.
                if not (target / "metadata.json").is_file():
                    raise
        built.append(target)
    return built


@dataclass
class Profiles:
    unit: float | None = None
    preparing: list = field(default_factory=list)


def prepare(con, state, store, item, start, end, seconds, *, wide=False, keep=None):
    """Build missing hours, newest first, until the time budget is spent.

    At least one batch is attempted, so repeated calls always make progress.
    Returns (ready tile directories, hours still missing).
    """
    deadline = perf_counter() + seconds
    ready, missing = [], []
    for entry in _hours(state, store, item, start, end, wide):
        base, path, *_ = entry
        if (path / "metadata.json").is_file():
            ready.append(path)
        elif keep is not None or base + SPAN <= now_ms() - SETTLE:
            missing.append(entry)
    left = []
    for index, batch in enumerate(_batches(missing)):
        if index and perf_counter() >= deadline:
            left.extend(base for base, *_ in batch)
        else:
            ready.extend(_build(con, item, batch, keep))
    return ready, left


def read(con, state, store, item, view):
    """Fill `samples`, `depth_bins` and `books` (latest book only) for a wide view."""
    native = max(step for step in STEPS if view.step % step == 0)
    first, stop = view.origin, ceil(view.end / native) * native
    result = Profiles()
    with TemporaryDirectory(prefix="crypto-profiles-") as scratch:
        ready, missing = prepare(
            con,
            state,
            store,
            item,
            first,
            stop,
            READ_SECONDS,
            wide=crypto_wide.applies(item, view),
            keep=scratch,
        )
        result.preparing = [
            (max(view.start, base), min(view.end, base + SPAN))
            for base in sorted(missing)
        ]
        units = {
            str(path): json.loads((path / "metadata.json").read_text())["unit"]
            for path in ready
        }
        units = {path: unit for path, unit in units.items() if unit}
        if not units:
            return result
        result.unit = max(units.values())
        names = [f"{path}/{native}.parquet" for path in units]
        con.execute(
            """
            INSERT INTO depth_bins
            SELECT time_ms, side, bin * unit, quantity
            FROM read_parquet(?, filename=true)
            JOIN (SELECT unnest(?) AS filename, unnest(?) AS unit) USING (filename)
            WHERE time_ms >= ? AND time_ms < ?
            """,
            [names, names, list(units.values()), first, stop],
        )
        con.execute(
            """INSERT INTO samples SELECT time_ms, bid_low, bid, ask, ask_high
               FROM read_parquet(?) WHERE time_ms >= ? AND time_ms < ?""",
            [[f"{path}/samples.parquet" for path in units], first, stop],
        )
        con.execute(
            """INSERT INTO books SELECT time_ms, bids, asks FROM read_parquet(?)
               WHERE time_ms >= ? AND time_ms < ? ORDER BY time_ms DESC LIMIT 1""",
            [[f"{path}/book.parquet" for path in units], first, stop],
        )
    return result

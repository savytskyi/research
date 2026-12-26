"""Reusable, exact chart summaries for immutable blocks of venue trade data.

Raw Parquet remains the archive. Full 15-minute blocks cache minute flows,
price-level volumes, size counts and candidates for the detail lists. Trades in
partial blocks are read directly for the requested interval.
"""

from collections import defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from uuid import uuid4

import duckdb

from backend.common.testguard import check_write_path
from .model import DAY, MINUTE

BLOCK = 15 * MINUTE
BLOCK_US = BLOCK * 1000
STAMP = re.compile(r"^(\d{8})-(\d{8})-")
VERSION = "v2"


def restrict_files(files, first, last):
    for path in files:
        stamp = STAMP.match(Path(path).name)
        if not stamp or int(stamp[1]) <= last and int(stamp[2]) >= first:
            yield path


def files_by_block(files, first, last):
    """Expand immutable filename ranges once, preserving cache signature order."""
    result = defaultdict(list)
    for name in files:
        path = Path(name)
        stamp = STAMP.match(path.name)
        if stamp:
            left, right = int(stamp[1]), int(stamp[2])
        else:
            try:
                day = (date.fromisoformat(path.parent.name) - date(1970, 1, 1)).days
            except ValueError:
                left, right = first, last
            else:
                left = day * DAY // BLOCK
                right = left + DAY // BLOCK - 1
        for block in range(max(first, left), min(last, right) + 1):
            result[block].append(name)
    return result


def prepare_prints(con, files, item, intervals, *, native=False):
    """Deduplicate by venue identity, preferring microsecond-resolution records."""
    condition = " OR ".join("(time_us >= ? AND time_us < ?)" for _ in intervals)
    bounds = [timestamp * 1000 for interval in intervals for timestamp in interval]
    price, size = (
        ("price", "quantity") if native else ("price::DOUBLE", "quantity::DOUBLE")
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE prints AS
        SELECT row.time_us, id, row.side, row.px, row.qty, row.fills FROM (
            SELECT id, arg_max(
                struct_pack(time_us := time_us, side := side, px := {price}, qty := {size}, fills := fills),
                (time_us % 1000 <> 0, time_us)
            ) AS row
            FROM read_parquet(?) WHERE instrument = ? AND ({condition})
            GROUP BY id
        )
    """,
        [files, item.id, *bounds],
    )


def prepare_rollup(con, item, detailed):
    face = float(item.usd_face_value or 0)
    # Venue timestamps identify the same UTC block across archive and live copies;
    # precision differences in an observation are within that block.
    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW flow_prints AS
        SELECT *, time_us // {BLOCK_US} AS block, time_us // {MINUTE * 1000} AS minute
        FROM prints
    """)
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE rollup AS
        SELECT block, 'minute' AS kind, max(time_us) AS t, arg_max(id, (time_us, id)) AS id,
            NULL::VARCHAR AS side, arg_max(px, (time_us, id)) AS px, NULL::DOUBLE AS qty,
            NULL::BIGINT AS fills, count(*) AS n,
            sum(CASE WHEN side = 'buy' THEN CASE WHEN ? > 0 THEN qty * ? / px ELSE qty END ELSE 0 END) AS buy,
            sum(CASE WHEN side = 'sell' THEN CASE WHEN ? > 0 THEN qty * ? / px ELSE qty END ELSE 0 END) AS sell
        FROM flow_prints GROUP BY block, minute
    """,
        [face, face, face, face],
    )
    if not detailed:
        return
    con.execute(
        """
        INSERT INTO rollup
        SELECT block, 'price', NULL, NULL, NULL, px,
            sum(CASE WHEN side IS NULL OR side NOT IN ('buy', 'sell') THEN qty ELSE 0 END),
            NULL, NULL,
            sum(CASE WHEN side = 'buy' THEN CASE WHEN ? > 0 THEN qty * ? / px ELSE qty END ELSE 0 END),
            sum(CASE WHEN side = 'sell' THEN CASE WHEN ? > 0 THEN qty * ? / px ELSE qty END ELSE 0 END)
        FROM flow_prints GROUP BY block, px
    """,
        [face, face, face, face],
    )
    con.execute(
        """
        INSERT INTO rollup
        SELECT block, 'size', floor(log10(CASE WHEN ? > 0 THEN qty * ? ELSE px * qty END))::BIGINT,
            NULL, NULL, NULL, NULL, NULL, count(*), NULL, NULL
        FROM flow_prints GROUP BY block, 3
    """,
        [face, face],
    )
    con.execute(
        """
        INSERT INTO rollup
        WITH candidates AS (
            SELECT block, time_us, id, CASE WHEN ? THEN qty ELSE px * qty END AS size,
                struct_pack(t := time_us, id := id, side := side, px := px, qty := qty, fills := fills) AS trade
            FROM flow_prints
        ), lists AS (
            SELECT block, arg_max(trade, (time_us, id), 50) AS recent,
                arg_max(trade, (size, time_us, id), 15) AS large
            FROM candidates GROUP BY block
        ), trades AS (
            SELECT block, 'recent' AS kind, unnest(recent) AS trade FROM lists
            UNION ALL
            SELECT block, 'large', unnest(large) FROM lists
        )
        SELECT block, kind, trade.t, trade.id, trade.side, trade.px, trade.qty, trade.fills, NULL, NULL, NULL
        FROM trades
    """,
        [bool(face)],
    )


def cache_folder(root, item):
    digest = sha256(item.id.encode()).hexdigest()[:20]
    return Path(root) / VERSION / digest


def block_cache(folder, block, files):
    signature = sha256("\n".join(files).encode()).hexdigest()[:20]
    return folder / f"{block}-{signature}.parquet"


def cached_blocks(folder, files, start, end):
    """Read-only cache lookup for wholly contained, currently matching blocks."""
    groups = files_by_block(files, (start + BLOCK - 1) // BLOCK, end // BLOCK - 1)
    return matching_blocks(folder, groups, start, end)


def matching_blocks(folder, groups, start, end):
    """Reuse the caller's file selection, accepting only complete blocks."""
    if not groups or not folder.is_dir():
        return []
    found = []
    first, last = (start + BLOCK - 1) // BLOCK, end // BLOCK - 1
    for block, selected in sorted(groups.items()):
        if not first <= block <= last:
            continue
        target = block_cache(folder, block, selected)
        if target.is_file():
            found.append((block, str(target)))
    return found


def summarize(con, files, item, start, end, detailed, folder):
    """Prepare a relation over cached full blocks and freshly computed pieces."""
    cached, missing, fresh_files = [], {}, set()
    groups = files_by_block(files, start // BLOCK, (end - 1) // BLOCK)
    for block, selected in sorted(groups.items()):
        block_start, block_end = block * BLOCK, (block + 1) * BLOCK
        left, right = max(start, block_start), min(end, block_end)
        target = None
        if left == block_start and right == block_end:
            target = block_cache(folder, block, selected)
            if target.is_file():
                cached.append(str(target))
                continue
        missing[block] = (left, right, target)
        fresh_files.update(selected)

    if missing:
        intervals = []
        for left, right, _ in missing.values():
            if intervals and intervals[-1][1] == left:
                intervals[-1] = (intervals[-1][0], right)
            else:
                intervals.append((left, right))
        prepare_prints(con, sorted(fresh_files), item, intervals)
        # Cache the complete detail schema even if a comparison only needs minute flows.
        prepare_rollup(
            con,
            item,
            detailed or any(target is not None for _, _, target in missing.values()),
        )
        for block, (_, _, target) in missing.items():
            if target is None:
                continue
            temporary = target.with_suffix(f".{uuid4().hex}.tmp")
            try:
                check_write_path(target, "Crypto flow chart rollup")
                folder.mkdir(parents=True, exist_ok=True)
                con.execute(
                    """
                    COPY (SELECT * FROM rollup WHERE block = ?) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
                """,
                    [block, str(temporary)],
                )
                temporary.replace(target)
            except (OSError, duckdb.IOException):
                # The raw archive still provides the answer if the cache cannot be written.
                pass
            finally:
                temporary.unlink(missing_ok=True)

    relations = []
    params = []
    if cached:
        relations.append("SELECT * FROM read_parquet(?)")
        params.append(cached)
    if missing:
        relations.append("SELECT * FROM rollup")
    if not relations:
        return False
    con.execute(
        "CREATE OR REPLACE TEMP TABLE flow_summary AS " + " UNION ALL ".join(relations),
        params,
    )
    return True


def query_rollup(con, files, item, start, end, step, detailed, cache_root):
    folder = cache_folder(cache_root, item)
    if not files or not summarize(con, files, item, start, end, detailed, folder):
        return dict(series=[], recent=[], large=[], profile=[], sizes=[], count=0)
    series = con.execute(
        """
        WITH buckets AS (
            SELECT (t // ?) * ? AS time, arg_max(px, (t, id)) AS price, sum(n) AS trades,
                sum(buy) AS buy, sum(sell) AS sell
            FROM flow_summary WHERE kind = 'minute' GROUP BY 1
        )
        SELECT time, price, trades, buy, sell, buy - sell,
            sum(buy - sell) OVER (ORDER BY time)
        FROM buckets ORDER BY time
    """,
        [step * 1000, step],
    ).fetchall()
    face = item.usd_face_value
    result = dict(
        series=series,
        count=sum(row[2] for row in series),
        volumeUnit=item.base if face else item.volume_unit,
    )
    if not detailed:
        return result
    raw = "SELECT t, id, side, px, qty, fills FROM flow_summary"
    result["recent"] = con.execute(
        raw + " WHERE kind = 'recent' ORDER BY t DESC, id DESC LIMIT 50"
    ).fetchall()
    result["large"] = con.execute(
        raw
        + " WHERE kind = 'large' ORDER BY "
        + ("qty" if face else "px * qty")
        + " DESC, t DESC, id DESC LIMIT 15"
    ).fetchall()
    result["profile"] = con.execute("""
        WITH prices AS (SELECT px, buy, sell FROM flow_summary WHERE kind = 'price'),
        bounds AS (SELECT min(px) AS low, max(px) AS high FROM prices)
        SELECT CASE WHEN high = low THEN low
            ELSE low + least(39, floor((px - low) * 40 / (high - low))) * (high - low) / 40 END AS price,
            sum(buy), sum(sell)
        FROM prices CROSS JOIN bounds GROUP BY 1 ORDER BY 1
    """).fetchall()
    result["sizes"] = con.execute("""
        SELECT t, sum(n) FROM flow_summary WHERE kind = 'size' GROUP BY t ORDER BY t
    """).fetchall()
    return result

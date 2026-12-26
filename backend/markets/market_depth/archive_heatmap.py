"""Prepare reusable history tiles using the same Depth Archive replay as the exact session viewer."""

from . import session_replay as visual

from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
import re
from shutil import rmtree
import sys
from time import perf_counter, time as wall_time
from zoneinfo import ZoneInfo

from backend.markets.market_depth import heatmap, history
from backend.markets.market_depth.archive_queries import records
from backend.markets.market_depth.coverage import withheld_rows

CACHE = "market_depth_heatmap"
RECIPE_VERSION = 1
GLOBEX = "globex_regular_17_00_america_chicago"


def date_boundary(day, rule):
    if rule == GLOBEX:
        dt = datetime.combine(
            day - timedelta(days=1), time(17), ZoneInfo("America/Chicago")
        )
    else:
        dt = datetime.combine(day, time(), timezone.utc)
    return int(dt.timestamp()) * history.SECOND


def capture_turns(segments):
    """Continuous turns of each capture in a session, in recorded order.

    Captures of one contract can take over from each other. A capture's turn ends when another
    one supplies the next segment, so no tile covers time that belongs to another capture.
    """
    turns = defaultdict(list)
    previous = {}
    for day, source, alias, first, last in segments:
        key = day, source, alias
        if previous.get(day) == key:
            low, high = turns[key][-1]
            turns[key][-1] = low, max(high, last)
        else:
            turns[key].append((first, last))
        previous[day] = key
    return turns


def plan(
    reader,
    contract,
    first=None,
    last=None,
    *,
    connection=None,
    cache=None,
    legacy=False,
):
    exchange_symbol = reader.contract_parts(contract)
    with reader.catalog() if connection is None else nullcontext(connection) as db:
        coverage = records(
            db,
            """
            SELECT session_date, session_rule, session_start_ns, session_end_ns, session_status
            FROM coverage_daily WHERE exchange = ? AND symbol = ? ORDER BY session_date
        """,
            exchange_symbol,
        )
        if not coverage:
            raise LookupError("Contract not found")
        first, last = (
            first or coverage[0]["session_date"],
            last or coverage[-1]["session_date"],
        )
        if last < first:
            raise ValueError("The last trading date must be on or after the first")
        if not (1678 <= first.year <= last.year <= 2261):
            raise ValueError("Trading dates are outside the supported timestamp range")
        rule = coverage[0]["session_rule"]
        selected = {
            row["session_date"]: row
            for row in coverage
            if first <= row["session_date"] <= last
        }
        start = (
            selected[first]["session_start_ns"]
            if first in selected
            else date_boundary(first, rule)
        )
        end = (
            selected[last]["session_end_ns"]
            if last in selected
            else date_boundary(last + timedelta(days=1), rule)
        )
        segments = db.execute(
            """
            SELECT session_date, source, alias, first_event_ns, last_event_ns
            FROM recording_segments WHERE exchange = ? AND symbol = ? AND session_date BETWEEN ? AND ?
            ORDER BY first_event_ns, last_event_ns, source, alias
        """,
            [*exchange_symbol, first, last],
        ).fetchall()
        captures = records(
            db,
            """
            SELECT session_date, source, alias, any_value(instrument_type) AS instrument_type,
                   max(tick_size) AS tick_size,
                   max(size_multiplier) AS size_multiplier, min(first_event_ns) AS first_event_ns,
                   max(last_event_ns) AS last_event_ns, count(DISTINCT tick_size) AS tick_sizes,
                   count(DISTINCT size_multiplier) AS size_multipliers
            FROM recording_segments WHERE exchange = ? AND symbol = ? AND session_date BETWEEN ? AND ?
            GROUP BY session_date, source, alias ORDER BY session_date, first_event_ns
        """,
            [*exchange_symbol, first, last],
        )
        gaps = records(
            db,
            """
            SELECT source, alias, start_ns, end_ns, reason, resume_ns, confidence, scope
            FROM coverage_gaps WHERE exchange = ? AND symbol = ?
            ORDER BY start_ns, end_ns, reason, scope
        """,
            exchange_symbol,
        )

    by_capture = defaultdict(list)
    for gap in gaps:
        by_capture[gap.pop("source"), gap.pop("alias")].append(gap)
    turns = capture_turns(segments)
    entries = []
    step = heatmap.LEVELS[0] * history.SECOND
    for capture in captures:
        session = selected.get(capture["session_date"])
        if session is None:
            continue
        raw, _, withheld = reader.capture(capture, session, require_local=False)
        relevant = [
            gap
            for gap in [
                *by_capture[capture["source"], capture["alias"]],
                *withheld_rows(withheld),
            ]
            if gap["start_ns"] < session["session_end_ns"]
        ]
        for low, high in turns[
            capture["session_date"], capture["source"], capture["alias"]
        ]:
            left = max(session["session_start_ns"], low // step * step)
            right = min(session["session_end_ns"], (high // step + 1) * step)
            entries.append((left, right, capture, raw, relevant, session))
    entries.sort(key=lambda entry: entry[0])
    planned, occupied = [], {}
    for left, right, capture, raw, relevant, session in entries:
        # At a handoff the earlier capture keeps the shared base interval.
        day = capture["session_date"]
        left = max(left, occupied.get(day, left))
        if left >= right:
            continue
        occupied[day] = right
        key, legacy_key = _tile_keys(
            reader, contract, capture, left, right, rule, relevant, cache, legacy
        )
        tile = heatmap.Tile(
            key,
            day,
            left,
            right,
            capture["tick_size"],
            capture["replay_unavailable"],
            legacy_key,
        )
        planned.append((tile, capture, raw, relevant, session["session_rule"]))
    entries = planned
    captured_days = {tile.day for tile, *_ in entries}
    for day, session in selected.items():
        if session["session_status"] == "quarantined" and day not in captured_days:
            tile = heatmap.Tile(
                "",
                day,
                session["session_start_ns"],
                session["session_end_ns"],
                0.0,
                "Publication withheld this session",
            )
            entries.append((tile, None, None, [], rule))
    return (start, end), entries


def _tile_keys(reader, contract, capture, left, right, rule, relevant, cache, legacy):
    """The tile's cache key, reusing an equivalent prepared tile, and its version-1 key."""

    def key(version, recipe):
        identity = [
            version,
            RECIPE_VERSION,
            recipe,
            contract,
            capture["id"],
            capture["fingerprint"],
            capture["tick_size"],
            capture["size_multiplier"],
            left,
            right,
            reader.stale_ns,
            rule,
            relevant,
        ]
        return sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def existing(version):
        for recipe in (reader.heatmap_recipe, *reader.equivalent_recipes):
            candidate = key(version, recipe)
            if cache is not None and (cache / candidate / "metadata.json").is_file():
                return candidate
        return None

    legacy_key = existing(1)
    current = (
        existing(heatmap.VERSION)
        or (legacy_key if legacy else None)
        or key(heatmap.VERSION, reader.heatmap_recipe)
    )
    return current, legacy_key


class IgnoreTrace:
    def set(self, *_):
        pass


def prepare_tile(
    visual,
    path,
    tile,
    capture,
    gaps,
    rule,
    stale_ns,
    target,
    *,
    checkpoints=None,
    deadline=None,
    resume=None,
):
    from .coverage import AliasCoverage, calendar_closures, subtract
    import numpy as np
    import pyarrow.parquet as pq

    from backend.markets.market_depth.session_chart import price_bounds
    from backend.markets.market_depth.replay_checkpoints import (
        indexed_replay,
        replay_recording,
    )

    started = perf_counter()
    # Price fitting uses the existing narrow Parquet query. The fine grid is independent of the display grid.
    window = history.Window(tile.start, tile.end)
    if resume is None:
        low, high = price_bounds(path, capture, window, threads=1)
    else:
        from backend.common.common import atomic_write_json

        from .preparation_checkpoint import PreparationCheckpoint

        bounds = resume.with_suffix(".json")
        try:
            low, high = json.loads(bounds.read_text())
        except (OSError, ValueError):
            low, high = price_bounds(
                path, capture, window, threads=1, deadline=deadline
            )
            bounds.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json([low, high], bounds)
    priced = perf_counter()
    step = heatmap.LEVELS[0] * history.SECOND
    grid = visual.Grid(tile.start, tile.end, (tile.end - tile.start) // step)
    if np.any(grid.widths != step):
        raise ValueError("Historical tile boundaries must align to the base time grid")
    # Historical mean heat needs only integrals. Omit the producer's optional peak and quote plots.
    grid.maximum = lambda *_: None
    limits = ((low - 0.5) * tile.tick_size, (high + 0.5) * tile.tick_size)

    with pq.ParquetFile(path, page_checksum_verification=True) as raw:
        definition = visual.instrument(raw, capture["alias"])
        if visual.Replay.units(definition["pips"], definition["size_multiplier"]) != (
            tile.tick_size,
            capture["size_multiplier"],
        ):
            raise ValueError(
                "Instrument units differ from the published coverage catalog"
            )
        replay = indexed_replay(
            visual, grid, definition, limits, stale_ns, AliasCoverage(gaps)
        )
        replay.bid = replay.ask = replay.cvd = replay.spread = replay.crossed = (
            replay.state
        ) = IgnoreTrace()
        replay_recording(
            visual,
            raw,
            replay,
            checkpoints,
            deadline=deadline,
            resume=PreparationCheckpoint(resume, heat=True) if resume else None,
        )
    replayed = perf_counter()

    complete = np.zeros((grid.bins, high - low + 1, 2), dtype=np.float32)
    partial = np.zeros_like(complete)
    for output, integrals in ((complete, replay.heat), (partial, replay.partial_heat)):
        for (is_bid, price), values in integrals.items():
            output[:, int(price) - low, 0 if is_bid else 1] += values / (
                history.SECOND * replay.size_multiplier
            )

    # Keep one last price per base interval, and aggregate volumes at the original execution prices.
    last = []
    for timestamp, price in zip(replay.last.times, replay.last.values):
        if price is None:
            continue
        offset = timestamp - tile.start
        if not 0 <= offset < tile.end - tile.start:
            continue
        if last and last[-1][0] // step == offset // step:
            last.pop()
        last.append((offset, price))
    trades = np.array(
        [
            (column, price, side, quantity / replay.size_multiplier)
            for (column, price, side), (quantity, _) in replay.bubbles.items()
        ]
    ).reshape(-1, 4)
    partial_intervals = replay.partial_intervals + replay.unverified_intervals
    closures = [(a, b) for a, b, _ in calendar_closures(tile.start, tile.end, rule)]
    heatmap.write_tile(
        target,
        tile.start,
        low,
        complete,
        partial,
        replay.coverage(replay.depth_intervals) / history.SECOND,
        replay.coverage(partial_intervals) / history.SECOND,
        trades,
        np.array(last).reshape(-1, 2),
        subtract(replay.market_intervals, closures),
        subtract(replay.depth_intervals + partial_intervals, closures),
    )
    if resume is not None:
        resume.unlink(missing_ok=True)
        bounds.unlink(missing_ok=True)
    return dict(
        tile_market_events=replay.counts["market_events"],
        price_query_seconds=round(priced - started, 2),
        replay_seconds=round(replayed - priced, 2),
        write_seconds=round(perf_counter() - replayed, 2),
    )


def prepare(reader, cache, contract=None, first=None, last=None):
    """Build missing tiles serially. A periodic rerun picks up newly published evidence."""
    import fcntl

    cache.mkdir(parents=True, exist_ok=True)
    with (cache / "prepare.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(running=True)
        return _prepare(reader, cache, contract, first, last)


def _prepare(reader, cache, contract, first, last):
    report = dict(built=0, cached=0, unavailable=0, failed=0)
    rows = [] if contract else reader.inventory()["contracts"]
    rows.sort(
        key=lambda row: (
            row["root"] != "CL",
            -row["latest_date"].toordinal(),
            row["id"],
        )
    )
    contracts = [contract] if contract else [row["id"] for row in rows]
    plans = [
        (name, plan(reader, name, first, last, cache=cache)[1]) for name in contracts
    ]
    deadline = (
        perf_counter() + 25 * 60
        if contract is None and first is None and last is None
        else float("inf")
    )
    for name, entries in plans:
        for tile, capture, raw, gaps, rule in reversed(entries):
            if perf_counter() > deadline:
                return dict(report, yielded=True)
            target = tile.path(cache)
            error_marker = target.with_suffix(".error")
            if tile.reason:
                report["unavailable"] += 1
            elif (target / "metadata.json").is_file():
                report["cached"] += 1
            else:
                print(
                    f"Preparing {name} {tile.day} {capture['id']}",
                    file=sys.stderr,
                    flush=True,
                )
                try:
                    timing = prepare_tile(
                        visual,
                        reader.raw_path(raw),
                        tile,
                        capture,
                        gaps,
                        rule,
                        reader.stale_ns,
                        target,
                    )
                    error_marker.unlink(missing_ok=True)
                    report["built"] += 1
                    size = sum(file.stat().st_size for file in target.iterdir())
                    print(
                        f"Prepared {name} {tile.day}: {timing}, {size:,} bytes",
                        file=sys.stderr,
                        flush=True,
                    )
                except (OSError, ValueError, RuntimeError) as exc:
                    report["failed"] += 1
                    error_marker.write_text(str(exc))
                    print(
                        f"Cannot prepare {name} {tile.day}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
    if contract is None and first is None and last is None and plans:
        current = {
            key
            for _, entries in plans
            for tile, *_ in entries
            for key in (tile.key, tile.legacy_key)
            if key
        }
        prune_tiles(cache, current)
    return report


def prune_tiles(cache, current):
    if not current or not cache.is_dir():
        return
    cutoff = wall_time() - 7 * 86400
    for path in cache.iterdir():
        if (
            re.fullmatch(r"[0-9a-f]{64}(?:\.error)?", path.name)
            and path.stem not in current
            and not path.is_symlink()
            and path.stat().st_mtime < cutoff
        ):
            if path.is_dir():
                rmtree(path)
            else:
                path.unlink()

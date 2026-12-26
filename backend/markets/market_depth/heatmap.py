"""Connector-neutral time/price aggregates for the historical liquidity viewer."""

from base64 import b64encode
from dataclasses import dataclass
from datetime import date
from gzip import compress
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from backend.markets.market_depth.history import SECOND

LEVELS = (5, 30, 300, 3600)
WIDTH, HEIGHT = 720, 420
VERSION = 2
MAX_DETAIL_CELLS = 1_000_000
MAX_DETAIL_LEVELS = 230_000
# Little-endian column/channel identifier, original price, and unscaled quantity.
LEVEL_RECORD = np.dtype([("key", "<u4"), ("price", "<f8"), ("quantity", "<f8")])


def display_levels(records, tick_size):
    if len(records) > MAX_DETAIL_LEVELS:
        return None
    return dict(
        levels=b64encode(compress(records.tobytes(), compresslevel=1, mtime=0)).decode(
            "ascii"
        ),
        tick_size=tick_size,
    )


def level_records(key, price, quantity):
    records = np.empty(len(quantity), dtype=LEVEL_RECORD)
    records["key"], records["price"], records["quantity"] = key, price, quantity
    return records


def quantities(*channels):
    """Pack top-to-bottom little-endian float32 channels as gzip/base64."""
    raw = np.stack(channels)[:, ::-1, :].astype("<f4", copy=False).tobytes()
    return b64encode(compress(raw, compresslevel=1, mtime=0)).decode("ascii")


@dataclass(frozen=True)
class Tile:
    key: str
    day: date
    start: int
    end: int
    tick_size: float
    reason: str | None = None
    legacy_key: str | None = None

    def path(self, cache: Path):
        return cache / self.key


def write_tile(
    path,
    start,
    low_tick,
    complete,
    partial,
    covered,
    partial_covered,
    trades,
    last,
    market_intervals,
    depth_intervals,
):
    """Write quantity-seconds and evidence seconds. Trades are (time bin, price, side, quantity)."""
    if (path / "metadata.json").is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        output = Path(temp) / "tile"
        output.mkdir()
        for seconds in LEVELS:
            step = seconds * SECOND
            offset = start % step // (LEVELS[0] * SECOND)
            factor = seconds // LEVELS[0]

            def roll(values):
                if factor == 1:
                    return values
                span = len(values) + offset
                padded = np.zeros(
                    (((span + factor - 1) // factor) * factor, *values.shape[1:]),
                    dtype=values.dtype,
                )
                padded[offset:span] = values
                return padded.reshape(-1, factor, *values.shape[1:]).sum(axis=1)

            points = trades
            if factor > 1 and len(trades):
                cols = (trades[:, 0].astype(np.int64) + offset) // factor
                keys, inverse = np.unique(
                    np.column_stack((cols, trades[:, 1:3])), return_inverse=True, axis=0
                )
                points = np.column_stack(
                    (keys, np.bincount(inverse, weights=trades[:, 3]))
                )
            trade_last = last.copy()
            if len(last):
                columns = (last[:, 0].astype(np.int64) + start % step) // step
                keep = np.r_[columns[:-1] != columns[1:], True]
                trade_last = last[keep].copy()
                trade_last[:, 0] += start % step
            np.savez_compressed(
                output / f"{seconds}.npz",
                start=start - start % step,
                last=trade_last,
                complete=roll(complete),
                partial=roll(partial),
                covered=roll(covered),
                partial_covered=roll(partial_covered),
                trades=points,
            )
        (output / "metadata.json").write_text(
            json.dumps(
                dict(
                    low_tick=low_tick,
                    rows=complete.shape[1],
                    sides=complete.ndim == 3,
                    market=market_intervals,
                    depth=depth_intervals,
                )
            )
        )
        output.rename(path)


def _merge(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def viewport(cache, tiles, bounds, start=None, end=None, *, prices=None, numeric=False):
    """Combine only compatible tiles and return screen-sized data for Canvas."""
    range_start, range_end = bounds
    start = range_start if start is None else max(range_start, start)
    end = range_end if end is None else min(range_end, end)
    if start >= end:
        raise ValueError("Choose a window within the selected trading dates")
    ideal = (end - start + WIDTH - 1) // WIDTH
    native = max(
        seconds
        for seconds in LEVELS
        if seconds * SECOND <= max(ideal, LEVELS[0] * SECOND)
    )
    native_step = native * SECOND
    step = max(1, (ideal + native_step - 1) // native_step) * native_step
    start = start // native_step * native_step
    end = (end + native_step - 1) // native_step * native_step
    cols = (end - start + step - 1) // step
    progress = dict(ready=0, preparing=0, unavailable=0)
    coverage = dict(ready=[], preparing=[], unavailable=[])
    ready = []
    occupied_until = start
    tiles = sorted(tiles, key=lambda tile: (tile.start, -tile.end, tile.key))
    tick_size = next((tile.tick_size for tile in tiles if not tile.reason), None)
    for tile in tiles:
        left, right = max(start, tile.start, occupied_until), min(end, tile.end)
        if left >= right:
            continue
        path = tile.path(cache)
        if tile.reason or (tick_size is not None and tile.tick_size != tick_size):
            state = "unavailable"
        else:
            try:
                meta = json.loads((path / "metadata.json").read_text())
            except (OSError, ValueError):
                state = (
                    "unavailable"
                    if path.with_suffix(".error").is_file()
                    else "preparing"
                )
            else:
                state = "ready"
                ready.append((path, meta, left, right, tile.start))
        progress[state] += 1
        coverage[state].append((left, right))
        occupied_until = right

    result = dict(
        start_ns=start,
        end_ns=start + cols * step,
        bin_seconds=step // SECOND,
        columns=cols,
        range_start_ns=range_start,
        range_end_ns=range_end,
        progress=progress,
        coverage={state: _merge(intervals) for state, intervals in coverage.items()},
    )
    if not ready:
        return result

    low = min(meta["low_tick"] for _, meta, _, _, _ in ready)
    high = max(meta["low_tick"] + meta["rows"] - 1 for _, meta, _, _, _ in ready)
    if prices is not None:
        if not all(np.isfinite(prices)) or not prices[0] < prices[1]:
            raise ValueError("Choose finite increasing price bounds")
        low = int(np.ceil(prices[0] / tick_size - 1e-8))
        high = max(low, int(np.floor(prices[1] / tick_size + 1e-8)))
    stride = max(1, (high - low + HEIGHT) // HEIGHT)
    rows = (high - low) // stride + 1
    detail = None
    all_sides = all(meta.get("sides") for _, meta, *_ in ready)
    if numeric and all_sides and cols * (high - low + 1) <= MAX_DETAIL_CELLS:
        detail = np.zeros((cols, high - low + 1, 4), dtype=np.float64)
    complete = np.zeros((cols, rows), dtype=np.float32)
    partial = np.zeros_like(complete)
    trades = np.zeros((cols, rows, 3), dtype=np.float32)
    covered, partial_covered = np.zeros(cols), np.zeros(cols)
    last = [None] * cols
    market, depth = [], []
    for path, meta, left, right, tile_start in ready:
        with np.load(path / f"{native}.npz", allow_pickle=False) as data:
            base = int(data["start"])
            # Use whole stored cells. At an overlap boundary only the earlier capture can contribute.
            first = max(0, (left - base) // native_step)
            if left > max(start, tile_start):
                first = (left - base + native_step - 1) // native_step
            stop = min(
                len(data["covered"]), (right - base + native_step - 1) // native_step
            )
            if first >= stop:
                continue
            times = base + np.arange(first, stop, dtype=np.int64) * native_step
            columns = (times - start) // step
            ticks = meta["low_tick"] + np.arange(meta["rows"])
            keep_prices = (ticks >= low) & (ticks <= high)
            price_rows = (ticks[keep_prices] - low) // stride
            for channel, (name, output) in enumerate(
                (("complete", complete), ("partial", partial))
            ):
                stored = data[name][first:stop, keep_prices]
                if stored.ndim == 3:
                    if detail is not None:
                        np.add.at(
                            detail[:, :, channel * 2 : channel * 2 + 2],
                            (columns[:, None], ticks[keep_prices][None, :] - low),
                            stored,
                        )
                    stored = stored.sum(axis=2)
                np.add.at(output, (columns[:, None], price_rows[None, :]), stored)
            np.add.at(covered, columns, data["covered"][first:stop])
            np.add.at(partial_covered, columns, data["partial_covered"][first:stop])
            points = data["trades"]
            points = points[(points[:, 0] >= first) & (points[:, 0] < stop)]
            if prices is not None:
                points = points[
                    (points[:, 1] * tick_size >= prices[0])
                    & (points[:, 1] * tick_size <= prices[1])
                ]
            if len(points):
                trade_cols = (
                    base + points[:, 0].astype(np.int64) * native_step - start
                ) // step
                price_rows = (
                    np.floor((points[:, 1] + 0.5 - low) / stride)
                    .astype(int)
                    .clip(0, rows - 1)
                )
                np.add.at(
                    trades,
                    (trade_cols, price_rows, points[:, 2].astype(int)),
                    points[:, 3],
                )
            last_points = data["last"]
            if len(last_points):
                timestamps = base + last_points[:, 0].astype(np.int64)
                mask = (timestamps >= left) & (timestamps < right)
                for timestamp, price in zip(timestamps[mask], last_points[mask, 1]):
                    last[int((timestamp - start) // step)] = [
                        (int(timestamp) - start) / SECOND,
                        float(price),
                    ]
            for name, intervals in (("market", market), ("depth", depth)):
                intervals.extend(
                    (max(left, a), min(right, b))
                    for a, b in meta[name]
                    if a < right and b > left
                )

    np.divide(complete, covered[:, None], out=complete, where=covered[:, None] > 0)
    np.divide(
        partial,
        partial_covered[:, None],
        out=partial,
        where=partial_covered[:, None] > 0,
    )
    result.update(
        rows=rows,
        low_tick=low,
        tick_stride=stride,
        tick_size=tick_size,
        market=_merge(market),
        depth=_merge(depth),
        last=last,
    )
    if numeric:
        liquidity = None
        if detail is not None:
            column, row, channel = np.nonzero(detail > 0)
            if len(column) <= MAX_DETAIL_LEVELS:
                seconds = np.where(
                    channel < 2, covered[column], partial_covered[column]
                )
                observed = seconds > 0
                records = level_records(
                    column[observed] * 4 + channel[observed],
                    (low + row[observed]) * tick_size,
                    detail[column[observed], row[observed], channel[observed]]
                    / seconds[observed],
                )
                liquidity = display_levels(records, tick_size)
        trade_cols, trade_rows, sides = np.nonzero(trades)
        sizes = trades[trade_cols, trade_rows, sides]
        keep = np.argsort(-sizes, kind="stable")[:2500]
        result.update(
            quantities=quantities(complete.T, partial.T),
            channels=["verified", "partial"],
            liquidity=liquidity,
            liquidity_status=None if liquidity else ("zoom" if all_sides else "legacy"),
            aggregation="time-weighted",
            last=[
                None if point is None else [point[0], point[1] * tick_size]
                for point in last
            ],
            storage="published",
            quantity_unit="recorded size units",
            trade_points=[
                [
                    (int(trade_cols[i]) + 0.5) * step / SECOND,
                    (low + int(trade_rows[i]) * stride) * tick_size,
                    int(sides[i]),
                    float(sizes[i]),
                ]
                for i in keep
            ],
            trade_cells_omitted=max(0, len(sizes) - len(keep)),
            trade_bin_seconds=step // SECOND,
        )
        return result
    positive = np.concatenate((complete[complete > 0], partial[partial > 0]))
    ceiling = float(np.percentile(positive, 99)) if len(positive) else 1.0
    intensity = np.zeros((rows, cols, 2), dtype=np.uint8)
    for channel, values, evidence in (
        (0, complete, covered),
        (1, partial, partial_covered),
    ):
        scale = np.minimum(values / ceiling, 1.0) ** 0.6
        intensity[:, :, channel] = np.round(
            255 * scale * np.minimum(evidence[:, None] / (step / SECOND), 1.0) ** 0.5
        ).T

    amounts = trades.sum(axis=2)
    trade_cols, trade_rows = np.nonzero(amounts)
    sizes = amounts[trade_cols, trade_rows]
    if len(sizes) > 2500:
        keep = np.argpartition(sizes, -2500)[-2500:]
        trade_cols, trade_rows, sizes = trade_cols[keep], trade_rows[keep], sizes[keep]
    sides = trades[trade_cols, trade_rows].argmax(axis=1)
    result.update(
        ceiling=ceiling,
        trades=[
            [int(c), int(r), int(s), float(q)]
            for c, r, s, q in zip(trade_cols, trade_rows, sides, sizes)
        ],
        pixels=b64encode(intensity.tobytes()).decode("ascii"),
    )
    return result


def sampled_viewport(books, prints, bounds, left, right, step):
    """Adapt exchange L2 samples to the shared historical viewer's viewport format.

    One observation per displayed column, with no interpolation across uncovered columns.
    Print rows are (absolute time bin, representative price, side, quantity, latest time in µs).
    """
    factor = 1_000_000
    start = left // step * step
    end = (right + step - 1) // step * step
    cols = (end - start) // step
    origin = start // step
    depth = [
        ((t // step) * step * factor, (t // step + 1) * step * factor)
        for t, _, _ in books
    ]
    market = [(col * step * factor, (col + 1) * step * factor) for col, *_ in prints]
    prices = [
        float(level["price"]) for _, bids, asks in books for level in (*bids, *asks)
    ]
    prices.extend(price for _, price, _, _, _ in prints)
    result = dict(
        start_ns=start * factor,
        end_ns=end * factor,
        bin_seconds=step // 1000,
        columns=cols,
        range_start_ns=bounds[0] * factor,
        range_end_ns=bounds[1] * factor,
        progress=dict(ready=int(bool(prices)), preparing=0, unavailable=0),
        coverage=dict(ready=_merge(depth + market), preparing=[], unavailable=[]),
    )
    if not prices:
        return result

    low, high = min(prices), max(prices)
    if low == high:
        low *= 0.9999
        high *= 1.0001
    tick = (high - low) / (HEIGHT - 1)

    def price_row(price):
        return min(HEIGHT - 1, max(0, round((float(price) - low) / tick)))

    values = np.zeros((HEIGHT, cols), dtype=np.float32)
    for t, bids, asks in books:
        for entry in (*bids, *asks):
            values[price_row(entry["price"]), t // step - origin] += float(
                entry["quantity"]
            )
    positive = values[values > 0]
    ceiling = float(np.percentile(positive, 99)) if len(positive) else 1.0
    intensity = np.zeros((HEIGHT, cols, 2), dtype=np.uint8)
    intensity[:, :, 1] = np.round(255 * np.minimum(values / ceiling, 1.0) ** 0.6)
    last = [None] * cols
    trades = []
    for col, price, side, quantity, stamp in prints:
        column = col - origin
        last[column] = [(stamp - start * 1000) / 1e6, price]
        trades.append([column, price_row(price), int(side == "buy"), quantity])
    result.update(
        rows=HEIGHT,
        low_tick=low / tick,
        tick_stride=1,
        tick_size=tick,
        ceiling=ceiling,
        market=_merge(market),
        depth=_merge(depth),
        last=last,
        trades=trades,
        pixels=b64encode(intensity.tobytes()).decode("ascii"),
    )
    return result

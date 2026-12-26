"""Crypto order book archive: recorded coverage and resting liquidity."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import re

from backend.common.common import atomic_write_json
from backend.common.paths import ROOT
from backend.markets.crypto.book_validity import VALIDATED, book_state
from backend.research_ai.statistics import days_between, missing_dates
from backend.research_ai.reads.base import DAY, MINUTE, Unavailable, plain, storage


BOOK_CACHE = "research_ai/book-coverage"


def _day_ms(day):
    return int(datetime.fromisoformat(day + "T00:00:00+00:00").timestamp() * 1000)


def _connection():
    import duckdb

    con = duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "512MiB"})
    con.execute("SET enable_progress_bar = false")
    return con


def _scan(con, files, start):
    """{instrument: {first, last, minutes: [[from_minute, to_minute)…]}} of the snapshots in these files."""
    listings = {}
    for name, minute, first, last in con.execute(
        """SELECT instrument, (time_ms - $2) // 60000 AS minute, min(time_ms), max(time_ms)
           FROM read_parquet($1) WHERE time_ms >= $2 AND time_ms < $2 + 86400000 GROUP BY 1, 2 ORDER BY 1, 2""",
        [files, start],
    ).fetchall():
        item = listings.setdefault(name, dict(first=first, last=last, minutes=[]))
        item["last"] = last
        item["minutes"].append([minute, minute + 1])
    return {n: dict(i, minutes=_joined(i["minutes"])) for n, i in listings.items()}


def _joined(minutes):
    """Sorted, non-overlapping minute ranges."""
    joined = []
    for a, b in sorted(minutes):
        if joined and a <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], b)
        else:
            joined.append([a, b])
    return joined


def _merged(old, new):
    merged = dict(old)
    for name, item in new.items():
        if known := old.get(name):
            item = dict(
                first=min(known["first"], item["first"]),
                last=max(known["last"], item["last"]),
                minutes=_joined([*known["minutes"], *item["minutes"]]),
            )
        merged[name] = item
    return merged


def _index_day(con, store, exchange, day):
    """{instrument: [first_ms, last_ms, [[from_minute, to_minute)…]]} of the retained book snapshots of one day."""
    start = _day_ms(day)
    files = store.files(exchange, "books", start, start + DAY)
    if not files:
        return {}
    own = ROOT / "state" / BOOK_CACHE / exchange / f"{day}.json"
    heatmap = (
        ROOT / f"state/market_depth_heatmap/crypto-coverage-v1/{exchange}/{day}.json"
    )
    known, listings = set(), {}
    for path in (heatmap, own):
        try:
            books = json.loads(path.read_text())["books"]
            covered = set(books["files"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # Batches never change, so an index of some of them stays valid while the day grows.
        # Compaction replaces them, and then no older index describes this archive.
        if covered <= set(files) and len(covered) > len(known):
            known, listings = covered, books["listings"]
    if added := [f for f in files if f not in known]:
        listings = _merged(listings, _scan(con, added, start))
        if not storage().settings.readonly:
            atomic_write_json(dict(books=dict(files=files, listings=listings)), own)
    return {n: [i["first"], i["last"], i["minutes"]] for n, i in listings.items()}


def _exchanges(store):
    base = store.directory("binance").parent
    if not base.is_dir():
        raise Unavailable("No crypto order book archive exists on this installation")
    return sorted(p.name for p in base.iterdir() if (p / "books").is_dir())


def _levels(con, store, exchange, days, wanted):
    """Observed levels per side on the first and latest compacted day: one file per day, one listing at a time."""
    found = defaultdict(list)
    for day in days:
        start = _day_ms(day)
        files = store.files(exchange, "books", start, start + DAY)
        # An uncompacted day has hundreds of batches. A few of them show its depth.
        files = files if len(files) <= 3 else files[:: max(1, len(files) // 3)][:3]
        if not files:
            continue
        for row in con.execute(
            """SELECT instrument, count(*), min(len(bids)), median(len(bids)), max(len(bids)),
                      min(len(asks)), median(len(asks)), max(len(asks))
               FROM read_parquet(?) WHERE list_contains(?, instrument) AND len(bids) > 0 AND len(asks) > 0
               GROUP BY 1""",
            [files, wanted],
        ).fetchall():
            found[row[0]].append(
                dict(
                    day=day,
                    snapshots_checked=row[1],
                    bids=dict(minimum=row[2], median=row[3], maximum=row[4]),
                    asks=dict(minimum=row[5], median=row[6], maximum=row[7]),
                )
            )
    return found


def book_coverage(listings, exchanges=(), start=None, end=None, levels=True):
    """Recorded order book time per exchange and listing. ``listings``: [{id, exchange, market, base, quote}]."""
    from backend.markets.crypto.flow_storage import FlowStorage

    store = FlowStorage(ROOT)
    wanted = {item["id"]: item for item in listings}
    now = datetime.now(timezone.utc)
    result, unique, pairs = [], set(), 0
    with _connection() as con:
        for exchange in _exchanges(store):
            if exchanges and exchange not in exchanges:
                continue
            folder = store.directory(exchange) / "books"
            days = sorted(
                p.name
                for p in folder.iterdir()
                if re.fullmatch(r"\d{4}-\d\d-\d\d", p.name)
                and (not start or p.name >= start)
                and (not end or p.name <= end)
            )
            per = defaultdict(list)
            with store.read_lock([exchange]):
                for day in days:
                    for name, (first, last, minutes) in _index_day(
                        con, store, exchange, day
                    ).items():
                        if name in wanted and minutes:
                            per[name].append((day, first, last, minutes))
                settled = [d for d in days if d < now.date().isoformat()]
                sample = sorted({*settled[:1], *settled[-1:]}) or days[-1:]
                depth = (
                    _levels(con, store, exchange, sample, list(per))
                    if levels and per
                    else {}
                )
            rows, recorded = [], set()
            for name, entries in sorted(per.items()):
                dates = [e[0] for e in entries]
                recorded.update(dates)
                total, longest, previous = 0, 0, None
                day_rows = []
                for day, first, last, minutes in entries:
                    count = sum(b - a for a, b in minutes)
                    total += count
                    base = _day_ms(day) // MINUTE
                    for a, b in minutes:
                        if previous is not None:
                            longest = max(longest, base + a - previous)
                        previous = base + b
                    possible = 1440
                    if day == now.date().isoformat():
                        possible = now.hour * 60 + now.minute + 1
                    day_rows.append(
                        dict(
                            date=day,
                            recorded_hours=round(count / 60, 2),
                            coverage_percent=round(min(100, 100 * count / possible), 1),
                        )
                    )
                item = wanted[name]
                rows.append(
                    dict(
                        instrument=name,
                        market=item.get("market"),
                        base=item.get("base"),
                        quote=item.get("quote"),
                        earliest=plain(
                            datetime.fromtimestamp(entries[0][1] / 1000, timezone.utc)
                        ),
                        latest=plain(
                            datetime.fromtimestamp(entries[-1][2] / 1000, timezone.utc)
                        ),
                        calendar_span_days=days_between(dates[0], dates[-1]),
                        recorded_dates=len(dates),
                        missing_dates=missing_dates(dates),
                        recorded_hours=round(total / 60, 1),
                        longest_gap_hours=round(longest / 60, 2),
                        days=day_rows,
                        observed_levels_per_side=depth.get(name, []),
                    )
                )
            unique |= recorded
            pairs += len(recorded)
            if rows:
                result.append(
                    dict(
                        exchange=exchange,
                        recorded_dates=len(recorded),
                        earliest_date=min(recorded),
                        latest_date=max(recorded),
                        listings=rows,
                    )
                )
    dates = sorted(unique)
    return dict(
        unique_recorded_dates=len(dates),
        first_date=dates[0] if dates else None,
        last_date=dates[-1] if dates else None,
        calendar_span_days=days_between(dates[0], dates[-1]) if dates else 0,
        dates_missing_on_every_exchange=missing_dates(dates),
        exchange_days=pairs,
        exchanges=result,
        definitions=dict(
            unique_recorded_dates="UTC dates with at least one retained snapshot on any exchange",
            exchange_days="Recorded dates added up per exchange. One date recorded on three exchanges counts three times",
            recorded_hours="Minutes with at least one snapshot, divided by 60. Not a claim of continuous coverage",
            observed_levels_per_side="Price levels found in stored snapshots of the first and latest completed days",
            validity="Coverage of the raw archive. Kraken snapshots before 21 December 2026, 11:51 UTC carry no exchange time, "
            "so their age is unknown and calculations leave them out",
            record_type="Periodic full snapshots of the best levels, not a complete event stream",
        ),
    )


def book_liquidity(listings, percent, start_ms, end_ms, samples=200):
    """Resting quantity within a distance of the mid price, averaged over sampled snapshots."""
    from backend.markets.crypto.flow_storage import FlowStorage

    store = FlowStorage(ROOT)
    step = max(MINUTE, (end_ms - start_ms) // samples)
    share = percent / 100
    by_exchange = defaultdict(list)
    for item in listings:
        by_exchange[item["exchange"]].append(item)
    rows, excluded = [], []
    with _connection() as con:
        for exchange, items in sorted(by_exchange.items()):
            if not (store.directory(exchange) / "books").is_dir():
                continue
            with store.read_lock([exchange]):
                files = store.files(exchange, "books", start_ms, end_ms)
                if len(files) > samples:
                    files = files[:: len(files) // samples + 1]
                if not files:
                    continue
                state = book_state(con.from_parquet(files, union_by_name=True).columns)
                for item in items:
                    refused = con.execute(
                        f"""SELECT {state} AS state, count(*) FROM read_parquet(?, union_by_name=true)
                            WHERE instrument = ? AND time_ms >= ? AND time_ms < ? GROUP BY 1""",
                        [files, item["id"], start_ms, end_ms],
                    ).fetchall()
                    refused = {n: c for n, c in refused if n != VALIDATED}
                    if refused:
                        excluded.append(dict(instrument=item["id"], snapshots=refused))
                    found = con.execute(
                        f"""
                        WITH picked AS (
                            SELECT time_ms, bids, asks FROM read_parquet($files, union_by_name=true)
                            WHERE instrument = $id AND time_ms >= $start AND time_ms < $end
                              AND len(bids) > 0 AND len(asks) > 0 AND {state} = '{VALIDATED}'
                            QUALIFY row_number() OVER (PARTITION BY time_ms // $step ORDER BY time_ms) = 1
                        ), priced AS (
                            SELECT *, (bids[1].price::DOUBLE + asks[1].price::DOUBLE) / 2 AS mid FROM picked
                        ), measured AS (
                            SELECT time_ms, mid, len(bids) AS bid_levels, len(asks) AS ask_levels,
                              (asks[1].price::DOUBLE - bids[1].price::DOUBLE) / mid * 10000 AS spread_bps,
                              list_sum([x.quantity::DOUBLE FOR x IN bids IF x.price::DOUBLE >= mid * (1 - $share)]) AS bid,
                              list_sum([x.quantity::DOUBLE FOR x IN asks IF x.price::DOUBLE <= mid * (1 + $share)]) AS ask,
                              list_sum([x.quantity::DOUBLE * x.price::DOUBLE FOR x IN bids IF x.price::DOUBLE >= mid * (1 - $share)]) AS bid_value,
                              list_sum([x.quantity::DOUBLE * x.price::DOUBLE FOR x IN asks IF x.price::DOUBLE <= mid * (1 + $share)]) AS ask_value,
                              100 * (1 - bids[-1].price::DOUBLE / mid) AS bid_reach,
                              100 * (asks[-1].price::DOUBLE / mid - 1) AS ask_reach
                            FROM priced
                        )
                        SELECT count(*), min(time_ms), max(time_ms), avg(mid), avg(spread_bps),
                               avg(coalesce(bid, 0)), avg(coalesce(ask, 0)), avg(coalesce(bid_value, 0)), avg(coalesce(ask_value, 0)),
                               median(bid_reach), median(ask_reach),
                               avg(CASE WHEN least(bid_reach, ask_reach) >= $percent THEN 1.0 ELSE 0 END),
                               median(bid_levels), median(ask_levels)
                        FROM measured""",
                        dict(
                            files=files,
                            id=item["id"],
                            start=start_ms,
                            end=end_ms,
                            step=step,
                            share=share,
                            percent=percent,
                        ),
                    ).fetchone()
                    if not found[0]:
                        continue
                    keys = (
                        "samples first_ms last_ms average_mid average_spread_bps bid_quantity ask_quantity bid_value ask_value "
                        "median_bid_reach_percent median_ask_reach_percent share_of_samples_covering_range median_bid_levels median_ask_levels"
                    ).split()
                    row = dict(zip(keys, map(plain, found)))
                    row = dict(
                        instrument=item["id"],
                        exchange=exchange,
                        market=item.get("market"),
                        base=item.get("base"),
                        quote=item.get("quote"),
                        quantity_unit=item.get("volume_unit") or item.get("base"),
                        source="sampled top levels",
                        **row,
                    )
                    # Fewer stored levels than the range needs: the true amount is larger.
                    row["is_lower_bound"] = row["share_of_samples_covering_range"] < 1
                    rows.append(row)
                    deep = _deep_profile(
                        con, store, item, share, start_ms, end_ms, step
                    )
                    if deep:
                        rows.append(deep)
    return dict(
        range_percent=percent,
        start=plain(datetime.fromtimestamp(start_ms / 1000, timezone.utc)),
        end=plain(datetime.fromtimestamp(end_ms / 1000, timezone.utc)),
        sampling=f"at most one snapshot per {step // MINUTE} minutes and listing",
        listings=rows,
        excluded=excluded,
        method="Quantity resting between the mid price and the range on each side, averaged over samples. Values are in the quote currency. "
        "is_lower_bound means the stored levels ended before the range did. "
        "excluded counts snapshots that were not used: exchange_clock is stale, no_exchange_time is of unknown age, "
        "and other states mark a feed that was starting, stopped or broken.",
    )


def _deep_profile(con, store, item, share, start_ms, end_ms, step):
    """The price-step totals some listings keep beyond their exact levels (depth_summary.py)."""
    if not (store.directory(item["exchange"]) / "depth").is_dir():
        return None
    files = store.files(item["exchange"], "depth", start_ms, end_ms)
    if not files:
        return None
    rows = con.execute(
        """SELECT time_ms, unit, bid, ask, bid_bin, bids, ask_bin, asks FROM read_parquet(?)
           WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
           QUALIFY row_number() OVER (PARTITION BY time_ms // ? ORDER BY time_ms) = 1 ORDER BY 1""",
        [files, item["id"], start_ms, end_ms, step],
    ).fetchall()
    if not rows:
        return None
    totals, covered, mids, spreads = [], 0, 0.0, 0.0
    for _, unit, bid, ask, bid_bin, bids, ask_bin, asks in rows:
        mid = (bid + ask) / 2
        sums = []
        for first, direction, sizes in ((bid_bin, -1, bids), (ask_bin, 1, asks)):
            inside = [
                (size, (first + direction * i) * unit)
                for i, size in enumerate(sizes)
                if abs((first + direction * i) * unit / mid - 1) <= share
            ]
            sums.append((sum(s for s, _ in inside), sum(s * p for s, p in inside)))
        reach = min(
            1 - (bid_bin - len(bids) + 1) * unit / mid,
            (ask_bin + len(asks) - 1) * unit / mid - 1,
        )
        covered += reach >= share
        mids += mid
        spreads += (ask - bid) / mid * 10_000
        totals.append((*sums[0], *sums[1]))
    n = len(rows)
    bid_q, bid_v, ask_q, ask_v = (sum(col) / n for col in zip(*totals))
    return dict(
        instrument=item["id"],
        exchange=item["exchange"],
        market=item.get("market"),
        base=item.get("base"),
        quote=item.get("quote"),
        quantity_unit=item.get("volume_unit") or item.get("base"),
        source="price-step totals of the whole tracked book",
        samples=n,
        first_ms=rows[0][0],
        last_ms=rows[-1][0],
        average_mid=mids / n,
        average_spread_bps=spreads / n,
        bid_quantity=bid_q,
        ask_quantity=ask_q,
        bid_value=bid_v,
        ask_value=ask_v,
        share_of_samples_covering_range=covered / n,
        is_lower_bound=covered < n,
    )

"""Research aggregates from observed perpetual-market data and USD reference trades."""

from bisect import bisect_right
from collections import defaultdict
from contextlib import ExitStack, contextmanager
import json
import sys
from time import time_ns

import backend.storage as storage
from backend.common.common import ROOT
from .api import RANGES, rows
from .catalog import instruments, selected
from .kraken import DERIVATIVE_INTERVAL
from .model import EXCHANGES, HOUR, MINUTE, USD_REFERENCES
from .store import existing

FIVE = 5 * MINUTE
HOURS_YEAR = 365 * 24
READ_LOCK_SECONDS = 2

PERIOD_FIELDS = {
    "close": "priceNative",
    "mark": "mark",
    "index_price": "index",
    "open_interest": "oiNative",
    "open_interest_quote": "oiQuote",
    "premium": "premium",
    "indicated_funding": "predictedFunding",
    "account_ratio": "accountRatio",
    "top_account_ratio": "topAccounts",
    "top_position_ratio": "topPositions",
    "top_open_interest": "topOiNative",
    "taker_ratio": "takerRatio",
}
TAKER_TOTALS = {"taker_buy": "takerBuy", "taker_sell": "takerSell"}


def asset_key(item):
    # Builder markets can reuse native crypto tickers for unrelated underlying instruments.
    return item.symbol if item.exchange == "hyperliquid" and item.family else item.base


def at(values, t, age):
    index = bisect_right(values, t, key=lambda row: row[0]) - 1
    return values[index][1] if index >= 0 and t - values[index][0] <= age else None


@contextmanager
def exchange_read(st, exchange, unavailable, label=None):
    with ExitStack() as stack:
        try:
            con = stack.enter_context(existing(st.database_for(exchange)))
        except (storage.LockTimeout, storage.StorageUnavailable):
            con = None
        if con is None:
            unavailable.append(label or exchange)
        yield con


def fx_rates(st, start, end, unavailable):
    with exchange_read(st, "kraken", unavailable, "USD reference trades") as con:
        if con is None:
            return {}
        samples = rows(
            con,
            """
            SELECT instrument, max(time_ms) + ?, arg_max(close, time_ms)
            FROM (
                SELECT instrument, time_ms, close FROM crypto_observations
                WHERE feed = 'bars' AND instrument IN (SELECT unnest(?)) AND time_ms >= ? AND time_ms <= ?
                QUALIFY row_number() OVER (PARTITION BY instrument, time_ms ORDER BY received_ns DESC) = 1
            ) bars WHERE close IS NOT NULL GROUP BY instrument, time_ms // ? ORDER BY 2
        """,
            [
                MINUTE,
                [item.id for item in USD_REFERENCES],
                start - 2 * HOUR - MINUTE,
                end - MINUTE,
                FIVE,
            ],
        )
    result = defaultdict(list)
    names = {item.id: item.base for item in USD_REFERENCES}
    for instrument, t, value in samples:
        result[names[instrument]].append((t, value))
    return result


def quote_fx(item, t, rates):
    return 1.0 if item.quote == "USD" else at(rates.get(item.quote, ()), t, 2 * HOUR)


def usd_value(item, amount, price, fx, unit, *, two_sided=False):
    if amount is None or amount < 0:
        return None
    if two_sided and item.exchange == "hyperliquid":
        # Hyperliquid adds longs and shorts; other venues count one side. Dune documents the same convention:
        # https://docs.dune.com/data-catalog/curated/perpetuals/hyperliquid/perp-market-metrics-daily
        amount /= 2
    if unit == "contracts":
        return amount * float(item.usd_face_value) if item.usd_face_value else None
    return amount * price * fx if unit == item.base and price and fx else None


def periods(con, ids, start, end, step):
    # Filter on each value before selecting its timestamp. A struct containing a null
    # value would itself be non-null and could otherwise replace an older observation.
    samples = ", ".join(
        f"arg_max((observed, CAST({column} AS DOUBLE)), observed) "
        f"FILTER (WHERE {column} IS NOT NULL)"
        for column in PERIOD_FIELDS
    )
    totals = ", ".join(
        f"(max(observed) FILTER (WHERE {column} IS NOT NULL), CAST(sum({column}) AS DOUBLE))"
        for column in TAKER_TOTALS
    )
    columns = ", ".join((*PERIOD_FIELDS, *TAKER_TOTALS))
    return rows(
        con,
        f"""
        WITH observations AS (
            SELECT instrument, feed, time_ms, {columns},
                CASE WHEN feed IN ('bars', 'archive_taker', 'live_taker') THEN time_ms + 60000
                        WHEN feed IN ('mark', 'index', 'premium')
                            OR (feed = 'taker' AND starts_with(instrument, 'kraken:'))
                            THEN time_ms + 300000
                        WHEN feed = 'oi' AND starts_with(instrument, 'kraken:') THEN time_ms + 60000
                        ELSE time_ms END AS observed
            FROM crypto_observations
            WHERE instrument IN (SELECT unnest(?)) AND time_ms >= ? AND time_ms < ?
              AND feed NOT IN ('funding', 'liquidation_total', 'live_mark', 'delivery')
            QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1
        ), preferred AS (
            SELECT * REPLACE (CASE WHEN feed IN ('archive_taker', 'live_taker') THEN 'taker' ELSE feed END AS feed)
            FROM observations
            QUALIFY row_number() OVER (PARTITION BY instrument, CASE WHEN feed IN ('archive_taker', 'live_taker')
                THEN 'taker' ELSE feed END, time_ms ORDER BY feed = 'archive_taker' DESC) = 1
        )
        SELECT instrument, feed, ((observed - 1) // ?) * ? AS bucket, {samples}, {totals}
        FROM preferred WHERE observed > ? AND observed <= ?
        GROUP BY instrument, feed, bucket ORDER BY instrument, bucket
    """,
        [ids, start - FIVE, end, step, step, start, end],
    )


def funding_samples(con, ids, start, end):
    return rows(
        con,
        """
        WITH funding_rows AS (
            SELECT instrument, funding, funding_interval_hours, received_ns,
                CASE WHEN starts_with(instrument, 'binance:') THEN ((time_ms + 500) // 1000) * 1000
                     ELSE time_ms END AS settlement_ms
            FROM crypto_observations
            WHERE instrument IN (SELECT unnest(?)) AND feed = 'funding' AND time_ms >= ? AND time_ms < ?
        )
        SELECT instrument, settlement_ms, funding, funding_interval_hours FROM funding_rows
        WHERE settlement_ms >= ? AND settlement_ms < ?
        QUALIFY row_number() OVER (PARTITION BY instrument, settlement_ms ORDER BY received_ns DESC) = 1
        ORDER BY instrument, settlement_ms
    """,
        [ids, start - 24 * HOUR - 500, end + 500, start - 24 * HOUR, end],
    )


def funding_series(data, start):
    previous = None
    cumulative = 0.0
    series = defaultdict(list)
    for t, rate, interval in data:
        if interval is None and previous is not None:
            elapsed = (t - previous) / HOUR
            hours = round(elapsed)
            if hours in (1, 2, 4, 8) and abs(hours - elapsed) < 0.02:
                interval = hours
        previous = t
        if t < start:
            continue
        cumulative += rate
        series["funding"].append([t, rate * 100])
        series["cumulative"].append([t, cumulative * 100])
        if interval:
            series["annualFunding"].append([t, rate * HOURS_YEAR / interval * 100])
            series["fundingCadence"].append([t, interval])
    return series


def book_periods(item, data, rates):
    series = defaultdict(list)
    previous_mark = previous_index = None
    buckets = defaultdict(dict)
    keys = (*PERIOD_FIELDS.values(), *TAKER_TOTALS.values())
    for _, feed, t, *samples in data:
        result = buckets[t]
        for key, sample in zip(keys, samples, strict=True):
            if sample is None:
                continue
            observed, value = sample
            if value is None:
                continue
            if key == "premium":
                value *= 10_000
            elif key == "predictedFunding":
                value *= 100
            # Feed order breaks ties between observations with the same timestamp.
            if key not in result or (observed, feed) > result[key][:2]:
                result[key] = (observed, feed, value)
            if (
                key == "priceNative"
                and value
                and (fx := quote_fx(item, observed, rates))
            ):
                if "price" not in result or (observed, feed) > result["price"][:2]:
                    result["price"] = (observed, feed, value * fx)
    for t, bucket in sorted(buckets.items()):
        values = {key: value[2] for key, value in bucket.items()}
        mark, index = values.get("mark"), values.get("index")
        if mark is not None:
            previous_mark = bucket["mark"]
        if index is not None:
            previous_index = bucket["index"]
        oi = values.get("oiNative")
        reported = values.get("oiQuote")
        if oi is not None or reported is not None:
            t_native = bucket["oiNative"][0] if oi is not None else None
            t_quote = bucket["oiQuote"][0] if reported is not None else None
            # Prefer time-aligned reported linear notional. Inverse contracts use face value.
            if (
                item.oi_unit != "contracts"
                and reported is not None
                and reported >= 0
                and (t_native is None or abs(t_quote - t_native) <= FIVE)
                and (fx := quote_fx(item, t_quote, rates))
            ):
                values["oiUsd"] = reported * fx
                values["oiTime"] = t_quote
            elif t_native is not None:
                price = next(
                    (
                        sample[2]
                        for sample in (
                            previous_mark,
                            previous_index,
                            bucket.get("priceNative"),
                        )
                        if sample is not None
                        and abs(t_native - sample[0]) <= FIVE + MINUTE
                    ),
                    None,
                )
                values["oiUsd"] = usd_value(
                    item,
                    oi,
                    price,
                    quote_fx(item, t_native, rates),
                    item.oi_unit,
                    two_sided=True,
                )
                values["oiTime"] = t_native
            else:
                values["oiTime"] = t_quote
        if mark and index and abs(bucket["mark"][0] - bucket["index"][0]) <= MINUTE:
            values["markPremium"] = 10_000 * (mark / index - 1)
        if "takerBuy" in values and "takerSell" in values:
            volume = values["takerBuy"] + values["takerSell"]
            if volume > 0:
                values["takerImbalance"] = (
                    100 * (values["takerBuy"] - values["takerSell"]) / volume
                )
        for key, value in values.items():
            if value is not None:
                series[key].append([t, value])
    return series


def flow_series(con, items, start, end, step, rates):
    results = defaultdict(lambda: defaultdict(float))
    report_starts = []
    if not items:
        return results, report_starts
    # Value flows at the underlying candle resolution. Longer chart intervals sum the
    # converted flows, so a last close cannot reprice days of volume or liquidations.
    # A report that crosses a window edge cannot be split into in-window amounts.
    flows = rows(
        con,
        f"""
        WITH raw AS (
            SELECT instrument, feed, time_ms, mark, close, volume, liquidation_total
            FROM crypto_observations
            WHERE instrument IN (SELECT unnest(?)) AND time_ms >= ? AND time_ms < ?
              AND feed IN ('bars', 'mark', 'liquidation_total')
            QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1
        ), prices AS (
            SELECT instrument AS price_id, time_ms // {FIVE} AS price_bucket,
                   coalesce(arg_max(mark, time_ms), arg_max(close, time_ms)) AS bucket_price
            FROM raw WHERE feed IN ('bars', 'mark')
            GROUP BY 1, 2
        )
        SELECT instrument, feed, (time_ms // ?) * ? AS bucket,
            CASE WHEN feed = 'liquidation_total' THEN time_ms END AS report_start,
            CASE WHEN feed = 'liquidation_total' THEN time_ms + {DERIVATIVE_INTERVAL}
                 ELSE ((time_ms // {FIVE}) + 1) * {FIVE} END AS fx_time,
            sum(CASE WHEN feed = 'bars' THEN volume ELSE liquidation_total END) AS native,
            sum(CASE WHEN feed = 'bars' THEN CAST(volume AS DOUBLE) * CAST(close AS DOUBLE)
                     WHEN liquidation_total = 0 THEN 0
                     WHEN p.bucket_price > 0 THEN CAST(liquidation_total AS DOUBLE) * CAST(p.bucket_price AS DOUBLE)
                END) AS quote
        FROM raw r LEFT JOIN prices p ON r.instrument = p.price_id AND r.time_ms // {FIVE} = p.price_bucket
        WHERE feed = 'bars'
            OR (feed = 'liquidation_total' AND liquidation_total >= 0
                AND time_ms + {DERIVATIVE_INTERVAL} <= ?)
        GROUP BY instrument, feed, bucket, report_start, fx_time
    """,
        [list(items), start, end, step, step, end],
    )
    for key, feed, t, report_start, fx_time, native, quote in flows:
        item = items[key]
        metric = "volume" if feed == "bars" else "liquidationTotal"
        fx = quote_fx(item, min(fx_time, end), rates)
        amount = (
            0.0
            if native == 0
            else usd_value(item, native, None, None, item.volume_unit)
            if item.volume_unit == "contracts"
            else quote * fx
            if quote is not None and fx and item.volume_unit == item.base
            else None
        )
        if amount is not None:
            results[key][t, metric] += amount
            if report_start is not None and item.exchange == "kraken":
                report_starts.append((key, report_start))
    return results, report_starts


def liquidation_series(con, items, start, end, step, rates, report_starts):
    query = """
        SELECT instrument, time_ms, side, price, quantity
        FROM crypto_liquidations
        WHERE instrument IN (SELECT unnest(?)) AND time_ms >= ? AND time_ms < ?
    """
    args = [list(items), start, end]
    uncovered = query
    coverage_args = []
    if report_starts:
        # A report covers [start, start + interval) for its own listing. All
        # reports have the same duration, so only the latest start can cover a fill.
        instruments, starts = zip(*report_starts, strict=True)
        coverage_args = [list(instruments), list(starts)]
        uncovered = f"""
            SELECT e.* FROM ({query}) e
            ASOF LEFT JOIN (SELECT unnest(?) AS instrument, unnest(?) AS report_start) r
              ON e.instrument = r.instrument AND e.time_ms >= r.report_start
            WHERE r.report_start IS NULL OR e.time_ms >= r.report_start + {DERIVATIVE_INTERVAL}
        """
    trades = rows(
        con,
        f"""
        SELECT instrument, ((time_ms // ?) + 1) * ? AS fx_time, (time_ms // ?) * ? AS bucket,
            side, sum(quantity), sum(CAST(price AS DOUBLE) * CAST(quantity AS DOUBLE))
        FROM ({uncovered}) GROUP BY instrument, fx_time, bucket, side
    """,
        [FIVE, FIVE, step, step, *args, *coverage_args],
    )
    values = defaultdict(lambda: defaultdict(float))
    for instrument, t, bucket, side, quantity, quote in trades:
        item = items[instrument]
        fx = quote_fx(item, min(t, end), rates)
        if item.volume_unit == "contracts":
            usd = usd_value(item, quantity, None, None, item.volume_unit)
        else:
            usd = quote * fx if item.volume_unit == item.base and fx else None
        if usd is not None:
            values[instrument][bucket, "liquidation" + side.title()] += usd
    recent = []
    # Keep the observed tape available even where a report supplies the chart total.
    for instrument, t, side, price, quantity in rows(
        con, query + " ORDER BY time_ms DESC LIMIT 80", args
    ):
        item = items[instrument]
        usd = usd_value(
            item, quantity, price, quote_fx(item, t, rates), item.volume_unit
        )
        recent.append(
            dict(
                instrument=instrument,
                time=t,
                side=side,
                price=price,
                quantity=quantity,
                usd=usd,
            )
        )
    return values, recent


def spot_basis(con, markets, spots, start, end, step):
    refs = {item.symbol: item for item in spots}
    pairs = []
    for market in markets.values():
        reference = refs.get(market.symbol)
        if reference is None or (market.base, market.quote) != (
            reference.base,
            reference.quote,
        ):
            reference = next(
                (
                    spot
                    for spot in spots
                    if (spot.base, spot.quote) == (market.base, market.quote)
                ),
                None,
            )
        if reference:
            pairs.append((market.id, reference.id))
    if not pairs:
        return {}
    perps, spot_ids = zip(*pairs, strict=True)
    data = rows(
        con,
        """
        WITH pairs AS (SELECT unnest(?) AS perp, unnest(?) AS spot),
        bars AS (
            SELECT instrument, time_ms, close FROM crypto_observations
            WHERE feed = 'bars' AND time_ms >= ? AND time_ms < ?
                AND instrument IN (SELECT unnest(?))
            QUALIFY row_number() OVER (PARTITION BY instrument, time_ms ORDER BY received_ns DESC) = 1
        )
        SELECT p.perp, (f.time_ms // ?) * ? AS bucket,
            arg_max(10000 * (CAST(f.close AS DOUBLE) / CAST(s.close AS DOUBLE) - 1), f.time_ms)
        FROM pairs p JOIN bars f ON p.perp = f.instrument
        JOIN bars s ON p.spot = s.instrument AND f.time_ms = s.time_ms
        WHERE s.close > 0 GROUP BY p.perp, bucket ORDER BY bucket
    """,
        [
            list(perps),
            list(spot_ids),
            start,
            end - MINUTE,
            list(set(perps) | set(spot_ids)),
            step,
            step,
        ],
    )
    result = defaultdict(list)
    for instrument, t, value in data:
        result[instrument].append([t, value])
    return result


def market_data(st, listings, start, end, step, rates, spots, unavailable):
    series = {}
    events = []
    for exchange in EXCHANGES:
        items = {item.id: item for item in listings if item.exchange == exchange}
        if not items:
            continue
        with exchange_read(st, exchange, unavailable) as con:
            if con is None:
                continue
            observations, funding = defaultdict(list), defaultdict(list)
            for row in periods(con, list(items), start, end, step):
                observations[row[0]].append(row)
            for instrument, t, rate, interval in funding_samples(
                con, list(items), start, end
            ):
                funding[instrument].append((t, rate, interval))
            flows, report_starts = flow_series(con, items, start, end, step, rates)
            basis = spot_basis(
                con,
                items,
                [spot for spot in spots if spot.exchange == exchange],
                start,
                end,
                step,
            )
            liquidations, recent = liquidation_series(
                con, items, start, end, step, rates, report_starts
            )
            events.extend(recent)
        for instrument, item in items.items():
            data = book_periods(item, observations[instrument], rates)
            data.update(funding_series(funding[instrument], start))
            if instrument in basis:
                data["basis"] = basis[instrument]
            for (bucket, metric), amount in sorted(
                (flows[instrument] | liquidations[instrument]).items()
            ):
                data[metric].append([bucket, amount])
            series[instrument] = data
    return series, sorted(events, key=lambda event: event["time"], reverse=True)[:80]


def aggregate(markets, start, end, step):
    totals = defaultdict(list)
    point_maps = {
        m["id"]: {name: dict(points) for name, points in m["series"].items()}
        for m in markets
    }
    shares = defaultdict(list)
    per_bucket = []
    previous = {}
    latest_oi = {}
    for t in range(start // step * step, end, step):
        interest, weighted, prices, venues = {}, {}, [], defaultdict(float)
        for market in markets:
            key = market["id"]
            s = point_maps[key]
            if t in s.get("price", {}):
                prices.append(s["price"][t])
            oi_time = s.get("oiTime", {}).get(t)
            amount = s.get("oiUsd", {}).get(t)
            if oi_time is not None:
                latest_oi[key] = (oi_time, amount)
            oi_time, amount = latest_oi.get(key, (0, None))
            if amount is None or min(t + step, end) - oi_time > 30 * MINUTE:
                continue
            interest[key] = amount
            venues[market["exchange"]] += amount
            rates = market["series"].get("annualFunding", [])
            i = bisect_right(rates, min(t + step, end), key=lambda point: point[0]) - 1
            if i >= 0:
                t_rate, rate = rates[i]
                hours = s["fundingCadence"][t_rate]
                if min(t + step, end) - t_rate <= hours * HOUR + 2 * MINUTE:
                    weighted[key] = (amount, rate)
        if prices:
            # Median of USD-converted listing closes at this chart resolution.
            middle = len(prices) // 2
            prices.sort()
            totals["price"].append(
                [
                    t,
                    prices[middle]
                    if len(prices) % 2
                    else (prices[middle - 1] + prices[middle]) / 2,
                ]
            )
        if interest:
            total = sum(interest.values())
            totals["oiUsd"].append([t, total])
            totals["oiCoverage"].append([t, len(interest)])
            for exchange, value in venues.items():
                if total:
                    shares[exchange].append([t, 100 * value / total])
            common = previous.keys() & interest.keys()
            baseline = sum(previous[key] for key in common)
            if baseline > 0:
                totals["oiChange"].append(
                    [t, 100 * (sum(interest[key] for key in common) / baseline - 1)]
                )
            per_bucket.append((t, interest))
        previous = interest
        if weighted and (denominator := sum(pair[0] for pair in weighted.values())) > 0:
            totals["weightedFunding"].append(
                [
                    t,
                    sum(amount * rate for amount, rate in weighted.values())
                    / denominator,
                ]
            )
            totals["fundingCoverage"].append([t, len(weighted)])
    latest = per_bucket[-1] if per_bucket else (None, {})
    first = per_bucket[0] if per_bucket else (None, {})
    common = first[1].keys() & latest[1].keys()
    base = sum(first[1][key] for key in common)
    window_change = (
        100 * (sum(latest[1][key] for key in common) / base - 1)
        if len(per_bucket) > 1
        and base > 0
        and first[0] - start <= step
        and end - latest[0] <= step + 30 * MINUTE
        else None
    )
    return totals, shares, latest, window_change, len(common)


def last(series, key):
    values = series.get(key)
    return values[-1][1] if values else None


def rank(markets, start, end, step):
    groups = defaultdict(list)
    for market in markets:
        groups[market["asset"]].append(market)
    results = []
    for asset, perps in sorted(groups.items()):
        totals, _, latest, change, change_count = aggregate(perps, start, end, step)
        volume, liquidations = [], []
        volume_coverage = liquidation_coverage = 0
        for market in perps:
            series = market["series"]
            if values := series.get("volume"):
                volume_coverage += 1
                volume.extend(amount for _, amount in values)
            observed = [
                amount
                for key in ("liquidationTotal", "liquidationLong", "liquidationShort")
                for _, amount in series.get(key, ())
            ]
            if observed:
                liquidation_coverage += 1
                liquidations.extend(observed)
        fresh = latest[0] is not None and end - latest[0] <= step
        rates = totals.get("weightedFunding", [])
        funding_fresh = rates and end - rates[-1][0] <= step
        results.append(
            dict(
                asset=asset,
                oiUsd=sum(latest[1].values()) if fresh else None,
                oiCoverage=len(latest[1]) if fresh else 0,
                listed=len(perps),
                oiChange=change,
                changeCoverage=change_count if change is not None else 0,
                funding=last(totals, "weightedFunding") if funding_fresh else None,
                fundingCoverage=last(totals, "fundingCoverage") if funding_fresh else 0,
                volume=sum(volume) if volume else None,
                volumeCoverage=volume_coverage,
                liquidations=sum(liquidations) if liquidations else None,
                liquidationCoverage=liquidation_coverage,
            )
        )
    return results


def response(st, listings, window, now, target=None):
    length, step = RANGES[window]
    step = max(FIVE, step)
    end = now
    start = end - length
    perps = tuple(
        item
        for item in listings
        if item.market == "perp"
        and (target is None or target in (item.id, asset_key(item)))
    )
    unavailable = []
    rates = fx_rates(st, start, end, unavailable)
    spots = tuple(item for item in listings if target and item.market == "spot")
    fetched, events = market_data(
        st, perps, start, end, step, rates, spots, unavailable
    )
    markets = [
        dict(
            id=item.id,
            exchange=item.exchange,
            symbol=item.symbol,
            quote=item.quote,
            asset=asset_key(item),
            oiUnit=item.oi_unit,
            volumeUnit=item.volume_unit,
            series=fetched.get(item.id, {}),
        )
        for item in perps
    ]
    if target is None:
        return dict(rankings=rank(markets, start, end, step), unavailable=unavailable)
    totals, shares, _, change, _ = aggregate(markets, start, end, step)
    return dict(
        markets=markets,
        totals=totals,
        shares=shares,
        events=events,
        change=change,
        step=step,
        unavailable=unavailable,
    )


def main():
    window, target = sys.argv[1:]
    catalog = instruments(ROOT)
    tracked = selected(ROOT, catalog=catalog)
    if target in catalog:
        listings = (
            catalog[target],
            *(item for item in tracked if item.market == "spot"),
        )
    else:
        listings = tracked
    st = storage.for_root(
        overrides={"lock_timeout": READ_LOCK_SECONDS, "read_idle_seconds": 0}
    )
    result = response(st, listings, window, time_ns() // 1_000_000, target or None)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()

"""Adapter from published Depth Archive events to a bounded producer replay scene and PNG."""

from math import ceil, floor


from backend.markets.market_depth.archive_queries import bounded_events, event_db


def price_bounds(path, capture, window, *, threads=2, deadline=None):
    """Fit the visible trades first and fall back to priced MBP updates for quiet windows."""
    if window.low_tick is not None:
        return window.low_tick, window.high_tick
    sql = """
        WITH observed AS (
            SELECT price_ticks, type, (type = 'TRADE' AND NOT coalesce(is_otc, false)) AS trade
            FROM read_parquet(?)
            WHERE alias = ? AND timestamp_ns >= ? AND timestamp_ns < ?
              AND quantity > 0 AND isfinite(price_ticks) AND type IN ('TRADE', 'DEPTH')
        )
        SELECT min(price_ticks) FILTER (WHERE trade), max(price_ticks) FILTER (WHERE trade),
               approx_quantile(price_ticks, 0.5) FILTER (WHERE trade),
               approx_quantile(price_ticks, 0.5) FILTER (WHERE type = 'DEPTH')
        FROM observed
    """
    connection = event_db(threads) if deadline is None else bounded_events(deadline)
    with connection as db:
        source = [str(path), capture["alias"]]
        low, high, median, depth_median = db.execute(
            sql, [*source, window.start_ns, window.end_ns]
        ).fetchone()
        if median is None and depth_median is None:
            # Give an empty window a price axis from the same capture without displaying its earlier trades.
            _, _, trade_reference, depth_reference = db.execute(
                sql,
                [
                    *source,
                    capture["default_start_ns"],
                    capture["default_end_ns"],
                ],
            ).fetchone()
            depth_median = (
                trade_reference if trade_reference is not None else depth_reference
            )
    if median is None and depth_median is None:
        raise ValueError("This capture has no priced events in its opening window")
    if median is None:
        low = high = median = depth_median
    low, high = floor(low) - 20, ceil(high) + 20
    if high - low + 1 > window.price_limit:
        low = max(
            low,
            min(floor(median) - window.price_limit // 2, high - window.price_limit + 1),
        )
        high = low + window.price_limit - 1
    return low, high

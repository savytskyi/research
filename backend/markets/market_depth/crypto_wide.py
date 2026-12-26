"""Read the per-step depth summaries that extend the exact sampled levels."""

from backend.markets.crypto.depth_summary import LISTINGS, bin_unit

# Closer views show exact levels, which cover little more than a few steps.
MIN_ROWS = 10


def applies(item, view):
    """Whether a view spans enough steps to draw one row per step."""
    if item.id not in LISTINGS or view.recorded or view.method != "average":
        return False
    return view.low is None or view.high - view.low >= MIN_ROWS * bin_unit(view.high)


def load(con, files, item, start, end):
    """Fill `wide_books` and return its coarsest step, or None without a summary."""
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE wide_books AS
        SELECT DISTINCT ON (time_ms) time_ms, unit, bid, ask, bid_bin, bids, ask_bin, asks
        FROM read_parquet(?, union_by_name=true)
        WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
        """,
        [files, item.id, start, end],
    )
    return con.execute("SELECT max(unit) FROM wide_books").fetchone()[0]


def _exact(books, wide):
    # A summary includes the exact levels of the same sample, so it replaces them.
    return f"{books} ANTI JOIN wide_books USING (time_ms)" if wide else books


def samples_sql(books, wide=False):
    """Recorded price range of every sample."""
    sql = f"""SELECT time_ms, bids[-1].price::DOUBLE AS bid_low, bids[1].price::DOUBLE AS bid,
                     asks[1].price::DOUBLE AS ask, asks[-1].price::DOUBLE AS ask_high
              FROM {_exact(books, wide)} WHERE len(bids) > 0 AND len(asks) > 0"""
    if wide:
        sql += """ UNION ALL
            SELECT time_ms, (bid_bin - len(bids) + 1) * unit, bid, ask,
                   (ask_bin + len(asks) - 1) * unit FROM wide_books"""
    return sql


def levels_sql(books, wide=False):
    """Every positive quantity with its price, or the center of its price step."""
    sql = f"""SELECT time_ms, side, level.price::DOUBLE AS price, level.quantity::DOUBLE AS quantity
              FROM {_exact(books, wide)}, LATERAL (
                  SELECT 0 AS side, unnest(bids) AS level
                  UNION ALL SELECT 1, unnest(asks)
              ) WHERE level.quantity > 0"""
    if wide:
        sql += """ UNION ALL SELECT * FROM (
            SELECT time_ms, 0 AS side, (bid_bin - unnest(range(len(bids)))) * unit AS price,
                   unnest(bids)::DOUBLE AS quantity FROM wide_books
            UNION ALL
            SELECT time_ms, 1, (ask_bin + unnest(range(len(asks)))) * unit,
                   unnest(asks)::DOUBLE FROM wide_books
        ) WHERE quantity > 0"""
    return sql

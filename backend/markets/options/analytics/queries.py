"""SQL for options analytics (DuckDB, options.duckdb). Row-level measures come from formulas.py; aggregation runs
in the database.

Every query is bounded by one option expiry (or an explicit list of (expiry, run) pairs) and a
bounded set of snapshot runs:
  option_contracts (expiry_id, strike, right)          -> contracts of an expiry
  UNIQUE (run_id, option_contract_id) on observations  -> one observation per contract/run
  option_expiry_snapshots (catalog)                   -> snapshot selection, strike history
"""

import json

from backend.markets.options.store import PUBLISHED_RUN_SQL

from .formulas import (
    DEFAULT_GEX_MOVE,
    GREEKS,
    canonical_greek_source_sql,
    canonical_greek_sql,
    canonical_iv_sql,
    gamma_oi_sql,
    gross_gamma_exposure_sql,
    has_data_sql,
    iv_source_sql,
    price_magnifier_sql,
    signed_gex_proxy_sql,
    volume_sql,
)

MULTIPLIER = (
    "CASE WHEN isfinite(COALESCE(c.multiplier, e.multiplier)) "
    "AND COALESCE(c.multiplier, e.multiplier) > 0 THEN COALESCE(c.multiplier, e.multiplier) END"
)
# Greeks are read in the quote unit and USD measures use the point value (formulas.py "Price magnifier").
MAGNIFIER = price_magnifier_sql("c")
POINT_VALUE = f"({MULTIPLIER} / {MAGNIFIER})"


def _placeholders(values):
    return ",".join("?" * len(values)) or "NULL"


def _measures(o="o", move=DEFAULT_GEX_MOVE):
    """Canonical per-observation measures, aliased."""
    columns = [
        f"{o}.open_interest AS open_interest",
        f"{volume_sql(o)} AS volume",
        f"{canonical_iv_sql(o)} AS iv",
        f"{iv_source_sql(o)} AS iv_source",
        f"{canonical_greek_source_sql('gamma', o)} AS gamma_source",
    ]
    columns += [f"{canonical_greek_sql(g, o, MAGNIFIER)} AS {g}" for g in GREEKS]
    columns += [
        f"{MAGNIFIER} AS price_magnifier",
        f"{gamma_oi_sql(o, MAGNIFIER)} AS gamma_oi",
        f"{gross_gamma_exposure_sql(o, POINT_VALUE, move, MAGNIFIER)} AS gross_gamma_exposure",
        f"{signed_gex_proxy_sql(o, 'c', POINT_VALUE, move, MAGNIFIER)} AS signed_gex_proxy",
    ]
    return columns


def chain_rows(
    db, expiry_id, run_id, comparisons, baseline_runs, move=DEFAULT_GEX_MOVE
):
    """One row per contract of the expiry observed in ``run_id`` with comparison OI/IV and the
    trailing volume baseline. ``comparisons`` is {name: run_id or None}; a None run never matches,
    so its values are NULL."""
    names = list(comparisons)
    compare_columns = "".join(
        f", p{i}.open_interest AS oi_{name}, p{i}.market_data_type AS oi_feed_{name}, {canonical_iv_sql(f'p{i}')} AS iv_{name}, {iv_source_sql(f'p{i}')} AS iv_source_{name}, {volume_sql(f'p{i}')} AS volume_{name}"
        for i, name in enumerate(names)
    )
    compare_joins = "".join(
        f" LEFT JOIN option_observations p{i} ON p{i}.run_id = ? AND p{i}.option_contract_id = c.id"
        for i in range(len(names))
    )
    sql = (
        f"WITH baseline AS (SELECT b.option_contract_id, b.market_data_type, AVG({volume_sql('b')}) AS mean, "
        f"COUNT({volume_sql('b')}) AS n, MAX(CASE WHEN b.run_id = ? THEN {volume_sql('b')} END) AS latest "
        f"FROM option_contracts bc JOIN option_observations b "
        f"ON b.option_contract_id = bc.id AND b.run_id IN ({_placeholders(baseline_runs)}) "
        f"WHERE bc.expiry_id = ? GROUP BY b.option_contract_id, b.market_data_type) "
        f"SELECT c.id AS contract_id, c.con_id, c.underlying_con_id, c.local_symbol, c.trading_class, c.strike, c.right, c.currency, "
        f"{MULTIPLIER} AS multiplier, o.run_id, o.captured_at, o.trading_date, o.underlying_price AS future_price, "
        f"o.underlying_price_source AS future_price_source, o.last_tick_at, o.status, o.bid, o.ask, o.last, o.midpoint, o.market_data_type, "
        f"o.model_iv, o.bid_iv, o.ask_iv, o.last_iv, o.implied_volatility AS tick24_iv, "
        f"{', '.join(_measures('o', move))}{compare_columns}, "
        f"baseline.mean AS volume_baseline_mean, baseline.latest AS volume_baseline_latest, "
        f"COALESCE(baseline.n, 0) AS volume_baseline_count "
        f"FROM option_contracts c JOIN option_expiries e ON e.id = c.expiry_id "
        f"JOIN option_observations o ON o.run_id = ? AND o.option_contract_id = c.id{compare_joins} "
        f"LEFT JOIN baseline ON baseline.option_contract_id = c.id AND baseline.market_data_type IS NOT DISTINCT FROM o.market_data_type "
        f"WHERE c.expiry_id = ? ORDER BY c.strike, c.right"
    )
    params = [
        next(iter(baseline_runs), None),
        *baseline_runs,
        expiry_id,
        run_id,
        *(comparisons[n] for n in names),
        expiry_id,
    ]
    return [dict(r) for r in db.execute(sql, params)]


def _strict_sum(expression):
    """Sum over the contracts at a strike, NULL unless every observed contract has a value."""
    return f"(CASE WHEN COUNT({expression}) = COUNT(*) THEN SUM({expression}) END)"


def _side(expression, right):
    # At most one contract per (expiry, strike, right), so MAX selects it.
    return f"MAX(CASE WHEN c.right = '{right}' THEN {expression} END)"


def strike_rows(db, pairs, move=DEFAULT_GEX_MOVE, *, as_of=None):
    """Strike-level aggregates for each (expiry_id, run_id[, strike_lo, strike_hi]) pair.

    Call/put columns are the single contract's value; combined columns are strict sums over the
    contracts observed at the strike (NULL if any of them lacks the value).
    """
    if not pairs:
        return []
    pairs = [tuple(p) + (None,) * (4 - len(p)) for p in pairs]
    m = {
        name: expr
        for name, expr in (
            ("open_interest", "o.open_interest"),
            ("volume", volume_sql("o")),
            ("iv", canonical_iv_sql("o")),
            ("gamma", canonical_greek_sql("gamma", "o", MAGNIFIER)),
            ("delta", canonical_greek_sql("delta", "o")),
            ("gamma_oi", gamma_oi_sql("o", MAGNIFIER)),
            (
                "gross_gamma_exposure",
                gross_gamma_exposure_sql("o", POINT_VALUE, move, MAGNIFIER),
            ),
            (
                "signed_gex_proxy",
                signed_gex_proxy_sql("o", "c", POINT_VALUE, move, MAGNIFIER),
            ),
        )
    }
    columns = []
    for name, expr in m.items():
        columns += [
            f"{_side(expr, 'C')} AS call_{name}",
            f"{_side(expr, 'P')} AS put_{name}",
        ]
        if name not in ("iv", "gamma", "delta"):
            columns.append(f"{_strict_sum(expr)} AS {name}")
    for side, right in (("call", "C"), ("put", "P")):
        columns += [
            f"{_side('c.id', right)} AS {side}_contract_id",
            f"{_side('o.market_data_type', right)} AS {side}_feed",
            f"{_side(iv_source_sql('o'), right)} AS {side}_iv_source",
        ]
    capture_filter = (
        "AND TRY_CAST(o.captured_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ) "
        if as_of is not None
        else ""
    )
    sql = (
        f"WITH pairs(expiry_id, run_id, lo, hi) AS (VALUES {','.join(['(?,?,?,?)'] * len(pairs))}) "
        f"SELECT pairs.expiry_id, pairs.run_id, c.strike, COUNT(*) AS contracts, "
        f"AVG(o.underlying_price) AS future_price, {', '.join(columns)} "
        f"FROM pairs JOIN option_contracts c ON c.expiry_id = pairs.expiry_id "
        f"JOIN option_expiries e ON e.id = c.expiry_id "
        f"JOIN option_observations o ON o.run_id = pairs.run_id AND o.option_contract_id = c.id "
        f"WHERE (pairs.lo IS NULL OR c.strike >= pairs.lo) AND (pairs.hi IS NULL OR c.strike <= pairs.hi) "
        f"{capture_filter}GROUP BY pairs.expiry_id, pairs.run_id, c.strike ORDER BY pairs.expiry_id, pairs.run_id, c.strike"
    )
    params = [v for p in pairs for v in p]
    if as_of is not None:
        params.append(as_of)
    return [dict(r) for r in db.execute(sql, params)]


def expiry_totals(db, pairs, move=DEFAULT_GEX_MOVE, *, as_of=None):
    """Totals per (expiry_id, run_id): sums over contracts that have the value, with coverage counts."""
    if not pairs:
        return []
    columns = []
    for name, expr in (
        ("open_interest", "o.open_interest"),
        ("volume", volume_sql("o")),
        ("gamma_oi", gamma_oi_sql("o", MAGNIFIER)),
        (
            "gross_gamma_exposure",
            gross_gamma_exposure_sql("o", POINT_VALUE, move, MAGNIFIER),
        ),
        (
            "signed_gex_proxy",
            signed_gex_proxy_sql("o", "c", POINT_VALUE, move, MAGNIFIER),
        ),
    ):
        for side, right in (("call", "C"), ("put", "P")):
            value = f"CASE WHEN c.right = '{right}' THEN {expr} END"
            columns += [
                f"SUM({value}) AS {side}_{name}",
                f"COUNT({value}) AS {side}_{name}_count",
            ]
        columns += [f"SUM({expr}) AS {name}", f"COUNT({expr}) AS {name}_count"]
    volume = volume_sql("o")
    for side, right in (("call", "C"), ("put", "P")):
        paired = f"c.right = '{right}' AND o.open_interest IS NOT NULL AND ({volume}) IS NOT NULL"
        columns += [
            f"SUM({volume}) FILTER (WHERE {paired}) AS {side}_paired_volume",
            f"SUM(o.open_interest) FILTER (WHERE {paired}) AS {side}_paired_oi",
            f"COUNT(*) FILTER (WHERE {paired}) AS {side}_paired_count",
        ]
    if as_of is not None:
        columns.append(
            f"COALESCE(AVG(o.underlying_price) FILTER (WHERE {has_data_sql()}), "
            "AVG(o.underlying_price)) AS future_price"
        )
    capture_filter = (
        "WHERE TRY_CAST(o.captured_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ) "
        if as_of is not None
        else ""
    )
    sql = (
        f"WITH pairs(expiry_id, run_id) AS (VALUES {','.join(['(?,?)'] * len(pairs))}) "
        f"SELECT pairs.expiry_id, pairs.run_id, COUNT(*) AS contracts, SUM(c.right = 'C') AS calls, "
        f"SUM(c.right = 'P') AS puts, {', '.join(columns)} "
        f"FROM pairs JOIN option_contracts c ON c.expiry_id = pairs.expiry_id "
        f"JOIN option_expiries e ON e.id = c.expiry_id "
        f"JOIN option_observations o ON o.run_id = pairs.run_id AND o.option_contract_id = c.id "
        f"{capture_filter}GROUP BY pairs.expiry_id, pairs.run_id"
    )
    params = [v for p in pairs for v in p]
    if as_of is not None:
        params.append(as_of)
    return [dict(r) for r in db.execute(sql, params)]


def contract_history(
    db, expiry_id, strike, right, *, start=None, end=None, move=DEFAULT_GEX_MOVE
):
    """Completed snapshots of one contract, oldest first."""
    where, params = (
        ["c.expiry_id = ?", "c.strike = ?", "c.right = ?"],
        [expiry_id, float(strike), right],
    )
    for clause, value in (("s.trading_date >= ?", start), ("s.trading_date <= ?", end)):
        if value is not None:
            where.append(clause)
            params.append(str(value))
    sql = (
        f"SELECT o.run_id, s.trading_date, o.captured_at, o.underlying_price AS future_price, o.status, "
        f"o.bid, o.ask, o.last, o.midpoint, {', '.join(_measures('o', move))} "
        f"FROM option_contracts c JOIN option_expiries e ON e.id = c.expiry_id "
        f"JOIN option_observations o ON o.option_contract_id = c.id "
        f"JOIN option_expiry_snapshots s ON s.expiry_id = c.expiry_id AND s.run_id = o.run_id AND s.usable = 1 "
        f"WHERE {' AND '.join(where)} ORDER BY o.captured_at, o.run_id"
    )
    return [dict(r) for r in db.execute(sql, params)]


# Catalog -------------------------------------------------------------------------------------
def futures_catalog(db, symbol):
    """Futures of a symbol, nearest first, with option-expiry coverage. Coverage subqueries seek
    option_expiries by its (underlying_con_id, ...) key and the catalog by (expiry_id, usable, ...)."""
    sql = (
        "SELECT f.con_id, f.symbol, f.local_symbol, f.contract_month, f.last_trade_date, f.multiplier, "
        "f.trading_class, f.first_seen_at, f.last_seen_at, "
        "(SELECT COUNT(*) FROM option_expiries e WHERE e.underlying_con_id = f.con_id) AS expiries, "
        "(SELECT COUNT(*) FROM option_expiries e WHERE e.underlying_con_id = f.con_id AND EXISTS "
        "(SELECT 1 FROM option_expiry_snapshots s WHERE s.expiry_id = e.id AND s.usable = 1)) AS expiries_with_data, "
        "(SELECT MAX(s.captured_at) FROM option_expiries e JOIN option_expiry_snapshots s "
        "ON s.expiry_id = e.id AND s.usable = 1 WHERE e.underlying_con_id = f.con_id) AS latest_captured_at "
        "FROM futures_contracts f WHERE f.symbol = ? ORDER BY f.last_trade_date, f.con_id"
    )
    return [dict(r) for r in db.execute(sql, (symbol,))]


def latest_selected_futures(db, symbol):
    """conIds selected by the latest finished collection run of a symbol."""
    row = db.execute(
        f"SELECT selected_futures FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND symbol = ? AND status IN ('ok', 'partial') "
        "ORDER BY started_at DESC, id DESC LIMIT 1",
        (symbol,),
    ).fetchone()
    try:
        return {int(f["con_id"]) for f in json.loads(row[0] or "[]")} if row else set()
    except (TypeError, ValueError, KeyError):
        return set()


def run_selected_futures(db, run_id):
    """conIds the collection run ``run_id`` selected; None when the run recorded no selection."""
    row = db.execute(
        f"SELECT selected_futures FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND id = ?",
        (run_id,),
    ).fetchone()
    try:
        selected = (
            {int(f["con_id"]) for f in json.loads(row[0])} if row and row[0] else None
        )
    except (TypeError, ValueError, KeyError):
        selected = None
    return selected or None


def expiries_catalog(db, future_con_id):
    sql = (
        "SELECT e.id AS expiry_id, e.trading_class, e.expiry, e.exchange, "
        "COALESCE(e.multiplier, f.multiplier) AS multiplier, e.declared_strike_count, "
        "(SELECT COUNT(*) FROM option_contracts c WHERE c.expiry_id = e.id) AS contracts, "
        "(SELECT COUNT(*) FROM option_expiry_snapshots s WHERE s.expiry_id = e.id AND s.usable = 1) AS snapshots "
        "FROM option_expiries e JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
        "WHERE e.underlying_con_id = ? ORDER BY e.expiry, e.trading_class"
    )
    return [dict(r) for r in db.execute(sql, (future_con_id,))]


def contract(db, expiry_id, strike, right):
    row = db.execute(
        'SELECT id AS contract_id, con_id, local_symbol, trading_class, strike, "right" FROM option_contracts '
        'WHERE expiry_id = ? AND strike = ? AND "right" = ?',
        (expiry_id, float(strike), right),
    ).fetchone()
    return dict(row) if row else None

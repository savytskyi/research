"""Database side of gamma analytics (options.duckdb): snapshot rows, run resolution and the summary cache.

Snapshot = one collection run. Its rows come from the catalog (usable expiries of the run) and are
read through option_contracts_by_expiry and the (run_id, option_contract_id) unique index.

Caching: a full CL run is ~9k observations; one profile is one query plus Python aggregation
(tens of ms). Strike profiles stay dynamic. Summaries per expiry / future / total are written
lazily to gamma_summaries, one analytics_runs row (module 'gamma') per snapshot run
and method/config, so history over hundreds of snapshots reads a few indexed rows per run. A
cached run is recomputed when the snapshot catalog re-catalogued the run after the calculation.

Cache writes are derived data (session.derived: the ``derived`` commit channel). The missing runs are computed
first on the read connection, then stored in one short write transaction per batch, so no write lock is held
while Python aggregates.
"""

import json
from datetime import date, datetime, timedelta

from ..expiration import row_last_trade
from ..store import CAPTURE_TERMS_SQL, dump, now_iso
from . import gamma as g
from . import gamma_profile as gp
from .formulas import (
    canonical_greek_source_sql,
    canonical_greek_sql,
    canonical_iv_sql,
    iv_source_sql,
    price_magnifier_sql,
    volume_sql,
)
from .session import derived
from .snapshots import PRESETS, after_current, minus_months, utc_timestamp

MODULE = "gamma"
SCOPES = ("full", "any")
# Collector chain-policy keys that narrow a run (config.spec); all NULL = full chain.
NARROWING_KEYS = (
    "option_trading_classes",
    "max_expiries_per_future",
    "max_days_to_expiry",
    "strike_range_pct",
)
SUMMARY_COLUMNS = (
    "contracts",
    "with_gamma",
    "with_oi",
    "gross_gamma_exposure_count",
    "future_price",
    "open_interest",
    "gamma_oi",
    "abs_gamma_oi",
    "delta_change_1usd_bbl",
    "delta_notional_change_1usd",
    "gamma_notional_1pct",
    "gamma_curvature_pnl_1pct",
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "call_gamma_share",
    "put_gamma_share",
    "call_put_gamma_ratio",
    "delta_oi",
    "call_delta_oi",
    "put_delta_oi",
    "delta_notional",
    "call_delta_notional",
    "put_delta_notional",
    "share_within_2pct",
    "share_within_5pct",
    "share_beyond_10pct",
    "gamma_weighted_absolute_distance_pct",
    "gamma_weighted_distance_pct",
    "top_strikes_share",
    "largest_gross_gamma_strike",
    "largest_call_gamma_strike",
    "largest_put_gamma_strike",
)
DETAIL_FIELDS = (
    "scenarios",
    "top_strikes",
    "call_gamma_wall",
    "put_gamma_wall",
    "gross_gamma_wall",
    "dominant_gamma_cluster",
    "clusters",
    "gamma_weighted_strike",
    "gamma_weighted_moneyness",
    "total_call_gross_gamma",
    "total_put_gross_gamma",
)
KEY_COLUMNS = (
    "analytics_run_id",
    "snapshot_run_id",
    "symbol",
    "level",
    "future_con_id",
    "future_local_symbol",
    "contract_rank",
    "expiry_id",
    "option_expiry",
    "trading_class",
    "trading_date",
    "captured_at",
)
CLUSTER_COLUMNS = (
    "dominant_cluster_low",
    "dominant_cluster_high",
    "dominant_cluster_center",
    "dominant_cluster_share",
)


# Runs ----------------------------------------------------------------------------------------
def run_scope(run):
    """Whether a run is a full chain: no narrowing chain policy and every qualified contract
    requested (CLI --limit / --expiry debugging runs request fewer)."""
    try:
        spec = json.loads(run.get("config") or "{}").get("spec", {})
    except (TypeError, ValueError):
        spec = {}
    filters = {k: spec.get(k) for k in NARROWING_KEYS if spec.get(k) is not None}
    requested, qualified = (
        run.get("contracts_requested"),
        run.get("contracts_qualified"),
    )
    partial_request = (
        requested is not None and qualified is not None and requested < qualified
    )
    return dict(
        full_chain=not filters and not partial_request,
        filters=filters,
        contracts_requested=requested,
        contracts_qualified=qualified,
    )


def snapshot_runs(
    db,
    symbol,
    *,
    as_of=None,
    start=None,
    end=None,
    run_ids=None,
    futures=None,
    expiry_ids=None,
):
    """Runs with at least one usable expiry, newest first, with snapshot time and scope.

    ``futures`` / ``expiry_ids`` keep only runs holding a usable snapshot of them (the run's
    other expiries still count in ``expiries`` and its scope). ``as_of`` / ``start`` / ``end`` judge
    the whole run (its last capture / trading date), never a part of it: a run still being captured
    at ``as_of`` is excluded, so a replay never reads expiries captured after ``as_of``."""
    where, having, params, having_params = (
        ["s.symbol = ?", "s.usable = 1"],
        [],
        [symbol],
        [],
    )
    for column, values in (("underlying_con_id", futures), ("expiry_id", expiry_ids)):
        if values is not None:
            where.append(
                f"s.run_id IN (SELECT run_id FROM option_expiry_snapshots WHERE usable = 1 AND "
                f"{column} IN ({','.join('?' * len(values)) or 'NULL'}))"
            )
            params += list(values)
    for clause, value in (
        ("MAX(s.captured_at) <= ?", as_of),
        ("MAX(r.finished_at) <= ?", as_of),
        ("MAX(s.trading_date) >= ?", start),
        ("MAX(s.trading_date) <= ?", end),
    ):
        if value is not None:
            having.append(clause)
            having_params.append(str(value))
    if run_ids is not None:
        where.append(f"s.run_id IN ({','.join('?' * len(run_ids)) or 'NULL'})")
        params += list(run_ids)
    sql = (
        f"SELECT s.run_id, MAX(s.trading_date) AS trading_date, MAX(s.captured_at) AS captured_at, "
        f"MIN(s.first_captured_at) AS first_captured_at, COUNT(*) AS expiries, r.status AS run_status, r.config, "
        f"r.contracts_requested, r.contracts_qualified, k.catalogued_at "
        f"FROM option_expiry_snapshots s JOIN option_snapshot_runs r ON r.id = s.run_id "
        f"LEFT JOIN option_catalog_runs k ON k.run_id = s.run_id WHERE {' AND '.join(where)} "
        f"GROUP BY s.run_id, r.status, r.config, r.contracts_requested, r.contracts_qualified, k.catalogued_at "
        f"{'HAVING ' + ' AND '.join(having) if having else ''} "
        f"ORDER BY MAX(s.captured_at) DESC, s.run_id DESC"
    )
    out = []
    for row in db.execute(sql, params + having_params):
        run = dict(row)
        run["scope"] = run_scope(run)
        del run["config"]
        out.append(run)
    return out


def in_scope(run, scope):
    return scope == "any" or run["scope"]["full_chain"]


# Rows ----------------------------------------------------------------------------------------
def snapshot_rows(
    db,
    run_id,
    symbol,
    *,
    futures=None,
    expiry_ids=None,
    trading_classes=None,
    lineage=False,
    frozen_terms=False,
):
    """Raw per-option rows of one run (usable expiries only), with the canonical gamma/delta."""
    sql, params = snapshot_rows_sql(
        run_id,
        symbol,
        futures=futures,
        expiry_ids=expiry_ids,
        trading_classes=trading_classes,
        lineage=lineage,
        frozen_terms=frozen_terms,
    )
    return [dict(r) for r in db.execute(sql, params)]


def snapshot_rows_sql(
    run_id,
    symbol,
    *,
    futures=None,
    expiry_ids=None,
    trading_classes=None,
    lineage=False,
    frozen_terms=False,
):
    where, params = ["s.run_id = ?", "s.usable = 1", "s.symbol = ?"], [run_id, symbol]
    for column, values in (
        ("s.underlying_con_id", futures),
        ("s.expiry_id", expiry_ids),
        ("e.trading_class", trading_classes),
    ):
        if values is not None:
            where.append(f"{column} IN ({','.join('?' * len(values)) or 'NULL'})")
            params += list(values)
    quote_fields = (
        ", o.last_tick_at, o.bid, o.ask, o.underlying_price_source, "
        "o.underlying_con_id AS observed_future, q.future_con_id AS quoted_future, "
        "q.captured_at AS underlying_captured_at, q.market_data_type AS underlying_feed"
        if lineage
        else ""
    )
    quote_join = (
        "LEFT JOIN option_underlying_quotes q ON q.id = o.underlying_quote_id AND q.run_id = s.run_id "
        if lineage
        else ""
    )
    if frozen_terms:
        # Only immutable option identity columns and terms witnessed by this capture.
        terms = "t.details"
        multiplier = (
            f"CASE WHEN json_extract_string({terms}, '$.option_exchange') = r.exchange "
            f"AND json_extract_string({terms}, '$.currency') = 'USD' THEN COALESCE("
            f"TRY_CAST(json_extract_string({terms}, '$.option_multiplier') AS DOUBLE), "
            f"CASE WHEN json_extract_string({terms}, '$.expiry_exchange') = r.exchange "
            f"AND TRY_CAST(json_extract_string({terms}, '$.expiry_available_at') AS TIMESTAMPTZ) <= TRY_CAST(o.captured_at AS TIMESTAMPTZ) "
            f"THEN TRY_CAST(json_extract_string({terms}, '$.expiry_multiplier') AS DOUBLE) END) END"
        )
        magnifier = price_magnifier_sql("t")
        future_fields = (
            "NULL AS future, NULL AS future_expiry, NULL AS future_multiplier"
        )
        metadata_join = (
            f"JOIN option_snapshot_runs r ON r.id = s.run_id {CAPTURE_TERMS_SQL}"
        )
    else:
        multiplier = "COALESCE(c.multiplier, e.multiplier, f.multiplier)"
        magnifier = price_magnifier_sql("c")
        future_fields = (
            "f.local_symbol AS future, f.last_trade_date AS future_expiry, "
            "f.multiplier AS future_multiplier"
        )
        metadata_join = "JOIN futures_contracts f ON f.con_id = c.underlying_con_id "
    sql = (
        f"SELECT s.run_id, s.symbol, c.underlying_con_id AS future_con_id, {future_fields}, "
        f"c.expiry_id, c.expiry AS option_expiry, c.trading_class, "
        f"c.con_id AS option_con_id, c.strike, c.right, c.underlying_con_id, "
        f"o.market_data_type, o.status AS observation_status, "
        f"{multiplier} AS multiplier, o.captured_at, {magnifier} AS price_magnifier, "
        f"o.underlying_price AS future_price, {canonical_greek_sql('gamma', 'o', magnifier)} AS gamma, "
        f"{canonical_greek_source_sql('gamma', 'o')} AS gamma_source, "
        f"{canonical_greek_sql('delta', 'o')} AS delta, {canonical_greek_source_sql('delta', 'o')} AS delta_source, "
        f"{canonical_iv_sql('o')} AS iv, {iv_source_sql('o')} AS iv_source, o.open_interest, "
        f"{volume_sql('o')} AS volume{quote_fields} "
        f"FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
        f"JOIN option_contracts c ON c.expiry_id = s.expiry_id "
        f"JOIN option_observations o ON o.run_id = s.run_id AND o.option_contract_id = c.id "
        f"{metadata_join}{quote_join}WHERE {' AND '.join(where)} "
        f"ORDER BY c.underlying_con_id, c.expiry_id, c.strike, c.right"
    )
    return sql, params


def missing_expiries(db, run, futures):
    """Option expiries of ``futures`` (conIds) the run should hold but does not: catalogued by the end of the
    run, expiring on or after its trading date (the collector requests every such expiry of a full chain),
    and without a usable snapshot in the run (failed, never captured). Totals over 'all expiries' of the
    run silently exclude them, so callers report them."""
    if not futures:
        return []
    sql = (
        f"SELECT e.underlying_con_id AS future_con_id, f.local_symbol AS future, e.id AS expiry_id, "
        f"e.expiry AS option_expiry, e.trading_class, f.symbol, "
        f"(SELECT COUNT(*) FROM option_contracts c WHERE c.expiry_id = e.id) AS contracts "
        f"FROM option_expiries e JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
        f"WHERE e.underlying_con_id IN ({','.join('?' * len(futures))}) AND e.expiry >= ? AND e.first_seen_at <= ? "
        f"AND NOT EXISTS (SELECT 1 FROM option_expiry_snapshots s WHERE s.run_id = ? AND s.expiry_id = e.id "
        f"AND s.usable = 1) ORDER BY f.last_trade_date, e.expiry, e.trading_class"
    )
    params = [
        *futures,
        str(run["trading_date"]).replace("-", ""),
        run["captured_at"],
        run["run_id"],
    ]
    end = utc_timestamp(run["captured_at"])
    return [
        dict(r)
        for r in db.execute(sql, params)
        if (cutoff := row_last_trade(dict(r), None)) is not None
        and utc_timestamp(cutoff) > end
    ]


def known_futures(db, symbol):
    return [
        dict(r)
        for r in db.execute(
            "SELECT con_id, local_symbol, last_trade_date FROM futures_contracts "
            "WHERE symbol = ?",
            (symbol,),
        )
    ]


# Cache ---------------------------------------------------------------------------------------
def cache_config(settings):
    return dict(
        move=settings.move,
        top_n=settings.top_n,
        cluster_width_pct=settings.cluster_width_pct,
        max_clusters=settings.max_clusters,
        scenarios=sorted(g.SCENARIOS),
    )


def cached_runs(db, run_ids, settings, module=MODULE, method_version=None, config=None):
    """{snapshot run id: analytics run id} of valid cached calculations."""
    if not run_ids:
        return {}
    method_version = method_version or g.METHOD_VERSION
    config = cache_config(settings) if config is None else config
    sql = (
        f"SELECT a.snapshot_run_id, MAX(a.id) FROM analytics_runs a "
        f"LEFT JOIN option_catalog_runs k ON k.run_id = a.snapshot_run_id "
        f"WHERE a.module = ? AND a.status = 'ok' AND a.method_version = ? AND a.config = ? "
        f"AND a.calculated_at >= COALESCE(k.catalogued_at, '') "
        f"AND a.snapshot_run_id IN ({','.join('?' * len(run_ids))}) GROUP BY a.snapshot_run_id"
    )
    return dict(
        db.execute(sql, (module, method_version, dump(config), *run_ids)).fetchall()
    )


def _summary_row(summary, **keys):
    row = dict(keys, **{c: summary.get(c) for c in SUMMARY_COLUMNS})
    cluster = summary.get("dominant_gamma_cluster") or {}
    row.update(
        dominant_cluster_low=cluster.get("low"),
        dominant_cluster_high=cluster.get("high"),
        dominant_cluster_center=cluster.get("center"),
        dominant_cluster_share=cluster.get("share"),
        detail=dump({k: summary.get(k) for k in DETAIL_FIELDS if k in summary}),
    )
    return row


BATCH = 25  # runs computed before one cache write transaction


def _insert_run(con, module, symbol, run, method_version, config, summary):
    return con.execute(
        "INSERT INTO analytics_runs(module, symbol, snapshot_run_id, calculated_at, as_of, trading_date, status, "
        "method_version, config, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (
            module,
            symbol,
            run["run_id"],
            now_iso(),
            run["captured_at"],
            run["trading_date"],
            "ok",
            method_version,
            dump(config),
            dump(summary),
        ),
    ).fetchone()[0]


def _compute(db, symbol, run, settings):
    """(analytics run summary, summary rows without analytics_run_id) of one snapshot run."""
    rows = snapshot_rows(db, run["run_id"], symbol)
    profile = g.build_profile(
        rows, known_futures(db, symbol), run["trading_date"], settings=settings
    )
    base = dict(
        snapshot_run_id=run["run_id"], symbol=symbol, trading_date=run["trading_date"]
    )
    out = [
        _summary_row(
            profile["total"],
            **base,
            level="total",
            future_con_id=None,
            future_local_symbol=None,
            contract_rank=None,
            expiry_id=None,
            option_expiry=None,
            trading_class=None,
            captured_at=run["captured_at"],
        )
    ]
    for fut in profile["futures"]:
        keys = dict(
            base,
            future_con_id=fut["future_con_id"],
            future_local_symbol=fut["future"],
            contract_rank=fut["contract_rank_at_snapshot"],
        )
        out.append(
            _summary_row(
                fut["all_expiries"],
                **keys,
                level="future",
                expiry_id=None,
                option_expiry=None,
                trading_class=None,
                captured_at=max(e["captured_at"] for e in fut["expiries"]),
            )
        )
        out += [
            _summary_row(
                e,
                **keys,
                level="expiry",
                expiry_id=e["expiry_id"],
                option_expiry=e["option_expiry"],
                trading_class=e["trading_class"],
                captured_at=e["captured_at"],
            )
            for e in fut["expiries"]
        ]
    return dict(
        futures=len(profile["futures"]), rows=len(rows), scope=run["scope"]
    ), out


def _store(con, symbol, run, settings, summary, out):
    analytics_id = _insert_run(
        con, MODULE, symbol, run, g.METHOD_VERSION, cache_config(settings), summary
    )
    columns = KEY_COLUMNS + SUMMARY_COLUMNS + CLUSTER_COLUMNS + ("detail",)
    con.executemany(
        f"INSERT INTO gamma_summaries({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
        [
            tuple(dict(r, analytics_run_id=analytics_id)[c] for c in columns)
            for r in out
        ],
    )
    return analytics_id


def materialize(db, symbol, run, settings):
    """Compute and store the summaries of one snapshot run (all futures, all usable expiries)."""
    summary, out = _compute(db, symbol, run, settings)
    with derived(db) as con:
        return _store(con, symbol, run, settings, summary, out)


def ensure_cached(db, symbol, runs, settings):
    """{snapshot run id: analytics run id}, computing the missing ones (stored in batches of BATCH runs)."""
    cached = cached_runs(db, [r["run_id"] for r in runs], settings)
    missing = [r for r in runs if r["run_id"] not in cached]
    for i in range(0, len(missing), BATCH):
        computed = [
            (run, *_compute(db, symbol, run, settings))
            for run in missing[i : i + BATCH]
        ]
        with derived(db) as con:
            for run, summary, out in computed:
                cached[run["run_id"]] = _store(con, symbol, run, settings, summary, out)
    return cached


def summaries(
    db,
    analytics_ids,
    level,
    *,
    future_con_id=None,
    rank=None,
    expiry_id=None,
    trading_class=None,
    option_expiry=None,
):
    where, params = (
        [
            f"analytics_run_id IN ({','.join('?' * len(analytics_ids)) or 'NULL'})",
            "level = ?",
        ],
        [*analytics_ids, level],
    )
    for clause, value in (
        ("future_con_id = ?", future_con_id),
        ("contract_rank = ?", rank),
        ("expiry_id = ?", expiry_id),
        ("trading_class = ?", trading_class),
        ("option_expiry = ?", option_expiry),
    ):
        if value is not None:
            where.append(clause)
            params.append(value)
    rows = []
    for r in db.execute(
        f"SELECT * FROM gamma_summaries WHERE {' AND '.join(where)} "
        f"ORDER BY captured_at, snapshot_run_id, contract_rank, option_expiry",
        params,
    ):
        row = dict(r)
        row.update(json.loads(row.pop("detail") or "{}"))
        rows.append(row)
    return rows


# Run-level snapshot resolution ---------------------------------------------------------------
def run_info(run):
    return {
        k: run[k]
        for k in (
            "run_id",
            "trading_date",
            "captured_at",
            "first_captured_at",
            "expiries",
            "run_status",
            "scope",
        )
    }


def _resolution(preset, run, requested_date=None, requested_at=None, reason=None):
    return dict(
        preset=preset,
        status="ok" if run else "no_data",
        requested_date=requested_date,
        requested_at=requested_at,
        snapshot=run_info(run) if run else None,
        reason=None
        if run
        else reason or "no completed snapshot at or before the requested date",
    )


def resolve_run(
    db,
    symbol,
    preset="current",
    *,
    scope="full",
    as_of=None,
    current=None,
    futures=None,
    expiry_ids=None,
):
    """Snapshot RUN answering a preset for gamma (whole-run analytics), with the rules of
    snapshots.resolve: current = latest run at/before ``as_of``; prior = the run before current; previous = latest run of an
    earlier trading date; 1w / 1m = latest run with trading date at/before current - 7 days /
    - 1 calendar month; 'YYYY-MM-DD' = latest run with trading date at/before it; an ISO time =
    latest run captured at/before it. Only in-scope runs that hold a usable snapshot of the
    selected ``futures`` / ``expiry_ids`` qualify. Nothing qualifying -> status 'no_data'.
    ``current`` (a run dict) skips re-resolving the current run."""
    runs = [
        r
        for r in snapshot_runs(db, symbol, futures=futures, expiry_ids=expiry_ids)
        if in_scope(r, scope)
    ]
    at = utc_timestamp(as_of) if as_of is not None else None
    if current is None:
        current = next((r for r in runs if at is None or r["captured_at"] <= at), None)
    if preset == "current":
        return _resolution(
            "current",
            current,
            requested_at=at or "latest",
            reason="no completed snapshot",
        )
    if preset in PRESETS:
        if current is None:
            return _resolution(preset, None, reason="no current snapshot")
        if preset == "prior":
            earlier = (
                r
                for r in runs
                if (r["captured_at"], r["run_id"])
                < (current["captured_at"], current["run_id"])
            )
            return _resolution(
                "prior",
                next(earlier, None),
                requested_at=current["captured_at"],
                reason="no completed snapshot before the current one",
            )
        if preset == "previous":
            day = current["trading_date"]
            return _resolution(
                "previous",
                next((r for r in runs if r["trading_date"] < day), None),
                requested_date=day,
                reason="no completed snapshot on a trading date before the current one",
            )
        day = date.fromisoformat(current["trading_date"])
        target = (
            day - timedelta(days=7) if preset == "1w" else minus_months(day, 1)
        ).isoformat()
        return _resolution(
            preset, _latest_on_or_before(runs, target), requested_date=target
        )
    if (isinstance(preset, date) and not isinstance(preset, datetime)) or (
        isinstance(preset, str) and len(preset) == 10
    ):
        target = (
            preset.isoformat()
            if isinstance(preset, date)
            else date.fromisoformat(preset).isoformat()
        )
        result = _resolution(
            target, _latest_on_or_before(runs, target), requested_date=target
        )
    else:
        moment = utc_timestamp(preset)
        result = _resolution(
            moment,
            next((r for r in runs if r["captured_at"] <= moment), None),
            requested_at=moment,
        )
    if result["snapshot"] and (
        current is None or after_current(result["snapshot"], current)
    ):
        result.update(
            status="no_data",
            snapshot=None,
            reason="The requested comparison resolves to a capture after the current snapshot."
            if current
            else "no current snapshot",
        )
    return result


def _latest_on_or_before(runs, day):
    """runs are newest first; latest trading date <= day, then latest capture of that date."""
    eligible = [r for r in runs if r["trading_date"] <= day]
    return (
        max(eligible, key=lambda r: (r["trading_date"], r["captured_at"], r["run_id"]))
        if eligible
        else None
    )


# Futures open interest -----------------------------------------------------------------------
def futures_open_interest(db, run_ids):
    """{(run id, future conId): futures OI}: the latest non-NULL OI quote of the run (tick 588)."""
    if not run_ids:
        return {}
    sql = (
        f"SELECT q.run_id, q.future_con_id, q.open_interest FROM option_underlying_quotes q "
        f"WHERE q.run_id IN ({','.join('?' * len(run_ids))}) AND q.open_interest IS NOT NULL "
        f"ORDER BY q.captured_at, q.id"
    )
    return {
        (r[0], r[1]): r[2] for r in db.execute(sql, list(run_ids))
    }  # later rows overwrite earlier ones


def multipliers(db, symbol):
    return {
        r[0]: r[1]
        for r in db.execute(
            "SELECT con_id, multiplier FROM futures_contracts WHERE symbol = ?",
            (symbol,),
        )
    }


def point_values(db, symbol):
    """{future conId: USD per quoted price unit} (multiplier / priceMagnifier, formulas.py)."""
    return {
        r[0]: r[1]
        for r in db.execute(
            f"SELECT con_id, multiplier / {price_magnifier_sql('f')} FROM futures_contracts f WHERE symbol = ?",
            (symbol,),
        )
    }


# Profile cache -------------------------------------------------------------------------------
PROFILE_MODULE = "gamma_profile"
PROFILE_KEYS = (
    "analytics_run_id",
    "snapshot_run_id",
    "symbol",
    "level",
    "future_con_id",
    "future_local_symbol",
    "contract_rank",
    "trading_date",
    "captured_at",
    "reference_price",
    "gross_at_current",
    "signed_at_current",
    "primary_zero",
    "primary_zero_distance",
    "primary_zero_distance_pct",
    "zero_crossings",
    "gross_peak",
    "model_to_observed_gross",
    "used_share_of_observed_gross",
    "rate",
    "rate_source",
    "detail",
)


def _compact(value):
    """6 significant digits for stored curves (the cache stays small; exact values are recomputable)."""
    if isinstance(value, float):
        return float(f"{value:.6g}")
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def _profile_row(profile, **keys):
    primary = profile.get("primary_signed_gex_zero_level") or {}
    peak = (profile.get("gross_gamma_peaks") or {}).get("global_max") or {}
    detail = {
        k: profile.get(k)
        for k in (
            "points",
            "at_current",
            "observed_at_current",
            "signed_gex_zero_levels",
            "primary_signed_gex_zero_level",
            "gross_gamma_peaks",
            "coverage",
            "signed_gex_ratio_at_current",
        )
    }
    return dict(
        keys,
        reference_price=profile.get("reference_price"),
        gross_at_current=profile["at_current"]["gross_gamma_exposure"],
        signed_at_current=profile["at_current"]["signed_gex_proxy"],
        primary_zero=primary.get("x"),
        primary_zero_distance=primary.get(
            "distance", primary.get("x") if keys["level"] == "total" else None
        ),
        primary_zero_distance_pct=primary.get("distance_pct"),
        zero_crossings=len(profile["signed_gex_zero_levels"]),
        gross_peak=peak.get("x"),
        model_to_observed_gross=profile.get("model_to_observed_gross"),
        used_share_of_observed_gross=profile["coverage"][
            "used_share_of_observed_gross"
        ],
        detail=dump(_compact(detail)),
    )


def profile_config(settings):
    return settings.cache_config()


def _profile_rows(symbol, run, result):
    base = dict(
        snapshot_run_id=run["run_id"],
        symbol=symbol,
        trading_date=run["trading_date"],
        captured_at=run["captured_at"],
        rate=result["meta"]["rate"]["rate"],
        rate_source=result["meta"]["rate"]["source"],
    )
    rows = []
    if result["total"] is not None:
        rows.append(
            _profile_row(
                result["total"],
                **base,
                level="total",
                future_con_id=None,
                future_local_symbol=None,
                contract_rank=None,
            )
        )
    for fut in result["futures"]:
        rows.append(
            _profile_row(
                fut,
                **base,
                level="future",
                future_con_id=fut["future_con_id"],
                future_local_symbol=fut["future"],
                contract_rank=fut["contract_rank_at_snapshot"],
            )
        )
    return rows


def _store_profile(con, symbol, run, settings, result):
    analytics_id = _insert_run(
        con,
        PROFILE_MODULE,
        symbol,
        run,
        gp.METHOD_VERSION,
        profile_config(settings),
        dict(
            futures=len(result["futures"]),
            rate=result["meta"]["rate"],
            scope=run["scope"],
        ),
    )
    con.executemany(
        f"INSERT INTO gamma_profiles({','.join(PROFILE_KEYS)}) VALUES ({','.join('?' * len(PROFILE_KEYS))})",
        [
            tuple(dict(r, analytics_run_id=analytics_id)[c] for c in PROFILE_KEYS)
            for r in _profile_rows(symbol, run, result)
        ],
    )
    return analytics_id


def ensure_profiles(db, symbol, runs, settings, rate_for, build):
    """{snapshot run id: analytics run id} of cached profiles, computing the missing ones."""
    cached = cached_runs(
        db,
        [r["run_id"] for r in runs],
        settings,
        module=PROFILE_MODULE,
        method_version=gp.METHOD_VERSION,
        config=profile_config(settings),
    )
    stored = _stored_rates(db, list(cached.values()))
    missing = []
    for run in runs:
        rate = rate_for(run)
        # The rate is not part of the config (it depends on the run date and the provider), so a cached
        # profile is reused only when it was computed with the rate the provider gives now.
        if run["run_id"] not in cached or stored.get(cached[run["run_id"]]) != (
            rate.rate,
            rate.source,
        ):
            missing.append(run)
    for i in range(0, len(missing), BATCH):
        computed = [(run, build(run)) for run in missing[i : i + BATCH]]
        with derived(db) as con:
            for run, result in computed:
                cached[run["run_id"]] = _store_profile(
                    con, symbol, run, settings, result
                )
    return cached


def _stored_rates(db, analytics_ids):
    if not analytics_ids:
        return {}
    sql = (
        f"SELECT analytics_run_id, ANY_VALUE(rate), ANY_VALUE(rate_source) FROM gamma_profiles "
        f"WHERE analytics_run_id IN ({','.join('?' * len(analytics_ids))}) GROUP BY analytics_run_id"
    )
    return {r[0]: (r[1], r[2]) for r in db.execute(sql, analytics_ids)}


def profiles(db, analytics_ids, level, *, future_con_id=None, rank=None):
    where, params = (
        [
            f"analytics_run_id IN ({','.join('?' * len(analytics_ids)) or 'NULL'})",
            "level = ?",
        ],
        [*analytics_ids, level],
    )
    for clause, value in (
        ("future_con_id = ?", future_con_id),
        ("contract_rank = ?", rank),
    ):
        if value is not None:
            where.append(clause)
            params.append(value)
    out = []
    for r in db.execute(
        f"SELECT * FROM gamma_profiles WHERE {' AND '.join(where)} "
        f"ORDER BY captured_at, snapshot_run_id, contract_rank",
        params,
    ):
        row = dict(r)
        row.update(json.loads(row.pop("detail") or "{}"))
        out.append(row)
    return out

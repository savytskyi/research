"""Which DuckDB database holds each table of the former data/options/options.sqlite3 (docs/storage.md).

Readers port against these names: table and column names are unchanged, only the database differs.

    from options.storage_map import database_of
    with storage.for_root(root).read(database_of('futures_daily_bars')) as con: ...

``futures_contracts`` exists in BOTH databases: options.duckdb keeps the underlying identities of the option captures,
ibkr.duckdb the instrument metadata of the futures jobs. Identities are keyed by IBKR conId and upserted idempotently
(OptionsStore.upsert_futures writes both), so re-upserting reconciles the copies. Prefer the options copy for joins with
option tables and the ibkr copy for joins with bars/curves; ``database_of('futures_contracts')`` names the options copy.
"""

OPTIONS = "options"
IBKR = "ibkr"

# backend.markets.options.duckdb: capture runs, identities, observations (non-recoverable) and everything derived from them.
OPTIONS_TABLES = (
    # capture (options/schema.sql, migration 013 column)
    "futures_contracts",
    "option_expiries",
    "option_contracts",
    "option_snapshot_runs",
    "option_underlying_quotes",
    "option_observations",
    "option_run_events",
    # analytics (migrations 002-006, 008, 009, 014)
    "analytics_runs",
    "volatility_points",
    "volatility_forwards",
    "option_expiry_snapshots",
    "option_catalog_runs",
    "gamma_summaries",
    "gamma_profiles",
    "volatility_skew",
    "settlement_backfill_runs",
    "settlement_backfill",
    "gamma_trace_futures",
    "gamma_trace_strikes",
    # portfolio (migration 007)
    "portfolio_positions",
    "portfolio_live_quotes",
    # IBKR ingest bookkeeping (migration 010)
    "ibkr_run_sources",
    "ibkr_row_sources",
    "ibkr_ingest_batches",
    "ibkr_ingest_runs",
)

# ibkr.duckdb: ordinary futures market data (migrations 011, 012, 016) and its own futures_contracts copy.
IBKR_TABLES = (
    "futures_contracts",
    "futures_curve_snapshots",
    "futures_curve_points",
    "futures_collector_runs",
    "futures_history_runs",
    "futures_history_requests",
    "futures_daily_bars",
    "futures_daily_bar_editions",
    "futures_intraday_runs",
    "futures_intraday_bars",
)

# Tables present in both databases (kept consistent by idempotent upserts keyed by con_id).
SHARED_TABLES = tuple(t for t in OPTIONS_TABLES if t in IBKR_TABLES)

TABLE_DATABASE = {
    **{t: IBKR for t in IBKR_TABLES},
    **{t: OPTIONS for t in OPTIONS_TABLES},
}


def database_of(table):
    """'options' or 'ibkr' for a table of the former options.sqlite3 (futures_contracts -> 'options')."""
    try:
        return TABLE_DATABASE[table]
    except KeyError:
        raise KeyError(
            f"{table} is not a table of the former options database"
        ) from None


def databases_of(table):
    """Every database holding ``table`` (two for futures_contracts)."""
    return tuple(
        db
        for db, tables in ((OPTIONS, OPTIONS_TABLES), (IBKR, IBKR_TABLES))
        if table in tables
    )

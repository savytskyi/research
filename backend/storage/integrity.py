"""Read-only inventory and targeted integrity checks for managed databases."""

from datetime import datetime, timezone

from .ingest import _q


# NULLs in sparse provider fields are counted separately from broken invariants.
CHECKS = {
    "fundamentals": {
        "catalog_sample_missing_revision": """
            WITH sample AS MATERIALIZED (SELECT * FROM observations LIMIT 10000),
            revisions AS MATERIALIZED (
                SELECT id, series_id, period, is_deleted FROM observation_revisions
                WHERE id IN (SELECT revision_id FROM sample)
            )
            SELECT count(*) FROM sample o LEFT JOIN revisions r ON r.id = o.revision_id
            WHERE r.id IS NULL OR r.series_id <> o.series_id OR r.period <> o.period
            OR r.is_deleted <> 0
        """,
        "invalid_first_release": """
            SELECT count(*) FROM event_metrics m JOIN events e ON e.id=m.event_id
            WHERE m.actual_quality='first_release' AND (
                m.actual IS NULL OR try_cast(m.actual_attached_at AS TIMESTAMPTZ) IS NULL
                OR try_cast(coalesce(e.released_at, e.scheduled_at) AS TIMESTAMPTZ) IS NULL
            )
        """,
        "uncorroborated_eia_first_release": """
            SELECT count(*) FROM event_metrics m JOIN events e ON e.id=m.event_id
            WHERE e.event_type IN ('eia_wpsr', 'eia_wngsr')
              AND m.actual_quality='first_release'
              AND e.released_basis IS DISTINCT FROM 'schedule_confirmed'
        """,
        "invalid_vintage": """
            SELECT count(*) FROM main.historical_vintages
            WHERE try_cast(availability_date AS DATE) IS NULL
            OR try_cast(valid_through_date AS DATE) IS NULL
            OR availability_date > valid_through_date OR NOT isfinite(value)
            OR try_cast(retrieved_at AS TIMESTAMPTZ) IS NULL
        """,
    },
    "equities": {
        "orphan_provider_reference": """
            SELECT count(*) FROM equity_provider_refs r LEFT JOIN equity_instruments i
            ON i.id=r.instrument_id WHERE i.id IS NULL
        """,
    },
    "ibkr": {
        "invalid_daily_ohlc": """
            SELECT count(*) FROM main.futures_daily_bars
            WHERE NOT isfinite("close") OR high < low OR "close" < low OR "close" > high
        """,
        "invalid_intraday_ohlc": """
            SELECT count(*) FROM main.futures_intraday_bars
            WHERE NOT isfinite("close") OR high < low OR "close" < low OR "close" > high
        """,
    },
    "options": {
        "orphan_option_observation": """
            SELECT count(*) FROM main.option_observations o
            LEFT JOIN main.option_contracts c ON c.id=o.option_contract_id
            LEFT JOIN main.option_snapshot_runs r ON r.id=o.run_id
            WHERE c.id IS NULL OR r.id IS NULL
        """,
        "incomplete_successful_option_capture": """
            SELECT count(*) FROM option_observations WHERE status='complete'
            AND (bid IS NULL OR ask IS NULL OR open_interest IS NULL
              OR coalesce(model_iv, bid_iv, ask_iv, last_iv, implied_volatility) IS NULL
              OR coalesce(volume, option_volume) IS NULL)
        """,
        "duplicate_option_capture": """
            SELECT count(*) FROM (
                SELECT run_id, option_contract_id FROM option_observations
                GROUP BY ALL HAVING count(*) > 1
            )
        """,
        "invalid_option_capture_time": """
            SELECT count(*) FROM main.option_observations
            WHERE try_cast(captured_at AS TIMESTAMPTZ) IS NULL
               OR try_cast(trading_date AS DATE) IS NULL
        """,
    },
    "polymarket": {
        "invalid_probability": """
            SELECT count(*) FROM main.pm_price_history WHERE NOT p BETWEEN 0 AND 1
        """,
        "invalid_quote_probability": """
            SELECT count(*) FROM main.pm_quotes
            WHERE NOT bid BETWEEN 0 AND 1 OR NOT ask BETWEEN 0 AND 1 OR NOT mid BETWEEN 0 AND 1
        """,
    },
}

MARKET_BARS = """
    SELECT count(*) FROM crypto_observations
    WHERE feed='bars' AND (
        time_ms <= 0 OR open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL
        OR volume IS NULL OR volume < 0 OR low <= 0
        OR low > least(open, close) OR high < greatest(open, close)
    )
"""
for market in ("binance", "kraken", "hyperliquid"):
    CHECKS[market] = {"invalid_bars": MARKET_BARS}

CHECKS.update(
    {
        "deribit": {
            "unidentified_chain_contract": """
            SELECT count(*) FROM deribit_option_chain c
            LEFT JOIN deribit_option_instruments i ON c.symbol=i.symbol
            WHERE i.symbol IS NULL
        """,
            "invalid_trade_coverage_interval": """
            SELECT count(*) FROM deribit_option_trade_coverage WHERE started >= ended OR records < 0
        """,
        },
        "crypto_research": {
            "unidentified_observation_entity": """
            SELECT count(*) FROM crypto_research_daily d
            LEFT JOIN crypto_research_entities e USING (section, entity) WHERE e.entity IS NULL
        """,
        },
        "physical": {
            "invalid_seaborne_receipt": """
            SELECT count(*) FROM russian_seaborne.raw
            WHERE try_cast(received_at AS TIMESTAMPTZ) IS NULL OR NOT json_valid(payload)
        """,
        },
        "research": {
            "orphan_signal_states": """
            SELECT count(*) FROM trading_signals.signal_states s
            LEFT JOIN trading_signals.evaluations e ON e.id=s.evaluation_id WHERE e.id IS NULL
        """,
        },
    }
)

REGISTRY = """
    SELECT count(*) FROM _datasets d
    LEFT JOIN information_schema.tables t ON t.table_schema='main' AND t.table_name=d.table_name
    LEFT JOIN information_schema.views v ON v.table_schema='main' AND v.table_name=d.view_name
    WHERE t.table_name IS NULL OR v.table_name IS NULL OR NOT json_valid(d.columns) OR d.row_count < 0
"""

PROFILES = {
    "options": {
        "main.option_observations": (
            "captured_at",
            ("bid", "ask", "model_iv", "open_interest"),
        ),
    },
    "ibkr": {
        "main.futures_daily_bars": ("session_date", ("open", "high", "low", "volume")),
        "main.futures_intraday_bars": ("bar_time", ("open", "high", "low", "volume")),
    },
    "polymarket": {
        "main.pm_quotes": ("observed_at", ("bid", "ask", "mid", "spread")),
        "main.pm_price_history": ("t", ("p",)),
    },
}


def _duckdb(con, name):
    catalog = con.execute(
        """SELECT schema_name, table_name, estimated_size
           FROM duckdb_tables() WHERE NOT internal AND NOT temporary
           ORDER BY schema_name, table_name"""
    ).fetchall()
    tables = {f"{schema}.{table}": rows for schema, table, rows in catalog}
    checks, errors, profiles = {}, {}, {}
    for check, sql in {
        "invalid_dataset_registry": REGISTRY,
        **CHECKS.get(name, {}),
    }.items():
        try:
            checks[check] = con.execute(sql).fetchone()[0]
        except Exception as exc:
            errors[check] = type(exc).__name__
    for table, (period, nullable) in PROFILES.get(name, {}).items():
        qualified = ".".join(map(_q, table.split(".")))
        fields = ", ".join(f"count(*) - count({_q(column)})" for column in nullable)
        try:
            rows, first, last, *nulls = con.execute(
                f"SELECT count(*), min({_q(period)}), max({_q(period)}), {fields} FROM {qualified}"
            ).fetchone()
        except Exception as exc:
            errors[table] = type(exc).__name__
        else:
            profiles[table] = dict(
                rows=rows, first=first, last=last, nulls=dict(zip(nullable, nulls))
            )
    return dict(table_estimates=tables, checks=checks, profiles=profiles, errors=errors)


def audit(storage, names=None):
    """Report each configured database independently. Counts flag candidates for review."""
    result = {}
    for name in names or sorted(storage.databases):
        db = storage.database(name)
        try:
            with db.read() as con:
                if db.engine == "sqlite":
                    quick = con.execute("PRAGMA quick_check").fetchall()
                    foreign = con.execute("PRAGMA foreign_key_check").fetchall()
                    result[name] = dict(
                        checks=dict(
                            sqlite_quick_check=int(
                                any(row[0] != "ok" for row in quick)
                            ),
                            sqlite_foreign_keys=len(foreign),
                        ),
                        errors={},
                    )
                else:
                    result[name] = _duckdb(con, name)
        except Exception as exc:
            result[name] = dict(checks={}, errors={"database": type(exc).__name__})
    return dict(
        checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        databases=result,
        incomplete=any(db["errors"] for db in result.values()),
        flagged=sum(sum(db["checks"].values()) for db in result.values()),
    )

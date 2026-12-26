"""Audit the accepted option catalog in an existing DuckDB file, opened read-only."""

import argparse
from contextlib import closing
import json
from pathlib import Path

import duckdb

from backend.markets.instruments import FUTURES
from backend.markets.options.store import (
    EXPIRY_CONTRACT_TERMS_SQL,
    OPTION_UNDERLYING_MATCH,
)

REVIEWED = [
    (symbol, trading_class, spec.multiplier)
    for symbol, spec in FUTURES.items()
    if spec.options
    for trading_class in sorted(spec.options.series)
]
ISSUES_SQL = f"""
    WITH reviewed(symbol, trading_class, multiplier) AS (
        VALUES {", ".join("(?, ?, ?)" for _ in REVIEWED)}
    ), expiry_terms AS (
        SELECT e.id, e.underlying_con_id, e.multiplier, e.exchange, f.symbol, e.trading_class,
               f.multiplier AS future_multiplier, f.con_id AS future_id,
               t.multiplier AS accepted_multiplier, t.has_multiplier, t.exchange AS accepted_exchange
        FROM option_expiries e
        LEFT JOIN futures_contracts f ON f.con_id = e.underlying_con_id
        CROSS JOIN LATERAL ({EXPIRY_CONTRACT_TERMS_SQL}) t
    ), issues AS (
        SELECT 'contract_underlying_or_expiry_mismatch' AS issue, c.con_id AS record_id
        FROM option_contracts c
        LEFT JOIN option_expiries e ON e.id = c.expiry_id
        LEFT JOIN futures_contracts f ON f.con_id = e.underlying_con_id
        WHERE ({OPTION_UNDERLYING_MATCH}) IS DISTINCT FROM true
        UNION ALL
        SELECT 'invalid_contract_multiplier', con_id FROM option_contracts
        WHERE multiplier IS NOT NULL AND (NOT isfinite(multiplier) OR multiplier <= 0)
        UNION ALL
        SELECT 'option_multiplier_conflicts_with_reviewed_spec', c.con_id
        FROM option_contracts c JOIN reviewed r USING (symbol, trading_class)
        WHERE c.multiplier IS NOT NULL AND c.multiplier <> r.multiplier
        UNION ALL
        SELECT 'expiry_multiplier_conflicts_with_reviewed_spec', e.id
        FROM expiry_terms e JOIN reviewed r USING (symbol, trading_class)
        WHERE (e.multiplier IS NOT NULL AND e.multiplier <> r.multiplier)
           OR (e.accepted_multiplier IS NOT NULL AND e.accepted_multiplier <> r.multiplier)
        UNION ALL
        SELECT 'expiry_underlying_missing', id FROM expiry_terms WHERE future_id IS NULL
        UNION ALL
        SELECT 'conflicting_or_invalid_accepted_multipliers', id FROM expiry_terms
        WHERE has_multiplier AND accepted_multiplier IS NULL
        UNION ALL
        SELECT 'expiry_multiplier_differs_from_accepted_terms', id FROM expiry_terms
        WHERE multiplier IS DISTINCT FROM accepted_multiplier
        UNION ALL
        SELECT 'expiry_exchange_differs_from_accepted_terms', id FROM expiry_terms
        WHERE nullif(exchange, '') IS DISTINCT FROM accepted_exchange
        UNION ALL
        SELECT 'accepted_multiplier_differs_from_future', id FROM expiry_terms
        WHERE accepted_multiplier IS NOT NULL AND future_multiplier IS NOT NULL
          AND (NOT isfinite(future_multiplier) OR future_multiplier <= 0
               OR abs(accepted_multiplier - future_multiplier) > 1e-9)
        UNION ALL
        SELECT 'option_multiplier_unverified', c.con_id
        FROM option_contracts c JOIN expiry_terms e ON e.id = c.expiry_id
        WHERE NOT e.has_multiplier
        UNION ALL
        SELECT 'portfolio_underlying_mismatch', p.id
        FROM portfolio_positions p
        LEFT JOIN futures_contracts f ON f.con_id = p.future_con_id
        LEFT JOIN option_contracts c ON c.con_id = p.option_con_id
        WHERE f.con_id IS NULL OR p.underlying IS DISTINCT FROM f.symbol OR
              (p.instrument_type = 'OPTION' AND c.underlying_con_id IS DISTINCT FROM p.future_con_id)
    )
    SELECT issue, count(*) OVER (PARTITION BY issue) AS count, record_id
    FROM issues
    QUALIFY row_number() OVER (PARTITION BY issue ORDER BY record_id) <= ?
    ORDER BY issue, record_id
"""


def check(path, limit):
    report = {}
    with closing(duckdb.connect(str(path), read_only=True)) as db:
        for issue, count, record_id in db.execute(
            ISSUES_SQL, [value for row in REVIEWED for value in row] + [limit]
        ).fetchall():
            report.setdefault(issue, {"count": count, "sample_ids": []})[
                "sample_ids"
            ].append(record_id)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "database",
        type=Path,
        help="existing options.duckdb or a consistent database snapshot",
    )
    parser.add_argument(
        "--limit", type=int, default=25, help="maximum sample IDs per issue"
    )
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    if not args.database.is_file():
        parser.error("database file does not exist")
    report = check(args.database, args.limit)
    print(json.dumps(report, indent=2))
    return int(bool(report))


if __name__ == "__main__":
    raise SystemExit(main())

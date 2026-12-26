"""Bounded data reads for research tools: ``python -m backend.research_ai.worker <operation>`` with JSON on stdin.

Each call is a short-lived process (runner.py), so a slow or memory-hungry read can be stopped without touching the
service, and database handles never outlive one answer. Every read uses the existing storage layer or archive readers.
"""

import json
import sys

from backend.common.redaction import redact_sensitive_text
from backend.research_ai.reads import books, depth, gaps, markets, tables
from backend.research_ai.reads.base import Unavailable, plain_json
from backend.research_ai.sql_guard import QueryRejected

OPERATIONS = dict(
    inventory=tables.inventory,
    sql=tables.sql,
    table_query=tables.table_query,
    profile=tables.profile,
    market_series=markets.market_series,
    volatility_monitor=markets.volatility_monitor,
    options_chain=markets.options_chain,
    book_coverage=books.book_coverage,
    book_liquidity=books.book_liquidity,
    depth_archive=depth.depth_archive,
    recent_gaps=gaps.recent_gaps,
)


def main(argv=None):
    import duckdb
    from backend.storage import LockTimeout, StorageError

    operation = (argv or sys.argv[1:])[0]
    try:
        answer = dict(
            ok=True, result=plain_json(OPERATIONS[operation](**json.load(sys.stdin)))
        )
    except QueryRejected as error:
        answer = dict(ok=False, kind="invalid", error=str(error))
    except (Unavailable, LookupError) as error:
        answer = dict(ok=False, kind="unavailable", error=str(error))
    except LockTimeout:
        answer = dict(
            ok=False, kind="busy", error="The database is busy. Try again shortly."
        )
    except duckdb.Error as error:
        answer = dict(
            ok=False,
            kind="query",
            error=redact_sensitive_text(error, include_environment=True)[:600],
        )
    except StorageError as error:
        answer = dict(
            ok=False, kind="unavailable", error=redact_sensitive_text(error)[:300]
        )
    sys.stdout.write(json.dumps(answer, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

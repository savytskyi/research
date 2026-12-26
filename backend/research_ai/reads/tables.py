"""Approved database tables: inventory, typed queries and sandboxed SQL."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import time

from backend.common.redaction import redact_sensitive_text
from backend.research_ai.sql_guard import QueryRejected, approval, validate
from backend.research_ai.reads.base import Unavailable, plain, quote, storage


def inventory(rules):
    """Tables, columns and row estimates from database metadata only."""
    st = storage()
    tables, datasets, problems, instruments = [], [], {}, []
    for name, spec in st.settings.databases.items():
        if spec.engine != "duckdb":
            continue
        if not spec.path.is_file():
            problems[name] = "not created on this installation"
            continue
        try:
            with st.read(name) as con:
                columns = defaultdict(list)
                for schema, table, column, kind in con.execute(
                    """SELECT schema_name, table_name, column_name, data_type FROM duckdb_columns()
                       WHERE NOT internal AND database_name = current_database() ORDER BY column_index"""
                ).fetchall():
                    columns[schema, table].append([column, kind])
                found = con.execute(
                    """SELECT schema_name, table_name, estimated_size, comment FROM duckdb_tables()
                       WHERE NOT internal AND database_name = current_database()
                       UNION ALL SELECT schema_name, view_name, NULL, comment FROM duckdb_views()
                       WHERE NOT internal AND database_name = current_database()"""
                ).fetchall()
                for schema, table, size, comment in found:
                    full = f"{name}.{schema}.{table}"
                    if approval(full.casefold(), rules):
                        tables.append(
                            dict(
                                name=full,
                                rows=size,
                                columns=columns[schema, table],
                                comment=comment,
                            )
                        )
                if ("main", "_datasets") in columns:
                    for row in con.execute(
                        "SELECT dataset, table_name, view_name, row_count, updated_at FROM _datasets"
                    ).fetchall():
                        full = f"{name}.main.{row[2] or row[1]}"
                        if approval(full.casefold(), rules):
                            datasets.append(
                                dict(
                                    dataset=row[0],
                                    relation=full,
                                    rows=row[3],
                                    updated_at=plain(row[4]),
                                )
                            )
                if name == "equities" and ("main", "equity_instruments") in columns:
                    instruments = [
                        dict(id=r[0], symbol=r[1], name=r[2], kind=r[3], currency=r[4])
                        for r in con.execute(
                            "SELECT id, symbol, name, kind, currency FROM equity_instruments"
                        ).fetchall()
                    ]
        except Exception as error:  # one offline volume must not hide the others
            problems[name] = redact_sensitive_text(error)[:300]
    return dict(
        tables=tables, datasets=datasets, equities=instruments, problems=problems
    )


def sandbox(con, memory_mb, threads=2):
    """No files, extensions, other databases or settings changes for the rest of this connection."""
    con.execute(f"SET memory_limit = '{int(memory_mb)}MiB'")
    con.execute(f"SET threads = {int(threads)}")
    con.execute("SET max_temp_directory_size = '1GiB'")
    con.execute("SET python_enable_replacements = false")
    con.execute("SET autoinstall_known_extensions = false")
    con.execute("SET autoload_known_extensions = false")
    con.execute("SET allow_community_extensions = false")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")


def fetch(con, query, params, max_rows, max_bytes):
    cursor = con.execute(query, params) if params else con.execute(query)
    names = [column[0] for column in cursor.description]
    kinds = [str(column[1]) for column in cursor.description]
    rows, size, truncated = [], 0, None
    while batch := cursor.fetchmany(200):
        for row in batch:
            if len(rows) >= max_rows:
                truncated = f"row limit {max_rows}"
                break
            values = [plain(value) for value in row]
            size += len(json.dumps(values, ensure_ascii=False))
            if size > max_bytes:
                truncated = f"size limit {max_bytes} bytes"
                break
            rows.append(values)
        if truncated:
            break
    return dict(columns=names, types=kinds, rows=rows, truncated=truncated)


def sql(query, rules, max_rows=500, max_bytes=60_000, memory_mb=512):
    st = storage()
    names = {n for n, s in st.settings.databases.items() if s.engine == "duckdb"}
    relations = validate(query, names, rules)
    databases = sorted({name.split(".")[0] for name in relations})
    started = time.perf_counter()
    with st.analytics(databases) as con:
        sandbox(con, memory_mb)
        result = fetch(con, query, None, max_rows, max_bytes)
    return dict(
        result,
        relations=sorted(relations),
        elapsed_ms=round((time.perf_counter() - started) * 1000),
    )


FILTERS = {"=", "!=", "<", "<=", ">", ">="}
AGGREGATES = {"count", "sum", "avg", "min", "max", "median", "stddev", "count_distinct"}
BUCKETS = {"day", "week", "month", "quarter", "year", "hour"}


def table_query(
    relation,
    rules,
    columns=(),
    filters=(),
    order_by=None,
    descending=False,
    limit=100,
    offset=0,
    group_by=(),
    metrics=(),
    bucket=None,
    max_bytes=60_000,
):
    """A typed query of one approved relation. Values are always bound parameters."""
    database, schema, table = relation.split(".")
    if not approval(relation.casefold(), rules):
        raise QueryRejected(f"{relation} is not an approved research table")
    st = storage()
    with st.analytics([database]) as con:
        sandbox(con, 512)
        known = dict(
            con.execute(
                """SELECT column_name, data_type FROM duckdb_columns()
                   WHERE database_name = ? AND schema_name = ? AND table_name = ?""",
                [database, schema, table],
            ).fetchall()
        )
        if not known:
            raise Unavailable(f"{relation} does not exist on this installation")

        def column(name):
            if name not in known:
                raise QueryRejected(
                    f"Unknown column {name}. Available: {', '.join(known)}"
                )
            return quote(name)

        where, params = [], []
        for item in filters:
            name, op, value = column(item["column"]), item["op"], item.get("value")
            if op in FILTERS:
                where.append(f"{name} {op} ?")
                params.append(value)
            elif op in ("in", "not in") and isinstance(value, list) and value:
                where.append(f"{name} {op} ({', '.join('?' * len(value))})")
                params.extend(value)
            elif op == "contains":
                where.append(f"contains(lower({name}::VARCHAR), lower(?))")
                params.append(str(value))
            elif op in ("is null", "is not null"):
                where.append(f"{name} {op}")
            else:
                raise QueryRejected(f"Unsupported filter {op}")
        select, groups = [], []
        if bucket:
            if bucket["unit"] not in BUCKETS:
                raise QueryRejected(f"Unsupported time bucket {bucket['unit']}")
            source = column(bucket["column"])
            stamp = (
                f"epoch_ms({source})"
                if known[bucket["column"]] in ("BIGINT", "UBIGINT")
                else f"TRY_CAST({source} AS TIMESTAMP)"
            )
            select.append(f"date_trunc('{bucket['unit']}', {stamp}) AS bucket")
            groups.append("1")
        for name in group_by:
            select.append(column(name))
            groups.append(str(len(select)))
        for metric in metrics:
            function, name = metric["function"], metric.get("column")
            if function not in AGGREGATES:
                raise QueryRejected(f"Unsupported aggregate {function}")
            target = column(name) if name else "*"
            if function != "count" and not name:
                raise QueryRejected(f"{function} needs a column")
            call = (
                f"count(DISTINCT {target})"
                if function == "count_distinct"
                else f"{function}({target})"
            )
            select.append(f"{call} AS {quote(f'{function}_{name or "rows"}')}")
        if not select:
            select = [column(name) for name in columns] or ["*"]
        text = f"SELECT {', '.join(select)} FROM {quote(database)}.{quote(schema)}.{quote(table)}"
        if where:
            text += " WHERE " + " AND ".join(where)
        if groups:
            text += " GROUP BY " + ", ".join(groups)
        if order_by:
            aliases = {f"{m['function']}_{m.get('column') or 'rows'}" for m in metrics}
            target = (
                quote(order_by)
                if order_by in aliases or (bucket and order_by == "bucket")
                else column(order_by)
            )
            text += f" ORDER BY {target} {'DESC' if descending else 'ASC'} NULLS LAST"
        elif groups:
            text += " ORDER BY " + ", ".join(groups)
        text += f" LIMIT {int(limit) + 1} OFFSET {int(offset)}"
        result = fetch(con, text, params, int(limit), max_bytes)
    result["next_offset"] = (
        offset + len(result["rows"]) if result["truncated"] else None
    )
    return result


def profile(relation, time_column):
    """Range of the time column. DuckDB answers this from zone statistics on native tables."""
    database, schema, table = relation.split(".")
    st = storage()
    with st.analytics([database]) as con:
        sandbox(con, 384)
        row = con.execute(
            f"SELECT min({quote(time_column)}), max({quote(time_column)}), count(*)"
            f" FROM {quote(database)}.{quote(schema)}.{quote(table)}"
        ).fetchone()
    first, last = (
        datetime.fromtimestamp(v / 1000, timezone.utc).isoformat()
        if isinstance(v, int) and time_column.endswith("_ms")
        else plain(v)
        for v in row[:2]
    )
    return dict(first=first, last=last, rows=row[2])

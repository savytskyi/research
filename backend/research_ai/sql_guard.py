"""Validate a research query from its parsed syntax tree. The engine sandbox in worker.py is a separate layer."""

from fnmatch import fnmatchcase
import json
import re

import duckdb

MAX_CHARS = 20_000
MAX_NODES = 20_000
# DuckDB accepts INSERT, UPDATE and DELETE inside a WITH clause, as query nodes of other types.
QUERY_NODES = {"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE", "CTE_NODE"}
TABLE_FUNCTIONS = {"unnest", "range", "generate_series"}
FROM_TYPES = {
    "BASE_TABLE",
    "SUBQUERY",
    "JOIN",
    "EMPTY",
    "EMPTY_FROM",
    "EXPRESSION_LIST",
    "TABLE_FUNCTION",
    "PIVOT",
}
# Files, other queries as text, engine internals and settings. External access is off in the engine as well.
FORBIDDEN = re.compile(
    r"^(read_.*|.*_scan(_.*)?|scan_.*|parquet_.*|sniff_.*|glob|query(_table)?|duckdb_.*|pragma_.*|pg_.*|has_.*_privilege"
    r"|getenv|getvariable|current_setting|set_config|which_secret|.*checkpoint.*|nextval|currval|setseed|write_.*"
    r"|enable_.*|disable_.*|truncate_.*|parse_duckdb_log.*|from_substrait.*|get_substrait.*|json_execute.*|sql_auto.*"
    r"|import_.*|load_.*|install_.*|add_parquet_key|sleep.*|test_.*|storage_info|summary|shell.*|system.*)$"
)


class QueryRejected(ValueError):
    pass


def approval(name, rules):
    """The first catalog rule for ``database.schema.table``, or None. An excluded table has no providers."""
    for rule in rules:
        if fnmatchcase(name, rule["match"]):
            return rule if rule.get("providers") else None
    return None


def _nodes(tree):
    stack, seen = [tree], 0
    while stack:
        node = stack.pop()
        seen += 1
        if seen > MAX_NODES:
            raise QueryRejected("The query is too complex")
        if isinstance(node, dict):
            yield node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def _parse(query):
    if not isinstance(query, str) or not query.strip():
        raise QueryRejected("A query is required")
    if len(query) > MAX_CHARS:
        raise QueryRejected(f"The query is longer than {MAX_CHARS} characters")
    try:
        statements = duckdb.extract_statements(query)
    except duckdb.Error as error:
        raise QueryRejected(f"Syntax error: {str(error)[:400]}") from error
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise QueryRejected("Exactly one SELECT statement is allowed")
    with duckdb.connect(":memory:") as con:
        tree = json.loads(
            con.execute("SELECT json_serialize_sql(?)", [query]).fetchone()[0]
        )
    if tree.get("error"):
        raise QueryRejected("Only plain SELECT statements are allowed")
    return tree


def validate(query, databases, rules):
    """The approved relations a query reads, as ``{qualified name: rule}``. Raises QueryRejected."""
    tree = _parse(query)
    names, ctes = [], set()
    for node in _nodes(tree):
        if "cte_map" in node:
            ctes.update(
                str(entry.get("key", "")).casefold()
                for entry in (node["cte_map"] or {}).get("map", [])
            )
        if "function_name" in node:
            name = str(node["function_name"]).casefold()
            if FORBIDDEN.match(name):
                raise QueryRejected(f"The function {name} is not available")
        kind = node.get("type")
        if "modifiers" in node and kind not in QUERY_NODES:
            raise QueryRejected("Only SELECT is allowed, also inside WITH")
        if "alias" in node and "sample" in node and kind not in FROM_TYPES:
            raise QueryRejected(f"{kind} is not available")
        if kind == "TABLE_FUNCTION":
            name = str((node.get("function") or {}).get("function_name", "")).casefold()
            if name not in TABLE_FUNCTIONS:
                raise QueryRejected(f"The table function {name} is not available")
        if kind == "BASE_TABLE":
            path = (node.get("qualified_name") or {}).get("path") or [
                part
                for part in (
                    node.get("catalog_name"),
                    node.get("schema_name"),
                    node.get("table_name"),
                )
                if part
            ]
            names.append([str(part) for part in path])
    relations = {}
    for path in names:
        if len(path) == 1:
            # A WITH name in one subquery does not hide the engine's own catalog view elsewhere in the query.
            if FORBIDDEN.match(path[0].casefold()) or path[0].casefold().startswith(
                "sqlite_"
            ):
                raise QueryRejected(f"The name {path[0]} is not available")
            if path[0].casefold() in ctes:
                continue
            raise QueryRejected(
                f"Qualify the table {path[0]} as database.table (search_datasets lists them)"
            )
        if len(path) == 2:
            path = [path[0], "main", path[1]]
        name = ".".join(part.casefold() for part in path)
        rule = path[0].casefold() in databases and approval(name, rules)
        if len(path) != 3 or not rule:
            raise QueryRejected(f"{'.'.join(path)} is not an approved research table")
        relations[name] = rule
    return relations

"""Tables, read-only SQL and the dashboard's research views."""

from typing import Literal

from pydantic import Field

from backend.research_ai.documents import select
from backend.research_ai.policy import Data
from backend.research_ai.runner import ToolError
from backend.research_ai.sql_guard import approval, validate
from backend.research_ai.tools.registry import (
    Arguments,
    Filter,
    tool,
)


class QueryDataset(Arguments):
    table: str = Field(
        max_length=200,
        description="Table ID (database.schema.table) from search_datasets",
    )
    columns: list[str] = Field(default=[], max_length=40)
    filters: list[Filter] = Field(default=[], max_length=12)
    order_by: str | None = None
    descending: bool = False
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0, le=1_000_000)


def table_rule(ctx, name):
    full = name if name.count(".") == 2 else name.replace(".", ".main.", 1)
    rule = full.count(".") == 2 and approval(full.casefold(), ctx.catalog.rules)
    if not rule:
        raise ToolError(
            "denied", f"{name} is not an approved research table. Use search_datasets."
        )
    ctx.permit(rule["providers"])
    return full, rule


@tool(
    "Rows of one approved table with typed filters, ordering and pagination. describe_dataset lists its columns.",
    QueryDataset,
)
async def query_dataset(ctx, a):
    relation, rule = table_rule(ctx, a.table)
    found = await ctx.worker.run(
        "table_query",
        timeout=45,
        relation=relation,
        rules=ctx.catalog.rules,
        columns=a.columns,
        filters=[f.model_dump() for f in a.filters],
        order_by=a.order_by,
        descending=a.descending,
        limit=a.limit,
        offset=a.offset,
    )
    return dict(
        table=relation,
        about=rule.get("about"),
        columns=found["columns"],
        rows=Data(found["rows"], tuple(rule["providers"])),
        truncated=found["truncated"],
        next_offset=found["next_offset"],
    )


class Metric(Arguments):
    function: Literal[
        "count", "sum", "avg", "min", "max", "median", "stddev", "count_distinct"
    ]
    column: str | None = None


class Bucket(Arguments):
    column: str
    unit: Literal["hour", "day", "week", "month", "quarter", "year"]


class AggregateData(Arguments):
    table: str = Field(max_length=200)
    metrics: list[Metric] = Field(min_length=1, max_length=12)
    group_by: list[str] = Field(default=[], max_length=6)
    bucket: Bucket | None = Field(None, description="Group a time column into periods")
    filters: list[Filter] = Field(default=[], max_length=12)
    order_by: str | None = Field(
        None,
        description="bucket, a group column, or a metric such as avg_close or count_rows",
    )
    descending: bool = False
    limit: int = Field(100, ge=1, le=500)


@tool(
    "Aggregates of one approved table: count, sum, average, minimum, maximum, median, standard deviation or distinct count, by columns or time period.",
    AggregateData,
)
async def aggregate_data(ctx, a):
    relation, rule = table_rule(ctx, a.table)
    found = await ctx.worker.run(
        "table_query",
        timeout=45,
        relation=relation,
        rules=ctx.catalog.rules,
        filters=[f.model_dump() for f in a.filters],
        order_by=a.order_by,
        descending=a.descending,
        limit=a.limit,
        group_by=a.group_by,
        metrics=[m.model_dump() for m in a.metrics],
        bucket=a.bucket and a.bucket.model_dump(),
    )
    return dict(
        table=relation,
        columns=found["columns"],
        rows=Data(found["rows"], tuple(rule["providers"])),
        truncated=found["truncated"],
        warnings=[
            "Tables with revisions or several providers can hold more than one row per observation. Filter to one before you add values."
        ],
    )


class ReadonlySql(Arguments):
    query: str = Field(
        min_length=1,
        max_length=20_000,
        description="One DuckDB SELECT. Name tables as database.table or database.schema.table.",
    )
    max_rows: int = Field(200, ge=1, le=1000)


@tool(
    "Run one read-only DuckDB SELECT over approved research tables, for questions the other tools do not answer. No files, settings, writes or other statements. "
    "Limited to 30 seconds, 512 MB and 1000 rows.",
    ReadonlySql,
    timeout=45,
)
async def execute_readonly_sql(ctx, a):
    databases = {rule["match"].split(".")[0] for rule in ctx.catalog.rules} - {"*"}
    relations = validate(a.query, databases, ctx.catalog.rules)
    providers = {p for rule in relations.values() for p in rule["providers"]}
    if relations:
        ctx.permit(providers)
    found = await ctx.worker.run(
        "sql", timeout=30, query=a.query, rules=ctx.catalog.rules, max_rows=a.max_rows
    )
    return dict(
        tables=found["relations"],
        columns=found["columns"],
        types=found["types"],
        rows=Data(found["rows"], tuple(providers)),
        row_count=len(found["rows"]),
        truncated=found["truncated"],
        elapsed_ms=found["elapsed_ms"],
        providers=sorted(providers),
    )


class ResearchView(Arguments):
    view: str = Field(
        max_length=80,
        description="View ID from search_datasets, with or without the view: prefix",
    )
    params: dict[str, str] = Field(
        default={}, description="Parameters listed by describe_dataset"
    )
    path: str | None = Field(
        None,
        max_length=200,
        description="Dotted path to one part, for example transits.rows",
    )
    filters: list[Filter] = Field(default=[], max_length=8)
    fields: list[str] | None = Field(None, max_length=40)
    order_by: str | None = None
    descending: bool = False
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)


@tool(
    "Read one of the dashboard's own research results (balances, fundamentals scores, curves, crypto derivatives, Hormuz transits and more). A large view first returns its structure; set path, then filter its rows.",
    ResearchView,
    timeout=90,
)
async def get_research_view(ctx, a):
    view = ctx.catalog.view(a.view.removeprefix("view:"))
    ctx.permit(view["providers"])
    unknown = set(a.params) - set(view.get("params", {}))
    if unknown:
        raise ToolError(
            "invalid",
            f"Unknown parameters {', '.join(sorted(unknown))}. Available: {', '.join(view.get('params', {})) or 'none'}",
        )
    key = f"view:{view['id']}:{sorted(a.params.items())}"
    document = await ctx.catalog.cache.get(
        key, 120, lambda: ctx.core.get(view["path"], a.params, timeout=80)
    )
    found = select(
        document,
        a.path,
        [f.model_dump() for f in a.filters],
        a.fields,
        a.order_by,
        a.descending,
        a.offset,
        a.limit,
    )
    return dict(
        view=view["id"],
        title=view["title"],
        page=view.get("page"),
        result=Data(found, tuple(view["providers"])),
    )

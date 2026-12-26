"""Datasets, instruments, coverage, freshness and collection status."""

import asyncio
from itertools import zip_longest
import re
from typing import Literal

from pydantic import Field

from backend.common.redaction import redact_sensitive_text
from backend.research_ai import statistics
from backend.research_ai.runner import ToolError
from backend.research_ai.tools.registry import (
    Arguments,
    ago,
    tool,
)


def _redacted(failure):
    """Collector errors can quote a request with its key."""
    if not failure:
        return None
    return {**failure, "reason": redact_sensitive_text(failure.get("reason") or "")}


class SearchDatasets(Arguments):
    query: str = Field(
        "",
        max_length=200,
        description="What to look for, for example 'crude inventories'. Empty lists the main datasets.",
    )
    domain: (
        Literal[
            "energy",
            "commodities",
            "macro",
            "positioning",
            "futures",
            "options",
            "equities",
            "crypto",
            "market-depth",
            "shipping",
            "signals",
        ]
        | None
    ) = None
    limit: int = Field(15, ge=1, le=50)


@tool(
    "Find datasets, tables, research views and published time series on this installation. Start here when unsure what exists. "
    "Returns IDs, availability status and the tools that read each dataset.",
    SearchDatasets,
    values=False,
)
async def search_datasets(ctx, a):
    return await ctx.catalog.search(a.query, a.domain, a.limit)


class DescribeDataset(Arguments):
    id: str = Field(
        max_length=200,
        description="Dataset, view, plugin dataset or table ID from search_datasets",
    )


@tool(
    "Schema, columns, storage, collectors, date range, freshness, licensing and disclosure terms of one dataset, table or view.",
    DescribeDataset,
    values=False,
)
async def describe_dataset(ctx, a):
    return await ctx.catalog.describe(a.id, ctx.access)


class SearchInstruments(Arguments):
    query: str = Field(
        min_length=1,
        max_length=100,
        description="One symbol or name, for example BTC, QQQ, gold, crude oil",
    )
    limit: int = Field(20, ge=1, le=60)


@tool(
    "Find instruments and the series IDs for them: futures products, equities, ETFs, indices, crypto listings per exchange and market type, "
    "and Commitments of Traders markets.",
    SearchInstruments,
    values=False,
)
async def search_instruments(ctx, a):
    inventory, listings, cot = await asyncio.gather(
        ctx.catalog.optional(ctx.catalog.inventory()),
        ctx.catalog.optional(ctx.catalog.crypto_listings()),
        ctx.catalog.optional(ctx.catalog.cot()),
    )

    def find(query):
        wanted, text = query.casefold().strip(), query.casefold().split()
        found = []

        def add(exact, item, *names):
            joined = " ".join(str(n) for n in names if n).casefold()
            if all(part in joined for part in text):
                found.append((0 if exact else 1, item))

        futures = dict(
            CL="WTI crude oil",
            BZ="Brent crude oil",
            HO="heating oil ULSD diesel",
            RB="RBOB gasoline",
            NG="natural gas Henry Hub",
            HG="copper",
            GC="gold",
            SI="silver",
            ZC="corn",
            ZW="wheat",
            ZS="soybeans",
        )
        for code, name in futures.items():
            add(
                True,
                dict(
                    id=f"futures:{code}", name=f"{code} {name} futures", kind="futures"
                ),
                code,
                name,
            )
        # Funds rank with exact matches of the index they track, which often has no price history here.
        trackers = dict(
            QQQ="Nasdaq 100 Nasdaq-100",
            SPY="S&P 500 SP500",
            DIA="Dow Jones",
            IWM="Russell 2000",
        )
        for item in (inventory or {}).get("equities", []):
            tracked = trackers.get(item["symbol"], "")
            add(
                item["symbol"].casefold() == wanted
                or (tracked and all(part in tracked.casefold() for part in text)),
                dict(
                    id=f"equity:{item['symbol']}",
                    instrument_id=item["id"],
                    name=item["name"],
                    kind=item["kind"],
                    currency=item["currency"],
                ),
                item["symbol"],
                item["name"],
                tracked,
            )
        for item in listings or []:
            add(
                item["base"].casefold() == wanted,
                dict(
                    id=f"crypto:{item['id']}",
                    kind=f"crypto {item['market']}",
                    exchange=item["exchange"],
                    base=item["base"],
                    quote=item["quote"],
                    active=item["active"],
                    daily_history=item["exchange"]
                    in ("binance", "kraken", "hyperliquid"),
                ),
                item["base"],
                item["symbol"],
                item["exchange"],
            )
        for item in cot or []:
            add(
                item["id"] == wanted,
                dict(
                    id=f"cot:{item['id']}",
                    name=item["name"],
                    kind="positioning",
                    source=item["source"],
                    latest=item["latestDate"] or None,
                ),
                item["name"],
                item["code"],
            )
        found.sort(key=lambda pair: pair[0])
        return [item for _, item in found]

    found, note = find(a.query), None
    if not found:
        parts = re.findall(r"[\w&.^-]+", a.query)
        each = [find(part)[:3] for part in parts] if len(parts) > 1 else []
        # The best match of every word comes first, so a small limit keeps all of them.
        ranked = [item for row in zip_longest(*each) for item in row if item]
        found = list({item["id"]: item for item in ranked}.values())
        note = (
            "No instrument matched all of these words, so these are the best matches of each word."
            if found
            else "Nothing matched. Try a symbol or another name."
        )
    return dict(
        instruments=found[: a.limit],
        total_matches=len(found),
        **dict(note=note) if note else {},
    )


class DataCoverage(Arguments):
    id: str = Field(
        max_length=200,
        description="Series ID, table ID (database.schema.table) or curated dataset ID",
    )


@tool(
    "First and latest observation, count and gaps of one series, table or dataset. For order books use get_orderbook_coverage, "
    "for futures market depth get_depth_archive_coverage.",
    DataCoverage,
    values=False,
)
async def get_data_coverage(ctx, a):
    if a.id in ("crypto-order-books", "depth-archive"):
        raise ToolError(
            "invalid",
            "Use get_orderbook_coverage or get_depth_archive_coverage for this archive",
        )
    if ":" in a.id and not a.id.startswith("view:"):
        series = await ctx.series.load(a.id)
        days = [d for d, v in series.points if v is not None]
        step = {
            "daily": 5,
            "weekly": 10,
            "monthly": 45,
            "quarterly": 120,
            "annual": 400,
        }.get(series.frequency, 45)
        gaps = [
            dict(after=x, until=y, days=statistics.days_between(x, y) - 1)
            for x, y in zip(days, days[1:])
            if statistics.days_between(x, y) - 1 > step
        ]
        return dict(
            series.identity(),
            calendar_span_days=statistics.days_between(days[0], days[-1])
            if days
            else 0,
            dates_with_values=len(set(days)),
            null_observations=len(series.points) - len(days),
            gaps=gaps[-30:],
            gap_count=len(gaps),
            gap_rule=f"more than {step} days between values",
        )
    found = await ctx.catalog.describe(a.id, ctx.access)
    if found["kind"] == "table" and found.get("time_column"):
        found["range"] = await ctx.worker.run(
            "profile",
            timeout=40,
            relation=found["id"],
            time_column=found["time_column"],
        )
    found.pop("columns", None)
    return found


class Sources(Arguments):
    query: str = Field(
        "", max_length=80, description="Collector or publisher name to filter by"
    )
    only_problems: bool = Field(
        False, description="Only sources that are stale, partial, failed or unavailable"
    )


HEALTHY = {"current", "running", "due"}


async def source_rows(ctx, a):
    found = await ctx.catalog.sources()
    text = a.query.casefold()
    rows = [
        r
        for r in found["sources"]
        if text in f"{r['id']} {r['name']} {r.get('publisher')}".casefold()
    ]
    return found, rows


@tool(
    "Latest observation, last update, publication schedule and staleness of every data source.",
    Sources,
    values=False,
)
async def get_data_freshness(ctx, a):
    found, rows = await source_rows(ctx, a)
    result = []
    for row in rows:
        fresh = row.get("freshness") or {}
        stale = bool(
            fresh.get("data_through_stale")
            or (row.get("data") or {}).get("stale_series")
        )
        if a.only_problems and not stale and row["health"] in HEALTHY:
            continue
        published = fresh.get("publication") or {}
        result.append(
            dict(
                id=row["id"],
                name=row["name"],
                health=row["health"],
                stale=stale,
                data_through=fresh.get("data_through") or row.get("latest_observation"),
                last_updated=fresh.get("last_updated"),
                release=row.get("release"),
                last_expected=published.get("last_expected"),
                next_expected=published.get("next_expected"),
                stale_series=(row.get("data") or {}).get("stale_series"),
                series=(row.get("data") or {}).get("series"),
            )
        )
    return dict(
        as_of=found["generated_at"],
        sources=result,
        count=len(result),
        total_sources=len(found["sources"]),
    )


@tool(
    "Health of every collector: failing, partial, restricted, paused, frozen or stale, with the last success and recorded reason.",
    Sources,
    values=False,
)
async def get_collection_status(ctx, a):
    found, rows = await source_rows(ctx, a)
    counts, result = {}, []
    for row in rows:
        fresh = row.get("freshness") or {}
        counts[row["health"]] = counts.get(row["health"], 0) + 1
        stale = bool(fresh.get("data_through_stale"))
        if a.only_problems and row["health"] in HEALTHY and not stale:
            continue
        jobs = [
            dict(
                job=j["job"],
                status=j["status"],
                last_success=j["last_success"],
                reason=redact_sensitive_text(j.get("reason") or "")[:300] or None,
            )
            for j in row.get("jobs") or []
            if not a.only_problems or j["status"] not in ("ok", "success")
        ]
        result.append(
            dict(
                id=row["id"],
                name=row["name"],
                health=row["health"],
                data_stale=stale,
                collection_disabled=row.get("collection_disabled"),
                paused=row.get("collection_paused"),
                frozen=row.get("frozen"),
                last_success=row.get("last_success"),
                last_failure=_redacted(row.get("last_failure")),
                data_through=fresh.get("data_through"),
                jobs=jobs,
            )
        )
    return dict(
        as_of=found["generated_at"],
        counts=counts,
        collectors=result,
        meaning=dict(
            failed="the last run failed; retained data stays available",
            partial="some parts did not arrive",
            access_restricted="the publisher blocks or requires permission",
            frozen="collection is intentionally held",
            provider_unavailable="the publisher is offline",
            due="a release is expected and will be collected",
            awaiting_entry="needs a manual entry",
        ),
        scheduler=dict(
            running=found["scheduler"].get("running"),
            heartbeat_at=found["scheduler"].get("heartbeat_at"),
        ),
    )


class RecentGaps(Arguments):
    days: int = Field(7, ge=1, le=60)


@tool(
    "Datasets with missing observations in the last N days: published energy and macro series, equity bars, daily futures sessions and crypto order books, "
    "plus collectors whose data is behind. Missing means not recorded, never zero.",
    RecentGaps,
    timeout=130,
    values=False,
)
async def get_recent_gaps(ctx, a):
    since = ago(a.days)

    async def books():
        listings = [
            x
            for x in await ctx.catalog.crypto_listings()
            if x["base"] in ("BTC", "ETH")
        ]
        # Today is still being recorded, and its many small files are slow to read.
        yesterday = ago(1)
        found = await ctx.worker.run(
            "book_coverage",
            timeout=90,
            listings=listings,
            start=since,
            end=yesterday,
            levels=False,
        )
        rows = []
        for exchange in found["exchanges"]:
            for item in exchange["listings"]:
                low = [d for d in item["days"] if d["coverage_percent"] < 98]
                absent = statistics.missing_dates(
                    [d["date"] for d in item["days"]], since, yesterday
                )
                if low or absent:
                    rows.append(
                        dict(
                            instrument=item["instrument"],
                            missing_dates=absent,
                            incomplete_days=low,
                        )
                    )
        return dict(
            count=len(rows),
            rows=rows,
            scope="BTC and ETH listings, completed days below 98% of minutes",
        )

    gaps, status, order_books = await asyncio.gather(
        ctx.worker.run("recent_gaps", timeout=60, since=since),
        ctx.catalog.sources(),
        books(),
        return_exceptions=True,
    )
    if isinstance(gaps, BaseException):
        raise gaps
    behind = (
        []
        if isinstance(status, BaseException)
        else [
            dict(
                id=r["id"],
                name=r["name"],
                health=r["health"],
                data_through=(r.get("freshness") or {}).get("data_through"),
                incomplete_series=(r.get("data") or {}).get("incomplete_series"),
                stale_series=(r.get("data") or {}).get("stale_series"),
            )
            for r in status["sources"]
            if (r.get("freshness") or {}).get("data_through_stale")
            or (r.get("data") or {}).get("stale_series")
            or r["health"] not in HEALTHY
        ]
    )
    return dict(
        since=since,
        **gaps,
        crypto_order_books=dict(error=str(order_books))
        if isinstance(order_books, BaseException)
        else order_books,
        collectors_behind=dict(count=len(behind), rows=behind),
        notes=[
            "Published series include publisher holidays, so a daily gap can be a market closure.",
            "Series that publish monthly or later only appear when a period inside the window is missing.",
        ],
    )

"""Order book and futures market depth archives."""

from datetime import datetime, timezone
from typing import Literal

from pydantic import Field

from backend.research_ai import policy
from backend.research_ai.policy import Data
from backend.research_ai.runner import ToolError
from backend.research_ai.tools.registry import (
    Arguments,
    Day,
    tool,
)


class BookCoverage(Arguments):
    base: str = Field("BTC", max_length=20, description="Base asset")
    exchange: str | None = Field(None, max_length=20)
    market: Literal["spot", "perp"] | None = Field(
        None, description="Spot or perpetual. Omit for both."
    )
    start: Day | None = None
    end: Day | None = None
    include_days: bool = Field(
        False, description="List every recorded day with its hours"
    )


async def book_listings(ctx, base, exchange=None, market=None):
    found = [
        x
        for x in await ctx.catalog.crypto_listings()
        if x["base"].casefold() == base.casefold()
        and (not exchange or x["exchange"] == exchange.casefold())
        and (not market or x["market"] == market)
    ]
    if not found:
        raise ToolError(
            "invalid", f"No {base} listing with collected order books matches"
        )
    return found


@tool(
    "Order book archive coverage of a crypto asset per exchange and listing: recorded dates, calendar span, recorded hours, gaps, earliest and latest snapshot and "
    "observed bid and ask levels. Separates spot from perpetuals and unique dates from summed exchange-days.",
    BookCoverage,
    timeout=150,
    values=False,
)
async def get_orderbook_coverage(ctx, a):
    listings = await book_listings(ctx, a.base, a.exchange, a.market)
    found = await ctx.catalog.cache.get(
        f"books:{a.model_dump_json(exclude={'include_days'})}",
        600,
        lambda: ctx.worker.run(
            "book_coverage", timeout=140, listings=listings, start=a.start, end=a.end
        ),
    )
    incremental = {x["id"] for x in listings if x["incremental"]}
    exchanges = []
    for exchange in found["exchanges"]:
        rows = []
        for item in exchange["listings"]:
            row = dict(
                item,
                incremental_changes_also_recorded=item["instrument"] in incremental,
            )
            days = row.pop("days")
            row["lowest_coverage_days"] = sorted(
                (d for d in days if d["coverage_percent"] < 95),
                key=lambda d: d["coverage_percent"],
            )[:5]
            if a.include_days:
                row["days"] = days
            rows.append(row)
        exchanges.append(dict(exchange, listings=rows))
    have = {row["instrument"] for exchange in exchanges for row in exchange["listings"]}
    return dict(
        found,
        base=a.base.upper(),
        exchanges=exchanges,
        configured_without_records=[x["id"] for x in listings if x["id"] not in have],
        instrument_types="spot and perpetual listings only; dated futures books are not collected",
    )


class BookStatistics(Arguments):
    base: str = Field("BTC", max_length=20)
    percent: float = Field(
        0.5,
        gt=0,
        le=5,
        description="Distance from the mid price, in percent, on each side",
    )
    hours: float = Field(24, gt=0, le=168, description="Length of the window")
    end: str | None = Field(
        None,
        max_length=40,
        description="ISO timestamp of the window end in UTC. Default: now",
    )
    exchange: str | None = Field(None, max_length=20)
    market: Literal["spot", "perp"] | None = None


@tool(
    "Average resting liquidity within a percentage of the mid price, spread and observed depth per exchange and listing, from sampled book snapshots. "
    "A listing whose stored levels end before the range is marked is_lower_bound.",
    BookStatistics,
    timeout=100,
)
async def get_orderbook_statistics(ctx, a):
    listings = await book_listings(ctx, a.base, a.exchange, a.market)
    end = datetime.now(timezone.utc)
    if a.end:
        try:
            end = datetime.fromisoformat(a.end)
        except ValueError:
            raise ToolError("invalid", "end must be an ISO timestamp") from None
        end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    stop = int(end.timestamp() * 1000)
    allowed = (
        [x for x in listings if not ctx.access.blocked([x["exchange"]])]
        if ctx.access.channel != policy.LOCAL
        else listings
    )
    if not allowed:
        ctx.permit({x["exchange"] for x in listings})
    found = await ctx.worker.run(
        "book_liquidity",
        timeout=90,
        listings=allowed,
        percent=a.percent,
        start_ms=int(stop - a.hours * 3_600_000),
        end_ms=stop,
        samples=96,
    )
    rows = [
        Data(row, (row["exchange"],), dict(instrument=row["instrument"]))
        for row in found.pop("listings")
    ]
    excluded = [
        Data(
            row, (row["instrument"].split(":")[0],), dict(instrument=row["instrument"])
        )
        for row in found.pop("excluded")
    ]
    withheld = [
        Data({}, (x["exchange"],), dict(instrument=x["id"]))
        for x in listings
        if x not in allowed
    ]
    return dict(
        found,
        base=a.base.upper(),
        listings=rows + withheld,
        excluded=excluded,
        warnings=[
            "Do not add spot and perpetual quantities, or listings with different quote currencies, without saying so.",
            "Rows with is_lower_bound are minimums. Several rows can describe one listing: prefer the whole tracked book over sampled top levels.",
        ],
    )


class DepthCoverage(Arguments):
    root: str | None = Field(
        None,
        max_length=12,
        description="Futures root such as CL. Omit to list every root.",
    )
    contract: str | None = Field(
        None,
        max_length=40,
        description="Contract ID from this tool, for example NYMEX:CLG7, for its session calendar",
    )
    start: Day | None = None
    end: Day | None = None


@tool(
    "Coverage of the historical futures market depth archive (order book and trade events): recorded and usable time per contract, gaps, or the session calendar of one contract.",
    DepthCoverage,
    timeout=100,
    values=False,
)
async def get_depth_archive_coverage(ctx, a):
    arguments = a.model_dump()
    if a.root and not a.contract:
        arguments["root"] = a.root.upper()
    return await ctx.catalog.cache.get(
        f"depth:{a.model_dump_json()}",
        900,
        lambda: ctx.worker.run("depth_archive", timeout=90, **arguments),
    )

"""Inventories, positioning, prices, volatility, options, signals and the calendar."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import Field

from backend.research_ai import policy, statistics
from backend.research_ai.policy import Data
from backend.research_ai.runner import ToolError
from backend.research_ai.tools.registry import (
    Arguments,
    Day,
    SeriesId,
    today,
    tool,
)


class Inventories(Arguments):
    metric: Literal[
        "crude", "cushing", "gasoline", "distillate", "jet", "spr", "natural-gas", "all"
    ] = "all"
    years: Literal[3, 5] = Field(
        5, description="Prior years in the seasonal comparison"
    )


NATURAL_GAS = "us_working_gas_storage_weekly"


@tool(
    "Latest U.S. petroleum inventories and natural gas storage against the seasonal average, range and percentile of the prior years, with the matched weeks and release times.",
    Inventories,
)
async def get_inventories(ctx, a):
    result = {}
    if a.metric != "natural-gas":
        found = await ctx.core.get("/api/inventory-intel/overview", {"window": a.years})
        keep = (
            "label",
            "scope",
            "source_series_id",
            "title",
            "unit",
            "available",
            "latest",
            "previous",
            "change",
            "pct_change",
            "seasonal_level",
            "range5",
            "percentile",
            "seasonal_change",
            "freshness",
        )
        rows = [
            {k: m.get(k) for k in keep}
            | dict(
                series_id=str(m.get("series_key", "")).replace("catalog:", "energy:"),
                page=m.get("link"),
            )
            for m in found["metrics"]
            if (a.metric == "all" and m["unit"] == "kb") or m["id"] == a.metric
        ]
        result["petroleum"] = Data(rows, ("eia",))
        result["petroleum_method"] = (
            f"Same report week in each of the prior {a.years} years, current vintage. kb = thousand barrels."
        )
    if a.metric in ("natural-gas", "all"):
        matches = await ctx.catalog.series("working gas in storage lower 48", 30)
        candidates = await ctx.catalog.cache.get(
            "gas-storage-id", 3600, lambda: gas_storage_series(ctx, matches)
        )
        series = await ctx.series.load(candidates)
        result["natural_gas"] = dict(
            series=series.identity(),
            storage=Data(
                dict(
                    seasonal=statistics.seasonal(series.points, "weekly", a.years),
                    changes=statistics.changes(series.points, "weekly"),
                    distribution_all_history=statistics.distribution(series.points),
                ),
                series.providers,
            ),
        )
    return dict(
        result,
        warnings=["A seasonal difference is not a forecast. Weekly data is revised."],
    )


async def gas_storage_series(ctx, matches):
    for item in matches:
        if item["source"] == "EIA" and item["frequency"] == "weekly":
            series = await ctx.series.load(item["id"])
            if series.basis.startswith(f"{NATURAL_GAS},"):
                return item["id"]
    raise ToolError(
        "unavailable",
        "The U.S. natural gas storage series is not published on this installation",
    )


class Positioning(Arguments):
    market: str = Field(
        "wti",
        max_length=60,
        description="wti, brent, or a COT market ID such as cftc-088691 from search_instruments",
    )
    start: Day | None = Field(
        None, description="Start of the distribution sample. Default: full history"
    )


@tool(
    "Speculative (managed money) and other trader positioning in a futures market from the Commitments of Traders, with its place in the historical distribution.",
    Positioning,
)
async def get_positioning(ctx, a):
    market = a.market.strip().lower().removeprefix("cot:").split(":")[0]
    found = await ctx.core.get(f"/api/cot/{market}")
    meta, points = (
        found["meta"],
        [p for p in found["points"] if not a.start or p["date"] >= a.start],
    )
    if not points:
        raise ToolError("unavailable", f"No positions for {market} in this range")
    latest = points[-1]
    fields = [
        k
        for k in (
            "managedNet",
            "managedNetPctOi",
            "managedLong",
            "managedShort",
            "producerNet",
            "swapNet",
            "otherNet",
            "openInterest",
        )
        if k in latest
    ]
    distributions = {
        k: statistics.distribution([(p["date"], p.get(k)) for p in points])
        for k in fields
    }
    cutoff = (
        date.fromisoformat(latest["date"]) - timedelta(days=3 * 365 + 1)
    ).isoformat()
    recent = {
        k: statistics.distribution(
            [(p["date"], p.get(k)) for p in points if p["date"] >= cutoff]
        )
        for k in ("managedNet", "managedNetPctOi")
        if k in latest
    }
    return dict(
        market=dict(
            id=f"cot:{market}",
            name=meta["name"],
            exchange_market=meta["marketName"],
            source=meta["source"],
            report=meta.get("report"),
            unit="contracts",
            contract_unit=(meta.get("contractUnit") or "").strip("() "),
        ),
        as_of=latest["date"],
        released=latest.get("releaseDate")
        or latest.get("estimatedReleaseDate")
        or latest.get("scheduledReleaseAt"),
        positions=Data(
            dict(
                latest={k: v for k, v in latest.items() if isinstance(v, (int, float))},
                full_history=distributions,
                last_three_years=recent,
            ),
            policy.label_providers(meta["source"]),
        ),
        definitions=dict(
            managed="Managed money: funds and trading advisers, the usual measure of speculative positioning",
            managedNetPctOi="Net position in percent of open interest, already multiplied by 100: -0.04 means -0.04%",
            timing="Positions as of the report date, usually a Tuesday, normally released on Friday",
        ),
        page="/cot",
    )


class MarketSnapshot(Arguments):
    ids: list[SeriesId] = Field(
        default=[
            "futures:CL",
            "futures:BZ",
            "futures:NG",
            "futures:GC",
            "equity:SPY",
            "equity:QQQ",
            "crypto:binance:spot:BTCUSDT",
        ],
        min_length=1,
        max_length=12,
    )


@tool(
    "Latest daily close and 1-day, 5-day, 21-day and 252-observation returns of market instruments. Daily data, not live quotes.",
    MarketSnapshot,
    timeout=90,
)
async def get_market_snapshot(ctx, a):
    async def one(name):
        try:
            series = await ctx.series.load(name)
        except ToolError as error:
            return Data(dict(id=name, error=str(error)), ())
        observed = [(d, v) for d, v in series.points if v is not None]
        if not observed:
            return Data(dict(id=name, error="No observations"), ())
        chain = series.chain or [(d, v, 0) for d, v in observed]
        returns = {}
        for count in (1, 5, 21, 252):
            if (
                len(chain) > count
                and chain[-1][2] == chain[-count - 1][2]
                and chain[-count - 1][1] > 0
            ):
                returns[f"{count}_observations_percent"] = 100 * (
                    chain[-1][1] / chain[-count - 1][1] - 1
                )
        return dict(
            series=series.identity(),
            quote=Data(
                dict(date=observed[-1][0], close=observed[-1][1], returns=returns),
                series.providers,
            ),
        )

    return dict(
        as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        instruments=await asyncio.gather(*(one(name) for name in a.ids)),
        notes=[
            "Futures returns are roll-adjusted. The close is the unadjusted front contract."
        ],
    )


class VolatilityRanking(Arguments):
    lookback: Literal["1M", "3M", "6M", "1Y", "3Y", "5Y", "10Y"] = "1Y"
    min_percentile: float | None = Field(
        None,
        ge=0,
        le=100,
        description="Only instruments strictly above this IV percentile",
    )
    max_percentile: float | None = Field(
        None,
        ge=0,
        le=100,
        description="Only instruments strictly below this IV percentile",
    )
    symbol: str | None = Field(None, max_length=20)
    limit: int = Field(40, ge=1, le=250)


@tool(
    "Implied volatility, IV percentile and IV rank of every monitored optionable instrument (equities, ETFs, indices, futures, crypto), ranked. Use it for 'IV percentile above 80'.",
    VolatilityRanking,
    timeout=90,
)
async def get_volatility_ranking(ctx, a):
    found = await ctx.catalog.cache.get(
        f"volatility:{a.lookback}",
        900,
        lambda: ctx.worker.run("volatility_monitor", timeout=80, lookback=a.lookback),
    )
    ranked, unranked, withheld, blocked = [], 0, 0, set()
    for row in found["rows"]:
        item = row.get("summary") or {}
        if a.symbol and row["symbol"].casefold() != a.symbol.casefold():
            continue
        providers = policy.label_providers((item.get("series") or {}).get("provider"))
        # Filtering or ranking a withheld percentile would reveal it.
        if item and (refused := ctx.access.blocked(providers)):
            withheld += 1
            blocked.update(refused)
            continue
        if item.get("percentile") is None:
            unranked += 1
            continue
        if (
            a.min_percentile is not None and item["percentile"] <= a.min_percentile
        ) or (a.max_percentile is not None and item["percentile"] >= a.max_percentile):
            continue
        ranked.append((item["percentile"], row, item, providers))
    ranked.sort(key=lambda x: -x[0])
    rows = []
    for _, row, item, providers in ranked[: a.limit]:
        rows.append(
            Data(
                dict(
                    symbol=row["symbol"],
                    name=row["name"],
                    kind=row["kind"],
                    iv_percent=100 * item["iv"] if item.get("iv") is not None else None,
                    iv_percentile=item["percentile"],
                    iv_rank=item.get("rank"),
                    observations=item.get("observations"),
                    first=item.get("first"),
                    latest=item.get("last"),
                    status=item.get("status"),
                    method=(item.get("series") or {}).get("method"),
                    provider=(item.get("series") or {}).get("provider"),
                ),
                providers,
            )
        )
    return dict(
        lookback=a.lookback,
        matching=len(ranked),
        monitored=len(found["rows"]),
        without_enough_history=unranked,
        withheld=dict(
            instruments=withheld,
            explanation=policy.explanation(sorted(blocked))
            + " They were left out of the filter and the ranking.",
        )
        if withheld
        else None,
        # Every row names its own providers, so an empty list discloses nothing.
        instruments=Data(rows, ()),
        page="/options",
        definitions=dict(
            iv_percentile="Share of daily observations in the lookback at or below the latest value, midpoint for ties",
            iv_rank="Position between the lookback low and high",
        ),
        warnings=[
            "Methods differ by provider and tenor, so IV levels are not comparable across every row. A status other than ok means the ranking uses incomplete history."
        ],
    )


class OptionsChain(Arguments):
    symbol: str = Field(
        max_length=30,
        description="CL or another futures root, BTC or ETH, or an equity or ETF symbol",
    )
    kind: Literal["futures", "crypto", "equity"]
    expiry: Day | None = Field(None, description="Default: the nearest stored expiry")
    strikes: int = Field(
        15, ge=1, le=60, description="Strikes closest to the underlying price"
    )


@tool(
    "Latest stored option chain snapshot: quotes, implied volatility, Greeks, volume and open interest per strike, and totals per expiry. Stored data, not a live quote.",
    OptionsChain,
    timeout=60,
)
async def get_options_chain(ctx, a):
    providers = ("deribit",) if a.kind == "crypto" else ("ibkr",)
    ctx.permit(providers)
    found = await ctx.worker.run(
        "options_chain",
        timeout=50,
        kind=a.kind,
        symbol=a.symbol,
        expiry=a.expiry,
        strikes=a.strikes,
    )
    contracts = found.pop("contracts")
    columns = (
        [
            c
            for c in contracts[0]
            if c not in ("captured_at", "expiry", "underlying_price")
        ]
        if contracts
        else []
    )
    return dict(
        kind=a.kind,
        chain=Data(
            dict(
                found,
                columns=columns,
                contracts=[[c[k] for k in columns] for c in contracts],
            ),
            providers,
        ),
        units=dict(
            iv="provider units: IBKR as a fraction, Deribit in percent",
            open_interest="contracts",
        ),
        warnings=["Missing quotes are null, not zero. Check captured_at."],
    )


class MarketSignals(Arguments):
    limit: int = Field(15, ge=1, le=50)
    query: str = Field(
        "",
        max_length=80,
        description="Only signals whose headline or series contains this text",
    )


@tool(
    "Highest-ranked derived market signals: unusual changes, percentiles and surprises across datasets, with their source and period.",
    MarketSignals,
)
async def get_market_signals(ctx, a):
    found = await ctx.core.get(
        "/api/market-signals/ranked", {"limit": 100 if a.query else a.limit}
    )
    rows = [
        r
        for r in found["items"]
        if a.query.casefold()
        in f"{r['headline']} {r['series'].get('title')}".casefold()
    ][: a.limit]
    keep = (
        "rank",
        "headline",
        "tier",
        "period",
        "value",
        "unit",
        "frequency",
        "change",
        "pct_change",
        "previous_period",
        "percentile",
        "anomaly_z",
        "significance",
        "direction",
        "direction_rationale",
        "confidence",
    )
    return dict(
        as_of=found["as_of"],
        total=found["total"],
        signals=[
            Data(
                {k: r.get(k) for k in keep}
                | dict(
                    series_id=str(r["series"].get("key", "")).replace(
                        "catalog:", "energy:"
                    ),
                    source=r["series"]["source"],
                ),
                policy.label_providers(r["series"]["source"]),
                dict(
                    rank=r["rank"],
                    title=r["series"].get("title"),
                    source=r["series"]["source"],
                    period=r["period"],
                ),
            )
            for r in rows
        ],
        warnings=["Signals are statistical observations, not trade recommendations."],
    )


class EconomicCalendar(Arguments):
    kind: Literal["energy", "macro", "all"] = "all"
    limit: int = Field(15, ge=1, le=50)
    include_recent: bool = Field(
        True, description="Include recent releases with actual and previous values"
    )


@tool(
    "Upcoming and recent energy and macroeconomic releases: scheduled time (UTC), status, expected, actual and previous values.",
    EconomicCalendar,
)
async def get_economic_calendar(ctx, a):
    result = dict(as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if a.kind in ("energy", "all"):
        found = await ctx.core.get("/api/events/upcoming", {"limit": a.limit})
        result["energy"] = [
            dict(
                title=e["title"],
                reference_period=e["reference_period"],
                scheduled_at=e["scheduled_at"],
                schedule_basis=e["schedule_basis"],
                status=e["display_status"],
                source=e["source"],
                metrics=Data(
                    [
                        {
                            k: m.get(k)
                            for k in (
                                "label",
                                "units",
                                "basis",
                                "expected",
                                "expected_source",
                                "actual",
                                "previous",
                            )
                        }
                        for m in e["metrics"]
                        if m.get("expected") is not None or m.get("actual") is not None
                    ],
                    policy.label_providers(e["source"]),
                ),
            )
            for e in found["events"]
        ]
    if a.kind in ("macro", "all"):
        found = await ctx.core.get("/api/macro/calendar")
        now, rows = today().isoformat(), []
        for r in found["releases"]:
            about = found["events"].get(r["event"], {})
            if r["date"] < now and not a.include_recent:
                continue
            values = {
                k: r[k]
                for k in ("actual", "previous", "consensus")
                if r.get(k) is not None
            }
            rows.append(
                dict(
                    name=about.get("name") or r["event"],
                    country=about.get("country"),
                    importance=about.get("importance"),
                    unit=about.get("unit"),
                    scheduled_at=r["scheduled_at"],
                    reference=r["reference"],
                    tentative=r["tentative"],
                    source=r["source"],
                    **(dict(values=Data(values, (policy.MIXED,))) if values else {}),
                )
            )
        result["macro"] = rows[: a.limit * (2 if a.include_recent else 1)]
        result["macro_unavailable"] = found.get("unavailable")
        result["macro_updated_at"] = found.get("updated_at")
    return result

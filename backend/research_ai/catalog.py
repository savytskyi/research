"""One view of every dataset: curated descriptions, database tables, published series, plugins and collector state."""

import asyncio
from functools import lru_cache
import json
import re

from backend.common.paths import CHECKOUT
from backend.research_ai import policy
from backend.research_ai.runner import Cache, ToolError
from backend.research_ai.sql_guard import approval

PROBLEMS = {"failed", "partial", "stale", "provider_unavailable", "overdue"}
SYNONYMS = {
    "btc": "bitcoin btc",
    "bitcoin": "bitcoin btc",
    "eth": "ethereum eth",
    "gas": "gas",
    "natgas": "natural gas",
    "wti": "wti crude cl",
    "orderbook": "order book",
    "vol": "volatility",
    "iv": "implied volatility",
    "cot": "cot commitments traders positioning",
    "inventories": "inventories stocks storage",
    "stocks": "stocks inventories",
    "hormuz": "hormuz maritime",
}


@lru_cache(maxsize=1)
def config():
    return json.loads((CHECKOUT / "config/research_catalog.json").read_text())


def words(text):
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def expand(query):
    return [
        words(SYNONYMS.get(word, word))
        for word in re.findall(r"[a-z0-9]+", query.lower())
    ]


def score(groups, name, text):
    """Query words found, weighted towards the name. Zero unless most of the words match."""
    strong, weak = words(name), words(text)
    hits = [2 if g & strong else 1 if g & weak else 0 for g in groups]
    found = sum(h > 0 for h in hits)
    return sum(hits) if groups and found >= max(1, len(groups) * 0.6) else 0


class Catalog:
    def __init__(self, core, worker):
        self.core, self.worker, self.cache = core, worker, Cache()

    @property
    def rules(self):
        return config()["tables"]

    async def inventory(self):
        return await self.cache.get(
            "inventory",
            1800,
            lambda: self.worker.run("inventory", timeout=60, rules=self.rules),
        )

    async def sources(self):
        return await self.cache.get(
            "sources", 120, lambda: self.core.get("/api/data-sources")
        )

    async def crypto_listings(self):
        found = await self.cache.get(
            "crypto-listings",
            600,
            lambda: self.core.get("/api/crypto/depth-aggregate", {"view": "catalog"}),
        )
        return found["listings"]

    async def cot(self):
        return (
            await self.cache.get("cot", 3600, lambda: self.core.get("/api/cot/catalog"))
        )["instruments"]

    async def plugins(self):
        """Research contributions of installed, enabled plugins, straight from their manifests."""
        try:
            found = await self.cache.get(
                "plugins",
                30,
                lambda: self.core.get("/api/plugins/v1/registry", timeout=10),
            )
        except ToolError:
            return []
        return [p for p in found.get("plugins", []) if p.get("aiResearch")]

    async def curated(self):
        entries = [dict(item, kind="dataset") for item in config()["datasets"]]
        for plugin in await self.plugins():
            for item in plugin["aiResearch"].get("datasets", []):
                entries.append(
                    dict(
                        item,
                        id=f"{plugin['id']}/{item['id']}",
                        kind="plugin dataset",
                        plugin=plugin["name"],
                        providers=item.get("providers") or [policy.MIXED],
                        tools=[
                            plugin_tool_name(plugin["id"], t)
                            for t in item.get("tools", [])
                        ],
                    )
                )
        return entries

    async def search(self, query, domain=None, limit=15):
        groups = expand(query)
        inventory, curated, states = await asyncio.gather(
            self.optional(self.inventory()),
            self.curated(),
            self.optional(self.sources()),
        )
        known = {t["name"]: t for t in (inventory or {}).get("tables", [])}
        found = []
        for item in curated:
            if domain and item.get("domain") != domain:
                continue
            value = (
                score(
                    groups,
                    f"{item['name']} {item['id']} {item.get('domain')}",
                    f"{item['description']} {item.get('keywords', '')}",
                )
                + 1
            )
            if not groups or value > 1:
                found.append((value + 3, self.summary(item, known, states)))
        for view in config()["views"]:
            if groups and (not domain or view["domain"] == domain):
                if value := score(groups, view["title"], view["id"]):
                    found.append(
                        (
                            value,
                            dict(
                                id=f"view:{view['id']}",
                                name=view["title"],
                                kind="research view",
                                domain=view["domain"],
                                tools=["get_research_view"],
                            ),
                        )
                    )
        for name, table in known.items():
            rule = approval(name.casefold(), self.rules)
            if not groups or (domain and rule.get("domain") != domain):
                continue
            about = rule.get("about") or table.get("comment") or ""
            if value := score(groups, name.replace("_", " "), about):
                found.append(
                    (
                        value - 1,
                        dict(
                            id=name,
                            name=about or name,
                            kind="table",
                            domain=rule.get("domain"),
                            rows=table["rows"],
                            tools=[
                                "query_dataset",
                                "aggregate_data",
                                "execute_readonly_sql",
                            ],
                        ),
                    )
                )
        series = (
            await self.optional(self.series(query, limit))
            if query and domain in (None, "energy", "macro")
            else []
        )
        if not found and not series and groups:
            # An empty answer reads as "no such data", so widen the search before giving up.
            wider = await self.search(query if domain else "", None, limit)
            wider.setdefault(
                "note",
                f"Nothing in the domain {domain} matched. These matches are from every domain."
                if domain
                else "No name matched these words. These are the main datasets. The data may exist under another name.",
            )
            return wider
        found.sort(key=lambda pair: -pair[0])
        return dict(
            datasets=[entry for _, entry in found[:limit]],
            series=series or [],
            total_matches=len(found),
            database_problems=(inventory or {}).get("problems", {}),
        )

    async def series(self, query, limit=20):
        """Charts search every word. Drop the least specific words until something matches."""
        parts = query.split()
        while parts:
            found = (
                await self.core.get(
                    "/api/charts/datasets",
                    {"q": " ".join(parts), "limit": min(limit, 50)},
                )
            )["datasets"]
            if found:
                return [
                    {
                        k: item.get(k)
                        for k in ("id", "title", "source", "unit", "frequency")
                    }
                    for item in found
                ]
            parts = parts[:-1]
        return []

    @staticmethod
    async def optional(awaitable):
        try:
            return await awaitable
        except ToolError:
            return None

    def summary(self, item, known, states):
        return dict(
            id=item["id"],
            name=item["name"],
            kind=item["kind"],
            domain=item.get("domain"),
            description=item["description"],
            frequency=item.get("frequency"),
            tools=item.get("tools", []),
            **self.state(item, known, states),
        )

    def state(self, item, known, states):
        """configured, available, empty, stale or unavailable, from collector state and table metadata."""
        rows = {row["id"]: row for row in (states or {}).get("sources", [])}
        sources = [rows[s] for s in item.get("sources", []) if s in rows]
        tables = [known[t] for t in item.get("tables", []) if t in known]
        health = {s["id"]: s["health"] for s in sources}
        result = dict(collectors=health) if health else {}
        latest = [
            s["freshness"]["data_through"]
            for s in sources
            if (s.get("freshness") or {}).get("data_through")
        ]
        if latest:
            result["data_through"] = max(latest)
        if item.get("tables") and not tables and known:
            status = "configured" if sources else "unavailable"
        elif tables and all(t["rows"] == 0 for t in tables):
            status = "empty"
        elif sources and all(
            h in ("disabled", "access_restricted") for h in health.values()
        ):
            status = "unavailable" if not tables else "stale"
        elif any(
            (s.get("freshness") or {}).get("data_through_stale")
            or s["health"] in PROBLEMS
            for s in sources
        ):
            status = (
                "stale"
                if all(s["health"] in PROBLEMS for s in sources)
                else "available, some collectors have problems"
            )
        else:
            status = "available"
        return dict(result, status=status)

    async def describe(self, name, access):
        curated = {item["id"]: item for item in await self.curated()}
        inventory, states = await asyncio.gather(
            self.optional(self.inventory()), self.optional(self.sources())
        )
        known = {t["name"]: t for t in (inventory or {}).get("tables", [])}
        if item := curated.get(name):
            return dict(
                self.summary(item, known, states),
                storage="Parquet archive"
                if not item.get("tables")
                and item.get("domain") in ("crypto", "market-depth")
                else "plugin data"
                if item["kind"] == "plugin dataset"
                else "DuckDB tables",
                tables=[
                    self.table(known[t]) for t in item.get("tables", []) if t in known
                ],
                views=[f"view:{v}" for v in item.get("views", [])],
                notes=item.get("notes", []),
                units=item.get("units"),
                columns=item.get("columns"),
                collectors_detail=[
                    self.source(s)
                    for s in (states or {}).get("sources", [])
                    if s["id"] in item.get("sources", [])
                ],
                licensing=policy.describe(item["providers"], access),
                page=item.get("page"),
            )
        if name.startswith("view:"):
            view = self.view(name[5:])
            return dict(
                id=name,
                kind="research view",
                description=view["title"],
                domain=view["domain"],
                parameters=view.get("params", {}),
                page=view.get("page"),
                licensing=policy.describe(view["providers"], access),
            )
        full = name if name.count(".") == 2 else name.replace(".", ".main.", 1)
        if table := known.get(full):
            rule = approval(full.casefold(), self.rules)
            return dict(
                id=full,
                kind="table",
                description=rule.get("about") or table.get("comment"),
                domain=rule.get("domain"),
                storage="DuckDB table or view",
                **self.table(table),
                time_column=rule.get("time"),
                licensing=policy.describe(rule["providers"], access),
            )
        raise ToolError("invalid", f"Unknown dataset {name}. Use search_datasets.")

    @staticmethod
    def table(table):
        return dict(
            table=table["name"],
            estimated_rows=table["rows"],
            columns=[dict(name=c, type=t) for c, t in table["columns"]][:120],
        )

    @staticmethod
    def source(row):
        fresh, data = row.get("freshness") or {}, row.get("data") or {}
        return dict(
            id=row["id"],
            name=row["name"],
            publisher=row.get("publisher"),
            health=row["health"],
            release=row.get("release"),
            latest_observation=row.get("latest_observation"),
            data_through=fresh.get("data_through"),
            data_through_stale=fresh.get("data_through_stale"),
            last_updated=fresh.get("last_updated"),
            last_success=row.get("last_success"),
            first=data.get("first"),
            records=data.get("records"),
            series=data.get("series"),
            stale_series=data.get("stale_series"),
            incomplete_series=data.get("incomplete_series"),
            coverage_share=data.get("coverage_share"),
        )

    @staticmethod
    def view(name):
        for view in config()["views"]:
            if view["id"] == name:
                return view
        raise ToolError(
            "invalid",
            f"Unknown view {name}. Available: {', '.join(v['id'] for v in config()['views'])}",
        )


def plugin_tool_name(plugin, tool):
    return f"plugin_{plugin.rsplit('.', 1)[-1]}_{tool}".replace("-", "_")[:64]

"""Time series of any domain under one ID scheme, read through the services the dashboard already uses."""

import asyncio
from dataclasses import dataclass, field

from backend.research_ai import policy
from backend.research_ai.runner import ToolError

SCHEMES = (
    "energy:<id> from search_datasets; futures:<product> (CL, BZ, HO, RB, NG, HG, GC, SI, ZC, ZW, ZS); equity:<symbol> "
    "(stocks, ETFs, indices); crypto:<exchange>:<spot|perp>:<symbol>; cot:<market>[:field] (default field managedNet)"
)
FUTURES_UNITS = {
    "CL": "USD/bbl",
    "BZ": "USD/bbl",
    "MCL": "USD/bbl",
    "HO": "USD/gal",
    "RB": "USD/gal",
    "NG": "USD/MMBtu",
    "HG": "USD/lb",
    "GC": "USD/oz",
    "SI": "USD/oz",
    "ZC": "US cents/bu",
    "ZW": "US cents/bu",
    "ZS": "US cents/bu",
}


@dataclass
class Series:
    id: str
    title: str
    unit: str | None
    frequency: str
    providers: tuple
    source: str
    points: list  # [(date, value)]
    basis: str
    chain: list | None = (
        None  # [(date, index, segment)] for returns across rolls and gaps
    )
    warnings: list = field(default_factory=list)
    updated: str | None = None
    timezone: str = "UTC date"

    @property
    def market(self):
        return self.chain is not None

    def identity(self):
        observed = [d for d, v in self.points if v is not None]
        return dict(
            id=self.id,
            title=self.title,
            unit=self.unit,
            frequency=self.frequency,
            source=self.source,
            basis=self.basis,
            dates=self.timezone,
            observations=len(observed),
            first=observed[0] if observed else None,
            latest=observed[-1] if observed else None,
            updated=self.updated,
            warnings=self.warnings,
        )


class Reader:
    def __init__(self, catalog):
        self.catalog = catalog
        self.core, self.worker, self.cache = catalog.core, catalog.worker, catalog.cache

    async def load_all(self, names):
        return await asyncio.gather(*(self.load(name) for name in names))

    async def load(self, name):
        kind, _, rest = name.partition(":")
        if not rest or kind not in ("energy", "futures", "equity", "crypto", "cot"):
            raise ToolError("invalid", f"Unknown series ID {name!r}. Use {SCHEMES}")
        return await self.cache.get(
            f"series:{name}", 300, lambda: getattr(self, kind)(name, rest)
        )

    async def energy(self, name, rest):
        found = await self.core.get(f"/api/energy/series/{rest}")
        meta = found["meta"]
        warnings = [
            w if isinstance(w, str) else w.get("detail") or w.get("code")
            for w in found.get("warnings") or []
        ]
        if limitation := (meta.get("metadata") or {}).get("limitation"):
            warnings.append(limitation)
        return Series(
            id=name,
            title=meta.get("title")
            or meta.get("name")
            or meta["dataset"].replace("_", " "),
            unit=meta.get("unit")
            or ((meta.get("provenance") or {}).get("normalization") or {}).get(
                "target_unit"
            ),
            frequency=meta["frequency"],
            providers=policy.label_providers(meta["source"]),
            source=f"{meta['source']} {meta.get('source_series_id') or ''}".strip(),
            points=[(str(p["date"])[:10], p["value"]) for p in found["points"]],
            basis=f"{meta['dataset']}, country {meta.get('country')}, scope {meta.get('scope')}",
            warnings=[str(w) for w in warnings if w][-10:],
            updated=meta.get("last_success_at"),
        )

    async def cot(self, name, rest):
        market, _, column = rest.partition(":")
        column = column or "managedNet"
        found = await self.core.get(f"/api/cot/{market}")
        points, meta = found["points"], found["meta"]
        if not points or column not in points[-1]:
            fields = [
                k
                for k, v in (points or [{}])[-1].items()
                if isinstance(v, (int, float))
            ]
            raise ToolError(
                "invalid", f"No field {column}. Available: {', '.join(fields)}"
            )
        percent = column.endswith("PctOi")
        return Series(
            id=name,
            title=f"{meta['name']} {column}",
            unit="% of open interest"
            if percent
            else "standard deviations"
            if column.endswith("Z3y")
            else "contracts",
            frequency="weekly",
            providers=policy.label_providers(meta["source"]),
            source=f"{meta['source']} Commitments of Traders",
            points=[(p["date"], p.get(column)) for p in points],
            basis=f"{meta.get('report') or 'futures only'}, {meta['marketName']}. Positions as of the report date, usually a Tuesday, normally released on Friday.",
        )

    async def _market(self, name, title, unit):
        found = await self.worker.run("market_series", timeout=45, instrument=name)
        return Series(
            id=name,
            title=title,
            unit=unit,
            frequency="daily",
            providers=tuple(found["providers"]),
            source=", ".join(found["providers"]).upper(),
            points=[tuple(p) for p in found["prices"]],
            chain=[tuple(p) for p in found["chain"]],
            basis=found["basis"],
            timezone=found["calendar"],
        )

    async def futures(self, name, rest):
        product = rest.split(":")[0].upper()
        return await self._market(
            f"futures:{product}",
            f"{product} front-month futures",
            FUTURES_UNITS.get(product),
        )

    async def equity(self, name, rest):
        inventory = await self.catalog.optional(self.catalog.inventory()) or {}
        item = next(
            (
                i
                for i in inventory.get("equities", [])
                if rest.casefold() in (i["id"].casefold(), i["symbol"].casefold())
            ),
            {},
        )
        return await self._market(
            name,
            f"{item.get('symbol', rest)} {item.get('name') or ''}".strip(),
            item.get("currency"),
        )

    async def crypto(self, name, rest):
        return await self._market(name, rest, "quote currency")

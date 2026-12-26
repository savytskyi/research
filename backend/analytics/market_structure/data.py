"""Read-only inputs for Market Structure.

* Published pricing artifacts (data/derived/pricing/index.json and its content-addressed files, checksums verified):
  the canonical listed-contract dashboard (pricing/contracts.py), EIA spot spreads and EIA archival rank series.
* Fundamentals from the existing engines: Inventory Intelligence (seasonal readings), the energy catalog
  (weekly histories for the evidence tests) and Supply & Demand Intelligence (STEO implied balance).

Nothing is written. Missing artifacts are reported as unavailable, never filled.
"""

import hashlib
import json
from pathlib import Path
import re

PRICING_DIR = "data/derived/pricing"
FILE = re.compile(r"^[a-z0-9_]+-[a-f0-9]{64}\.json$")


class PricingUnavailable(Exception):
    pass


class Pricing:
    """Checksum-verified access to the published pricing index and its datasets."""

    def __init__(self, root):
        self.directory = Path(root) / PRICING_DIR
        try:
            self.index = json.loads((self.directory / "index.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError) as error:
            raise PricingUnavailable(
                f"pricing index unavailable ({error}); run python -m backend.markets.pricing.sync"
            )
        self.entries = {e["id"]: e for e in self.index.get("series", [])}
        self.cache = {}

    def _read(self, entry):
        if not FILE.match(entry["file"]):
            raise PricingUnavailable(f"unexpected pricing file name {entry['file']}")
        content = (self.directory / entry["file"]).read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != entry["sha256"] or not entry["file"].endswith(f"-{digest}.json"):
            raise PricingUnavailable(f"pricing checksum mismatch for {entry['file']}")
        return json.loads(content)

    def series(self, sid):
        """(metadata, points) of a published EIA series; points are {date, value}. None when not published."""
        if sid not in self.cache:
            entry = self.entries.get(sid)
            if not entry:
                self.cache[sid] = None
            else:
                payload = self._read(entry)
                meta = {
                    k: v
                    for k, v in payload.items()
                    if k not in ("points", "seasonality")
                }
                self.cache[sid] = (
                    meta,
                    [dict(date=p["date"], value=p["value"]) for p in payload["points"]],
                )
        return self.cache[sid]

    def payload(self, sid):
        """The full published payload of a series (every point field kept), or None when not published."""
        entry = self.entries.get(sid)
        return self._read(entry) if entry else None

    def contracts(self):
        if "contracts" not in self.cache:
            entry = self.index.get("curves", {}).get("contracts")
            self.cache["contracts"] = self._read(entry) if entry else None
        return self.cache["contracts"]

    def derived_difference(self, first, second):
        """Same-date difference of two published rank series (M1 − M2); dates missing either leg are dropped."""
        a, b = self.series(first), self.series(second)
        if not a or not b:
            return None
        other = {p["date"]: p["value"] for p in b[1] if p["value"] is not None}
        points = [
            dict(date=p["date"], value=p["value"] - other[p["date"]])
            for p in a[1]
            if p["value"] is not None and p["date"] in other
        ]
        meta = dict(
            id=f"{first}-{second}",
            name=f"{a[0]['name']} minus {b[0]['name']}",
            unit=a[0]["unit"],
            archival=a[0].get("archival", False),
            sourceCode=f"{a[0].get('sourceCode')} − {b[0].get('sourceCode')}",
            sourceUrl=a[0].get("sourceUrl"),
            formula=f"{first} − {second} on the same date",
            status=a[0].get("status"),
            latestDate=points[-1]["date"] if points else None,
        )
        return meta, points


def inventory_overview(root):
    """Inventory Intelligence overview (current view), or (None, reason)."""
    try:
        from backend.analytics.inventory_intel import api as inventory

        return inventory.handle("overview", {}, root=root), None
    except Exception as error:  # the engine reports its own 503s; any failure leaves the rows unavailable
        return None, f"Inventory Intelligence unavailable: {error}"


def supply_demand_signals(root):
    try:
        from backend.analytics.supply_demand import api as supply_demand

        return supply_demand.handle("signals", {}, root=root), None
    except Exception as error:
        return None, f"Supply & Demand Intelligence unavailable: {error}"


class WeeklyHistory:
    """Weekly EIA series from the energy catalog (current values; this screen has no point-in-time view)."""

    def __init__(self, root, inventory_inputs=None):
        from backend.analytics.inventory_intel.data import Catalog, Events

        self.cache = {}
        self.problem = None
        if inventory_inputs is not None:
            self.catalog = inventory_inputs.catalog
            self.read = lambda sid: inventory_inputs.series("EIA", sid)
            return
        events = Events(root)
        try:
            self.catalog = Catalog(root)
        except Exception as error:
            self.catalog, self.problem = None, f"energy catalog unavailable: {error}"
        self.read = lambda sid: self.catalog.series("EIA", sid, events)

    def series(self, sid):
        if sid not in self.cache:
            data = self.read(sid) if self.catalog else None
            self.cache[sid] = (
                None
                if not data
                else dict(
                    title=data.title,
                    unit=data.unit,
                    source_url=data.source_url,
                    link=None,
                    points=[
                        dict(date=o.period, value=o.value, released_at=o.released_at)
                        for o in data.points
                    ],
                )
            )
        return self.cache[sid]

    def close(self):
        if self.catalog:
            self.catalog.close()

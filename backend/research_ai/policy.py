"""Which provider data may leave this installation.

Local use is unrestricted. An external channel (a hosted model or an MCP client not marked local) receives values only
from providers whose terms were verified to permit it (config/data_providers.json) or that the operator allowed.
Coverage, freshness and collection status describe the installation itself and are not provider data.
"""

from dataclasses import dataclass, field
from functools import lru_cache
import json

from backend.common.paths import CHECKOUT

LOCAL, EXTERNAL = "local", "external"
PERMITTED = "VERIFIED_PERMITTED"
MIXED = "mixed"

# Labels used by the energy catalog and API responses that differ from config/data_sources.json.
LABELS = {
    "IBKR": ["ibkr"],
    "FRED": ["fred"],
    "STEO": ["eia"],
    "EIA": ["eia"],
    "CFTC": ["cftc"],
    "ICE": ["ice"],
    "OPEC": ["opec"],
    "Pricing": ["eia"],
    "UN Comtrade": ["comtrade"],
    "Eurostat": ["eurostat"],
    "Federal Reserve Board": ["fed"],
    "U.S. Treasury": ["us_treasury"],
    "New York Fed": ["nyfed"],
}


@lru_cache(maxsize=1)
def providers():
    return json.loads((CHECKOUT / "config/data_providers.json").read_text())


@lru_cache(maxsize=1)
def source_providers():
    """Collector ID -> provider IDs."""
    rows = json.loads((CHECKOUT / "config/data_sources.json").read_text())["sources"]
    return {row["id"]: tuple(row.get("access_providers") or ()) for row in rows}


@lru_cache(maxsize=1)
def _labels():
    rows = json.loads((CHECKOUT / "config/data_sources.json").read_text())["sources"]
    found = {}
    for row in rows:
        for label in row.get("catalog") or ():
            found.setdefault(label, set()).update(row.get("access_providers") or ())
    found.update({name: set(ids) for name, ids in LABELS.items()})
    return {name.casefold(): tuple(sorted(ids)) for name, ids in found.items()}


def label_providers(label):
    """Providers behind a catalog source label. An unknown label stays unverified."""
    if label in providers():
        return (label,)
    return _labels().get(str(label or "").casefold()) or (MIXED,)


@dataclass(frozen=True)
class Data:
    """Provider values inside a tool result. ``public`` is what remains when the values are withheld.

    An empty ``providers`` states that the value holds no provider data. An unidentified provider is ``MIXED``.
    """

    value: object
    providers: tuple
    public: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Policy:
    channel: str = LOCAL
    allowed: frozenset = frozenset()

    def blocked(self, ids):
        if self.channel == LOCAL:
            return []
        known = providers()
        return sorted(
            i
            for i in set(ids)
            if i not in self.allowed
            and (known.get(i) or {}).get("classification") != PERMITTED
        )

    def record(self):
        """What a stored answer keeps about its access. See ``covers``."""
        return dict(channel=self.channel, allowed=sorted(self.allowed))

    def covers(self, record):
        """Whether this client may receive everything a client with the recorded access could. No record means unknown."""
        if self.channel == LOCAL:
            return True
        return (
            record is not None
            and record["channel"] != LOCAL
            and not self.blocked(record["allowed"])
        )

    def apply(self, value, withheld=None):
        """Replace every ``Data`` with its value, or with its public part and the reason."""
        withheld = set() if withheld is None else withheld

        def walk(node):
            if isinstance(node, Data):
                blocked = self.blocked(node.providers)
                if not blocked:
                    return walk(node.value)
                withheld.update(blocked)
                return {**node.public, "withheld": True, "providers": blocked}
            if isinstance(node, dict):
                return {key: walk(item) for key, item in node.items()}
            if isinstance(node, (list, tuple)):
                return [walk(item) for item in node]
            return node

        return walk(value), sorted(withheld)


def describe(ids, policy=None):
    """Terms summary for dataset metadata."""
    known = providers()
    rows = []
    for i in sorted(set(ids)):
        row = known.get(i)
        rows.append(
            {
                "id": i,
                "name": row["name"] if row else "Several or unidentified providers",
                "classification": row["classification"] if row else "UNKNOWN",
                "note": (row or {}).get("license_note"),
                "terms": (row or {}).get("terms"),
            }
        )
    result = {"providers": rows}
    if policy:
        blocked = policy.blocked(ids)
        result["values_available_to_this_client"] = not blocked
        if blocked:
            result["withheld_providers"] = blocked
    return result


def explanation(withheld):
    return (
        "Values from these providers were withheld from this client because their terms were not verified to permit "
        f"external disclosure: {', '.join(withheld)}. The data exists on this installation. Say that it was withheld; "
        "it is not missing or zero. The operator controls this under AI Research settings."
    )

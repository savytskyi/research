"""Canonical driver vocabulary (driver_vocabulary.json): registry slugs and the Hermes driver ids that map onto them.

Every module refers to registry drivers by slug, never by display name, so a renamed driver keeps its links.
"""

import json
from pathlib import Path

PATH = Path(__file__).with_name("driver_vocabulary.json")
_DATA = json.loads(PATH.read_text(encoding="utf-8"))

REGISTRY = tuple(_DATA["registry"])
SLUGS = frozenset(d["slug"] for d in REGISTRY)
NAMES = {d["slug"]: d["name"] for d in REGISTRY}
# Hermes driver id -> registry slugs it links to (empty: known to Hermes, linked by keyword rules / review only).
HERMES = {hid: tuple(slugs) for hid, slugs in _DATA["hermes"].items()}

_unknown = {s for slugs in HERMES.values() for s in slugs} - SLUGS
if _unknown or len(SLUGS) != len(REGISTRY):
    raise ValueError(
        f"driver_vocabulary.json is inconsistent: unknown or duplicate slugs {sorted(_unknown)}"
    )


def driver_ids(db):
    """{slug: drivers.id} for the registry drivers present in this database."""
    return {
        r[0]: r[1]
        for r in db.execute("SELECT slug, id FROM drivers WHERE slug IS NOT NULL")
    }


def check_hermes_config(config):
    """Compare a Hermes market_intel_config.json (dict) with the vocabulary. Returns {unknown, unused, linked}."""
    ids = [d.get("id") for d in config.get("drivers") or [] if isinstance(d, dict)]
    return {
        "unknown": sorted(
            set(ids) - set(HERMES)
        ),  # Hermes emits these; the importer has never heard of them
        "unused": sorted(
            set(HERMES) - set(ids)
        ),  # vocabulary entries Hermes no longer emits
        "linked": sorted(
            h for h in ids if HERMES.get(h)
        ),  # Hermes ids that link to a registry driver
    }

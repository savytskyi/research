"""Test access to the published energy catalog (energy/catalog.py): the latest generation as one legacy-shaped
catalog dict, and verified series histories (formerly data/energy/current.json and data/energy/objects/<sha>.json)."""

from backend.markets.energy.catalog import Catalog
from backend.markets.energy.publish import catalog_document


def catalog(root, generation=None, **kw):
    return catalog_document(root, generation, **kw)


def history(root, item):
    """The verified history payload {meta, points, warnings, ...} of a catalog item, at the item's generation."""
    with Catalog(root).at(item.get("generation")) as view:
        return view.history(item["id"])[0]

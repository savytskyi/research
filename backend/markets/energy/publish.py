"""Publish an energy generation and materialize its catalog document."""

from .generation import publish as publish_generation


def publish(store, *, sources=None, today=None):
    """Publish a catalog generation into fundamentals.duckdb (energy/generation.py) and return it in the shape the
    legacy file publication returned (schema_version, generation, published_at, countries, series, sync_runs,
    source_health): for callers that want the whole catalog at once (tests, maintenance). energy/sync.py calls
    energy.generation.publish directly and never materializes the catalog."""
    summary = publish_generation(store, sources=sources, today=today)
    return catalog_document(store.root, summary["generation"])


def catalog_document(root, generation=None, *, public=None):
    """A published generation as one legacy-shaped catalog dict (all series unless ``public`` selects)."""
    from .catalog import Catalog

    with Catalog(root).at(generation) as view:
        return view.document(public=public)

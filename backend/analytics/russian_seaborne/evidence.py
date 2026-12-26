"""Russian seaborne evidence: its own copy of the AIS evidence tables, separate from tanker activity's.

Formerly data/raw/russian_seaborne/evidence.sqlite. Now the DuckDB schema ``russian_seaborne`` of physical.duckdb
(storage/schema/physical/russian_seaborne): raw, reception, sanctions (shared tanker_activity code), import_files,
imports (resumable backfill) and norwegian_transit. Tanker activity's tables stay in schema ``main``; the handle sets
search_path to ``russian_seaborne`` alone, so no unqualified name can resolve to them.
"""

from backend.analytics.tanker_activity.core import Evidence
from backend.storage.path_io import storage_root

SCHEMA = "russian_seaborne"
DATASET = "russian_seaborne"  # storage route -> physical database (config/storage.json)


def database(path):
    """Evidence handle for the application root of ``path``: a root directory, or the legacy
    ``<root>/data/raw/russian_seaborne/evidence.sqlite`` (never opened; see storage.path_io.storage_root)."""
    return Evidence(storage_root(path), schema=SCHEMA, dataset=DATASET)

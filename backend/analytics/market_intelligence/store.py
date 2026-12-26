"""Market Intelligence persistence on the storage layer (docs/storage.md).

Tables (DuckDB DDL in storage/schema/):
  research.duckdb    schema ``market_intelligence``: drivers, driver_events, driver_catalysts, driver_notes, scenarios,
                     scenario_*, driver_expectations, hermes_*, driver_event_reports, mi_review_queue,
                     physical_observations   (storage/schema/research/market_intelligence/)
  polymarket.duckdb  pm_events, pm_markets, pm_market_states, pm_quotes, pm_price_history(_revisions), pm_runs,
                     pm_classifications, pm_driver_mappings, polymarket_contracts   (storage/schema/polymarket/polymarket/)

Formerly one SQLite file, data/market_intelligence/market_intelligence.sqlite3. ``Store.db`` is a :class:`db.Db`
handle with the sqlite3-style interface the modules use; it holds no connection (see market_intelligence/db.py for
routing, transactions and cross-database reads). The legacy file is never read.
"""

from datetime import datetime, timezone
import os
from pathlib import Path

import backend.storage as storage

from . import vocabulary
from .db import Db, root_from_legacy_path


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DEFAULT_PATH = "data/market_intelligence/market_intelligence.sqlite3"  # legacy SQLite location (root selection only)
RESEARCH_SCHEMA = "market_intelligence"

DIRECTIONS = ("bullish", "bearish", "mixed", "uncertain")
STATUSES = (
    "expected",
    "developing",
    "partially_realized",
    "realized",
    "failed",
    "reversed",
)
EXPECTATIONS = ("increasing", "decreasing", "unchanged", "unknown")
PRICED_IN = ("unknown", "yes", "partially", "no")
CATEGORIES = ("supply", "demand", "geopolitical", "macro", "other")

# Table -> (database, DuckDB schema). Everything Polymarket collects is non-recoverable and lives in its own file.
POLYMARKET_TABLES = (
    "polymarket_contracts",
    "pm_events",
    "pm_markets",
    "pm_market_states",
    "pm_quotes",
    "pm_price_history",
    "pm_price_history_revisions",
    "pm_runs",
    "pm_classifications",
    "pm_driver_mappings",
)
RESEARCH_TABLES = (
    "driver_notes",
    "drivers",
    "driver_events",
    "driver_catalysts",
    "scenarios",
    "hermes_records",
    "hermes_rejects",
    "driver_event_reports",
    "mi_review_queue",
    "hermes_runs",
    "scenario_horizons",
    "scenario_estimates",
    "scenario_revisions",
    "driver_expectations",
    "physical_observations",
)
ROUTES = {
    **{t: ("polymarket", None) for t in POLYMARKET_TABLES},
    **{t: ("research", RESEARCH_SCHEMA) for t in RESEARCH_TABLES},
}
PRIORITIES = {"polymarket": "urgent"}

# Initial scenarios (seeded once by slug; a deactivated one is not re-created). No probabilities or price ranges.
SEED_SCENARIOS = (
    (
        "full_deescalation",
        "Full de-escalation and oil supply normalization",
        "bearish",
        "Lasting US–Iran settlement; Hormuz traffic and Gulf exports return to normal.",
    ),
    (
        "ceasefire_disrupted",
        "Ceasefire but continued physical supply disruption",
        "neutral",
        "Fighting stops, but tanker transits, insurance or damaged infrastructure keep flows below normal.",
    ),
    (
        "status_quo",
        "Continued conflict / status quo",
        "neutral",
        "No settlement and no major new escalation; current disruption persists.",
    ),
    (
        "military_escalation",
        "Military escalation",
        "bullish",
        "Wider strikes or US–Iran military action beyond the current level.",
    ),
    (
        "regional_disruption",
        "Major regional oil supply disruption",
        "bullish",
        "Large outage of Gulf production or export capacity (Hormuz closure, attacks on major facilities).",
    ),
)

# Initial driver registry: the canonical drivers of driver_vocabulary.json (slug, name, category, direction, status),
# seeded once on first open. No events, catalysts or probabilities seeded; unknown values remain unknown.
_SEED_DRIVERS = [
    (d["slug"], d["name"], d["category"], d["direction"], "expected")
    for d in vocabulary.REGISTRY
]


def default_path(root):
    """Legacy SQLite location (MARKET_INTELLIGENCE_DB or <root>/data/market_intelligence/...). Informational only: the
    storage layer never opens it; :func:`resolve_root` uses it to select an application root."""
    return Path(os.environ.get("MARKET_INTELLIGENCE_DB") or Path(root) / DEFAULT_PATH)


def resolve_root(root, path=None):
    """Application root whose storage holds the Market Intelligence tables.

    ``path`` (a constructor/``--db`` argument) or else MARKET_INTELLIGENCE_DB (set in the web server's environment)
    selects ``<root>`` only when it has the legacy layout ``<root>/data/market_intelligence/<file>``; any other path
    (a custom file name) cannot name a storage root and is ignored, so ``root`` is used.
    """
    for candidate in (path, None if path else os.environ.get("MARKET_INTELLIGENCE_DB")):
        legacy = root_from_legacy_path(candidate, DEFAULT_PATH) if candidate else None
        if legacy is None and candidate:
            # <root>/data/market_intelligence/<any name>.sqlite3: same directory, other file name
            p = Path(candidate).expanduser()
            if p.parent.parts[-2:] == ("data", "market_intelligence"):
                legacy = p.parent.parent.parent
        if legacy is not None:
            return Path(legacy)
    return Path(root) if root is not None else None


def needs_setup(root):
    """True when the registry is not seeded yet (first use: research.duckdb missing or drivers/scenarios empty).

    Accepts the application root or a legacy database path (see :func:`resolve_root`). Read endpoints open the
    databases read-only, so the API seeds once through a writable :class:`Store` when this is true. Schema changes
    need no setup: storage migrations apply them on first use."""
    root = Path(root)
    if root.suffix:  # a legacy database path: <root>/data/market_intelligence/<file>
        legacy = resolve_root(None, root)
        if legacy is None:
            raise ValueError(
                f"{root} is neither an application root nor <root>/{DEFAULT_PATH}"
            )
        root = legacy
    st = storage.for_root(root)
    if not st.database("research").path.exists():
        return True  # (a missing polymarket.duckdb needs no setup: storage creates and migrates it on first read)
    with st.read("research") as con:
        drivers, slugs, scenarios = con.execute(
            f"SELECT (SELECT COUNT(*) FROM {RESEARCH_SCHEMA}.drivers), "
            f"(SELECT COUNT(*) FROM {RESEARCH_SCHEMA}.drivers WHERE slug IS NOT NULL), "
            f"(SELECT COUNT(*) FROM {RESEARCH_SCHEMA}.scenarios WHERE slug IS NOT NULL)"
        ).fetchall()[0]
    return (
        drivers == 0
        or slugs < len(_SEED_DRIVERS)
        and slugs < drivers
        or scenarios < len(SEED_SCENARIOS)
    )


def open_db(root, readonly=False):
    """The Market Intelligence :class:`Db` of an application root (no connection is opened)."""
    return Db(
        storage.for_root(root),
        ROUTES,
        ("research", RESEARCH_SCHEMA),
        PRIORITIES,
        readonly=readonly,
    )


class Store:
    """Market Intelligence tables of one application root.

    ``path``: legacy SQLite path; it only selects the root (see :func:`resolve_root`). ``readonly``: ``db`` refuses
    writes. A writable Store seeds the driver registry and scenarios on construction (idempotent)."""

    def __init__(self, root, path=None, *, readonly=False):
        self.root = resolve_root(root, path)
        self.storage = storage.for_root(self.root)
        self.path = (
            default_path(self.root) if path is None else Path(path)
        )  # legacy location, informational
        self.db = open_db(self.root, readonly=readonly)
        if not readonly:
            with self.db:  # one research transaction (each storage connection costs tens of ms to open)
                self._seed_drivers()
                self._seed_scenarios()

    def close(self):
        """Nothing to close: no connection is held between operations (kept for callers)."""

    # ------------------------------------------------------------------ seed
    def _seed_drivers(self):
        now = _utc_now()
        with self.db:
            if self.db.execute("SELECT COUNT(*) FROM drivers").fetchone()[0] == 0:
                for slug, name, cat, direction, status in _SEED_DRIVERS:
                    self.db.execute(
                        "INSERT INTO drivers (slug, name, category, direction, status, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (slug, name, cat, direction, status, now, now),
                    )
                return
            # Drivers created without a slug (user edits, older data): the seeded drivers get their canonical slug by
            # original name.
            have = {
                r[0]
                for r in self.db.execute(
                    "SELECT slug FROM drivers WHERE slug IS NOT NULL"
                )
            }
            for slug, name, *_ in _SEED_DRIVERS:
                if slug not in have:
                    self.db.execute(
                        "UPDATE drivers SET slug = ? WHERE id = "
                        "(SELECT MIN(id) FROM drivers WHERE slug IS NULL AND name = ?)",
                        (slug, name),
                    )

    def _seed_scenarios(self):
        have = {
            r[0]
            for r in self.db.execute(
                "SELECT slug FROM scenarios WHERE slug IS NOT NULL"
            )
        }
        now = _utc_now()
        with self.db:
            for order, (slug, title, direction, description) in enumerate(
                SEED_SCENARIOS, 1
            ):
                if slug not in have:
                    self.db.execute(
                        """INSERT INTO scenarios (title, description, horizon, direction, created_at, updated_at,
                                       active, slug, sort_order, exclusive) VALUES (?,?,?,?,?,?,1,?,?,1)""",
                        (title, description, "swing", direction, now, now, slug, order),
                    )

    # ------------------------------------------------------------------ driver registry
    def get_drivers(self, direction=None, category=None):
        q = """
            SELECT d.*,
                   COUNT(c.id) AS catalyst_count,
                   COUNT(e.id) AS event_count
            FROM drivers d
            LEFT JOIN driver_catalysts c ON c.driver_id = d.id AND c.active = 1
            LEFT JOIN driver_events e ON e.driver_id = d.id
            WHERE 1=1
        """
        params = []
        if direction:
            q += " AND d.direction = ?"
            params.append(direction)
        if category:
            q += " AND d.category = ?"
            params.append(category)
        q += " GROUP BY ALL ORDER BY d.category, d.name"
        rows = self.db.execute(q, params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["catalysts"] = self._catalysts_for(d["id"])
            result.append(d)
        return result

    def get_driver(self, driver_id):
        row = self.db.execute(
            "SELECT * FROM drivers WHERE id = ?", (driver_id,)
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["catalysts"] = self._catalysts_for(driver_id)
        d["events"] = self._events_for(driver_id)
        return d

    def add_registry_driver(
        self,
        name,
        category,
        direction="uncertain",
        status="expected",
        latest_evidence=None,
        expectation="unknown",
        priced_in="unknown",
        priced_in_note=None,
    ):
        now = _utc_now()
        with self.db:
            return self.db.execute(
                """INSERT INTO drivers
                   (name, category, direction, status, latest_evidence, expectation,
                    priced_in, priced_in_note, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (
                    name,
                    category,
                    direction,
                    status,
                    latest_evidence,
                    expectation,
                    priced_in,
                    priced_in_note,
                    now,
                    now,
                ),
            ).fetchone()[0]

    def _catalysts_for(self, driver_id):
        rows = self.db.execute(
            "SELECT * FROM driver_catalysts WHERE driver_id = ? AND active = 1 ORDER BY deadline, id",
            (driver_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def _events_for(self, driver_id):
        rows = self.db.execute(
            "SELECT * FROM driver_events WHERE driver_id = ? ORDER BY occurred_at DESC",
            (driver_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_catalyst(self, driver_id, description, deadline=None, probability_pct=None):
        now = _utc_now()
        with self.db:
            return self.db.execute(
                """INSERT INTO driver_catalysts
                   (driver_id, description, deadline, probability_pct, created_at, updated_at)
                   VALUES (?,?,?,?,?,?) RETURNING id""",
                (driver_id, description, deadline, probability_pct, now, now),
            ).fetchone()[0]

    def add_event(
        self, driver_id, summary, source_url=None, occurred_at=None, verified=False
    ):
        now = _utc_now()
        with self.db:
            return self.db.execute(
                """INSERT INTO driver_events
                   (driver_id, summary, source_url, occurred_at, verified, created_at)
                   VALUES (?,?,?,?,?,?) RETURNING id""",
                (
                    driver_id,
                    summary,
                    source_url,
                    occurred_at or now,
                    1 if verified else 0,
                    now,
                ),
            ).fetchone()[0]

    # ------------------------------------------------------------------ legacy driver_notes
    def driver_notes(self, category=None, limit=50):
        q = "SELECT * FROM driver_notes"
        params = []
        if category:
            q += " WHERE category = ?"
            params.append(category)
        q += " ORDER BY noted_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.db.execute(q, params).fetchall()]

    def add_driver_note(self, category, title, body="", source_url=None, noted_at=None):
        now = _utc_now()
        with self.db:
            return self.db.execute(
                "INSERT INTO driver_notes (category, title, body, source_url, noted_at, created_at) VALUES (?,?,?,?,?,?) RETURNING id",
                (category, title, body, source_url, noted_at or now, now),
            ).fetchone()[0]

    # keep old name for test backward-compat
    def add_driver(self, category, title, body="", source_url=None, noted_at=None):
        return self.add_driver_note(
            category, title, body=body, source_url=source_url, noted_at=noted_at
        )

    def drivers(self, category=None, limit=50):
        return self.driver_notes(category=category, limit=limit)

    # ------------------------------------------------------------------ scenarios
    def scenarios(self, active_only=True):
        q = "SELECT * FROM scenarios"
        if active_only:
            q += " WHERE active = 1"
        q += " ORDER BY updated_at DESC"
        return [dict(r) for r in self.db.execute(q).fetchall()]

    def add_scenario(
        self,
        title,
        description="",
        horizon="swing",
        direction="neutral",
        probability_pct=None,
    ):
        now = _utc_now()
        with self.db:
            return self.db.execute(
                "INSERT INTO scenarios (title, description, horizon, direction, probability_pct, created_at, updated_at) VALUES (?,?,?,?,?,?,?) RETURNING id",
                (title, description, horizon, direction, probability_pct, now, now),
            ).fetchone()[0]

    # ------------------------------------------------------------------ polymarket
    def polymarket_contracts(self, category=None, limit=50):
        q = "SELECT * FROM polymarket_contracts"
        params = []
        if category:
            q += " WHERE category = ?"
            params.append(category)
        q += " ORDER BY fetched_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.db.execute(q, params).fetchall()]

    # ------------------------------------------------------------------ meta
    def status(self):
        counts = {}
        for table in (
            "drivers",
            "driver_notes",
            "scenarios",
            "polymarket_contracts",
            "pm_markets",
            "pm_runs",
        ):
            row = self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            counts[table] = row[0] if row else 0
        return counts

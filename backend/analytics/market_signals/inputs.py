"""Read-only inputs: the energy catalog, prepared pricing spreads and recorded consensus.

Nothing here writes to an upstream store. The energy catalog and the events tables live in fundamentals.duckdb
(storage layer, docs/storage.md; owned by energy/ and events/). The catalog is read on ONE read-only storage connection held
for the whole engine run, so every series and the revision watermark come from the same committed snapshot even
while a sync is ingesting other datasets. The legacy catalog.sqlite3 / events.sqlite3 files are never read.
"""

from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path

import backend.storage as storage
from backend.analytics.market_intelligence.db import configured, root_from_legacy_path
from backend.markets.energy.models import digest

from .stats import Point

CATALOG = (
    "data/energy/catalog.sqlite3"  # legacy location, cited in evidence references only
)
FUNDAMENTALS = "fundamentals"  # storage database of the catalog and the events tables
PRICING_INDEX = "data/derived/pricing/index.json"
EVENTS_DB = (
    "data/events/events.sqlite3"  # legacy location; EVENTS_DB may only select a root
)
# Report-dated weekly series: observation dates follow the report, not a fixed weekday.
IRREGULAR_WEEKLY_SOURCES = ("CFTC", "ICE")


@dataclass
class SeriesInput:
    key: str
    meta: dict
    points: list = field(default_factory=list)
    breaks: frozenset = (
        frozenset()
    )  # periods whose change vs the previous point is not comparable
    origin: str = "catalog"

    @property
    def irregular(self):
        m = self.meta
        return m["frequency"] == "weekly" and (
            m["source"] in IRREGULAR_WEEKLY_SOURCES
            and (m.get("scope") or "").startswith("market:")
            or m["source"] == "BakerHughes"
            and m["source_series_id"].startswith("us_rig_count_weekly/")
        )


class _Snapshot:
    """One read-only storage connection to fundamentals.duckdb, held until close(); ``.db`` answers sqlite3-style
    (``execute(...).fetchone()``, ``row['col']``) with SQLite NULL ordering."""

    def __init__(self, root, *, heavy=False):
        self._stack = ExitStack()
        try:
            con = self._stack.enter_context(
                storage.for_root(root)
                .database(FUNDAMENTALS)
                .read(heavy=heavy, prefer_snapshot=True)
            )
            self.db = self._stack.enter_context(configured(con))
        except BaseException:
            self._stack.close()
            raise

    def close(self):
        self._stack.close()


class Catalog(_Snapshot):
    """One consistent read snapshot of the energy catalog (fundamentals.duckdb)."""

    def __init__(self, root):
        super().__init__(root, heavy=True)
        self.path = (
            Path(root) / CATALOG
        )  # legacy location (evidence references); never opened
        try:
            self.watermark = self.db.execute(
                "SELECT COALESCE(MAX(id), 0) FROM observation_revisions"
            ).fetchone()[0]
        except BaseException:
            self.close()
            raise

    def series(self):
        return self.db.execute("""SELECT s.*, ds.dataset
            FROM series s JOIN dataset_series ds ON ds.series_id=s.id ORDER BY s.id""").fetchall()

    def points(self, sid):
        # Two series_id index lookups (backend.markets.energy.store.current_rows' pattern): joining observations to
        # observation_revisions makes DuckDB scan every revision, once per series, while the run holds the catalog.
        ids = [
            r[0]
            for r in self.db.execute(
                "SELECT revision_id FROM observations WHERE series_id=?", (sid,)
            ).fetchall()
        ]
        if not ids:
            return []
        return [
            Point(r["period"], r["value"], r["id"], r["recorded_at"], r["raw_sha256"])
            for r in self.db.execute(
                """SELECT period, value, id, available_at AS recorded_at, raw_sha256 FROM observation_revision_availability
               WHERE series_id=? AND id = ANY(?::BIGINT[]) ORDER BY period""",
                (sid, ids),
            ).fetchall()
        ]

    def points_many(self, sids):
        """{series_id: [Point]} for all ``sids`` in two set-based queries."""
        ids_list = sorted(set(sids))
        result = {sid: [] for sid in ids_list}
        if not ids_list:
            return result
        rev_ids = [
            r[0]
            for r in self.db.execute(
                "SELECT revision_id FROM observations WHERE series_id = ANY(?::VARCHAR[])",
                (ids_list,),
            ).fetchall()
        ]
        if not rev_ids:
            return result
        for r in self.db.execute(
            """SELECT series_id, period, value, id, available_at AS recorded_at, raw_sha256 FROM observation_revision_availability
               WHERE series_id = ANY(?::VARCHAR[]) AND id = ANY(?::BIGINT[])
               ORDER BY series_id, period""",
            (ids_list, rev_ids),
        ).fetchall():
            result[r["series_id"]].append(
                Point(
                    r["period"], r["value"], r["id"], r["recorded_at"], r["raw_sha256"]
                )
            )
        return result

    def chain(self, sid):
        # Positive ids only: negative ids are history recovered from an earlier catalog (maintenance/history_recovery,
        # fam_catalog.py). Its changes were imported with it; classifying it again would re-label this catalog's first
        # load as new data.
        return self.db.execute(
            """SELECT id, period, value, supersedes, is_deleted, run_id, available_at AS recorded_at
            FROM observation_revision_availability WHERE series_id=? AND id > 0 ORDER BY id""",
            (sid,),
        ).fetchall()

    def chains_many(self, sids):
        """{series_id: [revision dict]} for all ``sids`` in one set-based query."""
        ids_list = sorted(set(sids))
        result = {sid: [] for sid in ids_list}
        if not ids_list:
            return result
        for r in self.db.execute(
            """SELECT series_id, id, period, value, supersedes, is_deleted, run_id, available_at AS recorded_at
            FROM observation_revision_availability WHERE series_id = ANY(?::VARCHAR[]) AND id > 0
            ORDER BY series_id, id""",
            (ids_list,),
        ).fetchall():
            result[r["series_id"]].append(dict(r))
        return result

    def touched_series(self, after):
        return {
            r[0]
            for r in self.db.execute(
                "SELECT DISTINCT series_id FROM observation_revisions WHERE id > ?",
                (after,),
            )
        }

    def quality_inputs(self, sid):
        run = self.db.execute(
            """SELECT r.id FROM sync_runs r JOIN dataset_series d ON d.source=r.source AND d.dataset=r.dataset
            WHERE d.series_id=? AND r.status='ok' ORDER BY r.id DESC LIMIT 1""",
            (sid,),
        ).fetchone()
        if not run:
            return {}
        return {
            r["code"]: r["n"]
            for r in self.db.execute(
                "SELECT code, COUNT(*) n FROM validation_warnings WHERE run_id=? AND series_id=? GROUP BY code",
                (run[0], sid),
            )
        }

    def quality_inputs_many(self, sids):
        """{series_id: {code: n}} for all ``sids`` in two set-based queries."""
        ids_list = sorted(set(sids))
        result = {sid: {} for sid in ids_list}
        if not ids_list:
            return result
        latest_run = {
            r["series_id"]: r["run_id"]
            for r in self.db.execute(
                """SELECT d.series_id, MAX(r.id) AS run_id
                FROM sync_runs r JOIN dataset_series d ON d.source=r.source AND d.dataset=r.dataset
                WHERE d.series_id = ANY(?::VARCHAR[]) AND r.status='ok'
                GROUP BY d.series_id""",
                (ids_list,),
            ).fetchall()
        }
        if not latest_run:
            return result
        run_ids = sorted(set(latest_run.values()))
        for r in self.db.execute(
            """SELECT series_id, run_id, code, COUNT(*) AS n
            FROM validation_warnings
            WHERE series_id = ANY(?::VARCHAR[]) AND run_id = ANY(?::BIGINT[])
            GROUP BY series_id, run_id, code""",
            (list(latest_run), run_ids),
        ).fetchall():
            if latest_run.get(r["series_id"]) == r["run_id"]:
                result[r["series_id"]][r["code"]] = r["n"]
        return result


def meta_from_definition(row, definition):
    meta = dict(definition)
    meta["dataset"] = row["dataset"]
    meta["catalog_id"] = row["id"]
    return meta


def classify_chain(rows):
    """Classify every revision of one series in commit order.

    Each catalog run ingests a complete snapshot. Relative to the series state
    before that run, a revision is: initial_load (the series' first run, whose
    publication times are unknown), new_period (beyond the previous latest
    period: a fresh release), backfill (an older period appearing for the first
    time), revision (a changed value), metadata_revision (same value, changed
    metadata), withdrawal, or restoration (a value returning after withdrawal).
    """
    live, deleted, out = {}, set(), []
    seen = False
    by_id = {}
    i = 0
    while i < len(rows):
        run = rows[i]["run_id"]
        group = []
        while i < len(rows) and rows[i]["run_id"] == run:
            group.append(rows[i])
            i += 1
        frontier = max(live) if live else None
        for row in group:
            predecessor = by_id.get(row["supersedes"]) if row["supersedes"] else None
            if row["is_deleted"]:
                kind = "withdrawal"
                live.pop(row["period"], None)
                deleted.add(row["id"])
            else:
                if row["supersedes"] is None:
                    kind = (
                        "initial_load"
                        if not seen
                        else (
                            "new_period"
                            if frontier is None or row["period"] > frontier
                            else "backfill"
                        )
                    )
                elif row["supersedes"] in deleted:
                    kind = "restoration"
                elif predecessor is not None and (predecessor["value"] == row["value"]):
                    kind = "metadata_revision"
                else:
                    kind = "revision"
                live[row["period"]] = row
            by_id[row["id"]] = row
            out.append((kind, row, predecessor))
        seen = True
    return out


def pricing_series(root):
    """Prepared pricing spreads/levels: (SeriesInput list, digest of the index, problems)."""
    index_path = Path(root) / PRICING_INDEX
    if not index_path.exists():
        return [], None, ["pricing index not found"]
    content = index_path.read_bytes()
    index = json.loads(content)
    result, problems = [], []
    for item in index.get("series", []):
        if item.get("status") == "unavailable" or not item.get("file"):
            continue
        if (
            item.get("basis") == "historical_bar"
        ):  # IBKR bar-close chart history; the signal reads the settlement series
            continue
        path = index_path.parent / item["file"]
        try:
            raw = path.read_bytes()
        except OSError as error:
            problems.append(f"{item['id']}: {error}")
            continue
        if item.get("sha256") and hashlib.sha256(raw).hexdigest() != item["sha256"]:
            problems.append(f"{item['id']}: checksum mismatch; skipped")
            continue
        payload = json.loads(raw)
        points, breaks = [], set()
        for p in payload.get("points", []):
            points.append(Point(p["date"], p.get("value")))
            if p.get(
                "roll"
            ):  # legs changed: the change from the previous settlement is not comparable
                breaks.add(p["date"])
        unit = {"USD/barrel": "USD/bbl", "USD/gallon": "USD/gal"}.get(
            item.get("unit"), item.get("unit")
        )
        metric = (
            "price"
            if item.get("category") == "level"
            or not (item.get("legs") or item.get("category"))
            else "spread"
        )
        meta = dict(
            source="pricing",
            source_series_id=item["id"],
            title=item.get("name") or item["id"],
            metric=metric,
            product="crude",
            commodity="oil",
            frequency="daily",
            unit=unit,
            scope="market:" + item["id"],
            country=None,
            region=None,
            stale_after_days=10,
            dataset="pricing",
            catalog_id=None,
            metadata=dict(
                formula=item.get("formula"),
                legs=item.get("legs"),
                archival=bool(item.get("archival")),
                status=item.get("status"),
                file=item["file"],
                sha256=item.get("sha256"),
                source_url=item.get("sourceUrl"),
                pricing_source=item.get("source"),
            ),
        )
        result.append(
            SeriesInput(
                key="pricing:" + item["id"],
                meta=meta,
                points=points,
                breaks=frozenset(breaks),
                origin="pricing",
            )
        )
    return result, hashlib.sha256(content).hexdigest(), problems


class Consensus:
    """Recorded analyst consensus from the events database. Never invented."""

    def __init__(self, root, config, *, catalog=None):
        self.root = Path(root)
        settings = config.raw.get("consensus") or {}
        self.event_type = settings.get("event_type")
        self.factors = settings.get("unit_factors", {})
        events_config = self.root / "config/events.json"
        types = (
            json.loads(events_config.read_text()).get("types", {})
            if events_config.exists()
            else {}
        )
        self.metrics = {
            m["dataset"]: m
            for m in types.get(self.event_type, {}).get("metrics", [])
            if m.get("dataset")
        }
        # EVENTS_DB (a legacy SQLite path) only selects the application root when it is <root>/data/events/<file>;
        # any other value is ignored (storage addresses databases per root, never per file).
        legacy = os.environ.get("EVENTS_DB")
        root = (
            root_from_legacy_path(legacy, EVENTS_DB)
            or (
                Path(legacy).expanduser().parent.parent.parent
                if legacy
                and Path(legacy).expanduser().parent.parts[-2:] == ("data", "events")
                else None
            )
        ) or self.root
        self._snapshot = None
        self.db = None
        if self.metrics:
            if catalog is not None and Path(root).resolve() == self.root.resolve():
                self.db = catalog.db
            elif storage.for_root(root).database(FUNDAMENTALS).path.exists():
                self._snapshot = _Snapshot(root)
                self.db = self._snapshot.db
        self.available = self.db is not None
        self.rows = {}
        if self.db is not None:
            try:
                for row in self.db.execute(
                    """SELECT event_id, metric, expected, expected_source, expected_quality, expected_entered_at
                    FROM event_metrics WHERE starts_with(event_id, ?) AND metric = ANY(?::VARCHAR[])
                    ORDER BY event_id, metric""",
                    (
                        f"{self.event_type}:",
                        sorted({m["metric"] for m in self.metrics.values()}),
                    ),
                ):
                    self.rows.setdefault(row["metric"], {})[row["event_id"]] = dict(row)
            except BaseException:
                self.close()
                raise

    def fingerprints(self):
        return {
            dataset: digest(
                [
                    self.event_type,
                    metric,
                    self.factors,
                    self.available,
                    self.rows.get(metric["metric"], {}),
                ]
            )
            for dataset, metric in self.metrics.items()
        }

    def close(self):
        if self._snapshot:
            self._snapshot.close()
            self._snapshot = self.db = None

    def mapped(self, meta):
        return meta.get("source") == "EIA" and meta.get("dataset") in self.metrics

    def lookup(self, meta, period):
        metric = self.metrics[meta["dataset"]]
        factor = self.factors.get(f"{meta['unit']}->{metric['units']}")
        base = dict(
            kind="consensus",
            event_metric=metric["metric"],
            basis=metric["basis"],
            units=metric["units"],
            event_id=f"{self.event_type}:{period}",
        )
        if factor is None:
            return dict(
                base,
                available=False,
                reason=f"no unit factor from {meta['unit']} to {metric['units']}",
            )
        if not self.available:
            return dict(base, available=False, reason="events database unavailable")
        row = self.rows.get(metric["metric"], {}).get(base["event_id"])
        if row is None:
            return dict(
                base, available=False, reason="release not in the events database"
            )
        if row["expected"] is None:
            return dict(
                base,
                available=False,
                reason="no consensus was recorded for this release",
            )
        return dict(
            base,
            available=True,
            expected=row["expected"],
            factor=factor,
            source=row["expected_source"],
            quality=row["expected_quality"],
            entered_at=row["expected_entered_at"],
        )

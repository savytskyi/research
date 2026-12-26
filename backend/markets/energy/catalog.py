"""Read a published energy catalog generation from fundamentals.duckdb (written by energy/generation.py).

Every reader (web API worker energy/serve.py, assessment, health/quality reports, maintenance) pins ONE generation and
answers from it: derived rows valid at that generation, observations at its per-source revision cutoffs, sync status
from runs at its sync-run cutoff. Later collection and publications never change what a pinned generation returns.

    with Catalog(root).at() as view:            # the latest published generation (or .at(generation))
        view.items(where='source = ?', params=['EIA'])
        view.history(series_id)                 # {meta, points, warnings, ...}: verified against history_sha256

Reads are short: each method opens one read (the storage layer's read view, released as soon as a writer waits) and
does its Python work after the rows are fetched, never while holding the database.

Memory: light connections have ~25-50 MiB left after the catalog's ART indexes, so nothing here runs a window or a
large hash join; per-series reads use the series_id indexes, multi-series reads are semi-joins on narrow columns, and
catalog-wide flags (preferred series, identical histories) are computed in Python from one narrow scan.
"""

from contextlib import contextmanager
import duckdb
import hashlib
import json
import os
from pathlib import Path

from .analytics import RETIRED_SOURCES
from .db import Database
from .publication_snapshot import dataset_runs
from .derive import POINT_COLUMNS, history_bytes, history_payload, point, stable_meta

INVENTORY_METRICS = ("stocks", "stock_adjustment", "stock_change")
COT_SOURCES = ("CFTC", "ICE")
CHUNK_BYTES = 4 * 2**20
HISTORY_BATCH = int(os.environ.get("SR_ENERGY_HISTORY_BATCH", "200"))
CURRENT = "(d.generation <= ? AND (d.superseded_at IS NULL OR d.superseded_at > ?) AND NOT d.retired)"

PROVIDER_COLUMNS = """d.series_id AS id, d.source, d.source_series_id, d.country, d.region, d.title,
    d.commodity, d.product, d.metric, d.frequency, d.unit, d.scope,
    CAST(json_extract(d.item_json, '$.metadata.world_bank_source_id') AS INTEGER) AS world_bank_source_id,
    json_extract_string(d.item_json, '$.metadata.fred_seasonal_adjustment') AS fred_seasonal_adjustment,
    CAST(json_extract(d.item_json, '$.metadata.edition') AS VARCHAR) AS edition,
    CAST(json_extract(d.item_json, '$.publisher_vintage_records') AS BIGINT) AS publisher_vintage_records"""


class NotPublished(LookupError):
    """No published energy generation exists yet."""


class SeriesNotFound(LookupError):
    pass


class IntegrityError(ValueError):
    """Observations read at a generation's cutoff do not reproduce its recorded fingerprint."""


def fingerprint(payload_bytes):
    return hashlib.sha256(payload_bytes).hexdigest()


def _rows(cursor):
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _latest_per_period(rows):
    """Rows (ordered by period, id) of revisions <= a cutoff -> the state at the cutoff (withdrawals honoured)."""
    state = {}
    for row in rows:
        state[row["period"]] = row
    return [row for _, row in sorted(state.items()) if not row["is_deleted"]]


def points_rows(con, series_id, cutoff, columns=POINT_COLUMNS):
    """observation_revisions rows of one series exactly as of revision ``cutoff``, ordered by period.

    Fast path (almost always): no key of the series was revised after the cutoff, so its current observations are
    the state at the cutoff (two series_id index lookups). Otherwise the revisions <= cutoff are resolved per period.
    Revision ids <= 0 are history recovered from an earlier catalog (maintenance/history_recovery/fam_catalog.py): never
    part of a cutoff state of this catalog (point-in-time readers select them by recorded_at, energy/pit.py)."""
    cols = ", ".join(dict.fromkeys(("period", "id", *columns)))
    head = con.execute(
        "SELECT max(revision_id) FROM observation_heads WHERE series_id = ?",
        [series_id],
    ).fetchone()[0]
    if head is None:
        return []
    if head <= cutoff:
        ids = [
            r[0]
            for r in con.execute(
                "SELECT revision_id FROM observations WHERE series_id = ?", [series_id]
            ).fetchall()
        ]
        if not ids:
            return []
        return _rows(
            con.execute(
                f"SELECT {cols} FROM observation_revisions WHERE series_id = ? AND id = ANY(?::BIGINT[]) "
                "ORDER BY period",
                [series_id, ids],
            )
        )
    return _latest_per_period(
        _rows(
            con.execute(
                f"SELECT {cols}, is_deleted FROM observation_revisions WHERE series_id = ? AND id > 0 AND id <= ? ORDER BY period, id",
                [series_id, cutoff],
            )
        )
    )


def points_many(
    con, series_ids, cutoff, columns=("period", "value", "id"), period=None
):
    """{series_id: rows as of ``cutoff``} for many series (semi-joins on narrow columns; light memory)."""
    if not series_ids:
        return {}
    ids = sorted(series_ids)
    cols = ", ".join(dict.fromkeys(("series_id", "period", "id", *columns)))
    where_period = "AND period = ?" if period else ""
    extra = [period] if period else []
    revised = {
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT series_id FROM observation_heads WHERE series_id = ANY(?::VARCHAR[]) AND revision_id > ? {where_period}",
            [ids, cutoff, *extra],
        ).fetchall()
    }
    result = {sid: [] for sid in ids}
    plain = [sid for sid in ids if sid not in revised]
    if plain:
        current = con.execute(
            f"SELECT revision_id FROM observations WHERE series_id = ANY(?::VARCHAR[]) {where_period}",
            [plain, *extra],
        ).fetchall()
        if current:
            for row in _rows(
                con.execute(
                    f"SELECT {cols} FROM observation_revisions WHERE series_id = ANY(?::VARCHAR[]) "
                    f"AND id = ANY(?::BIGINT[]) ORDER BY series_id, period",
                    [plain, [r[0] for r in current]],
                )
            ):
                result[row["series_id"]].append(row)
    if revised:
        rows = _rows(
            con.execute(
                f"SELECT {cols}, is_deleted FROM observation_revisions WHERE series_id = ANY(?::VARCHAR[]) AND id > 0 AND id <= ? "
                f"{where_period} ORDER BY series_id, period, id",
                [sorted(revised), cutoff, *extra],
            )
        )
        grouped = {}
        for row in rows:
            grouped.setdefault(row["series_id"], []).append(row)
        for sid, group in grouped.items():
            result[sid] = _latest_per_period(group)
    return result


def _dump(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str
    )


def compose_parts(head, key, texts):
    """JSON text pieces of ``{**head, key: [texts...]}`` where ``texts`` are JSON values already serialized."""
    body = _dump(head)
    yield (body[:-1] + "," if body != "{}" else "{") + json.dumps(key) + ":["
    for index, text in enumerate(texts):
        yield ("," if index else "") + text
    yield "]}"


def compose(head, key, texts):
    return "".join(compose_parts(head, key, texts))


class Catalog:
    """Entry point: ``Catalog(root).at(generation=None)`` -> a :class:`View` of one published generation."""

    def __init__(self, root):
        self.root = Path(root)
        self.db = Database(self.root)

    def exists(self):
        return self.db.exists()

    def latest(self):
        """The latest published generation number, or None."""
        if not self.db.exists():
            return None
        with self.db.read() as con:
            row = con.con.execute(
                "SELECT generation FROM energy_publications WHERE status = 'published' "
                "ORDER BY generation DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else None

    def search_charts(self, terms, limit):
        """Rank a bounded chart-picker result from the published catalog's narrow columns."""
        if not self.db.exists():
            return []
        at_generation = (
            "d.generation <= p.generation AND "
            "(d.superseded_at IS NULL OR d.superseded_at > p.generation) AND NOT d.retired"
        )
        with self.db.read() as con:
            return _rows(
                con.con.execute(
                    f"""
                WITH published AS (
                    SELECT generation FROM energy_publications
                    WHERE status = 'published' ORDER BY generation DESC LIMIT 1
                ),
                matched AS (
                    SELECT d.series_id AS id, d.title, d.source, d.source_series_id,
                           d.country, d.region, d.metric, d.product, d.commodity, d.scope,
                           d.frequency, d.unit, d.comparable_key,
                           (4 * len(list_filter(?::VARCHAR[], lambda term: contains(lower(d.title), term)))
                             + CASE WHEN d.source = 'EIA' THEN 3 ELSE 0 END
                             + CASE WHEN coalesce(d.numeric_observations, d.observations, 0) > 0
                                    THEN 1 ELSE 0 END) AS base_score
                    FROM energy_series_derived d CROSS JOIN published p
                    WHERE {at_generation} AND d.public AND d.source <> 'FRED'
                      AND list_bool_and(list_transform(?::VARCHAR[], lambda term: contains(
                          lower(concat_ws(' ', d.title, d.source_series_id, d.series_id, d.source, d.country,
                                          d.region, d.metric, d.product, d.commodity)), term)))
                ),
                preferred AS (
                    SELECT d.comparable_key,
                           arg_min(d.series_id, (coalesce(d.priority, 100), d.source, d.series_id)) AS id
                    FROM energy_series_derived d CROSS JOIN published p
                    SEMI JOIN matched m ON d.comparable_key IS NOT DISTINCT FROM m.comparable_key
                    WHERE {at_generation} AND d.source <> 'FRED'
                    GROUP BY d.comparable_key
                )
                SELECT m.* EXCLUDE (comparable_key, base_score)
                FROM matched m JOIN preferred p ON m.comparable_key IS NOT DISTINCT FROM p.comparable_key
                ORDER BY m.base_score + CASE WHEN p.id = m.id THEN 2 ELSE 0 END DESC,
                         m.title COLLATE en_US, m.id
                LIMIT ?
                """,
                    [terms, terms, limit],
                )
            )

    @contextmanager
    def at(self, generation=None):
        generation = generation if generation is not None else self.latest()
        if generation is None:
            raise NotPublished(
                "energy catalog not published yet: no published generation in fundamentals.duckdb "
                "(energy/sync.py publishes one after normalization)"
            )
        yield View(self, generation)


class View:
    """One published generation. Methods are independent short reads; results are plain JSON-ready values."""

    def __init__(self, catalog, generation):
        self.catalog, self.root, self.db = catalog, catalog.root, catalog.db
        with self.db.read() as con:
            raw = con.con
            info = _rows(
                raw.execute(
                    "SELECT * FROM energy_publications WHERE generation = ?",
                    [generation],
                )
            )
            if not info or info[0]["status"] != "published":
                raise NotPublished(f"energy generation {generation} is not published")
            self.info = info[0]
            source_cutoffs = raw.execute(
                "SELECT source, revision_cutoff, vintage_cutoff "
                "FROM energy_publication_sources WHERE generation = ?",
                [generation],
            ).fetchall()
            self.cutoffs = {source: revision for source, revision, _ in source_cutoffs}
            self._vintage_cutoffs = {
                source: vintage for source, _, vintage in source_cutoffs
            }
        self.generation = generation
        self.published_at = self.info["published_at"]
        self._runs = self._flags = None

    # -- publication-level ------------------------------------------------------------------------------------
    def summary(self):
        return dict(
            generation=self.generation,
            published_at=self.published_at,
            scope=self.info["scope"],
            revision_cutoff=self.info["revision_cutoff"],
            sync_run_cutoff=self.info["sync_run_cutoff"],
            vintage_cutoff=self.info["vintage_cutoff"],
            ruleset=self.info["ruleset"],
            revision_cutoffs=dict(sorted(self.cutoffs.items())),
        )

    def cutoff(self, source):
        return self.cutoffs.get(source, self.info["revision_cutoff"])

    def vintage_cutoff(self, source):
        if source in self._vintage_cutoffs:
            return self._vintage_cutoffs[source]
        # An archive can hold editions before a corresponding current series exists.
        with self.db.read() as con:
            row = con.execute(
                "SELECT vintage_cutoff FROM energy_publications "
                "WHERE status='published' AND generation <= ? "
                "AND (scope='full' OR list_contains(sources, ?)) "
                "ORDER BY generation DESC LIMIT 1",
                [self.generation, source],
            ).fetchone()
        return row[0] if row else 0

    def runs(self):
        """Latest run of every (source, dataset) at the generation's sync-run cutoff, with its last success
        (the shape publication used: last_success_run_id, last_success_at, last_upstream_success_at)."""
        if self._runs is None:
            cutoff = self.info["sync_run_cutoff"]
            with self.db.read() as con:
                self._runs = dataset_runs(con.con, cutoff)
        return self._runs

    def source_health(self, kind="catalog"):
        with self.db.read() as con:
            rows = con.con.execute(
                "SELECT source, health_json FROM energy_source_health WHERE generation = ? AND kind = ? "
                "ORDER BY source",
                [self.generation, kind],
            ).fetchall()
        return {source: json.loads(body) for source, body in rows}

    # -- catalog items -----------------------------------------------------------------------------------------
    def _filters(self, where=None, params=(), public=None):
        filters, args = [CURRENT], [self.generation, self.generation]
        if public is not None:
            filters.append("d.public" if public else "NOT d.public")
        if where:
            filters.append(f"({where})")
            args.extend(params)
        return " AND ".join(filters), args

    def _chunks(self, columns, where, args, byte_column=None):
        """Rows of ``columns`` matching ``where``, ordered by series_id, read in bounded series_id ranges.

        A light connection has ~25-50 MiB left beside the catalog's ART indexes, and an ordered read of all derived
        rows materializes ~100-230 MiB of JSON (OutOfMemory). First a narrow read of the matching ids (and the size
        of ``byte_column``), then one read per contiguous id range of at most CHUNK_BYTES."""
        size = f"COALESCE(length(d.{byte_column}), 0)" if byte_column else "0"
        with self.db.read() as con:
            index = con.con.execute(
                f"SELECT d.series_id, {size} FROM energy_series_derived d WHERE {where} "
                "ORDER BY d.series_id",
                args,
            ).fetchall()
        ranges, total, first = [], 0, None
        for sid, length in index:
            first = first or sid
            total += length + 64
            if total >= CHUNK_BYTES:
                ranges.append((first, sid))
                total, first = 0, None
        if first:
            ranges.append((first, index[-1][0]))
        for low, high in ranges:
            with self.db.read() as con:
                cursor = con.con.execute(
                    f"SELECT {columns} FROM energy_series_derived d WHERE {where} "
                    "AND d.series_id BETWEEN ? AND ? ORDER BY d.series_id",
                    [*args, low, high],
                )
                names = [c[0] for c in cursor.description]
                rows = cursor.fetchall()
            for row in rows:
                yield dict(zip(names, row))

    def flags(self):
        """Catalog-wide derived flags at this generation: {'preferred': set(ids), 'duplicates': {id: [others]}}.

        preferred: per definition-compatible group, the series with the lowest (priority, source, id), ranking
        retained archives of retired sources last (energy/analytics.py preferred_series). duplicates: series of one group with an identical numeric history
        (energy/quality.py mark_duplicate_series). Narrow columns, read in bounded ranges, computed in Python."""
        if self._flags is None:
            where, args = self._filters()
            best, groups = {}, {}
            for row in self._chunks(
                "d.series_id, d.comparable_key, d.priority, d.source, d.source_series_id, "
                "d.values_sha256, d.quality_status",
                where,
                args,
                "comparable_key",
            ):
                sid, key = row["series_id"], row["comparable_key"]
                rank = (
                    row["source"] in RETIRED_SOURCES,
                    row["priority"] if row["priority"] is not None else 100,
                    row["source"],
                    sid,
                )
                if key not in best or rank < best[key][0]:
                    best[key] = (rank, sid)
                if row["values_sha256"] and row["quality_status"]:
                    groups.setdefault((key, row["values_sha256"]), []).append(
                        (sid, f"{row['source']}:{row['source_series_id']}")
                    )
            duplicates = {}
            for members in groups.values():
                if len(members) > 1:
                    for sid, _ in members:
                        duplicates[sid] = [
                            label for other, label in members if other != sid
                        ]
            self._flags = dict(
                preferred={sid for _, sid in best.values()}, duplicates=duplicates
            )
        return self._flags

    def _context(self):
        return {(r["source"], r["dataset"]): r for r in self.runs()}, self.flags()

    def _item_json(self, row, runs, flags):
        """The catalog item as JSON text: the stored item plus run-derived sync fields, the preferred flag, the
        history fingerprint and the generation. Spliced as text (no parse) except for the rare duplicate-history
        rows whose quality findings change."""
        sid, body = row["series_id"], row["item_json"]
        others = flags["duplicates"].get(sid)
        if others:
            item = self._item_dict(row, runs, flags)
            return json.dumps(
                item, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        run = runs.get((row["source"], row["dataset"]))
        extra = {
            "generation": self.generation,
            "preferred": sid in flags["preferred"],
            "sha256": row["history_sha256"],
        }
        if run:
            extra["last_success_at"] = run["last_success_at"]
            if (
                row["source"] not in COT_SOURCES
            ):  # CFTC/ICE keep their fetch-health values (energy/derive.py)
                extra["last_upstream_success_at"] = run["last_upstream_success_at"]
                extra["sync_status"] = run["status"]
        head = json.dumps(extra, separators=(",", ":"), allow_nan=False)
        return head[:-1] + "," + body[1:] if body != "{}" else head

    def _item_dict(self, row, runs, flags):
        from .quality import _finding

        item = json.loads(row["item_json"])
        run = runs.get((row["source"], row["dataset"]))
        if run:
            for key, value in (
                ("last_success_at", run["last_success_at"]),
                ("last_upstream_success_at", run["last_upstream_success_at"]),
                ("sync_status", run["status"]),
            ):
                item.setdefault(key, value)
        item["preferred"] = row["series_id"] in flags["preferred"]
        others = flags["duplicates"].get(row["series_id"])
        if others and item.get("quality"):
            item["quality"]["counts"]["duplicate_series"] = 1
            item["quality"]["findings"].append(
                _finding(
                    "duplicate_series",
                    "info",
                    f"Identical numeric history to {', '.join(others[:3])}; likely the same underlying data",
                )
            )
        item["sha256"] = row[
            "history_sha256"
        ]  # history fingerprint (formerly the object's SHA-256)
        item["generation"] = self.generation
        return item

    ITEM_COLUMNS = "d.series_id, d.source, d.dataset, d.history_sha256, d.item_json"

    def item_texts(self, where=None, params=(), *, public=None):
        """Catalog items as JSON texts, ordered by id (bounded memory; see items())."""
        clause, args = self._filters(where, params, public)
        runs, flags = self._context()
        for row in self._chunks(self.ITEM_COLUMNS, clause, args, "item_json"):
            yield self._item_json(row, runs, flags)

    def items(self, where=None, params=(), *, public=None):
        """Catalog items (dicts as the legacy catalog served them, plus ``generation``; ``sha256`` is the history
        fingerprint), ordered by id. ``where``: an SQL filter on energy_series_derived columns (alias d)."""
        return [
            json.loads(text) for text in self.item_texts(where, params, public=public)
        ]

    def item(self, series_id):
        rows = self.items("d.series_id = ?", [series_id])
        if not rows:
            raise SeriesNotFound(f"Energy series not found: {series_id}")
        return rows[0]

    def series_ids(self):
        with self.db.read() as con:
            return {
                r[0]
                for r in con.con.execute(
                    f"SELECT d.series_id FROM energy_series_derived d WHERE {CURRENT}",
                    [self.generation, self.generation],
                ).fetchall()
            }

    # -- histories ---------------------------------------------------------------------------------------------
    def history_fingerprints(self):
        """The history fingerprints (sha256) of every series at this generation: one narrow column."""
        where, args = self._filters()
        with self.db.read() as con:
            return {
                r[0]
                for r in con.con.execute(
                    f"SELECT d.history_sha256 FROM energy_series_derived d WHERE {where}",
                    args,
                ).fetchall()
            }

    def _derived_row(self, series_id):
        with self.db.read() as con:
            rows = _rows(
                con.con.execute(
                    f"SELECT d.series_id, d.source, d.dataset, d.history_sha256, d.item_json, d.warnings_json, d.extras_json "
                    f"FROM energy_series_derived d WHERE d.series_id = ? AND {CURRENT}",
                    [series_id, self.generation, self.generation],
                )
            )
        if not rows:
            raise SeriesNotFound(f"Energy series not found: {series_id}")
        return rows[0]

    def history(self, series_id, *, verify=True, include_fred_archive=True):
        """(payload, item): the history payload {meta, points, warnings[, aviation_indicators][, drilling_monthly]}
        exactly as the legacy object stored it, rebuilt from observations at the generation's cutoff and verified
        against the recorded fingerprint; and the catalog item."""
        row = self._derived_row(series_id)
        if row["source"] == "FRED" and not include_fred_archive:
            runs, flags = self._context()
            item = dict(
                self._item_dict(row, runs, flags),
                summary=None,
                stale=True,
                sync_status="retired",
            )
            return dict(meta=stable_meta(item), points=[], warnings=[]), item
        payload, content = self._payload(row, self.cutoff(row["source"]))
        if verify and fingerprint(content) != row["history_sha256"]:
            raise IntegrityError(
                f"energy series {series_id}: observations at revision {self.cutoff(row['source'])} do "
                f"not reproduce generation {self.generation} fingerprint {row['history_sha256']}"
            )
        runs, flags = self._context()
        return payload, self._item_dict(row, runs, flags)

    def histories(self, series_ids, *, batch=None):
        """Yield ``(series_id, sha256, payload, error)`` for many series in the given order, each history rebuilt at
        this generation's cutoff and verified against its fingerprint ``sha256`` (``error``: SeriesNotFound or
        IntegrityError, payload None). Reads ``batch`` series per short read (SR_ENERGY_HISTORY_BATCH, default 200): their derived rows and
        their points in one semi-join per source cutoff, instead of one connection and three queries per series."""
        series_ids = list(series_ids)
        batch = batch or HISTORY_BATCH
        for start in range(0, len(series_ids), batch):
            ids = series_ids[start : start + batch]
            rows, points = self._history_batch(ids)
            for sid in ids:
                row = rows.get(sid)
                if row is None:
                    yield (
                        sid,
                        None,
                        None,
                        SeriesNotFound(f"Energy series not found: {sid}"),
                    )
                    continue
                meta = stable_meta(json.loads(row["item_json"]))
                history = [point(r) for r in points.get(sid, [])]
                warnings = json.loads(row["warnings_json"] or "[]")
                extras = json.loads(row["extras_json"]) if row["extras_json"] else {}
                if (
                    fingerprint(history_bytes(meta, history, warnings, extras))
                    != row["history_sha256"]
                ):
                    yield (
                        sid,
                        row["history_sha256"],
                        None,
                        IntegrityError(
                            f"energy series {sid}: observations at revision {self.cutoff(row['source'])} do not reproduce "
                            f"generation {self.generation} fingerprint {row['history_sha256']}"
                        ),
                    )
                    continue
                yield (
                    sid,
                    row["history_sha256"],
                    history_payload(meta, history, warnings, extras),
                    None,
                )

    def _history_batch(self, ids):
        """Derived rows and points of ``ids`` in one short read. A batch too large for a light read's memory limit
        (2026-12-08: the first 200 series of a fresh catalog needed more than 158 MiB) is split in half and retried."""
        try:
            with self.db.read() as con:
                rows = {
                    r["series_id"]: r
                    for r in _rows(
                        con.con.execute(
                            "SELECT d.series_id, d.source, d.history_sha256, d.item_json, d.warnings_json, d.extras_json "
                            f"FROM energy_series_derived d WHERE d.series_id = ANY(?::VARCHAR[]) AND {CURRENT}",
                            [sorted(set(ids)), self.generation, self.generation],
                        )
                    )
                }
                by_cutoff = {}
                for sid, row in rows.items():
                    by_cutoff.setdefault(self.cutoff(row["source"]), []).append(sid)
                points = {}
                for cutoff, group in by_cutoff.items():
                    points.update(
                        points_many(con.con, group, cutoff, columns=POINT_COLUMNS)
                    )
            return rows, points
        except duckdb.OutOfMemoryException:
            if len(ids) <= 1:
                raise
        half = len(ids) // 2
        (rows, points), (more_rows, more_points) = (
            self._history_batch(ids[:half]),
            self._history_batch(ids[half:]),
        )
        return {**rows, **more_rows}, {**points, **more_points}

    def _payload(self, row, cutoff):
        stored = json.loads(row["item_json"])
        with self.db.read() as con:
            rows = points_rows(con.con, row["series_id"], cutoff)
        points = [point(r) for r in rows]
        warnings = json.loads(row["warnings_json"] or "[]")
        extras = json.loads(row["extras_json"]) if row["extras_json"] else {}
        meta = stable_meta(stored)
        return history_payload(meta, points, warnings, extras), history_bytes(
            meta, points, warnings, extras
        )

    def reference(self, item):
        """The reproducible input reference of a series for a saved assessment (energy-db directory)."""
        return dict(
            directory="energy-db",
            file=f"energy-db/{self.generation}/{item['id']}",
            series_id=item["id"],
            generation=self.generation,
            revision_cutoff=self.cutoff(item["source"]),
            sha256=item["sha256"],
        )

    # -- prepared selections (formerly prepared view objects) --------------------------------------------------
    def browser_texts(self, where, params=()):
        """Browser rows as JSON texts: catalog items with the browser subset of metadata (energy/prepared.py
        browser_series), parsed one bounded chunk at a time."""
        from .prepared import browser_series

        for text in self.item_texts(where, params):
            yield json.dumps(
                browser_series(json.loads(text)),
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )

    def browser_rows(self, where, params=()):
        return [json.loads(text) for text in self.browser_texts(where, params)]

    def provider_series(self, source, codes):
        """Published numeric series for a selector, with comparison identity only."""
        where, params = self._filters(
            "d.public AND d.has_data AND d.source = ? AND d.source_series_id = ANY(?::VARCHAR[])",
            [source, codes],
            None,
        )
        return self._provider_metadata(
            self._chunks(PROVIDER_COLUMNS, where, params, "item_json")
        )

    def provider_catalog(self, selections):
        """Read the Macro selector's provider/code pairs in one narrow projection."""
        filters, args = [], []
        for source, codes in selections:
            filters.append("(d.source = ? AND d.source_series_id = ANY(?::VARCHAR[]))")
            args.extend((source, list(codes)))
        where, params = self._filters(
            "d.public AND d.has_data AND (" + " OR ".join(filters) + ")", args
        )
        with self.db.read() as con:
            try:
                rows = _rows(
                    con.con.execute(
                        f"SELECT {PROVIDER_COLUMNS} FROM energy_series_derived d WHERE {where}",
                        params,
                    )
                )
            except duckdb.OutOfMemoryException:
                rows = None
        if rows is None:
            # Small-memory installs can still use the existing bounded scans.
            return [
                row
                for source, codes in selections
                for start in range(0, len(codes), 64)
                for row in self.provider_series(source, list(codes[start : start + 64]))
            ]
        rank = {source: index for index, (source, _) in enumerate(selections)}
        rows.sort(key=lambda row: (rank[row["source"]], row["id"]))
        return self._provider_metadata(rows)

    @staticmethod
    def _provider_metadata(rows):
        fields = ("world_bank_source_id", "fred_seasonal_adjustment", "edition")
        result = []
        for row in rows:
            metadata = {key: row.pop(key) for key in fields}
            if metadata["edition"] is not None:
                metadata["edition"] = json.loads(metadata["edition"])
            result.append(
                dict(
                    row,
                    **({"sync_status": "retired"} if row["source"] == "FRED" else {}),
                    metadata={
                        key: value
                        for key, value in metadata.items()
                        if value is not None
                    },
                )
            )
        return result

    def country_index(self):
        """({code: [sections]}, {code: browser row count}) for every country (energy/prepared.py prepare_views)."""
        from .countries import countries
        from .prepared import VIEWS

        with self.db.read() as con:
            rows = con.con.execute(
                f"SELECT d.country_codes, d.sections, d.source, d.country, d.has_data FROM energy_series_derived d "
                f"WHERE {CURRENT} AND (len(d.country_codes) > 0 OR (d.source = 'UN Comtrade' AND d.has_data))",
                [self.generation, self.generation],
            ).fetchall()
        sections, counts, trade = {}, {}, set()
        for codes, tabs, source, country, has_data in rows:
            for code in codes or []:
                sections.setdefault(code, set()).update(tabs or [])
                counts[code] = counts.get(code, 0) + 1
            if source == "UN Comtrade" and has_data and country:
                trade.add(country)
        result = {}
        for country in countries():
            code = country["iso2"]
            tabs = [v for v in VIEWS if v in sections.get(code, set())]
            if code in trade and "trade" not in tabs:
                tabs.append("trade")
            result[code] = tabs
        return result, counts

    def prepared_view_text(self, view, country=None):
        """One browser page as JSON text (energy/prepared.py prepare_views semantics, formerly a view object): rows
        with data in the general catalog that the page lists (a country's page: also on that country), plus the page
        context (countries, runs, health, country tabs; per page: country counts, trade reporters, source summaries)."""
        from .countries import countries
        from .prepared import VIEWS

        if view not in VIEWS and view != "countries":
            raise SeriesNotFound("Prepared Energy view not found")
        where, params = ["list_contains(d.views, ?)"], [view]
        if country:
            where.append("list_contains(d.country_codes, ?)")
            params.append(country)
        texts = (
            ()
            if view == "countries" or (country and view == "data-sources")
            else self.browser_texts(" AND ".join(where), params)
        )
        sections, counts = self.country_index()
        head = dict(
            generation=self.generation,
            published_at=self.published_at,
            countries=countries(),
            sync_runs=self.runs(),
            source_health=self.source_health(),
            country_sections={country: sections.get(country, [])} if country else None,
            available_countries=[
                code for code, tabs in sections.items() if view in tabs
            ],
        )
        if view == "countries":
            head["country_counts"] = counts
        if view == "trade":
            head["trade_countries"] = self.trade_countries()
        if view == "data-sources":
            head["source_summaries"] = self.source_summaries()
        return compose(head, "series", texts)

    def prepared_view(self, view, country=None):
        return json.loads(self.prepared_view_text(view, country))

    def comparison(self, series_id):
        """Same-definition cross-country cohort of a series (formerly a comparison object), or []."""
        with self.db.read() as con:
            key = con.con.execute(
                f"SELECT d.comparison_key FROM energy_series_derived d WHERE d.series_id = ? AND {CURRENT}",
                [series_id, self.generation, self.generation],
            ).fetchone()
        if not key or not key[0]:
            return []
        return self.browser_rows(
            "d.comparison_key = ?", [key[0]]
        )  # comparison_key is set on listed rows only

    def document_parts(self, *, public=True):
        """The generation as one catalog in the legacy current.json shape (public series unless public=None), as
        JSON text pieces: streamed by energy/serve.py without holding the catalog in memory."""
        from .countries import countries

        head = dict(
            schema_version=1,
            generation=self.generation,
            published_at=self.published_at,
            countries=countries(),
            sync_runs=self.runs(),
            source_health=self.source_health(),
            revision_watermark=self.info["revision_cutoff"],
            vintage_watermark=self.info["vintage_cutoff"],
            sync_run_watermark=self.info["sync_run_cutoff"],
            revision_watermarks=self.summary()["revision_cutoffs"],
        )
        yield from compose_parts(head, "series", self.item_texts(public=public))

    def document(self, *, public=True):
        return json.loads("".join(self.document_parts(public=public)))

    def trade_countries(self):
        with self.db.read() as con:
            return sorted(
                r[0]
                for r in con.con.execute(
                    f"SELECT DISTINCT d.country FROM energy_series_derived d WHERE {CURRENT} AND d.source = 'UN Comtrade' "
                    "AND d.scope <> 'national' AND d.country IS NOT NULL",
                    [self.generation, self.generation],
                ).fetchall()
            )

    def trade_points(self, country, period):
        """{series_id: {date, value, metadata: {value_status}}} of a reporter's bilateral Comtrade series at one
        period (formerly the trade_rankings objects)."""
        with self.db.read() as con:
            ids = [
                r[0]
                for r in con.con.execute(
                    f"SELECT d.series_id FROM energy_series_derived d WHERE {CURRENT} AND d.source = 'UN Comtrade' "
                    "AND d.scope <> 'national' AND d.country = ?",
                    [self.generation, self.generation, country],
                ).fetchall()
            ]
            rows = points_many(
                con.con,
                ids,
                self.cutoff("UN Comtrade"),
                columns=("period", "value", "metadata", "id"),
                period=period,
            )
        result = {}
        for sid, points in rows.items():
            for row in points:
                result[sid] = dict(
                    date=row["period"],
                    value=row["value"],
                    metadata={
                        "value_status": json.loads(row["metadata"]).get("value_status")
                    },
                )
        return result

    def source_summaries(self):
        """Per source over every current series (energy/prepared.py prepare_views source_summaries): narrow columns
        and a few JSON fields extracted in SQL, read in bounded ranges; no item is parsed in Python."""
        where, args = self._filters()
        runs = self._context()[0]
        sources = {}
        columns = (
            "d.series_id, d.source, d.source_series_id, d.dataset, d.has_data, d.observations, d.frequency, d.latest_date, "
            "CAST(json_extract(d.item_json, '$.stale_after_days') AS DOUBLE) AS stale_after_days, "
            "CAST(json_extract(d.item_json, '$.warning_counts') AS VARCHAR) AS warning_counts, "
            "CAST(json_extract(d.item_json, '$.cached_fallback') AS BOOLEAN) AS cached_fallback, "
            "json_extract_string(d.item_json, '$.last_upstream_success_at') AS cot_last_upstream, "
            "json_extract_string(d.item_json, '$.sync_status') AS cot_status"
        )
        for item in self._chunks(
            columns, where, args, "item_json"
        ):  # json_extract reads all of item_json
            run = runs.get((item["source"], item["dataset"])) or {}
            if item["source"] in COT_SOURCES:
                status, last_sync = item["cot_status"], item["cot_last_upstream"]
            else:
                status, last_sync = (
                    run.get("status"),
                    run.get("last_upstream_success_at"),
                )
            row = sources.setdefault(
                item["source"],
                {
                    "series_count": 0,
                    "numeric_series": 0,
                    "records": 0,
                    "latest_observation": None,
                    "last_sync": None,
                    "frequencies": [],
                    "warning_count": 0,
                    "freshness_inputs": [],
                    "cached_series": 0,
                },
            )
            row["series_count"] += 1
            row["numeric_series"] += int(bool(item["has_data"]))
            row["records"] += item["observations"] or 0
            row["cached_series"] += int(bool(item["cached_fallback"]) or status != "ok")
            if item["frequency"] not in row["frequencies"]:
                row["frequencies"].append(item["frequency"])
            row["warning_count"] += sum(
                json.loads(item["warning_counts"] or "{}").values()
            )
            stale = item["stale_after_days"]
            row["freshness_inputs"].append(
                {
                    "latest_date": item["latest_date"],
                    "stale_after_days": int(stale)
                    if stale is not None and stale == int(stale)
                    else stale,
                    "frequency": item["frequency"],
                    **(
                        {"source_series_id": item["source_series_id"]}
                        if item["source"] == "FRED"
                        else {}
                    ),
                }
            )
            if item["latest_date"]:
                row["latest_observation"] = max(
                    row["latest_observation"] or item["latest_date"],
                    item["latest_date"],
                )
            if last_sync:
                row["last_sync"] = max(row["last_sync"] or last_sync, last_sync)
        return sources

    def inventory_view(self):
        """The regional inventory index (energy/inventories.py inventory_view) from the generation's items."""
        from .inventories import inventory_view

        items = self.items(
            "d.commodity = 'oil' AND d.metric = ANY(?::VARCHAR[]) AND d.has_data",
            [list(INVENTORY_METRICS)],
        )
        return inventory_view(dict(series=items, published_at=self.published_at))

    # -- Global Overview ---------------------------------------------------------------------------------------
    def overview_groups(self):
        with self.db.read() as con:
            return _rows(
                con.con.execute(
                    "SELECT g.key, g.metric, g.commodity, g.source, g.product, g.frequency, g.unit, g.scope, g.count, "
                    "g.periods FROM energy_overview_groups g WHERE g.generation <= ? AND (g.superseded_at IS NULL OR "
                    "g.superseded_at > ?) AND NOT g.retired ORDER BY g.key",
                    [self.generation, self.generation],
                )
            )

    def overview_cohort(self, key):
        """{key, periods, series: [{meta, rank_points}]} of one cohort (formerly an overview group object)."""
        from .overview import _rank_points

        with self.db.read() as con:
            groups = _rows(
                con.con.execute(
                    "SELECT g.key, g.source, g.frequency, g.periods, g.members_json FROM energy_overview_groups g "
                    "WHERE g.key = ? AND g.generation <= ? AND (g.superseded_at IS NULL OR g.superseded_at > ?) "
                    "AND NOT g.retired",
                    [key, self.generation, self.generation],
                )
            )
            if not groups:
                raise SeriesNotFound("Overview cohort not found")
            group = groups[0]
            members = json.loads(group["members_json"])
            points = points_many(
                con.con, [m["id"] for m in members], self.cutoff(group["source"])
            )
        series = [
            dict(
                meta=m,
                rank_points=_rank_points(
                    [
                        dict(date=r["period"], value=r["value"], revision_id=r["id"])
                        for r in points.get(m["id"], [])
                    ],
                    m["frequency"],
                ),
            )
            for m in members
        ]
        return dict(key=key, periods=list(group["periods"]), series=series)


def reproduce(root, reference, *, include_fred_archive=True):
    """The history payload of a saved ``energy-db`` input reference, re-read at its generation's revision cutoff and
    verified against its recorded fingerprint (raises IntegrityError otherwise)."""
    with Catalog(root).at(reference["generation"]) as view:
        row = view._derived_row(reference["series_id"])
        if row["source"] == "FRED" and not include_fred_archive:
            raise SeriesNotFound(
                "Retired FRED input is unavailable through this endpoint"
            )
        payload, content = view._payload(row, reference["revision_cutoff"])
    if fingerprint(content) != reference["sha256"]:
        raise IntegrityError(
            f"energy input {reference['series_id']} at generation {reference['generation']} "
            f"(revision {reference['revision_cutoff']}) does not match {reference['sha256']}"
        )
    return payload

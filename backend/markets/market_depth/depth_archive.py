"""Query Depth Archive's immutable publication without importing its event archive."""

from .archive_paths import archive_file, archive_path, open_archive_file
from .compatibility import REPLAY_RECIPE
from .coverage import SUPPLIED_ELSEWHERE

from calendar import monthrange
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import rmtree
from tempfile import TemporaryDirectory
from time import time

import duckdb

from backend.common.common import atomic_write_json
import pyarrow as pa
import pyarrow.parquet as pq

from backend.common.common import ROOT
from backend.markets.market_depth.archive_queries import event_db, records
from backend.markets.market_depth import depth_import, history
from backend.markets.market_depth.api import _withheld_sql

FUTURE = re.compile(r"^(.+)([FGHJKMNQUVXZ][0-9]{1,4})$")
# Raw schema 1 uses the existing Depth Archive event spelling. Preserve native counts in addition to roles.
ROLES = {
    "INSTRUMENT_ADDED": "subscription",
    "DEPTH": "level_set",
    "MBO_SEND": "order_add",
    "MBO_REPLACE": "order_replace",
    "MBO_CANCEL": "order_remove",
    "TRADE": "trade",
}


# Earlier versions used these cache keys before the replay module moved.
# Replay semantics are identical. Match the exact current producer/replay
# digest before considering either historical recipe.
EQUIVALENT_RECIPES = {
    "d18232edf25d658517846b9c240dfc4e3e54d54ad40204761af9b07f2b5f15bf": (
        "c8aad8bf328246c81752f7952ab9c378150185b15c94543fc3d9de01b5d21fe8",
        "6bf3c9edca696411c4e63443b84723392c6bbe6ba3e567f83baa5c3cc9ad8b29",
    )
}


# Small tables of an immutable publication that every page reads. They are stored in hundreds of
# partition files, which a busy archive drive can take a minute to list.
LOCAL_TABLES = (
    "coverage_daily",
    "coverage_gaps",
    "recording_segments",
    "liquidity_sessions",
)
LOCAL_CATALOG = "market_depth_catalog"
LOCAL_CATALOGS_KEPT = 3


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"


class DepthArchive:
    source = history.SOURCES[0]
    state = None

    def __init__(
        self, config=None, *, generation=None, state=None, publication_document=None
    ):
        self.state = state or (ROOT / "state" if config is None else None)
        self.config = config or viewer_config()
        if not self.config.data_root.is_dir():
            raise depth_import.NotConfigured("The Depth Archive is offline")
        self.root = self.config.data_root.resolve()
        if publication_document is not None:
            document = depth_import.validate_catalog(publication_document, native=True)
        elif generation is None:
            document = depth_import.load_catalog(self.config)
        else:
            try:
                document = json.loads(
                    self._generation_path(state, generation).read_text()
                )
                if self._generation_key(document) != generation:
                    raise ValueError("Archive generation identity differs")
                depth_import.validate_catalog(document)
            except (OSError, ValueError, depth_import.CatalogError) as exc:
                raise LookupError(
                    "Saved archive generation not found or unavailable"
                ) from exc
        self._contract = document["contract"]
        self._version = document["version"]
        self.publication = document.get("publication") or {}
        self.revision = self.publication.get("dataset_version")
        if not self.publication.get("liquidity"):
            raise depth_import.NotConfigured(
                "No published Depth Archive liquidity catalog is available"
            )
        self.run = self.archive_path(self.publication["liquidity"])
        try:
            with open_archive_file(archive_file(self.run, "build.json")) as stream:
                build = stream.read()
            self._build_fingerprint = sha256(build).hexdigest()
            if (
                generation is not None
                and document.get("build_fingerprint") != self._build_fingerprint
            ):
                raise ValueError("Saved archive generation build differs")
            self.build = json.loads(build)
        except (OSError, ValueError) as exc:
            if generation is not None:
                raise LookupError(
                    "Saved archive generation not found or unavailable"
                ) from exc
            raise depth_import.CatalogError(
                "The published Depth Archive liquidity build metadata is unavailable"
            ) from exc
        if not isinstance(self.build, dict) or not isinstance(
            self.build.get("settings", {}), dict
        ):
            raise depth_import.CatalogError(
                "Invalid Depth Archive liquidity build metadata"
            )
        self.stale_ns = self.build.get("settings", {}).get(
            "gap_ns", 60 * history.SECOND
        )
        if not isinstance(self.stale_ns, int) or self.stale_ns <= 0:
            raise depth_import.CatalogError(
                "Invalid staleness in the published coverage settings"
            )
        self.recordings = {
            row["source"]: row for row in document["recordings"] if row.get("artifact")
        }

    @staticmethod
    def _generation_key(document):
        return sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _generation_path(state, generation):
        if not re.fullmatch(r"[a-f0-9]{64}", generation):
            raise ValueError("Invalid archive generation")
        return state / "market_depth_research_generations" / f"{generation}.json"

    def pin(self, state):
        """Retain a pointer to an immutable archive publication."""
        fields = (
            "source",
            "artifact",
            "rows",
            "schema_version",
            "status",
            "raw_sha256",
            "output_sha256",
        )
        document = dict(
            contract=self._contract,
            version=self._version,
            publication=self.publication,
            build_fingerprint=self._build_fingerprint,
            recordings=[
                {name: raw[name] for name in fields if name in raw}
                for _, raw in sorted(self.recordings.items())
            ],
        )
        generation = self._generation_key(document)
        path = self._generation_path(state, generation)
        if not path.is_file():
            atomic_write_json(document, path)
        return generation

    def archive_path(self, relative):
        return archive_path(self.root, relative)

    @contextmanager
    def catalog(self):
        try:
            path = archive_file(self.run, "liquidity.duckdb")
        except FileNotFoundError as exc:
            raise depth_import.NotConfigured(
                "The published Depth Archive liquidity database is offline"
            ) from exc
        with self._open_catalog(self._local_catalog(path) or path) as db:
            yield db

    @contextmanager
    def _open_catalog(self, path, *, read_only=True):
        with duckdb.connect(
            str(path),
            read_only=read_only,
            config={"threads": 2, "memory_limit": "384MiB"},
        ) as db:
            db.execute("SET enable_progress_bar = false")
            db.execute("SET file_search_path = ?", [str(self.run)])
            yield db

    def _local_catalog(self, source):
        """Copy the publication's small tables to local state once; larger ones stay in the archive."""
        if self.state is None:
            return None
        identity = json.dumps([str(self.run), self._build_fingerprint])
        directory = self.state / LOCAL_CATALOG
        path = directory / f"{sha256(identity.encode()).hexdigest()}.duckdb"
        if path.is_file():
            return path
        try:
            directory.mkdir(parents=True, exist_ok=True)
            # A cancelled request can leave its draft behind.
            for draft in directory.glob(".partial-*"):
                if draft.stat().st_mtime < time() - 3600:
                    rmtree(draft, ignore_errors=True)
            with TemporaryDirectory(prefix=".partial-", dir=directory) as temp:
                draft = Path(temp) / path.name
                with self._open_catalog(draft, read_only=False) as db:
                    db.execute(f"ATTACH {_literal(source)} AS archive (READ_ONLY)")
                    views = dict(
                        db.execute(
                            "SELECT view_name, sql FROM duckdb_views() "
                            "WHERE database_name = 'archive' AND NOT internal"
                        ).fetchall()
                    )
                    db.execute("USE archive")
                    for name in LOCAL_TABLES:
                        if name in views:
                            db.execute(
                                f'CREATE TABLE "{path.stem}".main.{name} AS '
                                f"SELECT * FROM archive.main.{name}"
                            )
                    db.execute(f'USE "{path.stem}"')
                    db.execute("DETACH archive")
                    for name, sql in views.items():
                        if name not in LOCAL_TABLES:
                            db.execute(sql)
                draft.replace(path)
            for old in sorted(
                directory.glob("*.duckdb"), key=lambda item: -item.stat().st_mtime
            )[LOCAL_CATALOGS_KEPT:]:
                old.unlink(missing_ok=True)
        except (OSError, duckdb.Error):
            return None
        return path

    @staticmethod
    def contract(exchange, symbol, kind, latest):
        match = (
            FUTURE.fullmatch(symbol.removesuffix(f".{exchange}"))
            if (kind or "").split("@", 1)[0] in ("FUT", "FUTURES")
            else None
        )
        root, delivery = match.groups() if match else (symbol, None)
        return history.Contract(
            f"{exchange}:{symbol}",
            root,
            symbol,
            exchange,
            delivery,
            latest,
            history.asset_class(exchange, root, kind),
            kind,
        )

    def inventory(self, *, selection=False, connection=None):
        if selection:
            return self.selection_inventory()
        with self.catalog() if connection is None else nullcontext(connection) as db:
            rows = db.execute("""
                SELECT exchange, symbol, any_value(instrument_type), max(session_date)
                FROM coverage_daily AS daily
                LEFT JOIN (
                    SELECT exchange, symbol, any_value(instrument_type) AS instrument_type
                    FROM recording_segments GROUP BY exchange, symbol
                ) AS types USING (exchange, symbol)
                GROUP BY exchange, symbol ORDER BY exchange, symbol
            """).fetchall()
        return dict(
            source=asdict(self.source),
            sources=[asdict(source) for source in history.SOURCES],
            revision=self.revision,
            contracts=[asdict(self.contract(*row)) for row in rows],
        )

    def selection_inventory(self, now=None):
        """List contracts with their whole recorded history.

        Usable time has a verified order book. Observed time can lack one, for example
        right after an outage.
        """
        from .selection import expiry, selection_catalog

        now = now or datetime.now(timezone.utc)
        cutoff = now.date() - timedelta(days=6)
        with self.catalog() as db:
            rows = db.execute(
                """
                WITH types AS (
                    SELECT exchange, symbol, any_value(instrument_type) AS kind,
                           list(DISTINCT alias ORDER BY alias) AS aliases,
                           sum(recording_ns - book_unverified_ns)::BIGINT AS usable_ns
                    FROM recording_segments GROUP BY exchange, symbol
                )
                SELECT exchange, symbol, kind,
                       max(session_date) FILTER (WHERE first_recorded_ns IS NOT NULL),
                       any_value(session_rule),
                       coalesce(min(session_date) FILTER (WHERE first_recorded_ns IS NOT NULL), min(session_date)),
                       {
                           'recorded_dates': count(first_recorded_ns),
                           'complete_dates': count(first_recorded_ns)
                               FILTER (WHERE session_status = 'complete'),
                           'partial_dates': count(first_recorded_ns)
                               FILTER (WHERE session_status IN ('partial', 'incomplete')),
                           'quarantined_dates': count(*) FILTER (WHERE session_status = 'quarantined'),
                           'observed_ns': sum(observed_ns)::BIGINT,
                           'usable_ns': coalesce(any_value(usable_ns), 0),
                           'missing_ns': sum(missing_ns)::BIGINT
                       },
                       aliases,
                       coalesce(sum(observed_ns) FILTER (WHERE session_date >= ?), 0)
                FROM coverage_daily LEFT JOIN types USING (exchange, symbol)
                GROUP BY exchange, symbol, kind, aliases ORDER BY exchange, symbol
            """,
                [cutoff],
            ).fetchall()
            contracts = [
                (self.contract(exchange, symbol, kind, latest), rule, first)
                for exchange, symbol, kind, latest, rule, first, *_ in rows
            ]
            activity = {
                contract.id: (row[-1], 0)
                for (contract, _, _), row in zip(contracts, rows)
            }
            # Only read the price-level volume rollup when multiple tradeable contracts
            # have recent depth to compare. It measures matched MBO executions.
            observed = Counter(
                (contract.exchange, contract.root)
                for contract, _, _ in contracts
                if activity[contract.id][0] and (end := expiry(contract)) and end > now
            )
            if any(count > 1 for count in observed.values()):
                for exchange, symbol, quantity in db.execute(
                    """
                    SELECT exchange, symbol, sum(executed_volume)
                    FROM liquidity_daily WHERE session_date >= ?
                    GROUP BY exchange, symbol
                """,
                    [cutoff],
                ).fetchall():
                    key = f"{exchange}:{symbol}"
                    if key in activity:
                        activity[key] = (activity[key][0], quantity or 0)
        metadata, automatic = selection_catalog(contracts, activity, now)
        return dict(
            source=asdict(self.source),
            sources=[asdict(source) for source in history.SOURCES],
            revision=self.revision,
            automatic=automatic,
            contracts=[
                dict(
                    asdict(contract),
                    **{key: value for key, value in info.items() if key != "id"},
                    session_rule=rule,
                    aliases=row[-2] or [],
                    history=row[-3],
                )
                for (contract, rule, _), info, row in zip(contracts, metadata, rows)
            ],
        )

    @staticmethod
    def contract_parts(contract):
        exchange, delimiter, symbol = contract.partition(":")
        if not delimiter:
            raise LookupError("Contract not found")
        return exchange, symbol

    def calendar(self, contract, start, end=None):
        end = end or start.replace(day=monthrange(start.year, start.month)[1])
        if not 0 <= (end - start).days <= 366:
            raise ValueError("Choose a date range of up to one year")
        exchange_symbol = self.contract_parts(contract)
        with self.catalog() as db:
            days = records(
                db,
                """
                SELECT session_date, session_rule, session_start_ns, session_end_ns,
                       session_status, coverage_pct, observed_ns, missing_ns, closed_ns, outage_count,
                       first_recorded_ns, last_recorded_ns, coalesce(usable_ns, 0) AS usable_ns
                FROM coverage_daily LEFT JOIN (
                    SELECT exchange, symbol, session_date,
                           sum(recording_ns - book_unverified_ns)::BIGINT AS usable_ns
                    FROM recording_segments WHERE exchange = ? AND symbol = ? GROUP BY ALL
                ) USING (exchange, symbol, session_date)
                WHERE exchange = ? AND symbol = ? AND session_date BETWEEN ? AND ?
                ORDER BY session_date
            """,
                [*exchange_symbol, *exchange_symbol, start, end],
            )
            first, last, rule = db.execute(
                """
                SELECT min(first_recorded_ns), max(last_recorded_ns), any_value(session_rule)
                FROM coverage_daily WHERE exchange = ? AND symbol = ?
                """,
                exchange_symbol,
            ).fetchone()
        from .selection import closed_dates

        return dict(
            contract=contract,
            revision=self.revision,
            closed_dates=closed_dates(start, end, rule),
            days=days,
            earliest_ns=first,
            latest_ns=last,
            session_rule=rule,
        )

    def session_metadata(self, db, key):
        parameters = [*self.contract_parts(key.contract), key.trading_date]
        daily = records(
            db,
            """
            SELECT session_date, session_rule, session_start_ns, session_end_ns, session_status,
                   coverage_pct, observed_ns, missing_ns, closed_ns, quality_flags
            FROM coverage_daily WHERE exchange = ? AND symbol = ? AND session_date = ?
        """,
            parameters,
        )
        if not daily:
            raise LookupError("Trading session not found")
        captures = records(
            db,
            """
            SELECT source, alias, max(tick_size) AS tick_size, max(size_multiplier) AS size_multiplier,
                   min(first_event_ns) AS first_event_ns, max(last_event_ns) AS last_event_ns,
                   sum(recording_ns)::BIGINT AS recording_ns,
                   sum(book_unverified_ns)::BIGINT AS book_unverified_ns,
                   count(DISTINCT tick_size) AS tick_sizes, count(DISTINCT size_multiplier) AS size_multipliers
            FROM recording_segments WHERE exchange = ? AND symbol = ? AND session_date = ?
            GROUP BY source, alias ORDER BY first_event_ns, source, alias
        """,
            parameters,
        )
        return daily[0], captures

    def capture(self, row, session, require_local=True):
        raw = self.recordings.get(row["source"])
        selection = self.publication["sources"].get(row["source"], {})
        spans = selection.get("spans", [])
        pinned = (
            raw
            and raw["artifact"] in self.build.get("raw_parquet", ())
            and spans == self.build.get("canonical_spans", {}).get(row["source"])
        )
        withheld = [
            gap for gap in selection.get("withheld", []) if gap["alias"] == row["alias"]
        ]
        reason = None
        if not raw or not spans:
            reason = "No raw generation in this publication"
        elif not pinned:
            reason = "The published capture is awaiting a matching raw generation"
            raw = None
        elif require_local and not self.archive_path(raw["artifact"]).is_file():
            reason = "The published raw generation is offline"
        elif spans != [[0, raw["rows"]]] or any(
            gap["start_ns"] < session["session_end_ns"]
            and gap.get("reason") not in SUPPLIED_ELSEWHERE
            for gap in withheld
        ):
            reason = "This capture requires replay across publication cuts"
        elif row["tick_sizes"] != 1 or row["size_multipliers"] != 1:
            reason = "The capture changes price or quantity units"
        start = max(
            session["session_start_ns"],
            row["first_event_ns"] // history.SECOND * history.SECOND,
        )
        end = min(
            session["session_end_ns"],
            row["last_event_ns"] + 1,
            start + 15 * 60 * history.SECOND,
        )
        row.update(
            id=f"{row['source']}:{row['alias']}",
            replay_unavailable=reason,
            default_start_ns=start,
            default_end_ns=end,
            artifact=raw["artifact"] if raw else None,
            fingerprint=raw.get("output_sha256") if raw else None,
            raw_sha256=raw.get("raw_sha256") if raw else None,
            schema_version=raw.get("schema_version") if raw else None,
            capture_status=raw.get("status") if raw else None,
        )
        return raw, spans, withheld

    def raw_path(self, raw):
        path = archive_file(self.root, raw["artifact"])
        with open_archive_file(path) as stream, pq.ParquetFile(stream) as parquet:
            if (
                parquet.metadata.num_rows != raw["rows"]
                or raw.get("schema_version") != "1"
                or depth_import.schema_version(parquet) != "1"
            ):
                raise depth_import.CatalogError(
                    "The raw Parquet footer differs from the published generation"
                )
        return path

    def session(self, key):
        with self.catalog() as db:
            daily, captures = self.session_metadata(db, key)
            gaps = records(
                db,
                """
                SELECT source, alias, start_ns, end_ns, reason, confidence, scope
                FROM coverage_gaps WHERE exchange = ? AND symbol = ? AND session_date = ?
                ORDER BY start_ns, end_ns, source, alias, reason
            """,
                [*self.contract_parts(key.contract), key.trading_date],
            )
        counts = Counter()
        counts_complete = bool(captures)
        for row in captures:
            raw, spans, withheld = self.capture(row, daily)
            row["native_counts"] = None
            if not raw or not spans or not self.archive_path(raw["artifact"]).is_file():
                counts_complete = False
                continue
            try:
                path = self.raw_path(raw)
            except (OSError, pa.ArrowException, depth_import.CatalogError) as error:
                counts_complete = False
                row["replay_unavailable"] = str(error)
                continue
            # Sequence spans and withheld aliases use the same half-open semantics as the native event API.
            retained = " OR ".join(
                f"(sequence >= {int(low)} AND sequence < {int(high)})"
                for low, high in spans
            )
            with event_db() as db:
                event_rows = db.execute(
                    f"""
                    SELECT type, count(*) FROM read_parquet(?)
                    WHERE alias = ? AND timestamp_ns >= ? AND timestamp_ns < ?
                      AND ({retained}) AND NOT {_withheld_sql(withheld)}
                    GROUP BY type ORDER BY type
                """,
                    [
                        str(path),
                        row["alias"],
                        daily["session_start_ns"],
                        daily["session_end_ns"],
                    ],
                ).fetchall()
            row["native_counts"] = dict(event_rows)
            counts.update(row["native_counts"])
        return dict(
            **daily,
            source=asdict(self.source),
            contract=key.contract,
            revision=self.revision,
            captures=captures,
            gaps=gaps,
            native_counts=dict(counts) if counts_complete else None,
            event_count=sum(counts.values()) if counts_complete else None,
            event_roles=sorted({ROLES[kind] for kind in counts if kind in ROLES}),
        )

    @cached_property
    def heatmap_recipe(self):
        return REPLAY_RECIPE

    @property
    def equivalent_recipes(self):
        return EQUIVALENT_RECIPES.get(self.heatmap_recipe, ())

    def heatmap(self, contract, first=None, last=None, start=None, end=None, **options):
        from backend.markets.market_depth import heatmap
        from backend.markets.market_depth.archive_heatmap import CACHE, plan

        bounds, entries = plan(
            self, contract, first, last, cache=ROOT / "state" / CACHE, legacy=True
        )
        result = heatmap.viewport(
            ROOT / "state" / CACHE,
            [entry[0] for entry in entries],
            bounds,
            start,
            end,
            **options,
        )
        if (
            options.get("numeric")
            and first is not None
            and first == last
            and (
                result["progress"]["preparing"]
                or result.get("liquidity_status") == "legacy"
            )
        ):
            from backend.markets.market_depth.preparation_records import request_heatmap

            request_heatmap(ROOT / "state", self, contract, first)
        return result


def viewer_config():
    return depth_import.host_config(ROOT)

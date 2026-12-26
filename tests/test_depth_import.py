"""Catalog verification, native import, resumption and historical queries."""

from hashlib import sha256
import json
from pathlib import Path
import threading

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import backend.storage as storage
from backend.markets.market_depth import api, depth_import
from backend.markets.market_depth.depth_import import (
    EVENTS,
    GENERATIONS,
    INSTRUMENTS,
    PUBLICATIONS,
    RECORDINGS,
)
from backend.markets.market_depth.__main__ import main as cli

NS = 1_000_000_000
T0 = 1_795_000_000 * NS


def raw_table(rows):
    """Rows in the producer's raw event layout with its schema metadata."""
    schema = pa.schema(
        [
            ("sequence", pa.int64()),
            ("offset", pa.int64()),
            ("record_bytes", pa.int64()),
            ("tag", pa.int16()),
            ("type", pa.string()),
            ("timestamp_ns", pa.int64()),
            ("raw_record", pa.large_binary()),
            ("alias", pa.string()),
            ("order_id", pa.string()),
            ("is_bid", pa.bool_()),
            ("price_ticks", pa.float64()),
            ("quantity", pa.int32()),
            ("pips", pa.float64()),
            ("size_multiplier", pa.float64()),
        ],
        metadata={b"depth.schema_version": b"1"},
    )
    return pa.Table.from_pylist(rows, schema=schema)


def event(
    sequence, ts, kind="DEPTH", alias="CLF7", order=None, price=7000.0, quantity=5
):
    tags = {
        "INSTRUMENT_ADDED": 0,
        "TRADE": 1,
        "DEPTH": 2,
        "MBO_SEND": 11,
        "MBO_CANCEL": 13,
    }
    raw = f"{kind}|{sequence}|{ts}|{alias}|{order}|{price}|{quantity}".encode()
    return dict(
        sequence=sequence,
        offset=sequence * 32,
        record_bytes=len(raw),
        tag=tags[kind],
        type=kind,
        timestamp_ns=ts,
        raw_record=raw,
        alias=alias,
        order_id=order,
        is_bid=True,
        price_ticks=price,
        quantity=quantity,
        pips=0.01 if kind == "INSTRUMENT_ADDED" else None,
    )


class Producer:
    """A user-supplied Depth Archive with raw Parquet and a publication catalog."""

    def __init__(self, path):
        self.root = path
        (path / "parquet").mkdir(parents=True)
        self.recordings, self.publication, self.generations = [], None, []

    def add(
        self, source, rows, status="complete", spans=None, withheld=(), alias="CLF7"
    ):
        path = self.root / "parquet" / f"{source}.parquet"
        pq.write_table(raw_table(rows), path)
        digest = sha256(b"".join(r["raw_record"] for r in rows)).hexdigest()
        stamps = [r["timestamp_ns"] for r in rows]
        self.recordings.append(
            dict(
                source=source,
                status=status,
                rows=len(rows),
                schema_version="1",
                raw_sha256=digest,
                output_sha256=sha256(path.read_bytes()).hexdigest(),
                file_sha256=sha256(source.encode()).hexdigest(),
                raw_published_at="2026-12-01T00:00:00Z",
                failure_kind=None,
                error=None,
                artifact=f"parquet/{source}.parquet",
                coverage=dict(
                    rows=len(rows),
                    min_timestamp_ns=min(stamps),
                    max_timestamp_ns=max(stamps),
                    instruments=[
                        dict(
                            alias=alias,
                            symbol=alias,
                            exchange="NYMEX",
                            instrument_type="FUTURES",
                            rows=len(rows),
                            min_timestamp_ns=min(stamps),
                            max_timestamp_ns=max(stamps),
                            trading_dates=["2026-11-18"],
                        )
                    ],
                ),
                recovery={"verified_frames": 3} if status == "partial" else None,
            )
        )
        self.publication = self.publication or dict(
            id=1,
            dataset_version="v1",
            published_at="2026-12-01T00:00:00Z",
            canonical_key="k",
            liquidity=None,
            liquidity_identity=None,
            algorithms={"canonical": 1},
            sources={},
            exclusions=[],
        )
        self.publication["sources"][source] = dict(
            spans=spans if spans is not None else [[0, len(rows)]],
            withheld=list(withheld),
        )
        (self.root / depth_import.CATALOG).write_text(json.dumps(self.catalog()))
        return path

    def fail(self, source):
        self.recordings.append(
            dict(
                source=source,
                status="failed",
                rows=None,
                schema_version=None,
                raw_sha256=None,
                output_sha256=None,
                file_sha256=None,
                raw_published_at=None,
                failure_kind="permanent",
                error="unknown event tag 99",
                artifact=None,
                coverage=None,
                recovery=None,
            )
        )

        (self.root / depth_import.CATALOG).write_text(json.dumps(self.catalog()))

    def catalog(self):
        return json.loads(
            json.dumps(
                dict(
                    contract=depth_import.CONTRACT,
                    version=1,
                    raw_schema_version="1",
                    recordings=self.recordings,
                    generations=self.generations,
                    publication=self.publication,
                )
            )
        )


@pytest.fixture()
def root(tmp_path):
    return tmp_path / "app"


@pytest.fixture()
def producer(tmp_path):
    return Producer(tmp_path / "depth_archive")


@pytest.fixture()
def config(producer):
    return depth_import.Config(producer.root)


def recorded(root, sql, params=(), database="market_depth"):
    with storage.for_root(root).read(database) as con:
        return con.execute(sql, list(params)).fetchall()


def day(producer):
    rows = [
        event(0, T0, "INSTRUMENT_ADDED"),
        event(1, T0 + 1, "DEPTH", price=7000),
        event(2, T0 + 2, "MBO_SEND", order="A1", price=7001),
        event(3, T0 + 3, "TRADE", price=7001, quantity=2),
        event(4, T0 + 3, "TRADE", price=7001, quantity=1),
        event(5, T0 + 10 * NS, "MBO_CANCEL", order="A1"),
    ]
    return producer.add("day.depth", rows)


class TestRegistration:
    def test_catalog_is_registered_in_its_own_database_with_verified_checksums(
        self, root, producer, config
    ):
        day(producer)
        producer.fail("broken.depth")
        report = depth_import.register(root, producer.catalog(), producer.root)
        assert (report.recordings, report.rows, report.verified, report.problems) == (
            2,
            6,
            1,
            0,
        )
        assert storage.for_root(root).route(depth_import.DATASET) == "market_depth"
        rows = dict(recorded(root, f"SELECT source, verification FROM {RECORDINGS}"))
        assert rows == {"day.depth": "verified", "broken.depth": "failed"}
        ((digest, verified, rows_, spans),) = recorded(
            root,
            f"SELECT output_sha256, verified_sha256, verified_rows, canonical_spans FROM {RECORDINGS} "
            "WHERE source = 'day.depth'",
        )
        assert digest == verified and rows_ == 6 and json.loads(spans) == [[0, 6]]
        assert recorded(root, f"SELECT alias, exchange, rows FROM {INSTRUMENTS}") == [
            ("CLF7", "NYMEX", 6)
        ]
        assert recorded(
            root, f"SELECT publication_id, dataset_version FROM {PUBLICATIONS}"
        ) == [(1, "v1")]
        checkpoint = recorded(
            root,
            "SELECT complete, cursor FROM _ingest_checkpoints WHERE dataset = ?",
            [depth_import.DATASET],
        )
        assert (
            checkpoint[0][0] is True
            and json.loads(checkpoint[0][1])["publication_id"] == 1
        )
        # Only backend.markets.market_depth.duckdb was written; no events were copied into it.
        assert {"events", "raw_record"}.isdisjoint(
            name
            for (name,) in recorded(
                root,
                "SELECT column_name FROM duckdb_columns() "
                f"WHERE table_name = '{RECORDINGS}'",
            )
        )
        st = storage.for_root(root)
        assert st.database("market_depth").path.name == "market_depth.duckdb"
        assert st.database("market_depth").path.exists()
        assert not st.database("options").path.exists(), (
            "registration touched another database"
        )

    def test_reregistering_an_unchanged_catalog_changes_nothing_and_reads_footers_only(
        self, root, producer, monkeypatch
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        before = recorded(root, f"SELECT * FROM {RECORDINGS}")
        monkeypatch.setattr(
            depth_import,
            "file_sha256",
            lambda path: pytest.fail("unchanged file rehashed"),
        )
        report = depth_import.register(root, producer.catalog(), producer.root)
        assert (
            report.inserted,
            report.revised,
            report.hashed,
            report.new_publication,
        ) == (0, 0, 0, False)
        assert recorded(root, f"SELECT * FROM {RECORDINGS}") == before

    def test_an_interrupted_run_resumes_without_duplicates_or_rehashing_finished_recordings(
        self, root, producer, monkeypatch
    ):
        day(producer)
        producer.add(
            "next.depth",
            [
                event(0, T0 + 86_400 * NS, "INSTRUMENT_ADDED"),
                event(1, T0 + 86_401 * NS),
            ],
        )
        real = depth_import.file_sha256
        calls = []

        def crash_on_second(stream):
            calls.append(True)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(stream)

        monkeypatch.setattr(depth_import, "file_sha256", crash_on_second)
        with pytest.raises(KeyboardInterrupt):
            depth_import.register(root, producer.catalog(), producer.root)
        assert api.recordings(root).empty
        assert api.events(root, canonical=False, include_live=False).num_rows == 0
        assert api.publication(root) is None
        assert recorded(
            root, f"SELECT source FROM {depth_import.STAGED_RECORDINGS}"
        ) == [("day.depth",)]
        assert recorded(root, "SELECT scope, complete FROM _ingest_checkpoints") == [
            ("staging", False)
        ]
        calls.clear()
        monkeypatch.setattr(
            depth_import,
            "file_sha256",
            lambda stream: calls.append(True) or real(stream),
        )
        report = depth_import.register(root, producer.catalog(), producer.root)
        assert calls == [True] and report.imported == 1 and report.inserted == 2
        assert recorded(
            root,
            f"SELECT source, count(*) FROM {RECORDINGS} GROUP BY source ORDER BY source",
        ) == [("day.depth", 1), ("next.depth", 1)]

    def test_damaged_or_missing_parquet_is_recorded_and_never_served(
        self, root, producer, config
    ):
        path = day(producer)
        producer.add("gone.depth", [event(0, T0 + 5 * NS)]).unlink()
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        path.write_bytes(bytes(data))
        report = depth_import.register(
            root, producer.catalog(), producer.root, log=lambda *_: None
        )
        assert report.problems == 2
        assert [error["item"] for error in report.errors] == ["day.depth", "gone.depth"]
        assert api.recordings(root).empty and api.publication(root) is None
        assert api.events(root, config=config).num_rows == 0

    def test_retired_recordings_and_generations_are_kept(self, root, producer):
        day(producer)
        producer.generations = [
            dict(
                source="day.depth",
                artifact="parquet/day.depth.parquet",
                published_at=None,
                status="complete",
                schema_version="1",
                rows=6,
                raw_sha256="x",
                output_sha256="y",
                file_sha256="z",
                source_fingerprint="[1]",
                recovery=None,
            )
        ]
        depth_import.register(root, producer.catalog(), producer.root)
        producer.recordings, producer.publication = [], None
        report = depth_import.register(root, producer.catalog(), producer.root)
        assert report.retired == 1
        assert recorded(
            root, f"SELECT current, retired_at IS NOT NULL FROM {RECORDINGS}"
        ) == [(False, True)]
        assert recorded(root, f"SELECT count(*) FROM {GENERATIONS}") == [(1,)]

    def test_registration_does_not_wait_for_writers_of_other_databases(
        self, root, producer
    ):
        day(producer)
        st = storage.for_root(root)
        held, release = threading.Event(), threading.Event()

        def options_writer():
            with st.write("options", priority="urgent") as con:
                con.execute("SELECT 1")
                held.set()
                release.wait(30)

        thread = threading.Thread(target=options_writer)
        thread.start()
        try:
            assert held.wait(30)
            done = threading.Event()
            worker = threading.Thread(
                target=lambda: (
                    depth_import.register(root, producer.catalog(), producer.root),
                    done.set(),
                )
            )
            worker.start()
            assert done.wait(60), "registration blocked by an options write lease"
            worker.join()
        finally:
            release.set()
            thread.join()


class TestNativeImport:
    def test_import_is_idempotent_and_a_regenerated_recording_replaces_its_rows(
        self, root, producer, config
    ):
        day(producer)
        first = depth_import.register(
            root, producer.catalog(), producer.root, log=lambda line: None
        )
        assert (first.imported, first.imported_rows) == (1, 6)
        again = depth_import.register(
            root, producer.catalog(), producer.root, log=lambda line: None
        )
        assert (again.imported, again.inserted, again.revised) == (0, 0, 0)
        # The producer re-decodes the recording into a new generation with one more event.
        producer.recordings.clear()
        rows = [event(i, T0 + i, "DEPTH") for i in range(7)]
        producer.add("day.depth", rows)
        depth_import.register(
            root, producer.catalog(), producer.root, log=lambda line: None
        )
        assert recorded(
            root, f"SELECT count(*), count(DISTINCT sequence) FROM {EVENTS}"
        ) == [(7, 7)]
        result = depth_import.reconcile(
            root, config, deep=True, document=producer.catalog()
        )
        assert (
            not result["differences"]
            and result["totals"]["imported"] == 1
            and result["totals"]["native_rows"] == 7
        )

    def test_a_failed_import_rolls_back_the_recording_and_the_next_run_imports_it(
        self, root, producer, monkeypatch
    ):
        day(producer)
        real = depth_import.import_events

        def broken(con, data_root, recording):
            real(con, data_root, recording)
            raise depth_import.CatalogError(
                "disk full"
            )  # after the rows were inserted, before commit

        monkeypatch.setattr(depth_import, "import_events", broken)
        lines = []
        report = depth_import.register(
            root, producer.catalog(), producer.root, log=lines.append
        )
        assert report.problems == 1 and "import failed: disk full" in lines[0]
        assert recorded(root, f"SELECT count(*) FROM {EVENTS}") == [(0,)]
        assert recorded(root, f"SELECT count(*) FROM {RECORDINGS}") == [(0,)]
        monkeypatch.setattr(depth_import, "import_events", real)
        assert (
            depth_import.register(
                root, producer.catalog(), producer.root, log=lines.append
            ).imported
            == 1
        )
        assert recorded(root, f"SELECT count(*) FROM {EVENTS}") == [(6,)]

    @pytest.mark.parametrize("missing", ["file", "catalog entry"])
    def test_incomplete_replacement_keeps_committed_generation(
        self, root, producer, missing
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        producer.recordings.clear()
        producer.publication = None
        producer.add("day.depth", [event(0, T0, price=8000)], alias="new")
        absent = producer.add("absent.depth", [event(0, T0 + 1)])
        producer.publication.update(id=2, dataset_version="v2")
        document = producer.catalog()
        if missing == "file":
            absent.unlink()
        else:
            document["recordings"].pop()

        report = depth_import.register(root, document, producer.root)
        assert (report.problems, report.imported, report.new_publication) == (
            1,
            1,
            False,
        )
        assert report.errors[0]["item"] == "absent.depth"
        assert api.publication(root)["publication_id"] == 1
        assert api.recordings(root)["rows"].tolist() == [6]
        assert api.instruments(root)["alias"].tolist() == ["CLF7"]
        assert api.events(root, include_live=False).num_rows == 6
        assert recorded(
            root, "SELECT scope, complete FROM _ingest_checkpoints ORDER BY scope"
        ) == [("", True), ("staging", False)]

    def test_concurrent_reader_sees_committed_events_until_activation(
        self, root, producer
    ):
        from concurrent.futures import ThreadPoolExecutor

        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        producer.recordings.clear()
        producer.publication = None
        producer.add("day.depth", [event(0, T0, price=8000)], alias="new")
        producer.add("next.depth", [event(0, T0 + 1, price=8100)])
        producer.publication.update(id=2, dataset_version="v2")
        paused, proceed = threading.Event(), threading.Event()

        def progress(done, *_):
            if done == 1:
                paused.set()
                assert proceed.wait(20)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                depth_import.register,
                root,
                producer.catalog(),
                producer.root,
                progress=progress,
            )
            try:
                assert paused.wait(20)
                assert api.publication(root)["publication_id"] == 1
                assert (
                    api.events(root, canonical=False, include_live=False).num_rows == 6
                )
                assert api.instruments(root)["alias"].tolist() == ["CLF7"]
            finally:
                proceed.set()
            assert future.result(timeout=20).new_publication
        assert api.publication(root)["publication_id"] == 2
        assert api.events(root, include_live=False)["price_ticks"].to_pylist() == [
            8000,
            8100,
        ]
        assert set(api.instruments(root)["alias"]) == {"CLF7", "new"}

    def test_publication_transaction_rolls_back_and_reuses_all_staged_events(
        self, root, producer, monkeypatch
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        producer.add("next.depth", [event(0, T0)])
        producer.publication.update(id=2, dataset_version="v2")
        publish = depth_import._record_publication

        def interrupted(*args):
            publish(*args)
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(depth_import, "_record_publication", interrupted)
            with pytest.raises(KeyboardInterrupt):
                depth_import.register(root, producer.catalog(), producer.root)
        assert api.publication(root)["publication_id"] == 1
        assert api.events(root, include_live=False).num_rows == 6
        report = depth_import.register(root, producer.catalog(), producer.root)
        assert (report.hashed, report.imported, report.new_publication) == (0, 0, True)
        assert api.events(root, include_live=False).num_rows == 7

    def test_book_rejects_raw_parquet_replaced_during_uncommitted_import(
        self, root, producer, config
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        producer.recordings.clear()
        producer.publication = None
        producer.add("day.depth", [event(0, T0, price=8000)])
        producer.add("missing.depth", [event(0, T0)]).unlink()
        producer.publication["id"] = 2
        assert (
            depth_import.register(root, producer.catalog(), producer.root).problems == 1
        )
        assert api.events(root, include_live=False).num_rows == 6
        with pytest.raises(depth_import.CatalogError, match="committed recording"):
            api.book(root, alias="CLF7", at_ns=T0, config=config)

    def test_events_stay_available_when_the_producer_drive_is_offline(
        self, root, producer, tmp_path
    ):
        day(producer)
        depth_import.register(
            root, producer.catalog(), producer.root, log=lambda line: None
        )
        producer.root.rename(tmp_path / "unmounted")
        got = api.events(root, alias="CLF7", types=["TRADE"], include_raw=True)
        assert got.column("sequence").to_pylist() == [3, 4]
        assert got.column("raw_record").to_pylist()[0].startswith(b"TRADE|3|")


class TestCompatibility:
    def test_unsupported_contract_versions_are_refused(self, root, producer):
        day(producer)
        document = producer.catalog()
        document["version"] = 2
        with pytest.raises(depth_import.CatalogError, match="version 2"):
            depth_import.register(root, document, producer.root)
        with pytest.raises(depth_import.CatalogError):
            depth_import.validate_catalog(
                {"contract": "other", "version": 1, "recordings": []}
            )

    def test_a_raw_schema_version_mismatch_is_not_served(self, root, producer, config):
        day(producer)
        document = producer.catalog()
        document["recordings"][0]["schema_version"] = "2"
        report = depth_import.register(
            root, document, producer.root, log=lambda *_: None
        )
        assert report.problems == 1 and "schema version" in report.errors[0]["error"]
        assert api.recordings(root).empty
        assert api.events(root, config=config).num_rows == 0

    def test_market_depth_schema_is_migrated_like_every_database(self, root):
        applied = storage.for_root(root).database("market_depth").schema_versions()
        applied_steps = {(row[0], row[1]) for row in applied}
        assert ("archive_import", 3) in applied_steps
        assert ("depth_archive", 1) in applied_steps
        with storage.for_root(root).read("market_depth") as con:
            tables = {name for (name,) in con.execute("SHOW TABLES").fetchall()}
        assert {EVENTS, GENERATIONS, INSTRUMENTS, PUBLICATIONS, RECORDINGS} <= tables
        assert not any(name.startswith("archive_import_") for name in tables)

    @pytest.mark.parametrize("staged", [False, True])
    def test_migration_preserves_existing_native_events(
        self, root, tmp_path, monkeypatch, staged
    ):
        from shutil import copytree

        shipped = Path(storage.__file__).parent / "schema"
        current, schema = tmp_path / "schema", tmp_path / "released-schema"
        copytree(shipped, current)
        target = schema / "market_depth/producer"
        target.mkdir(parents=True)
        reissued = current / "market_depth/archive_import"
        for sql in reissued.glob("000[123]_*.sql" if staged else "000[12]_*.sql"):
            released = sql.read_text().replace("archive_import_", "producer_")
            (target / sql.name).write_text(released)
            sql.with_suffix(".replaces").write_text(
                sha256(released.encode()).hexdigest()
            )
        legacy = storage.for_root(root, schema_dir=schema)
        with legacy.write("market_depth") as con:
            con.execute(
                f"""INSERT INTO producer_recordings
                    (source, artifact, status, current, verification, first_seen_at, imported_rows)
                    VALUES ('legacy.depth', 'legacy.parquet', 'complete', TRUE, 'verified', now(), 1)"""
            )
            row = event(0, T0, "MBO_SEND", order="9007199254740993", price=8000)
            event_rows = raw_table([row]).append_column(
                "source", pa.array(["legacy.depth"])
            )
            con.register("event_rows", event_rows)
            con.execute(f"INSERT INTO producer_events BY NAME SELECT * FROM event_rows")
            if staged:
                con.execute(
                    f"INSERT INTO producer_staged_events BY NAME SELECT * FROM event_rows"
                )
        legacy.release()

        monkeypatch.setattr(storage.for_root(root), "schema_dir", current)
        storage.for_root(root).database("market_depth").migrate()
        events = api.events(root, canonical=False, include_raw=True)
        assert events["source"].to_pylist() == ["legacy.depth"]
        for key in (
            "timestamp_ns",
            "order_id",
            "quantity",
            "price_ticks",
            "raw_record",
        ):
            assert events[key].to_pylist() == [row[key]]
        assert recorded(root, f"SELECT count(*) FROM {depth_import.STAGED_EVENTS}") == [
            (int(staged),)
        ]

    @pytest.mark.parametrize("legacy", [False, True])
    def test_catalog_is_read_in_place(self, producer, config, legacy):
        day(producer)
        document = producer.catalog()
        path = producer.root / depth_import.CATALOG
        if legacy:
            document["contract"] = "producer.catalog"
            path = producer.root / "producer-catalog.json"
        if legacy:
            config.catalog_path.unlink()
        path.write_text(json.dumps(document))
        assert (
            depth_import.load_catalog(config)["recordings"][0]["source"] == "day.depth"
        )
        path.write_text("invalid json")
        with pytest.raises(depth_import.CatalogError, match="Cannot read"):
            depth_import.load_catalog(config)

    @pytest.mark.parametrize(
        "reference",
        [
            "relative escape",
            "absolute inside",
            "absolute outside",
            "symlink",
            "loop",
            "directory",
            "nul",
        ],
    )
    def test_invalid_artifact_is_rejected_before_hashing_or_parsing(
        self, root, producer, tmp_path, monkeypatch, reference
    ):
        raw = day(producer)
        outside = tmp_path / "outside.parquet"
        outside.write_bytes(raw.read_bytes())
        link = producer.root / "link.parquet"
        link.symlink_to(link.name if reference == "loop" else outside)
        document = producer.catalog()
        document["recordings"][0]["artifact"] = {
            "relative escape": "../outside.parquet",
            "absolute inside": str(raw),
            "absolute outside": str(outside),
            "symlink": link.name,
            "loop": link.name,
            "directory": "parquet",
            "nul": "bad\0.parquet",
        }[reference]

        def unexpected(*args):
            pytest.fail(
                "invalid artifact was opened for Parquet verification or hashing"
            )

        monkeypatch.setattr(depth_import, "file_sha256", unexpected)
        monkeypatch.setattr(depth_import.pq, "ParquetFile", unexpected)
        report = depth_import.register(root, document, producer.root)
        assert report.problems == 1 and api.publication(root) is None

    def test_archive_root_and_artifact_symlinks_can_resolve_inside_archive(
        self, root, producer, tmp_path
    ):
        raw = day(producer)
        root_link = tmp_path / "mounted"
        root_link.symlink_to(producer.root, target_is_directory=True)
        link = producer.root / "recording.parquet"
        link.symlink_to(raw.relative_to(producer.root))
        document = producer.catalog()
        document["recordings"][0]["artifact"] = link.name
        assert depth_import.register(root, document, root_link).imported == 1
        assert api.events(root, include_live=False).num_rows == 6

    def test_catalog_symlink_outside_archive_is_rejected(
        self, producer, config, tmp_path
    ):
        day(producer)
        path = producer.root / depth_import.CATALOG
        outside = tmp_path / "catalog.json"
        path.rename(outside)
        path.symlink_to(outside)
        with pytest.raises(depth_import.CatalogError, match="outside DATA_ROOT"):
            depth_import.load_catalog(config)

    @pytest.mark.parametrize(
        "malformed",
        ["artifact", "coverage", "spans", "duplicate source", "liquidity identity"],
    )
    def test_malformed_metadata_never_activates(self, root, producer, malformed):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        document = producer.catalog()
        document["publication"]["id"] = 2
        if malformed == "artifact":
            document["recordings"][0]["artifact"] = ["parquet/day.depth.parquet"]
        elif malformed == "coverage":
            document["recordings"][0]["coverage"] = ["not a mapping"]
        elif malformed == "spans":
            document["publication"]["sources"]["day.depth"]["spans"] = [[True, 6]]
        elif malformed == "duplicate source":
            document["recordings"].append(document["recordings"][0])
        else:
            document["publication"].update(
                liquidity="liquidity/v2", liquidity_identity="{"
            )
        if malformed == "liquidity identity":
            report = depth_import.register(root, document, producer.root)
            assert report.problems == 1
        else:
            with pytest.raises(depth_import.CatalogError):
                depth_import.register(root, document, producer.root)
        assert api.publication(root)["publication_id"] == 1

    @pytest.mark.parametrize("escape", ["run", "database", "identity entry"])
    def test_liquidity_references_cannot_escape_their_directory(
        self, root, producer, tmp_path, escape
    ):
        day(producer)
        run = producer.root / "liquidity"
        run.mkdir()
        (run / "build.json").write_text("{}")
        (run / "liquidity.duckdb").touch()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "liquidity.duckdb").touch()
        document = producer.catalog()
        published = document["publication"]
        published.update(liquidity="liquidity", liquidity_identity="[]")
        if escape == "run":
            (producer.root / "link").symlink_to(outside, target_is_directory=True)
            published["liquidity"] = "link"
        elif escape == "database":
            (run / "liquidity.duckdb").unlink()
            (run / "liquidity.duckdb").symlink_to(outside / "liquidity.duckdb")
        else:
            (run / "linked.parquet").symlink_to(outside / "liquidity.duckdb")
            published["liquidity_identity"] = json.dumps(
                [["linked.parquet", ["[0,0,0]", "digest"]]]
            )
        report = depth_import.register(root, document, producer.root)
        assert report.problems == 1 and api.publication(root) is None
        assert "outside DATA_ROOT" in report.errors[0]["error"]

    def test_unconfigured_hosts_skip(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
        with pytest.raises(depth_import.NotConfigured):
            depth_import.host_config(tmp_path)


class TestHistoricalQueries:
    def test_events_keep_raw_fidelity_and_filter_by_time_alias_and_type(
        self, root, producer, config
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        table = api.events(
            root,
            alias="CLF7",
            start_ns=T0 + 1,
            end_ns=T0 + 4,
            include_raw=True,
            config=config,
        )
        assert table.column("sequence").to_pylist() == [1, 2, 3, 4]
        assert (
            table.column("raw_record").to_pylist()[1]
            == f"MBO_SEND|2|{T0 + 2}|CLF7|A1|7001|5".encode()
        )
        assert table.column("source").to_pylist() == ["day.depth"] * 4
        assert table.column("order_id").to_pylist()[1] == "A1"
        assert table.schema.field("timestamp_ns").type == pa.int64()
        trades = api.trades(root, alias="CLF7", config=config)
        # Two prints at one timestamp keep their sequence order.
        assert trades.column("sequence").to_pylist() == [3, 4]
        assert api.depth(root, config=config).column("type").to_pylist() == [
            "DEPTH",
            "MBO_SEND",
            "MBO_CANCEL",
        ]
        assert "raw_record" not in api.events(root, config=config).column_names
        assert api.events(root, alias="OTHER", config=config).num_rows == 0
        assert api.events(root, start_ns=T0 + 100 * NS, config=config).num_rows == 0

    def test_overlapping_captures_are_deduplicated_by_the_canonical_spans(
        self, root, producer, config
    ):
        rows = [event(i, T0 + i) for i in range(10)]
        producer.add("a.depth", rows, spans=[[0, 6]])
        producer.add(
            "b.depth",
            [
                dict(r, sequence=r["sequence"] - 4) for r in rows[4:]
            ],  # a second capture of the last 6 events
            spans=[[2, 6]],
        )
        depth_import.register(root, producer.catalog(), producer.root)
        canonical = api.events(root, config=config)
        assert canonical.column("timestamp_ns").to_pylist() == [
            T0 + i for i in range(10)
        ]
        assert (
            canonical.column("source").to_pylist() == ["a.depth"] * 6 + ["b.depth"] * 4
        )
        everything = api.events(root, canonical=False, config=config)
        assert everything.num_rows == 16

    def test_withheld_windows_are_dropped_or_flagged(self, root, producer, config):
        window = dict(
            alias="CLF7",
            start_ns=T0 + 2,
            end_ns=T0 + 4,
            session_date="2026-11-18",
            symbol="CLF7",
            exchange="NYMEX",
            instrument_type="FUTURES",
            conflicts=[["other.depth", "CLF7"]],
            definition_sequence=0,
            start_sequence=0,
            stop_sequence=6,
            fragment_start=0,
            reason="overlap_quarantine",
        )
        rows = [event(i, T0 + i) for i in range(6)]
        producer.add("q.depth", rows, withheld=[window])
        depth_import.register(root, producer.catalog(), producer.root)
        assert api.events(root, config=config).column("sequence").to_pylist() == [
            0,
            1,
            4,
            5,
        ]
        flagged = api.events(root, withheld="flag", config=config)
        assert flagged.column("withheld").to_pylist() == [
            False,
            False,
            True,
            True,
            False,
            False,
        ]
        assert api.withheld_windows(root)[0]["reason"] == "overlap_quarantine"

    def test_partial_recordings_are_served_with_their_recovery(
        self, root, producer, config
    ):
        producer.add("cut.depth", [event(0, T0), event(1, T0 + 1)], status="partial")
        depth_import.register(root, producer.catalog(), producer.root)
        ((status, recovery),) = recorded(
            root, f"SELECT status, recovery FROM {RECORDINGS}"
        )
        assert status == "partial" and json.loads(recovery) == {"verified_frames": 3}
        assert api.events(root, config=config).num_rows == 2

    def test_cli_streams_events_and_reconcile_reports_totals(
        self, root, producer, config, monkeypatch, capsys, tmp_path
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        capsys.readouterr()
        monkeypatch.setenv("SR_DEPTH_ARCHIVE_ROOT", str(producer.root))
        assert (
            cli(["events", "--alias", "CLF7", "--types", "TRADE", "--raw"], root=root)
            == 0
        )
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [row["sequence"] for row in lines] == [3, 4]
        assert bytes.fromhex(lines[0]["raw_record"]).startswith(b"TRADE|3|")
        output = tmp_path / "events.arrow"
        assert (
            cli(["events", "--format", "arrow", "--output", str(output)], root=root)
            == 0
        )
        assert pa.ipc.open_stream(output.read_bytes()).read_all().num_rows == 6
        monkeypatch.setattr(
            depth_import, "load_catalog", lambda cfg: producer.catalog()
        )
        assert cli(["reconcile", "--deep"], root=root) == 0
        result = json.loads(capsys.readouterr().out)
        assert (
            result["totals"]["rows"] == 6
            and result["totals"]["verified"] == 1
            and not result["differences"]
        )
        assert result["totals"]["canonical_rows"] == 6
        monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT")
        assert cli(["recordings"], root=root) == 0
        assert (
            json.loads(capsys.readouterr().out.splitlines()[0])["source"] == "day.depth"
        )
        capsys.readouterr()
        # Events are served from backend.markets.market_depth.duckdb: the producer's DATA_ROOT need not be configured or mounted.
        assert (
            cli(["events"], root=root) == 0
            and len(capsys.readouterr().out.splitlines()) == 6
        )
        assert (
            cli(["book", "--alias", "CLF7", "--at-ns", str(T0)], root=root) == 3
        )  # the replay still needs it

    def test_reconcile_detects_a_raw_record_digest_difference(
        self, root, producer, config
    ):
        day(producer)
        document = producer.catalog()
        document["recordings"][0]["raw_sha256"] = "0" * 64
        depth_import.register(root, document, producer.root)
        result = depth_import.reconcile(root, config, deep=True, document=document)
        # Both the imported copy and the producer's Parquet are checked against the producer's digest.
        assert [d["problem"] for d in result["differences"]] == [
            "imported raw record SHA-256 differs",
            "raw record SHA-256 differs",
        ]


class TestChartsAndStatus:
    def test_bars_are_ohlcv_of_canonical_trades_in_ticks_and_price(
        self, root, producer, config
    ):
        b = 1_795_000_020 * NS  # a minute boundary: buckets are epoch-aligned
        rows = [
            event(0, b, "INSTRUMENT_ADDED"),
            event(1, b + 1 * NS, "TRADE", price=7001, quantity=2),
            event(2, b + 30 * NS, "TRADE", price=7005, quantity=1),
            event(3, b + 59 * NS, "TRADE", price=7000),
            event(4, b + 61 * NS, "TRADE", price=7002, quantity=4),
            event(5, b + 62 * NS, "DEPTH", price=6000),
        ]
        producer.add("day.depth", rows)
        depth_import.register(root, producer.catalog(), producer.root)
        table, pips = api.bars(
            root,
            alias="CLF7",
            start_ns=b,
            end_ns=b + 120 * NS,
            interval_seconds=60,
            config=config,
        )
        assert pips == 0.01
        assert table.to_pylist() == [
            dict(
                bucket_ns=b,
                open_ticks=7001.0,
                high_ticks=7005.0,
                low_ticks=7000.0,
                close_ticks=7000.0,
                volume=8,
                prints=3,
            ),
            dict(
                bucket_ns=b + 60 * NS,
                open_ticks=7002.0,
                high_ticks=7002.0,
                low_ticks=7002.0,
                close_ticks=7002.0,
                volume=4,
                prints=1,
            ),
        ]

    def test_bars_resolve_units_by_recording_sequence_and_reject_mixed_eras(
        self, root, producer
    ):
        rows = [
            dict(event(0, T0, "INSTRUMENT_ADDED"), pips=0.25, size_multiplier=4),
            event(1, T0 + 1, "TRADE", price=101.75, quantity=3),
            event(2, T0 + 2, "TRADE", price=102.25, quantity=2),
            dict(event(3, T0 + 2, "INSTRUMENT_ADDED"), pips=0.5, size_multiplier=2),
            event(4, T0 + 3, "TRADE", price=51.125, quantity=3),
        ]
        producer.add("units.depth", rows)
        depth_import.register(root, producer.catalog(), producer.root)
        request = dict(root=root, alias="CLF7")
        old, pips = api.bars(**request, start_ns=T0 + 1, end_ns=T0 + 3)
        assert pips == 0.25
        assert old.to_pylist()[0] == dict(
            bucket_ns=(T0 // (60 * NS)) * (60 * NS),
            open_ticks=101.75,
            high_ticks=102.25,
            low_ticks=101.75,
            close_ticks=102.25,
            volume=1.25,
            prints=2,
        )
        new, pips = api.bars(**request, start_ns=T0 + 3, end_ns=T0 + 4)
        assert pips == 0.5
        assert new.to_pylist()[0]["open_ticks"] * pips == 25.5625
        assert new.to_pylist()[0]["volume"] == 1.5
        with pytest.raises(ValueError, match="incompatible price or quantity units"):
            api.bars(**request, start_ns=T0 + 1, end_ns=T0 + 4)

    def test_web_cli_output_keeps_nanoseconds_exact(
        self, root, producer, config, monkeypatch, capsys
    ):
        day(producer)
        depth_import.register(root, producer.catalog(), producer.root)
        capsys.readouterr()
        monkeypatch.setenv("SR_DEPTH_ARCHIVE_ROOT", str(producer.root))
        assert (
            cli(
                [
                    "--json-safe",
                    "bars",
                    "--alias",
                    "CLF7",
                    "--start-ns",
                    str(T0),
                    "--end-ns",
                    str(T0 + 60 * NS),
                ],
                root=root,
            )
            == 0
        )
        out = json.loads(capsys.readouterr().out)
        bucket = T0 // (60 * NS) * 60 * NS
        assert out["bars"][0]["bucket_ns"] == str(bucket) and out["bars"][0][
            "close"
        ] == pytest.approx(70.01)
        assert out["bars"][0]["volume"] == 3 and out["bars"][0]["time"] == bucket // NS
        assert cli(["--json-safe", "events", "--types", "TRADE"], root=root) == 0
        first = json.loads(capsys.readouterr().out.splitlines()[0])
        assert first["timestamp_ns"] == str(T0 + 3) and first["sequence"] == 3

    def test_sync_job_writes_the_data_sources_summary(
        self, root, producer, monkeypatch
    ):
        from backend.markets.market_depth import sync
        from backend.orchestration import source_status

        day(producer)
        producer.fail("broken.depth")
        monkeypatch.setenv("SR_DEPTH_ARCHIVE_ROOT", str(producer.root))
        monkeypatch.setattr(
            depth_import, "load_catalog", lambda cfg: producer.catalog()
        )
        monkeypatch.setattr(sync, "append_run_log", lambda *a, **k: None)
        assert sync.main([], root=root) == 0
        summary = json.loads((root / depth_import.SUMMARY).read_text())
        assert summary["status"] == "ok" and summary["records"] == 6
        assert (
            summary["counts"]["recordings"] == 2
            and summary["counts"]["raw_events"] == 6
        )
        assert (
            summary["counts"]["verified_recordings"] == 1
            and summary["counts"]["instruments"] == 1
        )
        assert summary["first"].startswith("2026-11-18") and summary["last"]
        assert (
            summary["import"]["done"] == summary["import"]["total"] == 2
            and not summary["import"]["pending"]
        )
        assert summary["storage_bytes"]["market_depth.duckdb"] > 0
        assert (
            summary["storage_bytes"]["archive raw Parquet"]
            == (producer.root / "parquet/day.depth.parquet").stat().st_size
        )
        assert summary["errors"] == [
            dict(item="broken.depth", error="unknown event tag 99")
        ]
        # The Data Sources report fills the row from it and shows the whole summary.
        entry = dict(
            id="depth_archive", summary=dict(kind="json", path=depth_import.SUMMARY)
        )
        data = dict(records=None, first=None, last=None, backfill_pending=False)
        details = source_status.source_summary(root, entry, data)
        assert (
            data["records"] == 6
            and data["last"] == summary["last"]
            and details["counts"]["recordings"] == 2
        )
        assert source_status.source_summary(root, dict(id="x"), data) is None
        assert source_status.source_summary(
            root, dict(id="x", summary=dict(kind="json", path="state/none.json")), data
        ) == {"status": "not_collected"}

    def test_missing_configuration_or_unmounted_drive_is_a_quiet_skip_not_a_failure(
        self, root, producer, tmp_path, monkeypatch
    ):
        from backend.markets.market_depth import sync
        from backend.orchestration import source_status

        monkeypatch.setattr(sync, "append_run_log", lambda *a, **k: None)
        monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)

        def must_not_run(cfg):
            raise AssertionError("the catalog must not be read")

        monkeypatch.setattr(depth_import, "load_catalog", must_not_run)
        entry = dict(
            id="depth_archive", summary=dict(kind="json", path=depth_import.SUMMARY)
        )
        assert (
            sync.main([], root=root) == 0
        )  # exit 0: the scheduler neither fails nor retries
        summary = json.loads((root / depth_import.SUMMARY).read_text())
        assert summary["status"] == "not_configured" and summary["errors"] == []
        data = dict(
            records=None,
            first=None,
            last=None,
            backfill_pending=False,
            missing_credentials=[],
        )
        source_status.source_summary(root, entry, data)
        assert data["missing_credentials"] == [
            "SR_DEPTH_ARCHIVE_ROOT"
        ]  # 'Needs key', not 'No data'/'Failed'
        # Configured, but the drive is not mounted: same quiet skip; imported events stay available.
        day(producer)
        monkeypatch.setattr(
            depth_import, "load_catalog", lambda cfg: producer.catalog()
        )
        monkeypatch.setenv("SR_DEPTH_ARCHIVE_ROOT", str(producer.root))
        assert sync.main([], root=root) == 0
        producer.root.rename(tmp_path / "ejected")
        monkeypatch.setattr(depth_import, "load_catalog", must_not_run)
        assert sync.main([], root=root) == 0
        summary = json.loads((root / depth_import.SUMMARY).read_text())
        assert (
            summary["status"] == "unavailable"
            and "drive not mounted" in summary["missing"][0]
        )
        assert summary["counts"]["imported_events"] == 6 and summary["errors"] == []
        assert api.events(root, alias="CLF7").num_rows == 6

    def test_a_second_sync_during_an_import_leaves_it_alone(self, root, monkeypatch):
        import fcntl
        from backend.markets.market_depth import sync

        monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
        (root / "state").mkdir(parents=True, exist_ok=True)
        with open(root / sync.LOCK, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            assert sync.main([], root=root) == 0
        assert not (
            root / depth_import.SUMMARY
        ).exists()  # the running import's summary was not overwritten

    def test_import_progress_has_a_rate_and_eta_and_failures_are_shown(
        self, root, producer, monkeypatch
    ):
        from backend.markets.market_depth import sync

        day(producer)
        clock = iter(range(0, 1000, 10))
        progress = depth_import.Progress(
            root, depth_import.Config(producer.root), every=0, clock=lambda: next(clock)
        )
        progress(1, 4, 100, 400)
        written = json.loads((root / depth_import.SUMMARY).read_text())
        state = written["import"]
        assert (
            state["pending"]
            and state["done"] == 1
            and state["total"] == 4
            and state["eta"]
            and state["rate"]
        )
        assert (
            state["rate"].endswith("events/s") and "import_" not in written
        )  # rows drive the estimate
        monkeypatch.setenv("SR_DEPTH_ARCHIVE_ROOT", str(producer.root))
        monkeypatch.setattr(sync, "append_run_log", lambda *a, **k: None)

        def unavailable(cfg):
            raise depth_import.CatalogError("catalog failed: manifest is missing")

        monkeypatch.setattr(depth_import, "load_catalog", unavailable)
        assert sync.main([], root=root) == 1
        summary = json.loads((root / depth_import.SUMMARY).read_text())
        assert summary["status"] == "error" and summary["import"]["state"] == "failed"
        assert summary["errors"][0] == dict(
            item="sync", error="catalog failed: manifest is missing"
        )


@pytest.mark.parametrize("legacy", [False, True])
def test_import_canonical_events(root, producer, config, legacy):
    path = day(producer)
    document = producer.catalog()
    table = pq.read_table(path)
    if legacy:
        table = table.replace_schema_metadata({b"producer.schema_version": b"1"})
        document["contract"] = "producer.catalog"
        config.catalog_path.unlink()
        (producer.root / "producer-catalog.json").touch()
    else:
        table = table.drop_columns(["offset", "record_bytes", "raw_record"])
        document["recordings"][0].pop("raw_sha256")
    pq.write_table(table, path)
    document["recordings"][0]["output_sha256"] = sha256(path.read_bytes()).hexdigest()
    config.catalog_path.write_text(json.dumps(document))
    report = depth_import.sync(root, config)
    assert report.problems == 0
    events = api.events(root, include_raw=True)
    assert events["order_id"].to_pylist() == table["order_id"].to_pylist()
    assert events["timestamp_ns"].to_pylist() == table["timestamp_ns"].to_pylist()
    expected = table["raw_record"].to_pylist() if legacy else [None] * table.num_rows
    assert events["raw_record"].to_pylist() == expected
    assert events["provisional"].to_pylist() == [False] * table.num_rows
    bars, tick_size = api.bars(root, alias="CLF7", start_ns=T0, end_ns=T0 + NS)
    assert tick_size == 0.01
    assert bars["volume"].to_pylist() == [3]
    assert not storage.for_root(root).database("market_depth_live").path.exists()


class TestScheduler:
    def test_job_is_registered_in_a_tier_and_the_source_registry(self):
        from backend.orchestration.tiers import TIERS

        sources = json.loads(
            (
                Path(__file__).resolve().parents[1] / "config/data_sources.json"
            ).read_text()
        )["sources"]
        (entry,) = [s for s in sources if s["id"] == "depth_archive"]
        assert entry["jobs"] == ["market_depth/sync.py"]
        assert any(
            step.script == "market_depth/sync.py"
            for tier in TIERS.values()
            for step in tier.collection
        )

    def test_job_skips_without_configuration(self, root, monkeypatch, capsys):
        from backend.markets.market_depth import sync

        monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
        logged = []
        monkeypatch.setattr(sync, "append_run_log", lambda *a, **k: logged.append(a))
        assert sync.main([], root=root) == 0
        assert logged[0][2] == "skipped" and "skipped" in capsys.readouterr().out

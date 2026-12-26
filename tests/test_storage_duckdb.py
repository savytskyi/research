"""DuckDB multi-database storage layer: schema, ingestion, checkpoints, coordination, routing, isolation.

Every test uses a fresh temporary root; databases, locks and spill files live below it. Concurrency is tested with
real processes (tests/storage_worker.py) because DuckDB's file lock is per process.
"""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import duckdb
import pandas as pd
import pytest

import backend.storage as storage
from backend.storage import (
    config as storage_config,
    datasets,
    ingest,
    migrations,
    system,
    registry,
)
from backend.storage.deployment import clone_supported
from backend.storage.engine import SchemaError, StorageError
from backend.storage.locks import DatabaseLock, LockTimeout

HERE = Path(__file__).resolve().parent
WORKER = HERE / "storage_worker.py"
LAYOUT = json.loads((HERE.parent / "config" / "storage.json").read_text())


def synthetic_layout(extra_dbs=("binance", "kraken")):
    """The production layout plus synthetic high-volume databases (no such collectors exist in this repository;
    these stand in for any two independent high-volume providers)."""
    layout = json.loads(json.dumps(LAYOUT))
    for name in extra_dbs:
        layout["databases"][name] = {
            "engine": "duckdb",
            "file": f"{name}.duckdb",
            "workload": "realtime",
        }
        layout["routes"][name] = name
    return layout


@pytest.fixture
def root(tmp_path):
    return tmp_path / "app"


@pytest.fixture
def st(root):
    return storage.for_root(
        root, layout=synthetic_layout(), overrides={"lock_timeout": 20.0}
    )


@pytest.fixture
def layout_file(tmp_path):
    path = tmp_path / "layout.json"
    path.write_text(json.dumps(synthetic_layout()))
    return path


@pytest.fixture
def clone_reads(tmp_path, monkeypatch):
    """Workers read from clones, which hold no lock. In the default locked mode a writer waits for readers."""
    if not clone_supported(tmp_path):
        pytest.skip("this filesystem has no copy-on-write clones")
    monkeypatch.setenv("STORAGE_OVERRIDES", '{"snapshot_mode": "clone"}')


def worker(root, layout_file, *args, wait=True):
    env = dict(os.environ, PYTHONPATH=str(HERE.parent))
    proc = subprocess.Popen(
        [sys.executable, str(WORKER), str(root), str(layout_file), *map(str, args)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    if not wait:
        return proc
    return finish(proc)


def holding(root, layout_file, *args):
    """A worker that holds its connection until finish() closes its stdin."""
    proc = worker(root, layout_file, *args, wait=False)
    assert proc.stdout.readline().strip() == "holding", proc.communicate()[1]
    return proc


def release(proc):
    """Let a holding worker go on without waiting for its result."""
    proc.stdin.close()
    proc.stdin = None  # communicate() would flush it


def finish(proc, expect=0):
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == expect, err
    return json.loads(out.strip().splitlines()[-1]) if expect == 0 else None


def make_table(st, db, table="t"):
    with st.write(db) as con:
        con.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (k BIGINT PRIMARY KEY, v DOUBLE, src VARCHAR)"
        )


# -- isolation and configuration ------------------------------------------------------------------------------
def test_test_roots_are_isolated_from_production_and_environment(root, monkeypatch):
    monkeypatch.setenv("SR_STORAGE_DIR", "/nonexistent/hdd")
    monkeypatch.setenv("SR_STORAGE_DB_OPTIONS", "/nonexistent/options.duckdb")
    monkeypatch.setenv("SR_STORAGE_ROUTE_CFTC", "research")
    s = storage_config.for_root(root)
    assert not s.production
    assert all(
        Path(spec.path).is_relative_to(root.resolve()) for spec in s.databases.values()
    )
    assert s.lock_dir.is_relative_to(root.resolve()) and s.temp_dir.is_relative_to(
        root.resolve()
    )
    assert (
        s.routes["cftc"] == "positioning"
    )  # environment overrides apply to the production root only


def test_production_root_honours_environment(monkeypatch, tmp_path):
    prod = tmp_path / "prod"
    monkeypatch.setenv("SR_STORAGE_ROOT", str(prod))
    monkeypatch.setenv("SR_STORAGE_DIR", str(tmp_path / "hdd"))
    monkeypatch.setenv(
        "SR_STORAGE_DB_OPTIONS", str(tmp_path / "fast" / "options.duckdb")
    )
    monkeypatch.setenv("SR_STORAGE_TEMP_DIR", str(tmp_path / "ssd" / "tmp"))
    monkeypatch.setenv("SR_STORAGE_ROUTE_CFTC", "research")
    monkeypatch.setenv("SR_STORAGE_MEMORY_BUDGET", "1GB")
    s = storage_config.for_root(prod)
    assert s.production
    assert s.databases["fundamentals"].path == tmp_path / "hdd" / "fundamentals.duckdb"
    assert s.databases["options"].path == tmp_path / "fast" / "options.duckdb"
    assert s.temp_dir == tmp_path / "ssd" / "tmp"
    assert s.routes["cftc"] == "research"
    assert s.memory_budget == 10**9


def test_routing_is_central_and_configurable(st, root):
    assert st.route("cftc.disaggregated") == "positioning"
    assert st.route("options.observations") == "options"
    assert st.route("polymarket.quotes") == "polymarket"
    assert st.route("clean.eia.us_crude_production_weekly") == "fundamentals"
    assert st.route("clean.portwatch_global.ports") == "physical"
    assert st.route("derived.oil_market.ledger") == "research"
    assert (
        st.route("binance.trades") == "binance"
        and st.route("kraken.trades") == "kraken"
    )
    with pytest.raises(StorageError, match="no storage route"):
        st.route("unknown_source.x")
    layout = synthetic_layout()
    layout["routes"]["cftc.legacy"] = (
        "research"  # a single dataset moved without touching any caller
    )
    other = storage.for_root(root, layout=layout)
    assert (
        other.route("cftc.legacy") == "research"
        and other.route("cftc.disaggregated") == "positioning"
    )
    bad = synthetic_layout()
    bad["routes"]["x"] = "missing_db"
    with pytest.raises(ValueError, match="unknown database"):
        storage.for_root(root, layout=bad)


def test_every_configured_source_routes_to_a_configured_database():
    s = storage_config.for_root(Path("/tmp/nonexistent-root"), layout=LAYOUT)
    assert set(s.routes.values()) <= set(s.databases)
    assert {d.engine for d in s.databases.values()} == {"duckdb", "sqlite"}
    assert s.databases["system"].engine == "sqlite"


# -- schema -----------------------------------------------------------------------------------------------------
def test_schema_initialisation_creates_core_tables_in_every_duckdb(st):
    st.migrate_all()
    for name, db in st.databases.items():
        with db.read() as con:
            done = migrations.applied(con)
            if db.engine == "duckdb":
                assert ("_core", 1) in done
                assert db.table_exists("_ingest_checkpoints", con) and db.table_exists(
                    "_datasets", con
                )
            else:
                assert ("core", 1) in done and db.table_exists("sync_runs", con)


def test_reader_of_missing_database_sees_empty_schema(st):
    assert not st.database("options").path.exists()
    with st.read("options") as con:
        assert con.execute("SELECT count(*) FROM _ingest_checkpoints").fetchall() == [
            (0,)
        ]


def _schema(tmp_path, steps):
    base = tmp_path / "schema"
    (base / "_core").mkdir(parents=True, exist_ok=True)
    (base / "_core" / "0001_core.sql").write_text(
        (
            migrations.SCHEMA_DIR / "_core" / "0001_checkpoints_and_datasets.sql"
        ).read_text()
    )
    comp = base / "positioning" / "cot"
    comp.mkdir(parents=True, exist_ok=True)
    for name, sql in steps.items():
        (comp / name).write_text(sql)
    return base


def test_schema_upgrade_applies_only_pending_steps_and_is_idempotent(tmp_path, root):
    schema = _schema(
        tmp_path, {"0001_reports.sql": "CREATE TABLE reports (id INTEGER PRIMARY KEY);"}
    )
    st1 = storage.for_root(root, layout=LAYOUT, schema_dir=schema)
    st1.database("positioning").migrate()
    with st1.write("positioning") as con:
        con.execute("INSERT INTO reports VALUES (1)")
    (schema / "positioning" / "cot" / "0002_add_week.sql").write_text(
        "ALTER TABLE reports ADD COLUMN week VARCHAR; UPDATE reports SET week = '2024-01-02';"
    )
    st2 = storage.for_root(root, layout=LAYOUT, schema_dir=schema)
    st2.database("positioning").migrate()
    st2.database("positioning").migrate()  # second run: nothing pending
    with st2.read("positioning") as con:
        assert con.execute("SELECT id, week FROM reports").fetchall() == [
            (1, "2024-01-02")
        ]
        assert sorted(k for k in migrations.applied(con) if k[0] == "cot") == [
            ("cot", 1),
            ("cot", 2),
        ]


def test_failed_migration_step_rolls_back_completely_and_resumes(tmp_path, root):
    schema = _schema(
        tmp_path,
        {
            "0001_a.sql": "CREATE TABLE a (x INTEGER);",
            "0002_b.sql": "CREATE TABLE b (y INTEGER); SELECT * FROM missing_table;",
        },
    )
    st1 = storage.for_root(root, layout=LAYOUT, schema_dir=schema)
    with pytest.raises(SchemaError, match="0002_b"):
        st1.database("positioning").migrate()
    with st1.database("positioning")._read_cursor(ensure_schema=False) as con:
        assert ("cot", 1) in migrations.applied(con) and (
            "cot",
            2,
        ) not in migrations.applied(con)
        assert not st1.database("positioning").table_exists(
            "b", con
        )  # step 2 left nothing behind
    (schema / "positioning" / "cot" / "0002_b.sql").write_text(
        "CREATE TABLE b (y INTEGER);"
    )
    st2 = storage.for_root(root, layout=LAYOUT, schema_dir=schema)
    st2.database("positioning").migrate()
    assert st2.database("positioning").table_exists("b")


def test_changed_or_unknown_migrations_are_refused(tmp_path, root):
    schema = _schema(
        tmp_path,
        {
            "0001_a.sql": "CREATE TABLE a (x INTEGER);",
            "0002_b.sql": "CREATE TABLE b (y INTEGER);",
        },
    )
    storage.for_root(root, layout=LAYOUT, schema_dir=schema).database(
        "positioning"
    ).migrate()
    (schema / "positioning" / "cot" / "0001_a.sql").write_text(
        "CREATE TABLE a (x BIGINT);"
    )
    with pytest.raises(SchemaError, match="changed after it was applied"):
        storage.for_root(root, layout=LAYOUT, schema_dir=schema).database(
            "positioning"
        ).migrate()
    (schema / "positioning" / "cot" / "0001_a.sql").write_text(
        "CREATE TABLE a (x INTEGER);"
    )
    (
        schema / "positioning" / "cot" / "0002_b.sql"
    ).unlink()  # code rolled back below the database schema
    rolled_back = storage.for_root(root, layout=LAYOUT, schema_dir=schema)
    with pytest.raises(SchemaError, match="newer than the code"):
        with rolled_back.read("positioning"):
            pass


def test_migration_files_are_numbered_without_gaps(tmp_path):
    comp = tmp_path / "schema" / "x" / "c"
    comp.mkdir(parents=True)
    (comp / "0001_a.sql").write_text("")
    (comp / "0003_c.sql").write_text("")
    with pytest.raises(migrations.MigrationError, match="without gaps"):
        migrations.steps_for("x", "duckdb", tmp_path / "schema")


def test_repository_migrations_are_consistent():
    """Every shipped database schema parses into ordered steps and applies cleanly to an empty database."""
    s = storage_config.for_root(Path("/tmp/nonexistent-root"), layout=LAYOUT)
    for name, spec in s.databases.items():
        steps = migrations.steps_for(name, spec.engine)
        assert steps, name if spec.engine == "duckdb" else steps
        for step in migrations.pending(steps, {}):
            assert migrations.split_statements(step.sql), step.path


def test_repository_migrations_apply_to_fresh_databases(st):
    st.migrate_all()
    for name, db in st.databases.items():
        assert not migrations.pending(db.steps(), db.schema_versions()), name


# -- ingestion --------------------------------------------------------------------------------------------------
def test_insert_retrieve_and_idempotent_reingest(st):
    make_table(st, "positioning")
    batch = pd.DataFrame({"k": [1, 2, 3], "v": [1.0, 2.0, 3.0], "src": ["a", "b", "c"]})
    with st.write("positioning") as con:
        first = ingest.upsert(con, "t", batch, ["k"])
    with st.write("positioning") as con:
        second = ingest.upsert(con, "t", batch, ["k"])
    assert (first.inserted, first.updated) == (3, 0)
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, 3)
    assert st.database("positioning").query_df("SELECT * FROM t ORDER BY k").to_dict(
        "records"
    ) == batch.to_dict("records")


def test_sparse_list_batch_cannot_silently_discard_or_clear_columns(st):
    make_table(st, "positioning")
    with st.write("positioning") as con:
        for batch in (
            [{"k": 1}, {"k": 2, "v": 9.0}],
            [{"k": 2, "v": 9.0}, {"k": 1}],
        ):
            with pytest.raises(ValueError, match="inconsistent columns"):
                ingest.upsert(con, "t", batch, ["k"])
        assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_duplicates_within_a_batch_keep_the_last_row(st):
    make_table(st, "positioning")
    with st.write("positioning") as con:
        r = ingest.upsert(
            con,
            "t",
            pd.DataFrame(
                {
                    "k": [1, 1, 2, 2],
                    "v": [1.0, 9.0, 2.0, 2.0],
                    "src": ["x", "y", "z", "z"],
                }
            ),
            ["k"],
        )
        assert con.execute("SELECT v, src FROM t WHERE k = 1").fetchall() == [
            (9.0, "y")
        ]
    # k=2 repeated identically (a plain duplicate); k=1 repeated with different values (a conflict, logged)
    assert (r.inserted, r.duplicates_dropped, r.conflicts) == (2, 2, 1)
    with pytest.raises(ValueError, match="repeated with different values"):
        with st.write("positioning") as con:
            ingest.upsert(
                con,
                "t",
                [{"k": 5, "v": 1.0, "src": "a"}, {"k": 5, "v": 2.0, "src": "b"}],
                ["k"],
                strict=True,
            )


def test_last_duplicate_wins_by_batch_position_in_large_batches(st):
    """Positions are explicit, so "last wins" does not depend on how DuckDB parallelises the scan."""
    make_table(st, "research")
    n = 300_000
    keys = [i % 1000 for i in range(n)]  # every key repeated 300 times, spread out
    with st.write("research") as con:
        r = ingest.upsert(
            con,
            "t",
            pd.DataFrame({"k": keys, "v": [float(i) for i in range(n)], "src": "x"}),
            ["k"],
        )
        got = dict(con.execute("SELECT k, v FROM t").fetchall())
    assert r.inserted == 1000 and got == {k: float(n - 1000 + k) for k in range(1000)}


def test_distinct_captures_and_revisions_are_never_merged(st):
    """Identity keys include the capture: two option snapshot runs, two Polymarket quote observations and a revised
    Polymarket price point are all kept; re-ingesting the same capture changes nothing."""
    from backend.analytics.market_intelligence.polymarket import collector as pm

    st.database("options").migrate()
    st.database("polymarket").migrate()

    def obs(run, iv, delta):
        return {
            "run_id": run,
            "option_contract_id": 7,
            "captured_at": f"2026-12-0{run}T16:00:00Z",
            "trading_date": f"2026-12-0{run}",
            "underlying_con_id": 1,
            "status": "complete",
            "attempts": 1,
            "raw": "{}",
            "model_iv": iv,
            "model_delta": delta,
        }

    with st.write("options") as con:
        ingest.upsert(
            con,
            "option_observations",
            [obs(1, 0.31, 0.50)],
            ["run_id", "option_contract_id"],
        )
        r2 = ingest.upsert(
            con,
            "option_observations",
            [obs(2, 0.35, 0.48)],
            ["run_id", "option_contract_id"],
        )
        again = ingest.upsert(
            con,
            "option_observations",
            [obs(1, 0.31, 0.50)],
            ["run_id", "option_contract_id"],
        )
        rows = con.execute(
            "SELECT run_id, model_iv, model_delta FROM option_observations ORDER BY run_id"
        ).fetchall()
    assert rows == [(1, 0.31, 0.50), (2, 0.35, 0.48)] and r2.inserted == 1
    assert (again.inserted, again.updated, again.unchanged) == (0, 0, 1)
    with st.write("polymarket") as con:
        for t in ("2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"):
            ingest.upsert(
                con,
                "pm_quotes",
                [{"token_id": "tok", "observed_at": t, "market_id": "m", "bid": 0.4}],
                ["token_id", "observed_at"],
            )
        pm.store_history(
            con, "tok", [(100, 0.40), (200, 0.45)], "2026-12-01T10:00:00Z", 60
        )
        pm.store_history(
            con, "tok", [(100, 0.40), (200, 0.47)], "2026-12-01T11:00:00Z", 60
        )  # 200 revised
        quotes = con.execute("SELECT count(*) FROM pm_quotes").fetchall()[0][0]
        current = con.execute(
            "SELECT t, p, captured_at FROM pm_price_history ORDER BY t"
        ).fetchall()
        revisions = con.execute(
            "SELECT t, p, captured_at, superseded_at FROM pm_price_history_revisions"
        ).fetchall()
    assert quotes == 2
    assert current == [
        (100, 0.40, "2026-12-01T10:00:00Z"),
        (200, 0.47, "2026-12-01T11:00:00Z"),
    ]
    assert revisions == [(200, 0.45, "2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z")]


def test_replacing_one_edition_leaves_the_others_intact(st):
    frames = [
        pd.DataFrame({"id": ["a", "b", "c"], "v": [1, 2, 3]}),
        pd.DataFrame({"id": ["a", "b", "d"], "v": [1, 2, 4]}),
        pd.DataFrame({"id": ["a", "b", "d", "e"], "v": [1, 2, 4, 5]}),
    ]
    for i, f in enumerate(frames):
        datasets.write(st, "clean.gdacs.alerts", f, edition=f"g{i}")
    datasets.replace_edition(
        st, "clean.gdacs.alerts", "g1", pd.DataFrame({"bad": ["x"]})
    )
    assert datasets.read(st, "clean.gdacs.alerts", edition="g1").to_dict("records") == [
        {"bad": "x"}
    ]
    for i in (0, 2):
        pd.testing.assert_frame_equal(
            datasets.read(st, "clean.gdacs.alerts", edition=f"g{i}"), frames[i]
        )
    datasets.write(
        st, "clean.gdacs.alerts", frames[2].iloc[:3], edition="g3"
    )  # later editions still diff fine
    pd.testing.assert_frame_equal(
        datasets.read(st, "clean.gdacs.alerts", edition="g3"), frames[2].iloc[:3]
    )


def test_revisions_update_only_changed_rows(st):
    make_table(st, "positioning")
    with st.write("positioning") as con:
        ingest.upsert(
            con,
            "t",
            pd.DataFrame({"k": [1, 2], "v": [1.0, 2.0], "src": ["a", "b"]}),
            ["k"],
        )
        r = ingest.upsert(
            con,
            "t",
            pd.DataFrame(
                {"k": [1, 2, 3], "v": [1.0, 2.5, 3.0], "src": ["a", "b", "c"]}
            ),
            ["k"],
        )
    assert (r.inserted, r.updated, r.unchanged) == (1, 1, 1)


def test_insert_new_never_modifies_existing_observations(st):
    make_table(st, "options")
    with st.write("options") as con:
        ingest.insert_new(
            con, "t", pd.DataFrame({"k": [1], "v": [1.0], "src": ["capture-1"]}), ["k"]
        )
        r = ingest.insert_new(
            con,
            "t",
            pd.DataFrame({"k": [1, 2], "v": [5.0, 2.0], "src": ["capture-2"] * 2}),
            ["k"],
        )
        assert con.execute("SELECT v, src FROM t ORDER BY k").fetchall() == [
            (1.0, "capture-1"),
            (2.0, "capture-2"),
        ]
    assert (r.inserted, r.updated, r.unchanged) == (1, 0, 1)


def test_null_nan_and_zero_stay_distinct(st):
    with st.write("options") as con:
        con.execute("CREATE TABLE q (k INTEGER PRIMARY KEY, bid DOUBLE, iv DOUBLE)")
        ingest.upsert(
            con,
            "q",
            [
                {"k": 1, "bid": None, "iv": float("nan")},
                {"k": 2, "bid": 0.0, "iv": None},
                {"k": 3, "bid": 1.25, "iv": 0.0},
            ],
            ["k"],
        )
        rows = con.execute(
            "SELECT k, bid IS NULL, bid, iv IS NULL, isnan(iv) FROM q ORDER BY k"
        ).fetchall()
    assert rows == [
        (1, True, None, False, True),
        (2, False, 0.0, True, None),
        (3, False, 1.25, False, False),
    ]
    with st.write(
        "options"
    ) as con:  # NULL -> value and value -> NULL are revisions; NULL -> NULL is not
        r = ingest.upsert(
            con,
            "q",
            [
                {"k": 1, "bid": None, "iv": float("nan")},
                {"k": 2, "bid": 0.0, "iv": 0.0},
                {"k": 3, "bid": None, "iv": 0.0},
            ],
            ["k"],
        )
    assert (r.updated, r.unchanged) == (2, 1)


def test_null_keys_are_rejected(st):
    make_table(st, "positioning")
    with pytest.raises(ValueError, match="NULL key"):
        with st.write("positioning") as con:
            ingest.upsert(con, "t", [{"k": None, "v": 1.0, "src": "x"}], ["k"])


def test_batch_ingestion_and_incremental_checkpoints(st):
    make_table(st, "positioning")
    db = st.database("positioning")

    def batches(start, end):
        for week in range(start, end):
            yield (
                {"week": week},
                pd.DataFrame({"k": [week], "v": [float(week)], "src": ["cot"]}),
            )

    apply = lambda con, f: ingest.upsert(con, "t", f, ["k"])  # noqa: E731
    r1 = ingest.stream(
        db, "cftc.test", batches(0, 10), apply, max_rows=4, max_seconds=60, heavy=False
    )
    with db.read() as con:
        cp = ingest.get_checkpoint(con, "cftc.test")
    assert cp.cursor == {"week": 9} and cp.rows_committed == 10 and r1.batches == 3
    # incremental run resumes after the checkpoint; re-sending an overlapping window is harmless
    r2 = ingest.stream(
        db,
        "cftc.test",
        batches(cp.cursor["week"] - 2, 14),
        apply,
        max_rows=100,
        heavy=False,
        mode="incremental",
    )
    assert (r2.inserted, r2.unchanged) == (4, 3)
    with db.read() as con:
        assert ingest.get_checkpoint(con, "cftc.test").cursor == {"week": 13}
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(14,)]


def test_large_import_is_split_into_bounded_transactions(st):
    make_table(st, "trade")
    db = st.database("trade")
    commits = []
    frame = pd.DataFrame(
        {"k": range(25_000), "v": [0.5] * 25_000, "src": ["bulk"] * 25_000}
    )
    result = ingest.stream(
        db,
        "comtrade.history",
        [({"done": True}, frame)],
        lambda con, f: ingest.upsert(con, "t", f, ["k"]),
        max_rows=10_000,
        heavy=False,
        on_commit=lambda c, r: commits.append((c, r.inserted, db.lock.writer_active())),
    )
    assert result.batches == 3 and result.inserted == 25_000
    # the writer is released between transactions, and the checkpoint only advances once the frame is complete
    assert [c[0] for c in commits] == [None, None, {"done": True}]
    assert [c[1] for c in commits] == [10_000, 10_000, 5_000]
    # between transactions this process keeps its write lease only while nobody else waits for the database
    # (test_historical_import_holds_no_global_lock_and_options_commit_meanwhile proves others get in between)
    with db.read() as con:
        assert ingest.get_checkpoint(con, "comtrade.history").rows_committed == 25_000


def test_exception_rolls_back_data_and_checkpoint_together(st):
    make_table(st, "positioning")
    with pytest.raises(RuntimeError):
        with st.write("positioning") as con:
            ingest.upsert(con, "t", [{"k": 1, "v": 1.0, "src": "x"}], ["k"])
            ingest.set_checkpoint(con, "cftc.x", {"week": 1})
            raise RuntimeError("collector failed mid-batch")
    with st.read("positioning") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(0,)]
        assert ingest.get_checkpoint(con, "cftc.x") is None


def test_nested_writes_join_one_transaction(st):
    make_table(st, "positioning")
    with pytest.raises(KeyError):
        with st.write("positioning") as outer:
            ingest.upsert(outer, "t", [{"k": 1, "v": 1.0, "src": "outer"}], ["k"])
            with st.write("positioning") as inner:
                assert inner is outer
                ingest.upsert(inner, "t", [{"k": 2, "v": 1.0, "src": "inner"}], ["k"])
            raise KeyError("outer failure")
    assert st.database("positioning").query_df("SELECT * FROM t").empty
    with st.read(
        "positioning"
    ) as reader:  # a write inside a read is allowed (no lock upgrade)
        assert reader.execute("SELECT count(*) FROM t").fetchall() == [
            (0,)
        ]  # the view starts here
        with st.write("positioning") as writer:
            ingest.upsert(writer, "t", [{"k": 3, "v": 1.0, "src": "nested"}], ["k"])
        assert reader.execute("SELECT count(*) FROM t").fetchall() == [
            (0,)
        ]  # the read keeps its view
    assert st.database("positioning").query_df("SELECT k FROM t")["k"].tolist() == [3]


# -- process-level coordination ---------------------------------------------------------------------------------
def test_crash_inside_a_transaction_loses_data_and_checkpoint_together(
    st, root, layout_file
):
    make_table(st, "positioning")
    worker(
        root, layout_file, "die_in_transaction", "positioning", "t", wait=False
    ).wait(timeout=60)
    with st.read("positioning") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(0,)]
        assert ingest.get_checkpoint(con, "positioning.lost") is None


def test_killed_process_keeps_every_committed_transaction(st, root, layout_file):
    """Commits live in the WAL until the lease closes; a process killed before that loses none of them, and the next
    opener (here a snapshot reader, then a writer) replays the WAL consistently."""
    make_table(st, "physical")
    st.release()
    worker(root, layout_file, "commit_then_die", "physical", "t", 25, wait=False).wait(
        timeout=60
    )
    with st.read("physical") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(25,)]
    with st.write("physical") as con:
        con.execute("INSERT INTO t VALUES (99, 1.0, 'after')")
    st.release()
    with st.read("physical") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(26,)]


def test_reader_in_another_process_waits_for_writer_instead_of_failing(
    st, root, layout_file
):
    make_table(st, "physical")
    writer = worker(
        root,
        layout_file,
        "hold_write",
        "physical",
        "t",
        1.5,
        100,
        "--announce-lock",
        wait=False,
    )
    assert writer.stdout.readline().strip() == "write locked"
    reader = worker(root, layout_file, "read_count", "physical", "t")
    w = finish(writer)
    assert (
        reader["count"] == 100
    )  # saw the committed write, no "Could not set lock" error
    assert reader["locked"] >= w["locked"] + 1.0


def test_concurrent_readers_share_a_database(st, root, layout_file):
    make_table(st, "fundamentals")
    with st.write("fundamentals") as con:
        ingest.upsert(
            con, "t", [{"k": i, "v": 1.0, "src": "r"} for i in range(10)], ["k"]
        )
    st.release()  # this process stops writing: it is now a plain reader
    procs = [
        worker(root, layout_file, "read_count", "fundamentals", "t", wait=False)
        for _ in range(4)
    ]
    with st.read("fundamentals") as con:  # this process reads at the same time
        held = con.execute("SELECT count(*) FROM t").fetchall()[0][0]
        results = [finish(p) for p in procs]
    assert held == 10 and all(r["count"] == 10 for r in results)
    # they genuinely overlapped with our open read connection (a writer could not have)
    assert all(r["locked"] < time.time() for r in results)


def test_single_writer_per_database_serialises_writers(st, root, layout_file):
    make_table(st, "research")
    a = worker(root, layout_file, "hold_write", "research", "t", 1.0, 10, wait=False)
    b = worker(root, layout_file, "hold_write", "research", "t", 1.0, 10, wait=False)
    ra, rb = finish(a), finish(b)
    first, second = sorted([ra, rb], key=lambda r: r["locked"])
    assert (
        second["locked"] >= first["locked"] + 0.9
    )  # never inside the same database at once


def test_independent_databases_write_concurrently(st, root, layout_file):
    """Two high-volume providers (synthetic binance/kraken databases) do not wait for each other."""
    make_table(st, "binance")
    make_table(st, "kraken")
    binance = holding(root, layout_file, "hold_write", "binance", "t", "-", 50_000)
    worker(root, layout_file, "hold_write", "kraken", "t", 0, 50_000)
    assert binance.poll() is None  # kraken committed while binance held its writer
    finish(binance)
    assert (
        st.database("binance").query_df("SELECT count(*) AS n FROM t")["n"][0] == 50_000
    )
    assert (
        st.database("kraken").query_df("SELECT count(*) AS n FROM t")["n"][0] == 50_000
    )


def test_historical_import_holds_no_global_lock_and_options_commit_meanwhile(
    st, root, layout_file
):
    make_table(st, "positioning")
    make_table(st, "options")
    importer = holding(
        root, layout_file, "slow_import", "positioning", "t", 8, 2000, "-"
    )
    worker(root, layout_file, "write_once", "options", "t", "urgent")
    assert importer.poll() is None  # the capture did not wait for the import
    with st.read("positioning") as con:  # readers also get in between import batches
        partial = con.execute("SELECT count(*) FROM t").fetchall()[0][0]
    imp = finish(importer)
    assert imp["batches"] == 9 and imp["inserted"] == 16_000
    assert partial == 2000


def test_urgent_writer_overtakes_a_bulk_import_on_the_same_database(
    st, root, layout_file
):
    make_table(st, "options")
    urgent = holding(root, layout_file, "write_once", "options", "t", "urgent", "-")
    importer = holding(
        root, layout_file, "slow_import", "options", "t", 10, 1000, "inside"
    )
    release(urgent)
    deadline = time.monotonic() + 120
    while not st.database("options").lock.urgent_waiting():
        assert urgent.poll() is None and time.monotonic() < deadline
        time.sleep(0.01)
    assert finish(importer)["batches"] == 11  # + the completion commit
    assert finish(urgent)["rows_before"] == 1000  # waited for one transaction only


def test_long_read_in_another_process_does_not_block_writers(
    st, root, layout_file, clone_reads
):
    """A research process with a long read (from a snapshot) does not delay captures of the same database."""
    make_table(st, "options")
    with st.write("options") as con:
        ingest.upsert(
            con, "t", [{"k": i, "v": 1.0, "src": "r"} for i in range(100)], ["k"]
        )
    st.release()
    reader = holding(root, layout_file, "long_read", "options", "t", "-")
    w = worker(root, layout_file, "write_many", "options", "t", 20)
    assert reader.poll() is None  # the writer finished inside the read
    r = finish(reader)
    assert w["lease_opens"] == 1  # 20 commits, one connection
    assert r["count"] == r["count_end"] == 100  # the reader kept its consistent view
    assert st.database("options").query_df("SELECT count(*) AS n FROM t")["n"][0] == 120


def test_cross_database_analytics_do_not_block_ingestion(
    st, root, layout_file, clone_reads
):
    for db in ("options", "ibkr", "positioning"):
        make_table(st, db)
    st.release()
    analytics = holding(
        root, layout_file, "long_analytics", "options,ibkr,positioning", "-"
    )
    writers = [
        worker(root, layout_file, "write_many", db, "t", 10, wait=False)
        for db in ("options", "positioning")
    ]
    for w in writers:
        finish(w)
    assert analytics.poll() is None
    assert finish(analytics)["counts"] == [0, 0, 0]


def test_one_connection_is_reused_for_many_operations(st):
    make_table(st, "research")
    db = st.database("research")
    opens = db.stats["lease_opens"]
    for i in range(50):
        with st.write("research") as con:
            con.execute("INSERT INTO t VALUES (?, 1.0, ?)", [i, "x"])
        with st.read("research") as con:
            con.execute("SELECT count(*) FROM t").fetchall()
    assert db.stats["lease_opens"] == opens  # no reconnect per operation
    st.release()  # idle: connection closed, WAL checkpointed
    assert not db.lock.writer_active()
    clones = db.stats["snapshot_clones"]
    for _ in range(20):  # a pure reader reuses one snapshot while unchanged
        with st.read("research") as con:
            assert con.execute("SELECT count(*) FROM t").fetchall() == [(50,)]
    assert db.stats["snapshot_clones"] - clones <= 1


def test_a_fatal_error_closes_the_lease_so_the_next_write_reopens(st):
    # DuckDB invalidates an instance whose rollback failed (an out-of-memory COMMIT); reusing it fails every write.
    make_table(st, "research")
    db = st.database("research")
    opens = db.stats["lease_opens"]
    with pytest.raises(duckdb.FatalException):
        with st.write("research") as con:
            con.execute("INSERT INTO t VALUES (1, 1.0, 'lost')")
            raise duckdb.FatalException("database has been invalidated")
    assert not db.lock.writer_active()
    with st.write("research") as con:
        con.execute("INSERT INTO t VALUES (2, 1.0, 'kept')")
    assert db.stats["lease_opens"] == opens + 1
    with st.read("research") as con:
        assert con.execute("SELECT k, src FROM t").fetchall() == [(2, "kept")]


def test_an_ordinary_statement_error_keeps_the_lease(st):
    make_table(st, "research")
    db = st.database("research")
    with st.write("research") as con:
        con.execute("INSERT INTO t VALUES (1, 1.0, 'kept')")
    opens = db.stats["lease_opens"]
    with pytest.raises(duckdb.ConstraintException):
        with st.write("research") as con:
            con.execute("INSERT INTO t VALUES (1, 2.0, 'duplicate')")
    with st.write("research") as con:
        con.execute("INSERT INTO t VALUES (2, 1.0, 'kept')")
    assert db.stats["lease_opens"] == opens


def test_a_failed_commit_that_invalidates_the_instance_reopens_it(st, monkeypatch):
    # 2026-12-14 UN Comtrade/HR: COMMIT raised TransactionException ("Failed to commit: could not allocate block")
    # while DuckDB had invalidated the database; the next write failed with "database has been invalidated".
    from backend.storage import engine

    make_table(st, "research")
    db = st.database("research")
    opens = db.stats["lease_opens"]
    commit = engine.Database._commit

    def failing_commit(con):
        raise duckdb.TransactionException(
            "TransactionContext Error: Failed to commit: could not allocate block"
        )

    monkeypatch.setattr(engine.Database, "_commit", staticmethod(failing_commit))
    monkeypatch.setattr(engine, "_usable", lambda cur: False)
    with pytest.raises(duckdb.TransactionException):
        with st.write("research") as con:
            con.execute("INSERT INTO t VALUES (1, 1.0, 'lost')")
    monkeypatch.setattr(engine.Database, "_commit", staticmethod(commit))
    with st.write("research") as con:
        con.execute("INSERT INTO t VALUES (2, 1.0, 'kept')")
    assert db.stats["lease_opens"] == opens + 1
    with st.read("research") as con:
        assert con.execute("SELECT k FROM t").fetchall() == [(2,)]


def test_idle_lease_is_released_for_another_process(st, root, layout_file):
    make_table(st, "physical")  # this process now holds the physical lease (idle)
    # Without the release this writer would reach its lock timeout.
    worker(root, layout_file, "write_once", "physical", "t", "normal")


def test_failed_transaction_affects_only_its_own_database(st):
    make_table(st, "positioning")
    make_table(st, "physical")
    with st.write("physical") as con:
        ingest.upsert(con, "t", [{"k": 1, "v": 1.0, "src": "ok"}], ["k"])
    with pytest.raises(duckdb.Error):
        with st.write("positioning") as con:
            ingest.upsert(con, "t", [{"k": 1, "v": 1.0, "src": "x"}], ["k"])
            con.execute("INSERT INTO t VALUES (1, 2.0, 'duplicate key')")
    with st.write(
        "physical"
    ) as con:  # the other database is untouched and still writable
        ingest.upsert(con, "t", [{"k": 2, "v": 2.0, "src": "ok"}], ["k"])
    assert st.database("physical").query_df("SELECT count(*) AS n FROM t")["n"][0] == 2
    assert (
        st.database("positioning").query_df("SELECT count(*) AS n FROM t")["n"][0] == 0
    )


def test_busy_database_does_not_block_others(st):
    make_table(st, "trade")
    make_table(st, "ibkr")
    other = storage.for_root(
        st.root, layout=synthetic_layout(), overrides={"lock_timeout": 0.3}
    )
    held = threading.Event()
    release = threading.Event()

    def hog():
        with st.write("trade"):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hog)
    thread.start()
    held.wait(5)
    try:
        with pytest.raises(LockTimeout, match="trade"):
            with other.write("trade"):
                pass
        with other.write("ibkr") as con:  # unrelated database proceeds immediately
            ingest.upsert(con, "t", [{"k": 1, "v": 1.0, "src": "quote"}], ["k"])
    finally:
        release.set()
        thread.join()


def test_crashed_import_resumes_from_checkpoint_and_reconcile_marks_run(
    st, root, layout_file
):
    make_table(st, "trade")
    proc = worker(
        root, layout_file, "slow_import", "trade", "t", 6, 1000, 0.0, 3, wait=False
    )
    proc.communicate(timeout=120)
    assert proc.returncode == 17  # crashed after committing batch 3
    with st.read("trade") as con:
        cp = ingest.get_checkpoint(con, "trade.history")
        rows = con.execute("SELECT count(*) FROM t").fetchall()[0][0]
    assert cp.cursor == {"next": 3} and cp.rows_committed == rows == 3000
    summary = system.reconcile(st)
    assert len(summary["interrupted_runs"]) == 1
    runs = system.recent_runs(st, source="synthetic")
    assert runs[0]["status"] == "interrupted"
    resumed = worker(root, layout_file, "slow_import", "trade", "t", 6, 1000, 0.0)
    assert resumed["resumed_from"] == 3 and resumed["inserted"] == 3000
    with st.read("trade") as con:
        assert con.execute("SELECT count(*), count(DISTINCT k) FROM t").fetchall() == [
            (6000, 6000)
        ]
        assert ingest.get_checkpoint(con, "trade.history").complete
    system.reconcile(st)
    status = {r["dataset"]: r for r in system.source_status(st)}
    assert status["trade.history"]["rows_committed"] == 6000
    assert json.loads(status["trade.history"]["checkpoint"]) == {"next": 6}


def test_heavy_import_slots_limit_simultaneous_imports(st, root):
    events = []
    gate = threading.Event()

    def heavy(name):
        with st.heavy_slots.acquire(10):
            events.append(("in", name, time.time()))
            gate.wait(0.5)
            events.append(("out", name, time.time()))

    threads = [threading.Thread(target=heavy, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    kinds = [e[0] for e in sorted(events, key=lambda e: e[2])]
    assert kinds == ["in", "out", "in", "out"]  # heavy_slots=1: never two at once


def test_connections_get_bounded_memory_and_spill_directory(st):
    s = st.settings
    assert (
        s.heavy_memory * s.heavy_slots + s.light_memory * s.light_slots
        <= s.memory_budget
    )
    with st.write("ibkr") as con:
        limit = con.execute("SELECT current_setting('memory_limit')").fetchall()[0][0]
        temp = con.execute("SELECT current_setting('temp_directory')").fetchall()[0][0]
        threads = con.execute("SELECT current_setting('threads')").fetchall()[0][0]
    assert threads == s.threads
    assert limit.replace(" ", "").upper().startswith(str(s.light_memory // 2**20)[:2])
    assert Path(temp).resolve() == s.temp_dir.resolve()


def test_lock_files_live_in_lock_dir_and_release_on_exit(st):
    lock = DatabaseLock(st.settings.lock_dir, "options")
    with lock.exclusive(5):
        assert lock.writer_active()
    assert not lock.writer_active()
    assert (st.settings.lock_dir / "options.rw.lock").exists()


# -- cross-database analytics -----------------------------------------------------------------------------------
def test_cross_database_analytics_query(st):
    with st.write("options") as con:
        con.execute("CREATE TABLE iv (expiry VARCHAR, underlying VARCHAR, iv DOUBLE)")
        con.execute(
            "INSERT INTO iv VALUES ('2025-01', 'CLG5', 0.31), ('2025-02', 'CLH5', 0.29)"
        )
    with st.write("ibkr") as con:
        con.execute("CREATE TABLE fut (contract VARCHAR, settle DOUBLE)")
        con.execute("INSERT INTO fut VALUES ('CLG5', 71.2), ('CLH5', 70.8)")
    with st.analytics(["options", "ibkr"]) as con:
        rows = con.execute(
            "SELECT o.expiry, f.settle, o.iv FROM options.main.iv o "
            "JOIN ibkr.main.fut f ON f.contract = o.underlying ORDER BY o.expiry"
        ).fetchall()
    assert rows == [("2025-01", 71.2, 0.31), ("2025-02", 70.8, 0.29)]
    with pytest.raises(StorageError, match="not a DuckDB"):
        with st.analytics(["system"]):
            pass


def test_analytics_attach_is_read_only(st):
    make_table(st, "options")
    with st.analytics(["options"]) as con:
        with pytest.raises(duckdb.Error):
            con.execute("INSERT INTO options.main.t VALUES (1, 1.0, 'x')")


def test_cold_analytics_can_open_with_one_light_slot(st, root):
    make_table(st, "options")
    st.release()
    cold = storage.for_root(
        root,
        layout=synthetic_layout(),
        overrides={"light_slots": 1, "lock_timeout": 1.0},
    )
    try:
        with cold.analytics(["options"]) as con:
            assert con.execute("SELECT count(*) FROM options.main.t").fetchone() == (0,)
    finally:
        cold.release()


# -- tabular datasets (former primary CSV files) ----------------------------------------------------------------
def _csv_semantics(frame, **kwargs):
    """What pd.read_csv returned for the file the frame used to be written to."""
    return pd.read_csv(pd.io.common.StringIO(frame.to_csv(index=False)), **kwargs)


def test_dataset_round_trip_matches_csv_semantics_without_any_file(st, root):
    path = root / "data" / "clean" / "fred" / "brent_daily.csv"
    frame = pd.DataFrame(
        {
            "observation_date": ["2024-01-01", "2024-01-02", "2024-01-03"],
            "DCOILBRENTEU": [80.1, None, 0.0],
            "code": ["0012", "0013", None],
        }
    )
    assert datasets.dataset_for_path(st, path) == "clean.fred.brent_daily"
    assert (
        datasets.write(st, "clean.fred.brent_daily", frame, legacy_path=path)
        == "written"
    )
    assert not path.exists()  # exports are off: no file anywhere
    stored = datasets.read(st, "clean.fred.brent_daily")
    pd.testing.assert_frame_equal(stored, _csv_semantics(frame))
    assert math.isnan(stored["DCOILBRENTEU"][1]) and stored["DCOILBRENTEU"][2] == 0.0
    assert (
        datasets.write(st, "clean.fred.brent_daily", frame, legacy_path=path)
        == "unchanged"
    )
    with st.read("fundamentals") as con:
        assert con.execute("SELECT revision, row_count FROM _datasets").fetchall() == [
            (1, 3)
        ]


TRICKY = pd.DataFrame(
    {
        "code": ["0012", "0013", "7"],
        "ratio": ["1.50", "2", None],
        "na_text": ["NA", "null", ""],
        "note": ["a,b", 'he said "hi"', "line1\nline2"],
        "neg_zero": ["-0", "0", "1"],
        "big": [2**62, -(2**62), 0],
        "flt": [0.1, float("nan"), float("inf")],
        "day": ["2024-02-29", "1999-12-31", None],
        "flag": [True, False, True],
        "unicode": ["Ölfeld", "原油", "naïve"],
        "zero": [0.0, 0.0, -0.0],
        "ts": ["2024-01-02T03:04:05+00:00", "2024-01-03T00:00:00+00:00", None],
        "price": ["12.50", "2710.10", "0.05"],
    }
)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"dtype": str, "keep_default_na": False},
        {"dtype": str},
        {"keep_default_na": False},
        {"na_filter": False},
        {"usecols": ["code", "day"]},
        {"nrows": 2},
        {"dtype": {"code": str}},
    ],
)
def test_dataset_reads_give_read_csv_semantics(st, kwargs):
    datasets.write(st, "clean.eia.tricky", TRICKY)
    got = datasets.read(st, "clean.eia.tricky", **kwargs)
    expected = _csv_semantics(TRICKY, **kwargs)
    pd.testing.assert_frame_equal(got, expected, check_dtype=False)


def test_dataset_columns_get_native_types_and_identifiers_survive(st):
    frame = pd.DataFrame(
        {
            "week": ["2024-01-05", "2024-01-12"],
            "value": [430.1, 431.0],
            "count": [3, 4],
            "code": ["0012", "0013"],
            "flag": [True, False],
            "price": ["1.50", "2.25"],
            "seen": ["2024-01-06T10:00:00+00:00", "2024-01-13T10:00:00+00:00"],
            "mixed": ["1.5", "x"],
        }
    )
    datasets.write(st, "clean.mysteel.typed", frame)
    with st.read("fundamentals") as con:
        types = dict(
            con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'v_clean_mysteel_typed'"
            ).fetchall()
        )
        span = con.execute(
            "SELECT max(week) - min(week), sum(price), min(seen) FROM v_clean_mysteel_typed"
        ).fetchall()[0]
    assert types == {
        "week": "DATE",
        "value": "DOUBLE",
        "count": "BIGINT",
        "code": "VARCHAR",
        "flag": "BOOLEAN",
        "price": "DECIMAL(18,2)",
        "seen": "TIMESTAMP WITH TIME ZONE",
        "mixed": "VARCHAR",
    }
    assert (
        span[0] == 7 and float(span[1]) == 3.75 and span[2].year == 2024
    )  # native SQL on typed columns
    text = datasets.read(st, "clean.mysteel.typed", dtype=str, keep_default_na=False)
    assert text["code"].tolist() == ["0012", "0013"] and text["price"].tolist() == [
        "1.50",
        "2.25",
    ]
    assert text["seen"].tolist() == [
        "2024-01-06T10:00:00+00:00",
        "2024-01-13T10:00:00+00:00",
    ]


def test_compatible_datasets_share_one_table_and_query_natively(st):
    for series, values in (("VIXCLS", [13.1, 14.2]), ("DTB3", [5.2, 5.1])):
        datasets.write(
            st,
            f"clean.fred.{series.lower()}",
            pd.DataFrame(
                {
                    "observation_date": ["2024-01-02", "2024-01-03"],
                    series: values,
                    "first_seen_at": ["2024-01-03T00:00:00+00:00"] * 2,
                }
            ),
        )
    with st.read("fundamentals") as con:
        tables = {
            r[0]
            for r in con.execute("SELECT DISTINCT table_name FROM _datasets").fetchall()
        }
        joined = con.execute(
            "SELECT v.observation_date, v.VIXCLS, t.DTB3 FROM v_clean_fred_vixcls v "
            "JOIN v_clean_fred_dtb3 t USING (observation_date) "
            "WHERE observation_date >= DATE '2024-01-03'"
        ).fetchall()
    assert tables == {
        "ds_fred_observations"
    }  # one long table, not one table per series
    assert [(str(d), a, b) for d, a, b in joined] == [("2024-01-03", 14.2, 5.1)]
    assert list(datasets.read(st, "clean.fred.dtb3").columns) == [
        "observation_date",
        "DTB3",
        "first_seen_at",
    ]


def test_incremental_write_changes_only_new_and_revised_rows(st):
    n = 50_000
    frame = pd.DataFrame(
        {
            "period": pd.date_range("1900-01-01", periods=n).strftime("%Y-%m-%d"),
            "series": "W",
            "value": [float(i) for i in range(n)],
        }
    )
    datasets.write(st, "clean.eia.long_history", frame)
    revised = pd.concat(
        [
            frame,
            pd.DataFrame({"period": ["2100-01-01"], "series": ["W"], "value": [1.0]}),
        ],
        ignore_index=True,
    )
    revised.loc[10, "value"] = -1.0  # one publisher revision deep in the history
    datasets.write(st, "clean.eia.long_history", revised)
    with st.read("fundamentals") as con:
        assert con.execute(
            "SELECT rows_inserted, rows_deleted, revision, row_count FROM _datasets "
            "WHERE dataset = 'clean.eia.long_history'"
        ).fetchall() == [(2, 1, 2, n + 1)]
    pd.testing.assert_frame_equal(
        datasets.read(st, "clean.eia.long_history"), _csv_semantics(revised)
    )
    middle = pd.concat(
        [
            revised.iloc[:100],
            pd.DataFrame({"period": ["1900-04-10b"], "series": ["W"], "value": [7.0]}),
            revised.iloc[100:],
        ],
        ignore_index=True,
    )
    datasets.write(
        st, "clean.eia.long_history", middle
    )  # a row inserted in the middle keeps its position
    got = datasets.read(st, "clean.eia.long_history")
    assert got["period"].iloc[100] == "1900-04-10b" and len(got) == n + 2
    with st.read("fundamentals") as con:
        assert con.execute(
            "SELECT rows_inserted, rows_deleted FROM _datasets WHERE dataset = "
            "'clean.eia.long_history'"
        ).fetchall() == [(1, 0)]


def test_duplicate_rows_are_kept_as_written(st):
    frame = pd.DataFrame(
        {"a": [1, 1, 2, 1], "b": ["x", "x", "y", "x"]}
    )  # identical rows are not merged
    datasets.write(st, "clean.gacc.dupes", frame)
    pd.testing.assert_frame_equal(datasets.read(st, "clean.gacc.dupes"), frame)
    datasets.write(st, "clean.gacc.dupes", frame.iloc[:3])
    pd.testing.assert_frame_equal(datasets.read(st, "clean.gacc.dupes"), frame.iloc[:3])


def test_blank_and_header_only_datasets(st):
    datasets.write(st, "clean.eia.header_only", pd.DataFrame(columns=["a", "b"]))
    assert datasets.read_text(st, "clean.eia.header_only") == "a,b\n"
    assert list(datasets.read(st, "clean.eia.header_only").columns) == ["a", "b"]
    datasets.write(st, "clean.eia.blank", pd.DataFrame())
    assert datasets.read(st, "clean.eia.blank").empty
    assert (
        datasets.read(st, "clean.eia.never_written").empty
        and datasets.read_text(st, "clean.eia.never") is None
    )


def test_generation_editions_store_only_changed_rows(st, root):
    from backend.storage import path_io

    base = pd.DataFrame(
        {"record_id": [f"r{i}" for i in range(1000)], "value": ["0012"] * 1000}
    )
    v2 = pd.concat(
        [base.iloc[5:], pd.DataFrame({"record_id": ["n1"], "value": ["5"]})],
        ignore_index=True,
    )
    v3 = v2.assign(zone_sha256="z")  # the schema grew: every row differs
    paths = []
    for vid, frame in (("0" * 32, base), ("1" * 32, v2), ("f" * 32, v3)):
        path = (
            root / "data" / "clean" / "gfw" / "versions" / vid / "vessel_activity.csv"
        )
        path_io.atomic_write_csv(frame, path)
        paths.append(path)
        assert not path.exists()
        assert (
            path_io.data_digest(path)
            == __import__("hashlib").sha256(path_io.read_data_bytes(path)).hexdigest()
        )
    st2 = storage.for_root(root)
    path_io.atomic_write_csv(base, root / "data/clean/gfw/snapshot.csv")
    assert registry.snapshot_paths(
        st2, "data/clean/gfw/", ["physical", "positioning"]
    ) == ["data/clean/gfw/snapshot.csv"]
    assert registry.snapshot_paths(st2, "data/clean/gfw/", ["fundamentals"]) == []
    assert datasets.editions(st2, "clean.gfw.vessel_activity") == [
        "0" * 32,
        "1" * 32,
        "f" * 32,
    ]
    with st2.read("physical") as con:
        stored = con.execute(
            "SELECT count(*) FROM ds_clean_gfw_vessel_activity"
        ).fetchall()[0][0]
        per_edition = dict(
            con.execute(
                "SELECT _edition, count(*) FROM v_clean_gfw_vessel_activity GROUP BY 1"
            ).fetchall()
        )
    assert stored == 1000 + 1 + 996  # v2 added one row; v3 rewrote all (new column)
    assert per_edition == {"0" * 32: 1000, "1" * 32: 996, "f" * 32: 996}
    first = path_io.read_dataset_csv(paths[0], dtype=str, keep_default_na=False)
    assert (
        first.iloc[0].to_dict() == {"record_id": "r0", "value": "0012"}
        and len(first) == 1000
    )
    assert list(path_io.read_dataset_csv(paths[2], dtype=str).columns) == [
        "record_id",
        "value",
        "zone_sha256",
    ]
    with pytest.raises(StorageError, match="immutable"):
        path_io.atomic_write_csv(
            base.iloc[:3], paths[0]
        )  # an existing edition cannot change
    path_io.atomic_write_csv(base, paths[0])  # identical rewrite: fine
    with pytest.raises(FileNotFoundError):
        path_io.read_dataset_csv(
            paths[0].parent.parent / ("e" * 32) / "vessel_activity.csv"
        )


def test_random_frames_round_trip(st):
    import numpy as np

    rng = np.random.default_rng(7)
    for i in range(15):
        n = int(rng.integers(0, 40))
        frame = pd.DataFrame(
            {
                "i": rng.integers(-(10**12), 10**12, n),
                "f": rng.normal(0, 1e6, n).round(int(rng.integers(0, 8))),
                "s": [
                    "".join(rng.choice(list('ab,"\n 0Ü'), int(rng.integers(0, 6))))
                    for _ in range(n)
                ],
                "maybe": [
                    None if rng.random() < 0.3 else float(rng.random())
                    for _ in range(n)
                ],
            }
        )
        datasets.write(st, f"clean.eia.random_{i}", frame)
        for kwargs in ({}, {"dtype": str, "keep_default_na": False}):
            pd.testing.assert_frame_equal(
                datasets.read(st, f"clean.eia.random_{i}", **kwargs),
                _csv_semantics(frame, **kwargs),
                check_dtype=False,
                obj=str(i),
            )
        rewritten = (
            frame.sample(frac=1.0, random_state=i) if n else frame
        )  # reorder: positions follow
        datasets.write(st, f"clean.eia.random_{i}", rewritten)
        pd.testing.assert_frame_equal(
            datasets.read(st, f"clean.eia.random_{i}"),
            _csv_semantics(rewritten),
            check_dtype=False,
            obj=f"{i} reordered",
        )


def test_lib_common_routes_dataset_paths_through_duckdb(root):
    from backend.storage import path_io

    path = root / "data" / "clean" / "eia" / "cushing_crude_stocks_weekly.csv"
    assert path_io.read_csv_if_exists(path).empty and not path_io.data_exists(path)
    frame = pd.DataFrame({"week": ["2024-01-05"], "value": [33.1]})
    path_io.atomic_write_csv(frame, path)
    st = storage.for_root(root)
    assert (
        st.database("fundamentals").path
        == root.resolve() / "data" / "db" / "fundamentals.duckdb"
    )
    assert (
        not path.exists()
        and path_io.data_exists(path)
        and path_io.data_stamp(path) == "r1"
    )
    pd.testing.assert_frame_equal(
        path_io.read_csv_if_exists(path), _csv_semantics(frame)
    )
    assert path_io.read_data_rows(path) == [{"week": "2024-01-05", "value": "33.1"}]
    assert path_io.data_mtime(path) > time.time() - 60
    other = root / "reports" / "something.csv"  # not a dataset path: still a plain file
    path_io.atomic_write_csv(frame, other)
    assert other.exists() and not datasets.dataset_for_path(st, other)


def test_optional_exports_never_overwrite_a_foreign_file(root):
    st = storage.for_root(root, layout=synthetic_layout(), overrides={"exports": True})
    path = root / "data" / "clean" / "cftc" / "cl_nymex.csv"
    path.parent.mkdir(parents=True)
    path.write_text(
        "report_date,net\n2001-01-02,5\n"
    )  # a file the storage layer did not write
    datasets.write(
        st,
        "clean.cftc.cl_nymex",
        pd.DataFrame({"report_date": ["2024-01-02"], "net": [1]}),
        legacy_path=path,
    )
    assert path.read_text() == "report_date,net\n2001-01-02,5\n"
    path.unlink()
    datasets.write(
        st,
        "clean.cftc.cl_nymex",
        pd.DataFrame({"report_date": ["2024-01-09"], "net": [2]}),
        legacy_path=path,
    )
    assert path.read_text() == "report_date,net\n2024-01-09,2\n"
    out = datasets.export(
        st, "clean.cftc.cl_nymex", root / "exports" / "cot.parquet", fmt="parquet"
    )
    assert pd.read_parquet(out).to_dict("records")[0]["net"] == 2


def test_run_log_lives_in_system_sqlite(root, monkeypatch):
    from backend.storage import system

    monkeypatch.setattr(system, "LOGS", root / "logs")
    system.append_run_log("fred", "brent_daily", "success", 10, 12, 2, 1, "ok")
    system.append_run_log("cftc", "cl_nymex", "error", note="HTTP 503")
    log = system.read_run_log(root)
    assert list(log.columns) == system.RUN_LOG_COLUMNS
    assert log[["source", "status", "new_rows"]].values.tolist() == [
        ["fred", "success", 2],
        ["cftc", "error", 0],
    ]
    assert not (root / "logs" / "sync_runs.csv").exists()


def test_run_log_records_the_writing_step(root, monkeypatch):
    """append_run_log tags each row with the sync step that wrote it (SR_RUN_ID/SR_STEP from the runner), so the
    runner counts only its own step's rows while other tiers write concurrently."""
    import backend.storage as storage
    from backend.storage import system

    monkeypatch.setattr(system, "LOGS", root / "logs")
    monkeypatch.setenv("SR_RUN_ID", "run-1")
    monkeypatch.setenv("SR_STEP", "eia/90_sync_all_eia.py")
    system.append_run_log("EIA", "wpsr", "ok", new_rows=3)
    monkeypatch.delenv("SR_RUN_ID")
    monkeypatch.delenv("SR_STEP")
    system.append_run_log("EIA", "manual", "ok")
    with storage.for_root(root).read("system") as con:
        rows = con.execute(
            "SELECT dataset, run_id, step FROM run_log ORDER BY id"
        ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("wpsr", "run-1", "eia/90_sync_all_eia.py"),
        ("manual", None, None),
    ]


def test_commit_markers_track_data_and_derived_channels_separately(st):
    db = st.database("options")
    make_table(st, "options")
    data_marker, derived_marker = db.commit_marker("data"), db.commit_marker("derived")
    before = data_marker.read_text()
    with st.write("options", mark="derived") as con:
        ingest.upsert(con, "t", [{"k": 1, "v": 1.0, "src": "cache"}], ["k"])
    assert data_marker.read_text() == before and derived_marker.exists()
    with st.write("options") as con:
        ingest.upsert(con, "t", [{"k": 2, "v": 1.0, "src": "capture"}], ["k"])
    assert data_marker.read_text() != before
    with pytest.raises(RuntimeError):
        changed = data_marker.read_text()
        with st.write("options") as con:
            ingest.upsert(con, "t", [{"k": 3, "v": 1.0, "src": "x"}], ["k"])
            raise RuntimeError("rolled back")
    assert data_marker.read_text() == changed  # a rolled-back write is not a change


@pytest.mark.parametrize("channel", ["data", "derived"])
def test_failed_marker_replace_retries_without_replaying_transaction(
    st, monkeypatch, channel
):
    db = st.database("options")
    make_table(st, "options")
    data_before = db.commit_marker().read_text()
    marker = db.commit_marker(channel)
    replace = os.replace
    marker_attempts = []

    def fail_once(src, dest):
        if dest == marker:
            marker_attempts.append(src)
            if len(marker_attempts) == 1:
                raise PermissionError("fixture marker failure")
        return replace(src, dest)

    monkeypatch.setattr(os, "replace", fail_once)
    with db.write(mark=channel) as con:
        con.execute("INSERT INTO t VALUES (1, 1, 'fixture')")

    assert len(marker_attempts) == 2
    assert all(not path.exists() for path in marker_attempts)
    assert marker.read_text() != data_before
    if channel == "derived":
        assert db.commit_marker().read_text() == data_before
    with db.read() as con:
        assert con.execute("SELECT k FROM t").fetchall() == [(1,)]


def test_scheduler_runs_are_recorded_in_system_job_history(root):
    from datetime import datetime, timezone
    from backend.orchestration import scheduler

    run = {
        "sources": ["fred", "cftc"],
        "started_at": "2026-12-06T10:00:00+00:00",
        "log": "logs/x.log",
    }
    scheduler.record_job_history(
        root,
        "daily",
        "daily",
        run,
        0,
        datetime(2026, 12, 6, 10, 5, tzinfo=timezone.utc),
        {"fred": "ok", "cftc": "failed"},
    )
    scheduler.record_job_history(
        root,
        "daily",
        "daily",
        run,
        scheduler.LOCK_BUSY,
        datetime(2026, 12, 6, 10, 6, tzinfo=timezone.utc),
        {},
    )
    for code, result in [(0, "skipped"), (None, "ok"), (1, "ok")]:
        scheduler.record_job_history(
            root,
            "daily",
            "daily",
            run,
            code,
            datetime(2026, 12, 6, 10, 7, tzinfo=timezone.utc),
            {"fred": result, "cftc": result},
        )
    with storage.for_root(root).read("system") as con:
        rows = [
            dict(r)
            for r in con.execute(
                "SELECT job, status, exit_code, detail FROM job_history ORDER BY job_id"
            )
        ]
    assert [(r["job"], r["status"], r["exit_code"]) for r in rows] == [
        ("daily", "failed", 0),
        ("daily", "busy", 75),
        ("daily", "skipped", 0),
        ("daily", "success", None),
        ("daily", "failed", 1),
    ]
    assert json.loads(rows[0]["detail"])["results"] == {"fred": "ok", "cftc": "failed"}


def test_run_log_maintains_per_source_status(root, monkeypatch):
    from backend.storage import system

    monkeypatch.setattr(system, "LOGS", root / "logs")
    system.append_run_log("fred", "brent_daily", "ok", new_rows=3)
    system.append_run_log("cftc", "cl_nymex", "error", note="HTTP 503")
    system.append_run_log("cftc", "cl_nymex", "error", note="HTTP 503 again")
    status = {
        (r["source"], r["dataset"]): r
        for r in system.source_status(storage.for_root(root))
    }
    assert status[("fred", "brent_daily")]["last_status"] == "success"
    assert status[("fred", "brent_daily")]["last_success_at"] is not None
    cftc = status[("cftc", "cl_nymex")]
    assert (cftc["last_status"], cftc["consecutive_failures"], cftc["last_error"]) == (
        "failed",
        2,
        "HTTP 503 again",
    )
    assert cftc["last_success_at"] is None
    system.append_run_log("cftc", "cl_nymex", "ok")
    cftc = {
        (r["source"], r["dataset"]): r
        for r in system.source_status(storage.for_root(root))
    }[("cftc", "cl_nymex")]
    assert (cftc["last_status"], cftc["consecutive_failures"]) == ("success", 0)


def test_dataset_delete_removes_rows_view_and_registry(root):
    from backend.storage import path_io

    path = root / "data/clean/gacc/obsolete.csv"
    path_io.atomic_write_csv(pd.DataFrame({"period": ["2026-01"], "value": [1]}), path)
    kept = root / "data/clean/gacc/kept.csv"
    path_io.atomic_write_csv(pd.DataFrame({"period": ["2026-02"], "value": [2]}), kept)
    assert path_io.data_exists(path)
    path_io.remove_data(path)
    assert not path_io.data_exists(path) and path_io.data_exists(kept)
    path_io.remove_data(path)  # idempotent
    with storage.for_root(root).read("fundamentals") as con:
        assert con.execute(
            "SELECT DISTINCT _dataset FROM ds_gacc_trade"
        ).fetchall() == [("clean.gacc.kept",)]


def test_run_log_readers_see_collector_updates(root, monkeypatch):
    """Readers of the former logs/sync_runs.csv read the run_log table (no CSV is written any more)."""
    from backend.storage import system
    from backend.markets.energy.sync import upstream_successes

    monkeypatch.setattr(system, "LOGS", root / "logs")
    system.append_run_log("EIA", "us_working_gas_storage_weekly", "ok", new_rows=1)
    system.append_run_log("EIA", "wpsr", "error", note="HTTP 500")
    assert not (root / "logs/sync_runs.csv").exists()
    found = upstream_successes(root)
    assert set(found) == {("EIA", "us_working_gas_storage_weekly")}


@pytest.mark.parametrize(
    "text",
    [
        "a,b\r\n1,x\r\n2,y\r\n",  # csv.writer / DictWriter default line ending
        'a,b\n"1",x\n',  # quoting pandas would not reproduce
        'a,b\r\n1,"multi\r\nline"\r\n',  # CRLF inside a quoted field
    ],
)
def test_csv_bytes_writers_store_the_same_data(root, text):
    """Byte writers of dataset paths (lib.path_io.atomic_write_bytes) store the parsed rows; the canonical rendering
    is semantically equal and stable, and an identical rewrite is a no-op."""
    import io
    from backend.storage import path_io

    path = root / "data/clean/fred/odd.csv"
    path_io.atomic_write_bytes(path, text.encode())
    expected = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    pd.testing.assert_frame_equal(
        path_io.read_dataset_csv(path, dtype=str, keep_default_na=False), expected
    )
    rendered = path_io.read_data_bytes(path)
    path_io.atomic_write_bytes(path, text.encode())
    path_io.atomic_write_bytes(
        path, rendered
    )  # re-storing its own rendering changes nothing
    st, ref = storage.paths.locate(path)
    assert [d for d in datasets.listing(st) if d["dataset"] == ref.dataset][0][
        "revision"
    ] == 1
    assert path_io.read_data_bytes(path) == rendered


def test_resolved_path_through_a_symlinked_data_dir_maps_to_the_checkout(
    tmp_path, monkeypatch
):
    """Production's data/ is a symlink to the external volume: a resolved dataset path must still belong to the
    checkout, not to the volume's parent directory as another root with its own empty databases (2026-12-07)."""
    from backend.storage import paths
    from backend.storage import path_io

    checkout, volume = tmp_path / "checkout", tmp_path / "volume"
    (volume / "data").mkdir(parents=True)
    checkout.mkdir()
    (checkout / "data").symlink_to(volume / "data")
    monkeypatch.setattr(storage.paths, "ROOT", checkout)
    db_dir = volume / "db"
    db_dir.mkdir()
    (db_dir / storage_config.MARKER).touch()
    monkeypatch.setenv("SR_STORAGE_ROOT", str(checkout))
    monkeypatch.setenv("SR_STORAGE_DIR", str(db_dir))
    storage.for_root(checkout).database("fundamentals").migrate()
    path = checkout / "data/clean/fred/linked.csv"
    path_io.atomic_write_bytes(path, b"a,b\n1,x\n")
    resolved = path.resolve()
    assert str(resolved).startswith(str(volume.resolve()))
    st, ref = paths.locate(resolved)
    assert Path(st.root) == checkout and ref.rel == "data/clean/fred/linked.csv"
    assert path_io.read_data_bytes(resolved) == path_io.read_data_bytes(path)
    assert not (
        volume / "state"
    ).exists()  # no second root (its locks) beside the volume's data
    # A plain (unlinked) root keeps the old rule: the directory above data/.
    plain = tmp_path / "plain"
    assert paths._root_and_rel(plain / "data/clean/fred/x.csv") == (
        str(plain),
        "data/clean/fred/x.csv",
    )


def test_reading_a_dataset_after_another_widened_its_shared_column(root):
    """EIA company-import years share one table: a later year whose RPT_PERIOD is not a timestamp widens the column to
    VARCHAR, and the years stored before must still read back (DuckDB refused strftime(VARCHAR), 2026-12-07)."""
    from backend.storage import paths
    from backend.storage import path_io

    base = root / "data/clean/eia_petroleum/company_files"
    early = pd.DataFrame(
        {
            "RPT_PERIOD": ["1986-01-01 00:00:00", "1986-02-01 00:00:00"],
            "QUANTITY": [1, 2],
        }
    )
    late = pd.DataFrame({"RPT_PERIOD": ["2001-01", "2001-02"], "QUANTITY": [3, 4]})
    path_io.atomic_write_csv(early, base / "1986.csv")
    before = path_io.read_data_bytes(base / "1986.csv")
    path_io.atomic_write_csv(late, base / "2001.csv")
    st, ref = paths.locate(base / "1986.csv")
    with st.database_for(ref.dataset).read() as con:
        assert (
            con.execute(
                "SELECT data_type FROM information_schema.columns WHERE table_name = 'ds_eia_company_imports' "
                "AND column_name = 'RPT_PERIOD'"
            ).fetchone()[0]
            == "VARCHAR"
        )
    assert path_io.read_data_bytes(base / "1986.csv") == before
    pd.testing.assert_frame_equal(
        path_io.read_dataset_csv(base / "1986.csv", dtype=str), early.astype(str)
    )
    assert path_io.read_dataset_csv(base / "2001.csv", dtype=str)[
        "RPT_PERIOD"
    ].tolist() == ["2001-01", "2001-02"]


def test_duplicate_column_names_are_refused(root):
    from backend.storage import path_io

    with pytest.raises(StorageError, match="duplicate column"):
        path_io.atomic_write_csv(
            pd.DataFrame([[1, 2]], columns=["a", "A"]), root / "data/clean/fred/dup.csv"
        )


def test_locked_reader_rejects_nested_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("SR_STORAGE_SNAPSHOTS", "locked")
    st = storage.for_root(
        tmp_path, layout=synthetic_layout(), overrides={"lock_timeout": 0.2}
    )
    make_table(st, "binance")
    st.release()
    with st.read("binance") as con:
        with pytest.raises(StorageError, match="inside a read"):
            with st.write("binance"):
                pytest.fail("read unexpectedly upgraded")
        assert con.execute("SELECT count(*) FROM t").fetchone() == (0,)
    with st.write("binance") as con:
        con.execute("INSERT INTO t VALUES (1, 2, 'test')")


def test_read_only_sqlite_open_never_creates_file(st):
    db = st.database("system")
    with pytest.raises(StorageError, match="does not exist"):
        db._open_sqlite(read_only=True)
    assert not db.path.exists()


def test_option_table_types_resolve_current_schema(memory_duckdb):
    from backend.markets.options.store import table_types

    con = memory_duckdb
    con.execute("CREATE TABLE sample_types (v BIGINT)")
    con.execute("CREATE SCHEMA other")
    con.execute("CREATE TABLE other.sample_types (v VARCHAR)")
    assert table_types(con, "sample_types") == {"v": "BIGINT"}
    con.execute("SET schema = 'other'")
    assert table_types(con, "sample_types") == {"v": "VARCHAR"}


def test_heavy_stream_uses_only_heavy_slot(st, monkeypatch):
    make_table(st, "binance")
    db = st.database("binance")
    with db.write(heavy=True) as con:
        expected = con.execute("SELECT current_setting('memory_limit')").fetchone()

    def unexpected_light_slot(*args, **kwargs):
        pytest.fail("heavy stream requested a light slot")

    monkeypatch.setattr(st.light_slots, "acquire", unexpected_light_slot)

    def apply(con, batch):
        assert (
            con.execute("SELECT current_setting('memory_limit')").fetchone() == expected
        )
        return ingest.Result()

    ingest.stream(db, "test", [(1, [{"k": 1}])], apply)


def test_handover_checkpoint_releases_state_mutex(st, monkeypatch):
    make_table(st, "binance")
    db = st.database("binance")
    monkeypatch.setattr(
        db, "wal_bytes", lambda: st.settings.handover_checkpoint_bytes + 1
    )

    def checkpoint(*args, **kwargs):
        acquired = threading.Event()

        def probe():
            with db._mutex:
                acquired.set()

        thread = threading.Thread(target=probe)
        thread.start()
        thread.join(timeout=1)
        assert acquired.is_set()

    monkeypatch.setattr(db, "checkpoint", checkpoint)
    # Checkpoint exceptions are logged and swallowed. Record them for the assertion.
    errors = []
    monkeypatch.setattr(
        "backend.storage.engine.obs.error", lambda *args, **kwargs: errors.append(args)
    )
    db.release()
    assert not errors
    assert not db.lock.writer_active()


def test_sqlite_read_checks_schema_on_reopen(st):
    import sqlite3

    db = st.database("system")
    with db.write() as con:
        con.execute("CREATE TABLE probe (value INTEGER)")
        con.execute("INSERT INTO probe VALUES (42)")
    reopened = storage.Database(st, db.spec)
    with reopened.read() as con:
        assert con.execute("SELECT value FROM probe").fetchone()[0] == 42
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            con.execute("INSERT INTO probe VALUES (0)")


def test_options_upsert_preserves_input_order_when_scan_order_changes(
    memory_duckdb, monkeypatch
):
    from backend.markets.options import store

    con = memory_duckdb
    con.execute("CREATE TABLE reorder_probe (k BIGINT PRIMARY KEY, v BIGINT)")
    original = store.registered

    def reversed_scan(con, data):
        return original(con, data.take(list(reversed(range(data.num_rows)))))

    monkeypatch.setattr(store, "registered", reversed_scan)
    store.upsert_rows(
        con, "reorder_probe", [{"k": 1, "v": 10}, {"k": 1, "v": 20}], ("k",), ("k", "v")
    )
    assert con.execute("SELECT v FROM reorder_probe").fetchall() == [(20,)]


def test_cold_heavy_reader_uses_its_admitted_budget_without_raising_light_limit(st):
    db = st.database("fundamentals")
    with db.write() as con:
        con.execute("CREATE TABLE heavy_reader_fixture AS SELECT 42 AS value")
    st.release()
    # A new storage instance must also use the heavy budget for its schema read.
    fresh = type(st)(st.settings)
    db = fresh.database("fundamentals")
    try:
        with db.read(heavy=True) as con:
            value, memory = con.execute(
                "SELECT value, current_setting('memory_limit') FROM heavy_reader_fixture"
            ).fetchone()
            assert value == 42
            assert (
                storage.config.parse_size(memory)
                == st.settings.heavy_memory // 2**20 * 2**20
            )
            assert fresh.heavy_slots.in_use() == 1
            assert fresh.light_slots.in_use() == 0
        with db.read() as con:
            memory = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            assert (
                storage.config.parse_size(memory)
                == st.settings.light_memory // 2**20 * 2**20
            )
        assert fresh.heavy_slots.in_use() == 0
    finally:
        fresh.release()


def test_reissued_migrations_keep_databases_and_rename_tables_only_when_needed(
    tmp_path,
):
    """A step moved to another component, with its table prefix, is not applied again."""
    import hashlib

    root, old, new = tmp_path / "root", tmp_path / "old", tmp_path / "new"
    root.mkdir()
    first = "CREATE TABLE {0}_rows (id INTEGER PRIMARY KEY);"
    second = "ALTER TABLE {0}_rows ADD COLUMN note VARCHAR;"
    rename = "ALTER TABLE {0}_rows RENAME TO final_rows;"

    def write(schema, name, *files):
        folder = schema / "positioning"
        for component, file, sql in files:
            (folder / component).mkdir(parents=True, exist_ok=True)
            (folder / component / file).write_text(sql.format(name))

    write(old, "before", ("before", "0001_rows.sql", first))
    st = storage.for_root(root, layout=LAYOUT, schema_dir=old)
    with st.write("positioning") as con:
        con.execute("INSERT INTO before_rows VALUES (7)")
    st.release()

    write(
        new,
        "after",
        ("after", "0001_rows.sql", first),
        ("after", "0002_note.sql", second),
        ("last", "0001_rename.sql", rename),
    )
    st = storage.for_root(root, layout=LAYOUT, schema_dir=new)
    with pytest.raises(SchemaError, match="unknown to this code"):
        st.database("positioning").migrate()
    st.release()

    sidecar = new / "positioning/after/0001_rows.replaces"
    sidecar.write_text(hashlib.sha256(first.format("before").encode()).hexdigest())
    st = storage.for_root(root, layout=LAYOUT, schema_dir=new)
    db = st.database("positioning")
    db.migrate()
    db.migrate()
    with st.read("positioning") as con:
        assert con.execute("SELECT * FROM final_rows").fetchall() == [(7, None)]
        done = migrations.applied(con)
    assert ("before", 1) in done and ("after", 1) not in done
    assert not migrations.pending(db.steps(), done)
    assert not migrations.check(db.steps(), done)

    sidecar.write_text("not a checksum")
    with pytest.raises(migrations.MigrationError, match="SHA-256"):
        migrations.steps_for("positioning", "duckdb", new)

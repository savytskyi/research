"""Backup, verification and restore of all databases (storage/backup.py) on synthetic but representative data.

Never touches production: every test builds its own root. The backup is taken while a writer keeps committing, so
it must capture one committed state per database (complete batches, nothing half-written) and restore exactly.
"""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pandas as pd
import pytest

import backend.storage as storage
from backend.storage import backup, datasets, ingest, system

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import storage_stress_worker as stress  # noqa: E402


def populate(st):
    """Options captures with IV/Greeks, Polymarket history and revisions, energy observations with revisions,
    ingest checkpoints, typed datasets with revisions and editions, and system.sqlite run state."""
    st.migrate_all()
    with st.write("options") as con:
        con.execute(
            "INSERT INTO futures_contracts (con_id, symbol, local_symbol, exchange, currency, last_trade_date, "
            "first_seen_at, last_seen_at) VALUES (1001, 'CL', 'CLF7', 'NYMEX', 'USD', '20261218', "
            "'2026-11-01', '2026-12-01')"
        )
        con.execute(
            "INSERT INTO option_expiries (underlying_con_id, trading_class, expiry, exchange, first_seen_at, "
            "last_seen_at) VALUES (1001, 'LO', '20261216', 'NYMEX', '2026-11-01', '2026-12-01')"
        )
        expiry = con.execute("SELECT id FROM option_expiries").fetchall()[0][0]
        con.execute(
            f"INSERT INTO option_contracts (con_id, underlying_con_id, expiry_id, symbol, local_symbol, "
            f'trading_class, exchange, currency, expiry, strike, "right", first_seen_at, last_seen_at) '
            f"SELECT 50000 + range, 1001, {expiry}, 'CL', 'LO ' || range, 'LO', 'NYMEX', 'USD', '20261216', "
            f"50 + range * 0.5, CASE WHEN range % 2 = 0 THEN 'C' ELSE 'P' END, '2026-11-01', '2026-12-01' "
            f"FROM range(200)"
        )
        for run in range(5):
            con.execute(
                "INSERT INTO option_snapshot_runs (symbol, exchange, started_at, trading_date, status) "
                "VALUES ('CL', 'NYMEX', ?, '2026-12-01', 'ok')",
                [f"2026-12-01T1{run}:00:00Z"],
            )
        con.execute(
            "INSERT INTO option_observations (run_id, option_contract_id, captured_at, trading_date, "
            "underlying_con_id, status, bid, ask, implied_volatility, model_delta, model_gamma, model_vega, model_theta) "
            "SELECT r.id, c.id, r.started_at, '2026-12-01', 1001, 'complete', 1 + c.strike / 100, "
            "1.05 + c.strike / 100, 0.3 + r.id / 1000, 0.5 - c.strike / 1000, 0.01, 0.2, -0.03 "
            "FROM option_snapshot_runs r CROSS JOIN option_contracts c"
        )
        ingest.set_checkpoint(con, "options.capture", {"last_run": 5})
    with st.write("polymarket") as con:
        con.execute(
            "INSERT INTO pm_price_history SELECT 'tok' || (range % 7), 1700000000 + range * 60, "
            "(range % 100) / 100.0, '2026-12-01T00:00:00Z' FROM range(5000)"
        )
        con.execute(
            "INSERT INTO pm_price_history_revisions SELECT 'tok' || (range % 7), 1700000000 + range * 60, "
            "0.5, '2026-11-30T00:00:00Z', '2026-12-01T00:00:00Z' FROM range(0, 5000, 50)"
        )
        ingest.set_checkpoint(con, "polymarket.history", {"cursor": "abc"})
    frame = pd.DataFrame(
        {
            "observation_date": pd.date_range("2000-01-01", periods=3000).strftime(
                "%Y-%m-%d"
            ),
            "value": [i * 0.25 for i in range(3000)],
            "code": [f"{i:04d}" for i in range(3000)],
        }
    )
    datasets.write(st, "clean.eia.synthetic_series", frame)
    frame.loc[10, "value"] = -1.5  # a revision: one changed row
    datasets.write(st, "clean.eia.synthetic_series", frame)
    for gen in range(3):  # immutable editions (fast-source generations)
        datasets.write(
            st, "clean.nga.warnings", frame.head(500 + gen), edition=f"gen{gen}"
        )
    with st.write("fundamentals") as con:
        con.execute(
            "INSERT INTO series (id, source, source_series_id, commodity, product, metric, frequency, unit, "
            "scope, definition) VALUES ('s1', 'eia', 'X', 'oil', 'crude', 'stocks', 'weekly', 'kb', 'us', 'd')"
        )
    run = system.start_run(
        st, "synthetic", "synthetic.history", "fundamentals", mode="backfill"
    )
    system.finish_run(st, run, "success", new_rows=3000, batches=1)


def summaries(st):
    """Per-database {table: (rows, checksum)} of the live databases, read through the storage layer."""
    out = {}
    for name, db in st.databases.items():
        if not db.path.exists():
            continue
        if db.engine == "duckdb":
            with st.read(name) as con:
                tables = [
                    r[0]
                    for r in con.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' AND "
                        "table_type = 'BASE TABLE' AND table_catalog = current_database()"
                    ).fetchall()
                ]
                out[name] = {
                    t: con.execute(
                        f"SELECT count(*), coalesce(sum(hash(x))::HUGEINT, 0)::VARCHAR "
                        f'FROM "{t}" x'
                    ).fetchall()[0]
                    for t in tables
                }
    return out


def test_backup_while_writing_verify_and_restore_into_a_separate_directory(tmp_path):
    root = tmp_path / "app"
    st = storage.for_root(
        root, overrides={"lock_timeout": 60.0, "checkpoint_bytes": 2**20}
    )
    populate(st)
    stress.ensure_schema(st)
    st.release()
    env = dict(
        os.environ,
        PYTHONPATH=str(HERE.parent),
        STRESS_OVERRIDES=json.dumps({"checkpoint_bytes": 2**20}),
    )
    writer = subprocess.Popen(
        [
            sys.executable,
            str(HERE / "storage_stress_worker.py"),
            str(root),
            "writer",
            "1",
            "20",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    # Back up while the writer holds a lease with WAL content.
    while not stress.committed(str(root)):
        assert writer.poll() is None, writer.communicate()[1]
        time.sleep(0.05)
    before = stress.committed(str(root))
    dest = tmp_path / "backups"
    path = backup.create(st, dest)
    after_backup = stress.committed(str(root))
    writer.send_signal(signal.SIGKILL)  # leave a WAL behind in the live database
    writer.wait()

    report = backup.verify(path)
    assert report["ok"], report["problems"]
    manifest = json.loads((path / "MANIFEST.json").read_text())
    assert set(manifest["databases"]) == set(st.databases)
    for name in ("options", "polymarket", "fundamentals", "system"):
        assert not manifest["databases"][name].get("absent")
    assert not (st.database("options").path.parent / ".snapshots").exists()
    assert not list(path.glob("*.wal"))  # WAL folded into each backup file
    assert (
        "config/storage.json" in manifest["files"]
        and "settings.json" in manifest["files"]
    )
    assert [p.name for p in dest.iterdir()] == [path.name]  # no partial directory left

    # The options backup is one committed state: complete batches with exact values, every batch committed before
    # the backup started included, nothing committed after it finished.
    restored = tmp_path / "restored"
    rep = backup.restore(st, path, restored)
    assert rep["ok"], rep["problems"]
    rst = storage.for_root(
        tmp_path / "other-root",
        overrides={
            "storage_dir": restored,
            "managed_dirs": (restored,),
            "databases": _databases_in(restored),
        },
    )
    with rst.read("options") as con:
        problems, (batches, rows, _) = stress.verify(
            con, "", before, __import__("random").Random(1), 5
        )
        seen = {r[0] for r in con.execute("SELECT batch FROM batches").fetchall()}
    assert problems == [] and batches > 0
    assert before <= seen <= after_backup | {max(after_backup) + 1}

    # Restored contents equal the backup manifest and the representative data round-trips exactly.
    with rst.read("options") as con:
        assert con.execute(
            "SELECT count(*), sum(implied_volatility), sum(model_delta) FROM option_observations"
        ).fetchall() == [
            (
                1000,
                pytest.approx(1000 * 0.3 + 200 * (1 + 2 + 3 + 4 + 5) / 1000),
                pytest.approx(5 * sum(0.5 - (50 + i * 0.5) / 1000 for i in range(200))),
            )
        ]
        assert ingest.get_checkpoint(con, "options.capture").cursor == {"last_run": 5}
    with rst.read("polymarket") as con:
        assert con.execute("SELECT count(*) FROM pm_price_history").fetchall() == [
            (5000,)
        ]
        assert con.execute(
            "SELECT count(*) FROM pm_price_history_revisions"
        ).fetchall() == [(100,)]
    pd.testing.assert_frame_equal(
        datasets.read(rst, "clean.eia.synthetic_series"),
        datasets.read(st, "clean.eia.synthetic_series"),
    )
    for gen in range(3):
        assert (
            len(datasets.read(rst, "clean.nga.warnings", edition=f"gen{gen}"))
            == 500 + gen
        )
    with rst.read("system") as con:
        assert [
            tuple(r) for r in con.execute("SELECT status FROM sync_runs").fetchall()
        ] == [("success",)]

    # Everything except the stress tables (written meanwhile) equals the live original exactly.
    live, back = summaries(st), summaries(rst)
    for name in back:
        for table, value in back[name].items():
            if name == "options" and table in ("obs", "batches", "_schema_migrations"):
                continue
            assert live[name][table] == value, (name, table)


def test_verify_detects_damage_and_restore_refuses_unsafe_targets(tmp_path):
    st = storage.for_root(tmp_path / "app")
    populate(st)
    path = backup.create(st, tmp_path / "b")
    assert backup.verify(path)["ok"]
    with pytest.raises(RuntimeError, match="not empty"):
        busy = tmp_path / "busy"
        busy.mkdir()
        (busy / "x").write_text("x")
        backup.restore(st, path, busy)
    with pytest.raises(RuntimeError, match="live database directory"):
        backup.restore(st, path, st.settings.storage_dir)
    target = path / "polymarket.duckdb"
    data = bytearray(target.read_bytes())
    data[len(data) // 2] ^= 0xFF
    target.write_bytes(bytes(data))
    report = backup.verify(path)
    assert not report["ok"] and any("polymarket" in p for p in report["problems"])
    with pytest.raises(RuntimeError, match="failed verification"):
        backup.restore(st, path, tmp_path / "never")
    assert not (tmp_path / "never").exists()


def test_a_new_duckdb_release_does_not_invalidate_intact_backups(tmp_path):
    st = storage.for_root(tmp_path / "app")
    populate(st)
    path = backup.create(st, tmp_path / "b")
    file = path / backup.MANIFEST
    manifest = json.loads(file.read_text())
    entry = next(
        e
        for e in manifest["databases"].values()
        if e["engine"] == "duckdb" and e.get("tables")
    )
    table = next(iter(entry["tables"].values()))
    table["checksum"] = "1"
    file.write_text(json.dumps(manifest))
    assert not backup.verify(path)["ok"]
    # Another release may compute other hashes. Rows and the file SHA-256 still have to match.
    manifest["versions"]["duckdb"] = "1.0.0"
    file.write_text(json.dumps(manifest))
    assert backup.verify(path)["ok"]
    table["rows"] += 1
    file.write_text(json.dumps(manifest))
    assert not backup.verify(path)["ok"]


def test_backup_cli_round_trip(tmp_path):
    root = tmp_path / "app"
    st = storage.for_root(root)
    populate(st)
    st.release()
    env = {k: v for k, v in os.environ.items() if not k.startswith("SR_STORAGE_")}
    env.update(
        PYTHONPATH=str(HERE.parent), SR_STORAGE_ROOT=str(root)
    )  # root's own default directories
    run = lambda *a: subprocess.run(
        [sys.executable, "-m", "backend.storage", *a],
        capture_output=True,
        text=True,
        env=env,
        cwd=HERE.parent,
    )
    destination = tmp_path / "b"
    env["SR_STORAGE_BACKUP_DIR"] = str(destination)
    missing = run("backup")
    assert missing.returncode == 3 and not destination.exists()
    destination.mkdir()
    out = run("backup")
    assert out.returncode == 0, out.stderr
    made = json.loads(out.stdout)["backup"]
    assert Path(made).parent == destination
    assert run("verify", "--dir", made).returncode == 0
    res = run("restore", "--dir", made, "--target", str(tmp_path / "r"))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["use"] == f"SR_STORAGE_DIR={tmp_path / 'r'}"
    assert (tmp_path / "r" / ".oil-storage").exists()


def _databases_in(directory):
    from backend.storage.config import DatabaseSpec, load_layout

    layout = load_layout()
    return {
        name: DatabaseSpec(
            name,
            spec.get("engine", "duckdb"),
            directory / spec.get("file", f"{name}.duckdb"),
        )
        for name, spec in layout["databases"].items()
        if not name.startswith("_")
    }


def test_backup_checksums_cover_named_schemas(tmp_path):
    import duckdb

    path = tmp_path / "named.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE observations AS SELECT 1 AS value")
        con.execute("CREATE SCHEMA history")
        con.execute("CREATE TABLE history.observations AS SELECT 2 AS value")

    current = backup.duckdb_summary(path)["tables"]
    assert set(current) == {'"main"."observations"', '"history"."observations"'}
    assert (
        current['"main"."observations"']["checksum"]
        != current['"history"."observations"']["checksum"]
    )
    assert backup.duckdb_summary(path, main_only=True)["tables"] == {
        "observations": current['"main"."observations"'],
    }


def test_backup_report_is_the_only_stdout(tmp_path):
    """The nightly script parses stdout as JSON: DuckDB progress output must never reach it."""
    import duckdb
    from backend.storage import backup

    con = backup._quiet(duckdb.connect(str(tmp_path / "x.duckdb")))
    try:
        assert (
            con.execute("SELECT current_setting('enable_progress_bar')").fetchone()[0]
            is False
        )
    finally:
        con.close()


def test_interrupted_restore_leaves_the_target_available_for_retry(
    tmp_path, monkeypatch
):
    st = storage.for_root(tmp_path / "app")
    st.database("research").migrate()
    st.release()
    saved = backup.create(st, tmp_path / "backups", databases=["research"])
    target = tmp_path / "restored"
    target.mkdir()
    copy = backup._copy

    def interrupt(src, dst):
        copy(src, dst)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(backup, "_copy", interrupt)
        with pytest.raises(KeyboardInterrupt):
            backup.restore(st, saved, target)
    assert list(target.iterdir()) == []
    assert backup.restore(st, saved, target)["ok"]
    assert backup.verify_restored(target)["ok"]


def test_restore_accepts_format_one_backups(tmp_path):
    st = storage.for_root(tmp_path / "app")
    run = system.start_run(st, "test", "test.source", "fundamentals")
    system.finish_run(st, run, "success")
    st.database("fundamentals").migrate()
    st.release()
    saved = backup.create(
        st, tmp_path / "backups", databases=["fundamentals", "system"]
    )
    path = saved / backup.MANIFEST
    manifest = json.loads(path.read_text())
    manifest["format"] = 1
    entry = manifest["databases"]["fundamentals"]
    entry.update(backup.duckdb_summary(saved / entry["file"], main_only=True))
    path.write_text(json.dumps(manifest))
    assert backup.verify(saved)["ok"]

    target = tmp_path / "restored"
    assert backup.restore(st, saved, target)["ok"]
    assert backup.verify_restored(target)["ok"]
    assert backup.sqlite_summary(target / "system.sqlite") == backup.sqlite_summary(
        st.database("system").path
    )

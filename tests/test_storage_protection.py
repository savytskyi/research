"""Production storage protection (2026-12-08: a "read-only" benchmark from a worktree migrated production
fundamentals.duckdb): reads never migrate, production migrations are explicit, another checkout's code never resolves
to production databases (read-only on explicit request), and test mode refuses production storage."""

from pathlib import Path

import pytest

import backend.storage as storage
from backend.storage import config as storage_config
from backend.storage import migrations


def schema(directory, steps):
    """A schema directory with the core step and research/comp steps ``steps`` ({version: sql})."""
    (directory / "_core").mkdir(parents=True, exist_ok=True)
    (directory / "_core" / "0001_core.sql").write_text(
        "CREATE TABLE IF NOT EXISTS core_marker (x INTEGER);"
    )
    (directory / "research" / "comp").mkdir(parents=True, exist_ok=True)
    for version, sql in steps.items():
        (directory / "research" / "comp" / f"{version:04d}_step.sql").write_text(sql)
    return directory


LAYOUT = {
    "databases": {"research": {"engine": "duckdb", "file": "research.duckdb"}},
    "routes": {"research": "research"},
}


def applied(st):
    with st.read("research") as con:
        return sorted((r[0], r[1]) for r in migrations.applied(con))


@pytest.fixture
def pending(tmp_path):
    """A research.duckdb migrated to comp/0001, opened by code that knows comp/0001 and comp/0002."""
    root = tmp_path / "root"
    old = schema(tmp_path / "old", {1: "CREATE TABLE comp_a (x INTEGER);"})
    st = storage.for_root(root, layout=LAYOUT, schema_dir=old)
    with st.write("research") as con:
        con.execute("INSERT INTO comp_a VALUES (1)")
    st.release()
    new = schema(
        tmp_path / "new",
        {1: "CREATE TABLE comp_a (x INTEGER);", 2: "CREATE TABLE comp_b (y INTEGER);"},
    )
    return root, new


def test_a_read_never_applies_pending_migrations(pending):
    root, new = pending
    st = storage.for_root(root, layout=LAYOUT, schema_dir=new)
    with st.read("research") as con:
        assert con.execute("SELECT x FROM comp_a").fetchall() == [
            (1,)
        ]  # the existing schema stays readable
    assert ("comp", 2) not in applied(st)
    with st.read("research") as con:
        assert not con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'comp_b'"
        ).fetchall()


def test_production_writes_refuse_pending_migrations_until_explicitly_migrated(pending):
    root, new = pending
    st = storage.for_root(
        root, layout=LAYOUT, overrides={"production": True}, schema_dir=new
    )
    with pytest.raises(
        storage.SchemaPending, match="python -m backend.storage migrate"
    ):
        with st.write("research") as con:
            con.execute("INSERT INTO comp_a VALUES (2)")
    assert ("comp", 2) not in applied(st)
    st.database("research").migrate()  # the explicit, authorized operation
    assert ("comp", 2) in applied(st)
    with st.write("research") as con:
        con.execute("INSERT INTO comp_b VALUES (1)")


def test_development_roots_still_migrate_their_own_databases_on_write(pending):
    root, new = pending
    st = storage.for_root(root, layout=LAYOUT, schema_dir=new)
    with st.write("research") as con:
        con.execute("INSERT INTO comp_a VALUES (2)")
    assert ("comp", 2) in applied(st)


def test_production_databases_are_never_created_by_a_read(tmp_path):
    st = storage.for_root(
        tmp_path / "root",
        layout=LAYOUT,
        overrides={"production": True},
        schema_dir=schema(tmp_path / "s", {1: "CREATE TABLE comp_a (x INTEGER);"}),
    )
    with pytest.raises(storage.StorageUnavailable, match="never created implicitly"):
        with st.read("research"):
            pass
    assert not (tmp_path / "root" / "data" / "db" / "research.duckdb").exists()


def host_layout(prod, disk):
    return dict(
        storage_config.load_layout(None),
        production={"root": str(prod), "storage_dir": str(disk)},
    )


def test_another_checkout_never_resolves_to_production_storage(tmp_path, monkeypatch):
    prod, disk = tmp_path / "prod", tmp_path / "disk"
    prod.mkdir()
    disk.mkdir()
    layout = host_layout(prod, disk)
    monkeypatch.delenv("SR_STORAGE_PRODUCTION_READONLY", raising=False)
    # backend.storage.for_root(<production checkout>) from this (worktree) code: refused, never <prod>/data/db.
    with pytest.raises(storage_config.ProductionStorageRefused):
        storage_config.for_root(prod, layout=layout)
    monkeypatch.setenv(
        "SR_STORAGE_ROOT", str(prod)
    )  # ... also when the environment names production
    with pytest.raises(storage_config.ProductionStorageRefused):
        storage_config.for_root(prod, layout=layout)
    monkeypatch.delenv("SR_STORAGE_ROOT")
    # Any root whose databases resolve into the production storage directory is refused too.
    with pytest.raises(storage_config.ProductionStorageRefused):
        storage_config.for_root(
            tmp_path / "other",
            layout=layout,
            overrides={
                "databases": {
                    "research": storage_config.DatabaseSpec(
                        "research", "duckdb", disk / "research.duckdb"
                    )
                }
            },
        )
    assert not (prod / "data").exists()


def test_inherited_production_environment_does_not_reach_a_worktree(
    tmp_path, monkeypatch
):
    prod, disk = tmp_path / "prod", tmp_path / "disk"
    layout = host_layout(prod, disk)
    monkeypatch.setenv(
        "SR_STORAGE_DIR", str(disk)
    )  # e.g. inherited from a production launchd environment
    monkeypatch.delenv("SR_STORAGE_ROOT", raising=False)
    s = storage_config.for_root(storage_config.CHECKOUT, layout=layout)
    assert (
        not s.production
        and s.storage_dir == storage_config.CHECKOUT.resolve() / "data" / "db"
    )


def test_explicit_read_only_access_refuses_writes_and_migrations(tmp_path, monkeypatch):
    prod, disk = tmp_path / "prod", tmp_path / "disk"
    prod.mkdir()
    disk.mkdir()
    (disk / storage_config.MARKER).write_text("")
    layout = host_layout(prod, disk)
    monkeypatch.setenv("SR_STORAGE_PRODUCTION_READONLY", "1")
    monkeypatch.delenv("SR_STORAGE_DIR", raising=False)
    s = storage_config.for_root(prod, layout=layout)
    assert s.readonly and s.storage_dir == disk
    st = storage.for_root(prod, layout=layout)
    with pytest.raises(storage.ReadOnlyStorage):
        with st.write("research"):
            pass
    with pytest.raises(storage.ReadOnlyStorage):
        st.database("research").migrate()
    assert not list(disk.glob("*.duckdb"))


def test_test_mode_refuses_the_production_checkout(production_layout):
    from backend.common import testguard

    production, _ = production_layout
    with pytest.raises(testguard.TestModeViolation):
        storage.for_root(production)


def test_production_migrate_takes_a_verified_backup_of_the_pending_databases_first(
    pending, tmp_path
):
    from backend.storage import backup

    root, new = pending
    st = storage.for_root(
        root, layout=LAYOUT, overrides={"production": True}, schema_dir=new
    )
    assert st.database("research").pending_steps() == [("comp", 2)]
    missing = tmp_path / "no-such-dir"
    with pytest.raises(RuntimeError, match="nothing was migrated"):
        backup.protected_migrate(st, ["research"], missing)
    assert ("comp", 2) not in applied(st)
    dest = tmp_path / "backups"
    dest.mkdir()
    result = backup.protected_migrate(st, ["research"], dest, log=lambda m: None)
    assert result["migrated"] == {"research": ["comp/2"]} and ("comp", 2) in applied(st)
    saved = Path(result["backup"])
    assert saved.name.startswith("pre-migration-") and backup.verify(saved)["ok"]
    restored = tmp_path / "restored"
    backup.restore(st, saved, restored)  # the pre-migration state restores and verifies
    import duckdb

    con = duckdb.connect(str(restored / "research.duckdb"), read_only=True)
    try:
        assert con.execute("SELECT x FROM comp_a").fetchall() == [(1,)]
        assert not con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'comp_b'"
        ).fetchall()
    finally:
        con.close()
    assert backup.protected_migrate(st, ["research"], dest) == dict(
        migrated={}, backup=None
    )  # nothing pending


def test_production_migrate_migrates_nothing_when_the_backup_fails_verification(
    pending, tmp_path, monkeypatch
):
    from backend.storage import backup

    root, new = pending
    st = storage.for_root(
        root, layout=LAYOUT, overrides={"production": True}, schema_dir=new
    )
    dest = tmp_path / "backups"
    dest.mkdir()
    monkeypatch.setattr(
        backup,
        "verify",
        lambda path: dict(ok=False, problems=["research.duckdb: checksum differs"]),
    )
    with pytest.raises(RuntimeError, match="failed verification; nothing was migrated"):
        backup.protected_migrate(st, ["research"], dest, log=lambda m: None)
    assert ("comp", 2) not in applied(st)


@pytest.mark.parametrize("skip_backup", [False, True])
def test_migration_preflight_rejects_an_incompatible_database_before_any_upgrade(
    tmp_path, pending, skip_backup
):
    from backend.storage import backup

    root, new = pending
    layout = storage_config.load_layout(storage_config.DEFAULT_LAYOUT)
    established = new / "system" / "core"
    established.mkdir(parents=True)
    step = established / "0001_step.sql"
    step.write_text("CREATE TABLE state (x INTEGER);")
    first = storage.for_root(root, layout=layout, schema_dir=new)
    first.database("system").migrate()
    first.release()
    step.write_text("CREATE TABLE state (x TEXT);")

    st = storage.for_root(
        root, layout=layout, schema_dir=new, overrides={"production": True}
    )
    backups = tmp_path / "backups"
    backups.mkdir()
    with pytest.raises(
        storage.SchemaError, match="system:.*changed after it was applied"
    ):
        backup.protected_migrate(
            st, ["research", "system"], backups, skip_backup=skip_backup
        )
    assert st.database("research").pending_steps() == [("comp", 2)]
    assert list(backups.iterdir()) == []


def test_concurrent_sqlite_migrators_do_not_apply_the_same_step_twice(
    tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    root = tmp_path / "app"
    first = storage.for_root(root, overrides={}).database("system")
    second = storage.for_root(root, overrides={}).database("system")
    first_scanned = Event()
    second_started = Event()
    second_scanned = Event()
    applied_steps = migrations.applied

    def track_scan(con):
        done = applied_steps(con)
        if not first_scanned.is_set():
            first_scanned.set()
            assert second_started.wait(10)
            second_scanned.wait(0.5)
        else:
            second_scanned.set()
        return done

    def migrate_again():
        second_started.set()
        second.migrate()

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as workers:
        patch.setattr(migrations, "applied", track_scan)
        initial = workers.submit(first.migrate)
        assert first_scanned.wait(10)
        retry = workers.submit(migrate_again)
        initial.result(timeout=10)
        retry.result(timeout=10)
    assert first.pending_steps() == []
    assert sorted(first.schema_versions()) == sorted(
        (step.component, step.version) for step in first.steps()
    )


@pytest.mark.integration
@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_implicit_storage_cannot_follow_shared_data_symlink(tmp_path, engine):
    root, shared_data = tmp_path / "checkout", tmp_path / "shared"
    root.mkdir()
    shared_data.mkdir()
    (root / "data").symlink_to(shared_data, target_is_directory=True)
    layout = {
        "databases": {"research": {"engine": engine}},
        "routes": {"research": "research"},
    }
    st = storage.for_root(root, layout=layout)
    with pytest.raises(storage.StorageUnavailable, match="resolves outside"):
        with st.write("research"):
            pass
    with pytest.raises(storage.StorageUnavailable, match="resolves outside"):
        st.database("research").migrate()
    assert not (shared_data / "db").exists()


def test_host_layout_survives_an_inherited_storage_root(tmp_path, monkeypatch):
    prod, disk = tmp_path / "prod", tmp_path / "disk"
    monkeypatch.setattr(storage_config, "CHECKOUT", prod)
    monkeypatch.setenv("SR_STORAGE_ROOT", str(tmp_path / "other"))
    monkeypatch.setenv("SR_STORAGE_DIR", str(tmp_path / "other-db"))
    settings = storage_config.for_root(prod, layout=host_layout(prod, disk))
    assert settings.production
    assert settings.storage_dir == disk
    assert disk in settings.managed_dirs


def test_shared_data_volume_cannot_be_used_as_an_implicit_application_root(
    tmp_path, monkeypatch
):
    prod, volume = tmp_path / "prod", tmp_path / "volume"
    prod.mkdir()
    (volume / "data").mkdir(parents=True)
    (prod / "data").symlink_to(volume / "data", target_is_directory=True)
    monkeypatch.setattr(storage_config, "CHECKOUT", prod)
    layout = host_layout(prod, volume / "db")
    with pytest.raises(storage_config.ProductionStorageRefused, match="shared data"):
        storage_config.for_root(volume, layout=layout)
    assert not (volume / "data" / "db").exists()

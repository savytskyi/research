"""Backup, restore and adoption between isolated installations (docs/disaster-recovery.md)."""

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import duckdb
import pytest

import backend.storage as storage
from backend.common import app_settings, data_providers, sealed
from backend.common.paths import CHECKOUT
from backend.markets.market_depth.depth_import import MIRROR
from backend.portability import (
    PortabilityError,
    adopt,
    bundle,
    credentials,
    full,
    inventory,
    jobs,
    plugin_runtime,
    plugins,
    restore,
    snapshot,
)

PASSPHRASE = "a long recovery passphrase"
PLUGIN = "org.example.paper"
MANIFEST = {
    "id": PLUGIN,
    "name": "Paper",
    "description": "Test",
    "version": "1.2.0",
    "apiVersion": 1,
    "backend": {"runtime": "python3", "entry": "main.py"},
    "frontend": "ui.mjs",
    "pages": [],
    "panels": [],
    "capabilities": [],
    "settings": [
        {"id": "token", "label": "Token", "secret": True},
        {"id": "mode", "label": "Mode"},
    ],
    "jobs": [],
    "dataVersion": 2,
    "readsDataVersions": [1, 2],
    "persistence": {"exclude": ["cache/*"]},
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in [
        n
        for n in os.environ
        if n in app_settings.registry() or n.startswith(app_settings.INHERITED)
    ]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(plugins, "runtime_packages", lambda root: None)
    monkeypatch.setattr(bundle, "host_layout", lambda checkout: {})
    monkeypatch.setattr(restore, "host_layout", lambda checkout: {})
    yield
    storage.release_all()


def installation(path):
    """An empty installation; its plugin folder is beside it, as on a real machine."""
    (path / "state").mkdir(parents=True)
    (path / "config").mkdir()
    (path / ".env").write_text(f"SR_PLUGIN_ROOT={path}-plugins\n")
    return storage.for_root(path)


def populated(path):
    st = installation(path)
    st.migrate_all()
    st.release()
    con = sqlite3.connect(st.databases["system"].path)
    con.execute("CREATE TABLE evidence(id INTEGER, note TEXT)")
    con.executemany(
        "INSERT INTO evidence VALUES (?, ?)", [(i, f"note {i}") for i in range(500)]
    )
    con.commit()
    con.close()
    with (path / ".env").open("a") as env:
        env.write(
            "EIA_API_KEY=environment-secret\nCOMTRADE_REPORTERS=276\nDATA_SOURCE_EIA_ENABLED=false\n"
        )
    app_settings.save("BLS_API_KEY", "dashboard-secret", path)
    app_settings.clear("FMP_API_KEY", path)
    app_settings.save("SR_CATALYST_BASE_URL", "", path)
    sealed.set_passphrase(path, PASSPHRASE)
    data_providers.set_override("bls", False, path)
    (path / "state/historical_volatility_config.json").write_text(
        '{"instruments": ["ES", "CL"], "universe": "mine"}'
    )
    (path / "state/eia_cursor.json").write_text('{"next": "2026-12-01"}')
    (path / "state/chrome_profile").mkdir()
    (path / "state/chrome_profile/Cookies").write_text("session")
    (path / "data/raw/eia").mkdir(parents=True)
    (path / "data/raw/eia/2026.json").write_text('{"v": 1}')
    (path / "reports").mkdir()
    (path / "reports/weekly.md").write_text("# Weekly")
    checkpoint = sqlite3.connect(path / "state/collector.sqlite3")
    checkpoint.execute("PRAGMA journal_mode=WAL")
    checkpoint.execute("CREATE TABLE cursor(v)")
    checkpoint.execute("INSERT INTO cursor VALUES (42)")
    checkpoint.commit()
    add_plugin(path)
    return st, checkpoint


def add_plugin(path):
    directory = Path(f"{path}-plugins")
    release = directory / "releases" / PLUGIN / ("a" * 40)
    data = directory / "data" / PLUGIN / "g1"
    release.mkdir(parents=True)
    (data / "cache").mkdir(parents=True)
    (release / "research-plugin.json").write_text(json.dumps(MANIFEST))
    (release / "main.py").write_text("print('plugin')")
    (release / "ui.mjs").write_text("export {}")
    (data / "cache/big").write_text("rebuildable")
    paper = duckdb.connect(str(data / "paper.duckdb"))
    paper.execute("CREATE TABLE positions(symbol VARCHAR, quantity DOUBLE)")
    paper.execute("INSERT INTO positions VALUES ('BTC', 1.5), ('ETH', -2)")
    paper.close()
    (directory / "registry.json").write_text(
        json.dumps(
            {
                PLUGIN: {
                    "release": {
                        "source": "git@example.org:private.git",
                        "ref": "v1.2.0",
                        "revision": "a" * 40,
                        "manifest": MANIFEST,
                    },
                    "enabled": True,
                    "dataVersion": 2,
                    "dataRevision": "a" * 40,
                    "generation": "g1",
                    "settings": {"token": "plugin-secret", "mode": "paper"},
                    "jobs": {},
                }
            }
        )
    )


@pytest.fixture
def source(tmp_path):
    st, connection = populated(tmp_path / "old")
    yield st
    connection.close()


@pytest.fixture
def dest(tmp_path):
    path = tmp_path / "backup-disk"
    path.mkdir()
    return path


SECRETS = (b"environment-secret", b"dashboard-secret", b"plugin-secret")


def test_configuration_backup_restores_settings_on_a_new_installation(
    source, dest, tmp_path
):
    path = bundle.create(source, dest, credentials=True)
    _, members = bundle.read(path)
    assert not any(secret in data for secret in SECRETS for data in members.values())
    new = installation(tmp_path / "new")
    preview = restore.plan(new, path)
    assert not preview["problems"] and any("passphrase" in n for n in preview["notes"])
    assert not data_providers.held(new.root)
    restore.run(new, path, passphrase=PASSPHRASE)
    root = Path(new.root)
    env = app_settings.environment(root)
    assert env["EIA_API_KEY"] == "environment-secret"
    assert env["BLS_API_KEY"] == "dashboard-secret"
    assert env["FMP_API_KEY"] == "" and env["SR_CATALYST_BASE_URL"] == ""
    assert env["COMTRADE_REPORTERS"] == "276"
    assert (
        root / "state/historical_volatility_config.json"
    ).read_text() == '{"instruments": ["ES", "CL"], "universe": "mine"}'
    assert data_providers.held(root)
    restore.release(storage.for_root(root))
    assert not data_providers.enabled("eia", root)  # inherited from the old environment
    assert not data_providers.enabled("bls", root)


def test_ordinary_export_has_no_credentials_and_says_so(source, dest, tmp_path):
    path = bundle.create(source, dest)
    manifest, members = bundle.read(path)
    assert manifest["credentials"] == "excluded" and "credentials.json" not in members
    assert not any(secret in data for secret in SECRETS for data in members.values())
    assert {"EIA_API_KEY", "BLS_API_KEY"} <= set(manifest["credential_names"])


def test_credentials_need_the_right_passphrase(source, dest, tmp_path):
    path = bundle.create(source, dest, credentials=True)
    new = installation(tmp_path / "new")
    with pytest.raises(sealed.SealError, match="incorrect"):
        restore.run(new, path, passphrase="not the passphrase")
    assert not (Path(new.root) / app_settings.SETTINGS).exists()


def test_full_backup_restores_without_the_original_machine(source, dest, tmp_path):
    before = {n: storage_summary(source, n) for n in ("system", "research")}
    path = full.create(source, dest)
    report = full.verify(path)
    assert report["ok"], report["problems"]
    source.release()
    shutil.rmtree(tmp_path / "old")
    shutil.rmtree(tmp_path / "old-plugins")

    new = installation(tmp_path / "new")
    root = Path(new.root)
    result = restore.run(new, path, passphrase=PASSPHRASE)
    assert result["validation"]["ok"], result["validation"]
    restored = storage.for_root(root)
    assert {n: storage_summary(restored, n) for n in before} == before
    assert (
        json.loads((root / "state/eia_cursor.json").read_text())["next"] == "2026-12-01"
    )
    assert sqlite3.connect(root / "state/collector.sqlite3").execute(
        "SELECT v FROM cursor"
    ).fetchone() == (42,)
    assert (root / "data/raw/eia/2026.json").read_text() == '{"v": 1}'
    assert (root / "reports/weekly.md").read_text() == "# Weekly"
    assert not (root / "state/chrome_profile").exists()

    pending = json.loads((tmp_path / "new-plugins" / plugins.PENDING).read_text())[
        PLUGIN
    ]
    assert pending["enabled"] is False and pending["settings"]["mode"] == "paper"
    assert (
        plugins.open_setting(root, PLUGIN, "token", pending["settings"]["token"])
        == "plugin-secret"
    )
    data = tmp_path / "new-plugins/data" / PLUGIN / pending["generation"]
    con = duckdb.connect(str(data / "paper.duckdb"), read_only=True)
    assert con.execute("SELECT * FROM positions ORDER BY 1").fetchall() == [
        ("BTC", 1.5),
        ("ETH", -2.0),
    ]
    con.close()
    assert not (data / "cache").exists()
    assert (
        tmp_path / "new-plugins/releases" / PLUGIN / ("a" * 40) / "main.py"
    ).exists()
    assert result["validation"]["plugins_to_enable"] == [PLUGIN]
    # The same passphrase protects the next backup made here.
    assert sealed.unwrap_key(sealed.envelope(root), PASSPHRASE) == sealed.load_key(root)


def storage_summary(st, name):
    from backend.storage import backup

    st.release()
    db = st.databases[name]
    return (backup.sqlite_summary if db.engine == "sqlite" else backup.duckdb_summary)(
        db.path
    )


def test_second_backup_copies_only_changes_and_pruning_keeps_shared_files(source, dest):
    first = full.create(source, dest)
    (Path(source.root) / "data/raw/eia/2027.json").write_text('{"v": 2}')
    second = full.create(source, dest)
    assert full.manifest(second)["copied_bytes"] < full.manifest(first)["copied_bytes"]
    full.prune(source, dest, 1)
    assert not first.exists() and full.verify(second)["ok"]


@pytest.mark.parametrize(
    "damage", ["object", "missing", "index", "configuration", "database", "truncated"]
)
def test_damaged_backups_are_detected_and_not_restored(source, dest, tmp_path, damage):
    path = full.create(source, dest)
    row = next(r for r in full.rows(path) if r["path"] == "raw/eia/2026.json")
    target = {
        "object": full.object_path(dest, row["object"]),
        "missing": full.object_path(dest, row["object"]),
        "index": path / "research/files.jsonl",
        "configuration": path / "research/configuration.zip",
        "database": path / "system.sqlite",
        "truncated": path / "system.sqlite",
    }[damage]
    if damage == "missing":
        target.unlink()
    elif damage == "truncated":
        target.write_bytes(target.read_bytes()[:-4096])
    else:
        data = bytearray(target.read_bytes())
        data[len(data) // 2] ^= 0xFF
        target.write_bytes(data)
    try:
        assert not full.verify(path)["ok"]
    except PortabilityError:
        pass
    new = installation(tmp_path / "new")
    with pytest.raises((PortabilityError, RuntimeError)):
        restore.run(new, path)
    # Whatever was reached, collection stays off or nothing was started.
    if (Path(new.root) / restore.JOURNAL).exists():
        assert data_providers.held(new.root)
        with pytest.raises(PortabilityError, match="stays off"):
            restore.release(new)


def test_interrupted_backup_is_not_a_backup(source, dest, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk removed")

    with monkeypatch.context() as patch:
        patch.setattr(full, "_add_plugins", fail)
        with pytest.raises(OSError):
            full.create(source, dest)
    assert full.sets(dest) == []
    assert full.verify(full.create(source, dest))["ok"]
    assert not list(dest.glob(f"*{full.UNFINISHED}*"))


def test_interrupted_restore_continues(source, dest, tmp_path, monkeypatch):
    path = full.create(source, dest)
    new = installation(tmp_path / "new")
    original, calls = restore._put, []

    def fail(*args):
        calls.append(1)
        if len(calls) == 3:
            raise OSError("power loss")
        return original(*args)

    with monkeypatch.context() as patch:
        patch.setattr(restore, "_put", fail)
        with pytest.raises(OSError):
            restore.run(new, path, passphrase=PASSPHRASE)
    assert data_providers.held(new.root)
    with pytest.raises(PortabilityError, match="Run it again"):
        restore.release(new)
    storage.reset_cache()
    new = storage.for_root(new.root)
    result = restore.run(new, path, passphrase=PASSPHRASE)
    assert result["validation"]["ok"]


def test_existing_installation_is_never_overwritten_silently(source, dest, tmp_path):
    path = bundle.create(source, dest)
    new = installation(tmp_path / "new")
    root = Path(new.root)
    (root / "state/historical_volatility_config.json").write_text(
        '{"instruments": ["mine"]}'
    )
    with pytest.raises(PortabilityError, match="Confirm"):
        restore.run(new, path)
    assert not data_providers.held(root)
    result = restore.run(new, path, replace=True)
    kept = Path(result["replaced_files"]) / "state/historical_volatility_config.json"
    assert json.loads(kept.read_text()) == {"instruments": ["mine"]}


def test_restore_beside_existing_databases_needs_a_location_that_can_be_recorded(
    source, dest, tmp_path
):
    path = full.create(source, dest)
    new = installation(tmp_path / "new")
    new.migrate_all()
    preview = restore.plan(new, path)
    assert any(
        "SR_STORAGE_DIR" in p for p in preview["problems"]
    )  # this root is not the checkout


def test_unsafe_paths_in_a_backup_are_refused(source, dest, tmp_path):
    path = full.create(source, dest)
    index = path / "research/files.jsonl"
    row = json.loads(index.read_text().splitlines()[0])
    index.write_text(json.dumps({**row, "path": "../../escape"}) + "\n")
    manifest = json.loads((path / "research/MANIFEST.json").read_text())
    manifest["files"]["files.jsonl"] = snapshot.sha256(index)
    (path / "research/MANIFEST.json").write_text(json.dumps(manifest))
    with pytest.raises(PortabilityError, match="unsafe"):
        restore.plan(installation(tmp_path / "new"), path)


def test_incompatible_plugin_and_newer_database_are_reported(source, dest, tmp_path):
    directory = tmp_path / "old-plugins/registry.json"
    registry = json.loads(directory.read_text())
    registry[PLUGIN]["release"]["manifest"]["apiVersion"] = 9
    directory.write_text(json.dumps(registry))
    path = full.create(source, dest)
    manifest = json.loads((path / "MANIFEST.json").read_text())
    manifest["databases"]["research"]["migrations"].append("research/9999:abc")
    (path / "MANIFEST.json").write_text(json.dumps(manifest))
    preview = restore.plan(installation(tmp_path / "new"), path)
    assert "plugin API 9" in preview["plugins"][0]["problems"][0]
    assert any("newer than the code" in p for p in preview["problems"])


def test_unavailable_destination_and_storage_fail_without_creating_anything(
    source, tmp_path
):
    with pytest.raises(PortabilityError, match="not available"):
        full.create(source, tmp_path / "unplugged")
    assert not (tmp_path / "unplugged").exists()
    new = installation(tmp_path / "new")
    (tmp_path / "new/data").symlink_to(tmp_path / "unplugged/data")
    report = restore.validate(new)
    assert not report["ok"] and "not available" in report["problems"][0]
    assert not (tmp_path / "unplugged").exists()


def test_live_duckdb_copy_is_a_committed_state(tmp_path):
    path = tmp_path / "live.duckdb"
    ready = tmp_path / "ready"
    (tmp_path / "near").mkdir()
    code = (
        "import duckdb,sys,time,pathlib\n"
        f"c=duckdb.connect({str(path)!r}); c.execute(\"SET wal_autocheckpoint='64KB'\")\n"
        "c.execute('CREATE TABLE a(i INTEGER)'); c.execute('CREATE TABLE b(i INTEGER)')\n"
        f"pathlib.Path({str(ready)!r}).touch()\n"
        "for i in range(100000):\n"
        " c.execute('BEGIN'); c.execute('INSERT INTO a VALUES (?)',[i]); c.execute('INSERT INTO b VALUES (?)',[i]); c.execute('COMMIT'); time.sleep(0.002)\n"
    )
    writer = subprocess.Popen([sys.executable, "-c", code])
    try:
        while not ready.exists():
            assert writer.poll() is None
        last = 0
        for number in range(4):
            target = tmp_path / f"copy{number}.duckdb"
            snapshot.copy_duckdb(
                path, target, tmp_path / "near" if number % 2 else None
            )
            con = duckdb.connect(str(target), read_only=True)
            a, b, top = con.execute(
                "SELECT (SELECT count(*) FROM a), (SELECT count(*) FROM b), (SELECT max(i) FROM a)"
            ).fetchone()
            con.close()
            assert a == b and a == (top + 1 if top is not None else 0) and a >= last
            last = a
    finally:
        writer.kill()
        writer.wait()


def test_adoption_asks_when_several_candidates_exist(tmp_path):
    for name in ("a", "b"):
        (tmp_path / "disk" / name / "data/raw").mkdir(parents=True)
    preview = adopt.plan(installation(tmp_path / "new"), tmp_path / "disk")
    assert any("Choose one" in p for p in preview["problems"])
    with pytest.raises(PortabilityError, match="Connect the disk"):
        adopt.plan(installation(tmp_path / "other"), tmp_path / "unplugged")


def test_adoption_finds_archives_and_warns_about_old_database_copies(source, tmp_path):
    disk = tmp_path / "disk/research"
    storage.release_all()
    shutil.copytree(source.settings.storage_dir, disk / "db")
    (disk / "crypto-backfill").mkdir()
    new = installation(tmp_path / "new")
    preview = adopt.plan(new, tmp_path / "disk")
    assert preview["selected"]["archive"] == str(disk)
    assert preview["selected"]["databases"] == str(disk / "db")
    assert not any("old copies" in c for c in preview["conflicts"])
    file = disk / "db" / Path(source.databases["fundamentals"].path).name
    for part in file.parent.glob(f"{file.name}*"):
        os.utime(part, (1_765_400_000, 1_765_400_000))
    conflicts = " ".join(adopt.plan(new, tmp_path / "disk")["conflicts"])
    assert "fundamentals (2025-12-1" in conflicts


@pytest.mark.parametrize("folder", [MIRROR, "producer-mirror"])
def test_depth_mirror_is_recognized_under_any_producer_name(tmp_path, folder):
    (tmp_path / "disk/research" / folder).mkdir(parents=True)
    found = adopt.discover(tmp_path / "disk")
    assert found["archive"] == [str(tmp_path / "disk/research")]
    assert inventory.classify("archive", f"{folder}/x")["id"] == "depth-mirror"


def test_unknown_files_are_treated_as_irreplaceable():
    assert inventory.classify("state", "anything/new.json")["kind"] == "authoritative"
    assert inventory.classify("data", "brand_new/file")["kind"] == "authoritative"
    assert inventory.classify("state", "settings.key")["kind"] == "secret"
    assert inventory.classify("state", "saxo_oauth_sim.json")["kind"] == "secret"
    assert inventory.classify("state", "x.lock")["kind"] == "temporary"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a locked directory")
def test_unusable_and_linked_files_are_reported_and_do_not_stop_the_backup(
    source, dest, tmp_path
):
    data = Path(source.root) / "data"
    outside = tmp_path / "outside"
    outside.mkdir()
    (data / "clean").symlink_to(outside)
    (data / "raw/truncated.gpkg").write_bytes(b"SQLite format 3\0" + b"\1" * 5000)
    locked = data / "raw/locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        path = full.create(source, dest)
    finally:
        locked.chmod(0o755)
    problems = " ".join(full.verify(path)["problems"])
    assert all(name in problems for name in ("clean", "truncated.gpkg", "locked"))
    assert any(r["path"] == "raw/eia/2026.json" for r in full.rows(path))


def test_links_inside_a_folder_are_backed_up_as_copies(source, dest, tmp_path):
    state = Path(source.root) / "state/market_depth_replay"
    (state / "real/day").mkdir(parents=True)
    (state / "real/day/one.json").write_text("1")
    (state / "alias").symlink_to("real")
    (state / "one.json").symlink_to("real/day/one.json")
    (state / "real/loop").symlink_to("..")
    path = full.create(source, dest)
    problems = full.verify(path)["problems"]
    assert problems and all("loop is a link" in p for p in problems)
    (state / "real/loop").unlink()
    path = full.create(source, dest)
    assert full.verify(path)["ok"]
    new = installation(tmp_path / "new")
    restore.run(new, path, passphrase=PASSPHRASE)
    restored = Path(new.root) / "state/market_depth_replay"
    for name in ("real/day/one.json", "alias/day/one.json", "one.json"):
        assert (restored / name).read_text() == "1"


def test_retention_keeps_good_backups_and_limits_bad_ones(source, dest):
    root = Path(source.root)
    app_settings.save("SR_BACKUP_FULL_KEEP", "1", root)
    good = Path(
        jobs.recorded(source, "full", {"dir": str(dest), "prune": True})["path"]
    )
    broken = root / "data/raw/truncated.sqlite"
    broken.write_bytes(b"SQLite format 3\0" + b"\1" * 5000)
    for _ in range(3):
        with pytest.raises(PortabilityError):
            jobs.recorded(source, "full", {"dir": str(dest), "prune": True})
    assert good in full.sets(dest) and len(full.sets(dest)) == 2
    broken.unlink()
    jobs.recorded(source, "full", {"dir": str(dest), "prune": True})
    assert len(full.sets(dest)) == 1 and not good.exists()


def test_a_missing_disk_never_costs_the_last_complete_backup(source, dest, tmp_path):
    root = Path(source.root)
    app_settings.save("SR_BACKUP_FULL_KEEP", "1", root)
    options = {"dir": str(dest), "prune": True}
    good = Path(jobs.recorded(source, "full", options)["path"])
    (root / "reports").rename(tmp_path / "unplugged")
    # The second run must not accept the first incomplete one as its reference.
    for _ in range(2):
        with pytest.raises(PortabilityError, match="reports: .*not available"):
            jobs.recorded(source, "full", options)
    assert full.verify(good)["ok"]

    (tmp_path / "unplugged").rename(root / "reports")
    database = source.databases["system"].path
    source.release()
    database.rename(tmp_path / "system.sqlite")
    with pytest.raises(PortabilityError, match="system: the database file is missing"):
        jobs.recorded(source, "full", options)
    assert full.verify(good)["ok"]


def test_older_database_backups_count_towards_retention(source, dest):
    from backend.storage import backup as databases

    old = [databases.create(source, dest) for _ in range(2)]
    new = full.create(source, dest)
    full.prune(source, dest, 2)
    assert full.sets(dest) == [new, old[1]]


def test_damaged_contents_are_stored_again_by_the_next_backup(source, dest):
    path = full.create(source, dest)
    row = next(r for r in full.rows(path) if r["path"] == "raw/eia/2026.json")
    contents = full.object_path(dest, row["object"])
    for damage in (b"x" * row["size"], b""):
        contents.write_bytes(damage)
        assert not full.verify(path)["ok"]
        assert full.verify(full.create(source, dest))["ok"]


def test_plugin_changed_during_a_backup_is_reported_and_keeps_its_code(
    source, dest, tmp_path, monkeypatch
):
    registry = tmp_path / "old-plugins/registry.json"
    releases = tmp_path / "old-plugins/releases" / PLUGIN
    create = full.storage_backup.create

    def upgrade(*args, **kwargs):
        shutil.copytree(releases / ("a" * 40), releases / ("b" * 40))
        (releases / ("b" * 40) / "main.py").write_text("new code")
        value = json.loads(registry.read_text())
        value[PLUGIN]["release"]["revision"] = "b" * 40
        registry.write_text(json.dumps(value))
        return create(*args, **kwargs)

    monkeypatch.setattr(full.storage_backup, "create", upgrade)
    path = full.create(source, dest)
    assert "changed during the backup" in " ".join(full.verify(path)["problems"])
    restore.run(installation(tmp_path / "new"), path, passphrase=PASSPHRASE)
    code = tmp_path / "new-plugins/releases" / PLUGIN / ("a" * 40) / "main.py"
    assert code.read_text() == "print('plugin')"


@pytest.mark.parametrize("damage", ["settings", "key", "switches"])
def test_damaged_settings_are_recovered_from_a_backup(source, dest, damage):
    path = bundle.create(source, dest, credentials=True)
    root = Path(source.root)
    if damage == "key":
        sealed.key_path(root).unlink()
    else:
        name = (
            app_settings.SETTINGS if damage == "settings" else data_providers.SETTINGS
        )
        (root / name).write_text("{")
    with pytest.raises(PortabilityError, match="Confirm"):
        restore.run(source, path, passphrase=PASSPHRASE)
    result = jobs.execute(
        source, "restore", {"path": str(path), "replace": True}, PASSPHRASE
    )
    assert result["validation"]["ok"], result["validation"]
    assert app_settings.get("BLS_API_KEY", root) == "dashboard-secret"
    assert not app_settings.get("FMP_API_KEY", root)
    assert data_providers.overrides(root)["bls"] is False


def test_job_of_a_dead_process_does_not_block_backups(source, dest):
    folder = Path(source.root) / jobs.JOBS
    folder.mkdir(parents=True, exist_ok=True)
    row = dict(
        id="a" * 32,
        kind="full",
        status="running",
        pid=os.getpid(),  # alive, but it is another program
        started_at="2026-12-01T00:00:00+00:00",
    )
    (folder / f"{row['id']}.json").write_text(json.dumps(row))
    assert jobs.current(source.root) is None
    assert jobs.job(source.root, row["id"])["status"] == "failed"


@pytest.mark.parametrize("archive", [True, False])
def test_order_books_are_backed_up_from_where_the_collector_writes_them(
    source, dest, tmp_path, archive
):
    from backend.markets.crypto.flow_storage import SPOT_ONLY, FlowStorage

    if archive:
        object.__setattr__(source.settings, "archive_dir", tmp_path / "hdd")
    exchange = sorted(SPOT_ONLY)[0]
    directory = inventory.bases(source)["flow"]
    flow = FlowStorage(source.root)
    flow.storage = source
    assert flow.directory(exchange) == directory / exchange
    (directory / exchange).mkdir(parents=True)
    (directory / exchange / "trades.parquet").write_text("trades")
    path = full.create(source, dest)
    assert f"{exchange}/trades.parquet" in [
        r["path"] for r in full.rows(path) if r["base"] == "flow"
    ]


def test_automatic_backups_can_be_paused(source, dest):
    from datetime import datetime, timezone

    root, now = source.root, datetime.now(timezone.utc)
    for name, value in dict(DIR=str(dest), SCHEDULE="daily", HOUR="0").items():
        app_settings.save(f"SR_BACKUP_{name}", value, root)
    app_settings.save("SR_BACKUP_AUTOMATIC", "off", root)
    assert jobs.due(root, now) == []
    assert jobs.status(source)["schedule"]["SR_BACKUP_AUTOMATIC"] == "off"
    assert jobs.recorded(source, "configuration", {})["verified"]  # by hand
    app_settings.save("SR_BACKUP_AUTOMATIC", "on", root)
    assert jobs.due(root, now) == ["configuration"]


def test_schedule_history_and_retention(source, dest):
    from datetime import datetime, timedelta, timezone

    root = source.root
    now = datetime.now(timezone.utc)
    assert jobs.due(root, now) == []  # nothing is scheduled by default
    app_settings.save("SR_BACKUP_DIR", str(dest), root)
    app_settings.save("SR_BACKUP_SCHEDULE", "daily", root)
    app_settings.save("SR_BACKUP_HOUR", "0", root)
    app_settings.save("SR_BACKUP_KEEP", "1", root)
    assert jobs.due(root, now) == ["configuration"]
    assert jobs.scheduled(source) == []
    assert jobs.due(root, now) == []
    assert jobs.due(root, now + timedelta(days=1, minutes=1)) == ["configuration"]
    jobs.recorded(source, "configuration", {})
    assert len(list(dest.glob("research-config-*.zip"))) == 1
    status = jobs.status(source)
    assert status["last"]["configuration"]["success"]["result"]["verified"]
    assert (
        "state" in status["destination"]["same_disk"]
    )  # one disk in this test: reported as no protection
    with pytest.raises(PortabilityError):
        jobs.recorded(source, "verify", {"path": str(dest / "nothing")})
    assert jobs.history(root)[0]["status"] == "failed"


def test_every_environment_name_read_by_the_code_is_classified():
    """A new setting must be added to config/app_settings.json, or be named as infrastructure."""
    providers = json.loads((CHECKOUT / "config/data_providers.json").read_text())
    names = {
        key
        for row in providers.values()
        for key in row["credentials"] + row.get("optional_credentials", [])
    }
    assert len(names) > 20
    assert names <= set(app_settings.registry())


def test_an_unverified_backup_never_replaces_the_last_verified_one(source, dest):
    good = Path(jobs.recorded(source, "full", {"dir": str(dest)})["path"])
    written = [full.create(source, dest) for _ in range(2)]  # stopped before verifying
    full.prune(source, dest, 1)
    assert set(full.sets(dest)) == {good, written[1]}
    assert full.verify(written[1])["ok"]
    full.prune(source, dest, 1)
    assert full.sets(dest) == [written[1]]


def test_a_backup_found_damaged_later_no_longer_counts_as_good(source, dest):
    old, new = (
        Path(jobs.recorded(source, "full", {"dir": str(dest)})["path"])
        for _ in range(2)
    )
    (new / "system.sqlite").write_bytes(b"damaged")
    assert not full.verify(new)["ok"]
    full.prune(source, dest, 1)
    assert old in full.sets(dest)


def test_plain_sessions_are_encrypted_and_env_credentials_only_with_a_passphrase(
    tmp_path,
):
    root = tmp_path / "plain"
    installation(root)
    session = {"generation": "g", "access_token": "plain-access", "expires_at": 1.5}
    path = root / "state/saxo_oauth_sim.json"
    path.write_text(json.dumps(session))
    env = root / ".env"
    env.write_text(
        env.read_text()
        + "# keep\nEIA_API_KEY='env secret'\nSAXO_ENVIRONMENT=sim\nUNLISTED_API_KEY=unknown\n"
    )
    before = credentials.audit(root)
    assert {r["name"] for r in before if not r["encrypted"]} == {
        path.name,
        "EIA_API_KEY",
        "UNLISTED_API_KEY",
    }
    assert "secret" not in json.dumps(before) and "plain-access" not in json.dumps(
        before
    )
    assert credentials.protect(root)["encrypted"] == [path.name]
    assert "plain-access" not in path.read_text()
    assert sealed.read_json(root, path.name) == session
    assert credentials.protect(root)["encrypted"] == []
    text = env.read_text()
    with pytest.raises(PortabilityError, match="passphrase"):
        credentials.protect(root, env=True)
    assert env.read_text() == text

    sealed.set_passphrase(root, PASSPHRASE)
    effective = app_settings.environment(root)
    result = credentials.protect(root, env=True)
    assert result["moved_from_env"] == ["EIA_API_KEY"]
    assert result["plain"] == [".env: UNLISTED_API_KEY"]
    assert app_settings.environment(root) == effective
    assert "env secret" not in env.read_text() and "# keep" in env.read_text()
    assert credentials.protect(root, env=True)["moved_from_env"] == []


def test_plugin_python_is_recreated_from_the_listed_packages(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    installation(root)
    version = ".".join(map(str, sys.version_info[:3]))
    calls = []

    def run(*command):
        calls.append(command)
        if "venv" in command:
            (Path(command[-1]) / "bin").mkdir(parents=True)

    monkeypatch.setattr(plugin_runtime, "_run", run)
    monkeypatch.setattr(
        plugin_runtime,
        "_packages",
        lambda python: (
            {"duckdb==2.0.1", "pip==26.2.1"} if "restored" in str(python) else set()
        ),
    )
    runtime = {"python": version, "packages": ["pip==26.2.1", "duckdb==2.0.1"]}
    result = plugin_runtime.complete(root, runtime)
    assert result["created"] and "--no-deps" in calls[1] and ":all:" in calls[1]
    assert (
        Path(result["python"]).parent.parent / "requirements.txt"
    ).read_text() == "duckdb==2.0.1\npip==26.2.1\n"
    assert app_settings.environment(root)["SR_PLUGIN_PYTHON"] == result["python"]
    for bad in ("evil @ file:///tmp/x", "--index-url=http://x", "a==1\nb==2"):
        with pytest.raises(PortabilityError, match="invalid list"):
            plugin_runtime.provision(root, {"python": version, "packages": [bad]})
    with pytest.raises(PortabilityError, match="Python 3.99"):
        plugin_runtime.provision(root, {"python": "3.99.1", "packages": []})


def test_a_failed_plugin_environment_does_not_fail_the_restore(
    source, dest, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        plugins,
        "runtime_packages",
        lambda root: {"python": "3.99.1", "packages": ["duckdb==2.0.1"]},
    )
    path = full.create(source, dest)
    new = installation(tmp_path / "new")
    result = restore.run(new, path, passphrase=PASSPHRASE)
    assert result["validation"]["ok"]
    assert "plugin-python" in result["validation"]["notes"][0]
    entry = json.loads((plugins.root_dir(new.root) / plugins.PENDING).read_text())
    assert entry[PLUGIN]["enabled"] is False


def test_the_administrator_password_is_stored_as_a_private_hash(tmp_path):
    from backend.common import admin

    with pytest.raises(ValueError, match="at least"):
        admin.set_password(tmp_path, "x" * 11)
    password = "x" * 12
    admin.set_password(tmp_path, password)
    path = tmp_path / admin.FILE
    assert password not in path.read_text()
    assert path.stat().st_mode & 0o077 == 0

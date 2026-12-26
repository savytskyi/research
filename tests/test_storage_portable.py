"""Portable storage: no APFS needed, durable commits, checkpoint policy, instrumentation and structured logs."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

import backend.storage as storage
from backend.common import obs
from backend.storage import config as storage_config, deployment, metrics

HERE = Path(__file__).resolve().parent


def _events(stream):
    out = []
    for f in sorted(Path(os.environ["SR_LOG_DIR"]).glob(f"{stream}-*.jsonl")):
        out += [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
    return out


def test_production_defaults_are_portable_and_durable(monkeypatch, tmp_path):
    prod = tmp_path / "prod"
    monkeypatch.setenv("SR_STORAGE_ROOT", str(prod))
    for name in (
        "SR_STORAGE_SNAPSHOTS",
        "SR_STORAGE_FSYNC",
        "SR_STORAGE_CHECKPOINT_MB",
        "SR_STORAGE_HANDOVER_CHECKPOINT_MB",
    ):
        monkeypatch.delenv(name, raising=False)
    s = storage_config.for_root(prod)
    assert s.production and s.snapshot_mode == "locked" and s.fsync_mode == "full"
    assert s.checkpoint_bytes == 16 * 10**6 and s.handover_checkpoint_bytes == 8 * 10**6
    monkeypatch.setenv("SR_STORAGE_FSYNC", "none")
    with pytest.raises(ValueError, match="never"):
        storage_config.for_root(prod)
    monkeypatch.setenv("SR_STORAGE_FSYNC", "standard")
    monkeypatch.setenv("SR_STORAGE_SNAPSHOTS", "clone")
    s = storage_config.for_root(prod)
    assert s.fsync_mode == "standard" and s.snapshot_mode == "clone"


def test_production_database_paths_are_host_defaults(monkeypatch, tmp_path):
    prod = tmp_path / "prod"
    hdd = tmp_path / "hdd"
    ssd = tmp_path / "ssd"
    manual = tmp_path / "manual"
    monkeypatch.setattr(storage_config, "CHECKOUT", prod)
    monkeypatch.setenv("SR_STORAGE_ROOT", str(prod))
    monkeypatch.delenv("SR_STORAGE_DIR", raising=False)
    monkeypatch.delenv("SR_STORAGE_DB_RESEARCH", raising=False)
    layout = {
        "production": {
            "root": str(prod),
            "storage_dir": str(hdd),
            "database_paths": {"research": str(ssd / "research.duckdb")},
        },
        "databases": {"research": {"engine": "duckdb"}, "trade": {"engine": "duckdb"}},
        "routes": {},
    }

    settings = storage_config.for_root(prod, layout=layout)
    assert settings.databases["research"].path == ssd / "research.duckdb"
    assert settings.databases["trade"].path == hdd / "trade.duckdb"
    assert settings.managed_dirs == (hdd, ssd)
    dev = storage_config.for_root(tmp_path / "dev", layout=layout)
    assert dev.databases["research"].path == tmp_path / "dev/data/db/research.duckdb"

    monkeypatch.setenv("SR_STORAGE_DIR", str(manual))
    settings = storage_config.for_root(prod, layout=layout)
    assert settings.databases["research"].path == manual / "research.duckdb"
    monkeypatch.setenv("SR_STORAGE_DB_RESEARCH", str(ssd / "explicit.duckdb"))
    settings = storage_config.for_root(prod, layout=layout)
    assert settings.databases["research"].path == ssd / "explicit.duckdb"
    assert settings.databases["trade"].path == manual / "trade.duckdb"

    monkeypatch.setattr(storage_config, "CHECKOUT", tmp_path / "worktree")
    monkeypatch.setenv("SR_STORAGE_ROOT", str(tmp_path / "foreign-root"))
    monkeypatch.setenv("SR_STORAGE_DB_RESEARCH", str(ssd / "research.duckdb"))
    with pytest.raises(storage_config.ProductionStorageRefused):
        storage_config.for_root(tmp_path / "foreign-root", layout=layout)


def test_small_writes_hand_over_without_a_checkpoint_and_stay_durable(tmp_path):
    """Closing a lease after a small write leaves the WAL (no checkpoint per handover); the next process replays it
    and sees every committed row. A WAL above the handover threshold is checkpointed when the lease closes."""
    root = tmp_path / "app"
    st = storage.for_root(
        root,
        overrides={
            "handover_checkpoint_bytes": 2 * 10**6,
            "checkpoint_bytes": 64 * 10**6,
        },
    )
    db = st.database("research")
    with st.write("research") as con:
        con.execute("CREATE TABLE t (k BIGINT, v VARCHAR)")
    for i in range(20):
        with st.write("research") as con:
            con.execute("INSERT INTO t VALUES (?, ?)", [i, "x" * 50])
    st.release()
    wal = db.wal_bytes()
    assert 0 < wal <= 2 * 10**6  # small WAL kept: no checkpoint on this handover
    code = (
        "import json, sys\nfrom backend import storage\n"
        "st = storage.for_root(sys.argv[1])\n"
        'with st.read("research") as con:\n'
        '    print(json.dumps(con.execute("SELECT count(*), sum(k) FROM t").fetchall()[0]))\n'
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(root)],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=str(HERE.parent)),
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [20, sum(range(20))], (
        out.stderr[-2000:]
    )

    for i in range(40):  # grow the WAL past the handover threshold
        with st.write("research") as con:
            con.execute(
                "INSERT INTO t SELECT range, repeat('y', 200) FROM range(?, ? + 2000)",
                [i * 2000, i * 2000],
            )
    assert db.wal_bytes() > 2 * 10**6
    st.release()
    assert db.wal_bytes() == 0  # checkpointed on close
    with st.read("research") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(20 + 80000,)]
    metrics.flush("test")
    summaries = [e for e in _events("storage") if e["kind"] == "storage.summary"]
    research = [
        e["databases"]["research"]
        for e in summaries
        if "research" in e.get("databases", {})
    ]
    assert any(r.get("checkpoint", {}).get("count", 0) >= 1 for r in research)
    assert any(r.get("transaction", {}).get("count", 0) >= 60 for r in research)


def test_killed_writer_after_handover_without_checkpoint_loses_nothing(tmp_path):
    root = tmp_path / "app"
    code = """
import os, signal, sys
from backend import storage
st = storage.for_root(sys.argv[1])
with st.write("research") as con:
    con.execute("CREATE TABLE IF NOT EXISTS t (k BIGINT)")
for i in range(50):
    with st.write("research") as con:
        con.execute("INSERT INTO t VALUES (?)", [i])
print("committed", flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""
    out = subprocess.run(
        [sys.executable, "-c", code, str(root)],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=str(HERE.parent)),
    )
    assert "committed" in out.stdout and out.returncode == -9, out.stderr[-2000:]
    st = storage.for_root(root)
    with st.read("research") as con:
        assert con.execute("SELECT count(*), sum(k) FROM t").fetchall() == [
            (50, sum(range(50)))
        ]


def test_slow_operations_are_logged_individually(tmp_path, monkeypatch):
    monkeypatch.setenv("SR_STORAGE_SLOW_MS", "0")
    st = storage.for_root(tmp_path / "app")
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()
    with st.read("research") as con:
        con.execute("SELECT * FROM t").fetchall()
    ops = {
        e["op"]
        for e in _events("storage")
        if e["kind"] == "storage.slow" and e["database"] == "research"
    }
    assert {"transaction", "commit", "read"} <= ops and any(
        o.startswith("lock_wait_write") for o in ops
    )


def test_upsert_rows_are_counted_per_database(tmp_path):
    import pandas as pd
    from backend.storage import ingest

    st = storage.for_root(tmp_path / "app")
    metrics.flush("reset")
    with st.write("research") as con:
        con.execute("CREATE TABLE q (k BIGINT PRIMARY KEY, v DOUBLE)")
        ingest.upsert(
            con, "q", pd.DataFrame({"k": [1, 2, 2], "v": [1.0, 2.0, 2.0]}), ["k"]
        )
    with st.write("research") as con:
        ingest.upsert(
            con, "q", pd.DataFrame({"k": [1, 2, 3], "v": [1.0, 5.0, 3.0]}), ["k"]
        )
    data = metrics.snapshot()["research"]
    assert (
        data["rows_inserted"] == 3
        and data["rows_updated"] == 1
        and data["rows_unchanged"] == 1
    )
    assert data["rows_duplicate"] == 1 and data["batches"] == 2


def test_structured_events_carry_context_and_never_secrets(monkeypatch):
    monkeypatch.setenv("SR_RUN_ID", "run-123")
    monkeypatch.setenv("SR_STEP", "eia")
    monkeypatch.setenv("EIA_API_KEY", "abcdef1234567890")
    with obs.context(dataset="clean.eia.weekly"):
        rec = obs.event(
            "test.event",
            url="https://api.eia.gov/v2/x?api_key=abcdef1234567890&frequency=weekly",
            header="Authorization: Bearer sk-live-xyz",
            note="key abcdef1234567890 leaked?",
        )
    assert (
        rec["run_id"] == "run-123"
        and rec["step"] == "eia"
        and rec["dataset"] == "clean.eia.weekly"
    )
    text = json.dumps(rec)
    assert (
        "abcdef1234567890" not in text
        and "sk-live-xyz" not in text
        and "frequency=weekly" in text
    )
    try:
        raise RuntimeError("boom with token=abcdef1234567890")
    except RuntimeError as exc:
        err = obs.error("test.failed", exc)
    assert (
        err["level"] == "error"
        and "Traceback" in err["traceback"]
        and "abcdef1234567890" not in json.dumps(err)
    )
    assert any(e["kind"] == "test.event" for e in _events("events"))


def test_log_retention_prunes_old_and_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setenv("SR_LOG_DIR", str(tmp_path / "logs"))
    d = tmp_path / "logs"
    d.mkdir()
    old = d / "events-20200101.jsonl"
    old.write_text("{}\n")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    big = [d / f"http-2026010{i}.jsonl" for i in range(1, 4)]
    for i, p in enumerate(big):
        p.write_bytes(b"x" * 2**20)
        os.utime(p, (time.time() - (10 - i) * 86400,) * 2)
    removed = obs.prune(retention_days=30, max_mb=2.5)
    assert (
        removed == 2
        and not old.exists()
        and not big[0].exists()
        and big[1].exists()
        and big[2].exists()
    )


def test_lock_probe_detects_enforced_locks(tmp_path):
    assert deployment.locks_work(tmp_path) is True


def test_urgent_writers_get_a_reserved_slot_when_ordinary_slots_are_full(tmp_path):
    st = storage.for_root(
        tmp_path / "app", overrides={"light_slots": 1, "lock_timeout": 1.0}
    )
    with st.write("options") as con:
        con.execute("CREATE TABLE q (k BIGINT)")
    st.release()
    from backend.storage.locks import LockTimeout

    with st.light_slots.acquire(
        1.0
    ):  # e.g. a historical import holding every ordinary slot
        with pytest.raises(LockTimeout):
            with st.write("research"):
                pass
        with st.write("options", priority="urgent") as con:
            con.execute("INSERT INTO q VALUES (1)")
    with st.read("options") as con:
        assert con.execute("SELECT count(*) FROM q").fetchall() == [(1,)]


def test_host_storage_dir_applies_only_to_the_named_production_checkout(
    monkeypatch, tmp_path
):
    """Without SR_STORAGE_DIR the production checkout uses config/storage.json's host directory, managed: with the
    disk missing every storage call fails and nothing is created under <root>/data/db. Other roots never use it."""
    prod, disk = tmp_path / "prod", tmp_path / "disk" / "db"
    prod.mkdir()
    layout = storage_config.load_layout(None)
    layout = dict(layout, production={"root": str(prod), "storage_dir": str(disk)})
    monkeypatch.setattr(
        storage_config, "CHECKOUT", prod
    )  # this code *is* the production checkout
    monkeypatch.setenv("SR_STORAGE_ROOT", str(prod))
    monkeypatch.delenv("SR_STORAGE_DIR", raising=False)
    s = storage_config.for_root(prod, layout=layout)
    assert s.storage_dir == disk and disk in s.managed_dirs
    st = storage.for_root(prod, layout=layout)
    with pytest.raises(storage.StorageUnavailable):
        with st.write("research"):
            pass
    assert not disk.exists() and not (prod / "data").exists()
    other = storage_config.for_root(tmp_path / "worktree", layout=layout)
    assert (
        other.storage_dir == (tmp_path / "worktree").resolve() / "data" / "db"
        and not other.managed_dirs
    )
    monkeypatch.setenv("SR_STORAGE_DIR", str(tmp_path / "env-db"))
    assert (
        storage_config.for_root(prod, layout=layout).storage_dir == tmp_path / "env-db"
    )


def test_local_storage_locations_resolve_paths_without_opening_databases(
    tmp_path, monkeypatch
):
    from backend.storage import backup

    root = tmp_path / "checkout"
    root.mkdir()
    git = root / ".git"
    git.mkdir()
    disk = tmp_path / "disk"
    disk.mkdir()
    (root / "db").symlink_to(disk, target_is_directory=True)
    (git / "oil-storage.json").write_text(
        json.dumps(
            {
                "root": str(root),
                "storage_dir": "db",
                "archive_dir": "archive",
                "backup_dir": "backups",
                "database_paths": {"system": "db/system.sqlite"},
            }
        )
    )
    monkeypatch.setattr(storage_config, "CHECKOUT", root)
    monkeypatch.delenv("SR_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("SR_STORAGE_DIR", raising=False)
    monkeypatch.setenv("SR_STORAGE_DB_OPTIONS", "options/options.duckdb")
    monkeypatch.setenv("SR_STORAGE_ARCHIVE_DIR", "bulk")
    (disk / "system.sqlite").write_bytes(b"fixture")
    (disk / "system.sqlite-wal").write_bytes(b"wal")
    st = storage.for_root(root, layout=storage_config.load_layout())
    result = deployment.locations(st)
    assert result["paths"]["database_dir"] == str(disk)
    assert result["paths"]["archive_dir"] == str(root / "bulk")
    assert (
        result["paths"]["backup_dir"]
        == str(backup.default_dir(st))
        == str(root / "backups")
    )
    assert result["directories"][str(disk)]["free_bytes"] > 0
    assert result["directories"][str(root / "bulk")]["free_bytes"] is None
    assert result["databases"]["system"] == dict(
        engine="sqlite",
        path=str(disk / "system.sqlite"),
        exists=True,
        bytes=7,
        wal_bytes=3,
    )
    assert result["databases"]["options"]["path"] == str(
        root / "options/options.duckdb"
    )
    assert result["databases"]["options"]["bytes"] is None
    assert sorted(p.name for p in root.iterdir()) == [".git", "db"]


def test_legacy_storage_paths_and_routes_resolve_until_settings_are_renamed(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OIL_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("OIL_STORAGE_DIR", str(tmp_path / "db"))
    monkeypatch.setenv(
        "OIL_STORAGE_DB_OPTIONS", str(tmp_path / "ssd" / "options.duckdb")
    )
    monkeypatch.setenv("OIL_STORAGE_ROUTE_CFTC", "research")
    monkeypatch.delenv("SR_STORAGE_DIR")

    settings = storage_config.for_root(tmp_path)
    assert settings.storage_dir == tmp_path / "db"
    assert settings.databases["options"].path == tmp_path / "ssd" / "options.duckdb"
    assert settings.routes["cftc"] == "research"

    monkeypatch.setenv(
        "SR_STORAGE_DB_OPTIONS", str(tmp_path / "new" / "options.duckdb")
    )
    monkeypatch.setenv("SR_STORAGE_ROUTE_CFTC", "positioning")
    settings = storage_config.for_root(tmp_path)
    assert settings.databases["options"].path == tmp_path / "new" / "options.duckdb"
    assert settings.routes["cftc"] == "positioning"

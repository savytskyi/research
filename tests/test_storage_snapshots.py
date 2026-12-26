"""Read consistency: reads by other processes (locked reads, the portable default, and optional copy-on-write
snapshots) must show exactly a committed database state.

The stress test runs real processes (DuckDB locks are per process): writers commit batches whose every value is a
function of its identity, with automatic and explicit checkpoints, lease handovers, a schema change and SIGKILLs;
readers (plain, long-held, cross-database analytics, killed) verify each snapshot exactly. See
tests/storage_stress_worker.py for the invariants.
"""

import errno
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

import backend.storage as storage
from backend.storage.deployment import clone_supported
from backend.storage import engine
from backend.storage.engine import StorageUnavailable, collect_orphan_snapshots
from backend.storage.locks import try_flock

HERE = Path(__file__).resolve().parent
STRESS = HERE / "storage_stress_worker.py"
sys.path.insert(0, str(HERE))
import storage_stress_worker as stress  # noqa: E402

OVERRIDES = {
    "lock_timeout": 60.0,
    "checkpoint_bytes": 2**20,
}  # 1 MiB WAL: frequent automatic checkpoints


def spawn(root, *args, overrides=None):
    env = dict(
        os.environ,
        PYTHONPATH=str(HERE.parent),
        STRESS_OVERRIDES=json.dumps(overrides or OVERRIDES),
    )
    return subprocess.Popen(
        [sys.executable, str(STRESS), str(root), *map(str, args)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def result(proc, timeout=180):
    out, err = proc.communicate(timeout=timeout)
    assert proc.returncode == 0, err[-3000:]
    return json.loads(out.strip().splitlines()[-1])


def _spawner(overrides):
    return lambda root, *args: globals()["spawn"](root, *args, overrides=overrides)


# Throughput depends on the machine: on 2026-12-07 the production host, swapping thousands of pages a second, made 65
# commits in clone mode where the threshold was 100, so a correct build failed. Correctness (exact committed states,
# no problems, progress under contention) is asserted on every run; the throughput thresholds are a benchmark, run with
# SR_RUN_BENCHMARKS=1 (e.g. before a storage release, on an otherwise idle machine).
BENCHMARKS = os.environ.get("SR_RUN_BENCHMARKS") == "1"
THROUGHPUT_MIN_COMMITS = {"clone": 100, "locked": 30}


@pytest.mark.parametrize("mode", ["locked", "clone"])
def test_snapshots_show_exactly_committed_states_under_concurrent_stress(
    tmp_path, mode
):
    _stress(tmp_path, mode, min_commits=10)


@pytest.mark.skipif(
    not BENCHMARKS,
    reason="hardware-dependent throughput benchmark: set SR_RUN_BENCHMARKS=1",
)
@pytest.mark.parametrize("mode", ["locked", "clone"])
def test_stress_throughput_benchmark(tmp_path, mode):
    _stress(
        tmp_path, mode, min_commits=THROUGHPUT_MIN_COMMITS[mode], min_reader_views=3
    )


def _stress(tmp_path, mode, min_commits, min_reader_views=1):
    if mode == "clone":
        require_native_clones(tmp_path)
    overrides = dict(
        OVERRIDES, snapshot_mode=mode, handover_checkpoint_bytes=256 * 1024
    )
    spawn = _spawner(overrides)

    root = tmp_path / "app"
    root.mkdir()
    st = storage.for_root(root, overrides=overrides)
    stress.ensure_schema(st)
    st.release()
    duration = 14
    writers = {w: spawn(root, "writer", w, duration) for w in (1, 2, 3)}
    # held views: in locked mode a held view is exactly the time writers of the database wait, so model short reads
    long_hold, short_hold = (1.5, 1.0) if mode == "clone" else (0.2, 0.1)
    readers = [
        spawn(root, "reader", 1, duration),
        spawn(root, "reader", 2, duration, long_hold),
        spawn(root, "reader", 3, duration, 0, "analytics"),
        spawn(root, "reader", 4, duration, short_hold, "analytics"),
        spawn(root, "reader", 5, duration),
    ]
    time.sleep(3)
    writers[2].send_signal(
        signal.SIGKILL
    )  # writer dies holding its lease, WAL not checkpointed
    writers[2].wait()
    killed_writer = writers.pop(2)
    writers[22] = spawn(
        root, "writer", 2, duration - 4
    )  # same writer identity resumes after its last commit
    time.sleep(2)
    # The migration must run over committed rows. Writer start-up can take longer than the sleeps on a loaded host.
    deadline = time.monotonic() + 60
    while not stress.committed(root) and time.monotonic() < deadline:
        time.sleep(0.2)
    migration = result(spawn(root, "migrate"))
    doomed = spawn(root, "reader", 9, 60, 30)  # holds a snapshot for 30 s ...
    time.sleep(2)
    doomed.send_signal(signal.SIGKILL)  # ... and is killed: its clone files are orphans
    doomed.wait()
    w_results = [result(p) for p in writers.values()]
    r_results = [result(p) for p in readers]

    problems = [p for r in r_results for p in r["problems"]]
    assert problems == []
    # locked reads make writers of the scanned database wait for readers (5 readers, two holding views): fewer commits.
    # Writers must make progress under contention (min_commits); throughput proper is test_stress_throughput_benchmark.
    assert sum(w["commits"] for w in w_results) > min_commits, w_results
    assert (
        sum(w["checkpoints"] for w in w_results) > 0
        and sum(w["handovers"] for w in w_results) > 0
    )
    # Every reader progresses. Sampling rates depend on machine load and slot contention, so the benchmark
    # checks those rates. The changed-database test below controls when a reader observes the next commit.
    assert all(r["distinct_views"] >= min_reader_views for r in r_results), r_results
    assert migration["migrated_batches"] > 0
    assert killed_writer.returncode == -signal.SIGKILL

    # Final state, through a fresh writer (WAL replay of the killed writer's commits included): every committed
    # batch present, every row's identity and value exact.
    logged = stress.committed(str(root))
    st = storage.for_root(root, overrides=overrides)
    with st.read("options") as con:
        problems, (batches, rows, migrated) = stress.verify(
            con, "", logged, __import__("random").Random(0), 0
        )
        bad = con.execute(
            "SELECT count(*) FROM obs WHERE value <> batch * 1000 + i + 0.25"
        ).fetchall()[0][0]
        gaps = con.execute(
            "SELECT count(*) FROM (SELECT o.batch FROM obs o JOIN batches b USING (batch) "
            "GROUP BY o.batch, b.n HAVING count(*) <> b.n OR max(o.i) <> b.n - 1)"
        ).fetchall()[0][0]
    assert problems == [] and bad == 0 and gaps == 0
    assert batches >= len(logged) and migrated == migration["migrated_batches"]
    st.release()
    print(
        "\nSTRESS",
        json.dumps(
            {
                "writers": w_results,
                "readers": [
                    {k: v for k, v in r.items() if k != "problems"} for r in r_results
                ],
                "final": {
                    "batches": batches,
                    "rows": rows,
                    "logged": len(logged),
                    "migrated_at": migrated,
                },
            }
        ),
    )

    # No clone files accumulate: other processes are gone, so everything left (the killed reader's) is collected;
    # only this process's own owner lock remains.
    snapdir = st.database("options").snapshot_dir
    if mode == "locked":
        assert (
            not snapdir.exists()
            or [p.name for p in snapdir.iterdir() if ".duckdb" in p.name] == []
        )
        return
    collect_orphan_snapshots(snapdir)
    assert [p.name for p in snapdir.iterdir() if ".duckdb" in p.name] == []
    assert [
        p.name
        for p in snapdir.glob("*.owner")
        if not p.name.startswith(f"{os.getpid()}-")
    ] == []


def test_threads_of_one_process_read_and_write_without_deadlock(tmp_path):
    """Regression: a reader waiting for the shared lock while holding the database mutex deadlocked against a thread
    of the same process that had taken the exclusive lock (readers timed out after lock_timeout)."""
    # Give the four threads a connection slot each so the timeout diagnoses database locking.
    st = storage.for_root(
        tmp_path / "app",
        overrides={"lock_timeout": 4.0, "lease_idle_seconds": 0.0, "light_slots": 4},
    )
    with st.write("options") as con:
        con.execute("CREATE TABLE t (k BIGINT)")
    st.release()
    errors, stop = [], time.time() + 5
    counts = []

    def writer():
        i = 0
        while time.time() < stop:
            try:
                with st.write("options") as con:
                    con.execute("INSERT INTO t VALUES (?)", [i])
                i += 1
                st.database("options").release()
            except Exception as exc:  # pragma: no cover - the failure being tested
                errors.append(repr(exc))
                return

    def reader():
        while time.time() < stop:
            try:
                with st.read("options") as con:
                    counts.append(
                        con.execute("SELECT count(*) FROM t").fetchall()[0][0]
                    )
            except Exception as exc:  # pragma: no cover
                errors.append(repr(exc))
                return

    threads = [threading.Thread(target=writer)] + [
        threading.Thread(target=reader) for _ in range(3)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert len(counts) > 20
    assert (
        counts[-1]
        <= st.database("options").query_df("SELECT count(*) AS n FROM t")["n"][0]
    )


def require_native_clones(directory):
    if not clone_supported(directory):
        pytest.skip(
            "this filesystem has no copy-on-write clones (clone mode falls back to locked reads)"
        )


@pytest.fixture
def snapshot_copy(monkeypatch):
    # The cache and retry tests need independent bytes. Only the native
    # filesystem primitive is substituted, using files under the test root.
    monkeypatch.setattr(engine, "clone_file", shutil.copyfile)


def test_unchanged_snapshot_is_reused_without_any_lock(tmp_path, snapshot_copy):
    """A reader whose snapshot is current never touches the lock, so it never makes a writer hand its lease over."""
    st = storage.for_root(
        tmp_path / "app", overrides={"lock_timeout": 0.5, "snapshot_mode": "clone"}
    )
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()
    db = st.database("research")
    with st.read("research") as con:
        con.execute("SELECT * FROM t").fetchall()
    held = try_flock(db.lock.rw, True)  # another "process" now holds the writer lock
    try:
        for _ in range(5):
            with st.read(
                "research"
            ) as con:  # would time out (0.5 s) if it waited for the lock
                assert con.execute("SELECT k FROM t").fetchall() == [(1,)]
        assert (
            not db.lock.others_waiting()
        )  # and it never announced itself to the writer
    finally:
        held.release()
    assert db.stats["snapshot_clones"] == 1 and db.stats["snapshot_reuses"] >= 5


def test_changed_database_is_cloned_again_and_shows_the_new_commit(
    tmp_path, snapshot_copy
):
    st = storage.for_root(tmp_path / "app", overrides={"snapshot_mode": "clone"})
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()
    with st.read("research") as con:
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(1,)]
    other = storage.for_root(
        tmp_path / "app", layout=None, overrides={}
    )  # a second, independent Storage
    with other.write("research") as con:
        con.execute("INSERT INTO t VALUES (2)")
    with st.read(
        "research"
    ) as con:  # the other writer's lease is handed over; fresh clone
        assert con.execute("SELECT count(*) FROM t").fetchall() == [(2,)]
    assert st.database("research").stats["snapshot_clones"] == 2


def test_clone_mode_without_clones_falls_back_to_locked_reads_never_a_copy(
    tmp_path, monkeypatch
):
    """Clones are an optional optimisation: on exFAT/ext4 (ENOTSUP) or across volumes (EXDEV) clone mode reads under
    the shared lock instead. Nothing is copied: the snapshot directory stays free of database files."""
    st = storage.for_root(tmp_path / "app", overrides={"snapshot_mode": "clone"})
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()

    def no_clone(src, dst):
        raise OSError(errno.ENOTSUP, "Operation not supported", str(src))

    monkeypatch.setattr(engine, "clone_file", no_clone)
    with st.read("research") as con:
        assert con.execute("SELECT k FROM t").fetchall() == [(1,)]
    with st.read("research") as con:  # remembered: no second clone attempt
        assert con.execute("SELECT k FROM t").fetchall() == [(1,)]
    db = st.database("research")
    # two locked reads: the first opens the read view, the second reuses it (no clone, no copy)
    assert (
        db.stats["locked_reads"] + db.stats["view_reuses"] == 2
        and db.stats["snapshot_clones"] == 0
    )
    assert not db.snapshot_dir.exists() or not [
        p for p in db.snapshot_dir.iterdir() if ".duckdb" in p.name
    ]
    with st.analytics(["research"]) as con:
        assert con.execute("SELECT k FROM research.main.t").fetchall() == [(1,)]
    events = [
        json.loads(line)
        for f in Path(os.environ["SR_LOG_DIR"]).glob("storage-*.jsonl")
        for line in f.read_text().splitlines()
    ]
    assert any(
        e["kind"] == "storage.clone.unsupported" and e["database"] == "research"
        for e in events
    )


def test_locked_mode_is_the_default_and_never_clones(tmp_path, monkeypatch):
    def must_not_clone(src, dst):
        raise AssertionError("locked mode must not clone")

    monkeypatch.setattr(engine, "clone_file", must_not_clone)
    st = storage.for_root(tmp_path / "app")
    assert st.settings.snapshot_mode == "locked"
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()
    with st.read("research") as con:
        assert con.execute("SELECT k FROM t").fetchall() == [(1,)]
    with st.analytics(["research"]) as con:
        assert con.execute("SELECT k FROM research.main.t").fetchall() == [(1,)]
    assert st.database("research").stats["locked_reads"] == 1


def test_transient_clone_failure_raises_and_does_not_disable_snapshots(
    tmp_path, snapshot_copy, monkeypatch
):
    st = storage.for_root(tmp_path / "app", overrides={"snapshot_mode": "clone"})
    with st.write("research") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS k")
    st.release()
    real = engine.clone_file
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(errno.ENOSPC, "No space left on device", str(src))
        return real(src, dst)

    monkeypatch.setattr(engine, "clone_file", flaky)
    with pytest.raises(OSError, match="No space"):
        with st.read("research"):
            pass
    with st.read("research") as con:  # the next read clones normally
        assert con.execute("SELECT k FROM t").fetchall() == [(1,)]
    db = st.database("research")
    live = (
        db._snapshot.path if db._snapshot is not None else None
    )  # the current clone (+ its WAL) is legitimate
    leftovers = [
        p
        for p in db.snapshot_dir.iterdir()
        if ".duckdb" in p.name
        and (live is None or p.name not in (live.name, live.name + ".wal"))
    ]
    assert (
        len([p for p in leftovers if p.name.endswith(".duckdb")]) == 0 and not leftovers
    )


def test_snapshot_scope_does_not_pin_the_primary_database(tmp_path):
    require_native_clones(tmp_path)
    root = tmp_path / "app"
    st = storage.for_root(root, overrides=dict(OVERRIDES, snapshot_mode="locked"))
    stress.ensure_schema(st)
    st.release()
    db = st.database("options")

    with db.prefer_snapshot_reads(), st.read("options") as con:
        con.execute("SELECT 1").fetchall()
        writer = try_flock(db.lock.rw, True)
        assert writer is not None
        writer.release()

    with st.read("options") as con:
        con.execute("SELECT 1").fetchall()
        assert try_flock(db.lock.rw, True) is None
    st.release()


def test_orphaned_clones_of_dead_processes_are_collected(tmp_path):
    require_native_clones(tmp_path)
    root = tmp_path / "app"
    st = storage.for_root(root, overrides=dict(OVERRIDES, snapshot_mode="clone"))
    stress.ensure_schema(st)
    st.release()
    proc = spawn(
        root, "reader", 1, 60, 30, overrides=dict(OVERRIDES, snapshot_mode="clone")
    )  # takes a snapshot and holds it
    snapdir = st.database("options").snapshot_dir
    deadline = time.time() + 30
    while time.time() < deadline and not list(snapdir.glob("options.*.duckdb")):
        time.sleep(0.05)
    files = list(snapdir.glob("options.*.duckdb"))
    assert files
    assert collect_orphan_snapshots(snapdir) == (0, 0)  # owner alive: nothing removed
    assert all(p.exists() for p in files)
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    removed, _ = collect_orphan_snapshots(snapdir)
    assert (
        removed >= 1
        and not any(p.exists() for p in files)
        and not list(snapdir.glob("*.owner"))
    )


def test_configured_database_directory_is_never_created(tmp_path):
    """An unmounted external disk must not turn into new, empty databases on the internal disk."""
    missing = tmp_path / "Volumes" / "DetachedDatabaseVolume" / "db"
    st = storage.for_root(
        tmp_path / "app",
        overrides={
            "storage_dir": missing,
            "managed_dirs": (missing,),
            "databases": _databases_in(missing),
        },
    )
    for action in (
        lambda: st.write("options").__enter__(),
        lambda: st.read("fundamentals").__enter__(),
        lambda: st.read("system").__enter__(),
        lambda: st.database("ibkr").migrate(),
    ):
        with pytest.raises(StorageUnavailable, match="not mounted"):
            action()
    assert not missing.exists() and not (tmp_path / "Volumes").exists()
    missing.mkdir(parents=True)  # mount point present but no marker: still refused
    with pytest.raises(StorageUnavailable, match="no storage marker"):
        st.database("options").migrate()
    assert list(missing.iterdir()) == []
    (missing / ".oil-storage").write_text("{}")
    st.database("options").migrate()
    assert (missing / "options.duckdb").exists()


def _databases_in(directory):
    from backend.storage.config import for_root

    return {
        name: replace(spec, path=directory / spec.path.name)
        for name, spec in for_root(directory.parent).databases.items()
    }

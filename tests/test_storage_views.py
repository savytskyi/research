"""Locked-mode read views: a process keeps one read-only connection across reads, and gives it up at once when a
writer of another process waits for the database (2026-12-07: every read reopened the file, 2-6 s per open under load);
other readers share it (2026-12-08: closing for them reopened views about once a minute)."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import threading
import time

import pytest

import backend.storage as storage
from backend.storage.locks import try_flock

HERE = Path(__file__).resolve().parent


def _storage(root, **overrides):
    return storage.for_root(
        root,
        overrides=dict(dict(lock_timeout=20.0, read_idle_seconds=30.0), **overrides),
    )


def _seed(root):
    st = _storage(root)
    with st.write("options") as con:
        con.execute("CREATE TABLE IF NOT EXISTS t (i INTEGER)")
        con.execute("INSERT INTO t SELECT range FROM range(10)")
    st.release()


def test_reads_reuse_one_view_and_release_returns_the_lock(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path)
    db = st.database("options")
    for _ in range(20):
        with st.read("options") as con:
            assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 10
    assert (
        db.stats["view_opens"] == 1 and db.stats["view_reuses"] >= 19
    )  # the schema check's read opened it
    assert (
        try_flock(db.lock.rw, True) is None
    )  # the idle view still holds the shared lock ...
    st.release()
    probe = try_flock(db.lock.rw, True)  # ... until released
    assert probe is not None
    probe.release()


def test_own_write_after_reads_does_not_wait_for_itself(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path, lock_timeout=5.0)
    with st.read("options") as con:
        con.execute("SELECT 1").fetchone()
    with st.write("options") as con:  # waiting for itself would reach lock_timeout
        con.execute("INSERT INTO t VALUES (99)")
    with st.read("options") as con:
        assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 11
    st.release()


@pytest.mark.parametrize("priority", ["normal", "background"])
def test_writer_in_another_process_gets_the_database_promptly(
    tmp_path, monkeypatch, priority
):
    _seed(tmp_path)
    st = _storage(tmp_path)
    # A reader launched before the background-writer support only observes the gate.
    monkeypatch.setattr(
        st.database("options").lock, "background_waiting", lambda: False
    )
    # The view stays open for read_idle_seconds, longer than the other process waits.
    with st.read("options") as con:
        con.execute("SELECT 1").fetchone()
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(HERE.parent)!r})
        from backend import storage
        st = storage.for_root({str(tmp_path)!r}, overrides=dict(lock_timeout=20.0))
        with st.write('options', priority={priority!r}) as con:
            con.execute('INSERT INTO t VALUES (777)')
        st.release()
    """)
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, PYTHONPATH=str(HERE.parent)),
    )
    assert out.returncode == 0, out.stderr[-2000:]
    with st.read("options") as con:  # a fresh view sees the other process's commit
        assert con.execute("SELECT count(*) FROM t WHERE i = 777").fetchone()[0] == 1
    st.release()


def test_readers_of_other_processes_do_not_close_the_view(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path)
    db = st.database("options")
    with st.read("options") as con:
        con.execute("SELECT 1").fetchone()
    opens = db.stats["view_opens"]
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(HERE.parent)!r})
        from backend import storage
        st = storage.for_root({str(tmp_path)!r}, overrides=dict(lock_timeout=20.0, read_idle_seconds=0))
        for _ in range(5):
            with st.read('options') as con:
                assert con.execute('SELECT count(*) FROM t').fetchone()[0] == 10
        st.release()
    """)
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, PYTHONPATH=str(HERE.parent)),
    )
    assert out.returncode == 0, out.stderr[-2000:]
    time.sleep(0.3)  # several monitor ticks
    with st.read("options") as con:
        con.execute("SELECT 1").fetchone()
    assert db.stats["view_opens"] == opens  # still the same view
    st.release()


def test_writer_queued_means_a_writer_holds_the_gate(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path)
    lock = st.database("options").lock
    assert not lock.writer_queued()
    gate = try_flock(lock.gate, False)  # a reader passing the gate is not a writer
    assert not lock.writer_queued()
    gate.release()
    gate = try_flock(lock.gate, True)  # a writer queued at the gate
    assert lock.writer_queued()
    gate.release()
    st.release()


def test_blocked_reader_leaves_light_slot_available_for_other_databases(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path, light_slots=1, read_idle_seconds=0)
    with st.write("fundamentals") as con:
        con.execute("CREATE TABLE t AS SELECT 1 AS i")
    st.release()

    # A separate storage instance models a request without the writer's
    # in-process DuckDB lease. Use a cold reader to exercise schema admission.
    reader = _storage(tmp_path, light_slots=1, read_idle_seconds=0, lock_timeout=5.0)

    def read_fundamentals():
        with reader.read("fundamentals") as con:
            return con.execute("SELECT i FROM t ORDER BY i").fetchall()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with st.write("fundamentals", heavy=True) as con:
            con.execute("INSERT INTO t VALUES (2)")
            pending = pool.submit(read_fundamentals)
            lock = st.database("fundamentals").lock
            while not lock.others_waiting():
                assert not pending.done()
                time.sleep(0.01)
            with reader.read("options") as options:
                assert options.execute("SELECT count(*) FROM t").fetchone()[0] == 10
            assert not pending.done()
        assert pending.result() == [(1,), (2,)]
    reader.release()
    st.release()


def test_nested_reads_of_two_databases_do_not_wait_for_a_second_slot(tmp_path):
    """Two requests each held one of the two slots and waited for the other's until lock_timeout."""
    _seed(tmp_path)
    st = _storage(tmp_path, light_slots=2, lock_timeout=3.0)
    for name in ("options", "fundamentals"):
        with st.read(name) as con:
            con.execute("SELECT 1").fetchone()
    both_reading = threading.Barrier(2)

    def nested(outer, inner):
        with st.read(outer):
            both_reading.wait(10)
            with st.read(inner) as con:
                value = con.execute("SELECT 1").fetchone()[0]
            with st.analytics([inner]) as con:
                return value + con.execute("SELECT 1").fetchone()[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [
            pool.submit(nested, "options", "fundamentals"),
            pool.submit(nested, "fundamentals", "options"),
        ]
        assert [p.result() for p in pending] == [2, 2]
    assert st.light_slots.in_use() == 0
    st.release()


def test_light_read_inside_a_heavy_slot_does_not_wait_for_a_light_slot(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path, light_slots=1, lock_timeout=1.0)
    with st._heavy_slot("fundamentals"), st.light_slots.acquire(0):
        with st.read("options") as con:
            assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 10
    # The shared slot is not kept: the next read is admitted normally.
    with st.light_slots.acquire(0), pytest.raises(storage.LockTimeout):
        with st.read("options"):
            pass
    st.release()


def test_nested_slots_remain_bounded_and_unwind_after_failure(tmp_path):
    st = _storage(tmp_path, light_slots=1, heavy_slots=1)

    with st._light_slot(0):
        with pytest.raises(RuntimeError, match="abort"), st._light_slot(0):
            assert st.light_slots.in_use() == 1
            with pytest.raises(storage.LockTimeout), st._light_slot(0):
                pytest.fail("A second unreserved light connection was admitted")
            raise RuntimeError("abort")
        with st._light_slot(0):
            assert st.light_slots.in_use() == 1
        with st.heavy_slots.acquire(0):
            with pytest.raises(storage.LockTimeout), st._heavy_slot("options"):
                pytest.fail("A heavy connection was admitted without its token")
        with st._heavy_slot("options"):
            assert st.heavy_slots.in_use() == 1
    assert st.light_slots.in_use() == st.heavy_slots.in_use() == 0


def test_background_writer_waits_without_holding_any_connection_slot(tmp_path):
    _seed(tmp_path)
    st = _storage(tmp_path, light_slots=1, heavy_slots=1)
    db = st.database("options")
    # Check the schema before holding our own read lock, just as a warm writer would.
    with st.read("options") as con:
        con.execute("SELECT 1").fetchone()
    st.release()

    def write():
        with st.write("options", priority="background") as con:
            con.execute("INSERT INTO t VALUES (777)")
        st.release()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.lock.shared(1):
            writer = pool.submit(write)
            while not db.lock.background_waiting():
                assert not writer.done()
                time.sleep(0.01)
            assert not writer.done()
            with (
                db.lock.shared(0.5),
                st.light_slots.acquire(0.1),
                st.heavy_slots.acquire(0.1),
            ):
                pass
        writer.result()
    with st.read("options") as con:
        assert con.execute("SELECT count(*) FROM t WHERE i=777").fetchone()[0] == 1
    st.release()

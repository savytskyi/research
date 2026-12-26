import hashlib
import sqlite3
import subprocess
import sys

import duckdb

from backend.portability.plugin_copies import MANIFEST, describe


def listing(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else None
        for p in folder.rglob("*")
    }


def crashed_writer(folder):
    """Databases whose last commits are only in the WAL, as after a killed plugin."""
    code = (
        "import duckdb, os, sqlite3, sys\n"
        "s = sqlite3.connect(sys.argv[1] + '/a.db')\n"
        "s.execute('PRAGMA journal_mode=WAL'); s.execute('CREATE TABLE t(x)')\n"
        "s.execute('INSERT INTO t VALUES (1)'); s.commit()\n"
        "d = duckdb.connect(sys.argv[1] + '/b.data')\n"
        "d.execute('CREATE TABLE t(x INTEGER)'); d.execute('CHECKPOINT'); d.execute('INSERT INTO t VALUES (1)')\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", code, str(folder)], check=True)
    (folder / "a.db-shm").unlink()


def test_databases_with_uncommitted_checkpoints_are_checked_without_changing_the_copy(
    tmp_path,
):
    crashed_writer(tmp_path)
    (tmp_path / "state").mkdir()
    (tmp_path / "state/rows.json").write_text("[1]")
    assert (tmp_path / "a.db-wal").stat().st_size
    assert (tmp_path / "b.data.wal").stat().st_size
    before = listing(tmp_path)
    found = describe(tmp_path)
    assert found["problems"] == []
    assert found["files"]["state/rows.json"] == [3, hashlib.sha256(b"[1]").hexdigest()]
    assert set(found["files"]) == {k for k, v in before.items() if v is not None}
    assert listing(tmp_path) == before


def test_clean_wal_database_gains_no_files(tmp_path):
    con = sqlite3.connect(tmp_path / "a.db")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t(x)")
    con.close()
    (tmp_path / MANIFEST).write_text("{}")
    found = describe(tmp_path)
    assert (list(found["files"]), found["problems"]) == (["a.db"], [])
    assert {p.name for p in tmp_path.iterdir()} == {"a.db", MANIFEST}


def test_damaged_databases_and_links_are_problems(tmp_path):
    con = sqlite3.connect(tmp_path / "a.db")
    con.execute("CREATE TABLE t(x)")
    con.executemany("INSERT INTO t VALUES (?)", [("y" * 500,)] * 100)
    con.commit()
    con.close()
    with open(tmp_path / "a.db", "r+b") as handle:
        handle.seek(4096)
        handle.write(b"\xff" * 4096)
    with duckdb.connect(str(tmp_path / "b.duckdb")) as con:
        con.execute("CREATE TABLE t AS SELECT range x FROM range(100000)")
    with open(tmp_path / "b.duckdb", "r+b") as handle:
        handle.truncate(20000)
    (tmp_path / "link").symlink_to(tmp_path)
    problems = describe(tmp_path)["problems"]
    assert sorted(p.split(":")[0] for p in problems) == ["a.db", "b.duckdb", "link"]

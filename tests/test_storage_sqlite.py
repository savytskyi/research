from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from backend.storage import for_root


pytestmark = pytest.mark.integration


@pytest.fixture
def system_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SR_STORAGE_LOCK_TIMEOUT", "2")
    db = for_root(tmp_path).database("system")
    with db.write() as con:
        con.execute("CREATE TABLE snapshot_test (value INTEGER NOT NULL)")
        con.execute("INSERT INTO snapshot_test VALUES (1)")
    return db


def test_read_scope_keeps_its_snapshot_while_a_writer_commits(system_db):
    select = "SELECT value FROM snapshot_test"

    def update():
        with system_db.write() as writer:
            writer.execute("UPDATE snapshot_test SET value = 2")

    with ThreadPoolExecutor(max_workers=1) as executor:
        with system_db.read() as reader:
            assert reader.execute(select).fetchone()[0] == 1
            executor.submit(update).result(timeout=5)

            assert reader.execute(select).fetchone()[0] == 1
            with system_db.read() as nested:
                assert nested is reader
                assert nested.execute(select).fetchone()[0] == 1
            assert reader.execute(select).fetchone()[0] == 1

        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            reader.execute(select)

    with system_db.read() as reader:
        assert reader.execute(select).fetchone()[0] == 2


def test_read_scope_releases_connection_and_snapshot_on_exception(system_db):
    with pytest.raises(ValueError, match="abort read"):
        with system_db.read() as reader:
            with pytest.raises(sqlite3.OperationalError, match="readonly database"):
                reader.execute("UPDATE snapshot_test SET value = 3")
            with system_db.read() as nested:
                assert (
                    nested.execute("SELECT value FROM snapshot_test").fetchone()[0] == 1
                )
                raise ValueError("abort read")

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        reader.execute("SELECT 1")
    with system_db.write() as writer:
        writer.execute("UPDATE snapshot_test SET value = 2")
    with system_db.read() as reader:
        assert reader.execute("SELECT value FROM snapshot_test").fetchone()[0] == 2

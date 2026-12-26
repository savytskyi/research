"""Subprocess worker for the storage concurrency tests (DuckDB file locks are per process, so they must be tested
with real processes). Usage: python tests/storage_worker.py <root> <layout.json|-> <action> [args...]

Prints one JSON line with timings; never touches anything outside <root>.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd  # noqa: E402

import backend.storage as storage  # noqa: E402
from backend.storage import ingest, system  # noqa: E402


def make(root, layout):
    layout = None if layout == "-" else json.load(open(layout))
    overrides = json.loads(os.environ.get("STORAGE_OVERRIDES", "null"))
    return storage.for_root(root, layout=layout, overrides=overrides)


def ensure_table(st, db, table):
    with st.write(db) as con:
        con.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (k BIGINT PRIMARY KEY, v DOUBLE, src VARCHAR)"
        )


def hold(seconds):
    """Stay here for `seconds`, or with "-" say so and stay until the test closes stdin."""
    if seconds == "-":
        print("holding", flush=True)
        sys.stdin.read()
    else:
        time.sleep(float(seconds))


def main():
    root, layout, action, *args = sys.argv[1:]
    st = make(root, layout)
    out = {"pid": os.getpid(), "start": time.time()}
    if (
        action == "hold_write"
    ):  # db table seconds n : write n rows, holding the writer `seconds`
        db, table, seconds, n = args[0], args[1], args[2], int(args[3])
        ensure_table(st, db, table)
        with st.write(db) as con:
            out["locked"] = time.time()
            ingest.upsert(
                con,
                table,
                pd.DataFrame({"k": range(n), "v": [1.0] * n, "src": [db] * n}),
                ["k"],
            )
            if "--announce-lock" in args[4:]:
                print("write locked", flush=True)
            hold(seconds)
    elif action == "write_once":  # db table priority [-] : small time-sensitive write
        db, table, priority = args[0], args[1], args[2]
        ensure_table(st, db, table)
        if "-" in args[3:]:
            hold("-")
        out["requested"] = time.time()
        with st.write(db, priority=priority) as con:
            out["locked"] = time.time()
            out["rows_before"] = con.execute(
                f"SELECT count(*) FROM {table}"
            ).fetchall()[0][0]
            ingest.upsert(
                con,
                table,
                pd.DataFrame({"k": [10**9], "v": [1.0], "src": ["urgent"]}),
                ["k"],
            )
    elif action == "read_count":  # db table
        db, table = args
        with st.read(db) as con:
            out["locked"] = time.time()
            out["count"] = con.execute(f"SELECT count(*) FROM {table}").fetchall()[0][0]
    elif (
        action == "long_read"
    ):  # db table seconds : one read that stays open `seconds` (e.g. research)
        db, table, seconds = args
        with st.read(db) as con:
            out["locked"] = time.time()
            out["count"] = con.execute(f"SELECT count(*) FROM {table}").fetchall()[0][0]
            hold(seconds)
            out["count_end"] = con.execute(f"SELECT count(*) FROM {table}").fetchall()[
                0
            ][0]
    elif (
        action == "long_analytics"
    ):  # dbs(comma) seconds : cross-database analytics held open
        dbs, seconds = args[0].split(","), args[1]
        with st.analytics(dbs) as con:
            out["locked"] = time.time()
            out["counts"] = [
                con.execute(f"SELECT count(*) FROM {d}.main.t").fetchall()[0][0]
                for d in dbs
            ]
            hold(seconds)
    elif action == "write_many":  # db table n : n small commits
        db, table, n = args[0], args[1], int(args[2])
        ensure_table(st, db, table)
        for i in range(n):
            with st.write(db, priority="urgent") as con:
                con.execute(
                    f"INSERT INTO {table} VALUES (?, 1.0, ?)",
                    [2_000_000 + i, "capture"],
                )
            time.sleep(0.05)
        out["lease_opens"] = st.database(db).stats["lease_opens"]
    elif (
        action == "slow_import"
    ):  # db table batches rows_per_batch delay [die_after] : bounded backfill
        # A delay of "-" holds the import once, after its first batch; "inside" holds it in that batch's transaction.
        db, table, batches, size, delay = (
            args[0],
            args[1],
            int(args[2]),
            int(args[3]),
            args[4],
        )
        die_after = int(args[5]) if len(args) > 5 else None
        ensure_table(st, db, table)
        run_id = system.start_run(st, "synthetic", f"{db}.history", db, mode="backfill")
        with st.read(db) as con:
            cp = ingest.get_checkpoint(con, f"{db}.history")
        start = cp.cursor["next"] if cp else 0
        out["resumed_from"] = start

        def produce():
            for b in range(start, batches):
                if delay not in ("-", "inside"):
                    time.sleep(float(delay))
                elif delay == "-" and b == start + 1:
                    hold(delay)
                frame = pd.DataFrame(
                    {
                        "k": range(b * size, (b + 1) * size),
                        "v": [float(b)] * size,
                        "src": ["backfill"] * size,
                    }
                )
                yield {"next": b + 1}, frame
            yield {"next": batches}, None

        def apply(con, frame):
            result = ingest.upsert(con, table, frame, ["k"])
            if delay == "inside" and frame.column("k")[0].as_py() == start * size:
                hold("-")
            return result

        def committed(cursor, result):
            if die_after is not None and cursor and cursor.get("next") == die_after:
                os._exit(
                    17
                )  # simulated crash right after a commit, before the run is finished

        result = ingest.stream(
            st.database(db),
            f"{db}.history",
            produce(),
            apply,
            max_rows=size,
            max_seconds=0,
            run_id=run_id,
            on_commit=committed,
        )
        system.finish_run(
            st, run_id, "success", new_rows=result.inserted, batches=result.batches
        )
        out["batches"] = result.batches
        out["inserted"] = result.inserted
    elif (
        action == "commit_then_die"
    ):  # db table n : n committed transactions on the lease, then SIGKILL-like exit
        db, table, n = args[0], args[1], int(args[2])
        ensure_table(st, db, table)
        for i in range(n):
            with st.write(db) as con:
                con.execute(f"INSERT INTO {table} VALUES (?, 1.0, ?)", [i, "wal"])
        sys.stdout.flush()
        os._exit(9)  # no release, no checkpoint: committed rows are only in the WAL
    elif (
        action == "die_in_transaction"
    ):  # db table : crash with an open, uncommitted transaction
        db, table = args
        ensure_table(st, db, table)
        with st.write(db) as con:
            ingest.upsert(
                con,
                table,
                pd.DataFrame({"k": [-1], "v": [0.0], "src": ["lost"]}),
                ["k"],
            )
            ingest.set_checkpoint(con, f"{db}.lost", {"next": 99})
            sys.stdout.flush()
            os._exit(9)
    else:
        raise SystemExit(f"unknown action {action}")
    out["end"] = time.time()
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()

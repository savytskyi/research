"""Processes of the snapshot-consistency stress test (tests/test_storage_snapshots.py).

    python tests/storage_stress_worker.py <root> writer <writer id> <seconds>
    python tests/storage_stress_worker.py <root> reader <reader id> <seconds> [hold_seconds] [analytics]
    python tests/storage_stress_worker.py <root> migrate

Every observation's value is a function of its identity, so a reader can verify exactly what it sees:
batch b holds rows i = 0 .. n(b)-1 with value(b, i) = b * 1000 + i + 0.25, and table ``batches`` holds
(b, n(b), sum of values) written in the same transaction. A writer appends b to ``<root>/committed.<w>.log``
(fsync) only after the commit returned, so every logged batch must be visible to any snapshot taken later.
Environment STRESS_OVERRIDES (JSON) is passed to storage.for_root as settings overrides.
"""

import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backend.storage as storage  # noqa: E402

DB = "options"
BATCH_SPAN = 1_000_000


def n_rows(b):
    if b % 37 == 0:
        return 30_000  # large batches: optimistic writes, automatic checkpoints
    return 1 + (b * 7919) % 400


def value(b, i):
    return b * 1000 + i + 0.25


def total(b):
    n = n_rows(b)
    return n * (b * 1000 + 0.25) + n * (n - 1) / 2


def make(root):
    overrides = json.loads(os.environ.get("STRESS_OVERRIDES") or "{}")
    return storage.for_root(root, overrides=overrides or None)


def ensure_schema(st):
    with st.write(DB) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS obs (batch BIGINT, i INTEGER, value DOUBLE, PRIMARY KEY (batch, i))"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS batches (batch BIGINT PRIMARY KEY, writer INTEGER, n INTEGER, "
            "total DOUBLE)"
        )


def writer(root, w, seconds):
    st = make(root)
    db = st.database(DB)
    ensure_schema(st)
    with st.read(
        DB
    ) as con:  # resume after a kill: the last committed batch may not be logged
        last = con.execute(
            "SELECT max(batch) FROM batches WHERE writer = ?", [w]
        ).fetchall()[0][0]
    b = (last + 1) if last is not None else w * BATCH_SPAN
    log = open(os.path.join(root, f"committed.{w}.log"), "a")
    rng = random.Random(w * 7 + os.getpid())
    end = time.time() + seconds
    commits = checkpoints = handovers = 0
    while time.time() < end:
        n = n_rows(b)
        with st.write(DB, priority="urgent" if w % 2 else "normal") as con:
            con.execute(
                "INSERT INTO obs SELECT ?::BIGINT, range, ?::BIGINT * 1000 + range + 0.25 FROM range(?)",
                [b, b, n],
            )
            con.execute(
                "INSERT INTO batches (batch, writer, n, total) VALUES (?, ?, ?, ?)",
                [b, w, n, total(b)],
            )
        log.write(f"{b}\n")
        log.flush()
        os.fsync(log.fileno())
        commits += 1
        b += 1
        r = rng.random()
        if r < 0.08:  # explicit checkpoint on the lease connection
            with db._raw_write() as cur:
                cur.execute("FORCE CHECKPOINT" if r < 0.04 else "CHECKPOINT")
            checkpoints += 1
        elif r < 0.16:  # voluntary lease handover (close: checkpoint + unlock)
            db.release()
            handovers += 1
        time.sleep(rng.random() * 0.01)
    print(
        json.dumps(
            {
                "writer": w,
                "commits": commits,
                "checkpoints": checkpoints,
                "handovers": handovers,
                "lease_opens": db.stats["lease_opens"],
            }
        ),
        flush=True,
    )


def committed(root):
    out = set()
    for name in os.listdir(root):
        if name.startswith("committed.") and name.endswith(".log"):
            with open(os.path.join(root, name)) as f:
                out.update(
                    int(line) for line in f.read().split("\n")[:-1] if line
                )  # complete lines only
    return out


def verify(con, prefix, logged, rng, exact_sample):
    """Check one consistent view; returns (problems, summary of the view)."""
    problems = []
    tables = {
        r[0]
        for r in con.execute(
            f"SELECT table_name FROM {prefix}information_schema.tables WHERE table_catalog = current_database()"
            if not prefix
            else f"SELECT table_name FROM information_schema.tables WHERE table_catalog = '{prefix[:-1]}'"
        ).fetchall()
    }
    q = (prefix + "main.") if prefix else ""
    if "batches" not in tables:
        return (
            [] if not logged else [f"{len(logged)} committed batches but no table"]
        ), (0, 0, None)
    meta = {
        b: (n, t)
        for b, n, t in con.execute(f"SELECT batch, n, total FROM {q}batches").fetchall()
    }
    agg = {
        b: (c, s, lo, hi)
        for b, c, s, lo, hi in con.execute(
            f"SELECT batch, count(*), sum(value), min(i), max(i) FROM {q}obs GROUP BY batch"
        ).fetchall()
    }
    missing = logged - set(meta)
    if missing:
        problems.append(
            f"{len(missing)} committed batches missing, e.g. {sorted(missing)[:3]}"
        )
    if set(agg) != set(meta):
        problems.append(f"obs/batches disagree: {sorted(set(agg) ^ set(meta))[:5]}")
    for b, (n, t) in meta.items():
        if n != n_rows(b) or t != total(b):
            problems.append(
                f"batch {b}: header ({n}, {t}) != expected ({n_rows(b)}, {total(b)})"
            )
        got = agg.get(b)
        if got and (got[0] != n or got[1] != t or got[2] != 0 or got[3] != n - 1):
            problems.append(f"batch {b}: rows {got} != ({n}, {t}, 0, {n - 1})")
    if meta and exact_sample:
        sample = rng.sample(sorted(meta), min(exact_sample, len(meta)))
        rows = con.execute(
            f"SELECT batch, i, value FROM {q}obs WHERE batch IN ({','.join(map(str, sample))}) "
            "ORDER BY batch, i"
        ).fetchall()
        bad = [r for r in rows if r[2] != value(r[0], r[1])]
        if bad or len(rows) != sum(n_rows(b) for b in sample):
            problems.append(
                f"exact identities/values differ: {bad[:3]} ({len(rows)} rows)"
            )
    migrated = None
    columns = {
        r[0]
        for r in con.execute(
            f"SELECT column_name FROM information_schema.columns WHERE table_name = 'batches'"
            + (
                f" AND table_catalog = '{prefix[:-1]}'"
                if prefix
                else " AND table_catalog = current_database()"
            )
        ).fetchall()
    }
    if "stress_migration" in tables:
        at = con.execute(f"SELECT batches_at FROM {q}stress_migration").fetchall()[0][0]
        marked = con.execute(
            f"SELECT count(*) FROM {q}batches WHERE note = 'm'"
        ).fetchall()[0][0]
        if "note" not in columns or marked != at:
            problems.append(
                f"migration not atomic: note column {'note' in columns}, marked {marked} != {at}"
            )
        migrated = at
    elif "note" in columns:
        problems.append("migration column visible without its bookkeeping row")
    return problems, (len(meta), sum(c for c, *_ in agg.values()), migrated)


def reader(root, rid, seconds, hold, analytics):
    st = make(root)
    rng = random.Random(rid)
    end = time.time() + seconds
    reads = 0
    problems = []
    views = set()
    max_batches = 0
    while time.time() < end and len(problems) < 10:
        logged = committed(root)  # all committed before this read starts
        if analytics:
            ctx, prefix = st.analytics([DB]), f"{DB}."
        else:
            ctx, prefix = st.read(DB), ""
        with ctx as con:
            found, view = verify(con, prefix, logged, rng, exact_sample=3)
            problems += [f"read {reads}: {p}" for p in found]
            if hold:  # long-running reader: the view must not change under it
                time.sleep(hold)
                again, view2 = verify(con, prefix, set(), rng, exact_sample=0)
                problems += [f"read {reads} (after {hold}s): {p}" for p in again]
                if view2 != view:
                    problems.append(
                        f"read {reads}: view changed while held: {view} -> {view2}"
                    )
        reads += 1
        views.add(view)
        max_batches = max(max_batches, view[0])
    db = st.database(DB)
    print(
        json.dumps(
            {
                "reader": rid,
                "reads": reads,
                "distinct_views": len(views),
                "max_batches": max_batches,
                "problems": problems[:10],
                "clones": db.stats["snapshot_clones"],
                "reuses": db.stats["snapshot_reuses"],
                "clone_ms_max": db.stats["clone_ms_max"],
            }
        ),
        flush=True,
    )


def migrate(root):
    """A schema change (DDL + data) in one transaction, like a migration step."""
    st = make(root)
    with st.write(DB) as con:
        con.execute("ALTER TABLE batches ADD COLUMN note VARCHAR")
        con.execute("UPDATE batches SET note = 'm'")
        at = con.execute("SELECT count(*) FROM batches").fetchall()[0][0]
        con.execute(
            "CREATE TABLE stress_migration AS SELECT ?::BIGINT AS batches_at", [at]
        )
    print(json.dumps({"migrated_batches": at}), flush=True)


def main():
    root, action, *args = sys.argv[1:]
    if action == "writer":
        writer(root, int(args[0]), float(args[1]))
    elif action == "reader":
        reader(
            root,
            int(args[0]),
            float(args[1]),
            float(args[2]) if len(args) > 2 else 0.0,
            len(args) > 3 and args[3] == "analytics",
        )
    elif action == "migrate":
        migrate(root)
    else:
        raise SystemExit(f"unknown action {action}")


if __name__ == "__main__":
    main()

"""Index saved assessments in history order."""

import argparse
import json
from pathlib import Path

from backend.common.paths import ROOT

from . import ledger_store
from .ledger_store import (
    DATABASE as DATABASE,
    SCHEMA as SCHEMA,
    clear as clear,
    connect as connect,
    indexed_ids,
    path as path,
    record,
)


def _rebuild(root, history, *, progress):
    from .history import history as saved_history, snapshot_bytes

    ids = [entry["assessment_id"] for entry in history]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate assessment IDs in saved history")
    rows = {table: [] for table in ledger_store.COLUMNS}
    for seq, entry in enumerate(history):
        aid = entry["assessment_id"]
        sha = entry.get("sha256")
        if not sha:
            raise ValueError(f"Assessment checksum unavailable: {aid}")
        saved = json.loads(snapshot_bytes(root, entry))
        if not isinstance(saved, dict) or saved.get("assessment_id") != aid:
            raise ValueError(f"Assessment ID mismatch: {aid}")
        if not saved.get("as_of"):
            raise ValueError(f"Assessment as_of unavailable: {aid}")
        for table, values in ledger_store.rows_for(saved, sha, seq).items():
            rows[table].extend(values)
        if progress and (seq + 1) % 50 == 0:
            print(f"LEDGER validated {seq + 1}/{len(history)}", flush=True)

    # Read, verify and convert snapshots before taking the research write lock.
    tables = {
        table: ledger_store.table_data(table, rows.pop(table))
        for table in ledger_store.COLUMNS
    }
    with connect(root).write(DATABASE) as con:
        if saved_history(root, con=con) != history:
            raise RuntimeError("Saved assessment history changed during rebuild; retry")
        ledger_store.replace(con, tables)
        _check_order(root, ids)
    return len(ids)


def _check_order(root, ids):
    if indexed_ids(root) != ids:
        raise ValueError(
            "Ledger order differs from the saved assessment history; rebuild with --rebuild"
        )


def catch_up(root, *, rebuild=False, progress=False):
    """Append missing assessments one at a time or atomically replace the full ledger."""
    from backend.analytics.assessment.history import (
        history as saved_history,
        snapshot_bytes,
    )

    root = Path(root)
    history = saved_history(root)
    if rebuild:
        return _rebuild(root, history, progress=progress)
    indexed = set(indexed_ids(root))
    added = 0
    for i, entry in enumerate(history):
        if entry["assessment_id"] in indexed:
            continue
        content = snapshot_bytes(root, entry)
        added += record(root, json.loads(content), entry.get("sha256"), i)
        if progress and added % 50 == 0:
            print(f"LEDGER {i + 1}/{len(history)}", flush=True)
    _check_order(root, [entry["assessment_id"] for entry in history])
    return added


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Recreate the ledger from every saved assessment",
    )
    args = parser.parse_args()
    print(f"indexed {catch_up(ROOT, rebuild=args.rebuild, progress=True)} assessments")

"""Russian-origin rows of the published customs slices, read once per slice revision.

``russian_rows`` is the whole method: it depends only on the slice content. ``current_rows`` keeps its result in
``russian_seaborne.customs_slices`` under the slice id and SHA-256, so a run reads only new and revised slices. Batches
are committed as they finish: an interrupted run continues with the slices still missing. Reading every slice again
(``rebuild``) verifies the stored selection against the files.
"""

import hashlib
import json
from itertools import batched

RUSSIA = ("RU", "RUS", "643")
QUANTITY_UNITS = ("tonnes", "kg", "m3", "bbl")
METHOD = "russian_customs_rows_v1"  # raise when russian_rows changes: every slice is then read again
BATCH = 50


def quantity_slices(index):
    """National quantity slices that can hold Russian trade."""
    return [
        entry
        for entry in index["slices"]
        if entry["unit"] in QUANTITY_UNITS
        and entry.get("district") == "national"
        and (
            entry["reporter"] in RUSSIA or set(entry.get("partners", [])) & set(RUSSIA)
        )
    ]


def russian_rows(folder, entry):
    """Imports of Russian origin and Russia's own reported exports in one slice, after verifying its checksum."""
    file = (folder / entry["file"]).resolve()
    if not file.is_relative_to((folder / "slices").resolve()):
        raise ValueError("Invalid customs slice path")
    content = file.read_bytes()
    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError("Customs slice checksum mismatch")
    return [
        r
        for r in json.loads(content)["rows"]
        if (r.get("origin_country") in RUSSIA and r["flow"] == "imports")
        or (r["reporter"] in RUSSIA and r["flow"] == "exports")
    ]


def slice_key(entry):
    return entry.get("id") or entry["file"], entry["sha256"]


def retire(db, live, now):
    """Mark stored revisions that are not in ``live`` superseded and drop their rows. Returns how many."""
    stored = db.rows(
        "SELECT slice_id, sha256 FROM customs_slices WHERE superseded_at IS NULL"
    )
    gone = [
        (row["slice_id"], row["sha256"])
        for row in stored
        if (row["slice_id"], row["sha256"]) not in live
    ]
    if gone:
        # One statement: a large trade preparation replaces over a thousand revisions, and updating them one by one
        # held the database for eleven minutes.
        with db.write() as con:
            con.execute(
                "UPDATE customs_slices SET superseded_at = ?, selected = NULL "
                "WHERE (slice_id, sha256) IN (SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]))",
                [now, *map(list, zip(*gone))],
            )
    return len(gone)


def current_rows(folder, entries, db, now, rebuild=False):
    """({slice key: selected rows}, counts) for ``entries``, reading only the revisions not stored yet."""
    if rebuild:  # an interrupted rebuild is finished by the next ordinary run
        retire(db, set(), now)
    done = {
        (row["slice_id"], row["sha256"]): json.loads(row["selected"])
        for row in db.rows(
            "SELECT slice_id, sha256, selected FROM customs_slices WHERE superseded_at IS NULL AND method = ?",
            [METHOD],
        )
    }
    pending = [entry for entry in entries if slice_key(entry) not in done]
    for batch in batched(pending, BATCH):
        found = {slice_key(entry): russian_rows(folder, entry) for entry in batch}
        with db.write() as con:
            con.executemany(
                "INSERT OR REPLACE INTO customs_slices VALUES (?, ?, ?, ?, ?, ?, NULL)",
                [
                    [*key, METHOD, len(rows), json.dumps(rows), now]
                    for key, rows in found.items()
                ],
            )
        done.update(found)
    live = {slice_key(entry) for entry in entries}
    superseded = retire(db, live, now)
    counts = dict(
        customs_slices=len(entries),
        customs_slices_read=len(pending),
        customs_slices_reused=len(entries) - len(pending),
        customs_revisions_superseded=superseded,
    )
    return {key: done[key] for key in live}, counts

"""Immutable, serialized assessment publication and complete semantic change logs.

Saved assessments are rows of research.duckdb assessment_store.assessments (with their snapshot in the assessment
store, assessment/storage.py), published in one transaction with their ledger rows. The former
data/derived/oil_market/history.json and current.json are no longer written; a legacy history.json is still read
and listed first."""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from backend.analytics.assessment.storage import DATABASE, SCHEMA, shared


def encode(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def changes_since(previous, current):
    if previous is None:
        return []
    changes = []

    def compare(area, before, after, input_name=None):
        if before == after:
            return
        record = dict(dimension=area, before=before, after=after)
        if input_name is not None:
            record["input"] = input_name
            record["revision_changed"] = any(
                (before or {}).get(k) != (after or {}).get(k)
                for k in ("input_sha256", "denominator_sha256")
            )
        changes.append(record)

    # Fetch timestamps and warnings remain in each snapshot but are not market changes.
    evidence_fields = (
        "current",
        "period",
        "reported_period",
        "recent_change",
        "recent_pct",
        "percentile",
        "percentile_sample",
        "coverage",
        "freshness",
        "eligible",
        "direction",
        "reason",
        "trend_conflict",
        "family",
        "role",
        "rule",
        "sync_status",
        "cached_fallback",
        "partial_cohort",
        "cohort_coverage",
        "countries",
        "conversion",
        "input_sha256",
        "denominator_sha256",
        "label",
    )
    summary_fields = (
        "direction",
        "state",
        "confidence",
        "completeness",
        "eligible_families",
        "expected_families",
        "family_votes",
        "supporting",
        "contradictory",
        "freshness",
        "relationship",
        "conflicts",
        "regime",
        "drivers",
        "missing_evidence",
    )
    areas = set(previous.get("dimensions", {})) | set(current.get("dimensions", {}))
    for area in sorted(areas | {"market_confirmation"}):
        old = (
            previous.get(area, {})
            if area == "market_confirmation"
            else previous.get("dimensions", {}).get(area, {})
        )
        new = (
            current.get(area, {})
            if area == "market_confirmation"
            else current.get("dimensions", {}).get(area, {})
        )
        compare(
            area,
            {k: old.get(k) for k in summary_fields},
            {k: new.get(k) for k in summary_fields},
        )
        compare(
            area + " detail",
            old.get("additional_evidence_count"),
            new.get("additional_evidence_count"),
        )
        compare(
            area + " detail revisions",
            previous.get("input_hashes", {}).get("detail/" + area),
            current.get("input_hashes", {}).get("detail/" + area),
        )
        old_rows = {r["id"]: r for r in old.get("evidence", [])}
        new_rows = {r["id"]: r for r in new.get("evidence", [])}
        for key in sorted(set(old_rows) | set(new_rows)):
            a, b = old_rows.get(key), new_rows.get(key)
            compare(
                area,
                {k: a.get(k) for k in evidence_fields} if a else None,
                {k: b.get(k) for k in evidence_fields} if b else None,
                (b or a).get("title", key),
            )
    old_context = {r["source"]: r for r in previous.get("supplemental", [])}
    new_context = {r["source"]: r for r in current.get("supplemental", [])}
    for key in sorted(set(old_context) | set(new_context)):
        compare("context", old_context.get(key), new_context.get(key), key)
    compare(
        "overall",
        {k: previous.get("overall", {}).get(k) for k in summary_fields},
        {k: current.get("overall", {}).get(k) for k in summary_fields},
    )
    compare(
        "forecast_analysis",
        previous.get("forecast_analysis"),
        current.get("forecast_analysis"),
    )
    compare(
        "input_policy",
        previous.get("input_hashes", {}).get("policy"),
        current.get("input_hashes", {}).get("policy"),
    )
    compare(
        "methodology",
        {
            "version": previous.get("methodology_version"),
            "rules": previous.get("rules"),
        },
        {"version": current.get("methodology_version"), "rules": current.get("rules")},
    )
    return changes


@contextmanager
def publication_lock(output):
    """Serializes publishers (several assessment processes); the database transaction makes each publication atomic."""
    import fcntl

    output.mkdir(parents=True, exist_ok=True)
    with (output / ".publish.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


HISTORY_COLUMNS = (
    "seq",
    "assessment_id",
    "sha256",
    "as_of",
    "direction",
    "confidence",
    "evidence_id",
    "previous_assessment_id",
    "energy_generation",
    "published_at",
)


def legacy_history(root):
    """Entries of the legacy data/derived/oil_market/history.json (assessments saved before 2026-12-08); [] if none."""
    path = Path(root) / "data/derived/oil_market/history.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return []


def history(root, *, con=None):
    """Every saved assessment in publication order: the legacy history.json entries, then assessment_store.assessments.
    Each entry has assessment_id, as_of, direction, confidence and sha256 (the snapshot; None for v1 legacy files)."""
    import duckdb

    entries = legacy_history(root)
    sql = f"SELECT {', '.join(HISTORY_COLUMNS)} FROM {SCHEMA}.assessments ORDER BY seq"
    try:
        if con is not None:
            rows = con.execute(sql).fetchall()
        else:
            import backend.storage as storage

            with storage.for_root(root).read(DATABASE) as read:
                rows = read.execute(sql).fetchall()
    except duckdb.CatalogException:
        rows = []  # assessment_store not created yet
    return entries + [dict(zip(HISTORY_COLUMNS, r)) for r in rows]


def latest(root):
    entries = history(root)
    return entries[-1] if entries else None


def publish(root, result):
    """Save ``result`` unless it equals the latest assessment's evidence: buffered evidence is committed in bounded
    batches, then the assessment row and its ledger rows in one transaction (all or nothing). Retrying after any
    failure is safe: content-addressed rows are only inserted once, and an unpublished run leaves no assessment."""
    import backend.storage as storage
    from datetime import datetime, timezone
    from backend.analytics.assessment import ledger_store

    root = Path(root)
    store = shared(root)
    output = root / "data/derived/oil_market"
    with publication_lock(output):
        entries = history(root)
        previous = json.loads(snapshot_bytes(root, entries[-1])) if entries else None
        evidence_id = digest(result)
        if previous and previous.get("evidence_id") == evidence_id:
            store.flush()  # nothing new to publish; keep what this run froze (content addressed, harmless)
            return previous
        saved = dict(
            result,
            evidence_id=evidence_id,
            previous_assessment_id=previous.get("assessment_id") if previous else None,
            changes=changes_since(previous, result),
        )
        # Include ancestry: A -> B -> A creates a new event without overwriting A.
        identity = digest(saved)
        saved["assessment_id"] = identity
        payload = encode(saved)
        legacy = output / f"{identity}.json"
        if legacy.exists() and legacy.read_bytes() != payload:
            raise ValueError("Refusing to overwrite an immutable assessment")
        sha = store.put_bytes(payload)
        store.flush()  # bounded transactions; the publication below then stays small
        generation = (
            (saved.get("provenance") or {}).get("energy_marker", {}).get("generation")
        )
        with storage.for_root(root).write(DATABASE, mark="assessment") as con:
            store.flush(con)
            current = history(root, con=con)
            if any(e["assessment_id"] == identity for e in current):
                return saved
            if (current[-1]["assessment_id"] if current else None) != saved[
                "previous_assessment_id"
            ]:
                raise RuntimeError(
                    "Another assessment was published meanwhile; run again"
                )
            seq = len(current)
            row = dict(
                seq=seq,
                assessment_id=identity,
                sha256=sha,
                as_of=saved["as_of"],
                direction=saved["overall"]["direction"],
                confidence=saved["overall"]["confidence"],
                evidence_id=evidence_id,
                previous_assessment_id=saved["previous_assessment_id"],
                energy_generation=generation,
                published_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            con.execute(
                f"INSERT INTO {SCHEMA}.assessments ({', '.join(HISTORY_COLUMNS)}) VALUES ({', '.join('?' * len(HISTORY_COLUMNS))})",
                [row[c] for c in HISTORY_COLUMNS],
            )
            ledger_store.record(root, saved, sha, seq, db=con)
        # The caller now frees gigabytes of evidence, and until that ends no other thread can return the idle lock.
        storage.for_root(root).database(DATABASE).release()
        return saved


def snapshot_bytes(root, entry):
    """Exact, verified bytes of a saved assessment (database store, legacy compact store, else legacy file)."""
    legacy = Path(root) / "data/derived/oil_market" / f"{entry['assessment_id']}.json"
    if not entry.get("sha256"):
        return legacy.read_bytes()
    return shared(root).get_bytes(entry["sha256"], legacy=legacy)

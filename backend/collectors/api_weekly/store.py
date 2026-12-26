"""Observations of API weekly inventory changes and their cross-source reconciliation.

Tables live in fundamentals.duckdb (storage layer, docs/storage.md) next to the api_weekly events they feed, so an
observation and the event expectation it sets commit in one transaction. DDL: storage/schema/fundamentals/api_weekly/
(formerly created here inside data/events/events.sqlite3; that file is never read).

  api_observations   append-only: one row per value a person entered from one source. A later entry from the
                     same source for the same week/metric/kind supersedes the earlier one (a revision); the
                     earlier row stays. Rejection only stamps rejected_at/rejected_reason; nothing is deleted.

Reconciliation per (week, metric) of kind 'actual', over each source's latest non-rejected entry:

  missing      no entry
  unverified   one secondary source (news, economic calendar); shown as "Reported / unverified"
  verified     a primary source (the API bulletin itself, e.g. via a licensed terminal), or two or more
               sources, all agreeing within half the coarser precision as written (api_weekly.parse.agree)
  conflict     any two current entries disagree. No value is chosen; reject the wrong entry to resolve it.

Consensus entries (kind 'consensus') are reconciled the same way, except that disagreement is labelled
'divergent': different polls legitimately differ.
"""

from datetime import timezone

from .parse import agree

SOURCE_LIMIT, NOTE_LIMIT, URL_LIMIT = 80, 300, 500


def iso(moment):
    return (
        None
        if moment is None
        else moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _clean(text, limit, field, required=False):
    value = None if text is None else str(text).strip() or None
    if required and not value:
        raise ValueError(f"{field} is required")
    if value and len(value) > limit:
        raise ValueError(f"{field} is limited to {limit} characters")
    return value


def add(
    db,
    *,
    week,
    metric,
    kind,
    value,
    precision,
    raw_input,
    source,
    source_kind,
    source_url,
    released_at,
    retrieved_at,
    entered_at,
    entry_method,
    note=None,
):
    """Append one observation. Returns ('added' | 'revision' | 'duplicate', row id).

    A duplicate (the same source's current entry already holds this value) is not stored again, so
    re-importing a file is harmless.
    """
    source = _clean(source, SOURCE_LIMIT, "source", required=True)
    source_url = _clean(source_url, URL_LIMIT, "source_url")
    if source_url and not source_url.startswith(("https://", "http://")):
        raise ValueError("source_url must be an http(s) URL")
    note = _clean(note, NOTE_LIMIT, "note")
    if source_kind not in ("primary", "secondary"):
        raise ValueError("source_kind must be primary or secondary")
    current = db.execute(
        "SELECT id, value, precision_mb FROM api_observations WHERE reference_period=? AND metric=? AND kind=? "
        "AND source=? AND rejected_at IS NULL ORDER BY id DESC LIMIT 1",
        (week, metric, kind, source),
    ).fetchone()
    if (
        current is not None
        and abs(current["value"] - value) < 1e-9
        and abs(current["precision_mb"] - precision) < 1e-12
    ):
        return "duplicate", current["id"]
    row_id = db.execute(
        "INSERT INTO api_observations (reference_period, metric, kind, value, precision_mb, raw_input, source, source_kind,"
        " source_url, released_at, retrieved_at, entered_at, entry_method, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " RETURNING id",
        (
            week,
            metric,
            kind,
            value,
            precision,
            raw_input,
            source,
            source_kind,
            source_url,
            iso(released_at),
            iso(retrieved_at),
            iso(entered_at),
            entry_method,
            note,
        ),
    ).fetchone()[0]
    return ("revision" if current is not None else "added"), row_id


def reject(db, row_id, reason, now):
    reason = _clean(reason, NOTE_LIMIT, "reason", required=True)
    row = db.execute(
        "SELECT rejected_at FROM api_observations WHERE id=?", (row_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"observation {row_id} not found")
    if row["rejected_at"]:
        raise ValueError(f"observation {row_id} is already rejected")
    db.execute(
        "UPDATE api_observations SET rejected_at=?, rejected_reason=? WHERE id=?",
        (iso(now), reason, row_id),
    )


def observations(db, weeks=None):
    query = "SELECT * FROM api_observations"
    params = ()
    if weeks is not None:
        weeks = sorted(weeks)
        if not weeks:
            return []
        query += f" WHERE reference_period IN ({','.join('?' * len(weeks))})"
        params = tuple(weeks)
    return [dict(r) for r in db.execute(query + " ORDER BY id", params)]


def weeks(db):
    return [
        r[0]
        for r in db.execute(
            "SELECT DISTINCT reference_period FROM api_observations ORDER BY reference_period"
        )
    ]


def reconcile(rows, kind="actual"):
    """Status and value of one (week, metric) from its observation rows (any order).

    Returns {status, value, precision, sources, current, superseded, rejected, revised}.
    """
    rows = sorted((r for r in rows if r["kind"] == kind), key=lambda r: r["id"])
    live = [r for r in rows if not r["rejected_at"]]
    latest = {}
    for row in live:
        latest[row["source"]] = row
    current = list(latest.values())
    current_ids = {r["id"] for r in current}
    superseded = [r for r in live if r["id"] not in current_ids]
    result = dict(
        status="missing",
        value=None,
        precision=None,
        sources=[r["source"] for r in current],
        current=current,
        superseded=superseded,
        rejected=[r for r in rows if r["rejected_at"]],
        revised=any(
            abs(s["value"] - latest[s["source"]]["value"]) > 1e-9 for s in superseded
        ),
    )
    if not current:
        return result
    figures = [(r["value"], r["precision_mb"]) for r in current]
    consistent = all(
        agree(a, b) for i, a in enumerate(figures) for b in figures[i + 1 :]
    )
    if not consistent:
        result["status"] = "divergent" if kind == "consensus" else "conflict"
        return result
    # All current figures agree; report the most precise one (ties: primary first, then the earliest entry).
    best = min(
        current,
        key=lambda r: (r["precision_mb"], r["source_kind"] != "primary", r["id"]),
    )
    result.update(value=best["value"], precision=best["precision_mb"])
    if kind == "consensus":
        result["status"] = "consensus"
    elif any(r["source_kind"] == "primary" for r in current) or len(current) >= 2:
        result["status"] = "verified"
    else:
        result["status"] = "unverified"
    return result


def by_week_metric(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault((row["reference_period"], row["metric"]), []).append(row)
    return grouped

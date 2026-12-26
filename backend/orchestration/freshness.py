"""Per-source freshness shown under every chart: last data change, data through, publication calendar.

Composes calendars that already exist; it adds no schedule of its own:

  data through     the source's probe (orchestration/source_status.py), else its providers' latest observation;
                   a source whose probe is a run time (IBKR: last check, last success) names its market-data
                   observation date in `through` instead (observed_through), so check times never read as data
  last updated     when values were last inserted or revised, not when a sync last ran:
                     energy catalog sources   sync_runs rows with inserted/revised > 0 (dataset energy.catalog)
                     every other source       the first report in which the source's data fingerprint (probe value,
                                              probed file content, provider record counts, `changes` content
                                              digests) differed from the previous report; unknown until a change is seen
  revision         a counter raised each time `last updated` moves: the source's data-change revision, which chart
                   change indicators compare (frontend/src/lib/changeIndicators.ts)
  changes          what each revision changed, the last CHANGE_LOG of them, read by the change dots' summaries;
                   built only from metadata the detection already has (see "what changed" below)
  publication      the publisher's calendar, named by `publication.calendar` in config/data_sources.json:
                     schedule    the source's own `schedule` rule is the publisher's release time
                     jodi        official IEF update dates (config/jodi_release_calendar.json, jodi/vintages.py)
                     catalyst    a monthly report's estimate from its stored releases (events/catalysts/schedule.py)
                   without one, the publication dates are unknown; the `schedule` rule is then only
                   our collection check and is reported as such (schedule.cycle / schedule.next_release).
"""

from datetime import date, datetime, timezone
from fnmatch import fnmatch
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import backend.storage as storage

from backend.storage.path_io import data_digest, data_exists, data_stamp
from backend.orchestration import schedule as rules

CATALOG_DATASET = "energy.catalog"  # routed by config/storage.json (formerly data/energy/catalog.sqlite3)
# `changes` entries of kind 'sql' that still name a former SQLite file: the database now holding those tables.
LEGACY_SQL_DATABASES = {
    "data/options/options.sqlite3": lambda query: (
        "ibkr" if "futures_" in query else "options"
    )
}
DB_ERRORS = (duckdb.Error, storage.StorageError, storage.LockTimeout)
CATALYSTS = "config/catalysts.json"
_memo = {}


def _iso(value):
    return (
        value.astimezone(timezone.utc).isoformat(timespec="seconds") if value else None
    )


def _stat(path):
    """Change token of a file (mtime, size) or tabular dataset (revision); None when absent."""
    try:
        stamp = data_stamp(path)
    except OSError:
        return None
    return None if stamp == "-" else stamp


def _memoized(key, paths, loader):
    """loader() memoized on the stats of ``paths``."""
    stamp = tuple(_stat(path) for path in paths)
    hit = _memo.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    value = loader()
    _memo[key] = (stamp, value)
    return value


# ---------------------------------------------------------------------------- last data change
def _database(root, name):
    """(Storage, Database) of ``root``; the database file may not exist yet."""
    st = storage.for_root(root)
    return st, st.database(name)


def _stamp_paths(db):
    return (db.path, Path(f"{db.path}.wal"), Path(f"{db.path}-wal"))


def catalog_changes(root):
    """{(source, dataset): latest finished_at of an ok run that inserted or revised values}."""
    st = storage.for_root(root)
    db = st.database_for(CATALOG_DATASET)
    if not db.path.exists():
        return {}

    def load():
        try:
            with db.read() as con:
                rows = con.execute(
                    "SELECT source, dataset, arg_max(finished_at, TRY_CAST(finished_at AS TIMESTAMPTZ)) "
                    "FROM sync_runs WHERE status='ok' "
                    "AND (inserted > 0 OR revised > 0) GROUP BY source, dataset"
                ).fetchall()
        except DB_ERRORS:
            return {}
        return {(source, dataset): at for source, dataset, at in rows if at}

    return _memoized(("catalog", str(db.path)), _stamp_paths(db), load)


def catalog_updated(source, changes):
    """Latest catalog value change of the source's catalog names (optionally only `catalog_datasets`)."""
    names = set(source.get("catalog") or ())
    pattern = source.get("catalog_datasets")
    times = [
        at
        for (name, dataset), at in changes.items()
        if name in names and (not pattern or fnmatch(dataset, pattern))
    ]
    return max(times, key=_parse) if times else None


def _file_digest(path):
    """Content digest of a file, or of a tabular dataset's canonical rendering (lib.common.data_digest)."""
    return (
        _memoized(("file", str(path)), (path,), lambda: data_digest(path)[:16])
        if data_exists(path)
        else None
    )


def _canonical(value, ignore):
    """``value`` without the keys in ``ignore`` at any depth (run times that change on every sync)."""
    if isinstance(value, dict):
        return {
            key: _canonical(item, ignore)
            for key, item in value.items()
            if key not in ignore
        }
    if isinstance(value, list):
        return [_canonical(item, ignore) for item in value]
    return value


def _hashes(value, out):
    """Every ``sha256`` value in a manifest / current-version pointer, in document order."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "sha256" and isinstance(item, str):
                out.append(item)
            else:
                _hashes(item, out)
    elif isinstance(value, list):
        for item in value:
            _hashes(item, out)
    return out


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def content_digest(root, spec):
    """Digest of a source's stored content per one `changes` entry of config/data_sources.json; None if absent.

      file     raw bytes of ``path``
      sha256   the content hashes a manifest / current.json pointer lists (a new version directory holding
               identical files is not a change); with ``files``, only those keys of its ``files`` map (the
               observation ledger, not the coverage / indicator files stamped with each run's time); with
               ``under``, only the hashes under those top-level keys (pricing: the daily ``series``, not the
               ``curves`` rebuilt from live IBKR quotes every 15 minutes, which ibkr_futures covers)
      json    ``path`` as canonical JSON without the ``ignore`` keys (fetched_at, checked_at, ...)
      names    file names matching ``glob`` (content-addressed snapshots: a new name is new content)
      sql      the rows ``query`` returns from storage database ``database`` (row counts, revision counters); a
               former SQLite ``path`` is mapped through LEGACY_SQL_DATABASES (the old file is never opened)

    Files are re-read only when their mtime or size changes, so an unchanged source costs a stat.
    """
    kind = spec["kind"]
    if kind == "names":
        names = sorted(item.name for item in Path(root).glob(spec["glob"]))
        return _digest(names) if names else None
    if kind == "sql":
        name = spec.get("database")
        if not name:
            legacy = LEGACY_SQL_DATABASES.get(spec.get("path"))
            if legacy is None:
                raise ValueError(
                    f"changes kind 'sql' needs a storage database, not the file {spec.get('path')!r}"
                )
            name = legacy(spec["query"])
        st, db = _database(root, name)
        if not db.path.exists():
            return None

        def query():
            with db.read() as con:
                return _digest(
                    [tuple(row) for row in con.execute(spec["query"]).fetchall()]
                )

        return _memoized(("sql", str(db.path), spec["query"]), _stamp_paths(db), query)
    path = Path(root) / spec["path"]
    if not data_exists(path):
        return None
    if kind == "file":
        return _file_digest(path)
    if kind in ("sha256", "json"):
        ignore = frozenset(spec.get("ignore") or ())
        only = tuple(spec.get("files") or ())
        under = tuple(spec.get("under") or ())

        def load():
            data = json.loads(path.read_text(encoding="utf-8"))
            if kind == "json":
                return _digest(_canonical(data, ignore))
            if only:
                files = data.get("files") or {}
                data = [files.get(name) for name in only]
            if under:
                data = [data.get(key) for key in under]
            return _digest(_hashes(data, []))

        return _memoized((kind, str(path), ignore, only, under), (path,), load)
    raise ValueError(f"unknown changes kind {kind!r}")


def fingerprint(root, source, latest, providers):
    """{component: value} that changes when the source's data changes (None components are unknown)."""
    spec = source.get("probe") or {"kind": "provider"}
    # A source scoped to some catalog datasets (`catalog_datasets`) shares its provider with another source (EIA
    # weekly and EIA petroleum): the provider's counts and latest observation move with the other source's data,
    # so only its scoped catalog runs and its own files count.
    scoped = bool(source.get("catalog_datasets"))
    # A JSON probe holds a run time (last check, last success) unless it declares an observation;
    # neither it nor the state file it lives in changes only when data does.
    parts = {}
    if (spec["kind"] != "json" or spec.get("observation")) and not (
        scoped and spec["kind"] == "provider"
    ):
        parts["latest"] = latest
    if spec["kind"] == "csv":
        parts["file"] = _file_digest(Path(root) / spec["path"])
    for name in () if scoped else source.get("providers") or ():
        row = providers.get(name)
        if row and row.get("record_count") is not None:
            parts[f"provider:{name}"] = (
                f"{row.get('record_count')}|{row.get('latest_observation')}|{row.get('last')}"
            )
    for spec in source.get("changes") or ():
        try:
            digest = content_digest(root, spec)
        except (
            OSError,
            ValueError,
            *DB_ERRORS,
        ):  # mid-write or locked: unknown this time, not a change
            digest = None
        parts[f"content:{spec.get('path') or spec.get('glob')}"] = digest
    return parts


def changed(previous, current):
    """A known component differs. Components that appear or vanish (a provider missing from a
    half-built health report) are not changes."""
    return any(
        key in previous
        and previous[key] is not None
        and value is not None
        and previous[key] != value
        for key, value in current.items()
    )


# ---------------------------------------------------------------------------- what changed
# Each revision gets one log entry: {revision, at, through: {from, to} | None, items: [{kind, count?, from?, to?}]}.
#   report        a new publisher release: data through advanced on a source with a publisher calendar, or a
#                 /catalysts calendar recorded a new released report
#   observations  values for periods after the series' previous latest
#   backfill      values added for periods before a series' previous latest
#   added         values added whose periods were not classified (a catalog run too large to read row by row)
#   revision      stored values replaced (historical corrections), or content that changed without new periods
#   change        a change was detected but its kind is not known
# Energy catalog sources use their sync_runs rows (inserted / revised) and the observation_revisions rows those runs
# wrote, located by id (point lookups, never a table scan); other sources compare the previous report's fingerprint.
CHANGE_LOG = 30
RUN_LIMIT = 200  # catalog runs summarized for one change
ROW_BUDGET = 20_000  # revision rows classified per change; runs beyond it keep the sync_runs counts only


def _run_bounds(db, run, top):
    """[first, end) ids of observation_revisions written by ``run``, assuming ids grow with run ids (checked by the caller)."""

    def first_at_least(target):
        lo, hi = 1, top + 1
        while lo < hi:
            mid = (lo + hi) // 2
            found = db.execute(
                "SELECT run_id FROM observation_revisions WHERE id >= ? ORDER BY id LIMIT 1",
                (mid,),
            ).fetchall()
            row = found[0] if found else None
            if row is None or row[0] >= target:
                hi = mid
            else:
                lo = mid + 1
        return lo

    return first_at_least(run), first_at_least(run + 1)


def _span(target, period):
    target["count"] = target.get("count", 0) + 1
    if period:
        target["from"] = min(target.get("from") or period, period)
        target["to"] = max(target.get("to") or period, period)


def _classify_run(db, run, expected, top, budget):
    """{'observations'|'backfill'|'revision': {count, from, to}} for one run, or None when its rows cannot be
    located exactly (their count must equal the run's inserted + revised) or are too many."""
    if not expected or expected > budget:
        return None
    first, end = _run_bounds(db, run, top)
    if end - first > budget * 2:
        return None
    rows = db.execute(
        "SELECT series_id, period, supersedes IS NOT NULL FROM observation_revisions "
        "WHERE id >= ? AND id < ? AND run_id = ?",
        (first, end, run),
    ).fetchall()
    if len(rows) != expected:
        return None
    prior = {}
    out = {}
    for series, period, replaced in rows:
        if replaced:
            _span(out.setdefault("revision", {}), period)
            continue
        if series not in prior:
            found = db.execute(
                "SELECT period FROM observation_revisions WHERE series_id = ? AND id < ? "
                "ORDER BY period DESC LIMIT 1",
                (series, first),
            ).fetchall()
            row = found[0] if found else None
            prior[series] = row[0] if row else None
        kind = (
            "backfill"
            if prior[series] is not None and period <= prior[series]
            else "observations"
        )
        _span(out.setdefault(kind, {}), period)
    return out


def catalog_items(root, source, after):
    """Items for the source's catalog runs that stored values after ``after``, plus their datasets."""
    names = set(source.get("catalog") or ())
    db = storage.for_root(root).database_for(CATALOG_DATASET)
    if not names or not after or not db.path.exists():
        return [], []
    pattern = source.get("catalog_datasets")
    totals, datasets = {}, []
    try:
        with db.read() as con:
            runs = [
                row
                for row in con.execute(
                    "SELECT id, source, dataset, inserted, revised FROM sync_runs WHERE status='ok' "
                    "AND (inserted > 0 OR revised > 0) AND finished_at > ? ORDER BY id DESC",
                    (after,),
                ).fetchall()
                if row[1] in names and (not pattern or fnmatch(row[2], pattern))
            ][:RUN_LIMIT]
            top = (
                con.execute("SELECT MAX(id) FROM observation_revisions").fetchall()[0][
                    0
                ]
                or 0
            )
            budget = ROW_BUDGET
            for run, _, dataset, inserted, revised in runs:
                if dataset not in datasets:
                    datasets.append(dataset)
                rows = (inserted or 0) + (revised or 0)
                exact = _classify_run(con, run, rows, top, budget)
                if exact is not None:
                    budget -= rows
                if exact is None:  # counts without periods
                    exact = {
                        kind: {"count": count}
                        for kind, count in (("added", inserted), ("revision", revised))
                        if count
                    }
                for kind, part in exact.items():
                    total = totals.setdefault(kind, {"count": 0, "periods": []})
                    total["count"] += part["count"]
                    # A range is shown only when every run of that kind located its rows.
                    total["periods"].append(
                        (part["from"], part["to"]) if part.get("from") else None
                    )
    except DB_ERRORS:
        return [], []
    items = []
    for kind in ("observations", "backfill", "added", "revision"):
        if kind in totals:
            total = totals[kind]
            item = {"kind": kind, "count": total["count"]}
            if None not in total["periods"]:
                item["from"] = min(first for first, _ in total["periods"])
                item["to"] = max(last for _, last in total["periods"])
            items.append(item)
    return items, datasets


def _later(new, old):
    return new is not None and old is not None and str(new) > str(old)


def fingerprint_items(stored, parts):
    """Items from the difference between two fingerprints (non-catalog sources)."""
    items = []
    added = backfilled = 0
    for key, value in parts.items():
        if (
            not key.startswith("provider:")
            or value is None
            or stored.get(key) in (None, value)
        ):
            continue
        try:
            old_count, old_latest, _ = str(stored[key]).split("|", 2)
            new_count, new_latest, _ = str(value).split("|", 2)
            delta = int(new_count) - int(old_count)
        except ValueError:
            continue
        if delta > 0 and _later(new_latest, old_latest):
            added += delta
        elif delta > 0:
            backfilled += delta
    if added:
        items.append({"kind": "observations", "count": added})
    if backfilled:
        items.append({"kind": "backfill", "count": backfilled})
    return items


def change_entry(root, source, revision, at, previous, parts, through):
    """The log entry for a new revision, from metadata already gathered for its detection."""
    stored = previous.get("fingerprint") or {}
    old_through = previous.get("data_through")
    advanced = _later(through, old_through) or _later(
        parts.get("latest"), stored.get("latest")
    )
    calendar = (source.get("publication") or {}).get("calendar")
    released = (previous.get("publication") or {}).get("last_expected")
    items = []
    if calendar == "catalyst":
        current = publication(root, source, _parse(at))
        if (
            current.get("last_basis") == "released"
            and current.get("last_expected")
            and current.get("last_expected") != released
        ):
            items.append({"kind": "report", "released": current["last_expected"]})
    elif calendar and advanced:
        items.append({"kind": "report"})
    catalog, datasets = catalog_items(
        root, source, previous.get("catalog_seen") or previous.get("last_updated")
    )
    if catalog:
        items += catalog
    else:
        # Fingerprints cannot place added records in time: within a new report they are its content, not a backfill.
        reported = any(item["kind"] == "report" for item in items)
        items += [
            item
            for item in fingerprint_items(stored, parts)
            if not (reported and item["kind"] == "backfill")
        ]
    if not catalog and not any(
        item["kind"] in ("observations", "backfill", "added") for item in items
    ):
        # Only the probed CSV, whose latest period did not move, reads as a revision of history. A `changes` digest
        # (event ledgers, snapshots, bar counts) moves for new records as well as corrections, and the new records'
        # dates often reach data_through only in a later report: "Data updated" (kind `change`) is all it can say.
        content = parts.get("file") is not None and stored.get("file") not in (
            None,
            parts["file"],
        )
        if advanced and not items:
            items.append({"kind": "observations"})
        elif content and not advanced and not items:
            items.append({"kind": "revision"})
    if not items:
        items.append({"kind": "change"})
    entry = {
        "revision": revision,
        "at": at,
        "items": items,
        "through": {"from": old_through, "to": through}
        if _later(through, old_through)
        else None,
    }
    if datasets:
        entry["datasets"] = datasets[:8]
        if len(datasets) > 8:
            entry["more_datasets"] = len(datasets) - 8
    return entry


# ---------------------------------------------------------------------------- publication calendars
def _around(instants, now):
    past = [moment for moment in instants if moment <= now]
    future = [moment for moment in instants if moment > now]
    return (past[-1] if past else None), (future[0] if future else None)


def _jodi(root, now):
    from backend.collectors.jodi.vintages import load_calendar

    def load():
        out = []
        for row in load_calendar(root):
            zone = ZoneInfo(row.get("timezone") or "UTC")
            clock = datetime.strptime(row.get("time") or "00:00", "%H:%M").time()
            out.append(
                datetime.combine(
                    date.fromisoformat(row["scheduled"]), clock, zone
                ).astimezone(timezone.utc)
            )
        return sorted(out)

    path = Path(root) / "config/jodi_release_calendar.json"
    last, nxt = _around(_memoized("jodi", (path,), load), now)
    return dict(
        last_expected=_iso(last),
        next_expected=_iso(nxt),
        time_known=True,
        approximate=False,
        basis="Official IEF JODI-Oil update schedule",
    )


def _catalyst(root, type_name, now):
    """Monthly report dates estimated from stored releases, exactly as the /catalysts calendar does."""
    from backend.analytics.events.catalysts import schedule as catalysts

    config = Path(root) / CATALYSTS
    cfgs = _memoized(
        "catalysts", (config,), lambda: json.loads(config.read_text(encoding="utf-8"))
    )
    cfg = cfgs["types"][type_name]
    index_path = Path(root) / cfg["index"]
    index = _memoized(
        ("index", type_name), (index_path,), lambda: catalysts.load_index(root, cfg)
    )
    history = catalysts.releases(index)
    latest = (index or {}).get("latest")
    estimate = catalysts.monthly_estimate(history, latest)
    manual = catalysts.manual_entries(cfgs["types"], cfgs.get("manual_events"))
    zone = ZoneInfo(cfg.get("publisher_timezone", "UTC"))
    today = now.astimezone(zone).date()
    note = None
    last = (history[-1][1], "released") if history else None
    nxt = None
    if estimate:
        start, end = estimate["window"]
        note = f"Estimated from the last {estimate['samples']} stored reports (release days {start.day}-{end.day})."
        vintage, day = estimate["vintage"], estimate["median"]
        for _ in range(3):  # the uncollected report, then the months after it
            entry = manual.get((type_name, vintage))
            if entry:
                day = date.fromisoformat((entry.get("at") or entry.get("date"))[:10])
            if day <= today:
                last = (day, "confirmed" if entry else "estimated")
            else:
                nxt = (day, "confirmed" if entry else "estimated")
                break
            vintage = catalysts._next_month(vintage)
            day = catalysts._clamp_day(vintage, estimate["median"].day)

    def text(pair):
        return pair[0].isoformat() if pair else None

    return dict(
        last_expected=text(last),
        last_basis=last[1] if last else None,
        next_expected=text(nxt),
        next_basis=nxt[1] if nxt else None,
        time_known=False,
        approximate=True,
        basis=f"{cfg['short']} calendar (/catalysts)",
        note=note,
    )


def publication(root, source, now):
    """Publisher release dates around ``now``; unknown fields stay None."""
    spec = source.get("publication") or {}
    calendar = spec.get("calendar")
    unknown = dict(
        calendar=None,
        last_expected=None,
        next_expected=None,
        time_known=False,
        approximate=None,
        basis=None,
        note=spec.get("note"),
    )
    try:
        if calendar == "schedule":
            rule = source.get("schedule") or {}
            last, nxt = rules.previous_release(rule, now), rules.next_release(rule, now)
            result = dict(
                last_expected=_iso(last),
                next_expected=_iso(nxt),
                time_known=True,
                approximate=bool(spec.get("approximate")),
                basis=f"Publisher rule: {rules.describe(rule)}",
            )
            if rule.get("event_type") == "eia_wngsr":
                result["reference_overrides"] = rule.get("reference_overrides", {})
        elif calendar == "reported":
            reported = spec["reported"]
            state = json.loads((Path(root) / reported["path"]).read_text())
            result = dict(
                available_at=state.get(reported["field"]),
                available_basis=reported["basis"],
                availability_quality=state.get(reported.get("quality_field")),
            )
        elif calendar == "jodi":
            result = _jodi(root, now)
        elif calendar == "catalyst":
            result = _catalyst(root, spec["type"], now)
        else:
            return unknown
    except (OSError, ValueError, KeyError) as error:
        return dict(unknown, calendar=calendar, note=f"Calendar unavailable: {error}")
    merged = {**unknown, **result, "calendar": calendar}
    merged["note"] = result.get("note") or spec.get("note")
    return merged


# ---------------------------------------------------------------------------- observation date
# Run states of a collector state file that qualify the observation date (status field of `through`).
RUN_NOTES = {
    "partial": "last run partial: some contracts returned no data",
    "market_closed": "CME Globex closed: no live quotes",
    "failed": "last run failed",
    "no_quotes": "last run returned no prices",
    "skipped": "last run skipped",
}


def observed_through(root, spec, previous):
    """(observation date, basis, stale) from a collector state file per a source's `through` spec:

      path, field   the JSON file and dotted field holding the newest stored observation date (settlement_date,
                    last_sessions.CL), never a run time
      basis         what the date is, e.g. "CL settlement (prior session)"
      status        optional dotted field with the last run's status; a non-ok status is noted, not hidden
      expected      optional dotted field with the observation date the collector expects by now (expected_session);
                    an older observation is noted as behind it (stale), not presented as current

    A run that stored nothing new (a failed run, or a settlement identical to the retained one) can leave the field
    out; the stored data did not move back, so the previous report's date is kept and labelled as carried forward.
    """
    data = json.loads((Path(root) / spec["path"]).read_text(encoding="utf-8"))

    def get(field):
        value = data
        for part in field.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    value = get(spec["field"])
    basis = spec.get("basis") or f"{spec['path']} {spec['field']}"
    if not value:
        if not previous.get("data_through"):
            return None, None, False
        value, basis = (
            previous["data_through"],
            f"{basis}; carried forward: the last run did not report it",
        )
    status = get(spec["status"]) if spec.get("status") else None
    if status and status != "ok":
        basis = f"{basis}; {RUN_NOTES.get(status, f'last run {status}')}"
    expected = get(spec["expected"]) if spec.get("expected") else None
    stale = bool(expected and str(value)[:10] < str(expected)[:10])
    if stale:
        basis = f"{basis}; stale: behind the expected {str(expected)[:10]}"
    if spec.get("stale") and get(spec["stale"]) is True:
        stale = True
        basis = f"{basis}; {spec['stale_basis']}"
    return str(value)[:10], basis, stale


# ---------------------------------------------------------------------------- per source
def _parse(value):
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def build(
    root, source, now, *, latest, providers, catalog, previous, collected_at=None
):
    """The `freshness` block of one source. ``previous`` is that source's block from the last report.
    ``collected_at``: the collector's own last successful run (its fetch-health file), if the source declares one."""
    previous = previous or {}
    spec = source.get("probe") or {"kind": "provider"}
    # A JSON probe usually holds a run time (last check, last success), not an observation date.
    through = (
        latest
        if spec["kind"] in ("csv", "provider", "editions", "publication")
        or spec.get("observation")
        else None
    )
    through_basis = (
        "Latest verified published edition" if spec["kind"] == "editions" else None
    )
    through_stale = False
    if source.get("through"):
        # Display only: not part of the fingerprint, so a check that stored nothing never raises the revision.
        try:
            through, through_basis, through_stale = observed_through(
                root, source["through"], previous
            )
        except (OSError, ValueError, KeyError):
            through, through_basis = (
                previous.get("data_through"),
                previous.get("data_through_basis"),
            )
            through_stale = bool(previous.get("data_through_stale"))
    elif through is None:
        # A probe that found nothing: the provider health report's own latest observation, when it has one.
        values = [
            row["latest_observation"]
            for name in source.get("providers") or ()
            if (row := providers.get(name)) and row.get("latest_observation")
        ]
        through = max(values, key=lambda value: str(value)[:10]) if values else None
    parts = fingerprint(root, source, latest, providers)
    stored = previous.get("fingerprint") or {}
    updated, basis = previous.get("last_updated"), previous.get("last_updated_basis")
    content_changed = changed(stored, parts)
    if (
        spec.get("collection_is_update")
        and collected_at
        and (content_changed or not updated)
    ):
        updated, basis = _iso(collected_at), "collector: edition retrieval"
    elif content_changed:
        updated, basis = _iso(now), "first report after the data changed"
    elif not updated and latest and collected_at:
        # First sighting of data that no report has dated yet (the fingerprint has nothing to compare with): the
        # collector's recorded success is when it stored those values. A real run time, never a publication estimate.
        updated, basis = _iso(collected_at), "collector: first successful collection"
    from_catalog = catalog_updated(source, catalog)
    if from_catalog and (not updated or _parse(from_catalog) >= _parse(updated)):
        updated, basis = (
            _iso(_parse(from_catalog)),
            "energy catalog: values inserted or revised",
        )
    # The data-change revision: raised once per detected change, never by a sync that stored nothing new.
    revision = previous.get("revision") or (1 if previous.get("last_updated") else 0)
    log = list(previous.get("changes") or [])
    if content_changed or (updated and updated != previous.get("last_updated")):
        revision += 1
        if previous:  # the first report has nothing to compare with
            try:
                entry = change_entry(
                    root,
                    source,
                    revision,
                    updated or _iso(now),
                    previous,
                    parts,
                    through,
                )
            except (
                OSError,
                ValueError,
                KeyError,
                *DB_ERRORS,
            ) as error:  # display-only: never stop the revision
                entry = {
                    "revision": revision,
                    "at": updated or _iso(now),
                    "items": [{"kind": "change"}],
                    "through": None,
                    "error": f"{type(error).__name__}: {error}",
                }
            log = (log + [entry])[-CHANGE_LOG:]
    result = dict(
        data_through=through,
        data_through_basis=through_basis,
        data_through_stale=through_stale,
        last_updated=updated,
        last_updated_basis=basis,
        revision=revision,
        publication=publication(root, source, now),
        changes=log,
        fingerprint={**stored, **{k: v for k, v in parts.items() if v is not None}},
    )
    catalog_seen = from_catalog or previous.get("catalog_seen")
    if catalog_seen:
        result["catalog_seen"] = catalog_seen
    return result

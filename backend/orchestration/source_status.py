"""Per-source schedule, data status and retry decision (reports/source_status.json).

One evaluation serves the /data-sources page and orchestration/scheduler.py, so
the page shows exactly why the scheduler will (or will not) run a source next.

For each source in config/data_sources.json:

  release cycle   the latest scheduled release instant (orchestration/schedule.py)
  received        the newest observation reached the expected period (probe + expect),
                  or, without an expectation, the source's jobs succeeded after the release
  retry           not received: run now, then back off (retry.backoff_minutes) until
                  overdue_after_hours, then every overdue_retry_hours until the next cycle
  data            records, coverage, completeness and errors from reports/provider_health.json
  jobs            last outcome of each job from state/sync_status.json
  freshness       last data change, data through and publisher calendar (orchestration/freshness.py)

    python -m backend.orchestration.source_status          # rewrite reports/source_status.json
    python -m backend.orchestration.source_status --print  # also print a table
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re

from backend.common.common import atomic_write_json, read_json
from backend.storage.path_io import data_stamp, is_dataset_path, read_data_rows
from backend.common.source_hold import read_hold
from backend.orchestration import freshness as data_freshness
from backend.orchestration import schedule as rules
from backend.orchestration import publication_status
from backend.common.paths import ROOT
from backend.markets.options.availability import CLOSED, availability_status

from backend.common.collector_config import CONFIG, read_config, source_rows
from backend.common import data_providers

HOLD_HEALTH = {
    "access_restricted": "access_restricted",
    "manual_import": "manual_import",
    "upstream_outage": "provider_unavailable",
    "rate_limited": "provider_unavailable",
}

# A failure without a hold: the provider answered with a server error or a rate limit, or not at all.
PROVIDER_OUTAGE = re.compile(
    r"HTTP (?:5\d\d|429)|\b5\d\d Server Error|\b429 Client Error"
    r"|ConnectionPool\(.*Read timed out|ConnectionError|ConnectTimeout|ReadTimeout|Max retries exceeded"
    r"|GIE API returned an error response"
)

REPORT = "reports/source_status.json"
SCHEDULER_STATE = "state/scheduler.json"
SYNC_STATUS = "state/sync_status.json"
PROVIDER_HEALTH = "reports/provider_health.json"
OPTIONS_STEP = "sync_options.py --job snapshot --if-due"
# A scheduler that has not written a heartbeat for this long is reported as stopped.
HEARTBEAT_STALE_SECONDS = 180

_cache = {}


def utc_now():
    return datetime.now(timezone.utc)


def iso(value):
    return value.isoformat(timespec="seconds") if value else None


def parse_time(value):
    """ISO date/datetime/month ('2026-07') -> aware UTC datetime, else None."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    if len(text) == 7 and text[4] == "-":
        text += "-01"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def write_json(path, payload):
    atomic_write_json(payload, path, mode=0o644)


def cached(path, loader):
    """loader(path) memoized on the file's mtime and size (a tabular dataset's revision); None if it is missing."""
    path = Path(path)
    try:
        key = data_stamp(path)
    except OSError:
        return None
    if key == "-":
        return None
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    value = loader(path)
    _cache[path] = (key, value)
    return value


# ---------------------------------------------------------------------------- configuration
def load_sources(root=ROOT):
    config = read_config(root)
    retry = config.get("defaults", {}).get("retry", {})
    sources = [
        {**source, "retry": {**retry, **source.get("retry", {})}}
        for source in source_rows(config)
    ]
    events = read_json(Path(root) / "config/events.json", {}) or {}
    for source in sources:
        rule = source.get("schedule") or {}
        if rule.get("event_type"):
            event = events.get("types", {}).get(rule["event_type"], {})
            release = event.get("release")
            if release:
                rule = {
                    **rule,
                    "weekday": release["weekday"],
                    "time": f"{release['hour']:02d}:{release['minute']:02d}",
                    "timezone": release["timezone"],
                }
            source["schedule"] = {
                **rule,
                "reference_overrides": event.get("schedule_overrides", {}),
            }
    return sources


def energy_job_failed(job, providers):
    """Reason the energy registry source of ``job`` ('energy:<name>') failed, else None.

    energy/sync.py collects several sources; its exit code fails when any one of them
    fails, so each source is judged by its own provider status instead.
    """
    row = providers.get(job.split(":", 1)[1]) or {}
    if row.get("current_status") != "failed":
        return None
    return row.get("error_reason") or "collection failed"


def energy_source_outcome(root, name, since):
    """('failed', detail) | ('ok', '') | None: what energy/sync.py recorded for energy source ``name`` since ``since``
    (sync_runs of dataset energy.catalog, formerly data/energy/catalog.sqlite3; read-only).

    'ok' needs complete evidence: the source's collection row succeeded (ok/partial) and every dataset it ingested
    finished 'ok'. A dataset still 'running' (the run was killed mid-ingest) or no collection row leaves the outcome
    unresolved (None), so a timeout is never turned into a success without evidence. A source that has never ingested
    a dataset (Gulf disruptions keeps its own snapshot) is complete with its collection row."""
    import duckdb
    import backend.storage as storage

    db = storage.for_root(root).database_for("energy.catalog")
    if not db.path.exists():
        return None
    # Datasets are recorded under the provider's name, e.g. GIE collects GIE AGSI and GIE ALSI.
    names = {name}
    for source in load_sources(root):
        if f"energy:{name}" in source_jobs(source):
            names.update(source.get("catalog") or (), source.get("providers") or ())
    marks = ",".join("?" * len(names))
    try:
        with db.read() as con:
            rows = con.execute(
                f"SELECT dataset, status, detail FROM sync_runs WHERE source IN ({marks}) "
                "AND TRY_CAST(started_at AS TIMESTAMPTZ)>=CAST(? AS TIMESTAMPTZ) ORDER BY id",
                (*names, since),
            ).fetchall()
            [ingests] = con.execute(
                f"SELECT count(*) FROM sync_runs WHERE source IN ({marks}) AND dataset<>'collection'",
                (*names,),
            ).fetchone()
    except (duckdb.Error, storage.StorageError, storage.LockTimeout):
        return None
    failed = [detail for _, status, detail in rows if status in ("error", "failed")]
    if failed:
        return "failed", (failed[-1] or "collection failed")
    collected = any(
        dataset == "collection" and status in ("ok", "partial")
        for dataset, status, _ in rows
    )
    datasets = [status for dataset, status, _ in rows if dataset != "collection"]
    if collected and not ingests:
        return "ok", ""
    if collected and datasets and all(status == "ok" for status in datasets):
        return "ok", ""
    return None


def published_outcome(root, source, since):
    """('ok', '') when energy/sync.py published every dataset of ``source`` since ``since``, else None.

    For a source with its own collector that needs the shared publication (`required_stages`)."""
    import duckdb
    import backend.storage as storage

    names = source.get("catalog") or ()
    pattern = source.get("catalog_datasets")
    db = storage.for_root(root).database_for("energy.catalog")
    if not names or not pattern or not db.path.exists():
        return None
    marks = ",".join("?" * len(names))
    try:
        with db.read() as con:
            statuses = con.execute(
                f"SELECT DISTINCT status FROM sync_runs WHERE source IN ({marks}) AND dataset GLOB ? "
                "AND TRY_CAST(started_at AS TIMESTAMPTZ)>=CAST(? AS TIMESTAMPTZ)",
                (*names, pattern, since),
            ).fetchall()
    except (duckdb.Error, storage.StorageError, storage.LockTimeout):
        return None
    return ("ok", "") if statuses == [("ok",)] else None


def source_jobs(source):
    """The jobs whose outcome is the source's outcome: its jobs, or its stages when it has none."""
    if source.get("manual_entry"):
        return []
    return list(source.get("jobs") or source.get("stages") or [])


def requires_ibkr(source):
    return set(source.get("access_providers", ())) == {"ibkr"}


def attempt_memory(source, memory):
    """Discard legacy closure backoff, identified by the recorded preflight reason."""
    if (
        requires_ibkr(source)
        and memory.get("last_result") == "skipped"
        and memory.get("detail") == CLOSED
    ):
        return {}
    return memory


def job_steps(job, tier=None, *, include_validation=False):
    """Status keys used for collection freshness or full scheduler completion."""
    from backend.collectors.monitoring.registry import SOURCE_PIPELINES
    from backend.orchestration.tiers import STAGES, TIERS

    if job == "options":
        return [OPTIONS_STEP]
    if job.startswith("fast:"):
        name = job[5:]
        for pipeline in SOURCE_PIPELINES:
            if pipeline.source == name:
                return (
                    [pipeline.collect, pipeline.validate]
                    if include_validation
                    else [pipeline.collect]
                )
        return []
    if job.startswith("energy:"):
        return []  # collected inside energy/sync.py; judged by the provider's upstream fetch
    if job.startswith("options:"):
        # One IBKR step run on its own (the ibkr_futures source): the key as the focused run records it.
        from backend.orchestration.tiers import FAST, focused_options

        return [step.key for step in focused_options(FAST, {job}, ())]
    if tier in TIERS:
        for step in TIERS[tier].collection:
            if step.script == job:
                return [step.key]
    if job in STAGES:
        return [STAGES[job].key]
    return [job]


# ---------------------------------------------------------------------------- data
def disabled_collection_jobs(root=ROOT):
    """Stop entire registered jobs when all the providers used by the job are off."""
    config = Path(root) / CONFIG
    if not config.is_file():
        return set()
    disabled = data_providers.disabled_sources(root)
    if not disabled:
        return set()
    jobs = {}
    for entry in load_sources(root):
        for job in entry.get("jobs", ()):
            if not job.startswith("energy:"):
                for step in job_steps(job, entry.get("tier")):
                    jobs.setdefault(step, set()).add(entry["id"])
    return {step for step, sources in jobs.items() if sources <= disabled}


def provider_summary(path):
    """Compact per-provider fields of the (large) provider health report."""
    report = json.loads(path.read_text(encoding="utf-8"))
    keep = (
        "current_status",
        "freshness_status",
        "last_successful_upstream_fetch",
        "latest_observation",
        "record_count",
        "normalized_series",
        "stale_series",
        "incomplete_series",
        "collected_series",
        "backfill_pending",
        "numeric_periods",
        "expected_periods",
        "error_reason",
        "published_series",
        "missing_credentials",
        "retained_data_available",
    )
    providers = {}
    for item in report.get("providers", []):
        row = {key: item.get(key) for key in keep}
        coverage = item.get("historical_coverage") or {}
        row.update(
            first=coverage.get("first"),
            last=coverage.get("last"),
            completeness=coverage.get("completeness"),
        )
        if item.get("datasets"):
            row["datasets"] = item["datasets"]
        if row["error_reason"] is not None and not isinstance(row["error_reason"], str):
            row["error_reason"] = json.dumps(row["error_reason"], ensure_ascii=False)
        if row["error_reason"]:
            row["error_reason"] = row["error_reason"][:400]
        providers[item["provider"]] = row
    return {
        "generated_at": report.get("generated_at"),
        "providers": providers,
        "publication": report.get("publication"),
        "stored_catalog": report.get("stored_catalog"),
    }


def csv_latest(path, column, value_column=None):
    latest = None
    for row in read_data_rows(path):
        if value_column and not (row.get(value_column) or "").strip():
            continue
        value = (row.get(column) or "").strip()
        if value and (latest is None or value > latest):
            latest = value
    return latest


def published_editions(root, spec, now):
    from backend.collectors.steo.publication import edition_entries, verified_editions

    index = cached(Path(root) / spec["path"], lambda p: read_json(p, {})) or {}
    rows, problem = verified_editions(
        edition_entries(index), now, index.get("edition_conflicts", [])
    )
    return [] if problem else rows


def json_probe_field(data, field):
    for part in field.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


def probe(root, source, providers, now=None):
    """(newest observation or success time as text, basis) for the source."""
    spec = source.get("probe") or {"kind": "provider"}
    kind = spec["kind"]
    if kind == "publication":
        data = publication_status.PROBES[spec["dataset"]](Path(root), now or utc_now())
        return data["latest"], data["basis"]
    if kind == "csv":
        value = cached(
            Path(root) / spec["path"],
            lambda p: csv_latest(p, spec["column"], spec.get("value_column")),
        )
        return value, spec["path"]
    if kind == "editions":
        editions = published_editions(root, spec, now or utc_now())
        return max(
            (entry["released"] for entry in editions), default=None
        ), "Verified published edition"
    if kind == "json":
        data = cached(Path(root) / spec["path"], lambda p: read_json(p, {})) or {}
        fields = spec.get("earliest_fields")
        if fields:
            dates = [parse_time(json_probe_field(data, field)) for field in fields]
            latest = min(dates).date().isoformat() if all(dates) else None
            return latest, f"{spec['path']} oldest of {', '.join(fields)}"
        value = json_probe_field(data, spec["field"])
        if spec.get("observation") and not parse_time(value):
            value = None
        return value, f"{spec['path']} {spec['field']}"
    values = [
        providers[name]["latest_observation"]
        for name in source.get("providers", [])
        if providers.get(name, {}).get("latest_observation")
    ]
    values = [value for value in values if parse_time(value)]
    return (max(values, key=parse_time) if values else None), "provider health report"


def data_summary(source, providers):
    rows = [
        dict(provider=name, **providers[name])
        for name in source.get("providers", [])
        if name in providers
    ]
    firsts = [row["first"] for row in rows if parse_time(row["first"])]
    lasts = [row["last"] for row in rows if parse_time(row["last"])]
    series = sum(row["normalized_series"] or 0 for row in rows)
    incomplete = sum(row["incomplete_series"] or 0 for row in rows)
    # Reports written before these fields existed leave them unknown, not zero.
    measured = [row for row in rows if row["collected_series"] is not None]
    collected = sum(row["collected_series"] for row in measured)
    measured_series = sum(row["normalized_series"] or 0 for row in measured)
    numeric = sum(row["numeric_periods"] or 0 for row in measured)
    expected = sum(row["expected_periods"] or 0 for row in measured)
    return dict(
        records=sum(row["record_count"] or 0 for row in rows) if rows else None,
        first=min(firsts, key=parse_time) if firsts else None,
        last=max(lasts, key=parse_time) if lasts else None,
        series=series,
        stale_series=sum(row["stale_series"] or 0 for row in rows),
        incomplete_series=incomplete,
        complete_share=round(1 - incomplete / series, 3) if series else None,
        collected_series=collected,
        collected_share=round(collected / measured_series, 3)
        if measured_series
        else None,
        # Derived publication status, apart from collection: series of these providers in the active publication.
        published_series=sum(row.get("published_series") or 0 for row in measured)
        if measured
        else None,
        backfill_pending=any(row["backfill_pending"] for row in rows),
        numeric_periods=numeric,
        expected_periods=expected,
        coverage_share=round(numeric / expected, 3) if expected else None,
        missing_credentials=sorted(
            {name for row in rows for name in (row["missing_credentials"] or [])}
        ),
        providers=rows,
    )


def source_summary(root, source, data):
    """A collector-written summary (``summary: {kind: json, path}``) for sources outside the provider health report:
    it fills the row's records, first/last observation and backfill flag, and is shown whole as ``details``
    (recordings, storage size, import progress and ETA, errors). None when the source declares none."""
    spec = source.get("summary")
    if not spec:
        return None
    summary = cached(Path(root) / spec["path"], lambda p: read_json(p, None))
    if not isinstance(summary, dict):
        summary = {"status": "not_collected"}
    # Parts kept by other processes (e.g. a live follower's state), merged under their key without caching.
    parts = {
        key: read_json(Path(root) / path, None)
        for key, path in (spec.get("parts") or {}).items()
    }
    summary = dict(
        summary, **{key: value for key, value in parts.items() if value is not None}
    )
    if summary.get("status") == "not_collected":
        return summary
    if summary.get(
        "missing"
    ):  # configuration the collector lacks on this host: 'Needs key', not a failure
        data["missing_credentials"] = sorted(
            set(data.get("missing_credentials") or []) | set(summary["missing"])
        )
    data.update(
        records=summary.get("records", data["records"]),
        first=summary.get("first") or data["first"],
        last=summary.get("last") or data["last"],
        backfill_pending=bool((summary.get("import") or {}).get("pending"))
        or data["backfill_pending"],
    )
    return summary


# ---------------------------------------------------------------------------- jobs
def collector_success(root, source):
    """(job, last successful run) from the collector's own fetch-health file (``collector_health`` in the source
    config: {"path": state/*_fetch_health.json, "job": the job that writes it}), or (None, None). A collector run outside
    the scheduler (a manual backfill at deploy) is recorded there but not in state/sync_status.json."""
    spec = source.get("collector_health") or {}
    if not spec.get("path") or not spec.get("job"):
        return None, None
    record = cached(Path(root) / spec["path"], lambda p: read_json(p, {})) or {}
    return spec["job"], parse_time(
        record.get(spec.get("success_field", "last_success_at"))
    )


def job_summary(source, status, providers, collector=(None, None)):
    """Last success (all jobs) and the latest failure among the source's jobs. ``collector``: (job, time) of the
    collector's own last success (collector_success); for that job the later of it and the scheduler's record counts."""
    details = status.get("step_details", {})
    last_success = dict(status.get("last_success", {}))
    job, at = collector
    if (
        job
        and at
        and (
            parse_time(last_success.get(job))
            or datetime.min.replace(tzinfo=timezone.utc)
        )
        < at
    ):
        last_success[job] = iso(at)
    successes, failures, jobs = [], [], []
    for job in source_jobs(source):
        if job.startswith("energy:"):
            fetched = (providers.get(job[7:]) or {}).get(
                "last_successful_upstream_fetch"
            )
            record = details.get("energy/sync.py", {})
            reason = energy_job_failed(job, providers)
            jobs.append(
                dict(
                    job=job,
                    status="failed" if reason else record.get("status"),
                    last_success=fetched,
                    finished_at=record.get("finished_at"),
                    reason=reason or "",
                )
            )
            successes.append(parse_time(fetched))
            if reason:
                failures.append((parse_time(record.get("finished_at")), job, reason))
            continue
        for step in job_steps(job, source.get("tier")):
            record = details.get(step, {})
            code = status.get("steps", {}).get(step)
            state = record.get("status") or (
                None if code is None else "ok" if code == 0 else "failed"
            )
            jobs.append(
                dict(
                    job=step,
                    status=state,
                    last_success=last_success.get(step),
                    started_at=record.get("started_at"),
                    finished_at=record.get("finished_at"),
                    reason=record.get("reason", ""),
                )
            )
            successes.append(parse_time(last_success.get(step)))
            finished = parse_time(record.get("finished_at"))
            recovered = finished and parse_time(last_success.get(step))
            if state in ("failed", "timeout") and not (
                recovered and recovered >= finished
            ):
                failures.append(
                    (
                        finished,
                        step,
                        record.get("reason") or f"exit {code}",
                    )
                )
    all_ok = None if not successes or None in successes else min(successes)
    failure = (
        max(
            failures,
            key=lambda item: item[0] or datetime.min.replace(tzinfo=timezone.utc),
        )
        if failures
        else None
    )
    return dict(
        jobs=jobs,
        last_success=all_ok,
        failure=dict(step=failure[1], reason=failure[2], at=iso(failure[0]))
        if failure
        else None,
    )


def analysis_steps(sources, status):
    """Shared preparation steps and their own outcome. Several sources use each one, and a source's health describes its
    collection, so without this list a failed analysis would be reported nowhere."""
    collectors = {job for source in sources for job in source.get("jobs", ())}
    users = defaultdict(list)
    for source in sources:
        if source.get("frozen"):
            continue
        for stage in source.get("stages", ()):
            if stage not in collectors:
                for step in job_steps(stage, source["tier"]):
                    if source["id"] not in users[step]:
                        users[step].append(source["id"])
    details = status.get("step_details", {})
    succeeded = status.get("last_success", {})
    rows = []
    for step, used_by in sorted(users.items()):
        record = details.get(step, {})
        state = record.get("status") or "not_run"
        finished = parse_time(record.get("finished_at"))
        success = parse_time(succeeded.get(step))
        if state != "ok" and success and finished and success >= finished:
            state = "ok"  # a later run in another lane settled it
        rows.append(
            dict(
                step=step,
                status=state,
                finished_at=record.get("finished_at"),
                last_success=succeeded.get(step),
                reason=None if state == "ok" else record.get("reason") or None,
                sources=used_by,
            )
        )
    return rows


# ---------------------------------------------------------------------------- decision
def settled_result(memory):
    """The last finished attempt's result: a retry in progress has not resolved it yet."""
    result = memory.get("last_result")
    return memory.get("previous_result") if result == "running" else result


def recovered_since(last_success, failed_at):
    """A later success, e.g. from another tier, settles the failed attempt before this run."""
    return bool(last_success and failed_at and last_success > failed_at)


def _manual_decision(source, rule, now, latest):
    """Decision fields of a source that a person enters or imports."""
    importing = source["manual_entry"] == "import"
    cycle = rules.previous_release(rule, now)
    expected = (cycle - timedelta(days=source["expect"]["max_age_days"])).date()
    latest_at = parse_time(latest)
    received = bool(latest_at and latest_at.date() >= expected)
    return dict(
        rule="Manual import" if importing else "Manual entry",
        cycle=iso(cycle),
        next_release=iso(rules.next_release(rule, now)),
        expected_from=expected.isoformat(),
        received=received,
        state="current"
        if received
        else "manual_import"
        if importing
        else "awaiting_entry",
    )


def _interval_decision(
    rule, retry, now, last_success, memory, last_attempt, hold, hold_until
):
    """Decision fields of a source collected every ``hours``."""
    period = timedelta(hours=rule["hours"])
    reference = max(
        filter(
            None,
            (
                last_success,
                last_attempt if memory.get("last_result") == "ok" else None,
            ),
        ),
        default=None,
    )
    due = rules.interval_next(rule, reference) if reference else now
    finished = parse_time(memory.get("finished_at")) or last_attempt
    # A later success outside this attempt (a manual run, another lane) settles it.
    unsettled = memory.get("last_result") in (
        "failed",
        "skipped",
        "dry_run",
    ) and not recovered_since(last_success, finished)
    if unsettled and last_attempt:
        # Back off from the failed attempt; the last success may be long past.
        due = last_attempt + _backoff(retry, memory.get("attempts", 1))
    if hold:
        due = max(due, hold)
    if hold_until:
        due = max(due, hold_until)
    return dict(
        cycle=iso(reference),
        next_release=iso(rules.interval_next(rule, reference) if reference else now),
        received=bool(last_success and now < last_success + period * 2),
        next_attempt_at=iso(due),
        state="failed"
        if unsettled and memory["last_result"] != "dry_run"
        else "current"
        if now < due
        else "due",
    )


def _release_received(source, rule, cycle, latest_at, last_success):
    """(expected_from, received) of the release at ``cycle``."""
    expect = source.get("expect") or {}
    if rule.get("cot") and cycle.date().isoformat() >= "2026-12-16":
        from backend.common.cot import position_due

        expected = position_due(cycle, rule["cot"] == "ICE")
        return expected.isoformat(), bool(latest_at and latest_at.date() >= expected)
    # A successful run does not prove that the release was out: these sources need an observation.
    if "max_age_days" in expect:
        expected = (cycle - timedelta(days=expect["max_age_days"])).date()
        return expected.isoformat(), bool(latest_at and latest_at.date() >= expected)
    if expect.get("since_release"):
        return iso(cycle), bool(latest_at and latest_at >= cycle)
    return None, bool(last_success and last_success >= cycle)


def evaluate(source, now, *, latest, last_success, memory=None, hold=None):
    """Release cycle, whether it was received, and when the scheduler should run next.

    ``memory`` is the scheduler's record for this source: cycle, attempts,
    last_attempt_at, last_result ('ok' | 'failed' | 'skipped' | 'busy'), hold_until. 'skipped' (every step of
    the source skipped, e.g. TWS unreachable) backs off and is reported like 'failed'.

    ``hold`` is a collector-reported hold (lib/source_hold.py: a confirmed outage, block or maintenance until a
    time). After a failed/skipped attempt the next automatic attempt waits for it, past the next release instant
    too: rerunning a collector that has itself paused would only repeat its tier stages. The state stays 'failed'
    or 'overdue'; ``hold`` is reported with the decision.
    """
    memory = memory or {}
    holding = bool(hold) and settled_result(memory) in ("failed", "skipped")
    hold_until = parse_time(hold["until"]) if holding else None
    rule = source.get("schedule") or {"kind": "none"}
    kind = rule.get("kind")
    retry = source["retry"]
    result = dict(
        rule=rules.describe(rule),
        cycle=None,
        next_release=None,
        expected_from=None,
        received=None,
        state="not_scheduled",
        next_attempt_at=None,
        overdue_at=None,
        hold={k: hold.get(k) for k in ("until", "kind", "reason", "set_at")}
        if holding
        else None,
    )
    if source.get("manual_entry"):
        result.update(_manual_decision(source, rule, now, latest))
        return result
    if source.get("frozen"):
        result["state"] = "frozen"
        return result
    if kind == "none":
        return result
    latest_at = parse_time(latest)
    last_attempt = parse_time(memory.get("last_attempt_at"))
    hold = parse_time(memory.get("hold_until"))

    if kind == "interval":
        result.update(
            _interval_decision(
                rule, retry, now, last_success, memory, last_attempt, hold, hold_until
            )
        )
        return result

    cycle = rules.previous_release(rule, now)
    upcoming = rules.next_release(rule, now)
    result.update(cycle=iso(cycle), next_release=iso(upcoming))
    if cycle is None:
        result.update(state="scheduled", next_attempt_at=iso(upcoming))
        return result
    result["expected_from"], received = _release_received(
        source, rule, cycle, latest_at, last_success
    )
    result["received"] = received
    same_cycle = memory.get("cycle") == iso(cycle)
    collection_skipped = same_cycle and memory.get("last_result") == "skipped"
    # A recent publication can survive a failed poll or cover only some of
    # its subfeeds. Keep the freshness result while scheduling incomplete work.
    finished = parse_time(memory.get("finished_at")) or last_attempt
    collection_failed = memory.get("last_result") == "failed" and not (
        last_success and finished and last_success > finished
    )
    # A preflight skip can leave other jobs unfinished even with data for this window.
    window_needs_retry = (
        kind == "windows"
        and collection_skipped
        and (last_success is None or last_success < cycle)
    )
    if received and not (collection_failed or window_needs_retry):
        result.update(state="current", next_attempt_at=iso(upcoming))
        return result

    deadline = (
        rules.window_end(rule, cycle)
        if kind == "windows"
        else cycle + timedelta(hours=retry["overdue_after_hours"])
    )
    result["overdue_at"] = iso(deadline)
    attempts = memory.get("attempts", 0) if same_cycle else 0
    if kind == "windows" and now >= deadline:
        # The collection window closed; the next window is the next chance.
        result.update(state="missed", next_attempt_at=iso(upcoming))
        return result
    if not attempts or not last_attempt or not same_cycle:
        due = now
    else:
        delay = _backoff(retry, attempts)
        if now >= deadline and retry.get("overdue_retry_hours"):
            delay = max(delay, timedelta(hours=retry["overdue_retry_hours"]))
        due = last_attempt + delay
    if upcoming and due > upcoming:
        due = upcoming
    if hold:
        due = max(due, hold)
    if hold_until:
        due = max(due, hold_until)
    result["next_attempt_at"] = iso(due)
    if now >= deadline:
        result["state"] = "overdue"
    elif collection_failed or collection_skipped:
        result["state"] = "failed"
    elif attempts:
        result["state"] = (
            "awaiting"  # ran after the release; the publisher has not posted it yet
        )
    else:
        result["state"] = "due"
    return result


def _backoff(retry, attempts):
    steps = retry.get("backoff_minutes") or [60]
    return timedelta(minutes=steps[min(max(attempts, 1), len(steps)) - 1])


# ---------------------------------------------------------------------------- report
def scheduler_info(state, now):
    heartbeat = parse_time(state.get("heartbeat_at"))
    alive = bool(
        heartbeat and (now - heartbeat).total_seconds() < HEARTBEAT_STALE_SECONDS
    )
    return dict(
        running=alive,
        pid=state.get("pid"),
        started_at=state.get("started_at"),
        heartbeat_at=state.get("heartbeat_at"),
        active=state.get("active", {}),
        runs=state.get("runs", [])[-25:],
        dry_run=state.get("dry_run", False),
        request_queue_errors=state.get("request_queue_errors", {}),
    )


def _observe(root, source, providers, prior, now, include_freshness):
    """(latest observation, its basis, published data, whether an unread dataset's last report was reused)."""
    spec = source.get("probe") or {}
    published = None
    cached_dataset = False
    try:
        cached_dataset = (
            not include_freshness
            and spec.get("kind") == "csv"
            and is_dataset_path(root / spec["path"])
        )
        if cached_dataset or (
            not include_freshness and spec.get("kind") == "publication"
        ):
            # Only the report worker waits for database locks and WAL replay.
            published = (prior.get("details") or {}).get("published_data")
            latest, basis = (
                prior.get("latest_observation"),
                prior.get("latest_basis"),
            )
        elif spec.get("kind") == "publication":
            published = publication_status.PROBES[spec["dataset"]](root, now)
            latest, basis = published["latest"], published["basis"]
        else:
            latest, basis = probe(root, source, providers, now)
    except (OSError, ValueError, KeyError, *data_freshness.DB_ERRORS) as error:
        # The last known observation still tells whether the release was received.
        latest, basis = prior.get("latest_observation"), f"probe failed: {error}"
    return latest, basis, published, cached_dataset


def _details(root, source, decision, data, latest, published, now):
    """Display details; published data also corrects ``data`` and whether the decision's release was received."""
    spec = source.get("probe") or {}
    try:
        details = source_summary(root, source, data)
    except (OSError, ValueError, TypeError) as error:  # display-only
        details = {"status": "unreadable", "error": str(error)}
    if published is not None:
        details = {**(details or {}), "published_data": published}
        if latest:
            data["last"] = latest
        decision["incomplete_publication"] = bool(published.get("missing"))
        if not source.get("manual_entry"):
            decision["received"] = (
                bool(latest) and not decision["incomplete_publication"]
            )
    if spec.get("kind") == "editions" and latest:
        editions = published_editions(root, spec, now)
        current = max(editions, key=lambda entry: entry["vintage"])
        details = {
            "published_editions": len(editions),
            "latest_published_edition": current["vintage"],
            "latest_edition_available_at": current["publication"]["available_at"],
        }
        if data["records"] is None or not data["records"]:
            data.update(
                records=len(editions),
                first=min(e["released"] for e in editions),
                last=latest,
            )
            details["records_label"] = "published editions"
    return details


def _add_observation_release(root, source, decision, latest, published, now):
    """Judge the latest observation by the publisher's own calendar, for sources that have one."""
    if latest and (release_schedule := source.get("observation_release_schedule")):
        from backend.common.release_schedule import release_status

        reference = (published or {}).get("release_reference") or latest
        observation_release = release_status(
            release_schedule,
            reference + "-01" if len(reference) == 7 else reference,
            now,
            config=root / CONFIG,
        )
        decision["observation_release"] = observation_release
        if (
            published is not None
            and not source.get("manual_entry")
            and observation_release["state"] != "current"
        ):
            decision["received"] = False


def _freshness(root, source, now, decision, published, **inputs):
    """Data freshness, with the published basis and the observation's release calendar."""
    try:
        fresh = data_freshness.build(root, source, now, **inputs)
    except (
        Exception
    ) as error:  # freshness is display-only; it must never stop the scheduler
        fresh = dict(inputs["previous"] or {}, error=f"{type(error).__name__}: {error}")
    if published:
        fresh["data_through_basis"] = published["basis"]
    if observation_release := decision.get("observation_release"):
        fresh["data_through_stale"] = observation_release["state"] == "overdue"
        fresh.setdefault("publication", {}).update(
            calendar=source["observation_release_schedule"],
            next_expected=observation_release["expected_at"],
            approximate=True,
            basis=observation_release["rule"],
        )
    return fresh


def build(root=ROOT, now=None, scheduler_state=None, *, include_freshness=True):
    root = Path(root)
    now = now or utc_now()
    health = cached(root / PROVIDER_HEALTH, provider_summary) or {
        "generated_at": None,
        "providers": {},
    }
    providers = health["providers"]
    settings = data_providers.environment(root)
    credential_rows = data_providers.health_credentials()
    status = read_json(root / SYNC_STATUS, {}) or {}
    state = (
        scheduler_state
        if scheduler_state is not None
        else (read_json(root / SCHEDULER_STATE, {}) or {})
    )
    memory = state.get("sources", {})
    superseded = {
        sid: parse_time(attempt.get("finished_at"))
        for run in state.get("active", {}).values()
        for sid, attempt in run.get("previous_attempts", {}).items()
    }
    active_sources = {
        sid
        for run in state.get("active", {}).values()
        for sid in run.get("sources", [])
        if sid not in run.get("settled", ())
    }
    attempted = {
        sid: attempt.get("last_attempt_at")
        for run in state.get("active", {}).values()
        for sid, attempt in run.get("previous_attempts", {}).items()
        if sid in active_sources
    }
    # The previous report carries each source's data fingerprint and last change forward.
    previous_report = read_json(root / REPORT, {}) or {}
    previous = {item.get("id"): item for item in previous_report.get("sources", [])}
    previous_report_at = parse_time(previous_report.get("generated_at"))
    catalog = data_freshness.catalog_changes(root) if include_freshness else {}
    sources = []
    paused = set(state.get("paused_sources") or ())
    saved = data_providers.permission_overrides(root)
    disabled = data_providers.blocked_sources(saved, settings)
    try:
        availability = availability_status(root, now)
    except (KeyError, TypeError, ValueError):
        # Let the IBKR runner report invalid settings without blocking other sources.
        availability = {}
    manual_sources = {
        spec["scheduler_source"]
        for spec in (read_json(root / "config/recovery.json", {}) or {}).get(
            "reports", []
        )
        if spec.get("manual_only")
        and spec.get("adapter")
        and spec.get("scheduler_source")
    }
    catalog_sources = defaultdict(list)
    for source in load_sources(root):
        for name in dict.fromkeys((*source.get("catalog", ()), *source["providers"])):
            catalog_sources[name].append(source["id"])
        prior = previous.get(source["id"], {})
        spec = source.get("probe") or {}
        latest, basis, published, cached_dataset = _observe(
            root, source, providers, prior, now, include_freshness
        )
        collector = collector_success(root, source)
        jobs = job_summary(source, status, providers, collector)
        attempt = attempt_memory(source, memory.get(source["id"], {}))
        decision = evaluate(
            source,
            now,
            # Recycled report data is display-only. CSV/JSON probes use the
            # current file revision and don't wait for report reconciliation.
            latest=None
            if not include_freshness and spec.get("kind") == "publication"
            else latest,
            last_success=jobs["last_success"],
            memory=attempt,
            hold=read_hold(root, source["id"], now),
        )
        # A hold can expire while its source waits for a busy lane. Its reason stands until the next attempt ends.
        known = read_hold(root, source["id"], now, expired=True)
        tried = attempted.get(source["id"]) or attempt.get("last_attempt_at")
        if known and iso(parse_time(known["set_at"])) >= (tried or ""):
            decision["restriction"] = known["kind"]
        collected_at = parse_time(
            attempt.get("finished_at") or attempt.get("last_attempt_at")
        )
        if (
            cached_dataset
            and (source.get("schedule") or {}).get("kind") != "windows"
            and attempt.get("last_result") == "ok"
            and attempt.get("cycle") == decision["cycle"]
            and collected_at
            and (previous_report_at is None or previous_report_at <= collected_at)
        ):
            decision["refresh_observation"] = True
        collection_disabled = source["id"] in disabled
        if collection_disabled:
            decision = {**decision, "state": "disabled", "next_attempt_at": None}
        elif (
            availability.get("expected_offline")
            and requires_ibkr(source)
            and not source.get("frozen")
        ):
            reopening = availability["available_from"]
            decision.update(
                state="planned_offline",
                available_from=reopening,
                next_attempt_at=max(
                    parse_time(reopening),
                    parse_time(decision["next_attempt_at"]) or now,
                ).isoformat(),
            )
        data = data_summary(source, providers)
        keys = {
            key
            for provider in source.get("providers", [])
            for key in credential_rows.get(provider, ())
        }
        missing = set(data["missing_credentials"]) - keys
        data["missing_credentials"] = sorted(
            missing | {key for key in keys if not settings.get(key)}
        )
        details = _details(root, source, decision, data, latest, published, now)
        _add_observation_release(root, source, decision, latest, published, now)
        fresh = (
            _freshness(
                root,
                source,
                now,
                decision,
                published,
                latest=latest,
                providers=providers,
                catalog=catalog,
                previous=prior.get("freshness"),
                collected_at=collector[1],
            )
            if include_freshness
            else None
        )
        sources.append(
            dict(
                id=source["id"],
                name=source["name"],
                publisher=source.get("publisher"),
                category=source.get("category"),
                tier=source["tier"],
                url=source.get("url"),
                description=source.get("description"),
                release=source.get("release"),
                schedule=decision,
                frozen=bool(source.get("frozen")),
                collection_disabled=collection_disabled,
                collection_paused=source["id"] in paused,
                manual_only=source["id"] in manual_sources,
                manual_entry=bool(source.get("manual_entry")),
                latest_observation=latest,
                latest_basis=basis,
                max_age_days=(source.get("expect") or {}).get("max_age_days"),
                data=data,
                jobs=jobs["jobs"],
                last_success=iso(jobs["last_success"]),
                last_failure=jobs["failure"],
                scheduler=attempt,
                running=source["id"] in active_sources,
                health="failed"
                if saved is None and source["id"] == "crypto_research"
                else "disabled"
                if collection_disabled
                else health_state(
                    source,
                    decision,
                    data,
                    latest,
                    jobs,
                    source["id"] in active_sources,
                    details=details,
                    now=now,
                    retrying=settled_result(attempt) == "failed"
                    and not recovered_since(
                        jobs["last_success"], superseded.get(source["id"])
                    ),
                ),
                freshness=fresh,
                details=details,
            )
        )
    return dict(
        generated_at=iso(now),
        provider_health_at=health["generated_at"],
        publication=health.get("publication"),
        stored_catalog=health.get("stored_catalog"),
        catalog_sources=dict(catalog_sources),
        sync=dict(
            started_at=status.get("started_at"),
            finished_at=status.get("finished_at"),
            running=status.get("running") or {},
            tiers=status.get("tiers") or {},
            focused_runs=status.get("focused_runs") or {},
        ),
        scheduler=dict(
            scheduler_info(state, now),
            provider_settings_error=data_providers.SETTINGS_ERROR
            if saved is None
            else None,
        ),
        sources=sources,
        analysis=analysis_steps(load_sources(root), status),
    )


# States a run in progress may still settle. Every other state stays visible until a run resolves it:
# a source queued behind another job for hours must not hide its failure.
ROUTINE_HEALTH = {"current", "due", "awaiting", "no_data"}


def health_state(
    source,
    decision,
    data,
    latest,
    jobs,
    running,
    *,
    details=None,
    now=None,
    retrying=False,
):
    """One label per source for the page: what needs attention first."""
    state = settled_health(source, decision, data, latest, jobs, details, now)
    if not running or source.get("manual_entry"):
        return state
    if state in ROUTINE_HEALTH:
        return "failed" if retrying else "running"
    return state


def settled_health(source, decision, data, latest, jobs, details, now):
    if source.get("manual_entry"):
        return decision["state"]
    if source.get("frozen"):
        return "frozen"
    if decision["state"] == "planned_offline":
        return "planned_offline"
    tracked = bool(source.get("providers") or source.get("probe"))
    if data["missing_credentials"] and not data["records"]:
        return "credentials"
    hold_health = HOLD_HEALTH.get(
        (decision.get("hold") or {}).get("kind") or decision.get("restriction")
    )
    if hold_health:
        return hold_health
    if data.get("providers") and all(
        row["current_status"] == "permission_required" for row in data["providers"]
    ):
        return "access_restricted"
    failure = jobs["failure"]
    if (
        source.get("id") == "equity_market"
        and (details or {}).get("status") == "capacity_deferred"
        and failed_job_contains(
            jobs, "equities/scheduled.py", details.get("checked_at")
        )
    ):
        return "capacity_deferred"
    if source.get("id") == "crypto_research" and (details or {}).get("latest_run"):
        status = details["status"]
        if status in {"partial", "incomplete"}:
            return "partial"
        if status in {"failed", "invalid_settings"}:
            return "failed"
        # A scoped recovery can settle the collector's errors while the scheduler
        # still has a failed command on record. A subsequent launch can fail before
        # it writes any collector diagnostics, so keep that failure visible.
        if failure:
            job = next(item for item in jobs["jobs"] if item["job"] == failure["step"])
            started = parse_time(job.get("started_at") or failure.get("at"))
            generated = parse_time(details["generated_at"])
            if started and generated and started > generated:
                return "failed"
    elif decision["state"] == "failed" or failure:
        reason = (failure or {}).get("reason") or ""
        return "provider_unavailable" if PROVIDER_OUTAGE.search(reason) else "failed"
    if tracked and not latest and not data["records"]:
        return "no_data"
    if decision["state"] in ("overdue", "missed"):
        return decision["state"]
    if decision.get("incomplete_publication"):
        return "partial"
    release_state = (decision.get("observation_release") or {}).get("state")
    if release_state in ("awaiting", "overdue"):
        return release_state
    if decision["state"] in ("awaiting", "due"):
        return decision["state"]
    if (details or {}).get("status") == "partial":
        return "partial"
    return "current"


def failed_job_contains(jobs, step, stamp):
    """The diagnostic was written during the job that produced the latest failure."""
    failure = jobs["failure"]
    if not failure or failure["step"] != step:
        return False
    job = next(item for item in jobs["jobs"] if item["job"] == step)
    times = (job.get("started_at"), stamp, failure.get("at"))
    started, checked, finished = (parse_time(value) for value in times)
    return (
        started is not None
        and checked is not None
        and finished is not None
        and started <= checked.replace(microsecond=0) <= finished
    )


def write(root=ROOT, now=None, scheduler_state=None):
    from backend.storage import for_root

    # Freshness probes can scan published histories for minutes. On APFS, keep
    # their reads off the live fundamentals file so normalization can commit.
    catalog = for_root(root).database_for(data_freshness.CATALOG_DATASET)
    with catalog.prefer_snapshot_reads():
        report = build(root, now, scheduler_state)
    write_json(Path(root) / REPORT, report)
    return report


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--print", action="store_true", help="print one line per source"
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="update recovery tasks after publishing the report",
    )
    args = parser.parse_args(argv)
    report = write()
    if args.reconcile:
        from backend.recovery.track import reconcile_sources

        reconcile_sources(ROOT, report)
    if args.print:
        for source in report["sources"]:
            schedule = source["schedule"]
            print(
                f"{source['id']:<20} {source['health']:<12} latest {str(source['latest_observation'])[:19]:<19} "
                f"next {str(schedule['next_attempt_at'] or schedule['next_release'])[:16]:<16} {schedule['rule']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

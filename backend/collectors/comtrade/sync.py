"""Restartable monthly backfill, bounded by run/day API budgets."""

from datetime import datetime, timezone
import hashlib
import json
import os
import time
from backend.common.app_settings import load_environment
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.system import append_run_log
from backend.common.file_lock import locked
from backend.collectors.comtrade.client import Client, BudgetReached, RunBudgetReached
from backend.common.quota import Quota, COMPLETE, PARTIAL_BUDGET, PARTIAL_QUOTA, ERROR
from backend.collectors.comtrade.mapping import VERSIONS, VERSION_CODES, iso
from backend.collectors.comtrade.adapter import load, SOURCE

DAY = 86400
BATCH = 30  # reporters per availability call: ~6k rows with full history, far below the 100k cap
OTHER_REFRESH = (
    27 * DAY
)  # priority availability is re-checked every run (at most daily), the rest about monthly
PRIORITY_SHARE = (
    3  # priority partitions fetched for each partition of the other reporters
)
DEFER = 30 * DAY  # a partition the API cannot serve completely is retried after this
MAX_DEFERRALS = 3  # more per run means a systemic fault (e.g. stale partner reference): stop instead


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def release_id(row):
    return {
        k: row.get(k)
        for k in (
            "datasetCode",
            "datasetChecksum",
            "lastReleased",
            "classificationCode",
            "totalRecords",
        )
    }


def rows_digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def intact(snapshot, period):
    """A committed partition is unchanged since validation; legacy ones are fully re-validated."""
    old = snapshot["periods"][period]
    if old.get("rows_sha256"):
        return old["rows_sha256"] == rows_digest(old["rows"])
    try:
        list(load(json.dumps({**snapshot, "periods": {period: old}}).encode()))
        return True
    except (ValueError, KeyError, TypeError):
        return False


def refresh_batches(reporters, priority, state, now, limit, size):
    """Stale availability caches, never-checked and oldest first; priority reporters ahead of the rest."""

    def age(r):
        return state["availability"].get(str(r["code"]), {}).get("checked_at", 0)

    due = [
        [
            r
            for r in reporters
            if (r["iso2"] in priority) == first
            and now - age(r) > (DAY if first else OTHER_REFRESH)
        ]
        for first in (True, False)
    ]
    batches = [
        sorted(group, key=age)[i : i + size]
        for group in due
        for i in range(0, len(group), size)
    ]
    return batches[:limit]


def interleave(queues):
    """Round-robin across reporter queues: one partition from each per round."""
    queues = [list(q) for q in queues if q]
    while queues:
        for queue in queues:
            yield queue.pop(0)
        queues = [q for q in queues if q]


def schedule(tasks, priority, served, order, share=PRIORITY_SHARE):
    """Fair fetch order for one run.

    Each reporter's queue holds revisions first, then missing months newest-first, so new releases
    precede history and history walks back towards the start period. Reporters least recently served
    go first in every round, which carries the rotation across budget-limited runs. Priority reporters
    get `share` partitions for each partition of the others, so neither group can starve.
    """
    queues = {}
    for task in sorted(tasks, key=lambda t: (t["refetch"], t["period"]), reverse=True):
        queues.setdefault(task["reporter"]["iso2"], []).append(task)

    def stream(first):
        codes = sorted(
            (c for c in queues if (c in priority) == first),
            key=lambda c: (served.get(c, ""), order[c]),
        )
        return interleave(queues[c] for c in codes)

    streams, done, result = [stream(True), stream(False)], set(), []
    while len(done) < 2:
        for index in [0] * share + [1]:
            if index in done:
                continue
            task = next(streams[index], None)
            if task is None:
                done.add(index)
            else:
                result.append(task)
    return result


def coverage(reporters, state, snapshots, start, current, pending):
    """Per-reporter published, stored and outstanding months; absent months are gaps, never zero."""
    result = {}
    for reporter in reporters:
        code, iso2 = str(reporter["code"]), reporter["iso2"]
        cache = state["availability"].get(code)
        stored = snapshots.get(iso2, set())
        published = (
            {
                str(r["period"]): r.get("classificationCode")
                for r in cache["rows"]
                if len(str(r["period"])) == 6 and start <= str(r["period"]) < current
            }
            if cache
            else {}
        )
        result[iso2] = dict(
            availability_checked_at=cache["checked_at"] if cache else None,
            published=len(published),
            stored=len(stored & set(published)),
            pending=pending.get(iso2, 0),
            unsupported_nomenclature=sum(v not in VERSIONS for v in published.values()),
            hs2007_partial_products=sum(v == "H3" for v in published.values()),
            earliest_published=min(published, default=None),
            earliest_stored=min(stored, default=None),
        )
    return result


def sync(root=ROOT, *, client=None, now=None, stop_after=None):
    """``stop_after``: seconds after which no further partition is requested; the next run continues."""
    began = time.monotonic()
    load_environment(root)
    key = os.getenv("COMTRADE_API_KEY", "")
    now = now or datetime.now(timezone.utc)
    client = client or Client(
        root, key, budget=int(os.getenv("COMTRADE_REQUEST_BUDGET", "100"))
    )
    local = root / "config/comtrade.local.json"
    config = read(local if local.exists() else root / "config/comtrade.json", {})
    reporters = config.get("reporters")
    if not reporters:
        raise ValueError("Configure authorized reporters in config/comtrade.local.json")
    selected = os.getenv("COMTRADE_REPORTERS")
    if selected:
        codes = {iso(x) for x in selected.split(",")}
        reporters = [r for r in reporters if r["iso2"] in codes]
        if codes - {r["iso2"] for r in reporters}:
            raise ValueError(
                "Requested country is not a current mapped Comtrade reporter"
            )
    priority = {iso(x) for x in config.get("priority_reporters", [])}
    order = {r["iso2"]: i for i, r in enumerate(reporters)}
    start = os.getenv("COMTRADE_START_PERIOD", "201001")
    if len(start) != 6 or not start.isdigit() or not 1 <= int(start[4:]) <= 12:
        raise ValueError("COMTRADE_START_PERIOD must be YYYYMM")
    state_path = root / "state/comtrade_sync.json"
    state = read(state_path, {"availability": {}})
    state.setdefault("deferred", {})
    public = getattr(client, "public", False) is True
    state["access_mode"] = "public_preview_partitioned" if public else "registered"
    clean = root / "data/clean/comtrade"
    current = now.strftime("%Y%m")
    tasks = []
    reviews = []
    stored = {}
    served = {}
    # Reserve most of each run for trade; batched calls refresh every priority reporter each run.
    request_budget = getattr(client, "budget", 100)
    refresh_limit = (
        min(20, max(1, request_budget // 4)) if isinstance(request_budget, int) else 20
    )
    quota = (
        client.quota
        if isinstance(getattr(client, "quota", None), Quota)
        else Quota(root, "comtrade")
    )
    quota.begin()
    cursor = None
    deferrals = 0
    pending = None
    try:
        # The public availability endpoint caps responses at 500 rows: one reporter per call there.
        for batch in refresh_batches(
            reporters,
            priority,
            state,
            now.timestamp(),
            refresh_limit,
            1 if public else BATCH,
        ):
            codes = {str(r["code"]) for r in batch}
            cursor = {"phase": "availability", "reporters": [r["iso2"] for r in batch]}
            body = client.request(
                "data/v1/getDa/C/M/HS",
                {"reporterCode": ",".join(str(r["code"]) for r in batch)},
            )
            if len(body["data"]) >= (500 if public else 100000) or body.get(
                "count", len(body["data"])
            ) != len(body["data"]):
                raise ValueError("Incomplete availability response")
            if {str(r["reporterCode"]) for r in body["data"]} - codes:
                raise ValueError("Wrong availability reporter")
            # A reporter absent from the response has published nothing: no partitions, not zero trade.
            for code in codes:
                state["availability"][code] = {
                    "checked_at": now.timestamp(),
                    "rows": [r for r in body["data"] if str(r["reporterCode"]) == code],
                }
            atomic_write_json(state, state_path)
        for reporter in reporters:
            code = str(reporter["code"])
            cache = state["availability"].get(code)
            path = clean / f"{reporter['iso2']}.json"
            snapshot = read(path, {"periods": {}})
            stored[reporter["iso2"]] = set(snapshot["periods"])
            served[reporter["iso2"]] = max(
                (p.get("fetched_at", "") for p in snapshot["periods"].values()),
                default="",
            )
            if not cache:
                continue
            available_periods = {str(r["period"]) for r in cache["rows"]}
            for missing in set(snapshot["periods"]) - available_periods:
                reviews.append(f"{reporter['iso2']}/{missing}")
            for row in cache["rows"]:
                period = str(row["period"])
                if (
                    not (len(period) == 6 and start <= period < current)
                    or row.get("classificationCode") not in VERSIONS
                ):
                    continue
                if str(row["reporterCode"]) != code or row.get("freqCode") != "M":
                    raise ValueError("Wrong availability reporter/frequency")
                availability = release_id(row)
                deferred = state["deferred"].get(f"{reporter['iso2']}/{period}")
                if (
                    deferred
                    and deferred["availability"] == availability
                    and now.timestamp() < deferred["retry_at"]
                ):
                    continue
                old = snapshot["periods"].get(period)
                if (
                    old is None
                    or old["availability"] != availability
                    or not intact(snapshot, period)
                ):
                    tasks.append(
                        dict(
                            period=period,
                            reporter=reporter,
                            availability=availability,
                            refetch=old is not None,
                        )
                    )
        ordered = schedule(tasks, priority, served, order)
        pending = {}
        for task in ordered:
            pending[task["reporter"]["iso2"]] = (
                pending.get(task["reporter"]["iso2"], 0) + 1
            )
        state["schedule"] = dict(
            pending_partitions=len(ordered),
            pending_priority=sum(t["reporter"]["iso2"] in priority for t in ordered),
            next=[f"{t['reporter']['iso2']}/{t['period']}" for t in ordered[:10]],
        )
        for index, task in enumerate(ordered):
            if stop_after and time.monotonic() - began > stop_after:
                raise RunBudgetReached(
                    f"time for this run used; {len(ordered) - index} partitions continue in the next run"
                )
            period, reporter, availability = (
                task["period"],
                task["reporter"],
                task["availability"],
            )
            iso2 = reporter["iso2"]
            products = list(VERSION_CODES[availability["classificationCode"]])
            # One call covers every HS code of the period's nomenclature, crude first (split only if truncated).
            cursor = {"reporter": iso2, "period": period, "hs": products}
            if index % 10 == 0:
                quota.save_cursor(cursor, pending_partitions=len(ordered) - index)
            client.archives = []
            client.release_identity = availability
            path = clean / f"{iso2}.json"
            try:
                rows = client.trade(reporter["code"], period, products)
                partition = dict(
                    rows=rows,
                    availability=availability,
                    raw=list(client.archives),
                    fetched_at=utc_now(),
                    rows_sha256=rows_digest(rows),
                )
                snapshot = read(
                    path,
                    {
                        "reporter_iso": iso2,
                        "reporter_note": reporter.get("source_note"),
                        "periods": {},
                    },
                )
                # Validate the candidate partition before committing; old observations survive interruption.
                list(
                    load(
                        json.dumps(
                            {**snapshot, "periods": {period: partition}}
                        ).encode()
                    )
                )
            except ValueError as exc:
                # Cache the failure (e.g. a still-capped atomic query) so one partition cannot block the backfill.
                deferrals += 1
                if deferrals > MAX_DEFERRALS:
                    raise
                state["deferred"][f"{iso2}/{period}"] = dict(
                    reason=str(exc)[:300],
                    availability=availability,
                    retry_at=now.timestamp() + DEFER,
                )
                atomic_write_json(state, state_path)
                append_run_log(
                    SOURCE,
                    iso2,
                    "deferred",
                    rows_after=0,
                    note=f"{period}: {str(exc)[:200]}",
                )
                continue
            snapshot["periods"][period] = partition
            atomic_write_json(snapshot, path)
            stored[iso2].add(period)
            pending[iso2] -= 1
            state["deferred"].pop(f"{iso2}/{period}", None)
            append_run_log(
                SOURCE,
                iso2,
                "ok",
                rows_after=len(rows),
                note=f"Complete partition {period}",
            )
        cursor = None
        state["status"] = (
            "up_to_date"
            if all(str(r["code"]) in state["availability"] for r in reporters)
            else "partial"
        )
        state["review_periods"] = sorted(reviews)
        if reviews:
            state["status"] = "review_required"
        state["detail"] = (
            "Availability checks rotate across reporters; unqueried countries are not zero."
        )
    except BudgetReached as exc:
        state["status"] = "partial"
        state["detail"] = str(exc)
        if pending is not None:
            state["coverage"] = coverage(
                reporters, state, stored, start, current, pending
            )
        atomic_write_json(state, state_path)
        if isinstance(exc, RunBudgetReached):
            quota.finish(PARTIAL_BUDGET, str(exc), cursor=cursor)
        else:
            quota.exhausted = quota.exhausted or str(exc)
            quota.finish(PARTIAL_QUOTA, str(exc), cursor=cursor)
        return
    except Exception as exc:
        state.update(status="error", detail=str(exc))
        atomic_write_json(state, state_path)
        quota.finish(ERROR, str(exc)[:300], cursor=cursor)
        raise
    state["coverage"] = coverage(reporters, state, stored, start, current, pending)
    atomic_write_json(state, state_path)
    quota.finish(COMPLETE, f"status {state['status']}", cursor=None)
    print(
        f"UN Comtrade: {state['status']}; {client.calls} requests; checkpoints retained"
    )


if __name__ == "__main__":
    try:
        with locked(ROOT, "comtrade"):
            sync()
    except Exception as exc:
        print(str(exc))
        raise SystemExit(1)

"""Bounded, rotating customs backfill with immutable responses and revision lineage."""

from pathlib import Path
import sys
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
import requests
from backend.common.app_settings import load_environment
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.quota import (
    Limit,
    Quota,
    QuotaExhausted,
    SyncStateCorrupt,
    COMPLETE,
    PARTIAL_BUDGET,
    PARTIAL_QUOTA,
    ERROR,
)
from backend.collectors.petroleum_trade.normalize import comext, EU27
from backend.collectors.petroleum_trade.partitions import (
    NORMALIZATION_VERSION,
    mapping_digest,
    read,
    commit,
)
from backend.collectors.petroleum_trade.census_fetch import (
    fetch as fetch_census,
    normalize as normalize_census,
    PartitionPending,
    RunBudgetReached,
    InvalidCensusResponse,
    CensusAccessBlocked,
)

from backend.common.data_providers import collection_url

COMEXT = "https://ec.europa.eu/eurostat/api/comext/dissemination/statistics/1.0/data/DS-045409"
CENSUS = "https://api.census.gov/data/timeseries/intltrade/"


def tasks(mapping, now):
    start = mapping["start"]
    # The 2021 pre-invasion reference is collected early, then the recent history.
    years = list(range(int(start[:4]), now.year + 1))
    priority = [now.year, 2021, now.year - 1]
    years.sort(key=lambda y: (priority.index(y) if y in priority else 3, -y))
    for year in years:
        since, until = (
            max(start, f"{year}-01"),
            min(now.strftime("%Y-%m"), f"{year}-12"),
        )
        for reporter in mapping["reporters"]:
            if reporter != "EU27_2020" and reporter not in EU27 - {"EL"}:
                raise ValueError(
                    "Only EU27_2020 or individual national reporters supported"
                )
            family = lambda r: "crude" if r["product"] == "condensate" else r["product"]
            for native_flow in ("1", "2"):
                for product in dict.fromkeys(family(r) for r in mapping["cn8"]):
                    codes = [r["code"] for r in mapping["cn8"] if family(r) == product]
                    params = [
                        ("freq", "M"),
                        ("reporter", reporter),
                        ("flow", native_flow),
                        ("sinceTimePeriod", since),
                        ("untilTimePeriod", until),
                    ]
                    params += [("product", c) for c in codes]
                    yield dict(
                        id=f"comext-{reporter}-{product}-{year}"
                        + ("-exports" if native_flow == "2" else ""),
                        source="Comext",
                        url=COMEXT,
                        params=params,
                        reporter=reporter,
                        start=since,
                        end=until,
                        codes=codes,
                        native_flow=native_flow,
                    )
    # Monthly HS10 preserves published quantities; district rows are a separate scope.
    current = now.year * 12 + now.month - 1
    first = max(2013 * 12, int(start[:4]) * 12 + int(start[5:]) - 1)
    for month in range(current - 1, first - 1, -1):
        year, m = divmod(month, 12)
        period = f"{year}-{m + 1:02d}"
        for flow in ("imports", "exports"):
            commodity = "I_COMMODITY" if flow == "imports" else "E_COMMODITY"
            quantity = "GEN_QY" if flow == "imports" else "QTY_"
            value = "GEN_VAL_MO" if flow == "imports" else "ALL_VAL_MO"
            fields = [
                "CTY_CODE",
                "CTY_NAME",
                "DISTRICT",
                "DIST_NAME",
                commodity,
                commodity + "_LDESC",
                value,
                "UNIT_QY1",
                "UNIT_QY2",
            ]
            fields += [
                f"{quantity}{i}_MO{suffix}" for i in (1, 2) for suffix in ("", "_FLAG")
            ]
            for heading in ("2709", "2710", "2711", "2713"):
                for scope in ("national", "district", "port"):
                    params = dict(
                        get=",".join(fields),
                        time=period,
                        COMM_LVL="HS10",
                        SUMMARY_LVL="DET",
                        CTY_CODE="*",
                        DISTRICT="-" if scope == "national" else "*",
                    )
                    params[commodity] = heading + "*"
                    if scope == "port":
                        port_fields = [
                            "CTY_CODE",
                            "CTY_NAME",
                            "PORT",
                            "PORT_NAME",
                            commodity,
                            commodity + "_LDESC",
                            value,
                            "AIR_WGT_MO",
                            "VES_WGT_MO",
                        ]
                        params = dict(
                            get=",".join(port_fields),
                            time=period,
                            COMM_LVL="HS6",
                            SUMMARY_LVL="DET",
                            CTY_CODE="*",
                            PORT="*",
                        )
                        params[commodity] = heading + "*"
                    yield dict(
                        id=f"census-{flow}-{heading}-{scope}-{period}",
                        source="Census",
                        url=CENSUS + flow + ("/porths" if scope == "port" else "/hs"),
                        params=params,
                        flow=flow,
                        period=period,
                        scope=scope,
                        heading=heading,
                    )


def renormalize(root, manifest, mapping):
    """Rebuild stale normalized snapshots from verified raw evidence, without requests."""
    digests = {
        source: mapping_digest(root, source)
        for source in {e["source"] for e in manifest["partitions"].values()}
    }
    legacy_global = mapping_digest(root, "EPDK regulatory")
    rebuilt = 0
    for entry in list(manifest["partitions"].values()):
        mapping_sha = digests[entry["source"]]
        if (
            entry.get("mapping_sha256") == mapping_sha
            and entry.get("normalization_version") == NORMALIZATION_VERSION
        ):
            continue
        content = (root / entry["file"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError("Trade snapshot checksum mismatch")
        envelope = json.loads(content)
        task = envelope["task"]
        raw = (root / envelope["raw"]).read_bytes()
        if "url" not in task and task["source"] in ("Comext", "Census"):
            task["url"] = (
                COMEXT
                if task["source"] == "Comext"
                else CENSUS
                + task["flow"]
                + ("/porths" if task["scope"] == "port" else "/hs")
            )
        if hashlib.sha256(raw).hexdigest() != entry["raw_sha256"]:
            raise ValueError("Raw trade checksum mismatch")
        if (
            task["source"] != "EPDK regulatory"
            and entry.get("mapping_sha256") == legacy_global
            and entry.get("normalization_version") == NORMALIZATION_VERSION
        ):
            # The previous global digest included Turkey-only country aliases.
            # Verified snapshots of other sources need a metadata migration only.
            rows = envelope["rows"]
        elif task["source"] == "EPDK regulatory":
            from backend.collectors.petroleum_trade.epdk import report, annex

            rows = (report if task["kind"] in ("pdf", "report") else annex)(raw, task)
        elif task["source"] in ("Japan Customs", "Korea Customs", "India TradeStat"):
            from backend.collectors.petroleum_trade.national import japan, korea, india

            config = read(root / "config/bilateral_trade.json", {})
            rows = {
                "Japan Customs": japan,
                "Korea Customs": korea,
                "India TradeStat": india,
            }[task["source"]](raw, task, config)
        else:
            body = json.loads(raw)
            if task["source"] == "Comext":
                rows = comext(
                    body,
                    mapping,
                    task["reporter"],
                    task["start"],
                    task["end"],
                    native_flow=task.get("native_flow", "1"),
                )
            else:
                rows = normalize_census(body, mapping, task)
        commit(
            root,
            manifest,
            task,
            raw,
            rows,
            fetched_at=envelope.get("fetched_at"),
            persist_manifest=False,
        )
        rebuilt += 1
        if rebuilt % 50 == 0:
            atomic_write_json(
                manifest, root / "data/clean/petroleum_trade/manifest.json"
            )
    if rebuilt:
        atomic_write_json(manifest, root / "data/clean/petroleum_trade/manifest.json")


# Census publishes month M about five weeks after it ends; younger months may be unreleased.
RELEASE_WINDOW_DAYS = 75
CONSECUTIVE_FAILURE_STOP = (
    2  # outage guard: two failed requests in a row stop the source
)
# Negative-cache backoff in days: (first delay, cap). Unreleased months are probed often and cheaply.
BACKOFF = {
    "unpublished": (1, 3),
    "no_data": (2, 30),
    "rejected": (7, 30),
    "error": (1, 7),
}


def period_key(task):
    return (
        f"census-{task['flow']}-{task['period']}"
        if task["source"] == "Census"
        else None
    )


def is_probe(task):
    """The national crude partition stands for its whole flow-month when release status is unknown."""
    return (
        task["source"] == "Census"
        and task["scope"] == "national"
        and task["heading"] == "2709"
    )


def defer(availability, key, status, now, detail=None):
    old = availability.get(key, {})
    attempts = (old.get("attempts") or 1) + 1 if old.get("status") == status else 1
    first, cap = BACKOFF[status]
    entry = dict(
        status=status,
        attempts=attempts,
        first_checked_at=old.get("first_checked_at")
        or old.get("checked_at")
        or utc_now(),
        checked_at=utc_now(),
        retry_after=(
            now + timedelta(days=min(cap, first * 2 ** (attempts - 1)))
        ).isoformat(),
    )
    if detail:
        entry["detail"] = detail
    availability[key] = entry


def deferred(availability, task, now):
    """Negative-cache entry that defers this partition now, if any (its own or its unreleased month)."""
    for key in (task["id"], period_key(task)):
        entry = availability.get(key) if key else None
        if entry and entry.get("retry_after", "") > now.isoformat():
            return entry
    return None


def prune(availability, planned, now):
    """Bounded cache: only planned, uncommitted partitions and recent month keys survive."""
    window = (now - timedelta(days=RELEASE_WINDOW_DAYS * 2)).strftime("%Y-%m")
    ids = {t["id"] for t in planned}
    months = {period_key(t) for t in planned if t["source"] == "Census"}
    for key in list(availability):
        if key in months and key[-7:] < window or key not in months and key not in ids:
            availability.pop(key)


def order(selected, manifest, availability, now):
    """Missing partitions newest first, then due retries of older history, then the revision audit.
    Retries are only reached once their backoff expires, so none can hold the head of the queue;
    recent months keep their place so a transient failure does not wait for the whole backfill."""
    window = (now - timedelta(days=RELEASE_WINDOW_DAYS)).strftime("%Y-%m")

    def rank(item):
        index, task = item
        stored = manifest["partitions"].get(task["id"])
        if stored:
            return (2, stored.get("checked_at", ""), index)
        retry = availability.get(task["id"])
        return (
            (1, retry.get("checked_at", ""), index)
            if retry and task.get("period", task.get("end", "")) < window
            else (0, "", index)
        )

    return [t for _, t in sorted(enumerate(selected), key=rank)]


# Whole-service access block (CensusAccessBlocked): one probe request per pause, never one 403 per partition.
CENSUS_ACCESS = "state/census_access.json"
BLOCK_BACKOFF_HOURS = (6, 12, 24, 48, 72)


def census_block(root, now):
    """The current access-block record when its pause has not expired, else None."""
    state = read(Path(root) / CENSUS_ACCESS, {})
    until = state.get("blocked_until")
    return (
        state
        if state.get("status") == "blocked"
        and until
        and datetime.fromisoformat(until) > now
        else None
    )


def record_census_block(root, now, reason):
    previous = read(Path(root) / CENSUS_ACCESS, {})
    count = (
        previous.get("consecutive_blocks", 0)
        if previous.get("status") == "blocked"
        else 0
    ) + 1
    hours = BLOCK_BACKOFF_HOURS[min(count, len(BLOCK_BACKOFF_HOURS)) - 1]
    state = dict(
        status="blocked",
        reason=reason,
        http_status=403,
        consecutive_blocks=count,
        blocked_since=previous.get("blocked_since")
        if previous.get("status") == "blocked"
        else now.isoformat(),
        last_attempt_at=now.isoformat(),
        blocked_until=(now + timedelta(hours=hours)).isoformat(),
        action="Access is refused for the whole service from this host; no workaround is attempted. Check from another "
        "network or contact the Census API team; stored history is retained.",
    )
    atomic_write_json(state, Path(root) / CENSUS_ACCESS)
    return state


def census_unblocked(root, availability, now):
    """A Census answer arrived: end any block and re-queue partitions that only failed because of it."""
    path = Path(root) / CENSUS_ACCESS
    previous = read(path, {})
    if previous.get("status") == "blocked":
        atomic_write_json(
            dict(status="ok", last_success_at=now.isoformat(), previous_block=previous),
            path,
        )
    lost = [
        k
        for k, e in availability.items()
        if k.startswith("census-") and str(e.get("detail", "")).startswith("HTTP 403")
    ]
    for key in lost:
        availability.pop(key)
    return len(lost)


# Local per-day stop shared by every run that calls Census (weekly petroleum_trade, census_daily.py).
CENSUS_DAILY_REQUEST_CAP = 120


def census_quota(root):
    """No fixed daily quota is published for keyed Census access (keyless: 500/IP/day). A local daily cap is always
    counted across weekly, daily and manual runs. The smaller of CENSUS_DAILY_REQUEST_CAP and
    CENSUS_DAILY_BUDGET applies (each defaults to 120)."""
    cap = min(
        int(
            os.getenv("CENSUS_DAILY_REQUEST_CAP", "").strip()
            or CENSUS_DAILY_REQUEST_CAP
        ),
        int(os.getenv("CENSUS_DAILY_BUDGET", "").strip() or CENSUS_DAILY_REQUEST_CAP),
    )
    return Quota(root, "census", (Limit("requests", "day", cap, cap),))


def sync(
    root=ROOT,
    *,
    budget=12,
    transport=requests.get,
    now=None,
    sources=("Comext", "Census"),
    national=True,
    publish=True,
):
    root = Path(root)
    if budget < 1:
        raise ValueError("Request budget must be positive")
    load_environment(root)
    now = now or datetime.now(timezone.utc)
    mapping = read(root / "config/petroleum_trade.json", {})
    manifest = read(
        root / "data/clean/petroleum_trade/manifest.json",
        {"schema_version": 1, "partitions": {}},
    )
    renormalize(root, manifest, mapping)
    ledger_path = root / "state/petroleum_trade_requests.json"
    ledger = read(ledger_path, {})
    day = now.date().isoformat()
    if ledger.get("day") != day:
        ledger = {"day": day, "calls": 0}
    availability_path = root / "state/petroleum_trade_availability.json"
    availability = read(availability_path, {})
    health = {"attempted_at": utc_now(), "sources": {}, "errors": []}
    key = os.getenv("CENSUS_API_KEY", "")
    all_tasks = list(tasks(mapping, now))
    prune(availability, all_tasks, now)
    calls = 0
    # Sources that delivered nothing. One failed partition, or Census blocking this host, leaves partial coverage:
    # the rest is collected and the partition retries on its own, so the run itself has not failed.
    failed = []
    for source in sources:
        selected = order(
            [t for t in all_tasks if t["source"] == source], manifest, availability, now
        )
        if source == "Census" and not key:
            health["sources"][source] = {
                "status": "credentials_missing",
                "detail": "CENSUS_API_KEY required; cached history retained.",
            }
            continue
        # Reserve a quarter of the budget for recent Census partitions during long backfills.
        if source == "Census":
            recent = [
                t
                for t in selected
                if t["period"] >= (now - timedelta(days=100)).strftime("%Y-%m")
                and t["id"] in manifest["partitions"]
                and manifest["partitions"][t["id"]]["checked_at"][:10]
                < (now - timedelta(days=7)).date().isoformat()
            ]
            refresh = recent[: max(1, budget // 4)]
            ids = {t["id"] for t in refresh}
            selected = refresh + [t for t in selected if t["id"] not in ids]
        if source == "Census":
            # Resume one old work slice, leaving the rest of the run for untouched history.
            checkpoints = root / "state/census_parts"
            pending = [
                t for t in selected if (checkpoints / (t["id"] + ".json")).exists()
            ]
            pending.sort(
                key=lambda t: (checkpoints / (t["id"] + ".json")).stat().st_mtime_ns
            )
            ids = {t["id"] for t in pending}
            fresh = [t for t in selected if t["id"] not in ids]
            selected = (
                pending[:1] + fresh + pending[1:] if budget >= 2 else fresh + pending
            )
        source_calls = 0
        failures = 0
        committed = 0
        if source == "Census":
            block = census_block(root, now)
            if block:
                # Paused: no request (not even a quota reservation) until the backoff expires.
                detail = f"{block['reason']}; since {block['blocked_since']}; paused until {block['blocked_until']}"
                print(f"CENSUS: BLOCKED; 0 requests; {detail}")
                health["sources"][source] = {
                    "status": "blocked",
                    "partitions": sum(
                        t["id"] in manifest["partitions"] for t in selected
                    ),
                    "planned_partitions": len(selected),
                    "requests": 0,
                    "blocked_since": block["blocked_since"],
                    "blocked_until": block["blocked_until"],
                    "detail": detail
                    + ". Stored history retained; absent cells are not zero.",
                }
                health["errors"].append(
                    {"partition": "census-access", "detail": detail}
                )
                continue
        quota = census_quota(root) if source == "Census" else None
        quota_stop = None
        outage = False
        try:
            if quota:
                quota.begin()
        except SyncStateCorrupt as exc:
            # Census only: no requests without trustworthy quota/checkpoint state; other sources continue.
            print(f"CENSUS: ERROR; {exc}", file=sys.stderr)
            health["sources"][source] = {"status": "error", "detail": str(exc)}
            health["errors"].append(
                {"partition": "census-sync-state", "detail": str(exc)}
            )
            failed.append(source)
            continue

        def published(task):
            prefix = f"census-{task['flow']}-"
            return any(
                k.startswith(prefix) and k.endswith(task["period"]) and e["records"]
                for k, e in manifest["partitions"].items()
            )

        for task in selected:
            # Live check: a month found unreleased earlier in this run defers its remaining partitions.
            if deferred(availability, task, now):
                continue
            if source_calls >= budget or ledger["calls"] >= 400:
                break  # our per-run/day safety cap, not the provider's quota
            if quota:
                quota.save_cursor({"partition": task["id"]})
            params = task["params"]
            if source == "Census":
                params = {**params, "key": key}
            fetched = False
            try:

                def reserve():
                    nonlocal calls, source_calls
                    if source_calls >= budget or ledger["calls"] >= 400:
                        raise RunBudgetReached()
                    if quota:
                        quota.acquire()
                    calls += 1
                    source_calls += 1
                    ledger["calls"] += 1
                    atomic_write_json(ledger, ledger_path)

                checkpoint_path = None
                if source == "Census":
                    response, checkpoint_path = fetch_census(
                        root,
                        task,
                        mapping,
                        transport,
                        key,
                        reserve,
                        quota,
                        split=availability.get(task["id"], {}).get("detail")
                        == "ReadTimeout",
                        max_calls=min(budget, 4, max(2, budget // 4)),
                    )
                else:
                    reserve()
                    response = transport(
                        collection_url(task["url"], root=root),
                        params=params,
                        timeout=(15, 90),
                        allow_redirects=False,
                    )
                if source == "Census" and response.status_code in (200, 204):
                    requeued = census_unblocked(root, availability, now)
                    if requeued:
                        print(
                            f"CENSUS: access restored; {requeued} partitions deferred by the block re-queued"
                        )
                if source == "Census" and response.status_code == 204:
                    # Empty answer: the service works. Unreleased recent month -> one cheap probe per flow-month;
                    # otherwise only this partition backs off. Stored history is never replaced by it.
                    if checkpoint_path:
                        checkpoint_path.unlink(missing_ok=True)
                    failures = 0
                    committed += 1
                    recent = task["period"] >= (
                        now - timedelta(days=RELEASE_WINDOW_DAYS)
                    ).strftime("%Y-%m")
                    if recent and is_probe(task) and not published(task):
                        defer(availability, period_key(task), "unpublished", now)
                    else:
                        defer(availability, task["id"], "no_data", now)
                    atomic_write_json(availability, availability_path)
                    continue
                if response.status_code != 200:
                    raise ValueError(f"HTTP {response.status_code}; partition retained")
                body = response.json()
                fetched = True
                if source == "Comext":
                    rows = comext(
                        body,
                        mapping,
                        task["reporter"],
                        task["start"],
                        task["end"],
                        native_flow=task.get("native_flow", "1"),
                    )
                    actual = set(body["dimension"]["product"]["category"]["index"])
                    if not actual <= set(task["codes"]):
                        raise ValueError("Unexpected Comext product selection")
                else:
                    rows = normalize_census(body, mapping, task)
                # A new no-data partition is explicit coverage, not zero. Never erase good history with it.
                old = manifest["partitions"].get(task["id"])
                if not rows and old and old["records"]:
                    raise ValueError("Empty replacement refused; review required")
                commit(root, manifest, task, response.content, rows)
                committed += 1
                if checkpoint_path:
                    checkpoint_path.unlink(missing_ok=True)
                failures = 0
                availability.pop(task["id"], None)
                if period_key(task) and rows:
                    availability.pop(period_key(task), None)
                atomic_write_json(availability, availability_path)
            except RunBudgetReached:
                break
            except PartitionPending:
                # A size-related timeout is local to this task, not evidence of a source outage.
                failures = 0
                continue
            except QuotaExhausted as exc:
                quota_stop = str(exc)
                break
            except CensusAccessBlocked as exc:
                # Not this partition's fault: it is not deferred. The whole source pauses with a growing backoff.
                block = record_census_block(root, now, str(exc))
                detail = f"{block['reason']}; since {block['blocked_since']}; paused until {block['blocked_until']}"
                print(f"CENSUS: BLOCKED; {detail}")
                health["errors"].append(
                    {"partition": "census-access", "detail": detail}
                )
                outage = True
                break
            except Exception as exc:
                if isinstance(exc, InvalidCensusResponse):
                    fetched = True
                # Requests exceptions can contain credentials in URLs. Do not persist their message.
                detail = (
                    str(exc)
                    if isinstance(exc, ValueError)
                    and not isinstance(exc, requests.RequestException)
                    else type(exc).__name__
                )
                detail = detail.replace(key, "[redacted]") if key else detail
                health["errors"].append({"partition": task["id"], "detail": detail})
                # A failed partition backs off on its own so it cannot hold the head of the queue.
                defer(
                    availability,
                    task["id"],
                    "rejected" if fetched else "error",
                    now,
                    detail,
                )
                atomic_write_json(availability, availability_path)
                if fetched and isinstance(exc, ValueError):
                    failures = 0
                    continue
                if source == "Census" and isinstance(exc, requests.ReadTimeout):
                    failures = 0
                    continue
                failures += 1
                if failures >= CONSECUTIVE_FAILURE_STOP:
                    outage = True
                    break  # No request storm on outages.
        done = sum(t["id"] in manifest["partitions"] for t in selected)
        errors = [
            e for e in health["errors"] if e["partition"].startswith(source.lower())
        ]
        waiting = [
            t
            for t in selected
            if t["id"] not in manifest["partitions"] and deferred(availability, t, now)
        ]
        pending = [
            t["id"]
            for t in selected
            if t["id"] not in manifest["partitions"]
            and not deferred(availability, t, now)
        ]
        blocked = census_block(root, now) if source == "Census" else None
        if errors and not committed and not blocked:
            failed.append(source)
        health["sources"][source] = {
            "status": "blocked"
            if blocked
            else "error"
            if errors
            else "partial"
            if done < len(selected) or quota_stop
            else "ok",
            "partitions": done,
            "planned_partitions": len(selected),
            "requests": source_calls,
            "awaiting_data_partitions": len(waiting),
            "unreleased_months": sorted(
                k
                for k, e in availability.items()
                if e.get("status") == "unpublished"
                and k.startswith(source.lower() + "-")
            ),
            "next_partitions": pending[:5],
            "detail": "Rotating backfill and revision audit; absent cells are not zero."
            + (f" Quota stop: {quota_stop}; resumes next run." if quota_stop else "")
            + (
                f" Access blocked ({blocked['reason']}); paused until {blocked['blocked_until']}; partitions not marked failed."
                if blocked
                else " Stopped after consecutive request failures; failed partitions back off."
                if outage
                else ""
            ),
        }
        if blocked:
            health["sources"][source].update(
                blocked_since=blocked["blocked_since"],
                blocked_until=blocked["blocked_until"],
            )
        if quota:
            status = (
                PARTIAL_QUOTA
                if quota_stop
                else ERROR
                if errors
                else PARTIAL_BUDGET
                if pending
                else COMPLETE
            )
            quota.finish(
                status,
                f"{done}/{len(selected)} partitions committed",
                cursor={"partition": pending[0]} if pending else None,
            )
    health["finished_at"] = utc_now()
    if set(sources) != {"Comext", "Census"} or not national:
        # A partial run keeps the last health of the sources it did not touch.
        previous = read(root / "state/petroleum_trade_health.json", {})
        kept = {
            n: h
            for n, h in previous.get("sources", {}).items()
            if n not in health["sources"]
        }
        health["errors"] = [
            e
            for e in previous.get("errors", [])
            if not e["partition"].startswith(tuple(s.lower() for s in sources))
        ] + health["errors"]
        health["sources"] = {**kept, **health["sources"]}
    if national:
        from backend.collectors.petroleum_trade.national import sync_national

        national_health = sync_national(
            root, budget=min(budget, 4), transport=transport, now=now
        )
        health["sources"].update(national_health)
        health["errors"].extend(
            dict(partition=name, detail=h["detail"])
            for name, h in national_health.items()
            if h["status"] == "error"
        )
        failed += [
            name
            for name, h in national_health.items()
            if h["status"] == "error" and not h.get("partitions")
        ]
    if len(sources) == 1 and not national and health["errors"]:
        failed = list(sources)
    health["status"] = "failed" if failed else "partial" if health["errors"] else "ok"
    atomic_write_json(health, root / "state/petroleum_trade_health.json")
    if not publish:
        print(json.dumps(health, indent=2))
        return bool(failed)
    from backend.collectors.petroleum_trade.prepare import prepare

    try:
        prepare(root)
    except Exception as exc:
        health["errors"].append(
            {
                "partition": "preparation",
                "detail": f"Frontend preparation failed ({type(exc).__name__}); previous publication retained.",
            }
        )
        atomic_write_json(health, root / "state/petroleum_trade_health.json")
        raise
    print(json.dumps(health, indent=2))
    return bool(failed)


if __name__ == "__main__":
    load_environment(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--budget",
        type=int,
        default=int(os.getenv("PETROLEUM_TRADE_REQUEST_BUDGET", "12")),
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-only", action="store_true")
    modes.add_argument("--national-only", action="store_true")
    modes.add_argument(
        "--india-only", action="store_true", help="Resume India backfill independently"
    )
    modes.add_argument(
        "--census-only",
        action="store_true",
        help="Resume US Census backfill independently",
    )
    modes.add_argument(
        "--epdk-only",
        action="store_true",
        help="Resume regulatory Turkey backfill independently",
    )
    # The scheduled job is always followed by the tier's 'petroleum_trade/sync.py --prepare-only' stage
    # (orchestration/tiers.py, config/data_sources.json). Preparing here as well rebuilt the full history twice
    # per run: on 2026-11-12..15 both passes hit their timeouts (2 h job, 1 h stage) on every run.
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Also prepare/publish after the default collection run (manual use)",
    )
    args = parser.parse_args()
    if not args.prepare_only and args.budget < 1:
        parser.error("--budget must be positive")
    with locked(ROOT, "petroleum_trade"):
        if args.prepare_only:
            from time import perf_counter

            started = perf_counter()
            from backend.common.heavy_slot import YIELDED
            from backend.collectors.petroleum_trade.prepare import (
                PreparationYielded,
                prepare,
            )

            renormalize(
                ROOT,
                read(
                    ROOT / "data/clean/petroleum_trade/manifest.json",
                    {"partitions": {}},
                ),
                read(ROOT / "config/petroleum_trade.json", {}),
            )
            print(
                f"PETROLEUM RENORMALIZATION seconds={perf_counter() - started:.2f}",
                flush=True,
            )
            try:
                prepare(ROOT)
            except PreparationYielded as stopped:
                print(f"PETROLEUM PREPARE yielded after {stopped}", flush=True)
                raise SystemExit(YIELDED) from None
        elif args.india_only or args.epdk_only:
            if args.india_only:
                from backend.collectors.petroleum_trade.national import sync_india

                name = "India TradeStat"
                status = sync_india(ROOT, budget=args.budget)
            else:
                from backend.collectors.petroleum_trade.epdk import sync as sync_epdk

                name = "EPDK regulatory"
                status = sync_epdk(ROOT, budget=args.budget, transport=requests.get)
            health = read(ROOT / "state/bilateral_trade_health.json", {"sources": {}})
            health["sources"][name] = status
            health["attempted_at"] = utc_now()
            atomic_write_json(health, ROOT / "state/bilateral_trade_health.json")
            from backend.collectors.petroleum_trade.prepare import prepare

            renormalize(
                ROOT,
                read(
                    ROOT / "data/clean/petroleum_trade/manifest.json",
                    {"partitions": {}},
                ),
                read(ROOT / "config/petroleum_trade.json", {}),
            )
            prepare(ROOT)
            print(json.dumps(status, indent=2))
            raise SystemExit(status["status"] == "error")
        elif args.national_only:
            from backend.collectors.petroleum_trade.national import sync_national
            from backend.collectors.petroleum_trade.prepare import prepare

            health = sync_national(budget=args.budget)
            renormalize(
                ROOT,
                read(
                    ROOT / "data/clean/petroleum_trade/manifest.json",
                    {"partitions": {}},
                ),
                read(ROOT / "config/petroleum_trade.json", {}),
            )
            prepare(ROOT)
            raise SystemExit(any(h["status"] == "error" for h in health.values()))
        elif args.census_only:
            raise SystemExit(
                sync(budget=args.budget, sources=("Census",), national=False)
            )
        else:
            raise SystemExit(sync(budget=args.budget, publish=args.publish))

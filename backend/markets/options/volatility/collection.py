"""Incremental and historical collection inside the existing Research scheduler."""

from collections import Counter
from datetime import date, datetime, timedelta
from time import monotonic

import requests

from backend.common.common import atomic_write_json, read_json
from backend.common.data_providers import ProviderDisabled
from backend.common.redaction import redact_sensitive_text
from backend.markets.equities.broker import BrokerDeferred
from backend.markets.equities.providers import Unavailable
from backend.markets.options.availability import availability_status
from backend.markets.options.models import GatewayError
from backend.storage.locks import LockTimeout

from . import providers
from .futures_daily import futures_snapshot
from .sessions import DAY

STATE = "state/historical_volatility.json"
SOURCE_ERRORS = (
    Unavailable,
    ProviderDisabled,
    GatewayError,
    requests.RequestException,
    ValueError,
)
RETRY = timedelta(hours=1)
BROKER_SOURCES = {"ibkr_daily", "ibkr_index", "ibkr_future"}


def collect_daily(
    history, target, adapters, start, end, now, *, existing=None, broker_open=True
):
    """Fill each requested session in priority order, retaining the actual source."""
    missing = set(target.sessions.dates(start, end))
    existing = dict(existing or {})
    missing.difference_update(existing)
    attempts, rows = {}, []
    deferred = False
    unavailable = set()
    for source in target.sources:
        if not missing:
            break
        if not broker_open and source in BROKER_SOURCES:
            continue
        try:
            if source == "ibkr_future":
                if end not in missing or not target.sessions.captures(end, now):
                    continue
                candidates = adapters[source](target, end, end, now)
            else:
                candidates = adapters[source](target, min(missing), max(missing), now)
        except SOURCE_ERRORS as error:
            deferred |= isinstance(error, BrokerDeferred)
            if not isinstance(error, BrokerDeferred):
                unavailable.add(source)
            attempts[source] = redact_sensitive_text(str(error))[:300]
            continue
        compatible = [
            row
            for row in candidates
            if row.series.underlying == target.underlying
            and row.session_date in missing
        ]
        rows.extend(compatible)
        covered = {
            row.session_date
            for row in compatible
            if row.series.tenor_days == target.tenor_days
        }
        existing.update(dict.fromkeys(covered, source))
        missing -= covered
        attempts[source] = f"{len(covered)} sessions"
    written = history.append(rows, skip_unchanged=True)
    return dict(
        expected=end,
        written=written,
        missing=sorted(missing),
        attempts=attempts,
        source=existing.get(end),
        through=max(existing, default=None),
        deferred=deferred and bool(missing),
        unavailable=unavailable == set(target.sources),
    )


def adapters(root, history, feeds, deribit):
    ibkr, yahoo = feeds.get("ibkr"), feeds.get("yahoo")
    return {
        "ibkr_index": lambda target, start, end, now: providers.listed_index(
            root, ibkr, target, start, end, now, "ibkr"
        ),
        "yahoo_index": lambda target, start, end, now: providers.listed_index(
            root, yahoo, target, start, end, now, "yahoo"
        ),
        "deribit_index": lambda target, start, end, now: providers.deribit_index(
            deribit, target, start, end, now
        ),
        "options_archive": lambda target, start, end, now: providers.archived_futures(
            history, target, start, end, now
        ),
        "ibkr_future": lambda target, start, end, now: futures_snapshot(
            root, ibkr, target, end, now
        ),
    }


def native_equity(root, store, feed, target, now, expected, stored):
    from backend.markets.equities import volatility as equity

    if feed is None:
        raise Unavailable("IBKR equity history is unavailable")

    sessions = set(target.sessions.dates(expected - 10 * DAY, expected))
    missing = sessions
    if "missing" in stored:
        dates = set(map(str, stored["missing"]))
        missing = {day for day in sessions if str(day) in dates}
    attempt = {}
    if missing:
        attempt = equity.collect_one(
            root,
            store,
            target.item,
            feed,
            now,
            expected=expected,
            repair_iv=True,
            missing_iv_dates=missing,
            fields=("iv",),
        ).get("iv", {})
    last = attempt.get("last") or ""
    through = max(str(stored.get("through") or ""), last) or None
    current = through == str(expected)
    # The batched storage reconciliation below supplies the exact remaining gaps.
    if current:
        missing.discard(expected)
    return dict(
        expected=expected,
        through=through,
        source="ibkr_daily" if current else None,
        deferred=attempt.get("status") == "deferred",
        missing=sorted(missing),
        attempts={"ibkr_daily": attempt},
    )


def due(target, prior, expected, now, *, broker_open=True):
    if target.retirement(now):
        return False
    live_only = target.sources == ("ibkr_future",)
    in_window = target.sessions.captures(expected, now)
    if live_only and not in_window:
        return False
    if not prior.get("checked_at") or prior.get("attempted_session") != str(expected):
        return True
    if broker_open and prior.get("broker_closed_at_check") and prior.get("missing"):
        return True
    if prior.get("deferred"):
        return True
    if prior.get("source"):
        if not prior.get("missing"):
            return False
        # A short daily request already spans the recent gap. Do not fetch it
        # every hour when the publisher has returned all the bars it has.
        if BROKER_SOURCES.issuperset(target.sources):
            return False
    if in_window and not prior.get("source"):
        return True
    return now - datetime.fromisoformat(prior["checked_at"]) >= RETRY


def reconcile_coverage(history, equity_store, targets, expected, report, now):
    """Report durable observations even for instruments deferred by broker capacity."""
    native = {
        key: target.item
        for key, target in targets.items()
        if target.sources == ("ibkr_daily",)
    }
    if native and equity_store.db.path.exists():
        with equity_store.db.read() as con:
            equity = con.execute(
                """
                WITH requested AS (
                    SELECT unnest(?) AS key, unnest(?) AS id,
                           unnest(?) AS reference, unnest(?) AS expected
                )
                SELECT r.key, max(v.session_date),
                       list(v.session_date) FILTER (
                           WHERE v.session_date >= r.expected - 10
                       )
                FROM requested r
                LEFT JOIN equity_implied_volatility v ON
                    v.instrument_id = r.id AND v.reference = r.reference
                    AND v.session_date <= r.expected
                GROUP BY r.key
                """,
                [
                    list(native),
                    [item.id for item in native.values()],
                    [item.references["ibkr"].value for item in native.values()],
                    [expected[key] for key in native],
                ],
            ).fetchall()
        for key, latest, recent in equity:
            day = expected[key]
            report[key].update(
                through=latest,
                source="ibkr_daily" if latest == day else None,
                missing=sorted(
                    set(targets[key].sessions.dates(day - 10 * DAY, day))
                    - set(recent or ())
                ),
            )

    if history.db.path.exists():
        with history.db.read():
            for key, target in targets.items():
                if key in native:
                    continue
                day = expected[key]
                end = day
                if cessation := target.retirement(now):
                    end = date.fromisoformat(cessation["effective_session"]) - DAY
                start = end if target.sources == ("ibkr_future",) else end - 10 * DAY
                stored = history.scheduled_coverage(
                    target.underlying, start, end, now, tenor_days=target.tenor_days
                )
                if stored:
                    report[key].update(
                        through=max(stored),
                        source=stored.get(day),
                        missing=sorted(
                            set(target.sessions.dates(start, end)) - stored.keys()
                        ),
                    )


def collect_chart_prices(
    root, store, targets, expected, report, feed, now, deadline, chart_ids
):
    """Use residual capacity for chart prices that the regular collector hasn't stored."""
    from backend.markets.equities import volatility as equity

    keys = [
        key
        for key, target in targets.items()
        if target.sources == ("ibkr_daily",)
        and target.item.id in chart_ids
        and str(report[key].get("through")) == str(expected[key])
    ]
    if not keys or monotonic() >= deadline:
        return False

    items = [targets[key].item.id for key in keys]
    dates = [expected[key] for key in keys]
    stored = set(
        store.read_rows(
            """
        SELECT DISTINCT instrument_id, reference, session_date
        FROM equity_latest_bars
        WHERE provider = 'ibkr' AND interval = '1d'
          AND instrument_id IN (SELECT unnest(?)) AND session_date IN (SELECT unnest(?))
        """,
            [items, dates],
        )
    )
    states = read_json(root / equity.STATE, {}) or {}
    updated = False
    for key in keys:
        item, day = targets[key].item, expected[key]
        if (item.id, item.references["ibkr"].value, day) in stored:
            continue
        if feed.blocked or monotonic() >= deadline:
            break
        checked = states.get(item.id, {}).get("price_checked_at")
        if checked and now - datetime.fromisoformat(checked) < RETRY:
            continue
        response = equity.collect_one(
            root, store, item, feed, now, expected=day, fields=("price",)
        )
        if response.get("price", {}).get("status") == "deferred":
            break
        updated |= bool(response.get("price", {}).get("observations"))
    return updated


def run(root, history, equity_store, targets, feeds, sources, now, *, seconds=185):
    """Rotate a bounded number of due requests and persist coverage for administration."""
    from backend.markets.equities import volatility as equity

    started = monotonic()
    path = root / STATE
    prior_output = read_json(path, {}) or {}
    prior = prior_output.get("instruments", {})
    report = {key: prior.get(key, {}) for key in targets}
    expected = {key: target.sessions.latest(now) for key, target in targets.items()}
    broker_open = not availability_status(root, now).get("expected_offline")
    storage_busy = False
    try:
        reconcile_coverage(history, equity_store, targets, expected, report, now)
    except LockTimeout:
        storage_busy = True
    current_before = {
        key
        for key, day in expected.items()
        if str(report[key].get("through")) == str(day)
    }
    keys = sorted(
        targets,
        key=lambda key: (
            key in current_before,
            not (broker_open and targets[key].sessions.captures(expected[key], now)),
            key != "future:CL"
            or not targets[key].sessions.captures(expected[key], now),
            prior.get(key, {}).get("checked_at", ""),
            key,
        ),
    )
    deadline = monotonic() + seconds
    publish_equity = prior_output.get("chart_refresh_pending", False)
    broker_deferred = False
    deferred = Counter()
    attempted = 0
    feed = feeds.get("ibkr")
    budget = getattr(feed, "before_request", None)
    chart_ids = equity.enabled(root)
    for key in keys:
        target = targets[key]
        day = expected[key]
        if storage_busy or monotonic() >= deadline:
            break
        if not due(target, report[key], day, now, broker_open=broker_open):
            continue
        # A planned broker closure must not advance the retry queue.
        if not broker_open and BROKER_SOURCES.issuperset(target.sources):
            continue
        # The scheduled cycle repairs recent sessions. Longer backfills use the CLI.
        start = day if target.sources == ("ibkr_future",) else day - 10 * DAY
        broker_allowed = (
            broker_open and not broker_deferred and not (feed and feed.blocked)
        )
        if not broker_allowed and BROKER_SOURCES.issuperset(target.sources):
            if broker_open:
                deferred["remaining after broker deferral or cooldown"] += 1
            continue
        attempted += 1
        try:
            if "ibkr_daily" in target.sources:
                result = native_equity(
                    root,
                    equity_store,
                    feed,
                    target,
                    now,
                    day,
                    report[key],
                )
                publish_equity |= target.underlying.id in chart_ids and bool(
                    result["attempts"]["ibkr_daily"].get("observations")
                )
            else:
                stored = history.scheduled_coverage(
                    target.underlying, start, day, now, tenor_days=target.tenor_days
                )
                result = collect_daily(
                    history,
                    target,
                    sources,
                    start,
                    day,
                    now,
                    existing=stored,
                    broker_open=broker_allowed,
                )
        except LockTimeout:
            # Storage is saturated. Keep this run's progress; the next check resumes.
            storage_busy = True
            break
        except SOURCE_ERRORS as error:
            result = dict(
                expected=day,
                source=None,
                deferred=False,
                unavailable=True,
                missing=[day],
                attempts={target.sources[0]: redact_sensitive_text(str(error))[:300]},
            )
        previous = report[key]
        if result["deferred"]:
            # Capture lease contention is local to the streaming requests.
            for source, attempt in result["attempts"].items():
                if isinstance(attempt, dict):
                    attempt = attempt.get("reason", "")
                if source in BROKER_SOURCES and isinstance(attempt, str):
                    reason = attempt.split(" (pid ")[0].split(" since ")[0]
                    deferred[reason] += 1
            broker_deferred |= bool({"ibkr_daily", "ibkr_index"} & set(target.sources))
        if previous.get("attempted_session") == str(day):
            # Archive and fallback checks must retain the last live attempt for this session.
            result["attempts"] = {**previous.get("attempts", {}), **result["attempts"]}
        report[key] = dict(
            {**previous, **result},
            through=result.get("through") or previous.get("through"),
            unavailable=result.get("unavailable", False),
            checked_at=(
                previous.get("checked_at", "")
                if result["deferred"] or (broker_open and not broker_allowed)
                else now.isoformat()
            ),
            attempted_session=str(day),
            broker_closed_at_check=not broker_allowed
            and bool(BROKER_SOURCES.intersection(target.sources)),
        )
        # A step timeout must not discard attempts already made in this run.
        prior_output["chart_refresh_pending"] = publish_equity
        persist(path, prior_output, report)
    if chart_ids and feed and broker_open and not broker_deferred and not storage_busy:
        try:
            publish_equity |= collect_chart_prices(
                root,
                equity_store,
                targets,
                expected,
                report,
                feed,
                now,
                deadline,
                chart_ids,
            )
        except LockTimeout:
            storage_busy = True
    if not storage_busy:
        try:
            reconcile_coverage(history, equity_store, targets, expected, report, now)
        except LockTimeout:
            storage_busy = True
    stale = []
    newly_current = []
    has_data = []
    for key, day in expected.items():
        row, target = report[key], targets[key]
        row["expected"] = str(day)
        if cessation := target.retirement(now):
            row.update(
                status="retired",
                expected=None,
                next_session=None,
                next_due_at=None,
                missing=[],
            )
            row["publication_ceased"] = cessation
            row["attempts"] = {
                **row.get("attempts", {}),
                "publisher": f"Publication ceased from {cessation['effective_session']}",
            }
            continue
        row["next_session"], row["next_due_at"] = target.sessions.next_due(day)
        row.pop("publication_ceased", None)
        row.get("attempts", {}).pop("publisher", None)
        if "ibkr_future" in target.sources and not target.sessions.captures(day, now):
            row["capture_closed"] = True
        else:
            row.pop("capture_closed", None)
        fresh = str(row.get("through")) == str(day)
        row["status"] = (
            "current"
            if fresh
            else "unavailable"
            if row.get("unavailable")
            else "stale"
            if row.get("through")
            else "missing"
        )
        if not fresh:
            stale.append(key)
        elif key not in current_before:
            newly_current.append(key)
        if row.get("through"):
            has_data.append(str(row["through"]))
    status = "ok" if not stale else "partial" if has_data else "unavailable"
    output = dict(
        status=status,
        checked_at=now.isoformat(),
        data_through=min(has_data, default=None),
        stale=stale,
        storage_busy=storage_busy,
        broker_expected_offline=not broker_open,
        instruments=report,
        chart_refresh_pending=publish_equity,
        collection=dict(
            seconds=round(monotonic() - started, 2),
            attempted=attempted,
            current_before=len(current_before),
            newly_current=newly_current,
            budget_reserved=getattr(budget, "reserved", 0),
            budget_occupied_at_start=getattr(
                budget, "occupied_at_first_reservation", None
            ),
            history_requests=getattr(feed, "history_requests", 0),
            history_seconds=round(getattr(feed, "history_seconds", 0), 2),
            pacing_wait_seconds=round(
                getattr(getattr(feed, "pacer", None), "waited", 0), 2
            ),
            lease_wait_seconds=round(getattr(feed, "lines_wait_seconds", 0), 2),
            deferrals=dict(deferred),
        ),
    )
    atomic_write_json(json_ready(output), path)
    return output


def persist(path, prior_output, report):
    """Save per-instrument progress, keeping the last completed run's summary fields."""
    atomic_write_json(json_ready({**prior_output, "instruments": report}), path)


def json_ready(value):
    import json

    return json.loads(json.dumps(value, default=str))

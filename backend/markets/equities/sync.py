"""Explicit, read-only-provider equity OHLCV collection with bounded windows."""

import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta
import json
import logging
import os
from zoneinfo import ZoneInfo

from backend.common.common import atomic_write_json
from backend.common.common import read_json
from backend.common.testguard import under_test
from backend.storage import for_root
from backend.storage.locks import try_flock

from . import adjustment, collection
from .collection import fetch_window
from .feeds import (
    ibkr_feed as ibkr_feed,
    configured_feeds,
    load_cooldowns,
    save_cooldowns,
)
from .broker import broker_busy
from .catalog import PROVIDERS, ROOT, load_catalog
from .providers import DAY, MINUTE, UTC, windows
from .sessions import PUBLICATION_GRACE, regular_hours, session_dates
from .store import EquityStore


log = logging.getLogger(__name__)


def candidates(item, interval, feeds, basis=None):
    for provider in PROVIDERS:
        if provider in feeds and provider in item.references:
            feed, ref = feeds[provider], item.references[provider]
            for series in feed.series(item, interval):
                if series.basis == basis or (
                    basis is None and series.basis != "unadjusted"
                ):
                    yield feed, ref, series


def reusable_window(item, interval, window, now):
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    if interval == "1d" or window.end <= today:
        return True
    hours = regular_hours(item, window.start)
    return bool(hours and now >= hours[1] + PUBLICATION_GRACE)


def collection_key(item, interval, sources, mode):
    return json.dumps(
        [
            mode,
            item.id,
            interval,
            [(asdict(ref), asdict(series)) for _, ref, series in sources],
        ],
        default=str,
        sort_keys=True,
    )


def synchronize(
    store,
    item,
    interval,
    feeds,
    *,
    start=None,
    through=None,
    basis=None,
    max_windows=31,
    resume=False,
    scheduled=False,
    reconcile=False,
    refresh_adjustment=False,
    initial_days=14,
    clock=lambda: datetime.now(UTC),
):
    now = clock()
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    end = today if interval == "1d" else today + DAY
    if through is not None:
        end = min(end, through + DAY)
    sources = list(candidates(item, interval, feeds, basis))
    if not sources:
        return dict(
            status="unavailable",
            windows=[],
            reason="no enabled provider supports the requested series",
        )
    if refresh_adjustment:
        if len(sources) != 1 or not adjustment.adjusted_daily(sources[0][2]):
            raise ValueError(
                "adjustment repair requires one split-adjusted daily series"
            )
        _, ref, series = sources[0]
        if store.last_session(item, interval, sources) is not None:
            adjustment.quarantine(store, item, ref, series)
    incremental = start is None
    if incremental:
        last = store.last_session(item, interval, sources)
        overlap = timedelta(
            days=(14 if last else initial_days) if interval == "1d" else 2
        )
        start = (last or today) - overlap
    key = collection_key(
        item, interval, sources, "incremental" if incremental else "backfill"
    )
    records = []
    pending = None
    requests = 0
    for window in windows(start, end, interval, max(180, initial_days)):
        hours = regular_hours(item, window.start) if interval == "1m" else None
        if hours == () or (hours and window.start == today and now < hours[0] + MINUTE):
            continue
        if interval == "1d" and all(
            regular_hours(item, day) == () for day in session_dates(window)
        ):
            continue
        final = reusable_window(item, interval, window, now)
        cached = (
            store.checkpoint(key, window) if final and (resume or scheduled) else None
        )
        if cached and adjustment.needs_refresh(store, item, sources, now):
            cached = None
        if (
            reconcile
            and cached
            and (cached.get("gaps") or cached.get("status") == "empty")
        ):
            records.append(
                dict(
                    cached,
                    start=str(window.start),
                    end_exclusive=str(window.end),
                    checkpoint=True,
                    revisions_written=0,
                )
            )
            continue
        if (
            cached
            and cached.get("status") == "ok"
            and not cached.get("gaps")
            and not cached.get("attempts")
        ):
            records.append(
                dict(
                    cached,
                    start=str(window.start),
                    end_exclusive=str(window.end),
                    checkpoint=True,
                    revisions_written=0,
                )
            )
            continue
        if requests == max_windows:
            pending = pending or str(window.start)
            break
        requests += 1
        result = fetch_window(store, item, interval, window, sources, now, clock)
        log.info(
            "%s %s [%s, %s): %s",
            item.symbol,
            interval,
            window.start,
            window.end,
            result,
        )
        records.append(
            dict(result, start=str(window.start), end_exclusive=str(window.end))
        )
        if reconcile and result["status"] in ("ok", "empty"):
            _, ref, series = sources[0]
            collection.record_gaps(store, item, ref, series, window, now)
        if final and (resume or not incremental or scheduled):
            store.save_checkpoint(key, window, result, clock())
        missing_closed = (
            final
            and result["status"] == "empty"
            and regular_hours(item, window.start) is not None
        )
        if result["status"] == "unavailable" or result.get("gaps") or missing_closed:
            pending = pending or str(window.start)
            if result["status"] == "unavailable" and (
                incremental or all(feed.blocked for feed, _, _ in sources)
            ):
                break
    statuses = {record["status"] for record in records}
    if "ok" in statuses:
        status = "partial" if pending or "unavailable" in statuses else "ok"
    else:
        status = (
            "unavailable"
            if pending or "unavailable" in statuses
            else "empty"
            if records
            else "idle"
        )
    from .store import series_identity

    held = set(adjustment.pending_series(store)) if interval == "1d" else set()
    adjustment_pending = any(
        series_identity(item, ref, series) in held for _, ref, series in sources
    )
    if adjustment_pending:
        status = "partial" if "ok" in statuses else "unavailable"
    return dict(
        status=status,
        windows=records,
        **({"adjustment_pending": True} if adjustment_pending else {}),
        resume_from=pending,
        data_through=max(
            (r["through"] for r in records if "through" in r), default=None
        ),
    )


def provider_availability(feeds, requested, errors):
    requirements = {
        "ibkr": "EQUITIES_IBKR_CLIENT_ID",
        "fmp": "FMP_API_KEY",
        "yahoo": "EQUITIES_YAHOO_PERMISSION_REF",
    }
    availability = {}
    for provider, setting in requirements.items():
        if provider in errors:
            entry = {"status": "invalid_configuration", "reason": errors[provider]}
        elif provider in feeds:
            entry = {"status": "configured"}
        elif provider not in requested:
            entry = {"status": "not_requested"}
        else:
            entry = {"status": "disabled", "requires": setting}
        availability[provider] = entry
    return availability


def capacity_deferrals(results):
    """Reasons from this run only, when every unavailable result was deferred locally."""
    reasons = []
    for result in results:
        if result["status"] != "unavailable":
            continue
        windows = [
            window for window in result["windows"] if window["status"] == "unavailable"
        ]
        if not windows:
            return []
        for window in windows:
            attempts = window.get("attempts") or []
            if not attempts or any(not attempt.get("deferred") for attempt in attempts):
                return []
            reasons.extend(attempt["reason"] for attempt in attempts)
    return list(dict.fromkeys(reasons))


def publish_run(root, store, results, availability, *, deferred=None):
    now = datetime.now(UTC)
    latest = root / "state/equity_market.json"
    previous = read_json(latest, {}) or {}
    if deferred:
        report = dict(
            previous,
            status="deferred",
            reason=deferred,
            checked_at=now.isoformat(),
            providers=availability,
        )
        atomic_write_json(report, latest)
        return report
    records, first, last_at, last = store.coverage()
    diagnostics = previous.get("series", {})
    for result in results:
        if result.get("status") != "idle" or not result.get("windows"):
            key = ":".join(
                (
                    result["instrument_id"],
                    result["interval"],
                    result.get("basis") or "default",
                    ",".join(result["requested_providers"]),
                )
            )
            if result.get("purpose"):
                key += ":" + result["purpose"]
            prior = diagnostics.get(key, {})
            provider_attempts = dict(prior.get("provider_attempts", {}))
            for window in result["windows"]:
                if window.get("checkpoint"):
                    continue
                evidence = list(window.get("attempts", []))
                if window.get("provider"):
                    evidence.append(
                        dict(provider=window["provider"], status=window["status"])
                    )
                for attempt in evidence:
                    provider_attempts[attempt["provider"]] = dict(
                        attempt, checked_at=now.isoformat(), start=window["start"]
                    )
            diagnostics[key] = dict(
                result, checked_at=now.isoformat(), provider_attempts=provider_attempts
            )
    statuses = {result["status"] for result in results} - {"idle"}
    degraded = any(
        attempt["status"] == "unavailable"
        for result in results
        for window in result["windows"]
        for attempt in window.get("attempts", [])
    )
    capacity = capacity_deferrals(results) if statuses == {"unavailable"} else []
    if capacity:
        status = "capacity_deferred"
    elif statuses == {"ok"} and not degraded:
        status = "ok"
    elif statuses & {"ok", "partial"}:
        status = "partial"
    else:
        status = "unavailable" if statuses else previous.get("status", "idle")
    held = adjustment.pending_series(store)
    if held and status == "ok":
        status = "partial"
    cooldown = {
        provider: entry
        for provider, entry in (
            read_json(root / "state/equity_market_cooldowns.json", {}) or {}
        ).items()
        if entry > now.timestamp()
    }
    if not results and availability["ibkr"]["status"] != "configured":
        status = "unavailable"
    checked_at = now.isoformat()
    errors = [
        dict(item=f"{key.split(':', 2)[0]} {provider}", error=attempt["reason"])
        for key, row in diagnostics.items()
        for provider, attempt in row.get("provider_attempts", {}).items()
        if attempt.get("reason")
    ]
    report = dict(
        status=status,
        adjustment_pending=[
            dict(
                zip(
                    (
                        "instrument_id",
                        "provider",
                        "reference",
                        "interval",
                        "basis",
                        "session",
                    ),
                    key,
                )
            )
            for key in held
        ],
        jobs=collection.jobs(store),
        cooldown_until=cooldown,
        errors=errors,
        generated_at=checked_at,
        records_label="Stored bars",
        fmp_probe=read_json(root / "state/equity_fmp_probe.json", {}),
        checked_at=checked_at,
        records=records,
        first=first.isoformat() if first else None,
        last=last.isoformat() if last else None,
        data_through=last_at.isoformat() if last_at else None,
        providers=availability,
        series=diagnostics,
    )
    if capacity:
        report["reason"] = "; ".join(capacity)
    requested = [
        row for row in availability.values() if row["status"] != "not_requested"
    ]
    if requested and all(row["status"] == "disabled" for row in requested):
        report["missing"] = [row["requires"] for row in requested]
    report = json.loads(json.dumps(report, default=str))
    atomic_write_json(report, latest)
    return report


def scheduled_run(root, store, instruments, feeds, limit, now):
    policies = collection.settings(store)
    defaults = collection.default_policies(root)
    for instrument_id in defaults.keys() - policies.keys():
        policies[instrument_id] = collection.default_settings(
            root, instrument_id, defaults
        )
    targets = {
        (item, interval)
        for item, policy in policies.items()
        if policy["enabled"]
        and item in instruments
        and instruments[item].references.keys() & feeds.keys()
        for interval in policy["intervals"]
    }
    results = []
    feed = feeds.get("ibkr")
    prior = (read_json(root / "state/equity_market.json", {}) or {}).get("series", {})

    def last_attempt(key):
        stamp = ":".join((key[0], key[1], "default"))
        return max(
            (
                prior.get(f"{stamp}:{provider}", {}).get("checked_at", "")
                for provider in feeds
            ),
            default="",
        )

    core = sorted(
        targets, key=lambda key: (last_attempt(key), -policies[key[0]]["priority"], key)
    )
    for instrument_id, interval in core[: min(limit, 6)]:
        item = instruments[instrument_id]
        provider = (
            "ibkr" if "ibkr" in item.references and feed and not feed.blocked else "fmp"
        )
        if (
            provider not in item.references
            or provider not in feeds
            or feeds[provider].blocked
        ):
            continue
        outcome = synchronize(
            store,
            item,
            interval,
            {provider: feeds[provider]},
            max_windows=1,
            scheduled=True,
            reconcile=provider == "ibkr",
            initial_days=365,
            clock=lambda: now,
        )
        results.append(
            dict(
                outcome,
                instrument_id=instrument_id,
                interval=interval,
                requested_providers=[provider],
            )
        )
    if feed and not feed.blocked:
        due = store.read_rows(
            """
            SELECT instrument_id, interval FROM equity_gaps
            WHERE provider = 'ibkr' AND next_attempt <= ?
            GROUP BY instrument_id, interval ORDER BY min(next_attempt), instrument_id
        """,
            [now],
        )
        target_set = set(targets)
        for instrument_id, interval in due:
            if (instrument_id, interval) not in target_set or "ibkr" not in instruments[
                instrument_id
            ].references:
                continue
            repaired = collection.repair_one(
                store, instruments[instrument_id], interval, feed, now
            )
            if repaired:
                results.append(
                    dict(
                        status=repaired["status"],
                        instrument_id=instrument_id,
                        interval=interval,
                        purpose="repair",
                        windows=[repaired],
                        requested_providers=["ibkr"],
                        data_through=repaired.get("through"),
                    )
                )
                break
    active = [
        job
        for job in collection.jobs(store)
        if job["status"] != "scanned"
        and (job["instrument_id"], job["interval"]) in targets
    ]
    active.sort(
        key=lambda job: (-policies[job["instrument_id"]]["priority"], job["updated_at"])
    )
    budget = min(limit, 4)
    for job in active:
        if not budget or not feed or feed.blocked:
            break
        item = instruments[job["instrument_id"]]
        used, windows = collection.work_backfill(store, item, job, feed, budget=budget)
        budget -= used
        if windows:
            log.info(
                "%s %s archive cursor=%s floor=%s status=%s",
                item.symbol,
                job["interval"],
                job["cursor_date"],
                job["floor_date"],
                job["status"],
            )
    return results


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=(
            "catalog",
            "backfill",
            "incremental",
            "scheduled",
            "probe-fmp",
            "volatility",
        ),
    )
    parser.add_argument(
        "--instrument", help="stable listing id in config/equities.json"
    )
    parser.add_argument("--interval", choices=("1d", "1m"), default="1d")
    parser.add_argument("--from", dest="start", type=date.fromisoformat)
    parser.add_argument(
        "--through", type=date.fromisoformat, help="last exchange date, inclusive"
    )
    parser.add_argument("--provider", choices=PROVIDERS, action="append")
    parser.add_argument(
        "--basis", choices=("split_adjusted", "unadjusted", "index_level")
    )
    parser.add_argument("--max-windows", type=int, default=31)
    parser.add_argument(
        "--refresh-adjustment-basis",
        action="store_true",
        help="withhold and refetch one verified suspect split-adjusted daily archive",
    )
    parser.add_argument(
        "--resume", action="store_true", help="reuse completed windows of this backfill"
    )
    parser.add_argument(
        "--require-realtime",
        action="store_true",
        help="require a real-time feed (historical collection cannot satisfy this)",
    )
    args = parser.parse_args(argv)
    if args.mode in ("backfill", "incremental") and not args.instrument:
        parser.error("--instrument is required for collection")
    if (args.mode == "backfill") != (args.start is not None):
        parser.error(
            "--from is required for backfill and only accepted in backfill mode"
        )
    if args.start and args.through and args.start > args.through:
        parser.error("--from must precede or equal --through")
    if args.require_realtime:
        parser.error(
            "real-time prices are unavailable through the historical collectors"
        )
    if args.refresh_adjustment_basis and (
        args.mode != "incremental"
        or args.interval != "1d"
        or args.through
        or args.basis not in (None, "split_adjusted")
        or len(args.provider or []) != 1
    ):
        parser.error(
            "--refresh-adjustment-basis requires one provider and daily incremental mode"
        )
    if args.refresh_adjustment_basis:
        args.basis = "split_adjusted"
    if args.resume and args.mode != "backfill":
        parser.error("--resume applies only to backfill")
    if args.mode == "scheduled" and any(
        (args.instrument, args.through, args.provider, args.basis)
    ):
        parser.error(
            "scheduled targets and providers come from production configuration"
        )
    if args.max_windows < 1:
        parser.error("--max-windows must be positive")
    if under_test():
        parser.error(
            "test collection must call synchronize() with a temporary store and fake providers"
        )

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("ib_async").setLevel(logging.WARNING)
    instruments = load_catalog()
    if args.instrument and args.instrument not in instruments:
        parser.error("instrument id not found in config/equities.json")
    if args.mode == "scheduled":
        from backend.common.app_settings import load_environment

        load_environment(ROOT)
        if os.environ.get("EQUITIES_SCHEDULE_ENABLED") != "1":
            print("Scheduled equity collection is disabled")
            return 0
    st = for_root(ROOT)
    lock = try_flock(st.settings.lock_dir / "equity_sync.lock", exclusive=True)
    if lock is None:
        log.error("Another equity sync holds the collection lock")
        return 75
    feeds = {}
    cooldown_path = None
    try:
        store = EquityStore(st)
        if args.mode == "catalog":
            store.register(instruments.values())
            print(json.dumps({"instruments": len(instruments)}))
            return 0
        scheduled = args.mode == "scheduled"
        requested = (
            ["ibkr", "fmp"]
            if scheduled
            else ["fmp"]
            if args.mode == "probe-fmp"
            else args.provider or list(PROVIDERS)
        )
        if args.mode == "volatility":
            requested = ["ibkr"]
        errors = {}
        feeds = configured_feeds(ROOT, requested, errors)
        availability = provider_availability(feeds, requested, errors)
        cooldown_path, cooldowns = load_cooldowns(ROOT, feeds, datetime.now(UTC))
        if args.mode == "volatility":
            from .volatility import collect_one, collect_scheduled, eligible, publish

            feed = feeds.get("ibkr")
            reason = (
                (feed.blocked or broker_busy(ROOT))
                if feed
                else "IBKR equity history is not configured"
            )
            if reason:
                log.warning("IV collection deferred: %s", reason)
                return 75
            now = datetime.now(UTC)
            if args.instrument:
                item = instruments[args.instrument]
                if not eligible(item):
                    parser.error(
                        "IV collection requires a listed stock or ETF with an IBKR mapping"
                    )
                result = collect_one(ROOT, store, item, feed, now)
                publish(ROOT, store, instruments)
                print(json.dumps(result, indent=2))
                return 0 if result.get("iv", {}).get("status") == "ok" else 1
            collect_scheduled(
                ROOT, store, instruments, feed, now, limit=min(args.max_windows, 4)
            )
            return 0
        if args.mode == "probe-fmp":
            from .probe import probe_fmp

            print(json.dumps(probe_fmp(ROOT, feeds.get("fmp")), indent=2))
            return 0
        deferred = None
        if scheduled:
            deferred = broker_busy(ROOT)
            if "ibkr" in feeds and not deferred:
                deferred = feeds["ibkr"].blocked
            results = []
            if not deferred:
                store.register(instruments.values())
                results = scheduled_run(
                    ROOT, store, instruments, feeds, args.max_windows, datetime.now(UTC)
                )
        else:
            item = instruments[args.instrument]
            store.register([item])
            outcome = synchronize(
                store,
                item,
                args.interval,
                feeds,
                start=args.start,
                through=args.through,
                basis=args.basis,
                max_windows=args.max_windows,
                resume=args.resume,
                refresh_adjustment=args.refresh_adjustment_basis,
            )
            results = [
                dict(
                    outcome,
                    instrument_id=item.id,
                    interval=args.interval,
                    basis=args.basis,
                    requested_providers=requested,
                )
            ]
        report = publish_run(ROOT, store, results, availability, deferred=deferred)
        print(
            json.dumps(
                report if scheduled else dict(results[0], providers=availability),
                indent=2,
            )
        )
        if scheduled and report["status"] == "capacity_deferred":
            print(
                f"Collection deferred due to broker capacity: {report['reason']}",
                flush=True,
            )
        acceptable = ("ok", "idle", "partial", "empty") if scheduled else ("ok", "idle")
        return 0 if all(row["status"] in acceptable for row in results) else 1
    finally:
        if cooldown_path:
            save_cooldowns(cooldown_path, feeds, cooldowns)
        if "ibkr" in feeds:
            feeds["ibkr"].gateway.close()
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())

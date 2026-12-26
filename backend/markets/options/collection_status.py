"""Direct IBKR collection status on the dashboard host: one read-only summary of what the
collectors did, assembled from what they already record. Nothing here contacts TWS.

  tws         the scheduler's last TCP preflight (state/ibkr_tws.json): reachable, since when not
  jobs        last run per IBKR job: options snapshot, futures curves, settlements, futures history, catalog,
              each with status, time, error and the IBKR codes that matter (permission, client id in use)
  products    per futures product: coverage state of the published curve (pricing/contracts.coverage), newest
              live observation and settlement session, last collector status
  history     daily-bar coverage of the listed curve contracts (pricing/futures_history.coverage)
  freshness   per dataset (futures, settlements, options snapshot, volatility, daily bars): cadence, last collection,
              last observation, the observation expected by now, next expected collection, last failure and state
              (current | stale | failing | never_run). Collection cadence and observation age are judged separately:
              a dataset collected on a calendar (options windows, CME sessions) is stale only when an observation
              that was due is missing, never merely because hours passed overnight or over a weekend.
  problems    failed jobs, entitlement errors, a client id held by another session, stale data, TWS unreachable

    python -m backend.markets.options.collection_status            # JSON
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from backend.common.paths import ROOT

SCHEDULER_STEPS = (
    "sync_options.py --job snapshot --if-due",
    "sync_options.py --job futures --no-prepare",
    "sync_options.py --job futures --if-due",
    "sync_options.py --job settlements",
    "sync_options.py --job futures-history --if-due",
    "sync_options.py --job catalog --symbol MCL --if-due",
)
NOT_ENTITLED_CODES = {354, 10089, 10090, 10091, 10168, 10186}
CLIENT_ID_IN_USE = "already in use"
STALE_LIVE = timedelta(
    minutes=45
)  # three missed 15-minute futures runs while Globex is open
HISTORY_GRACE = timedelta(
    hours=2
)  # futures history: after the 18:00 New York session rollover
MISSED_RUNS = 3  # futures: stale after this many missed runs at the current cadence
SETTLEMENT_GRACE = timedelta(
    hours=2
)  # a session's settlement is expected 2 h after the 18:00 ET session roll


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def parse(value):
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def one(db, sql, *params):
    row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


def futures_job(root):
    health = read_json(root / "state/contract_prices_ibkr_health.json") or {}
    if not health:
        return dict(status="never_run")
    return dict(
        status=health.get("status"),
        started_at=health.get("started_at"),
        finished_at=health.get("finished_at"),
        last_ok_at=health.get("last_ok_at"),
        error=health.get("error"),
        account_mode=health.get("account_mode"),
        products={
            p: v.get("status") for p, v in (health.get("products") or {}).items()
        },
    )


def snapshot_job(root, db):
    state = read_json(root / "state/options_pipeline_CL.json") or {}
    run = one(
        db,
        "SELECT id, started_at, finished_at, status, complete_count, partial_count, failed_count, error "
        "FROM option_snapshot_runs WHERE symbol = ? ORDER BY started_at DESC LIMIT 1",
        "CL",
    )
    out = dict(
        last_run=run, last_success=(state.get("last_success") or {}).get("started_at")
    )
    out["status"] = run["status"] if run else "never_run"
    if run:
        codes = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT code FROM option_run_events WHERE run_id = ?",
                (run["id"],),
            )
        }
        out["not_entitled_codes"] = sorted(c for c in codes if c in NOT_ENTITLED_CODES)
    return out


def commodity_options_status(root, db, config):
    result = {}
    for symbol, spec in config.get("underlyings", {}).items():
        if "snapshot_windows" not in spec:
            continue
        state = read_json(root / f"state/options_pipeline_{symbol}.json") or {}
        latest = one(
            db,
            "SELECT id, started_at, finished_at, status, error, contracts_requested "
            "FROM option_snapshot_runs WHERE symbol = ? ORDER BY started_at DESC, id DESC LIMIT 1",
            symbol,
        )
        success = one(
            db,
            "SELECT id, finished_at, futures_count, expiries_count, contracts_requested, "
            "complete_count + partial_count AS observed_contracts, bid_ask_coverage, volume_coverage, "
            "oi_coverage, iv_coverage, greeks_coverage FROM option_snapshot_runs "
            "WHERE symbol = ? AND status IN ('ok','partial') AND complete_count + partial_count > 0 "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            symbol,
        )
        attempt = state.get("last_attempt")
        if latest and (not attempt or latest["started_at"] >= attempt["started_at"]):
            attempt = latest
        errors = (
            [
                dict(row)
                for row in db.execute(
                    "SELECT code, MIN(message) AS message FROM option_run_events WHERE run_id = ? "
                    "AND (code IS NOT NULL OR (stage IN ('discover','underlying','market_data') AND level = 'error')) "
                    "GROUP BY code ORDER BY code NULLS FIRST LIMIT 8",
                    (latest["id"],),
                )
            ]
            if latest
            else []
        )
        history = one(
            db,
            "SELECT MIN(trading_date) AS first_date, MAX(trading_date) AS last_date, COUNT(*) AS runs "
            "FROM option_snapshot_runs WHERE symbol = ? AND status IN ('ok','partial') "
            "AND complete_count + partial_count > 0",
            symbol,
        )
        result[symbol] = dict(
            last_attempt=attempt,
            last_success=success,
            provider_errors=errors,
            history=history,
            windows=spec["snapshot_windows"],
            months=spec.get("months"),
            strike_range_pct=spec.get("strike_range_pct"),
            max_days_to_expiry=spec.get("max_days_to_expiry"),
            max_strikes_per_expiry=spec.get("max_strikes_per_expiry"),
        )
    return result


def settlements_job(db):
    run = one(
        db,
        "SELECT started_at, finished_at, status, basis FROM settlement_backfill_runs ORDER BY id DESC LIMIT 1",
    )
    return dict(run or {}, status=run["status"] if run else "never_run")


def history_job(root, db):
    from backend.markets.pricing.futures_history import OIL_RUN

    run = one(
        db,
        "SELECT id, started_at, finished_at, status, requests, bars_inserted, bars_revised, error, summary "
        f"FROM futures_history_runs WHERE {OIL_RUN} ORDER BY id DESC LIMIT 1",
    )
    if not run:
        return dict(status="never_run")
    products = json.loads(run.pop("summary") or "{}")
    state = read_json(root / "state/futures_history.json") or {}
    return dict(
        run,
        last_ok_at=state.get("last_ok_at"),
        products={p: v.get("status") for p, v in products.items()},
        not_entitled=[
            p for p, v in products.items() if v.get("status") == "not_entitled"
        ],
    )


def catalog_job(db):
    row = one(
        db,
        "SELECT COUNT(*) AS contracts, MAX(last_seen_at) AS refreshed_at FROM option_contracts WHERE symbol='MCL'",
    )
    return dict(row, status="ok" if row and row["contracts"] else "never_run")


def published_products(root):
    """Coverage of each IBKR product in the published contract dashboard (what Market Structure shows)."""
    index = read_json(root / "data/derived/pricing/index.json") or {}
    name = ((index.get("curves") or {}).get("contracts") or {}).get("file")
    data = read_json(root / "data/derived/pricing" / name) if name else None
    if not data:
        return {}, None
    result = {}
    for curve in data.get("curves") or []:
        coverage = curve.get("coverage") or {}
        result[curve.get("product")] = dict(
            state=coverage.get("state"),
            reason=coverage.get("reason"),
            latest_live=coverage.get("latestLive"),
            latest_settlement=coverage.get("latestSettlement"),
            settlement_quality=coverage.get("settlementQuality"),
            collector_status=coverage.get("collectorStatus"),
        )
    return result, data.get("generatedAt")


def scheduler_steps(root):
    details = (read_json(root / "state/sync_status.json") or {}).get(
        "step_details"
    ) or {}
    return {
        key: {
            k: details[key].get(k)
            for k in ("status", "started_at", "finished_at", "reason")
        }
        for key in SCHEDULER_STEPS
        if key in details
    }


def problems(status, now):
    out = []
    tws = status["tws"]
    if tws and tws.get("reachable") is False and not tws.get("expected_offline"):
        out.append(
            f"TWS unreachable at {tws.get('host')}:{tws.get('port')} since {tws.get('unreachable_since')}: "
            "TWS host asleep, TWS closed or the network down; collection pauses until it is back"
        )
    for name, job in status["jobs"].items():
        error = str(job.get("error") or "")
        if job.get("status") in ("failed", "no_quotes"):
            out.append(
                f"{name}: {job['status']}" + (f" ({error[:200]})" if error else "")
            )
        if CLIENT_ID_IN_USE in error:
            out.append(
                f"{name}: its IBKR client id is held by another API session (is another collector "
                "still scheduled?)"
            )
        if job.get("not_entitled") or job.get("not_entitled_codes"):
            out.append(
                f"{name}: market-data permission missing ({job.get('not_entitled') or job.get('not_entitled_codes')})"
            )
    for product, item in status["products"].items():
        if item.get("state") in ("not_entitled", "stale", "unavailable"):
            out.append(
                f"{product}: {item['state']}"
                + (f" ({item['reason']})" if item.get("reason") else "")
            )
    for name, item in (status.get("freshness") or {}).items():
        if item["state"] == "failing":
            out.append(
                f"{name}: last collection failed at {item['last_failure']['at']}"
                + (
                    f" ({item['last_failure']['error']})"
                    if item["last_failure"].get("error")
                    else ""
                )
            )
        elif item["state"] == "stale" and name != "futures":
            out.append(
                f"{name}: stale, latest {item['last_observation'] or 'none'}, expected "
                f"{item['expected_observation']} ({item['rule']})"
            )
    from backend.markets.pricing.ibkr_futures import globex_open

    ok_at = parse(status["jobs"]["futures"].get("last_ok_at"))
    if globex_open(now) and ok_at and now - ok_at > STALE_LIVE:
        out.append(
            f"futures: no successful collection for {int((now - ok_at).total_seconds() // 60)} min while Globex is open"
        )
    return out


# Freshness ------------------------------------------------------------------------------------------------
def iso(moment):
    return (
        moment.astimezone(timezone.utc).isoformat(timespec="seconds")
        if moment
        else None
    )


def failure(at, error):
    return dict(at=at, error=(str(error)[:300] if error else None)) if at else None


def judged(
    cadence,
    rule,
    last_collection,
    last_observation,
    expected,
    next_expected,
    last_failure,
    stale,
    ok_at=None,
):
    """One dataset's freshness. ``failing``: the newest failure is newer than the last good collection, whatever the
    age of the data; ``stale``: an observation that was due is missing."""
    failed_at = parse((last_failure or {}).get("at"))
    good_at = parse(ok_at or last_collection)
    state = (
        "never_run"
        if not last_collection and not last_observation and not last_failure
        else "failing"
        if failed_at and (not good_at or failed_at > good_at)
        else "stale"
        if stale
        else "current"
    )
    return dict(
        state=state,
        cadence=cadence,
        rule=rule,
        last_collection_at=last_collection,
        last_observation=last_observation,
        expected_observation=expected,
        next_expected_at=next_expected,
        last_failure=last_failure,
    )


def futures_freshness(root, job, products, now):
    from backend.markets.pricing.ibkr_futures import (
        DEFAULT_SCHEDULE,
        globex_open,
        ibkr_source,
    )

    source, _ = ibkr_source(root)
    schedule = {**DEFAULT_SCHEDULE, **((source or {}).get("schedule") or {})}
    is_open = globex_open(now)
    minutes = (
        schedule["open_interval_minutes"]
        if is_open
        else schedule["closed_interval_minutes"]
    )
    started, ok_at = parse(job.get("started_at")), parse(job.get("last_ok_at"))
    live = max(
        filter(None, (parse(p.get("latest_live")) for p in products.values())),
        default=None,
    )
    stale = bool(ok_at and now - ok_at > timedelta(minutes=minutes * MISSED_RUNS))
    return judged(
        f"every {schedule['open_interval_minutes']} min while Globex trades, every {schedule['closed_interval_minutes']} "
        f"min while closed (now {'open' if is_open else 'closed'})",
        f"stale after {MISSED_RUNS} missed runs at the current cadence; a closed market keeps the settlement curve",
        job.get("finished_at"),
        iso(live),
        None,
        iso(started + timedelta(minutes=minutes)) if started else iso(now),
        failure(job.get("finished_at"), job.get("error"))
        if job.get("status") not in (None, "ok", "never_run")
        else None,
        stale,
        job.get("last_ok_at"),
    )


def settlement_freshness(job, products, now, db):
    from backend.markets.pricing import cme_calendar
    from backend.markets.pricing.ibkr_futures import session_date
    from datetime import date

    def expected_at(moment):
        return cme_calendar.previous_session(
            date.fromisoformat(session_date(moment - SETTLEMENT_GRACE))
        ).isoformat()

    expected = expected_at(now)
    # The next moment a newer session becomes due: an hourly scan is exact enough for the 18:00 ET roll + grace.
    upcoming = next(
        (
            now + timedelta(hours=h)
            for h in range(1, 24 * 6)
            if expected_at(now + timedelta(hours=h)) > expected
        ),
        None,
    )
    upcoming = upcoming and upcoming.replace(minute=0, second=0, microsecond=0)
    latest = (products.get("CL") or {}).get("latest_settlement")
    failed = one(
        db,
        "SELECT started_at, summary FROM settlement_backfill_runs WHERE status = 'failed' "
        "ORDER BY id DESC LIMIT 1",
    )
    return judged(
        "captured by the futures job from the first run after the 18:00 ET session roll; gaps filled by the "
        "settlements job (verified daily bars)",
        f"stale when the previous CME session is not settled {int(SETTLEMENT_GRACE.total_seconds() // 3600)} h after "
        "the session roll; weekends and CME holidays have no session",
        job.get("finished_at") or job.get("started_at"),
        latest,
        expected,
        iso(upcoming),
        failure(failed["started_at"], failed["summary"]) if failed else None,
        latest is None or latest < expected,
    )


def window_freshness(settings, observed, now):
    """(stale, next expected window start, last completed window) of a dataset collected in the options windows:
    stale only when a window has ended since the observation, as pipeline.last_completed_window."""
    from .pipeline import current_window, last_completed_window

    completed = last_completed_window(settings, now)
    window = current_window(settings, now)
    stale = bool(
        completed and (observed is None or observed < parse(completed["start"]))
    )
    if window and (observed is None or observed < window[1]):
        upcoming = window[1]
    else:
        upcoming = next(
            (
                parse(w["start"])
                for w in iter_windows(settings, now)
                if parse(w["start"]) > now
            ),
            None,
        )
    return stale, iso(upcoming), completed


def iter_windows(settings, now, days=8):
    from .pipeline import window_instants

    for w in window_instants(settings, now, back_days=0, ahead_days=days):
        yield dict(name=w["name"], start=iso(w["start"]))


def describe_windows(settings):
    """'15:45-17:15 Europe/Ljubljana, 14:45-16:45 America/New_York' (each window in its own zone)."""
    return ", ".join(
        f"{w['start']}-{w['end']} {w.get('timezone') or settings['timezone']}"
        for w in settings["windows"]
    )


def options_freshness(root, job, db, now, settings):
    last_ok = parse(job.get("last_success"))
    stale, upcoming, completed = window_freshness(settings, last_ok, now)
    failed = one(
        db,
        "SELECT started_at, error FROM option_snapshot_runs WHERE symbol = 'CL' AND status = 'failed' "
        "ORDER BY started_at DESC LIMIT 1",
    )
    return judged(
        f"once per window {describe_windows(settings)}, weekdays",
        "stale when a window has ended without a usable snapshot (nights and weekends are not stale)",
        (job.get("last_run") or {}).get("started_at"),
        job.get("last_success"),
        completed and completed["start"],
        upcoming,
        failure(failed["started_at"], failed["error"]) if failed else None,
        stale,
        job.get("last_success"),
    )


def volatility_freshness(root, now, settings):
    data = read_json(root / "data/derived/options/volatility_cl.json") or {}
    latest, attempt = data.get("latest") or {}, data.get("lastAttempt") or {}
    stale, upcoming, completed = window_freshness(
        settings, parse(latest.get("timestamp")), now
    )
    return judged(
        "calculated from each options snapshot",
        "stale when a window has ended without a newer calculation",
        attempt.get("calculatedAt"),
        latest.get("timestamp"),
        completed and completed["start"],
        upcoming,
        failure(attempt.get("calculatedAt"), attempt.get("error"))
        if attempt.get("status") == "failed"
        else None,
        stale,
        latest.get("calculatedAt") or latest.get("timestamp"),
    )


def history_freshness(job, history, now, settings):
    """Daily bars: the history job is checked every 15 minutes (ibkr_futures_history) and asks IBKR once a CME session
    has completed (18:00 New York), so the session expected by now is the newest one completed HISTORY_GRACE ago."""
    from backend.markets.pricing.futures_history import previous_completed

    expected = previous_completed(now - HISTORY_GRACE)
    last = (history.get("CL") or {}).get("last_session")
    from zoneinfo import ZoneInfo

    trading = datetime.fromisoformat(
        previous_completed(now - HISTORY_GRACE, after=True)
    )  # completes at its 18:00 New York rollover
    upcoming = iso(
        trading.replace(hour=18, tzinfo=ZoneInfo("America/New_York")) + HISTORY_GRACE
    )
    return judged(
        "incremental daily TRADES bars, requested after each CME session completes (checked every 15 min)",
        f"stale when the newest CL session completed {int(HISTORY_GRACE.total_seconds() // 3600)} h ago "
        "has no bar",
        job.get("finished_at"),
        last,
        expected,
        upcoming,
        failure(job.get("finished_at"), job.get("error"))
        if job.get("status") == "failed"
        else None,
        bool(last is None or last < expected),
        job.get("last_ok_at"),
    )


def freshness(root, status, db, now):
    from .pipeline import schedule_settings

    config = read_json(root / "config/options.json") or {}
    settings = schedule_settings(config)
    jobs = status["jobs"]
    return dict(
        futures=futures_freshness(root, jobs["futures"], status["products"], now),
        settlements=settlement_freshness(
            jobs["settlements"], status["products"], now, db
        ),
        options_snapshot=options_freshness(
            root, jobs["options_snapshot"], db, now, settings
        ),
        volatility=volatility_freshness(root, now, settings),
        futures_history=history_freshness(
            jobs["futures_history"], status["history"], now, settings
        ),
    )


def collection_status(store, root=ROOT, now=None):
    from backend.markets.pricing.futures_history import coverage
    from .availability import reachability
    from backend.markets.pricing.ibkr_futures import ibkr_source

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    source, _ = ibkr_source(root)
    products, published_at = published_products(root)
    ibkr = [p for p in (source or {}).get("products", {})]
    with (
        store.combined() as db
    ):  # backend.markets.options.duckdb (snapshots, settlements, catalog) + ibkr.duckdb (futures history)
        status = dict(
            checked_at=now.isoformat(timespec="seconds"),
            mode="direct",
            tws=reachability(root, now),
            jobs=dict(
                options_snapshot=snapshot_job(root, db),
                futures=futures_job(root),
                settlements=settlements_job(db),
                futures_history=history_job(root, db),
                catalog=catalog_job(db),
            ),
            products={p: products.get(p, dict(state="not_collected")) for p in ibkr},
            published_at=published_at,
            history=coverage(db, source or {}, now),
            scheduler=scheduler_steps(root),
        )
        status["freshness"] = freshness(root, status, db, now)
        status["commodity_options"] = commodity_options_status(
            root, db, read_json(root / "config/options.json") or {}
        )
    status["problems"] = problems(status, now)
    return status


def main(argv=None):
    from .store import OptionsStore, database_path, default_path, exists

    path = default_path(ROOT)
    if not exists(path):
        path = database_path(path)
        print(json.dumps(dict(ok=False, error=f"no options database at {path}")))
        return 1
    store = OptionsStore(path)
    try:
        print(
            json.dumps(
                dict(ok=True, data=collection_status(store)), indent=1, default=str
            )
        )
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

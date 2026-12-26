"""One scheduled options sync (``sync_options.py --job snapshot``):

  IBKR chain collection -> validation -> snapshot persistence      (options.collector: one appended run)
  -> snapshot catalog -> gamma / GEX summaries + price profile     (options.analytics caches, this run)
  -> volatility from the same run                                   (options.volatility, from_run)
  -> published volatility JSON + state/options_pipeline_<SYMBOL>.json

Collection writes one new snapshot run; earlier runs are never replaced. Only a run that passes
validation (status ok/partial) feeds the analytics stages: a failed or interrupted run stays stored for
debugging, is never usable, and the stages after it are skipped.

``if_due`` limits collection to the configured schedule windows (``pipeline.windows`` in
config/options.json, exchange time unless a window names its own ``timezone``) and to one usable full-chain run per window, so the job can be
called every 30 minutes by sync_fast.py: outside a window, or once the window has its snapshot, it
exits 'not_due' without connecting to IBKR. A window whose collection failed is retried on the next call.

``pipeline.cadence`` (when ``enabled``) replaces the explicit windows with evenly spaced snapshot slots across the
active session: open, middle(s), close, about every ``interval_hours`` (2, 3, 4 or 6). CME exchange holidays
(pricing/cme_calendar.py) have no windows.
"""

import json
import logging
import math
import time as clock_time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.markets.options.store import PUBLISHED_RUN_SQL
from backend.markets.pricing import cme_calendar

from . import market_data_lock
from .availability import CLOSED, connection_window
from .collector import SnapshotCollector
from .values import iso

log = logging.getLogger("options.pipeline")
USABLE = ("ok", "partial")
DEFAULT_WINDOWS = (
    dict(name="morning", start="07:15", end="08:30"),
    dict(name="intraday", start="11:30", end="13:00"),
    dict(name="post_settlement", start="14:45", end="16:45"),
)


CADENCE_INTERVALS = (2, 3, 4, 6)
MAINTENANCE_BREAK = ("17:00", "18:00")  # CME Globex daily halt, America/New_York


# Schedule ------------------------------------------------------------------------------------
def _minutes(hhmm):
    hour, minute = (int(x) for x in str(hhmm).split(":"))
    return hour * 60 + minute


def _hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def cadence_windows(cadence, zone="America/New_York"):
    """Snapshot windows of ``pipeline.cadence``: round(session length / interval) equal steps from
    ``session_start`` to ``session_end``, so a slot always sits at the open and at the close and the rest in
    between (3 h over 08:00-13:30 ET: 08:00, 10:45, 13:30). Each window lasts ``window_minutes``, never past the
    next slot or ``latest_start`` (the last moment a ~20-minute full chain can start and finish before the TWS
    host goes off). A session shorter than the interval keeps open and close."""
    interval = float(cadence.get("interval_hours", 3))
    if interval not in CADENCE_INTERVALS:
        raise ValueError(
            f"pipeline.cadence.interval_hours must be one of {CADENCE_INTERVALS}, not {interval:g}"
        )
    start, end = (
        _minutes(cadence.get("session_start", "08:00")),
        _minutes(cadence.get("session_end", "13:30")),
    )
    latest = _minutes(cadence.get("latest_start", cadence.get("session_end", "13:30")))
    length = int(cadence.get("window_minutes", 45))
    if not start <= end <= latest or length <= 0:
        raise ValueError(
            "pipeline.cadence needs session_start <= session_end <= latest_start and window_minutes > 0"
        )
    if zone == "America/New_York":
        lo, hi = (_minutes(x) for x in MAINTENANCE_BREAK)
        if start < hi and max(latest, end) > lo:
            raise ValueError(
                "pipeline.cadence must not overlap the CME 17:00-18:00 ET maintenance break"
            )
    steps = (
        max(1, math.floor((end - start) / (interval * 60) + 0.5)) if end > start else 0
    )
    slots = (
        [round(start + k * (end - start) / steps) for k in range(steps + 1)]
        if steps
        else [start]
    )
    out = []
    for i, slot in enumerate(slots):
        stop = min(
            [slot + length, *slots[i + 1 : i + 2], *([latest] if latest > slot else [])]
        )
        name = (
            "morning"
            if i == 0
            else "post_settlement"
            if i == len(slots) - 1
            else f"intraday_{_hhmm(slot).replace(':', '')}"
        )
        out.append(dict(name=name, start=_hhmm(slot), end=_hhmm(stop)))
    return tuple(out)


def schedule_settings(config, symbol="CL"):
    p = config.get("pipeline", {})
    zone = p.get("timezone", "America/New_York")
    cadence = p.get("cadence") or {}
    windows = (
        cadence_windows(cadence, zone)
        if cadence.get("enabled")
        else tuple(p.get("windows", DEFAULT_WINDOWS))
    )
    commodity_windows = (
        config.get("underlyings", {}).get(symbol, {}).get("snapshot_windows")
    )
    if commodity_windows is not None:
        return dict(
            timezone=zone,
            weekdays=tuple(p.get("weekdays", (0, 1, 2, 3, 4))),
            windows=tuple(commodity_windows),
            collect_retries=0,
            retry_wait_seconds=0,
            market_data_wait_seconds=45,
            cadence=None,
        )
    return dict(
        timezone=zone,
        weekdays=tuple(p.get("weekdays", (0, 1, 2, 3, 4))),
        windows=windows,
        collect_retries=int(p.get("collect_retries", 2)),
        retry_wait_seconds=float(p.get("retry_wait_seconds", 60)),
        market_data_wait_seconds=float(
            p.get("market_data_wait_seconds", market_data_lock.DEFAULT_WAIT_SECONDS)
        ),
        cadence=dict(cadence, enabled=bool(cadence.get("enabled")))
        if cadence
        else None,
    )


def window_instants(settings, now, back_days=8, ahead_days=8):
    """Every schedule window from ``back_days`` before ``now`` to ``ahead_days`` after, in time order, as
    dict(name, start, end) with UTC datetimes. A window may carry its own ``timezone`` (e.g. a fixed local
    wall-clock time in Europe/Ljubljana); otherwise ``settings['timezone']`` (exchange time) applies. Weekdays are
    judged in each window's own zone."""
    out = []
    for window in settings["windows"]:
        zone = ZoneInfo(window.get("timezone") or settings["timezone"])
        local = now.astimezone(zone).date()
        for offset in range(-back_days, ahead_days + 1):
            day = local + timedelta(days=offset)
            if day.weekday() not in settings["weekdays"] or cme_calendar.holiday(day):
                continue
            start = datetime.combine(day, time.fromisoformat(window["start"]), zone)
            end = datetime.combine(day, time.fromisoformat(window["end"]), zone)
            out.append(
                dict(
                    name=window["name"],
                    start=start.astimezone(timezone.utc),
                    end=end.astimezone(timezone.utc),
                    timezone=zone.key,
                )
            )
    return sorted(out, key=lambda w: w["start"])


def windows_on(settings, day):
    """Windows of one exchange date (YYYY-MM-DD) as {name, start, end} UTC ISO strings, in time order."""
    day = date.fromisoformat(str(day)[:10])
    noon = datetime.combine(day, time(12), ZoneInfo(settings["timezone"])).astimezone(
        timezone.utc
    )
    return [
        dict(name=w["name"], start=iso(w["start"]), end=iso(w["end"]))
        for w in window_instants(settings, noon, back_days=0, ahead_days=0)
    ]


def current_window(settings, now):
    """(name, start UTC, end UTC) of the schedule window containing ``now``, else None. Exchange holidays are
    not modelled: a holiday run collects whatever IBKR returns and validation decides whether it is usable."""
    for w in window_instants(settings, now, back_days=1, ahead_days=1):
        if w["start"] <= now < w["end"]:
            return w["name"], w["start"], w["end"]
    return None


def last_completed_window(settings, now, lookback_days=7):
    """The most recent schedule window that has fully ended by ``now`` ({name, start, end} as stored UTC
    timestamps), else None. Data is stale when its latest snapshot predates this window's start: a snapshot
    was due and is missing. Overnight and weekends are therefore not stale."""
    ended = [
        w
        for w in window_instants(settings, now, back_days=lookback_days, ahead_days=0)
        if w["end"] <= now
    ]
    if not ended:
        return None
    w = max(ended, key=lambda w: w["end"])
    return dict(name=w["name"], start=iso(w["start"]), end=iso(w["end"]))


def window_snapshot(db, symbol, start, end):
    """The usable full-chain run started inside [start, end), if any (narrowed runs do not count)."""
    from .analytics.gamma_store import run_scope

    rows = db.execute(
        f"SELECT * FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND symbol = ? AND status IN ('ok', 'partial') "
        "AND started_at >= ? AND started_at < ? ORDER BY started_at DESC",
        (symbol, iso(start), iso(end)),
    ).fetchall()
    return next((dict(r) for r in rows if run_scope(dict(r))["full_chain"]), None)


# Stages --------------------------------------------------------------------------------------
def retryable(snapshot):
    """Retry only a gateway-side failure that collected nothing: TWS/Gateway unreachable (no run row) or a
    session that died before any data. 'Connected but no market data' (subscriptions, closed market) and paper
    accounts are not retried: another full pass (minutes of batches) would fail the same way."""
    error = snapshot.get("error") or ""
    nothing = not (snapshot.get("complete_count") or snapshot.get("partial_count"))
    return (
        snapshot["status"] == "failed"
        and nothing
        and error.startswith(("GatewayError", "interrupted"))
    )


def collect(make_gateway, store, config, symbol, settings, sleep, clock=None):
    """Full-chain collection, retried when the gateway was unavailable (see retryable). Each attempt is its
    own run row (or none when the connection itself failed), so no attempt can leave a half-written snapshot
    that looks complete."""
    attempts = []
    for attempt in range(1, settings["collect_retries"] + 2):
        snapshot = SnapshotCollector(make_gateway(), store, config, clock=clock).run(
            symbol
        )
        attempts.append(
            dict(
                run_id=snapshot.get("run_id"),
                status=snapshot["status"],
                error=snapshot.get("error"),
            )
        )
        if not retryable(snapshot) or attempt > settings["collect_retries"]:
            break
        log.warning(
            "Collection attempt %s failed: gateway unavailable (%s); retrying in %.0fs",
            attempt,
            snapshot.get("error"),
            settings["retry_wait_seconds"],
        )
        sleep(settings["retry_wait_seconds"])
    snapshot["attempts"] = attempts
    return snapshot


def gamma_stage(store, config, symbol, run_id, root):
    """Catalogue the run and materialize its gamma summaries, static-IV gamma price profile and snapshot heatmap cache."""
    from .analytics import (
        AnalyticsSettings,
        OptionsAnalytics,
        gamma_snapshot_heatmap,
        gamma_store,
    )
    from .analytics.session import Session
    from .rates import rate_provider

    # The stage's caches are derived data: a Session reads on a shared connection and stores each cache in its own
    # short transaction marked 'derived' (no write lock while computing; the web server's responses, keyed on
    # collected data, stay valid). Caches are rebuildable, so a failure leaves at most some of them unwritten.
    db = Session(store)
    try:
        analytics = OptionsAnalytics(
            db,
            AnalyticsSettings.from_config(config, symbol),
            rates=rate_provider(config["volatility"]["rates"], root),
        )  # refreshes the catalog
        runs = gamma_store.snapshot_runs(db, symbol, run_ids=[run_id])
        if not runs:
            return dict(
                status="failed",
                error=f"run {run_id} has no usable expiry in the snapshot catalog",
            )
        summaries = gamma_store.ensure_cached(
            db, symbol, runs, analytics.gamma_settings()
        )
        heatmap = gamma_snapshot_heatmap.ensure_cached(
            db, symbol, runs, analytics.gamma_settings()
        )  # multi-day heatmap cache
        profiles = analytics._profiles_for(symbol, runs)
        total = db.execute(
            "SELECT gross_gamma_exposure, signed_gex_proxy FROM gamma_summaries "
            "WHERE analytics_run_id = ? AND level = 'total'",
            (summaries[run_id],),
        ).fetchone()
        flips = [
            dict(r)
            for r in db.execute(
                "SELECT future_local_symbol AS future, contract_rank, reference_price, primary_zero AS gamma_flip "
                "FROM gamma_profiles WHERE analytics_run_id = ? AND level = 'future' ORDER BY contract_rank",
                (profiles[run_id],),
            )
        ]
    finally:
        db.close()
    return dict(
        status="ok",
        expiries=runs[0]["expiries"],
        full_chain=runs[0]["scope"]["full_chain"],
        gamma_analytics_run_id=summaries[run_id],
        profile_analytics_run_id=profiles[run_id],
        snapshot_heatmap_analytics_run_id=heatmap[run_id],
        gross_gamma_exposure=total and total["gross_gamma_exposure"],
        signed_gex_proxy=total and total["signed_gex_proxy"],
        gamma_flip=flips,
    )


def volatility_stage(
    make_gateway, store, config, symbol, run_id, root, rate_refresh=None
):
    """Model-free IV, ATM IV and forward IV per futures month from the snapshot's standard monthly class (LO),
    appended to volatility_points / volatility_forwards, then the volatility JSON is republished."""
    from .volatility.job import run_volatility

    if "volatility" not in config["underlyings"][symbol]:
        return dict(
            status="skipped", reason=f"no underlyings.{symbol}.volatility settings"
        )
    extra = {} if rate_refresh is None else dict(rate_refresh=rate_refresh)
    result = run_volatility(
        make_gateway, store, config, symbol, root=root, from_run=run_id, **extra
    )
    return {
        k: result.get(k)
        for k in (
            "status",
            "analytics_run_id",
            "as_of",
            "points",
            "quality",
            "excluded",
            "curve",
            "error",
            "published",
            "publish_error",
        )
    }


# Job -----------------------------------------------------------------------------------------
def run_pipeline(
    make_gateway,
    store,
    config,
    symbol,
    *,
    root,
    if_due=False,
    now=None,
    sleep=None,
    rate_refresh=None,
    analytics=True,
    lock_clock=None,
):
    """``now`` (tests) also fixes the collector's clock. ``analytics=False`` (a collector host that ships its runs to
    the dashboard host) stops after validation: the importing host runs gamma and volatility.

    Collection holds the shared IBKR market-data lines (options/market_data_lock.py). A scheduled (``if_due``) run
    waits for them at most until its window ends, so it never starts a chain after ``latest_start`` (the TWS host's
    shutdown margin); lines still busy then fail the attempt with the holder named, never a silent skip."""
    spec = config["underlyings"][symbol]
    commodity = "snapshot_windows" in spec
    settings = schedule_settings(config, symbol)
    clock = (lambda: now) if now is not None else None
    now = now or datetime.now(timezone.utc)
    sleep = sleep or clock_time.sleep
    summary = dict(job="snapshot", symbol=symbol, started_at=iso(now), stages={})
    stages = summary["stages"]
    if if_due:
        window = current_window(settings, now)
        if window is None:
            return dict(
                summary,
                status="not_due",
                reason="outside the configured schedule windows",
            )
        summary.update(
            window=window[0], scheduled_at=iso(window[1]), deadline=iso(window[2])
        )
        last_success = (last_pipeline_state(root, symbol) or {}).get("last_success")
        if commodity:
            existing = last_success
            if existing and not iso(window[1]) <= existing["started_at"] < iso(
                window[2]
            ):
                existing = None
        else:
            with store.read() as db:
                existing = window_snapshot(db, symbol, window[1], window[2])
                if existing and existing["started_at"] > (
                    (last_success or {}).get("started_at") or ""
                ):
                    # The capture can commit before the pipeline status is published.
                    _finish(
                        dict(
                            summary,
                            run_id=existing["id"],
                            status=existing["status"],
                            started_at=existing["started_at"],
                            finished_at=existing["finished_at"],
                            trading_date=existing["trading_date"],
                            as_of=_snapshot_as_of(db, existing["id"]),
                        ),
                        root,
                        recovered=True,
                    )
        if existing:
            return dict(
                summary,
                status="not_due",
                reason=f"{window[0]} window already has snapshot run {(existing.get('id') or existing.get('run_id'))} ({existing['status']})",
            )

    wait = settings["market_data_wait_seconds"]
    if if_due:
        wait = max(0.0, min(wait, (window[2] - now).total_seconds()))
    availability = connection_window(root, now)
    if availability:
        opens, closes = availability
        # The large CL chain took up to 24 minutes during the audit.
        reserve = timedelta(minutes=5 if commodity else 25)
        latest_start = closes - reserve
        if not opens <= now <= latest_start:
            return dict(
                summary,
                status="not_due",
                reason=CLOSED
                if now < opens
                else "Too little time remains in the IBKR connection window",
            )
        wait = min(wait, (latest_start - now).total_seconds())
    with market_data_lock.hold(
        root,
        f"{symbol} options snapshot",
        wait,
        sleep=sleep,
        **({"clock": lock_clock} if lock_clock else {}),
    ) as lines:
        summary["market_data_wait_seconds"] = lines.waited_seconds
        if not lines.acquired:
            for name in ("collection", "gamma", "volatility"):
                stages[name] = dict(
                    status="skipped", reason="IBKR market-data lines busy"
                )
            summary.update(
                status="failed",
                blocked_by=lines.describe(),
                error=f"IBKR market-data lines still held by {lines.describe()} after "
                f"{lines.waited_seconds:.0f} s"
                + (" (window closed)" if if_due else ""),
            )
            return _finish(summary, root)
        if (
            availability
            and (clock or (lambda: datetime.now(timezone.utc)))() > latest_start
        ):
            return dict(
                summary,
                status="not_due",
                reason="Too little time remains in the IBKR connection window",
            )
        snapshot = collect(make_gateway, store, config, symbol, settings, sleep, clock)
    run_id = snapshot.get("run_id")
    stages["collection"] = {
        k: snapshot.get(k)
        for k in (
            "status",
            "run_id",
            "trading_date",
            "futures",
            "expiries",
            "contracts_requested",
            "complete_count",
            "partial_count",
            "failed_count",
            "oi_coverage",
            "iv_coverage",
            "greeks_coverage",
            "validation",
            "error",
            "attempts",
            "duration_seconds",
        )
    }
    summary.update(run_id=run_id, trading_date=snapshot.get("trading_date"), as_of=None)
    if snapshot["status"] not in USABLE:
        for name in ("gamma", "volatility"):
            stages[name] = dict(
                status="skipped", reason="no usable snapshot from this sync"
            )
        summary.update(
            status="failed", error=snapshot.get("error") or "collection failed"
        )
        return _finish(summary, root)
    with store.read() as db:
        summary["as_of"] = _snapshot_as_of(db, run_id)
    if not analytics or commodity:
        for name in ("gamma", "volatility"):
            stages[name] = dict(
                status="skipped",
                reason="WTI-specific model"
                if commodity
                else "calculated by the dashboard host after import",
            )
        summary["status"] = snapshot["status"]
        return _finish(summary, root)

    for name, stage in (
        ("gamma", lambda: gamma_stage(store, config, symbol, run_id, root)),
        (
            "volatility",
            lambda: volatility_stage(
                make_gateway, store, config, symbol, run_id, root, rate_refresh
            ),
        ),
    ):
        try:
            stages[name] = stage()
        except Exception as exc:  # the snapshot is stored and usable; analytics can be rebuilt from it later
            log.exception("%s stage failed", name)
            stages[name] = dict(status="failed", error=f"{type(exc).__name__}: {exc}")
    degraded = snapshot["status"] != "ok" or any(
        s.get("status") not in ("ok", "skipped")
        for k, s in stages.items()
        if k != "collection"
    )
    summary["status"] = "partial" if degraded else "ok"
    return _finish(summary, root)


def _snapshot_as_of(db, run_id):
    return db.scalar(
        "SELECT MAX(captured_at) FROM option_observations WHERE run_id = ?",
        (run_id,),
    )


def _finish(summary, root, *, recovered=False):
    """Persist the latest attempt and the latest usable snapshot for status displays."""
    if not recovered:
        summary["finished_at"] = iso(datetime.now(timezone.utc))
    path = Path(root) / "state" / f"options_pipeline_{summary['symbol']}.json"
    try:
        previous = json.loads(path.read_text()) if path.exists() else {}
        state = dict(
            last_attempt={
                k: summary.get(k)
                for k in (
                    "status",
                    "started_at",
                    "finished_at",
                    "run_id",
                    "trading_date",
                    "as_of",
                    "error",
                    "window",
                    "scheduled_at",
                    "market_data_wait_seconds",
                    "blocked_by",
                )
            },
            last_success=previous.get("last_success"),
        )
        if summary["status"] in USABLE:
            state["last_success"] = state["last_attempt"]
        previous_attempt = previous.get("last_attempt") or {}
        if (
            recovered
            and (previous_attempt.get("started_at") or "") > summary["started_at"]
        ):
            state["last_attempt"] = previous_attempt
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(state, indent=2, default=str))
        pending.replace(path)
    except (OSError, ValueError) as exc:
        log.warning("Could not write %s: %s", path, exc)
    return summary


def last_pipeline_state(root, symbol):
    path = Path(root) / "state" / f"options_pipeline_{symbol}.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None

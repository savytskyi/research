"""JSON API for the Signal Monitor and the Market Pulse adapter.

frontend/server/research/tradingSignals.ts runs ``python -m backend.analytics.trading_signals.api <endpoint> '<json params>'`` and relays the one
envelope printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.

Stored endpoints read the history (research.duckdb, schema trading_signals; written by trading_signals/sync.py) and never compute signals:
  monitor (recent_days), signal (id, limit), history (limit), pulse (horizon), reproduce (id)
Research endpoints (read the separate research tables, schema signal_research, written by ``python -m backend.analytics.trading_signals.research build``):
  research                        latest research run: testability, event counts, headline outcomes, ranking, gaps
  research_signal (id)            one rule: feasibility, outcomes per horizon, eras, regimes, events, state episodes
  research_event (id, day)        the stored engine record of one historical onset, recomputed from its stored snapshot
Computed endpoints:
  registry                        definitions, metric catalog, evidence groups and clusters, policy
  evaluate (as_of)                a fresh evaluation that is NOT stored; with as_of, a point-in-time replay in which
                                  providers without a point-in-time view are unavailable
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import sys
import zlib

import duckdb
import backend.storage as storage

from . import engine, metrics, registry
from .research_store import ResearchStore, obsolete_reason
from .store import Store
from backend.common.paths import ROOT

ENDPOINTS = (
    "monitor",
    "signal",
    "history",
    "pulse",
    "reproduce",
    "registry",
    "evaluate",
    "research",
    "research_signal",
    "research_event",
)
PARAMETERS = dict(
    monitor={"recent_days"},
    signal={"id", "limit"},
    history={"limit"},
    pulse={"horizon"},
    reproduce={"id"},
    registry=set(),
    evaluate={"as_of", "provenance"},
    research=set(),
    research_signal={"id"},
    research_event={"id", "day"},
)
HORIZONS = ("short", "swing", "long")
DISCLAIMER = (
    "Candidate rules only: none is validated as profitable or predictive, none is an entry or exit trigger, and no "
    "trade is opened or closed. States describe stored observations against transparent thresholds."
)


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _int(params, name, default, low, high):
    raw = params.get(name)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ApiError(f"{name} must be an integer")
    if not low <= value <= high:
        raise ApiError(f"{name} must be within {low}..{high}")
    return value


def _instant(raw, name):
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(f"{name} must be an ISO date or timestamp")
    if len(str(raw)) == 10:
        value = value.replace(hour=23, minute=59, second=59)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def compact(r):
    """List row: state, strength, what triggered it and what is missing; the full record comes from ``signal``."""
    obs = r.get("observations") or []
    return dict(
        id=r["id"],
        title=r["title"],
        family=r["family"],
        classification=r["classification"],
        usage=r["usage"],
        horizons=r["horizons"],
        research_status=r["research_status"],
        state=r["state"],
        previous_state=r["previous_state"],
        transition=r["transition"],
        strength=r["strength"],
        confidence=r["confidence"],
        observed_through=r["observed_through"],
        cadences=r["cadences"],
        activated_at=r["activated_at"],
        active_since=r["active_since"],
        triggered_by=r["triggered_by"],
        missing_confirmations=r["missing_confirmations"],
        missing_data=[
            dict(metric=o["metric"], label=o["label"], reason=o["reason"])
            for o in r["missing_data"]
        ],
        stale_data=[
            dict(
                metric=o["metric"],
                label=o["label"],
                reason=o["reason"],
                period=o.get("period"),
            )
            for o in r["stale_data"]
        ],
        reasons=r["reasons"],
        evidence_groups=r["evidence_groups"],
        supporting=sum(1 for e in r["supporting"] if e["result"] is True),
        contradicting=sum(1 for e in r["contradicting"] if e["result"] is True),
        inputs=[
            dict(
                metric=o["metric"],
                value=o["value"],
                unit=o["unit"],
                period=o.get("period"),
                status=o["status"],
            )
            for o in obs
        ],
    )


def _open(root):
    try:
        return Store(root, readonly=True)
    except (
        FileNotFoundError,
        storage.StorageError,
        storage.LockTimeout,
        duckdb.Error,
    ) as error:
        raise ApiError(f"signal history unavailable: {error}", 503)


def _latest(store):
    try:
        row = store.latest()
    except (storage.StorageError, storage.LockTimeout, duckdb.Error) as error:
        raise ApiError(f"signal history unavailable: {error}", 503)
    if not row:
        raise ApiError(
            "no stored evaluation yet; run python -m backend.analytics.trading_signals.sync",
            503,
        )
    return row


def _evaluation_meta(row, cfg, now):
    age = (now - engine.parse_instant(row["last_confirmed_at"])).total_seconds() / 3600
    limit = cfg["engine"].get("evaluation_stale_hours", 26)
    return dict(
        id=row["id"],
        evaluated_at=row["evaluated_at"],
        last_confirmed_at=row["last_confirmed_at"],
        captured_at=row["captured_at"],
        engine_version=row["engine_version"],
        registry_digest=row["registry_digest"],
        snapshot_digest=row["snapshot_digest"],
        result_digest=row["result_digest"],
        age_hours=round(age, 1),
        stale=age > limit,
        stale_after_hours=limit,
        providers=json.loads(row["providers"]),
    )


def monitor(root, cfg, params, now):
    days = _int(params, "recent_days", cfg["engine"]["recent_days"], 1, 365)
    store = _open(root)
    try:
        row = _latest(store)
        results = store.states(row["id"])
        since = engine.iso(now - timedelta(days=days))
        recent = store.transitions(
            since,
            kinds=(
                "triggered",
                "confirmed",
                "invalidated",
                "expired",
                "lapsed",
                "candidate",
            ),
        )
    finally:
        store.close()
    current = {r["id"]: r for r in results}
    by = lambda state: [compact(r) for r in results if r["state"] == state]
    for t in recent:
        t["current_state"] = (current.get(t["signal_id"]) or {}).get("state")
        t["title"] = (current.get(t["signal_id"]) or {}).get("title")
    return dict(
        evaluation=_evaluation_meta(row, cfg, now),
        recent_days=days,
        disclaimer=DISCLAIMER,
        summary=json.loads(row["summary"]),
        sections=dict(
            active=by("active"),
            pending_confirmation=by("pending_confirmation"),
            invalidated=by("invalidated"),
            expired=by("expired"),
            unknown=by("unknown"),
            inactive=by("inactive"),
        ),
        recently_triggered=[
            t for t in recent if t["transition"] in ("triggered", "confirmed")
        ],
        recently_invalidated=[t for t in recent if t["transition"] == "invalidated"],
        recent_transitions=recent[:100],
        families=cfg["families"],
        usages=cfg["usages"],
    )


def signal(root, cfg, params, now):
    sid = params.get("id")
    definition = next((s for s in cfg["signals"] if s["id"] == sid), None)
    if not definition:
        raise ApiError(f"unknown signal: {sid}", 404)
    limit = _int(params, "limit", 60, 1, 1000)
    store = _open(root)
    try:
        row = _latest(store)
        record = next((r for r in store.states(row["id"]) if r["id"] == sid), None)
        history = store.history(sid, limit)
    finally:
        store.close()
    return dict(
        definition=definition,
        record=record,
        evaluation=_evaluation_meta(row, cfg, now),
        history=history,
        disclaimer=DISCLAIMER,
        usage_note=cfg["usages"][definition["usage"]],
    )


def history(root, cfg, params, now):
    limit = _int(params, "limit", 50, 1, 1000)
    store = _open(root)
    try:
        return dict(
            evaluations=store.evaluations(limit),
            note="Live evaluations only, written forward in time. No evaluation is backfilled from revised data.",
        )
    finally:
        store.close()


def pulse(root, cfg, params, now):
    horizon = params.get("horizon") or "swing"
    if horizon not in HORIZONS:
        raise ApiError("horizon must be short, swing or long")
    store = _open(root)
    try:
        row = _latest(store)
        results = store.states(row["id"])
        recent = store.transitions(
            engine.iso(now - timedelta(days=cfg["engine"]["recent_days"])),
            kinds=("triggered", "confirmed", "invalidated"),
        )
    finally:
        store.close()
    scoped = [r for r in results if horizon in r["horizons"]]
    item = lambda r: dict(
        id=r["id"],
        title=r["title"],
        classification=r["classification"],
        usage=r["usage"],
        state=r["state"],
        strength=r["strength"],
        confidence=(r["confidence"] or {}).get("label"),
        observed_through=r["observed_through"],
        cadences=r["cadences"],
        missing=[m["label"] for m in r["missing_confirmations"]][:3],
    )
    ind = engine.independent(cfg, scoped)
    ids = {r["id"] for r in scoped}
    return dict(
        evaluation=_evaluation_meta(row, cfg, now),
        horizon=horizon,
        link="/signals",
        disclaimer=DISCLAIMER,
        active=[item(r) for r in scoped if r["state"] == "active"],
        pending=[item(r) for r in scoped if r["state"] == "pending_confirmation"],
        counts={s: sum(1 for r in scoped if r["state"] == s) for s in engine.STATES},
        independent={
            k: dict(
                active=v["active"],
                independent=v["independent"],
                overlapping=v["overlapping"],
            )
            for k, v in ind.items()
        },
        recent=[t for t in recent if t["signal_id"] in ids][:10],
    )


def reproduce(root, cfg, params, now):
    eid = _int(params, "id", None, 1, 10**9)
    store = _open(root)
    try:
        row = store.evaluation(eid) if eid else _latest(store)
        if not row:
            raise ApiError(f"evaluation {eid} not found", 404)
        stored_cfg = store.registry(row["registry_digest"])
        snapshot = store.snapshot(row)
        previous = json.loads(row["previous"])
    finally:
        store.close()
    if row["engine_version"] != engine.ENGINE_VERSION:
        return dict(
            id=row["id"],
            reproducible=False,
            reason=f"stored with {row['engine_version']}, running {engine.ENGINE_VERSION}",
        )
    again = engine.evaluate(
        stored_cfg, snapshot, previous, engine.parse_instant(row["evaluated_at"])
    )
    return dict(
        id=row["id"],
        evaluated_at=row["evaluated_at"],
        stored_digest=row["result_digest"],
        recomputed_digest=again["result_digest"],
        reproducible=again["result_digest"] == row["result_digest"],
        registry_digest=row["registry_digest"],
        current_registry_digest=registry.digest(cfg),
    )


def registry_view(cfg):
    return dict(
        signals=cfg["signals"],
        families=cfg["families"],
        usages=cfg["usages"],
        notes=cfg["notes"],
        engine=cfg["engine"],
        evidence_groups=cfg["evidence_groups"],
        evidence_clusters=cfg["evidence_clusters"],
        metrics=list(metrics.CATALOG.values()),
        digest=registry.digest(cfg),
        engine_version=engine.ENGINE_VERSION,
        states=engine.__doc__,
        policy=registry.__doc__,
        disclaimer=DISCLAIMER,
        documentation="docs/oil-research.md",
    )


def evaluate_now(root, cfg, params, now):
    as_of = _instant(params["as_of"], "as_of") if params.get("as_of") else None
    if as_of and as_of > now:
        raise ApiError("as_of cannot be in the future")
    provenance = params.get("provenance", "strict")
    if provenance not in ("strict", "reconstructed"):
        raise ApiError("provenance must be strict or reconstructed")
    snapshot = metrics.capture(
        root, now=as_of or now, as_of=as_of, provenance=provenance
    )
    result = engine.evaluate(cfg, snapshot, {}, as_of or now)
    return dict(
        result,
        stored=False,
        provenance=provenance if as_of else "current",
        disclaimer=DISCLAIMER,
        note=(
            f"{provenance.capitalize()} replay uses Inventory Intelligence and Supply & Demand. "
            "Lifecycle states start fresh."
        )
        if as_of
        else "Fresh evaluation from current stores, not written to history; lifecycle states start fresh.",
    )


@contextmanager
def _research_read(root):
    store = None
    try:
        store = ResearchStore(root, readonly=True)
        run = store.latest(include_unpublished=True)
        # A previous completed publication can hide an abandoned newer run.
        if (
            run
            and (run["status"] == "running" or store.has_running())
            and not store.publishing()
        ):
            store.recover_interrupted()
            run = store.latest(include_unpublished=True)
        if run and run["status"] not in ("ok", "running"):
            print(
                f"Signal research run {run['id']} failed: {run['summary']}",
                file=sys.stderr,
            )
            raise ApiError("The latest signal research publication failed.", 503)
        yield store, run
    except (
        OSError,
        EOFError,
        ValueError,
        zlib.error,
        storage.StorageError,
        storage.LockTimeout,
        duckdb.Error,
    ) as error:
        print(f"Signal research read failed: {error}", file=sys.stderr)
        raise ApiError("Signal research storage could not be read.", 503) from error
    finally:
        if store is not None:
            store.close()


def _research_run(run):
    if not run or run["status"] != "ok":
        raise ApiError("No completed signal research run has been published.", 404)
    return run


def _artifact(store, run, name):
    artifact = store.artifact(run["id"], name)
    if artifact is None:
        raise ApiError(
            f"Signal research run {run['id']} is missing its {name} artifact.", 503
        )
    return artifact


def research(root, cfg, params, now):
    with _research_read(root) as (store, run):
        if not run:
            return dict(status="unpublished")
        if run["status"] == "running":
            return dict(status="building", started_at=run["created_at"])
        report = _artifact(store, run, "report")
    prospective = report.get("prospective", {})
    if prospective.get("available") and "counts_by_registry" not in prospective:
        report = dict(
            report,
            prospective=dict(
                available=False,
                reason="Refresh the research report to see live counts by registry.",
                events=[],
            ),
        )
    current = registry.digest(cfg)
    return dict(
        report,
        status="published",
        obsolete_reason=obsolete_reason(json.loads(run["params"])),
        registry_current=current == report["registry_digest"],
        current_registry_digest=current,
    )


def episodes(states):
    """Consecutive runs of one state: [{state, start, end, days}]."""
    out = []
    for row in states:
        if out and out[-1]["state"] == row["state"]:
            out[-1].update(end=row["day"], days=out[-1]["days"] + 1)
        else:
            out.append(
                dict(state=row["state"], start=row["day"], end=row["day"], days=1)
            )
    return out


def research_signal(root, cfg, params, now):
    sid = params.get("id")
    with _research_read(root) as (store, candidate):
        run = _research_run(candidate)
        rules = _artifact(store, run, "rules")
        audit = _artifact(store, run, "audit")
        if sid not in rules:
            raise ApiError(f"unknown signal: {sid}", 404)
        states = store.states(run["id"], sid)
        definition = next(
            (
                s
                for s in (store.registry(run["registry_digest"]) or {}).get(
                    "signals", []
                )
                if s["id"] == sid
            ),
            None,
        )
    return dict(
        rule=rules[sid],
        feasibility=next((r for r in audit.get("rules", []) if r["id"] == sid), None),
        definition=definition,
        episodes=episodes(states),
        run=dict(
            id=run["id"],
            created_at=run["created_at"],
            registry_digest=run["registry_digest"],
            start=run["start_day"],
            end=run["end_day"],
            obsolete_reason=obsolete_reason(json.loads(run["params"])),
        ),
        disclaimer=DISCLAIMER,
    )


def research_event(root, cfg, params, now):
    sid, day = params.get("id"), params.get("day")
    if not sid or not day:
        raise ApiError("id and day are required")
    with _research_read(root) as (store, candidate):
        run = _research_run(candidate)
        event = store.event(run["id"], sid, day)
        snap = store.snapshot(run["id"], day)
        stored_cfg = store.registry(run["registry_digest"])
    if not event:
        raise ApiError(f"no stored onset of {sid} on {day}", 404)
    if not snap or not stored_cfg:
        raise ApiError(
            f"Signal research run {run['id']} has incomplete onset evidence.", 503
        )
    again = engine.evaluate(
        stored_cfg,
        snap["snapshot"],
        snap["previous"],
        engine.parse_instant(snap["evaluated_at"]),
    )
    recomputed = next(r for r in again["results"] if r["id"] == sid)
    return dict(
        record=event["record"],
        evaluated_at=snap["evaluated_at"],
        providers={
            name: metrics.replay_provider_diagnostics(info)
            for name, info in snap["snapshot"]["providers"].items()
        },
        obsolete_reason=obsolete_reason(json.loads(run["params"])),
        reproduce=dict(
            stored_digest=snap["result_digest"],
            recomputed_digest=again["result_digest"],
            reproducible=again["result_digest"] == snap["result_digest"]
            and engine.sha(recomputed) == engine.sha(event["record"]),
        ),
        note="Reconstructed research evaluation: stored apart from live history and never shown as a live state.",
    )


def handle(endpoint, params, root=ROOT, now=None):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"trading-signals endpoint not found: {endpoint}", 404)
    unknown = set(params) - PARAMETERS[endpoint]
    if unknown:
        raise ApiError(f"unknown parameter: {sorted(unknown)[0]}")
    try:
        cfg = registry.load(root)
    except registry.RegistryError as error:
        raise ApiError(f"signal registry invalid: {error}", 503)
    now = now or datetime.now(timezone.utc)
    if endpoint == "registry":
        return registry_view(cfg)
    return dict(
        monitor=monitor,
        signal=signal,
        history=history,
        pulse=pulse,
        reproduce=reproduce,
        evaluate=evaluate_now,
        research=research,
        research_signal=research_signal,
        research_event=research_event,
    )[endpoint](root, cfg, params, now)


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "monitor"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        if not isinstance(params, dict):
            raise ApiError("parameters must be a JSON object")
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, default=str))


if __name__ == "__main__":
    main(sys.argv)

"""Historical signal research: feasibility audit, point-in-time reconstruction, outcome analysis and ranking.

    python -m backend.analytics.trading_signals.research build [--start 2005-01-03] [--end YYYY-MM-DD] [--workers N]

Phases:
  A  feasibility    trading_signals/feasibility.py: inputs, measured coverage, vintages and a class for each rule
  B  reconstruction trading_signals/reconstruct.py: unchanged registry and engine.evaluate on point-in-time snapshots,
                    one research day at a time, lifecycle states carried forward; stored in the research database
                    (trading_signals/research_store.py), never in the live history
  C  outcomes       trading_signals/outcomes.py: roll-adjusted CL returns, excursions, realized volatility and tails
                    after each onset, against the rule's own unconditional baseline
  D  presentation   trading_signals/api.py research endpoints, /signals/research
  C2 robustness    trading_signals/robustness.py: event clusters, cluster and year-block bootstrap intervals,
                    Benjamini-Hochberg q-values, crisis-excluded, period and leave-one-out sensitivity, tail-risk study,
                    overlap between rules
  E  prioritization ``prioritize`` (score, first method) and ``validation_ranking`` (robustness checks), and
                    reports/signal_research_latest.{json,md}

    python -m backend.analytics.trading_signals.research reanalyze   # phases C-E again on the latest run's stored states (no reconstruction)

Everything is in-sample description. Thresholds are the registry's as written (nothing is fitted), but they were chosen
by people who had seen this history, so nothing here is out-of-sample. Out-of-sample evidence comes only from live
evaluations stored after a rule was defined (``prospective``). No rule's research_status is changed.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
import traceback

from . import (
    engine,
    feasibility,
    outcomes as oc_mod,
    reconstruct,
    registry,
    robustness as rb,
)
from .research_store import RESEARCH_VERSION, ResearchStore, obsolete_reason
from backend.common.paths import ROOT
from backend.markets.pricing.clprices import ROLL_DAYS

DISCLAIMER = (
    "Descriptive, in-sample research on reconstructed history. No rule is validated, predictive or a trade "
    "recommendation; thresholds were not optimized, and favourable in-sample results are not evidence that a rule "
    "works. Out-of-sample evidence comes only from live evaluations recorded after each rule was defined."
)
QUALITY_SCORE = dict(pit=1.0, partial=0.6, revised=0.3, insufficient=0.0)
# Evidence tiers shown as badges: only point-in-time inputs give point-in-time evidence; partial reconstructions and
# revised data are exploratory; prospective evidence comes only from live evaluations (``prospective``).
TIERS = dict(
    pit="point_in_time",
    partial="exploratory_partial",
    revised="exploratory_revised",
    insufficient="insufficient",
)
TIER_LABEL = dict(
    point_in_time="Point-in-time (historical, in-sample)",
    exploratory_partial="Exploratory: partial reconstruction",
    exploratory_revised="Exploratory: revised data",
    insufficient="Insufficient data",
    prospective="Prospective (live, out-of-sample)",
)
VALIDATION_GROUPS = dict(
    further_validation="Worth further validation",
    fragile="Fragile: fails robustness checks",
    no_evidence="No difference from baseline",
    cannot_evaluate="Cannot yet be evaluated",
)
WEIGHTS = dict(
    data_quality=0.25,
    sample=0.20,
    stability=0.20,
    swing_relevance=0.15,
    tail_relevance=0.20,
)
PROSPECTIVE_HISTORY_LIMIT = 10_000
GAP_FIXES = {
    "cl_listed": "Check which expired CL contracts are available as daily bars through IBKR (includeExpired). "
    "Use entitled historical CME Globex settlements for remaining gaps. Preserve contract IDs and identify daily "
    "bar closes and settlements separately. Keep spot series (EIA RWTC / FRED DCOILWTICO) separate from futures.",
    "cl_options": "Licensed historical CL options settlements or IV (CME DataMine, CVOL) to rank ATM IV and 25-delta skew "
    "before October 2026; otherwise wait for ~200 sessions of own collection.",
    "wpsr_consensus": "Record the pre-release WPSR consensus every week (quality pre_release) so the surprise rules accumulate "
    "genuine expectations; a historical licensed survey would be needed for a backtest.",
    "wpsr": "Import first-release WPSR values from the EIA weekly archive (issue tables mapped to series) so values, not only "
    "release times, are point in time.",
    "cftc": "Record actual CFTC release dates (and the corrections file) instead of the Tuesday + 3 days estimate.",
    "cracks_spot": "Collect listed HO/RB settlements (now and historical) so cracks use the live basis, and record EIA spot "
    "publication dates.",
    "ms_derived": "Needs listed curve history (see cl_listed) and a point-in-time Market Structure replay.",
    "cl_archival": "Listed CL history with contract IDs would replace the inferred roll calendar.",
}


def _iso_now():
    return engine.iso(datetime.now(timezone.utc))


# Build ----------------------------------------------------------------------------------------------------------------
def build(
    root=ROOT,
    start=reconstruct.START,
    end=None,
    workers=None,
    path=None,
    log=print,
    *,
    provenance="strict",
):
    if provenance not in ("strict", "reconstructed"):
        raise ValueError("provenance must be strict or reconstructed")
    root = Path(root)
    now = datetime.now(timezone.utc)
    end = end or (now.date() - timedelta(days=1)).isoformat()
    if reconstruct.eval_instant(start) > reconstruct.eval_instant(end):
        raise ValueError("start must be on or before end")
    if reconstruct.eval_instant(end) > now:
        raise ValueError("end must have a completed UTC evaluation day")
    workers = workers or (
        2 if provenance == "strict" else reconstruct.default_workers()
    )
    store = ResearchStore(root, path)
    with store.publisher():
        return _build(root, start, end, workers, store, log, provenance)


def _build(root, start, end, workers, store, log, provenance):
    cfg = registry.load(root)
    digest = registry.digest(cfg)
    started = time.monotonic()
    log(f"Signal research: {start} → {end}")
    params = dict(
        start=start,
        end=end,
        eval_time="23:59:59Z",
        roll_days=ROLL_DAYS,
        horizons=list(oc_mod.HORIZONS),
        research_version=RESEARCH_VERSION,
        outcome_basis="verified_listed_cl_at_utc_evaluation"
        if provenance == "strict"
        else "archival_ranks",
        provenance=provenance,
    )
    run_id = store.start(
        cfg, digest, engine.ENGINE_VERSION, start, end, params, _iso_now()
    )
    states = {s["id"]: [] for s in cfg["signals"]}
    try:
        log(f"Preparing inputs for research run {run_id}")
        coverage = feasibility.measure(root)
        audit = feasibility.audit(cfg, root, coverage)
        days, cl, inv, sd, pos, vol, ms = reconstruct.build_inputs(
            root, start, end, workers, log, provenance=provenance
        )
        if not days:
            raise ValueError("research range has no evaluation days")

        def on_day(day, snap, previous, result):
            onset_ids = {
                r["id"]
                for r in result["results"]
                if r["transition"] in ("triggered", "candidate", "confirmed")
            }
            store.write_day(run_id, day, snap, previous, result, onset_ids)
            for r in result["results"]:
                states[r["id"]].append((day, r["state"]))

        log(f"Evaluating {len(days)} research days")
        reconstruct.run(
            cfg, days, inv, sd, pos, vol, ms, on_day, log, provenance=provenance
        )
        store.commit()
        report, rules = analyze(
            root, cfg, digest, run_id, params, audit, states, cl, len(days), log
        )
        summary = dict(
            rules=len(rules),
            classes={
                c: sum(1 for r in rules if r["category"] == c)
                for c in feasibility.CLASSES
            },
            events=sum(r["counts"]["onsets"] for r in rules),
            elapsed_seconds=round(time.monotonic() - started, 1),
        )
        _withdraw_reports(root)
        store.finish(
            run_id,
            _iso_now(),
            summary,
            dict(
                report=report,
                rules={r["id"]: r for r in rules},
                audit=audit,
                **({"verified_cl": cl.evidence} if provenance == "strict" else {}),
            ),
        )
    except BaseException as error:
        store.fail(run_id, _iso_now(), f"{type(error).__name__}: {error}")
        raise
    finally:
        store.close()
    write_reports(root, report, cl)
    log(f"Research run {run_id} stored in {summary['elapsed_seconds']} s")
    return run_id, report


def reanalyze(root=ROOT, path=None, log=print):
    """Phases C-E again on the latest completed run's stored daily states (same registry, snapshots and events), with
    frozen verified prices for strict runs or current archival prices for reconstructed runs. Replaces analysis artifacts."""
    root = Path(root)
    store = ResearchStore(root, path)
    with store.publisher():
        return _reanalyze(root, store, log)


def _reanalyze(root, store, log):
    try:
        run = store.latest()
        if not run:
            raise RuntimeError(
                "no completed research run; run python -m backend.analytics.trading_signals.research build"
            )
        cfg = store.registry(run["registry_digest"])
        audit = store.artifact(run["id"], "audit")
        original_params = json.loads(run["params"])
        if reason := obsolete_reason(original_params):
            raise RuntimeError(f"{reason} Build a new run from retained evidence.")
        params = dict(
            original_params,
            research_version=RESEARCH_VERSION,
            reanalyzed_at=_iso_now(),
        )
        states = {
            s["id"]: [(r["day"], r["state"]) for r in store.states(run["id"], s["id"])]
            for s in cfg["signals"]
        }
        n_days = len(next(iter(states.values()), []))
        from backend.markets.pricing.clprices import ContinuousCL

        if params.get("provenance") == "strict":
            from .verified_prices import VerifiedCL

            if (
                run["engine_version"] != engine.ENGINE_VERSION
                or params.get("roll_days") != ROLL_DAYS
                or params.get("horizons") != list(oc_mod.HORIZONS)
            ):
                raise RuntimeError(
                    "Incompatible strict methodology. Rebuild the research run."
                )
            cl = VerifiedCL(store.artifact(run["id"], "verified_cl"), params["end"])
        else:
            cl = ContinuousCL(root, params.get("roll_days", 5))
        log(
            f"Reanalysing run {run['id']} ({run['start_day']} → {run['end_day']}, {n_days} research days)"
        )
        report, rules = analyze(
            root,
            cfg,
            run["registry_digest"],
            run["id"],
            params,
            audit,
            states,
            cl,
            n_days,
            log,
        )
        _withdraw_reports(root)
        store.replace_artifacts(
            run["id"],
            dict(report=report, rules={r["id"]: r for r in rules}, audit=audit),
            params,
        )
    finally:
        store.close()
    write_reports(root, report, cl)
    log(f"Research run {run['id']} reanalysed")
    return run["id"], report


# Analysis -------------------------------------------------------------------------------------------------------------
def analyze(root, cfg, digest, run_id, params, audit, states, cl, n_days, log=print):
    log("Analysing outcomes")
    outcomes = oc_mod.Outcomes(
        cl, () if params.get("provenance") == "strict" else reconstruct.ovx_series(root)
    )
    rules = []
    for s in cfg["signals"]:
        rules.append(
            analyze_rule(
                s,
                states[s["id"]],
                next(a for a in audit["rules"] if a["id"] == s["id"]),
                outcomes,
            )
        )
    log("Robustness: multiple testing, sensitivity, overlap")
    robustness = robust_summary(rules, states)
    prospective_view = (
        dict(
            available=False,
            reason="Live transitions are outside the strict historical replay",
            events=[],
        )
        if params.get("provenance") == "strict"
        else prospective(root)
    )
    ranking = prioritize(rules, cfg)
    validation = validation_ranking(rules, robustness)
    report = make_report(
        cfg,
        digest,
        run_id,
        params,
        audit,
        rules,
        ranking,
        prospective_view,
        cl,
        n_days,
        validation,
        robustness,
    )
    return report, rules


def robust_summary(rules, states):
    """Benjamini-Hochberg across all rules, verdicts per rule, horizon profiles of the tail study, overlap between rules."""
    tests = {r["id"]: r["robustness"]["tests"] for r in rules}
    primary = {r["id"]: rb.primary_measure(r["classification"]) for r in rules}
    n_all = rb.apply_fdr(tests)
    n_primary = rb.apply_fdr_primary(tests, primary)
    n_tail = rb.apply_tail_fdr({r["id"]: r["tail"] for r in rules if r["tail"]})
    for r in rules:
        r["robustness"]["verdict"] = rb.verdict(tests[r["id"]], r["classification"])
        r["robustness"]["verdict_rv"] = (
            rb.verdict(tests[r["id"]], "risk")
            if r["classification"] in ("bullish", "bearish")
            else None
        )
        r["robustness"]["horizon_profile"] = (
            rb.horizon_profile(r["tail"]) if r["tail"] else None
        )
    overlap = rb.overlaps(states, oc_mod.HOLDING)
    for r in rules:
        r["robustness"]["overlaps"] = [
            dict(
                other=p["b"] if p["a"] == r["id"] else p["a"],
                phi=p["phi"],
                onset_share=p["onset_share_a"]
                if p["a"] == r["id"]
                else p["onset_share_b"],
            )
            for p in overlap["pairs"]
            if r["id"] in (p["a"], p["b"])
        ]
    return dict(
        tests=dict(all=n_all, primary=n_primary, tail=n_tail),
        fdr=rb.FDR,
        min_clusters=rb.MIN_CLUSTERS,
        periods=[dict(start=a, end=b, label=lab) for a, b, lab in rb.PERIODS],
        crisis_years=list(rb.CRISIS_YEARS),
        overlap=overlap,
        method=rb.__doc__,
    )


def analyze_rule(s, states, feas, oc):
    cl = oc.cl
    direction = s["classification"]
    basis = feas["event_basis"]
    entry = lambda day: cl.next_session_after(day) if day < cl.last else None
    events = [(d, st, entry(d)) for d, st in oc_mod.onsets(states, basis)]
    other = "activated" if basis == "confirmed" else "confirmed"
    decided = [(d, st) for d, st in states if st != "unknown"]
    base_idx = sorted({i for d, _ in decided if (i := entry(d)) is not None})
    ev_idx = [i for _, _, i in events if i is not None]
    horizons = [
        oc_mod.horizon_stats(oc, s["id"], basis, h, ev_idx, base_idx, direction)
        for h in oc_mod.HORIZONS
    ]
    primary = next(h for h in horizons if h["h"] == oc_mod.PRIMARY_HORIZON)
    effect = oc_mod.primary_effect(primary, direction)
    eras = oc_mod.era_stats(oc, ev_idx, base_idx, direction)
    years = {}
    for d, _, _ in events:
        years[d[:4]] = years.get(d[:4], 0) + 1
    holding = sum(1 for _, st in states if st in oc_mod.HOLDING)
    with_outcome = sum(
        1 for i in ev_idx if oc.by_h[oc_mod.PRIMARY_HORIZON][i] is not None
    )
    category, reason = feas["cls"], feas.get("reason")
    if category != "insufficient" and with_outcome == 0:
        category, reason = (
            "insufficient",
            "No onsets inside the CL price history (to 2024-04-05).",
        )
    counts = dict(
        days=len(states),
        unknown_days=sum(1 for _, st in states if st == "unknown"),
        holding_days=holding,
        decided_first=decided[0][0] if decided else None,
        decided_last=decided[-1][0] if decided else None,
        onsets=len(events),
        onsets_other_basis=len(oc_mod.onsets(states, other)),
        other_basis=other,
        onsets_with_outcome=with_outcome,
        independent_primary=primary["n_independent"],
        first_onset=events[0][0] if events else None,
        last_onset=events[-1][0] if events else None,
        onsets_after_price_history=sum(1 for _, _, i in events if i is None),
        by_year=years,
    )
    robustness = dict(tests=rb.rule_tests(oc, s["id"], direction, ev_idx, base_idx))
    tail = (
        rb.tail_study(oc, s["id"], direction, ev_idx, base_idx)
        if category != "insufficient"
        else None
    )
    return dict(
        id=s["id"],
        title=s["title"],
        family=s["family"],
        classification=direction,
        usage=s["usage"],
        horizons_rule=s["horizons"],
        tier=TIERS[category],
        tier_label=TIER_LABEL[TIERS[category]],
        robustness=robustness,
        tail=tail,
        category=category,
        category_label=feasibility.CLASS_LABEL[category],
        category_reason=reason,
        data_cls=feas["cls"],
        event_basis=basis,
        notes=feas["notes"],
        counts=counts,
        warning=primary["warning"],
        horizons=horizons,
        primary_effect=effect,
        eras=eras,
        stability=oc_mod.stability(eras, effect["value"]),
        regimes=oc_mod.regime_stats(oc, ev_idx, base_idx),
        events=oc_mod.event_rows(oc, events),
    )


def _tail_shift(stats):
    """Largest gap between event and baseline large-move rates whose Wilson interval excludes the baseline rate."""
    best = None
    for key in ("large", "tail_up", "tail_down", "jump"):
        t = stats["tails"][key]
        ev, base, ci = t["event"]["rate"], t["baseline"]["rate"], t.get("ci")
        if ev is None or base is None or not ci:
            continue
        if ci[0] > base or ci[1] < base:
            gap = ev - base
            if best is None or abs(gap) > abs(best["gap"]):
                best = dict(measure=key, event=ev, baseline=base, gap=gap)
    return best


def prioritize(rules, cfg):
    """Rank for further investigation (not for trading). Score = weighted mean of the components below (0-1)."""
    by_id = {s["id"]: s for s in cfg["signals"]}
    out = []
    for r in rules:
        primary = next(h for h in r["horizons"] if h["h"] == oc_mod.PRIMARY_HORIZON)
        n = primary["n_independent"]
        risk_design = (
            r["usage"] == "risk_flag" or r["family"] == "positioning_volatility"
        )
        rv = (primary.get("volatility") or {}).get("rv") or {}
        observed_vol = (
            min(1.0, abs(rv["excess"]) / 5.0) if rv.get("excess") is not None else 0.0
        )
        hz = by_id[r["id"]]["horizons"]
        comp = dict(
            data_quality=QUALITY_SCORE[r["category"]],
            sample=min(1.0, n / oc_mod.MIN_ADEQUATE),
            stability=r["stability"]["score"] or 0.0,
            swing_relevance=1.0 if "swing" in hz else 0.6 if "short" in hz else 0.4,
            tail_relevance=0.5 * (1.0 if risk_design else 0.3) + 0.5 * observed_vol,
        )
        score = (
            round(sum(WEIGHTS[k] * v for k, v in comp.items()), 4)
            if r["category"] != "insufficient"
            else 0.0
        )
        effect = r["primary_effect"]
        vol_shift = rb.excludes_zero(rv.get("excess_ci"))
        tail = _tail_shift(primary)
        evidence = []
        if rb.excludes_zero(effect["ci"]):
            evidence.append(
                f"{effect['measure']}: {effect['value']:+.2f}, 95% CI {effect['ci'][0]:+.2f} to {effect['ci'][1]:+.2f}"
            )
        if vol_shift and r["classification"] in ("bullish", "bearish"):
            evidence.append(
                f"forward 20-session realized vol {rv['excess']:+.1f} pts vs baseline (CI excludes 0)"
            )
        if tail:
            evidence.append(
                f"{tail['measure'].replace('_', ' ')} rate {tail['event']:.0%} vs {tail['baseline']:.0%} baseline"
            )
        stable = (r["stability"]["score"] or 0) >= 2 / 3
        if r["category"] == "insufficient" or n < oc_mod.MIN_DESCRIBE:
            group = "cannot_evaluate"
            why = (
                r["category_reason"]
                or f"{n} independent 20-session onsets (needs {oc_mod.MIN_DESCRIBE})"
            )
        elif evidence and stable:
            group, why = (
                "further_testing",
                "; ".join(evidence) + f"; {r['stability']['note']}",
            )
        else:
            group = "weak_or_inconsistent"
            why = (
                ("; ".join(evidence) + f"; but {r['stability']['note'].lower()}")
                if evidence
                else "No measure differs from the baseline beyond its 95% interval."
            )
        out.append(
            dict(
                id=r["id"],
                title=r["title"],
                classification=r["classification"],
                category=r["category"],
                score=score,
                components={k: round(v, 3) for k, v in comp.items()},
                group=group,
                why=why,
                independent=n,
                warning=r["warning"],
            )
        )
    out.sort(key=lambda x: (-x["score"], x["id"]))
    for rank, x in enumerate(out, 1):
        x["rank"] = rank
    return dict(
        weights=WEIGHTS,
        items=out,
        method=(
            "Score = 0.25 data quality (point in time 1, partial 0.6, exploratory 0.3) + 0.20 sample (independent "
            "20-session events / 30, capped) + 0.20 stability (share of eras agreeing in sign) + 0.15 relevance to "
            "1-6 week trading (swing horizon 1, short 0.6, long 0.4) + 0.20 relevance to short-option tail risk (half by "
            "design: risk flags and positioning/volatility rules; half observed: |excess forward realized vol| / 5 pts). "
            '"Further testing" needs ≥ 10 independent events, an interval excluding the baseline, and ≥ 2/3 of eras '
            "agreeing. A ranking for research effort only."
        ),
    )


def validation_ranking(rules, robustness):
    """Rules ranked for further validation by the robustness checks of their primary 20-session measure (not a trade
    ranking). Groups: further_validation (q ≤ FDR, cluster interval excludes the baseline, and no applicable crisis,
    leave-one-out or period check fails), fragile (an interval excluded the baseline but a check fails), no_evidence,
    cannot_evaluate. Within a group: evidence tier, then share of checks passed, then |excess| / interval width."""
    tier_order = dict(
        point_in_time=0, exploratory_partial=1, exploratory_revised=2, insufficient=3
    )
    group_order = dict(
        further_validation=0, fragile=1, no_evidence=2, cannot_evaluate=3
    )
    items = []
    for r in rules:
        v = r["robustness"]["verdict"]
        t = r["robustness"]["tests"][rb.PRIMARY_HORIZON][v["measure"]]
        first_ci = (r["primary_effect"] or {}).get("ci")
        if r["category"] == "insufficient" or t["n_clusters"] < rb.MIN_CLUSTERS:
            group = "cannot_evaluate"
        elif v["robust"]:
            group = "further_validation"
        elif (
            rb.excludes_zero(t["ci"])
            or rb.excludes_zero(first_ci)
            or rb.excludes_zero(t.get("ci_year"))
        ):
            group = "fragile"
        else:
            group = "no_evidence"
        width = (t["ci"][1] - t["ci"][0]) if t.get("ci") else None
        strength = (
            abs(t["excess"]) / width if width and t.get("excess") is not None else 0.0
        )
        failed = [c["label"] for c in v["checks"] if c["passed"] is False]
        vr = r["robustness"].get("verdict_rv")
        items.append(
            dict(
                id=r["id"],
                title=r["title"],
                classification=r["classification"],
                tier=r["tier"],
                group=group,
                measure=v["measure"],
                excess=t.get("excess"),
                ci=t.get("ci"),
                ci_year=t.get("ci_year"),
                p=t.get("p"),
                q=t.get("q"),
                q_primary=t.get("q_primary"),
                clusters=t["n_clusters"],
                onsets=t["n_onsets"],
                passed=v["passed"],
                applicable=v["applicable"],
                failed=failed,
                rv_robust=bool(vr and vr["robust"]),
                overlaps=[o["other"] for o in r["robustness"]["overlaps"]],
                first_method_ci_excluded=rb.excludes_zero(first_ci),
                _key=(
                    group_order[group],
                    tier_order[r["tier"]],
                    -(v["passed"] / max(1, v["applicable"])),
                    -strength,
                    r["id"],
                ),
            )
        )
    items.sort(key=lambda x: x.pop("_key"))
    for rank, x in enumerate(items, 1):
        x["rank"] = rank
    return dict(
        items=items, groups=VALIDATION_GROUPS, method=validation_ranking.__doc__.strip()
    )


def prospective(root):
    """Summarize stored live entry transitions and episode starts by registry digest."""
    from .store import Store

    try:
        live = Store(root, readonly=True)
    except Exception as error:  # no live history yet
        return dict(
            available=False, reason=f"{type(error).__name__}: {error}", events=[]
        )
    try:
        first, last, evaluations = live.span()
        rows = live.entry_transitions(PROSPECTIVE_HISTORY_LIMIT + 1)
    finally:
        live.close()
    from backend.storage.path_io import read_data_rows

    sessions = {
        r["date"]
        for r in read_data_rows(
            Path(root) / "data/derived/pricing/contract_history.csv"
        )
        if r["product"] == "CL" and r["rank"] == "1"
    }
    days = sorted(sessions)
    events = []
    counts_by_registry = {}
    for r in rows[:PROSPECTIVE_HISTORY_LIMIT]:
        day = r["evaluated_at"][:10]
        after = sum(1 for d in days if d > day)
        point = (r["evaluation_id"], r["state"])
        episode_start = point in oc_mod.onsets(
            [(None, r["previous_decided_state"]), point], "activated"
        )
        counts = counts_by_registry.setdefault(
            r["registry_digest"],
            dict(transitions=0, candidate_activations=0, confirmations=0, episodes=0),
        )
        counts["transitions"] += 1
        counts["candidate_activations"] += r["transition"] == "candidate"
        counts["confirmations"] += r["transition"] == "confirmed"
        counts["episodes"] += episode_start
        events.append(
            dict(
                signal_id=r["signal_id"],
                evaluation_id=r["evaluation_id"],
                evaluated_at=r["evaluated_at"],
                registry_digest=r["registry_digest"],
                transition=r["transition"],
                state=r["state"],
                episode_start=episode_start,
                sessions_after=after,
                matured=[h for h in oc_mod.HORIZONS if after > h],
            )
        )
    return dict(
        available=True,
        evaluations=evaluations,
        first=first,
        last=last,
        events=events,
        counts_by_registry=counts_by_registry,
        history_limit=PROSPECTIVE_HISTORY_LIMIT,
        history_truncated=len(rows) > PROSPECTIVE_HISTORY_LIMIT,
        listed_sessions=len(days),
        listed_first=days[0] if days else None,
        listed_last=days[-1] if days else None,
        note=(
            "Entry transitions include direct triggers, candidate activations and confirmations. "
            "Candidate, active and expired states count as one episode while the hold continues. Unknown states "
            "carry forward the last known state for episode counting. Each row, including any episode start, uses the registry "
            "that produced it. Out-of-sample outcomes are pending."
        ),
    )


def make_report(
    cfg,
    digest,
    run_id,
    params,
    audit,
    rules,
    ranking,
    prospective_view,
    cl,
    n_days,
    validation=None,
    robustness=None,
):
    groups = {}
    for item in ranking["items"]:
        groups.setdefault(item["group"], []).append(item["id"])
    gaps = []
    for sid, src in audit["sources"].items():
        if src["cls"] == "pit":
            continue
        affected = sorted(
            {
                r["id"]
                for r in audit["rules"]
                if any(s["id"] == sid for s in r["sources"])
            }
        )
        gaps.append(
            dict(
                source=sid,
                label=src["label"],
                cls=src["cls"],
                rules=affected,
                limitation=src["limitations"],
                fix=GAP_FIXES.get(sid),
            )
        )
    gaps.sort(
        key=lambda g: (feasibility.CLASSES.index(g["cls"]) * -1, -len(g["rules"]))
    )

    def row(r):
        primary = next(h for h in r["horizons"] if h["h"] == oc_mod.PRIMARY_HORIZON)
        vol = (primary.get("volatility") or {}).get("rv") or {}
        return dict(
            id=r["id"],
            title=r["title"],
            family=r["family"],
            classification=r["classification"],
            usage=r["usage"],
            horizons=r["horizons_rule"],
            category=r["category"],
            category_label=r["category_label"],
            data_cls=r["data_cls"],
            category_reason=r["category_reason"],
            event_basis=r["event_basis"],
            notes=r["notes"],
            counts=r["counts"],
            warning=r["warning"],
            primary_effect=r["primary_effect"],
            stability=r["stability"],
            headline=dict(
                h=oc_mod.PRIMARY_HORIZON,
                n=primary["n_independent"],
                ret_mean=primary["return"]["event"].get("mean"),
                ret_baseline=primary["return"]["baseline"].get("mean"),
                hit_rate=(primary.get("hit_rate") or {}).get("event", {}).get("rate"),
                hit_baseline=(primary.get("hit_rate") or {})
                .get("baseline", {})
                .get("rate"),
                rv_mean=vol.get("event", {}).get("mean"),
                rv_baseline=vol.get("baseline", {}).get("mean"),
                large=primary["tails"]["large"]["event"]["rate"],
                large_baseline=primary["tails"]["large"]["baseline"]["rate"],
                usd_mean=primary["usd"]["change"]["event"].get("mean"),
                usd_baseline=primary["usd"]["change"]["baseline"].get("mean"),
                mae_usd=primary["usd"]["max_fall"]["event"].get("median"),
                mae_usd_baseline=primary["usd"]["max_fall"]["baseline"].get("median"),
            ),
            tier=r["tier"],
            tier_label=r["tier_label"],
            verdict=r["robustness"].get("verdict"),
            verdict_rv=r["robustness"].get("verdict_rv"),
            overlaps=r["robustness"].get("overlaps", []),
        )

    return dict(
        version=RESEARCH_VERSION,
        run_id=run_id,
        generated_at=_iso_now(),
        registry_digest=digest,
        engine_version=engine.ENGINE_VERSION,
        params=params,
        research_days=n_days,
        disclaimer=DISCLAIMER,
        documentation="docs/oil-research.md",
        prices=dict(cl.describe(), audit=cl.audit()),
        classes=feasibility.CLASS_LABEL,
        tiers=TIER_LABEL,
        validation=validation,
        robustness=robustness
        and {k: v for k, v in robustness.items() if k != "method"},
        priority=[
            dict(
                id=r["id"],
                title=r["title"],
                tier=r["tier"],
                classification=r["classification"],
                tail={
                    h: dict(n_clusters=st["n_clusters"], measures=st["measures"])
                    if st
                    else None
                    for h, st in r["tail"].items()
                },
                profile=r["robustness"].get("horizon_profile"),
            )
            for r in rules
            if r["id"] in rb.PRIORITY and r["tail"]
        ],
        class_counts={
            c: sum(1 for r in rules if r["category"] == c) for c in feasibility.CLASSES
        },
        rules=[row(r) for r in rules],
        ranking=ranking,
        groups=groups,
        gaps=gaps,
        prospective=prospective_view,
        sources=audit["sources"],
        methodology=dict(
            outcomes=oc_mod.__doc__,
            reconstruction=reconstruct.__doc__,
            feasibility=feasibility.__doc__,
            robustness=rb.__doc__,
            prices=sys.modules[type(cl).__module__].__doc__,
        ),
    )


# Reports --------------------------------------------------------------------------------------------------------------
def _pct(x, digits=0):
    return "—" if x is None else f"{x * 100:.{digits}f}%"


def _num(x, fmt="+.2f"):
    return "—" if x is None else format(x, fmt)


def markdown(report):
    rules = {r["id"]: r for r in report["rules"]}
    lines = [
        f"# Signal research report (run {report['run_id']}, {report['generated_at'][:10]})",
        "",
        f"> {report['disclaimer']}",
        "",
        f"Research days {report['params']['start']} → {report['params']['end']} ({report['research_days']} weekdays). CL outcomes: "
        f"{report['prices']['source']}, {report['prices']['first']} → {report['prices']['last']}; roll {report['prices']['roll_days_before_last_trade']} "
        f"sessions before last trade. Registry {report['registry_digest'][:12]}, {report['engine_version']}.",
        "",
        f"Input provenance: {report['params'].get('provenance', 'reconstructed')}.",
        *(
            [
                "Strict replay excludes positioning, market structure and volatility inputs without verified cutoff evidence."
            ]
            if report["params"].get("provenance") == "strict"
            else [
                "Reconstructed inputs may include later-vintage observations and estimated release dates."
            ]
        ),
        "",
        "## Testability",
        "",
        "| Class | Rules |",
        "| --- | --- |",
    ]
    for c, label in report["classes"].items():
        ids = [r["id"] for r in report["rules"] if r["category"] == c]
        lines.append(
            f"| {label} ({len(ids)}) | {', '.join(f'`{i}`' for i in ids) or '—'} |"
        )
    lines += [
        "",
        "## All rules (20-session horizon, independent onsets)",
        "",
        "| Rule | Class | Onsets (with outcome) | Independent | Mean return vs baseline | Hit rate vs baseline | Fwd RV vs baseline | Large-move rate vs baseline | Stability |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in report["rules"]:
        h, c = r["headline"], r["counts"]
        lines.append(
            f"| `{r['id']}` ({r['classification']}) | {r['category_label']} | {c['onsets']} ({c['onsets_with_outcome']}) | {h['n']} | "
            f"{_num(h['ret_mean'])}% / {_num(h['ret_baseline'])}% | {_pct(h['hit_rate'])} / {_pct(h['hit_baseline'])} | "
            f"{_num(h['rv_mean'], '.1f')} / {_num(h['rv_baseline'], '.1f')} | {_pct(h['large'])} / {_pct(h['large_baseline'])} | "
            f"{r['stability']['note']} |"
        )
    titles = dict(
        further_testing="Warrant further testing",
        weak_or_inconsistent="Weak or inconsistent evidence",
        cannot_evaluate="Cannot yet be evaluated",
    )
    lines += [
        "",
        "## Prioritization",
        "",
        report["ranking"]["method"],
        "",
        "| Rank | Rule | Score | Group | Why |",
        "| --- | --- | --- | --- | --- |",
    ]
    for x in report["ranking"]["items"]:
        lines.append(
            f"| {x['rank']} | `{x['id']}` | {x['score']:.2f} | {titles[x['group']]} | {x['why']} |"
        )
    for g in ("further_testing", "weak_or_inconsistent", "cannot_evaluate"):
        ids = report["groups"].get(g, [])
        lines += ["", f"### {titles[g]} ({len(ids)})", ""]
        lines += [
            f"* `{i}`: {next(x['why'] for x in report['ranking']['items'] if x['id'] == i)}"
            for i in ids
        ] or ["* none"]
    lines += _robust_markdown(report)
    lines += [
        "",
        "## Data collection gaps worth fixing",
        "",
        "| Source | Class | Rules affected | Fix |",
        "| --- | --- | --- | --- |",
    ]
    for g in report["gaps"]:
        lines.append(
            f"| {g['label']} | {report['classes'][g['cls']]} | {len(g['rules'])} | {g['fix'] or g['limitation']} |"
        )
    lines += ["", "## Out-of-sample (prospective) validation", ""]
    lines += _prospective_markdown(report["prospective"], report["registry_digest"])
    lines.append("")
    del rules
    return "\n".join(lines) + "\n"


def _prospective_markdown(p, run_digest):
    if not p["available"]:
        return [f"Live history unavailable. {p.get('reason', '')}"]
    if "counts_by_registry" not in p:
        return ["Refresh the research report to see live counts by registry."]
    lines = [
        f"{p['evaluations']} stored live evaluations since {p['first'] or '—'}. "
        f"Listed CL settlements cover {p['listed_sessions']} sessions.",
        "",
        p["note"],
    ]
    if p["history_truncated"]:
        lines += [
            "",
            f"Live history is truncated to the latest {p['history_limit']:,} entry transitions. "
            "Counts cover those rows only.",
        ]
    if not p["events"]:
        return lines + ["", "No live entry transitions recorded."]
    lines += [
        "",
        "| Stored registry | Entry transitions | Candidate activations | Confirmations | Unique episodes |",
        "|---|---:|---:|---:|---:|",
    ]
    for digest, counts in p["counts_by_registry"].items():
        label = (
            "research run registry"
            if digest == run_digest
            else "different from research run registry"
        )
        lines.append(
            f"| `{digest}` ({label}) | {counts['transitions']} | "
            f"{counts['candidate_activations']} | {counts['confirmations']} | {counts['episodes']} |"
        )
    return lines


def _ci(ci, digits=2):
    return f"[{ci[0]:+.{digits}f}, {ci[1]:+.{digits}f}]" if ci else ""


def _robust_markdown(report):
    v, rob = report.get("validation"), report.get("robustness")
    if not v:
        return []
    audit = report["prices"].get("audit") or {}
    lines = [
        "",
        "## CL return series audit",
        "",
        report["prices"]["method"],
        "",
        f"Spread-continuity calendar check: {_pct(report['prices']['spread_calendar_check']['rule']['rate'])} of "
        f"{report['prices']['spread_calendar_check']['rule']['checked']} checkable expiries confirm the inferred roll "
        f"(calendar one session earlier {_pct(report['prices']['spread_calendar_check']['one_session_earlier']['rate'])}, later "
        f"{_pct(report['prices']['spread_calendar_check']['one_session_later']['rate'])}). Repeated-price rows removed: "
        f"{report['prices']['repeated_rows_removed']}. Lowest held settlement: {audit.get('held_min_price')}; "
        f"non-positive settlements in the file: {', '.join(f'{x["day"]} rank {x["rank"]} {x["price"]}' for x in audit.get('nonpositive_settlements', [])) or 'none'} "
        f"(never held). Closest the held contract comes to its last trade: {audit.get('min_sessions_to_last_trade_held')} sessions.",
        "",
        "| Window | Contracts held | Raw rank-1 change | Raw rank-1 worst day | Holding change | Holding worst day | Back-adjusted change |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    if report["params"].get("provenance") == "strict":
        lines = ["", "## CL return series", "", report["prices"]["method"]]
    for w in audit.get("stress_windows", []):
        lines.append(
            f"| {w['label']} ({w.get('start')} → {w.get('end')}) | {', '.join(w.get('contracts', []))} | "
            f"{_num(w.get('rank1_change_usd'))} $/bbl ({_num(w.get('rank1_change_pct'), '+.1f')}%) | {_num(w.get('rank1_worst_day_pct'), '+.1f')}% | "
            f"{_num(w.get('holding_usd'))} $/bbl ({_num(w.get('holding_pct'), '+.1f')}%) | {_num(w.get('holding_worst_day_pct'), '+.1f')}% | "
            f"{_num(w.get('back_adjusted_change'))} $/bbl |"
        )
    lines += [
        "",
        "## Robustness and validation ranking",
        "",
        rob["method"] if rob and rob.get("method") else "",
        v["method"],
        "",
        f"Tests in the Benjamini-Hochberg family: {rob['tests']['all']} (rules with ≥ {rob['min_clusters']} clusters × horizons × "
        f"measures); tail-risk family: {rob['tests']['tail']}. FDR level {rob['fdr']}.",
        "",
        "| Rank | Rule | Evidence | Measure (20 sessions) | Clusters (onsets) | Excess [cluster CI] | Year-block CI | p | q (BH) | Excl. 2008/2020 | Without top event | Group | Failed checks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    rules = {r["id"]: r for r in report["rules"]}
    for x in v["items"]:
        checks = {
            c["key"]: c
            for c in ((rules[x["id"]].get("verdict") or {}).get("checks") or [])
        }
        lines.append(
            f"| {x['rank']} | `{x['id']}` | {report['tiers'][x['tier']]} | {x['measure']} | {x['clusters']} ({x['onsets']}) | "
            f"{_num(x['excess'])} {_ci(x['ci'])} | {_ci(x['ci_year'])} | {_num(x['p'], '.3f')} | {_num(x['q'], '.3f')} | "
            f"{checks.get('ex_crisis', {}).get('detail', '—')} | {checks.get('loo', {}).get('detail', '—')} | "
            f"{v['groups'][x['group']]} | {'; '.join(x['failed']) or '—'} |"
        )
    for item in report.get("priority", []):
        lines += [
            "",
            f"### Tail-risk study: `{item['id']}` ({report['tiers'][item['tier']]})",
            "",
            "Cluster-weighted event mean vs baseline; [95% interval of the difference]; q within the tail-risk family.",
            "",
            "| Measure | " + " | ".join(f"{h} sessions" for h in item["tail"]) + " |",
            "| --- |" + " --- |" * len(item["tail"]),
        ]
        names = [
            n for n in next(iter(t for t in item["tail"].values() if t))["measures"]
        ]
        for name in names:
            cells = []
            for h, t in item["tail"].items():
                m = t and t["measures"].get(name)
                if not m or m["event"] is None:
                    cells.append("—")
                    continue
                fmt = ".0%" if m["kind"] == "rate" else ".2f"
                q = f" q {m['q']:.2f}" if m.get("q") is not None else ""
                cells.append(
                    f"{format(m['event'], fmt)} vs {format(m['baseline'], fmt)} {_ci(m['ci'])}{q}"
                )
            label = next(t for t in item["tail"].values() if t)["measures"][name][
                "label"
            ]
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines.append(
            f"\nClusters per horizon: {', '.join(f'{h}: {t["n_clusters"]}' for h, t in item['tail'].items() if t)}."
        )
    if rob:
        lines += [
            "",
            "### Overlapping rules",
            "",
            rob["overlap"]["note"],
            "",
            "| Rule A | Rule B | phi | Share of A onsets near B | Share of B onsets near A |",
            "| --- | --- | --- | --- | --- |",
        ]
        for pr in rob["overlap"]["pairs"]:
            lines.append(
                f"| `{pr['a']}` | `{pr['b']}` | {_num(pr['phi'])} | {_pct(pr['onset_share_a'])} | {_pct(pr['onset_share_b'])} |"
            )
    return lines


REPORT_JSON = "reports/signal_research_latest.json"
REPORT_MD = "reports/signal_research_latest.md"
CONTRACTS = "reports/signal_research_cl_contracts.csv"


def _withdraw_reports(root):
    # Under the publisher lock, remove the previous exports before the DB commit.
    # An interruption may leave files absent, never pointing at an older analysis.
    for path in (CONTRACTS, REPORT_JSON, REPORT_MD):
        (Path(root) / path).unlink(missing_ok=True)


def write_reports(root, report, cl=None):
    from backend.common.common import atomic_write_json

    atomic_write_json(report, Path(root) / REPORT_JSON)
    rows = cl.contract_rows() if cl is not None else []
    if rows:
        import csv

        path = Path(root) / CONTRACTS
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", newline="") as handle:
            w = csv.DictWriter(handle, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        tmp.replace(path)
    path = Path(root) / REPORT_MD
    tmp = path.with_suffix(".tmp")
    tmp.write_text(markdown(report))
    tmp.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m backend.analytics.trading_signals.research"
    )
    parser.add_argument("command", choices=["build", "reanalyze"])
    parser.add_argument("--start", default=reconstruct.START)
    parser.add_argument("--end")
    parser.add_argument("--workers", type=int)
    parser.add_argument(
        "--provenance", choices=("strict", "reconstructed"), default="strict"
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "reanalyze":
            reanalyze(ROOT)
        else:
            build(ROOT, args.start, args.end, args.workers, provenance=args.provenance)
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Prepare assessments solely from existing normalized, verified dashboard files."""

import argparse
import json
import sys
from datetime import date, datetime, timezone
from time import perf_counter

from backend.analytics.assessment.audit import audit, relevant
from backend.analytics.assessment.auxiliary import audit_auxiliary
from backend.analytics.assessment.calculations import (
    VERSION,
    aggregate,
    calculate,
    net_open_interest,
)
from backend.analytics.assessment.context import (
    additional_context,
    freeze,
    infrastructure_context,
    store,
)
from backend.analytics.assessment.data import (
    Histories,
    energy_history,
    energy_ref,
)
from backend.analytics.assessment.forecast_context import forecast_context
from backend.analytics.assessment.fundamentals import build as build_fundamentals
from backend.analytics.assessment.history import publish
from backend.analytics.assessment.market_state import RULES as MARKET_STATE_RULES
from backend.analytics.assessment.market_state import build as build_market_state
from backend.analytics.assessment.policy import policy
from backend.analytics.assessment.provenance import provenance
from backend.analytics.assessment.handover import Handover, end, leave
from backend.analytics.assessment.results import AssessmentYielded, ResultCache
from backend.analytics.assessment.reproduce import catalog_part_ref, energy_input_set
from backend.analytics.assessment.trade import prepare_trade
from backend.common.paths import ROOT


FUNDAMENTAL = ("supply", "demand", "inventories")
COVERAGE_SCOPES = {
    "supply": "Observed world total liquids, fixed-country production cohorts, official national upstream production and US weekly crude",
    "demand": "Matched international/JODI demand cohorts, European national demand, official country/product consumption and US supplied products",
    "inventories": "Separate US, JODI, European territorial, official country/product and China survey stock definitions",
    "physical": "US Cushing, national refinery activity, matched intake cohorts and native-unit trade flows; no inferred global barrels lost",
    "positioning": "Managed money in WTI and Brent futures",
}
RULES = {
    "context_storage": "immutable paginated detail; checksummed manifest preserves all source references",
    "weekly_window_reports": 4,
    "monthly_window_periods": 1,
    "daily_context_days": 7,
    "market_weekdays": 5,
    "change_threshold_pct": 1,
    "positioning_threshold_percentage_points": 1,
    "seasonal_stock_percentiles": [20, 80],
    "flow_confirming_percentiles": [40, 60],
    "history_calendar_days": 1826,
    "minimum_samples": {
        "weekly_seasonal": 15,
        "monthly_seasonal": 4,
        "daily_seasonal": 60,
        "weekly": 52,
        "monthly": 24,
        "daily": 252,
    },
    "minimum_family_coverage": 0.75,
    "minimum_agreeing_families": 2,
    "opposing_family_blocks_direction": True,
    "global_confidence_cap": "medium",
    "matched_cohort_minimum_coverage": 0.75,
    "market_state": MARKET_STATE_RULES,
    "monthly_quantity_conversion": "native quantity divided by actual month days; no density assumptions",
}
LIMITATIONS = [
    (
        "All available defined national/region/world evidence is integrated, but missing reporters "
        "and publication lags still prevent a complete daily global balance. Matched cohort "
        "coverage and source scope are explicit; confidence is capped at medium."
    ),
    "Monthly observations are delayed evidence. Forecasts, aviation, weather, trade and shipping are context; no causal demand or supply quantities are inferred.",
    "Product supplied measures apparent demand. Refinery runs can respond to maintenance and margins; Cushing is a local delivery hub.",
    "Positioning describes four-report changes in managed money net/OI, not a contrarian forecast. Crowding percentiles are descriptive.",
    "Price direction is excluded. Curve and products are market-state dimensions that confirm (or not) the fundamental view without changing its votes; archival EIA rank spreads are excluded and cracks are gross margin proxies.",
    "Options, volatility and macro describe regimes, not direction. Options gamma uses the signed-GEX proxy (calls +, puts −), never observed dealer positioning.",
    "Current normalized histories include revisions. Assessment history starts with preparation; no fabricated historical real-time backtest.",
    "Directional families are equal votes, not probabilities. Related inventory products and physical indicators can share underlying drivers.",
]


class AssessmentCutoffError(ValueError):
    """A live assessment cannot be reconstructed from current input snapshots."""


def utc_today():
    return datetime.now(timezone.utc).date()


def voting(series):
    """Series that fundamentals loads again: kept in memory once the audit has read them."""
    p = policy(series)
    return not p.get("excluded") and bool(p.get("dimension"))


def audit_inputs(catalog, audit_result):
    """(hashes, references) that pin the audited catalog."""
    references = {
        key: audit_result[field]
        for key, field in (
            ("audit", "per_series_ref"),
            ("audit/sources", "source_manifest_ref"),
        )
        if audit_result.get(field)
    }
    # Series metadata and source status are not versioned anywhere else: pin them below.
    audited = sorted(
        (s for s in catalog["series"] if relevant(s)), key=lambda s: s["id"]
    )
    # Both are functions of the pinned energy generation (immutable in fundamentals.duckdb): referenced by generation
    # and SHA-256, rebuilt and verified by assessment/reproduce.py, instead of freezing ~105k rows each per run.
    for part in ("series_meta", "source_status"):
        references["catalog/" + part] = catalog_part_ref(catalog, part, audited)
    return {key: ref["sha256"] for key, ref in references.items()}, references


def positioning(root, catalog, as_of, inputs, input_objects):
    """(results, errors): managed money net relative to open interest in WTI and Brent."""

    def select(source, series):
        matches = (
            s
            for s in catalog["series"]
            if s["source"] == source and s.get("source_series_id") == series
        )
        return sorted(matches, key=lambda s: s["id"])

    results, errors = [], []
    for source, instrument in (("CFTC", "cl_nymex"), ("ICE", "brent_ice")):
        net = select(source, instrument + "/managed_money_net")
        oi = select(source, instrument + "/open_interest")
        meta = (
            net[0]
            if net
            else dict(
                id="missing-" + source,
                title=source + " managed money net/OI",
                source=source,
                frequency="weekly",
                unit="% OI",
            )
        )
        item = dict(
            meta,
            title=instrument + " managed money net / open interest",
            unit="% OI",
            family=source,
            role="vote",
        )
        try:
            a = energy_history(root, net[0])
            b = energy_history(root, oi[0])
            input_objects[net[0]["id"]] = energy_ref(net[0])
            input_objects[oi[0]["id"]] = energy_ref(oi[0])
            item["cached_fallback"] = bool(
                item.get("cached_fallback") or oi[0].get("cached_fallback")
            )
            if oi[0].get("sync_status") != "ok":
                item["sync_status"] = "error"
            points = net_open_interest(a["points"], b["points"])
            result = calculate(item, points, as_of, "positioning")
            result["denominator_sha256"] = oi[0]["sha256"]
            result["denominator_id"] = oi[0]["id"]
            inputs[oi[0]["id"]] = oi[0]["sha256"]
        except (OSError, ValueError, KeyError, IndexError) as exc:
            result = calculate(item, [], as_of, "positioning")
            result["reason"] = str(exc)
            errors.append({"id": item["id"], "error": str(exc)})
        results.append(result)
        inputs[item["id"]] = item.get("sha256")
    return results, errors


def assess_dimensions(root, dimensions, detail, inputs, input_objects):
    """Aggregate the votes of each dimension; all other evidence is frozen as its detail."""
    assessed = {k: aggregate(v) for k, v in dimensions.items()}
    for name, dimension in assessed.items():
        dimension["coverage_scope"] = COVERAGE_SCOPES[name]
        contextual = [r for r in dimension["evidence"] if r.get("role") != "vote"]
        dimension["evidence"] = [
            r for r in dimension["evidence"] if r.get("role") == "vote"
        ]
        detail[name].extend(contextual)
        dimension["additional_evidence_count"] = len(detail[name])
        dimension["additional_evidence_key"] = freeze(
            root, "detail/" + name, detail[name], inputs, input_objects
        )
        dimension["summary"] = dict(
            current_state=dimension["state"],
            bullish_observations=dimension["bullish_observations"],
            bearish_observations=dimension["bearish_observations"],
            recent_change_basis="Consecutive native periods, four-report weekly windows and fixed matched-country cohorts; no changing membership sums",
            percentile_basis="Per-definition seasonal/trailing percentiles; incompatible units/products are never assigned a composite percentile",
        )
        votes = [r for r in dimensions[name] if r["role"] == "vote"]
        dimension["eligible_inputs"] = sum(r["eligible"] for r in votes)
        dimension["expected_inputs"] = len(votes)
    return assessed


def flag_gulf_shut_in(supply, supply_results, supplemental):
    """Weekly production measured before a reported Gulf shut-in conflicts with it."""
    gulf = next(
        (r for r in supplemental if r["source"] == "Official Gulf offshore shut-in"),
        {},
    )
    if gulf.get("freshness") != "fresh" or gulf.get("current", 0) <= 0:
        return
    production = next(
        (r for r in supply_results if r.get("source_series_id") == "WCRFPUS2"), {}
    )
    if not production.get("period") or production["period"] >= gulf["period"]:
        return
    supply["conflicts"].append(
        dict(
            kind="newer supply context",
            input=gulf["input_key"],
            detail="The reported Gulf shut-in postdates the latest EIA weekly production observation; the weekly change does not measure this event.",
        )
    )
    if supply["confidence"] != "insufficient":
        supply["confidence"] = "low"
        supply["state"] = "conflicting evidence"


def dimension_votes(assessed, names):
    """Each named dimension as one vote of a combined assessment."""
    return [
        dict(
            id=k,
            family=k,
            role="vote",
            eligible=assessed[k]["confidence"] != "insufficient",
            direction=assessed[k]["direction"],
            freshness="fresh",
            sync_status="ok" if assessed[k]["confidence"] == "medium" else "degraded",
        )
        for k in names
    ]


def fundamental_overall(assessed):
    overall = aggregate(dimension_votes(assessed, FUNDAMENTAL))
    overall.pop("evidence")
    if any(assessed[k]["state"] == "conflicting evidence" for k in FUNDAMENTAL):
        overall["has_conflicts"] = True
        if overall["confidence"] != "insufficient":
            overall["confidence"] = "low"
        if overall["state"] != "insufficient evidence":
            overall["state"] = "conflicting evidence"
    return overall


def market_confirmation(assessed, overall):
    """Whether curve and products agree with the fundamental direction. They never change it."""
    result = aggregate(dimension_votes(assessed, ("curve", "products")), minimum=1)
    result.update(evidence=[], derived_from=["curve", "products"])
    if result["confidence"] == "insufficient":
        relationship = "insufficient market confirmation"
    elif "neutral" in (overall["direction"], result["direction"]):
        relationship = "mixed or neutral"
    elif result["direction"] == overall["direction"]:
        relationship = "agrees"
    else:
        relationship = "disagrees"
    return dict(**result, relationship=relationship)


def freeze_manifest(root, catalog, inputs, input_objects):
    """Freeze the references of every input; returns the manifest's own reference."""
    # Energy histories of the pinned generation are one set reference (generation, ids, digest of their references),
    # not one copied reference per series; every other input keeps its own reference.
    energy = energy_input_set(root, catalog, input_objects)
    objects = {}
    freeze(
        root,
        "manifest",
        dict(
            input_hashes={k: v for k, v in inputs.items() if k not in energy["ids"]},
            input_objects={
                k: v for k, v in input_objects.items() if k not in energy["ids"]
            },
            energy_inputs=energy["ref"],
        ),
        {},
        objects,
    )
    return objects["manifest"]


def prepare(root=ROOT, as_of=None, yield_point=None, published=None):
    """``yield_point`` (handover.Handover) lets a long run stop at a saved point; None runs to the end.
    ``published`` is called with the published assessment while the run's data is still in memory."""
    today = utc_today()
    as_of = as_of or today
    if as_of != today:
        raise AssessmentCutoffError(
            "Assessment preparation requires today's UTC date. Use a saved assessment "
            "or verified publication vintages for historical research."
        )
    histories = Histories(root)

    started = perf_counter()
    # Audit always precedes calculations.
    catalog, audit_result = audit(
        root, as_of, histories=histories, progress=True, keep=voting
    )
    print(f"ASSESSMENT energy_audit seconds={perf_counter() - started:.2f}", flush=True)
    started = perf_counter()
    audit_result["auxiliary_datasets"] = audit_auxiliary(
        root, as_of, include_trade=False
    )
    inputs, input_objects = audit_inputs(catalog, audit_result)
    series_results = ResultCache(root, "series")
    slice_results = ResultCache(root, "slices")
    fundamental = build_fundamentals(
        root,
        catalog,
        as_of,
        histories,
        inputs,
        input_objects,
        progress=True,
        results=series_results,
        yield_point=yield_point,
    )
    dimensions = fundamental["dimensions"]
    errors = list(fundamental["errors"])

    print(f"ASSESSMENT fundamentals seconds={perf_counter() - started:.2f}", flush=True)
    started = perf_counter()

    def pause(new_results, save):
        if yield_point:
            yield_point.check(series_results.counts["recorded"] + new_results, save)

    trade = prepare_trade(
        root, as_of, inputs, input_objects, results=slice_results, pause=pause
    )
    pause(slice_results.counts["recorded"], store(root).flush)
    if yield_point:
        yield_point.finish()
    audit_result["auxiliary_datasets"].extend(trade["auxiliary"])
    print(
        f"ASSESSMENT petroleum_trade seconds={perf_counter() - started:.2f}", flush=True
    )
    started = perf_counter()
    dimensions["physical"].extend(trade["evidence"])
    errors.extend(trade["errors"])
    audit_result["trade_datasets"] = trade["audit"]
    audit_result["cohorts"] = fundamental["cohorts"]
    results, failures = positioning(root, catalog, as_of, inputs, input_objects)
    dimensions["positioning"].extend(results)
    errors.extend(failures)

    # Market price spreads never vote on fundamentals; the curve and products dimensions own them.
    supplemental, forecast_details = forecast_context(
        root, as_of, inputs, input_objects
    )
    supplemental.extend(infrastructure_context(root, as_of, inputs, input_objects))
    supplemental.extend(additional_context(root, as_of, inputs, input_objects))

    assessed = assess_dimensions(
        root, dimensions, fundamental["detail"], inputs, input_objects
    )
    flag_gulf_shut_in(assessed["supply"], dimensions["supply"], supplemental)
    overall = fundamental_overall(assessed)
    # Curve, products, options, volatility and macro are separate market-state dimensions.
    # They never feed the fundamental overall; curve and products form market confirmation.
    market_state = build_market_state(
        root, catalog, as_of, histories, inputs, input_objects
    )
    assessed.update(market_state["dimensions"])
    errors.extend(market_state["errors"])
    # Deterministic order: identical decisions must freeze to the identical object.
    policy_key = freeze(
        root,
        "policy",
        sorted(fundamental["decisions"], key=lambda r: json.dumps(r, sort_keys=True)),
        inputs,
        input_objects,
    )
    manifest = freeze_manifest(root, catalog, inputs, input_objects)
    tracked_hashes = {
        k: v for k, v in inputs.items() if k.startswith("detail/") or k == "policy"
    }
    result = dict(
        provenance=provenance(root, catalog, inputs),
        input_manifest=manifest,
        input_count=len(inputs),
        methodology_version=VERSION,
        input_policy_key=policy_key,
        forecast_analysis=forecast_details,
        rules=RULES,
        as_of=as_of.isoformat(),
        audit=audit_result,
        dimensions=assessed,
        overall=overall,
        market_confirmation=market_confirmation(assessed, overall),
        supplemental=supplemental,
        input_hashes=tracked_hashes,
        input_objects={},
        errors=errors,
        limitations=LIMITATIONS,
    )
    print(
        f"ASSESSMENT remaining_inputs seconds={perf_counter() - started:.2f}",
        flush=True,
    )
    started = perf_counter()
    stored = publish(root, result)
    print(f"ASSESSMENT publication seconds={perf_counter() - started:.2f}", flush=True)
    if published:
        published(stored)
    return stored


def report(result):
    """Print the published assessment and end the process, which then does not spend minutes freeing its memory."""
    print(
        json.dumps(
            {
                "assessment_id": result["assessment_id"],
                "as_of": result["as_of"],
                "overall": result["overall"],
                "dimensions": {
                    k: {x: v[x] for x in ("direction", "confidence", "state")}
                    for k, v in result["dimensions"].items()
                },
            },
            indent=2,
        )
    )
    end(0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--as-of",
        help="Require this UTC date when preparing the current assessment",
    )
    args = parser.parse_args()
    from backend.analytics.assessment.data import CatalogUnpublished

    try:
        prepare(
            as_of=date.fromisoformat(args.as_of) if args.as_of else None,
            yield_point=Handover(ROOT),
            published=report,
        )
    except AssessmentYielded:
        leave()
    except (CatalogUnpublished, AssessmentCutoffError) as error:
        print(f"BLOCKED: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1)

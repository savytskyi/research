"""Comprehensive existing normalized evidence with explicit definitions and cohorts."""

import collections
import hashlib
import json
from backend.analytics.assessment.calculations import calculate, completed_observations
from backend.analytics.assessment.cohorts import daily_rate, matched_cohort
from backend.analytics.assessment.context import freeze
from backend.analytics.assessment.policy import policy
from backend.markets.energy.analytics import summary
from backend.analytics.assessment.data import energy_ref
from backend.analytics.assessment import results as saved_results


def is_cohort_member(series, series_policy):
    return series_policy["kind"] == "cohort" and bool(series.get("country"))


def result_key(series, series_policy):
    """Key of the saved result, or None for a series that is measured in every run: cohort members (their points are
    summed below) and positioning (its report calendar depends on the time of the run)."""
    if (
        is_cohort_member(series, series_policy)
        or series_policy["rule"] == "positioning"
    ):
        return None
    fields = (
        "source",
        "metric",
        "unit",
        "frequency",
        "commodity",
        "stale_after_days",
    )
    return saved_results.result_key(
        series["id"], series["sha256"], [series.get(k) for k in fields], series_policy
    )


def build(
    root,
    catalog,
    as_of,
    histories,
    inputs,
    objects,
    *,
    progress=False,
    results=None,
    yield_point=None,
):
    """``results`` (results.ResultCache) reuses unchanged histories; without it every history is measured."""
    dimensions = {
        k: [] for k in ("supply", "demand", "inventories", "physical", "positioning")
    }
    detail = {k: [] for k in dimensions}
    decisions = []
    errors = []
    groups = collections.defaultdict(list)
    cohort_manifest = []

    def load(s):
        payload = histories.load(s)
        inputs[s["id"]] = s["sha256"]
        objects[s["id"]] = energy_ref(s)
        return payload

    def row(s, points, p, unit=None, conversion=None):
        meta = dict(s, unit=unit or s["unit"], family=p["family"], role=p["role"])
        value = calculate(meta, points, as_of, p["rule"], p.get("polarity", 1))
        value["definition"] = p.get(
            "reason", "Native definition preserved; no causal interpretation"
        )
        value["original_unit"] = s["unit"]
        value["conversion"] = conversion
        return value

    def reuse(s, p, key):
        """(row, warnings) of an unchanged history, or None."""
        found = results.find(key, as_of)
        value = found and saved_results.aged(found[0]["row"], found[1])
        if value is None:
            return None
        _, unit, conversion = daily_rate([], s["unit"], s["metric"], s["frequency"])
        results.counts["reused"] += 1
        return saved_results.restored(row(s, [], p, unit, conversion), value), found[0][
            "warnings"
        ]

    def keep(key, s, points, value, warnings):
        done = sum(1 for _ in completed_observations(points, s["frequency"], as_of))
        if done == len(points):
            results.save(
                key,
                dict(row=saved_results.measurements(value), warnings=warnings),
                as_of,
                lambda old, days: (
                    (moved := saved_results.aged(old["row"], days))
                    and dict(old, row=moved)
                ),
            )

    policies = {s["id"]: policy(s) for s in catalog["series"]}
    saved, keys = {}, {}
    if results is not None:
        for s in catalog["series"]:
            p = policies[s["id"]]
            if p.get("excluded") or not p.get("dimension"):
                continue
            key = result_key(s, p)
            if key is None:
                continue
            keys[s["id"]] = key
            if (found := reuse(s, p, key)) is not None:
                saved[s["id"]] = found
    if hasattr(
        histories, "prefetch"
    ):  # one batched pass, in this loop's order, over what is not already in memory
        histories.prefetch(
            [
                s
                for s in catalog["series"]
                if not policies[s["id"]].get("excluded")
                and policies[s["id"]].get("dimension")
                and s["id"] not in saved
            ]
        )
    for i, s in enumerate(catalog["series"]):
        if progress and i and i % 10000 == 0:
            print(f"ASSESSMENT fundamentals {i}/{len(policies)} series", flush=True)
        p = policies[s["id"]]
        decisions.append(
            dict(
                id=s["id"],
                source=s["source"],
                country=s.get("country"),
                metric=s["metric"],
                product=s["product"],
                unit=s["unit"],
                scope=s.get("scope"),
                **p,
            )
        )
        if p.get("excluded") or not p.get("dimension"):
            continue
        try:
            if s["id"] in saved:
                r, warnings = saved.pop(s["id"])
                inputs[s["id"]] = s["sha256"]
                objects[s["id"]] = energy_ref(s)
                r["warnings"] = warnings
                (detail if p["kind"] in ("detail", "structural") else dimensions)[
                    p["dimension"]
                ].append(r)
                continue
            payload = load(s)
            points, unit, conversion = daily_rate(
                payload["points"], s["unit"], s["metric"], s["frequency"]
            )
            if is_cohort_member(s, p):
                groups[
                    (
                        s["source"],
                        s["metric"],
                        s["product"],
                        s["frequency"],
                        unit,
                        s.get("scope", ""),
                    )
                ].append(
                    dict(
                        meta=s,
                        points=points,
                        unit=unit,
                        conversion=conversion,
                        policy=p,
                    )
                )
                # Individual observations are still reviewable, but never duplicate
                # their aggregate's directional vote.
                member_policy = dict(p, role="context")
                detail[p["dimension"]].append(
                    row(s, points, member_policy, unit, conversion)
                )
            else:
                r = row(s, points, p, unit, conversion)
                warnings = payload.get("warnings", [])[:20]
                if s["id"] in keys:
                    keep(keys[s["id"]], s, points, r, warnings)
                r["warnings"] = warnings
                (detail if p["kind"] in ("detail", "structural") else dimensions)[
                    p["dimension"]
                ].append(r)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(dict(id=s["id"], error=str(exc)))
            r = row(s, [], p)
            r["reason"] = str(exc)
            (detail if p["kind"] in ("detail", "structural") else dimensions)[
                p["dimension"]
            ].append(r)
        if results is not None and yield_point is not None:
            yield_point.check(results.counts["recorded"], results.flush)
    if results is not None:
        results.flush(final=True)
        if progress:
            print("RESULT CACHE series " + json.dumps(results.report()), flush=True)

    for signature, members in sorted(groups.items()):
        p = members[0]["policy"]
        dimension = p["dimension"]
        # Keep overlapping product totals, ownership scopes and units in distinct
        # cohorts. Each source family still has one vote in aggregate().
        sid = hashlib.sha256(repr(signature).encode()).hexdigest()[:32]
        name = f"{signature[0]} · {signature[2]} {signature[1]} · matched reporting countries"
        meta = dict(
            id=sid,
            title=name,
            source=signature[0],
            source_series_id="matched-cohort/" + sid,
            country=None,
            region="Matched reporting countries",
            commodity="oil",
            product=signature[2],
            metric=signature[1],
            frequency=signature[3],
            unit=signature[4],
            scope="derived:fixed_members:" + signature[5],
            family=p["family"],
            role=p["role"],
            stale_after_days=min(
                m["meta"].get("stale_after_days", 120) for m in members
            ),
            sync_status="ok"
            if all(m["meta"].get("sync_status") == "ok" for m in members)
            else "error",
            metadata={},
        )
        try:
            cohort = matched_cohort(members, as_of)
        except ValueError as exc:
            cohort = dict(
                points=[],
                member_ids=[],
                expected_members=len(members),
                matched_members=0,
                coverage=0,
                period=None,
                excluded=[],
                coverage_sufficient=False,
                definition=str(exc),
            )
            errors.append(dict(id=sid, error=str(exc)))
        value = calculate(
            meta, cohort["points"], as_of, p["rule"], p.get("polarity", 1)
        )
        value.update(
            cohort_coverage=cohort["coverage"],
            matched_members=cohort["matched_members"],
            expected_members=cohort["expected_members"],
            countries=cohort.get("countries", []),
            definition=cohort["definition"],
            original_unit=members[0]["meta"]["unit"],
            conversion=members[0]["conversion"],
        )
        if not cohort.get("coverage_sufficient"):
            value.update(
                eligible=False,
                direction="neutral",
                reason="Matched reporter coverage below 75%: excluded",
            )
        elif cohort["coverage"] < 1 and value["eligible"]:
            value["partial_cohort"] = True  # Reporter completeness lowers confidence.
        # A graphable immutable derived history carries exact membership and
        # references to every source object, including missing reporters.
        graph_meta = dict(
            meta,
            summary=summary(cohort["points"], signature[3]),
            first_date=cohort["points"][0]["date"] if cohort["points"] else None,
            last_period=cohort["period"],
            observations=len(cohort["points"]),
            definition=cohort["definition"],
        )
        payload = dict(
            meta=graph_meta,
            points=cohort["points"],
            warnings=[],
            cohort={k: v for k, v in cohort.items() if k != "points"},
            source_inputs=[
                dict(
                    id=m["meta"]["id"],
                    country=m["meta"]["country"],
                    sha256=m["meta"]["sha256"],
                )
                for m in members
            ],
        )
        freeze(root, sid, payload, inputs, objects)
        value["input_sha256"] = inputs[sid]
        value["input_key"] = sid
        dimensions[dimension].append(value)
        cohort_manifest.append(
            dict(
                id=sid,
                source=signature[0],
                dimension=dimension,
                product=signature[2],
                unit=signature[4],
                expected_members=cohort["expected_members"],
                matched_members=cohort["matched_members"],
                coverage=cohort["coverage"],
                period=cohort["period"],
                definition=cohort["definition"],
            )
        )
    return dict(
        dimensions=dimensions,
        detail=detail,
        decisions=decisions,
        errors=errors,
        cohorts=cohort_manifest,
    )

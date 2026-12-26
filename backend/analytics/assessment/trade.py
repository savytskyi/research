"""Existing normalized customs slices: totals and partners never double-counted."""

import os
from collections import defaultdict
from backend.analytics.assessment import results as saved_results
from backend.analytics.assessment.data import verified
from backend.analytics.assessment.auxiliary import summarize_rows
from backend.analytics.assessment.calculations import calculate, finite, period_end
from backend.analytics.assessment.cohorts import daily_rate
from backend.analytics.assessment.context import frozen_ref, store
from backend.analytics.assessment.audit import history_metrics


def total_points(rows):
    by_period = defaultdict(list)
    for r in rows:
        by_period[r["period"]].append(r)
    result = []
    for period, records in sorted(by_period.items()):
        totals = [r for r in records if r.get("partner_kind") == "total"]
        # Use the source total only. Country/region/partner totals are never added
        # to it or substituted when its coverage/definition is uncertain.
        value = (
            totals[0]["value"]
            if len(totals) == 1 and finite(totals[0].get("value"))
            else None
        )
        result.append(dict(date=period + "-01", value=value))
    return result


def evaluate(entry, rows, key, hashes, as_of):
    """Evidence and audit rows for one verified slice. Reads only trade_cache.ROW_FIELDS of each row."""
    points = total_points(rows)
    quantity = entry["unit"] in ("tonnes", "m3", "kt", "kb")
    meta = dict(
        id="trade-" + entry["id"],
        title=f"{entry['source']} · {entry['reporter']} {entry['product']} {entry['flow']} · {entry['unit']}",
        source=entry["source"],
        source_series_id=entry["id"],
        country=entry["reporter"],
        product=entry["product"],
        metric=entry["flow"],
        scope=entry.get("district", "national"),
        frequency="monthly",
        unit=entry["unit"],
        family="Customs trade",
        role="context",
        stale_after_days=180,
        sync_status="ok",
        sha256=hashes[key],
        chart="/energy/trade",
    )
    rate, unit, conversion = (
        daily_rate(points, meta["unit"], meta["metric"], "monthly")
        if quantity
        else (points, meta["unit"], None)
    )
    row = calculate(dict(meta, unit=unit), rate, as_of, "context")
    row.update(
        input_key=key,
        conversion=conversion,
        original_unit=meta["unit"],
        definition="Published national/customs district total; no partner sums. Currency values are nominal trade context, never petroleum quantities.",
    )
    countries = [
        r
        for r in rows
        if r.get("partner_kind") == "country"
        and r["period"] + "-01" == row.get("period")
    ]
    row["partners"] = [
        dict(
            partner=r["partner"],
            partner_name=r.get("partner_name"),
            value=r.get("value"),
            share_pct=r.get("share_pct"),
            share_change_pp=r.get("share_change_pp"),
            basis=r.get("partner_basis"),
            reexports=r.get("reexports"),
        )
        for r in sorted(
            countries,
            key=lambda r: abs(r["value"]) if finite(r.get("value")) else -1,
            reverse=True,
        )
    ]
    row["concentration"] = dict(
        hhi_lower_bound=next(
            (
                r.get("hhi_lower_bound")
                for r in rows
                if r["period"] + "-01" == row.get("period")
                and r.get("partner_kind") == "total"
            ),
            None,
        ),
        identified_coverage_pct=next(
            (
                r.get("identified_coverage_pct")
                for r in rows
                if r["period"] + "-01" == row.get("period")
                and r.get("partner_kind") == "total"
            ),
            None,
        ),
    )
    audit = dict(
        source=entry["source"],
        id=entry["id"],
        reporter=entry["reporter"],
        product=entry["product"],
        flow=entry["flow"],
        unit=entry["unit"],
        verified=True,
        freshness=row["freshness"],
        **history_metrics(points, "monthly", as_of),
    )
    return row, audit


def result_key(entry):
    """Key of the saved result of one slice revision. ``reporting_age_days`` changes daily and is not used."""
    fields = {k: v for k, v in entry.items() if k != "reporting_age_days"}
    return saved_results.result_key(entry["id"], entry["sha256"], fields)


def aged(saved, days):
    """A saved slice result ``days`` later, or None when it has to be calculated again."""
    row = saved_results.aged(saved["row"], days)
    return row and dict(saved, row=row)


def reuse(results, entry, key, hashes, as_of):
    """(evidence row, audit row, record summary) of an unchanged slice revision, or None."""
    found = results.find(result_key(entry), as_of)
    saved = found and aged(*found)
    if not saved or saved["row"]["input_sha256"] != hashes[key]:
        return None
    results.counts["reused"] += 1
    summary = dict(
        saved["summary"],
        future_release=bool(
            entry.get("released") and entry["released"] > as_of.isoformat()
        ),
    )
    row = saved_results.restored({}, saved["row"])
    return row, dict(saved["audit"], freshness=row["freshness"]), summary


def keep(results, entry, rows, row, audit, summary, as_of):
    """Save the result of a slice whose reported months are all complete."""
    if any(
        period_end(r["period"] + "-01", "monthly") > as_of
        for r in rows
        if r.get("period")
    ):
        return
    kept = dict(row)
    if kept.get("calculation") == saved_results.calculation_note():
        kept["calculation"] = None
    results.save(
        result_key(entry), dict(row=kept, audit=audit, summary=summary), as_of, aged
    )


def use_cache():
    return os.environ.get("ASSESSMENT_TRADE_CACHE", "1") != "0"


def prepare_trade(
    root, as_of, hashes, objects, *, cache=None, results=None, pause=None
):
    """``cache``: None uses the incremental cache unless ASSESSMENT_TRADE_CACHE=0; False always takes
    the full path (read, verify, parse, freeze every slice). ``results`` (results.ResultCache) also reuses the
    calculated rows of slices the cache confirms unchanged. ``pause(new results, save)`` may stop the run."""
    import json, time
    from backend.analytics.assessment.trade_cache import (
        TradeCache,
        canonical,
        reduce_rows,
    )

    path = root / "data/derived/petroleum_trade"
    try:
        index = json.loads((path / "index.json").read_text())
    except (OSError, ValueError) as exc:
        return dict(
            evidence=[],
            audit=[
                dict(source="Detailed customs trade", status="missing", error=str(exc))
            ],
            errors=[],
            auxiliary=[dict(source="petroleum_trade", verified=False, error=str(exc))],
        )
    if cache is None:
        cache = use_cache()
    frozen = store(root)
    if cache is True:
        cache = TradeCache(root, path, store=frozen)
    if not cache:
        results = None  # nothing would confirm that a slice is unchanged
    started = time.monotonic()
    evidence = []
    audit = []
    errors = []
    auxiliary = []

    def save():
        frozen.flush()
        cache.flush()
        results.flush()

    for i, entry in enumerate(index["slices"]):
        if i and i % 500 == 0:
            print(
                f"ASSESSMENT petroleum_trade {i}/{len(index['slices'])} slices",
                flush=True,
            )
        key = "trade/" + entry["id"]
        record = dict(
            source="petroleum_trade",
            id=entry.get("id"),
            released=entry.get("released"),
            verified=False,
        )
        auxiliary.append(record)
        try:
            saved = None
            if results is not None and (identity := cache.unchanged(entry)):
                frozen_ref(key, identity, hashes, objects)
                saved = reuse(results, entry, key, hashes, as_of)
            hit = cache.lookup(entry) if cache and not saved else None
            if saved:
                row, audit_row, summary = saved
                record.update(summary)
            elif hit:
                record.update(summarize_rows(hit.rows, entry, as_of))
                frozen_ref(key, hit.frozen, hashes, objects)
                row, audit_row = evaluate(entry, hit.rows, key, hashes, as_of)
                fresh = hit.rows
            else:
                hashes.pop(key, None)
                objects.pop(key, None)
                before = cache.stat(entry) if cache else None
                try:
                    payload = verified(path, entry)
                except ValueError:
                    if cache:
                        cache.mismatch(entry)
                    raise
                after = cache.stat(entry) if cache else None
                record.update(summarize_rows(payload["rows"], entry, as_of))
                # Freeze before any upstream generation/retention policy can remove it.
                # Upstream already publishes immutable, content-addressed slices.
                # Preserve the canonical input identity without chunking each row
                # and decoding the entire snapshot again during the write.
                frozen_ref(
                    key, frozen.put_value(payload, compact=False), hashes, objects
                )
                row, audit_row = evaluate(entry, payload["rows"], key, hashes, as_of)
                if cache:
                    cache.verified(entry, before, after)
                    reduced = reduce_rows(payload["rows"])
                    # Cache only a reduction proven to reproduce this slice's exact results.
                    if canonical(
                        evaluate(entry, reduced, key, hashes, as_of)
                    ) == canonical((row, audit_row)):
                        cache.record(entry, hashes[key], payload["rows"], before, after)
                fresh = payload["rows"]
            if results is not None and not saved:
                summary = summarize_rows(fresh, entry, as_of)
                keep(results, entry, fresh, row, audit_row, summary, as_of)
            evidence.append(row)
            audit.append(audit_row)
            if pause:
                pause(
                    (cache.counts["recorded"] if cache else 0)
                    + (results.counts["recorded"] if results is not None else 0),
                    save,
                )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if not record["verified"]:
                record["error"] = str(exc)
            errors.append(dict(id=key, error=str(exc)))
            audit.append(
                dict(
                    source=entry["source"],
                    id=entry["id"],
                    verified=False,
                    status="unavailable",
                    error=str(exc),
                )
            )
    if results is not None:
        results.flush(final=True)
        print("RESULT CACHE slices " + json.dumps(results.report()), flush=True)
    if cache:
        cache.flush(final=True)
        report = dict(
            cache.report(),
            slices=len(index["slices"]),
            seconds=round(time.monotonic() - started, 1),
        )
        print("TRADE CACHE " + json.dumps(report, sort_keys=True), flush=True)
    return dict(evidence=evidence, audit=audit, errors=errors, auxiliary=auxiliary)

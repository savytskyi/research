"""Print what a finished tier run collected, skipped and failed."""

import json
from pathlib import Path

from backend.collectors.monitoring.provider_state import SKIP_CODES
from backend.common.quota import format_cursor
from backend.common.redaction import redact_sensitive_text as redact
from backend.markets.energy import sync_report
from backend.orchestration.run_status import previous_status
from backend.orchestration.step_execution import human
from backend.orchestration.tiers import CAVEATS, ENERGY, job_name


def fast_source_status(root, source, collection_code, validation_code=0):
    """Exit zero includes intentional skips; validation failures take precedence."""
    if validation_code:
        return "FAILED"
    if collection_code in SKIP_CODES:
        return SKIP_CODES[collection_code].upper()
    if collection_code:
        return "FAILED"
    try:
        health = json.loads((root / "state" / f"{source}_health.json").read_text())
        status = {
            "ok": "OK",
            "skipped": "SKIPPED",
            "partial": "PARTIAL",
            "failed": "FAILED",
            "permission_required": "PERMISSION_REQUIRED",
            "disabled": "DISABLED",
            "unavailable": "UNAVAILABLE",
        }.get(health.get("poll_status"), "UNKNOWN")
        # A successful poll can still return old observations; surface that in the summary.
        return (
            "STALE"
            if status == "OK" and health.get("freshness_status") == "stale"
            else status
        )
    except (OSError, ValueError, AttributeError):
        return "UNKNOWN"


def quota_outcomes(root, started_at):
    """(source, last_run, cursor) for quota-tracked sources that ran since ``started_at``."""
    try:
        sources = json.loads(
            (root / "state" / "sync_state.json").read_text(encoding="utf-8")
        ).get("sources", {})
    except (OSError, ValueError, AttributeError):
        return []
    return [
        (name, entry["last_run"], entry.get("cursor"))
        for name, entry in sorted(sources.items())
        if isinstance(entry.get("last_run"), dict)
        and (entry["last_run"].get("started_at") or "") >= (started_at or "")
    ]


def rows_text(rows):
    if not rows:
        return ""
    parts = []
    if "datasets" in rows:
        parts.append(
            f"{rows['datasets']} dataset logs, +{rows['new_rows']} new, {rows['revised_rows']} revised rows"
        )
        if rows.get("errors"):
            parts.append(f"{rows['errors']} dataset errors")
    if "catalog_observations" in rows:
        parts.append(f"+{rows['catalog_observations']} catalog observations")
    return "   " + "; ".join(parts)


def print_normalization(run, root, before):
    print(
        "\nNORMALIZATION SUMMARY (this run; counts do not establish upstream fetch success)"
    )
    try:
        normalized = sync_report.report(root, before) if before is not None else []
    except (
        Exception
    ) as exc:  # catalog unreadable (any engine error): report, never fail the run
        normalized = []
        run.reporting_warnings.append("Observation counts unavailable: " + redact(exc))
        print(run.reporting_warnings[-1])
    inserted = 0
    for row in normalized:
        inserted += (row["inserted"] or 0) + (row["revised"] or 0)
        status = (
            "FAILED"
            if row["failures"]
            else "WARNING"
            if row["detail"]
            else "NORMALIZED"
        )
        print(
            f"{row['source']:<20} {status:<8} +{row['inserted']} observations; {row['revised']} revised {row['detail'] or ''}"
        )
    energy = run.records.get(ENERGY)
    if energy and before is not None:
        energy.rows = dict(energy.rows or {}, catalog_observations=inserted)
    covered = {row["source"] for row in normalized}
    legacy = {
        "jodi": "JODI",
        "eia": "EIA",
        "mysteel": "Mysteel",
        "gacc": "GACC",
        "cftc": "CFTC",
        "rigs": "BakerHughes",
    }
    for prefix, source in legacy.items():
        codes = [
            r.exit
            for key, r in run.records.items()
            if key.startswith(prefix + "/") and r.exit is not None
        ]
        if source not in covered and codes:
            print(
                f"{source:<20} {'FAILED' if any(codes) else 'OK':<8} observation delta unavailable; see collector summary"
            )
    for key, record in run.records.items():
        if key.startswith("fast/collect_") and record.exit is not None:
            source = Path(key).stem.removeprefix("collect_")
            validation = run.records.get(f"fast/validate_{source}.py")
            validation_code = validation.exit if validation else None
            status = fast_source_status(root, source, record.exit, validation_code)
            validation_result = (
                f"exit {validation_code}" if validation_code is not None else "not run"
            )
            print(
                f"{source:<20} {status:<8} event/history records reported by collector; collection exit {record.exit}; validation {validation_result}"
            )
    for source, outcome in run.providers.items():
        if outcome["state"] != "success":
            print(f"{source:<20} {outcome['state'].upper()}: {outcome['reason']}")


def print_summary(run, root, total_seconds):
    groups = {"ok": [], "skipped": [], "failed": []}
    for record in run.records.values():
        groups[
            "failed" if record.status in ("failed", "timeout") else record.status
        ].append(record)
    print("\n" + "=" * 90)
    print(
        f"SYNC SUMMARY  tier={run.tier.name}  started {run.started_at}  total {human(total_seconds)}"
    )
    print("=" * 90)
    width = max((len(r.step) for r in run.records.values()), default=20)
    print(f"\nSUCCESSFUL ({len(groups['ok'])})")
    for r in groups["ok"]:
        print(f"  {r.step:<{width}}  {human(r.duration_seconds):>9}{rows_text(r.rows)}")
    print(f"\nSKIPPED ({len(groups['skipped'])})")
    for r in groups["skipped"]:
        print(f"  {r.step:<{width}}  {r.reason}")
    print(f"\nFAILED ({len(groups['failed'])})")
    for r in groups["failed"]:
        caveat = CAVEATS.get(job_name(r.step))
        print(
            f"  {r.step:<{width}}  {human(r.duration_seconds):>9}  {r.status.upper()} {r.reason}"
            + (f"\n  {'':<{width}}  known issue: {caveat}" if caveat else "")
        )
    quota_runs = quota_outcomes(root, run.started_at)
    if quota_runs:
        # A quota stop exits 0: the source saved its cursor and resumes next run.
        print(f"\nQUOTA / CHECKPOINTS ({len(quota_runs)}; state/sync_state.json)")
        for source, last, cursor in quota_runs:
            used = (
                ", ".join(f"{v:g} {k}" for k, v in (last.get("consumed") or {}).items())
                or "0 requests"
            )
            left = ", ".join(
                f"~{v:g} {k}" for k, v in (last.get("remaining") or {}).items()
            )
            resume = (
                f"; resume from {format_cursor(cursor)}"
                if last.get("status") in ("PARTIAL_QUOTA", "PARTIAL_BUDGET")
                else ""
            )
            print(
                f"  {source:<{width}}  {last.get('status')}: {used}"
                + (f"; left {left}" if left else "")
                + resume
            )
    carried = run.carried_failures(previous_status())
    if carried:
        print(
            f"\nSTILL FAILING FROM EARLIER RUNS, not attempted by this tier ({len(carried)})"
        )
        for key, code in carried:
            print(f"  {key}: exit {code}")
    print(
        f"\nTotal duration: {human(total_seconds)}  ({len(groups['ok'])} ok, "
        f"{len(groups['skipped'])} skipped, {len(groups['failed'])} failed)"
    )
    print("=" * 90)
    return groups

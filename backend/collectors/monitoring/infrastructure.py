"""Deterministic, availability-safe infrastructure research. No network access."""

import json
import math
import re
from datetime import datetime, timedelta, timezone
from statistics import mean, median

import pandas as pd
from backend.collectors.monitoring.official_store import digest, read_snapshot
from backend.common.file_lock import locked
from backend.collectors.monitoring.portwatch import read_generation as read_ports
from backend.collectors.monitoring.gfw import read_generation as read_vessels, daily
from backend.storage.path_io import data_digest, data_exists, read_dataset_csv
from backend.storage.path_io import atomic_write_csv
from backend.common.common import atomic_write_json

STATUSES = (
    "unknown",
    "likely_offline",
    "testing_or_restarting",
    "likely_operating_reduced",
    "likely_operating",
    "conflicting_evidence",
)


RULE_VERSION = "physical-disruption-v4"


def validate_config(config):
    if config.get("version") != RULE_VERSION:
        raise ValueError(
            "Unsupported infrastructure rule version; use the matching engine version"
        )
    for key in (
        "window_days",
        "baseline_days",
        "minimum_baseline_days",
        "minimum_current_days",
        "freshness_days",
        "official_freshness_days",
    ):
        if type(config.get(key)) is not int or config[key] < 1:
            raise ValueError("Invalid positive integer rule parameter: " + key)
    if (
        config["minimum_current_days"] > config["window_days"]
        or config["minimum_baseline_days"] > config["baseline_days"]
    ):
        raise ValueError("Coverage requirements exceed their windows")
    ratio = config.get("normal_ratio")
    if (
        type(ratio) not in (int, float)
        or not math.isfinite(ratio)
        or not 0 < ratio <= 1
    ):
        raise ValueError("normal_ratio must be in (0, 1]")
    if (
        type(config.get("arrival_settle_days")) is not int
        or config["arrival_settle_days"] < 0
    ):
        raise ValueError("arrival_settle_days must be a nonnegative integer")
    assets = config.get("assets", [])
    if not assets or len({a["id"] for a in assets}) != len(assets):
        raise ValueError("Asset IDs must be nonempty and unique")
    for asset in assets:
        for key in ("id", "name", "port_id", "zone_id", "official_subject_pattern"):
            if not isinstance(asset.get(key), str) or not asset[key]:
                raise ValueError("Missing asset configuration: " + key)
        re.compile(asset["official_subject_pattern"], re.I)
        if not re.fullmatch("[0-9a-f]{64}", asset.get("gfw_zone_sha256", "")):
            raise ValueError("Pin the exact GFW zone SHA256 in the rule configuration")
        if not isinstance(asset.get("roi_ids"), list) or not all(
            isinstance(r, str) and r for r in asset["roi_ids"]
        ):
            raise ValueError("roi_ids must be an explicit list of ROI identifiers")


def stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timezone required: " + value)
    return result.astimezone(timezone.utc)


def available(row):
    values = [
        row[k] for k in ("available_at", "retrieved_at", "downloaded_at") if row.get(k)
    ]
    return max(map(stamp, values)) if values else None


def vintage(rows, cutoff):
    """Filter availability BEFORE selecting revisions, including null revisions."""
    latest = {}
    for r in rows:
        at = available(r)
        if at is None or at > cutoff:
            continue
        key = r["record_id"]
        if key not in latest or available(latest[key]) <= at:
            latest[key] = r
    return list(latest.values())


def refs(rows):
    return sorted(
        {
            ref
            for r in rows
            for ref in (
                json.loads(r["evidence_revision_ids_json"])
                if r.get("evidence_revision_ids_json")
                else [r["revision_id"]]
            )
        }
    )


def signal(rows, cutoff, config, anchor=None):
    """Same-unit daily series, seven-day mean vs preceding 56-day median."""
    valid = []
    for r in rows:
        end = stamp(
            r.get("observation_end_at")
            or (
                datetime.fromisoformat(r["observation_date"]) + timedelta(days=1)
            ).isoformat()
            + "Z"
        )
        if end > cutoff or available(r) is None or available(r) > cutoff:
            continue
        if r.get("value", "") == "":
            continue
        v = float(r["value"])
        if not math.isfinite(v) or v < 0:
            raise ValueError("Invalid physical value")
        valid.append(r)
    if not valid:
        return dict(
            state="missing", evidence=[], reason="No eligible numeric observations"
        )
    last = max(r["observation_date"] for r in valid)
    anchor = anchor or datetime.fromisoformat(last).date()
    age = (cutoff.date() - anchor).days
    if age > config["freshness_days"]:
        return dict(
            state="stale",
            evidence=[],
            latest_date=last,
            reason="Observation exceeds freshness_days",
        )
    w = config["window_days"]

    def window(lo, hi):
        return [
            r
            for r in valid
            if lo <= datetime.fromisoformat(r["observation_date"]).date() <= hi
        ]

    current = [
        r
        for r in window(anchor - timedelta(days=w - 1), anchor)
        if (cutoff.date() - datetime.fromisoformat(r["observation_date"]).date()).days
        <= config["freshness_days"]
    ]
    baseline = window(
        anchor - timedelta(days=w + config["baseline_days"] - 1),
        anchor - timedelta(days=w),
    )
    prior = window(anchor - timedelta(days=2 * w - 1), anchor - timedelta(days=w))
    for group in (current, baseline):
        if len({r["observation_date"] for r in group}) != len(group):
            raise ValueError("Duplicate day or mixed metric/geography")
    result = dict(
        state="insufficient_history",
        evidence=refs(current + baseline),
        latest_date=last,
        current_days=len(current),
        baseline_days=len(baseline),
        window_start=(anchor - timedelta(days=w - 1)).isoformat(),
        window_end=anchor.isoformat(),
        current_dates=sorted(r["observation_date"] for r in current),
        minimum_comparable_days=config["minimum_current_days"],
        current_evidence=refs(current),
        baseline_evidence=refs(baseline),
        prior_evidence=refs(prior),
        reason="Insufficient fresh current days or baseline history",
    )
    if (
        len(current) < config["minimum_current_days"]
        or len(baseline) < config["minimum_baseline_days"]
    ):
        return result
    if len({r["unit"] for r in current + baseline}) != 1:
        raise ValueError("Mixed units")
    base = median(float(r["value"]) for r in baseline)
    if base <= 0:
        result["reason"] = "Nonpositive baseline; ratio undefined"
        return result
    value = mean(float(r["value"]) for r in current)
    ratio = value / base
    result.pop("reason", None)
    result.update(
        state="inactive"
        if value == 0
        else ("normal" if ratio >= config["normal_ratio"] else "reduced"),
        baseline_median=base,
        current_mean=value,
        ratio=ratio,
        unit=current[0]["unit"],
        renewed=value > 0
        and len(prior) >= config["minimum_current_days"]
        and all(float(r["value"]) == 0 for r in prior),
    )
    return result


# Predicates are shared; subject patterns belong to the asset configuration.
# Past-tense assertions cannot establish current status without an effective date.
PREDICATES = {
    "shutdown": r"\s+(?:is|has been)\s+(?:shut down|shutdown|halted|suspended)",
    "operational": r"\s+is\s+(?:operational|operating normally)",
    "partial/reduced": r"\s+is\s+operating at reduced capacity",
}


def publication_interval(row):
    if row.get("published_at"):
        at = stamp(row["published_at"])
        return at, at
    if row.get("publication_date"):
        start = stamp(row["publication_date"] + "T00:00:00Z")
        return start, start + timedelta(days=1) - timedelta(microseconds=1)
    return None


def official_status(rows, cutoff, config, asset=None):
    asset = asset or config["assets"][0]
    eligible, excluded = [], []
    for r in rows:
        at, interval = available(r), publication_interval(r)
        if at is None:
            excluded.append(
                dict(revision_id=r["revision_id"], reason="missing_availability")
            )
        elif at <= cutoff and (interval is None or interval[0] <= cutoff):
            eligible.append(r)
    recognized, unrecognized = [], []
    for r in eligible:
        states = {
            status
            for status, predicate in PREDICATES.items()
            if re.fullmatch(
                "(?:" + asset["official_subject_pattern"] + ")" + predicate + r"[.!]?",
                r["claim_text"].strip(),
                re.I,
            )
        }
        if states and publication_interval(r):
            recognized.append((r, states))
        else:
            unrecognized.append(r)
    result = dict(
        status="unknown",
        date="",
        fresh=False,
        evidence=[],
        rule="official_unrecognized" if eligible else "official_missing",
        unrecognized_evidence=refs(unrecognized),
        excluded_evidence=excluded,
        latest_mention_date=max(
            (
                r.get("publication_date") or r.get("published_at", "")[:10]
                for r in eligible
            ),
            default="",
        ),
    )
    if not recognized:
        return result
    # Date-only publication overlaps every instant that day. Do not invent order.
    latest_lower = max(publication_interval(r)[0] for r, _ in recognized)
    latest = [
        (r, states)
        for r, states in recognized
        if publication_interval(r)[1] >= latest_lower
    ]
    states = set().union(*(states for _, states in latest))
    day = latest_lower.date().isoformat()
    result.update(
        status=next(iter(states)) if len(states) == 1 else "unknown",
        date=day,
        evidence=refs([r for r, _ in latest]),
        fresh=(cutoff.date() - latest_lower.date()).days
        <= config["official_freshness_days"],
        rule="official_exact_sentence",
        contradictory=len(states) > 1,
    )
    return result


def comparable(port, tanker):
    return (
        port.get("window_start") == tanker.get("window_start")
        and port.get("window_end") == tanker.get("window_end")
        and len(
            set(port.get("current_dates", [])) & set(tanker.get("current_dates", []))
        )
        >= max(
            port.get("minimum_comparable_days", 1),
            tanker.get("minimum_comparable_days", 1),
        )
    )


def decide(official, port, tanker):
    active = {"normal", "reduced"}
    p, t = port["state"], tanker["state"]
    o = official["status"] if official["fresh"] else "unknown"
    if official.get("contradictory") and official["fresh"]:
        return "conflicting_evidence", "official_claims_disagree"
    if (
        p in active | {"inactive"}
        and t in active | {"inactive"}
        and not comparable(port, tanker)
    ):
        return "unknown", "physical_windows_not_comparable"
    if (
        (p == "inactive" and t in active)
        or (t == "inactive" and p in active)
        or {p, t} == {"normal", "reduced"}
    ):
        return "conflicting_evidence", "physical_sources_disagree"
    if o == "shutdown" and (p in active or t in active):
        return "conflicting_evidence", "shutdown_vs_activity"
    if o == "operational" and (p == "inactive" or t == "inactive"):
        return "conflicting_evidence", "operational_vs_inactivity"
    if (
        o == "operational"
        and "reduced" in (p, t)
        or o == "partial/reduced"
        and "normal" in (p, t)
    ):
        return "conflicting_evidence", "official_vs_activity_level"
    if p in active and t in active and (port.get("renewed") or tanker.get("renewed")):
        return "testing_or_restarting", "activity_after_observed_zero_window"
    if p == t == "inactive" or o == "shutdown" and "inactive" in (p, t):
        return "likely_offline", "corroborated_inactivity"
    if p == t == "normal":
        return "likely_operating", "two_normal_proxies"
    if p == t == "reduced":
        return "likely_operating_reduced", "two_reduced_proxies"
    return "unknown", "insufficient_corroboration"


def decision_evidence(rule, official, port, tanker):
    """Only references actually consumed by the winning rule get a decision role."""
    physical = {"port": port, "tanker": tanker}
    sources = []
    if rule == "official_claims_disagree":
        sources = ["official"]
    elif rule in (
        "physical_sources_disagree",
        "two_normal_proxies",
        "two_reduced_proxies",
        "activity_after_observed_zero_window",
    ):
        sources = ["port", "tanker"]
    elif rule == "corroborated_inactivity":
        sources = [k for k, s in physical.items() if s["state"] == "inactive"]
        if len(sources) == 1:
            sources.append("official")
    elif rule in (
        "shutdown_vs_activity",
        "operational_vs_inactivity",
        "official_vs_activity_level",
    ):
        opposing = (
            {"normal", "reduced"}
            if rule == "shutdown_vs_activity"
            else {"inactive"}
            if rule == "operational_vs_inactivity"
            else {"reduced"}
            if official["status"] == "operational"
            else {"normal"}
        )
        sources = ["official"] + [
            k for k, s in physical.items() if s["state"] in opposing
        ]
    signals = dict(physical, official=official)
    return sorted(
        {ref for source in sources for ref in signals[source]["evidence"]}
    ), sources


def observed_arrival_days(tankers, coverage, asset, config, cutoff):
    """GFW emits arrival rows only for days with arrivals, so a halt looks like missing
    data. Days inside a port-visit query completed by the cutoff, and at least
    arrival_settle_days before that query's end (visits still open at query time have
    no confidence-4 exit yet), are observed: absent arrivals there are zeros. Days no
    query covered stay unknown. Without any coverage record, positive days only."""
    windows = [
        c
        for c in coverage
        if c["product"] == "port_visits"
        and c["zone_id"] == asset["zone_id"]
        and c["zone_sha256"] == asset["gfw_zone_sha256"]
        and stamp(c["queried_at"]) <= cutoff
    ]
    if not windows:
        return (
            tankers,
            "Positive arrival days only; no query coverage record; absent days unknown; no inferred zeros",
        )
    observed = {}
    for c in windows:
        at = stamp(c["queried_at"])
        day = datetime.fromisoformat(c["start"]).date()
        last = datetime.fromisoformat(c["end"]).date() - timedelta(
            days=config["arrival_settle_days"]
        )
        while day < last and day < cutoff.date():
            key = day.isoformat()
            observed[key] = min(observed.get(key, at), at)
            day += timedelta(days=1)
    kept = [r for r in tankers if r["observation_date"] in observed]
    present = {r["observation_date"] for r in kept}
    zeros = [
        dict(
            record_id="zero:" + day,
            revision_id="",
            observation_date=day,
            metric="tanker_arrivals",
            value=0,
            unit="events",
            available_at=at.isoformat(),
            evidence_revision_ids_json="[]",
            observation_end_at=(
                datetime.fromisoformat(day) + timedelta(days=1)
            ).isoformat()
            + "+00:00",
        )
        for day, at in sorted(observed.items())
        if day not in present
    ]
    return (
        sorted(kept + zeros, key=lambda r: r["observation_date"]),
        "Settled days inside completed GFW port-visit queries: no confidence-4 tanker arrival is an observed zero; "
        "days outside any query, or within arrival_settle_days of its end, are unknown",
    )


def load_inputs(root):
    from backend.collectors.monitoring.notice_rules import SOURCES

    official = [read_snapshot(root, s) for s in ("aramco", "saudi_energy", *SOURCES)]
    _, ports = read_ports(root)
    gfw, vessels = read_vessels(
        root
    )  # Preserve all historical geometries; config pins the one used.
    from backend.collectors.monitoring.gfw import coverage_log

    path = root / "data/clean/copernicus/current.json"
    satellites = []
    if path.exists():
        m = json.loads(path.read_text())
        entry = m["files"]["satellite_observations"]
        p = (root / entry["path"]).resolve()
        if (
            not p.is_relative_to((root / "data/clean/copernicus/versions").resolve())
            or data_digest(p) != entry["sha256"]
        ):
            raise ValueError("Invalid Copernicus generation")
        satellites = read_dataset_csv(p, dtype=str, keep_default_na=False).to_dict(
            "records"
        )
    return dict(
        official=official,
        ports=ports,
        vessels=vessels,
        satellites=satellites,
        vessel_coverage=coverage_log(gfw),
    )


def evaluate(inputs, asset, config, cutoff):
    validate_config(config)
    claims = []
    for snapshot in inputs["official"]:
        articles = {r["revision_id"] for r in vintage(snapshot["articles"], cutoff)}
        claims.extend(
            r
            for r in snapshot["claims"]
            if r["publication_revision_id"] in articles and r["asset_id"] == asset["id"]
        )
    official = official_status(claims, cutoff, config, asset)
    official["source_capabilities"] = {
        "aramco": "Existing collector; eligible local claims only",
        "saudi_energy": "Existing verification gate; Ministry parser is not implemented",
    }
    ports = [
        r
        for r in vintage(inputs["ports"], cutoff)
        if r["port_id"] == asset["port_id"]
        and r["metric"] == "portcalls"
        and r["vessel_category"] == "tanker"
        and r["unit"] == "calls"
    ]
    vessels = [
        r
        for r in vintage(inputs["vessels"], cutoff)
        if r["zone_id"] == asset["zone_id"]
        and r["zone_sha256"] == asset["gfw_zone_sha256"]
        and r["observation_date"] < cutoff.date().isoformat()
        and (
            not r.get("observation_end_at") or stamp(r["observation_end_at"]) <= cutoff
        )
    ]
    tankers = [
        r
        for r in daily(vessels, cutoff.isoformat())
        if r["metric"] == "tanker_arrivals"
    ]
    # Reconstructed features become usable when their underlying revisions were captured.
    by_id = {r["revision_id"]: r for r in vessels}
    for r in tankers:
        r["available_at"] = max(
            available(by_id[i]) for i in json.loads(r["evidence_revision_ids_json"])
        ).isoformat()
    tankers, coverage_policy = observed_arrival_days(
        tankers, inputs.get("vessel_coverage", []), asset, config, cutoff
    )
    port, tanker = signal(ports, cutoff, config), signal(tankers, cutoff, config)
    recent = lambda s: s.get("latest_date") and s["state"] != "stale"
    if recent(port) and recent(tanker):
        anchor = datetime.fromisoformat(
            min(port["latest_date"], tanker["latest_date"])
        ).date()
        port, tanker = (
            signal(ports, cutoff, config, anchor),
            signal(tankers, cutoff, config, anchor),
        )
    tanker["geography_sha256"] = asset["gfw_zone_sha256"]
    tanker["coverage_policy"] = coverage_policy
    satellites = [
        r
        for r in vintage(inputs["satellites"], cutoff)
        if r["roi_id"] in asset["roi_ids"]
        and r.get("processing_status") != "outside_roi"
        and stamp(r["acquisition_at"]) <= cutoff
    ]
    fresh_scenes = [
        r
        for r in satellites
        if cutoff - stamp(r["acquisition_at"])
        <= timedelta(days=config["freshness_days"])
    ]
    satellite = dict(
        state="metadata_only"
        if fresh_scenes
        else ("stale" if satellites else "missing"),
        evidence=refs(fresh_scenes),
        reason="Scene presence does not measure pipeline operation",
    )
    state, rule = decide(official, port, tanker)
    decision_refs, decision_sources = decision_evidence(rule, official, port, tanker)
    confidence = (
        "medium"
        if state != "unknown" and {"port", "tanker"} <= set(decision_sources)
        else "low"
    )
    # v4: PortWatch and GFW are both AIS. Their joint silence can be an AIS coverage gap (Yanbu since 2026-07), so without
    # a fresh official shutdown it stays an unconfirmed, low-confidence offline reading, never a confirmed disruption.
    ais_only = rule == "corroborated_inactivity" and not (
        official["fresh"] and official["status"] == "shutdown"
    )
    if ais_only:
        confidence = "low"
    evidence = sorted(
        set(
            official["evidence"]
            + official["unrecognized_evidence"]
            + satellite["evidence"]
            + port["evidence"]
            + tanker["evidence"]
        )
    )
    conflict = state == "conflicting_evidence"
    used = [
        r
        for r in claims + ports + vessels + fresh_scenes
        if r["revision_id"] in evidence
    ]
    result = dict(
        date=cutoff.date().isoformat(),
        asset=asset["name"],
        asset_id=asset["id"],
        as_of_at=cutoff.isoformat(),
        rule_version=config["version"],
        rule_parameters=config,
        official_status=official["status"],
        official_status_date=official["date"],
        official_signal=official,
        port_signal=port,
        tanker_signal=tanker,
        satellite_signal=satellite,
        structural_signal=dict(
            state="not_applicable",
            reason="JODI national monthly totals cannot attribute daily asset operation; not read; no status vote",
        ),
        inferred_status=state,
        confidence=confidence,
        confidence_reason="Two usable activity proxies; indirect and potentially shared AIS, capped at medium"
        if confidence == "medium"
        else "Inactivity seen only in AIS-derived proxies (PortWatch, GFW); an AIS coverage gap is not ruled out and no official shutdown is reported: unconfirmed, low confidence"
        if ais_only
        else "Rule "
        + rule
        + " uses "
        + (", ".join(decision_sources) or "no sufficient evidence")
        + "; lacks two comparable physical decision inputs",
        evidence_count=len(evidence),
        evidence_revision_ids_json=evidence,
        supporting_evidence=[] if conflict or state == "unknown" else decision_refs,
        conflicting_evidence=decision_refs if conflict else [],
        latest_observation_at=max(
            (
                r.get("acquisition_at")
                or r.get("observation_date")
                or r.get("publication_date")
                or ""
                for r in used
            ),
            default="",
        ),
        latest_available_at=max((available(r).isoformat() for r in used), default=""),
        freshness={
            k: s["state"]
            for k, s in [("port", port), ("tanker", tanker), ("satellite", satellite)]
        },
        rules_triggered=[official["rule"], rule]
        + (["ais_only_unconfirmed"] if ais_only else [])
        + ["confidence_" + confidence],
        disagreement=conflict,
    )
    result["revision_id"] = digest(result)
    return result


def write_outputs(root, results):
    if not results:
        return
    rows = [
        {
            k: json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v
            for k, v in r.items()
        }
        for r in results
    ]
    path = root / "data/derived/infrastructure_status_daily.csv"
    # Serialize the entire read/merge/publish sequence, not only file replacement.
    with locked(root, "infrastructure_status"):
        existing = (
            read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict("records")
            if data_exists(path)
            else []
        )
        merged = {(r["date"], r["asset_id"]): r for r in existing}
        # Publish immutable dependencies first; a failure cannot expose a dangling CSV.
        for r in results:
            snapshot = (
                root
                / "data/derived/infrastructure_status_versions"
                / (r["revision_id"] + ".json")
            )
            if snapshot.exists():
                if json.loads(snapshot.read_text()) != r:
                    raise ValueError("Infrastructure snapshot collision")
            else:
                atomic_write_json(r, snapshot)
        for r in rows:
            key = (r["date"], r["asset_id"])
            if key not in merged or stamp(r["as_of_at"]) >= stamp(
                merged[key]["as_of_at"]
            ):
                merged[key] = r
        atomic_write_csv(pd.DataFrame([merged[k] for k in sorted(merged)]), path)

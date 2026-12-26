"""Read-only data-quality checks, canonical-unit plans and comparability rules.

Nothing here changes stored observations. Every result is a deterministic
function of the immutable current revisions, the series definition and
RULESET_VERSION, so a published finding can be reproduced from the catalog.
Time-dependent freshness (delay_status) mirrors frontend/shared/lib/dataQuality.ts.
"""

from functools import cache
from calendar import monthrange
from datetime import date, datetime, timezone
from statistics import median

from backend.common.release_schedule import release_status, schedule_for_energy_source
from .countries import countries
from .time import shift
from .units import UNITS

RULESET_VERSION = "2026-10-25.1"

# Canonical display units per physical dimension. Mass never becomes barrels:
# that needs a product-specific density, which is not assumed.
CANONICAL_UNITS = {
    "liquid_rate": "kb/d",
    "liquid_volume": "mb",
    "price": "USD/bbl",
    "mass": "kt",
    "energy": "TWh",
    "volume": "bcm",
    "energy_rate": "GWh/d",
    "power": "GW",
}
# Per-period volumes of these metrics are flows; with exact calendar days they become kb/d.
FLOW_METRICS = {
    "production",
    "consumption",
    "imports",
    "exports",
    "net_imports",
    "net_exports",
    "throughput",
    "product_supplied",
    "supply",
}
STOCK_METRICS = {"stocks", "storage", "reserves"}
# Physically non-negative quantities. Residual/balancing measures (product supplied,
# stock change, net trade) are legitimately negative and are excluded.
NONNEGATIVE_METRICS = {
    "production",
    "consumption",
    "imports",
    "exports",
    "stocks",
    "capacity",
    "throughput",
    "rig_count",
    "flights",
    "port_activity",
    "storage",
    "reserves",
    "population",
    "sendout",
    "injection",
    "withdrawal",
    "pipeline_flow",
    "utilization",
    "open_interest",
}  # net positioning is legitimately short
# These definitions include refinery processing gain/loss, which can be negative for
# non-producers (EIA International): a source definition, not an impossible value.
NET_GAIN_PRODUCTS = {"total_liquids", "other_liquids"}
# Unit dimensions a metric may legitimately carry. Unknown metrics are not checked.
METRIC_DIMENSIONS = {
    "production": {
        "liquid_rate",
        "liquid_volume",
        "mass",
        "energy",
        "volume",
        "gas_volume_rate",
        "oil_equivalent_rate",
    },
    "consumption": {
        "liquid_rate",
        "liquid_volume",
        "mass",
        "energy",
        "volume",
        "gas_volume_rate",
        "oil_equivalent_rate",
    },
    "imports": {"liquid_rate", "liquid_volume", "mass", "volume", "currency"},
    "exports": {"liquid_rate", "liquid_volume", "mass", "volume", "currency"},
    "net_imports": {"liquid_rate", "liquid_volume", "mass", "volume", "currency"},
    "net_exports": {"liquid_rate", "liquid_volume", "mass", "volume", "currency"},
    "throughput": {"liquid_rate", "liquid_volume", "mass"},
    "product_supplied": {"liquid_rate", "liquid_volume"},
    "stocks": {"liquid_volume", "mass", "volume", "energy", "duration"},
    "stock_change": {"liquid_volume", "mass", "volume", "energy"},
    "stock_adjustment": {"liquid_volume", "mass"},
    "price": {"price", "gas_energy_price", "retail_liquid_price", "index", "percent"},
    "utilization": {"percent"},
    "rig_count": {"rigs", "count"},
    "positioning": {"contracts"},
    "open_interest": {"contracts"},
}
# Country-level ceilings in base units (bbl/day, bbl, USD/bbl). Far above any
# observed national value (US total liquids ~22 mb/d, US stocks incl. SPR ~1.7 Gbbl):
# exceeding one is a unit or mapping error, not a market event.
COUNTRY_CEILINGS = {("liquid_rate", "flow"): 40e6, ("liquid_volume", "stocks"): 5e9}
PRICE_RANGE = (-100.0, 1000.0)  # WTI settled at -37.63 USD/bbl on 2020-04-20.
UTILIZATION_MAX = 150.0  # above: warning (firm-capacity bases allow it)
UTILIZATION_IMPOSSIBLE = 1000.0
SMALL_NEGATIVE_SHARE = (
    0.01  # negatives under 1% of peak are usually netting adjustments
)
# Smooth physical series where an isolated jump is worth a human look.
DISCONTINUITY_METRICS = {
    "stocks",
    "production",
    "consumption",
    "throughput",
    "product_supplied",
    "rig_count",
    "reserves",
    "supply",
    "storage",
}
DISCONTINUITY_MIN_POINTS = 24
RECENT_POINTS = 12
SYNC_STALE_DAYS = {
    "hourly": 2,
    "daily": 4,
    "weekly": 9,
    "monthly": 15,
    "quarterly": 15,
    "annual": 15,
}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
MAX_FINDINGS = 12


@cache
def _geographic_regions():
    return {c["region"] for c in countries()}


def dimension(unit):
    return UNITS[unit][0] if unit in UNITS else None


def aggregation_level(meta):
    if meta.get("origin_country") and meta.get("destination_country"):
        return "bilateral"
    if meta.get("facility"):
        return "facility"
    if meta.get("country"):
        return "country"
    region = (meta.get("region") or "").strip()
    if region.lower() in ("world", "global"):
        return "world"
    return "region" if region in _geographic_regions() else "analytical_region"


def period_days(value, frequency):
    d = date.fromisoformat(value[:10])
    if frequency == "daily":
        return 1
    if frequency == "weekly":
        return 7
    if frequency == "monthly":
        return monthrange(d.year, d.month)[1]
    if frequency == "quarterly":
        return sum(monthrange(d.year, d.month + i)[1] for i in range(3))
    if frequency == "annual":
        return 366 if monthrange(d.year, 2)[1] == 29 else 365
    return None


def normalization(meta):
    """How to express this series in its canonical unit, without rewriting it.

    value_in_target = value * factor            (method 'scale' / 'identity')
    value_in_target = value * factor / days     (method 'period_days', exact calendar days)
    """
    unit, dim = meta["unit"], dimension(meta["unit"])
    if (
        dim == "liquid_volume"
        and meta["metric"] in FLOW_METRICS
        and meta["frequency"] != "hourly"
    ):
        return dict(
            target_unit="kb/d",
            method="period_days",
            factor=UNITS[unit][1] / UNITS["kb"][1],
            note="Per-period volume divided by exact calendar days of each period",
        )
    target = CANONICAL_UNITS.get(dim)
    if target is None or target == unit:
        plan = dict(target_unit=unit, method="identity", factor=1.0, note=None)
    else:
        plan = dict(
            target_unit=target,
            method="scale",
            factor=UNITS[unit][1] / UNITS[target][1],
            note=None,
        )
    if dim == "mass" and meta.get("commodity") == "oil":
        plan["note"] = (
            "Mass is not converted to barrels: a product-specific density is not assumed"
        )
    return plan


def normalized_value(value, plan, period, frequency):
    if value is None:
        return None
    if plan["method"] == "period_days":
        days = period_days(period, frequency)
        return None if not days else value * plan["factor"] / days
    return value * plan["factor"]


def _finding(code, severity, detail, period=None, value=None):
    return dict(code=code, severity=severity, period=period, value=value, detail=detail)


def _adjacent(a, b, frequency):
    # Only compare consecutive periods; a gap is a coverage issue, not a jump.
    try:
        return shift(a, frequency) == b
    except ValueError:
        return False


def _discontinuities(meta, numeric):
    findings = []
    frequency = meta["frequency"]
    pairs = [
        (a, b)
        for a, b in zip(numeric, numeric[1:])
        if _adjacent(a["date"], b["date"], frequency)
    ]
    # Residual measures (stock change, net trade) cross zero, so ratios mean nothing there.
    scale_checked = (
        meta["metric"] in NONNEGATIVE_METRICS or dimension(meta["unit"]) == "price"
    )

    # A shut-in month (a one-period dip to near zero that recovers) is not a unit slip.
    # Flag a ~1000x rise unless it recovers from such a dip, and a ~1000x fall only
    # when the series stays at the new scale.
    def same_scale(u, v):
        return u is not None and u * v > 0 and 0.1 <= abs(u / v) <= 10

    for i, (a, b) in (
        enumerate(pairs)
        if scale_checked and aggregation_level(meta) != "bilateral"
        else ()
    ):
        x, y = a["value"], b["value"]
        if x * y <= 0:
            continue
        ratio = abs(y / x)
        if not (700 <= ratio <= 1400 or 1 / 1400 <= ratio <= 1 / 700):
            continue
        before = pairs[i - 1][0]["value"] if i and pairs[i - 1][1] is a else None
        after = (
            pairs[i + 1][1]["value"]
            if i + 1 < len(pairs) and pairs[i + 1][0] is b
            else None
        )
        if ratio > 1 and same_scale(before, y):
            continue
        if ratio < 1 and not same_scale(after, y):
            continue
        findings.append(
            _finding(
                "scale_break",
                "error",
                f"Value changes by a factor of {ratio:.4g} from {a['date']} ({x:.6g}) to {b['date']} ({y:.6g}); "
                "consistent with a thousand-fold unit slip",
                b["date"],
                y,
            )
        )
    # Facility/field series (one terminal, one field) are lumpy by nature.
    lumpy = aggregation_level(meta) == "facility" or ":field:" in (
        meta.get("scope") or ""
    )
    if (
        meta["metric"] not in DISCONTINUITY_METRICS
        or lumpy
        or len(pairs) < DISCONTINUITY_MIN_POINTS
    ):
        return findings
    diffs = [b["value"] - a["value"] for a, b in pairs]
    centre = median(diffs)
    deviations = [abs(d - centre) for d in diffs]
    # MAD is zero when most changes are identical; fall back to the mean deviation.
    spread = 1.4826 * median(deviations) or 1.2533 * sum(deviations) / len(deviations)
    if spread <= 0:
        return findings
    index = {p["date"]: i for i, p in enumerate(numeric)}
    # Breaks within the latest observations affect current readings and YoY, so they
    # are warnings; older ones (often real events such as hurricanes) stay informational.
    recent = {p["date"] for p in numeric[-RECENT_POINTS:]}
    skip = set()
    for (a, b), diff in zip(pairs, diffs):
        level = max(abs(a["value"]), abs(b["value"]))
        if abs(diff - centre) <= 10 * spread or level == 0 or abs(diff) < 0.3 * level:
            continue
        if b["date"] in skip or any(f["period"] == b["date"] for f in findings):
            continue
        following = (
            numeric[index[b["date"]] + 1]
            if index[b["date"]] + 1 < len(numeric)
            else None
        )
        reverts = (
            following is not None
            and _adjacent(b["date"], following["date"], frequency)
            and abs(following["value"] - a["value"]) <= 0.3 * max(abs(a["value"]), 1e-9)
        )
        if reverts:
            skip.add(
                following["date"]
            )  # the return to the prior level is the same event
        findings.append(
            _finding(
                "outlier_spike" if reverts else "level_shift",
                "warning" if b["date"] in recent else "info",
                f"{'Isolated spike' if reverts else 'Persistent level shift'} of {diff:+.6g} {meta['unit']} "
                f"from {a['date']} to {b['date']} ({abs(diff - centre) / spread:.0f}× the typical period change); "
                "verify against the source before interpreting",
                b["date"],
                b["value"],
            )
        )
    return findings


def check_series(meta, points, *, revisions=(), today=None):
    """Return the quality record for one series.

    points: current observations ({date, value, original_unit, ...}) in period order.
    revisions: (period, value, prior_value) for current revisions that superseded a value.
    """
    today = today or datetime.now(timezone.utc).date().isoformat()
    findings = []
    unit, metric, dim = meta["unit"], meta["metric"], dimension(meta["unit"])
    level = aggregation_level(meta)
    allowed = METRIC_DIMENSIONS.get(metric)
    if allowed and dim not in allowed:
        findings.append(
            _finding(
                "unit_metric_mismatch",
                "error",
                f"Metric {metric!r} is stored in {unit!r} ({dim}), which cannot measure it",
            )
        )
    original_units = sorted(
        {p.get("original_unit") for p in points if p.get("original_unit")}
    )
    if len(original_units) > 1:
        findings.append(
            _finding(
                "mixed_original_units",
                "info",
                f"Source reported {', '.join(original_units)}; each value was converted with its own retained factor",
            )
        )
    numeric = [p for p in points if p.get("value") is not None]
    peak = max((abs(p["value"]) for p in numeric), default=0)
    forecast = "forecast" in (meta.get("scope") or "") or bool(
        (meta.get("metadata") or {}).get("forecast")
    )
    for p in numeric:
        value, period = p["value"], p["date"]
        if period[:10] > today and not forecast:
            findings.append(
                _finding(
                    "future_period",
                    "error",
                    f"Observation period {period} is after {today}",
                    period,
                    value,
                )
            )
        if metric in NONNEGATIVE_METRICS and value < 0:
            if meta["product"] in NET_GAIN_PRODUCTS and metric == "production":
                findings.append(
                    _finding(
                        "negative_value",
                        "warning",
                        f"Negative {metric} ({value:.6g} {unit}); "
                        "the definition includes refinery processing gain/loss",
                        period,
                        value,
                    )
                )
            elif abs(value) < SMALL_NEGATIVE_SHARE * peak:
                findings.append(
                    _finding(
                        "negative_value",
                        "warning",
                        f"Small negative {metric} ({value:.6g} {unit}); "
                        "likely a netting or balancing adjustment by the source",
                        period,
                        value,
                    )
                )
            else:
                findings.append(
                    _finding(
                        "negative_value",
                        "error",
                        f"{metric} cannot be negative ({value:.6g} {unit})",
                        period,
                        value,
                    )
                )
        if metric == "utilization" and unit == "%" and value > UTILIZATION_MAX:
            findings.append(
                _finding(
                    "out_of_range",
                    "error" if value > UTILIZATION_IMPOSSIBLE else "warning",
                    f"Utilization {value:.4g}% exceeds {UTILIZATION_MAX:g}%",
                    period,
                    value,
                )
            )
        if (
            dim == "price"
            and not PRICE_RANGE[0] <= value * UNITS[unit][1] <= PRICE_RANGE[1]
        ):
            findings.append(
                _finding(
                    "out_of_range",
                    "error",
                    f"Price {value:.6g} {unit} is outside {PRICE_RANGE}",
                    period,
                    value,
                )
            )
        if level == "country" and dim in ("liquid_rate", "liquid_volume"):
            kind = (
                "flow"
                if metric in FLOW_METRICS
                else "stocks"
                if metric == "stocks"
                else None
            )
            ceiling = COUNTRY_CEILINGS.get((dim, kind))
            if ceiling and abs(value) * UNITS[unit][1] > ceiling:
                findings.append(
                    _finding(
                        "out_of_range",
                        "error",
                        f"National {metric} {value:.6g} {unit} exceeds the plausibility ceiling",
                        period,
                        value,
                    )
                )
    findings.extend(_discontinuities(meta, numeric))
    revised = [
        (p, v, prior)
        for p, v, prior in revisions
        if v is not None and prior is not None
    ]
    large = [
        (p, v, prior)
        for p, v, prior in revised
        if abs(v - prior) > 0.5 * max(abs(prior), 1e-9) and abs(v - prior) > 0
    ]
    for p, v, prior in large[-3:]:
        findings.append(
            _finding(
                "large_revision",
                "info",
                f"Revised from {prior:.6g} to {v:.6g} {unit}",
                p,
                v,
            )
        )
    counts = {}
    for f in findings:
        counts[f["code"]] = counts.get(f["code"], 0) + 1
    # Store warnings (duplicates collapsed, withdrawn, missing values/periods) are
    # already recorded per sync run; reuse their counts rather than recomputing.
    stored = meta.get("warning_counts") or {}
    coverage = {
        code: stored[code]
        for code in ("missing_value", "missing_periods", "duplicate", "withdrawn")
        if stored.get(code)
    }
    worst = min((SEVERITY_ORDER[f["severity"]] for f in findings), default=None)
    status = "error" if worst == 0 else "warning" if worst == 1 else "ok"
    top = sorted(
        findings,
        key=lambda f: (
            SEVERITY_ORDER[f["severity"]],
            -(date.fromisoformat(f["period"][:10]).toordinal()) if f["period"] else 0,
        ),
    )[:MAX_FINDINGS]
    return dict(
        status=status,
        ruleset=RULESET_VERSION,
        counts=counts,
        stored_warnings=coverage,
        revised_periods=len(revised),
        large_revisions=len(large),
        findings=top,
    )


def provenance(meta, points, *, revised_periods=0, vintages=0):
    """Standardized metadata derived from retained evidence. Unknown stays null."""
    updated = [p["source_updated_at"] for p in points if p.get("source_updated_at")]
    recorded = [p["recorded_at"] for p in points if p.get("recorded_at")]
    return dict(
        aggregation_level=aggregation_level(meta),
        original_units=sorted(
            {p["original_unit"] for p in points if p.get("original_unit")}
        ),
        normalization=normalization(meta),
        latest_source_updated_at=max(updated) if updated else None,
        first_ingested_at=min(recorded) if recorded else None,
        latest_ingested_at=max(recorded) if recorded else None,
        revised_periods=revised_periods,
        vintage_records=vintages,
    )


_PRODUCT_FAMILIES = {
    "crude": {
        "crude",
        "crude_and_condensate",
        "crude_and_equivalents",
        "crude_ngl_other",
        "crude_and_feedstocks",
        "condensate",
    },
    "total liquids / products": {
        "total_liquids",
        "total_oil",
        "other_liquids",
        "total_petroleum_products",
        "crude_ngl_other",
    },
}


def _product_reason(a, b):
    fa = {name for name, members in _PRODUCT_FAMILIES.items() if a in members}
    fb = {name for name, members in _PRODUCT_FAMILIES.items() if b in members}
    liquids = "total liquids / products"
    if {frozenset(fa), frozenset(fb)} == {frozenset({"crude"}), frozenset({liquids})}:
        crude, total = (a, b) if fa == {"crude"} else (b, a)
        return f"Crude ({crude}) and total liquids/products ({total}) are different concepts"
    if fa & fb:
        return f"Related but non-identical definitions: {a} vs {b}"
    return f"Different products: {a} vs {b}"


def _metric_reason(a, b):
    pair = {a, b}
    if pair == {"consumption", "product_supplied"}:
        return "Product supplied is a demand proxy, not measured consumption"
    if pair & STOCK_METRICS and pair & (FLOW_METRICS | {"stock_change"}):
        return f"Stock level ({a if a in STOCK_METRICS else b}) and flow ({b if a in STOCK_METRICS else a}) are different quantities"
    return f"Different measures: {a} vs {b}"


def comparability(a, b):
    """Can series b be shown on the same axis as series a?

    status: comparable (same unit), convertible (same canonical unit after a
    documented normalization) or not_comparable (with reasons). No resampling.
    """
    reasons = []
    if a["commodity"] != b["commodity"]:
        reasons.append(f"Different commodities: {a['commodity']} vs {b['commodity']}")
    elif a["product"] != b["product"]:
        reasons.append(_product_reason(a["product"], b["product"]))
    if a["metric"] != b["metric"]:
        reasons.append(_metric_reason(a["metric"], b["metric"]))
    la, lb = aggregation_level(a), aggregation_level(b)
    if la != lb:
        reasons.append(f"Different aggregation levels: {la} vs {lb}")
    elif any(
        a.get(k) != b.get(k)
        for k in (
            "country",
            "region",
            "facility",
            "origin_country",
            "destination_country",
        )
    ):
        reasons.append("Different geography")
    elif la in ("region", "analytical_region", "world") and a["source"] != b["source"]:
        reasons.append(
            f"Regional aggregates from {a['source']} and {b['source']} may cover different member countries"
        )
    if a.get("scope") != b.get("scope"):
        reasons.append(f"Different scopes: {a.get('scope')} vs {b.get('scope')}")
    if a["frequency"] != b["frequency"]:
        reasons.append(
            f"Different frequencies: {a['frequency']} vs {b['frequency']} (no resampling is applied)"
        )
    pa, pb = (
        (x.get("provenance") or {}).get("normalization") or normalization(x)
        for x in (a, b)
    )
    if pa["target_unit"] != pb["target_unit"]:
        reasons.append(f"Incompatible units: {a['unit']} vs {b['unit']}")
    if reasons:
        return dict(status="not_comparable", reasons=reasons, unit=None)
    if a["unit"] == b["unit"]:
        return dict(status="comparable", reasons=[], unit=a["unit"])
    return dict(
        status="convertible",
        reasons=[
            f"Both shown in {pa['target_unit']}: {a['unit']} and {b['unit']} normalized"
        ],
        unit=pa["target_unit"],
    )


def _parse_instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def delay_status(meta, now=None):
    """Separate legitimate reporting lag, a late publisher and a broken sync job."""
    now = now or datetime.now(timezone.utc)
    latest = (meta.get("summary") or {}).get("latest_date")
    result = dict(
        status=None,
        broken=False,
        release_state=None,
        observation_age_days=None,
        sync_evidence=None,
        sync_age_days=None,
    )
    if (meta.get("metadata") or {}).get("archival"):
        return {**result, "status": "archival"}
    if not latest:
        return {**result, "status": "missing"}
    try:
        age = (now - _parse_instant(latest)).total_seconds() / 86400
    except ValueError:
        return {**result, "status": "invalid"}
    result["observation_age_days"] = round(age, 2)
    if age < 0:
        return {**result, "status": "invalid"}
    schedule = meta.get("metadata", {}).get(
        "release_schedule"
    ) or schedule_for_energy_source(
        meta.get("source"), meta.get("frequency"), meta.get("source_series_id")
    )
    if schedule:
        result["release_state"] = release_status(schedule, latest[:10], now)["state"]
        stale = result["release_state"] == "overdue"
    else:
        stale = age > meta.get("stale_after_days", 90)
    evidence = meta.get("last_upstream_success_at")
    result["sync_evidence"] = (
        "upstream"
        if evidence
        else "normalization"
        if meta.get("last_success_at")
        else "none"
    )
    evidence = evidence or meta.get("last_success_at")
    if evidence:
        result["sync_age_days"] = round(
            (now - _parse_instant(evidence)).total_seconds() / 86400, 2
        )
    if (
        meta.get("sync_status") not in (None, "ok")
        or meta.get("upstream_fetch_status") == "error"
    ):
        return {**result, "status": "sync_failed", "broken": True}
    if result["sync_age_days"] is not None and result[
        "sync_age_days"
    ] > SYNC_STALE_DAYS.get(meta.get("frequency"), 15):
        return {**result, "status": "sync_stale", "broken": True}
    if not stale:
        return {
            **result,
            "status": "awaiting_release"
            if result["release_state"] == "awaiting"
            else "current",
        }
    return {
        **result,
        "status": "source_delayed"
        if result["sync_evidence"] == "upstream"
        else "unverified_delay",
    }


def values_digest(points):
    """Fingerprint of (period, value) pairs, or None when too short/constant to be telling."""
    numeric = [(p["date"], p["value"]) for p in points if p.get("value") is not None]
    if len(numeric) < 6 or len({v for _, v in numeric}) < 3:
        return None
    from .models import digest

    return digest(numeric)


def mark_duplicate_series(catalog, digests):
    """Flag same-definition series whose entire numeric history is identical.

    Usually one publisher republishing another's data (e.g. FRED copying EIA);
    neither series is removed or preferred because of it.
    """
    from .analytics import comparable_key

    groups = {}
    for item in catalog:
        fingerprint = digests.get(item["id"])
        if fingerprint and item.get("quality"):
            groups.setdefault((comparable_key(item), fingerprint), []).append(item)
    for items in groups.values():
        if len(items) < 2:
            continue
        for item in items:
            others = [
                f"{o['source']}:{o['source_series_id']}" for o in items if o is not item
            ]
            quality = item["quality"]
            quality["counts"]["duplicate_series"] = 1
            quality["findings"].append(
                _finding(
                    "duplicate_series",
                    "info",
                    f"Identical numeric history to {', '.join(others[:3])}; likely the same underlying data",
                )
            )

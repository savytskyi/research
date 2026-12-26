"""Per-metric inventory statistics, WPSR surprises, interpretation notes, tightness evidence and flow context.

All rules are deterministic. A direction here describes what one piece
of inventory evidence implies for the physical balance (tightening / loosening). It is never a price forecast.
"""

from datetime import date, timedelta, timezone

from backend.common.release_schedule import release_status
from .data import parse_instant, weekly_series
from .seasonal import SeasonalSeries, mean, shift_year, stdev

KB_TO_MB = 0.001  # thousand barrels -> million barrels (WPSR consensus units)
SURPRISE_RELEASES = 8


def seasonal(data, cfg):
    s = cfg["seasonal"]
    return SeasonalSeries(
        data.points,
        data.frequency,
        breaks=data.breaks,
        tolerance_days=s["align_tolerance_days"],
        neighbour_weeks=s["percentile_neighbour_weeks"],
    )


def freshness(data, now, stale_after_days=None):
    if not data.points:
        return dict(status="unavailable")
    latest = data.points[-1]
    age = (now.date() - date.fromisoformat(latest.period)).days
    if data.source == "EIA" and data.frequency == "weekly":
        rule = release_status("eia_wpsr", latest.period, now)
        status = {
            "current": "current",
            "awaiting": "awaiting_release",
            "overdue": "stale",
        }[rule["state"]]
        return dict(
            status=status,
            age_days=age,
            next_period=rule["next_observation"],
            next_release=rule["expected_at"],
            rule=rule["rule"],
        )
    limit = stale_after_days or 60
    # Monthly periods are dated on their first day; age is counted from the end of the month.
    end_age = age - 30 if data.frequency == "monthly" else age
    return dict(
        status="stale" if end_age > limit else "current",
        age_days=age,
        limit_days=limit,
        rule=f"stale when the latest period ended more than {limit} days ago",
    )


# Per-metric statistics -------------------------------------------------------------------------------------------
def metric_summary(metric, data, cfg, window, now):
    s = seasonal(data, cfg)
    base = dict(
        id=metric["id"],
        label=metric["label"],
        group=metric["group"],
        scope=metric["scope"],
        why=metric["why"],
        link=metric.get("link"),
        source=data.source,
        source_series_id=data.source_series_id,
        series_key=data.key,
        title=data.title,
        unit=data.unit,
        frequency=data.frequency,
        source_url=data.source_url,
        vintage=data.vintage,
        breaks=data.breaks,
        history_start=s.dates[0].isoformat() if s.dates else None,
        excluded_before=s.excluded_before,
    )
    if not s.points:
        return dict(base, available=False, reason="no stored observations")
    th, sc = cfg["thresholds"], cfg["seasonal"]
    i = len(s.points) - 1
    d, value = s.dates[i], s.values[i]
    p = s.previous(i)
    change = value - s.values[p] if p is not None else None
    trend_n = sc["trend_periods"][data.frequency]
    trend_change = s.change(i, trend_n)
    sample_min = sc["change_sample_min"][data.frequency]
    level = s.seasonal_level(d, value, window)
    range5 = s.seasonal_level(d, value, sc["range_years"])
    pct = s.seasonal_percentile(d, value, window)
    chg = s.seasonal_change(d, change, window, sample_min)
    trend = s.seasonal_change(d, trend_change, window, sample_min, periods=trend_n)
    recent = [
        dict(
            period=s.dates[j].isoformat(),
            value=s.values[j],
            change=(s.values[j] - s.values[q])
            if (q := s.previous(j)) is not None
            else None,
        )
        for j in range(max(0, i - 25), i + 1)
    ]
    result = dict(
        base,
        available=True,
        window=window,
        latest=dict(
            period=d.isoformat(), value=value, released_at=s.points[i].released_at
        ),
        previous=dict(period=s.dates[p].isoformat(), value=s.values[p])
        if p is not None
        else None,
        previous_reason=None
        if p is not None
        else f"previous period {s.back(d, 1).isoformat()} not reported",
        change=change,
        pct_change=change / abs(s.values[p]) * 100
        if change is not None and s.values[p]
        else None,
        seasonal_level=level,
        range5=dict(
            available=True,
            years=range5["years"],
            minimum=range5["minimum"],
            maximum=range5["maximum"],
            position=(value - range5["minimum"])
            / (range5["maximum"] - range5["minimum"])
            * 100
            if range5["maximum"] > range5["minimum"]
            else None,
            below_range=value < range5["minimum"],
            above_range=value > range5["maximum"],
        )
        if range5["available"]
        else dict(available=False, reason=range5["reason"]),
        percentile=pct,
        seasonal_change=chg,
        trend=dict(
            trend,
            change=trend_change,
            direction=_trend_direction(trend_change, trend.get("sample_std")),
        ),
        freshness=freshness(data, now, metric.get("stale_after_days")),
        recent=recent,
    )
    result["classification"] = classify(result, th)
    return result


def _trend_direction(change, sd):
    if change is None:
        return "unknown"
    if sd and abs(change) < 0.25 * sd:
        return "flat"
    return "rising" if change > 0 else "falling" if change < 0 else "flat"


def classify(m, th):
    """Change, level and trend labels for one metric, with the numbers behind them."""
    out = {}
    chg = m["seasonal_change"]
    z = chg.get("z") if chg.get("available") else None
    change = m["change"]
    if change is None:
        out["change"] = "unknown"
    else:
        kind = "draw" if change < 0 else "build" if change > 0 else "unchanged"
        out["change"] = kind
        out["change_z"] = z
        out["unusual"] = z is not None and abs(z) >= th["unusual_z"]
        out["extreme"] = z is not None and abs(z) >= th["extreme_z"]
        norm = chg.get("norm")
        out["counter_seasonal"] = bool(
            norm is not None
            and change * norm < 0
            and chg.get("sample_std")
            and abs(norm) >= 0.25 * chg["sample_std"]
        )
    pct = (
        m["percentile"].get("percentile") if m["percentile"].get("available") else None
    )
    out["level_percentile"] = pct
    out["level"] = (
        "unknown"
        if pct is None
        else "low_for_season"
        if pct <= th["level_low_pct"]
        else "high_for_season"
        if pct >= th["level_high_pct"]
        else "normal_for_season"
    )
    tz = m["trend"].get("z") if m["trend"].get("available") else None
    out["trend_z"] = tz
    out["trend"] = m["trend"]["direction"]
    return out


def balance_direction(z, th, invert=False):
    """Stock change or trend vs its seasonal norm: lower than normal -> tightening."""
    if z is None:
        return "unknown"
    if abs(z) < th["directional_z"]:
        return "neutral"
    tight = z < 0
    return (
        ("loosening" if tight else "tightening")
        if invert
        else ("tightening" if tight else "loosening")
    )


def level_direction(pct, th):
    if pct is None:
        return "unknown"
    return (
        "tightening"
        if pct <= th["level_low_pct"]
        else "loosening"
        if pct >= th["level_high_pct"]
        else "neutral"
    )


# WPSR surprises --------------------------------------------------------------------------------------------------
def surprises(metric, data, cfg, events, window, *, as_of=None, strict=False):
    """Last releases: actual change, recorded consensus, change vs previous, and a labelled model baseline."""
    if not metric.get("wpsr_metric") or data.frequency != "weekly":
        return None
    s = seasonal(data, cfg)
    sc = cfg["seasonal"]
    rows = []
    for i in range(max(1, len(s.points) - SURPRISE_RELEASES), len(s.points)):
        d = s.dates[i]
        p = s.previous(i)
        if p is None:
            continue
        actual = (s.values[i] - s.values[p]) * KB_TO_MB
        prev_change = s.change(p)
        model = s.seasonal_change(
            d, actual / KB_TO_MB, sc["range_years"], sc["change_sample_min"]["weekly"]
        )
        event = events.metric(d.isoformat(), metric["wpsr_metric"]) or {}
        if event.get("units") != "million barrels" or event.get("basis") != "change":
            event = {}
        if strict:
            from backend.collectors.steo.publication import evidence_instant

            attached = evidence_instant(event.get("actual_attached_at"))
            seen = evidence_instant(event.get("first_seen_at"))
            entered = evidence_instant(event.get("expected_entered_at"))
            released = evidence_instant(events.released_at(d.isoformat()))
            if not (attached and seen and max(attached, seen) <= as_of):
                event = dict(event, actual=None)
            if not (
                entered
                and released
                and entered < released
                and (not seen or entered < seen)
            ):
                event = dict(event, expected=None)
        first = (
            event.get("actual")
            if event.get("actual_quality") == "first_release"
            and (
                as_of is None
                or (
                    event.get("actual_attached_at")
                    and parse_instant(event["actual_attached_at"]) <= as_of
                )
            )
            else None
        )
        consensus = None
        if (
            (not strict or first is not None)
            and event.get("expected") is not None
            and (
                as_of is None
                or (
                    event.get("expected_entered_at")
                    and parse_instant(event["expected_entered_at"]) <= as_of
                    and event.get("expected_quality") == "pre_release"
                )
            )
        ):
            consensus = dict(
                value=event["expected"],
                source=event.get("expected_source"),
                quality=event.get("expected_quality"),
                entered_at=event.get("expected_entered_at"),
                surprise=(first if first is not None else actual) - event["expected"],
            )
        model_norm = model.get("norm")
        rows.append(
            dict(
                period=d.isoformat(),
                released_at=s.points[i].released_at,
                level=s.values[i] * KB_TO_MB,
                actual=actual,
                first_release=first,
                revised_since_release=first is not None
                and abs(first - actual) >= 0.0005,
                previous_change=prev_change * KB_TO_MB
                if prev_change is not None
                else None,
                change_vs_previous=actual - prev_change * KB_TO_MB
                if prev_change is not None
                else None,
                consensus=consensus,
                consensus_reason=None
                if consensus
                else (
                    "no consensus was recorded for this release"
                    if event
                    else "release not in the events database"
                ),
                model=dict(
                    kind="seasonal_naive",
                    label="Model baseline: average change for this week over the prior "
                    f"{sc['range_years']} years. A projection from this series alone, not market consensus.",
                    value=model_norm * KB_TO_MB if model_norm is not None else None,
                    deviation=(actual - model_norm * KB_TO_MB)
                    if model_norm is not None
                    else None,
                    z=model.get("z"),
                    reason=model.get("norm_reason"),
                ),
                basis="consensus"
                if consensus
                else "model"
                if model_norm is not None
                else "previous",
            )
        )
    return dict(
        metric=metric["id"],
        label=metric["label"],
        units="million barrels",
        wpsr_metric=metric["wpsr_metric"],
        consensus_recorded=sum(1 for r in rows if r["consensus"]),
        rows=rows,
    )


# Interpretation --------------------------------------------------------------------------------------------------
def _mb(x):
    return f"{'+' if x > 0 else '−' if x < 0 else ''}{abs(x) * KB_TO_MB:,.1f} mb"


def _note(kind, severity, text, metrics, detail=None):
    return dict(kind=kind, severity=severity, text=text, metrics=metrics, detail=detail)


def interpretation(by_id, flows, th):
    notes = []
    weekly = [
        m
        for m in by_id.values()
        if m.get("available")
        and m["frequency"] == "weekly"
        and m["group"] not in ("strategic", "cover")
    ]
    # 1. Unusual draws and builds against the same-season distribution of changes.
    for m in weekly:
        c = m["classification"]
        if c.get("unusual"):
            norm = m["seasonal_change"].get("norm")
            notes.append(
                _note(
                    "unusual_move",
                    "high" if c["extreme"] else "medium",
                    f"{m['label']}: unusual {c['change']} of {_mb(m['change'])} "
                    f"(same-season z {c['change_z']:+.1f}"
                    + (
                        f"; {m['window']}-year average for this week {_mb(norm)})"
                        if norm is not None
                        else ")"
                    ),
                    [m["id"]],
                )
            )
        elif c.get("counter_seasonal"):
            norm = m["seasonal_change"]["norm"]
            notes.append(
                _note(
                    "counter_seasonal",
                    "low",
                    f"{m['label']}: {c['change']} of {_mb(m['change'])} against a typical "
                    f"{'draw' if norm < 0 else 'build'} of {_mb(norm)} for this week.",
                    [m["id"]],
                )
            )
    # 2. Crude versus refined products (US weekly, same report and unit; the product sum is labelled as such).
    crude = by_id.get("crude")
    products = [
        by_id[k]
        for k in ("gasoline", "distillate", "jet")
        if by_id.get(k, {}).get("available")
    ]
    if crude and crude.get("available"):
        products = [
            p for p in products if p["latest"]["period"] == crude["latest"]["period"]
        ]
    if (
        crude
        and crude.get("available")
        and crude["change"] is not None
        and products
        and all(p["change"] is not None for p in products)
    ):
        product_change = sum(p["change"] for p in products)
        norms = [p["seasonal_change"].get("norm") for p in products]
        product_norm = sum(norms) if all(n is not None for n in norms) else None
        crude_norm = crude["seasonal_change"].get("norm")
        names = " + ".join(p["label"].replace("US ", "") for p in products)
        text = (
            f"Crude {_mb(crude['change'])} vs products ({names}) {_mb(product_change)}"
            + (
                f"; seasonal norms {_mb(crude_norm)} and {_mb(product_norm)}"
                if crude_norm is not None and product_norm is not None
                else ""
            )
            + "."
        )
        crude_dev = crude["change"] - crude_norm if crude_norm is not None else None
        product_dev = (
            product_change - product_norm if product_norm is not None else None
        )
        if crude_dev is not None and product_dev is not None:
            lead = "crude-led" if abs(crude_dev) >= abs(product_dev) else "product-led"
            text += (
                f" Relative to the season the week was {lead}: crude {_mb(crude_dev)}, products {_mb(product_dev)} vs norm. "
                "Crude stocks respond to runs, imports and exports; product stocks to runs, implied demand and product exports."
            )
        notes.append(
            _note(
                "crude_vs_products",
                "medium",
                text,
                ["crude"] + [p["id"] for p in products],
                dict(
                    crude_change=crude["change"],
                    product_change=product_change,
                    crude_norm=crude_norm,
                    product_norm=product_norm,
                    products_included=[p["id"] for p in products],
                    definition="Sum of the listed product categories, not total petroleum product stocks.",
                ),
            )
        )
        cz, pz = (
            crude["classification"].get("change_z"),
            [
                p["classification"].get("change_z")
                for p in products
                if p["id"] in ("gasoline", "distillate")
            ],
        )
        cdir = balance_direction(cz, th)
        pdirs = {balance_direction(z, th) for z in pz} - {"neutral", "unknown"}
        if cdir in ("tightening", "loosening") and pdirs and cdir not in pdirs:
            util = flows.get("utilization")
            util_text = (
                f" Refinery utilization moved {util['change']:+.1f} pp, which shifts barrels between crude and product stocks."
                if util
                and util.get("period") == crude["latest"]["period"]
                and util.get("change") is not None
                else ""
            )
            notes.append(
                _note(
                    "conflict",
                    "medium",
                    f"Conflicting signals: crude is {cdir} against its seasonal norm while "
                    f"gasoline/distillate point {'/'.join(sorted(pdirs))}.{util_text}",
                    ["crude"]
                    + [
                        p["id"]
                        for p in products
                        if p["id"] in ("gasoline", "distillate")
                    ],
                )
            )
    # 3. Cushing.
    cushing = by_id.get("cushing")
    if cushing and cushing.get("available"):
        c = cushing["classification"]
        pct = c.get("level_percentile")
        text = f"Cushing at {cushing['latest']['value'] * KB_TO_MB:,.1f} mb"
        if pct is not None:
            text += f", {pct:.0f}th percentile for the season"
        if cushing["range5"].get("available") and cushing["range5"]["below_range"]:
            text += ", below its 5-year same-week range"
        if cushing["change"] is not None:
            text += f"; {c['change']} {_mb(cushing['change'])} this week"
        text += (
            ". As the WTI delivery point, Cushing tightness shows up first in prompt CL spreads; "
            "a national draw outside Cushing affects WTI less directly."
        )
        notes.append(
            _note(
                "cushing",
                "high"
                if pct is not None
                and (pct <= th["level_low_pct"] or pct >= th["level_high_pct"])
                else "low",
                text,
                ["cushing"],
            )
        )
        if (
            crude
            and crude.get("available")
            and crude["latest"]["period"] == cushing["latest"]["period"]
        ):
            if (
                crude["change"] is not None
                and cushing["change"] is not None
                and crude["change"] * cushing["change"] < 0
            ):
                notes.append(
                    _note(
                        "conflict",
                        "low",
                        f"Cushing ({_mb(cushing['change'])}) and total US commercial crude "
                        f"({_mb(crude['change'])}) moved in opposite directions. Cushing is a subset of the national "
                        "total, so stocks outside Cushing drove the national move.",
                        ["cushing", "crude"],
                    )
                )
            if crude["latest"]["value"] > 0:
                share = cushing["latest"]["value"] / crude["latest"]["value"] * 100
                notes.append(
                    _note(
                        "cushing_share",
                        "low",
                        f"Cushing holds {share:.1f}% of US commercial crude (same week, same unit).",
                        ["cushing", "crude"],
                        dict(share_pct=share),
                    )
                )
    # 4. Flow vs level: a draw while still high for the season (or a build while low) is mixed evidence.
    for m in weekly:
        c = m["classification"]
        if (
            c["level"] == "high_for_season"
            and c["change"] == "draw"
            or c["level"] == "low_for_season"
            and c["change"] == "build"
        ):
            notes.append(
                _note(
                    "flow_vs_level",
                    "low",
                    f"{m['label']}: {c['change']} while the level is "
                    f"{c['level'].replace('_', ' ')} ({c['level_percentile']:.0f}th percentile). The flow and the level point "
                    "in different directions.",
                    [m["id"]],
                )
            )
    return notes


# Tightness -------------------------------------------------------------------------------------------------------
TIGHTNESS_WEIGHTS = {
    "crude": 1.0,
    "cushing": 0.8,
    "gasoline": 0.6,
    "distillate": 0.6,
    "oecd": 0.8,
}
SIGNAL_WEIGHTS = {"level": 1.0, "trend": 1.0, "week": 0.5}
CAVEAT = (
    "Inventory evidence describes the physical balance only. Prices also reflect expectations, positioning, "
    "supply risk and macro conditions, so tightening inventories do not by themselves imply higher prices."
)


def methodology(thresholds):
    """How the tightness reading is built and how its numbers were chosen."""
    return dict(
        id="inventory_tightness",
        layer="interpretation",
        calibration="editorial",
        scope="US weekly commercial crude, Cushing, gasoline, distillate (EIA WPSR) and OECD commercial stocks (STEO)",
        horizon="latest WPSR week, 4-week trend and seasonal level",
        window="latest week and 4-week trend vs same season",
        thresholds=[
            f"level percentile <= {thresholds['level_low_pct']} tightening, >= {thresholds['level_high_pct']} loosening",
            "trend and latest-week z <= -1 tightening, >= +1 loosening",
            "outcome: >= 3 usable signals; 2x the opposing weight and a margin >= 1.5",
        ],
        weights=dict(metrics=TIGHTNESS_WEIGHTS, signals=SIGNAL_WEIGHTS),
        note="Weights and thresholds are editorial choices, not fitted to prices or validated against outcomes.",
        documentation="docs/oil-research.md",
    )


def tightness(by_id, th):
    signals = []
    for mid, weight in TIGHTNESS_WEIGHTS.items():
        m = by_id.get(mid)
        if not m:
            continue
        if not m.get("available"):
            signals.append(
                dict(
                    id=f"{mid}:level",
                    metric=mid,
                    label=f"{mid}: no data",
                    direction="unknown",
                    weight=0,
                    explanation=m.get("reason") or "unavailable",
                )
            )
            continue
        stale = m["freshness"]["status"] == "stale"
        c = m["classification"]
        lv = m["seasonal_level"]
        lag = f" (period {m['latest']['period']})"
        parts = []
        parts.append(
            (
                "level",
                level_direction(c["level_percentile"], th),
                f"Level at the {c['level_percentile']:.0f}th same-season percentile"
                + (
                    f", {lv['deviation_pct']:+.1f}% vs the {lv['years']}-year seasonal average"
                    if lv.get("available") and lv.get("deviation_pct") is not None
                    else ""
                )
                if c["level_percentile"] is not None
                else m["percentile"].get("reason", "percentile unavailable"),
            )
        )
        t = m["trend"]
        parts.append(
            (
                "trend",
                balance_direction(t.get("z"), th),
                f"{t['periods']}-period change {_fmt(t.get('change'), m['unit'])} vs seasonal norm {_fmt(t.get('norm'), m['unit'])}"
                + (f" (z {t['z']:+.1f})" if t.get("z") is not None else "")
                if t.get("available")
                else t.get("reason", "trend unavailable"),
            )
        )
        if m["frequency"] == "weekly":
            sc = m["seasonal_change"]
            parts.append(
                (
                    "week",
                    balance_direction(sc.get("z"), th),
                    f"Latest week {_fmt(m['change'], m['unit'])} vs seasonal norm {_fmt(sc.get('norm'), m['unit'])}"
                    + (f" (z {sc['z']:+.1f})" if sc.get("z") is not None else "")
                    if sc.get("available")
                    else sc.get("reason", "change unavailable"),
                )
            )
        for kind, direction, text in parts:
            if stale and direction != "unknown":
                text += f". Stale{lag}: not counted."
                direction = "unknown"
            signals.append(
                dict(
                    id=f"{mid}:{kind}",
                    metric=mid,
                    kind=kind,
                    label=f"{m['label']} · {kind}",
                    direction=direction,
                    weight=weight * SIGNAL_WEIGHTS[kind]
                    if direction != "unknown"
                    else 0,
                    explanation=text,
                    period=m["latest"]["period"],
                    link=m.get("link"),
                )
            )
    tight = sum(s["weight"] for s in signals if s["direction"] == "tightening")
    loose = sum(s["weight"] for s in signals if s["direction"] == "loosening")
    known = [s for s in signals if s["direction"] != "unknown"]
    if len(known) < 3:
        outcome, why = (
            "unknown",
            f"{len(known)} usable signals; at least 3 are required.",
        )
    elif tight + loose < 1.5:
        outcome, why = "neutral", "Most signals are within their seasonal norms."
    elif tight >= 2 * loose and tight - loose >= 1.5:
        outcome, why = (
            "tightening",
            "Tightening evidence outweighs loosening by at least 2:1.",
        )
    elif loose >= 2 * tight and loose - tight >= 1.5:
        outcome, why = (
            "loosening",
            "Loosening evidence outweighs tightening by at least 2:1.",
        )
    else:
        outcome, why = (
            "mixed",
            "Tightening and loosening evidence are both material; no 2:1 majority.",
        )
    return dict(
        outcome=outcome,
        explanation=why,
        weights=dict(tightening=round(tight, 2), loosening=round(loose, 2)),
        counts={
            k: sum(1 for s in signals if s["direction"] == k)
            for k in ("tightening", "loosening", "neutral", "unknown")
        },
        signals=signals,
        caveat=CAVEAT,
        rule="Weights: crude 1.0, Cushing 0.8, gasoline 0.6, distillate 0.6, OECD 0.8; per signal level 1, trend 1, "
        "latest week 0.5. Stale or unavailable signals count as unknown and carry no weight.",
    )


def _fmt(x, unit):
    if x is None:
        return "n/a"
    if unit == "kb":
        return _mb(x)
    return f"{x:+,.1f} {unit}"


# Flows and the crude balance ---------------------------------------------------------------------------------------
def flow_summary(flow, data, cfg, window, now):
    s = seasonal(data, cfg)
    base = dict(
        id=flow["id"],
        label=flow["label"],
        effect=flow["effect"],
        link=flow.get("link"),
        unit=data.unit,
        source_series_id=data.source_series_id,
        series_key=data.key,
        source_url=data.source_url,
        title=data.title,
    )
    if not s.points:
        return dict(base, available=False, reason="no stored observations")
    i = len(s.points) - 1
    d, value = s.dates[i], s.values[i]
    p = s.previous(i)
    avg4 = _avg(s, i, 4)
    seasonal4 = [x for x in (_avg_at(s, d, k, 4) for k in range(1, window + 1))]
    seasonal4_ok = all(x is not None for x in seasonal4)
    level = s.seasonal_level(d, value, window)
    pct = s.seasonal_percentile(d, value, window)
    return dict(
        base,
        available=True,
        period=d.isoformat(),
        value=value,
        change=value - s.values[p] if p is not None else None,
        avg4=avg4,
        seasonal_avg4=mean(seasonal4) if seasonal4_ok else None,
        avg4_vs_season=(avg4 - mean(seasonal4))
        if seasonal4_ok and avg4 is not None
        else None,
        seasonal_average=level.get("average"),
        percentile=pct.get("percentile"),
        percentile_basis=pct.get("basis"),
        freshness=freshness(data, now),
    )


def _avg(s, i, n):
    vals = [s.values[i]]
    d = s.dates[i]
    for k in range(1, n):
        j = s.index.get(s.back(d, k))
        if j is None:
            return None
        vals.append(s.values[j])
    return mean(vals)


def _avg_at(s, d, years, n):
    i = s.find(shift_year(d, years))
    return None if i is None else _avg(s, i, n)


def crude_balance(series, cfg):
    """Weekly identity: change in total crude stocks (incl. SPR) vs (production + imports − exports − refinery
    input) × 7 days. The residual is EIA's adjustment, transfers to crude supply and rounding."""
    spec = cfg["crude_balance"]
    total = weekly_series(series.get("total_crude"), "kb")
    flows = {
        k: weekly_series(series.get(k), "kb/d")
        for k in spec["inflows"] + spec["outflows"]
    }
    if (
        not total
        or not total.points
        or any(v is None or not v.points for v in flows.values())
    ):
        return dict(available=False, reason="a required weekly series is missing")
    by = {k: {p.period: p.value for p in v.points} for k, v in flows.items()}
    stocks = {p.period: p.value for p in total.points}

    def levels(key):
        data = weekly_series(series.get(key), "kb")
        return {p.period: p.value for p in data.points} if data else {}

    commercial, spr = levels("crude"), levels("spr")
    periods = sorted(stocks)
    rows = []
    for a, b in zip(periods, periods[1:]):
        if (date.fromisoformat(b) - date.fromisoformat(a)).days != 7 or any(
            b not in v for v in by.values()
        ):
            continue
        implied = 7 * (
            sum(by[k][b] for k in spec["inflows"])
            - sum(by[k][b] for k in spec["outflows"])
        )
        actual = stocks[b] - stocks[a]
        rows.append(
            dict(
                period=b,
                actual=actual,
                implied=implied,
                residual=actual - implied,
                commercial_change=commercial[b] - commercial[a]
                if a in commercial and b in commercial
                else None,
                spr_change=spr[b] - spr[a] if a in spr and b in spr else None,
                **{k: by[k][b] for k in by},
            )
        )
    if not rows:
        return dict(
            available=False, reason="no consecutive weeks with all flows reported"
        )
    latest = rows[-1]
    end = date.fromisoformat(latest["period"])
    residuals = {date.fromisoformat(r["period"]): r["residual"] for r in rows}
    history = [residuals.get(end - timedelta(weeks=k)) for k in range(1, 53)]
    if None in history:
        history = []
    sd = stdev(history) if history else None
    return dict(
        available=True,
        unit="kb",
        latest=latest,
        recent=rows[-8:],
        residual_mean_52w=mean(history) if history else None,
        residual_std_52w=sd,
        residual_z=(latest["residual"] - mean(history)) / sd if sd else None,
        formula="residual = Δ total crude stocks incl. SPR − 7 × (production + imports − exports − refiner net crude input)",
        note="Flows do not separate commercial from SPR barrels, so the identity uses total crude stocks. "
        "A large residual means stocks moved more (or less) than reported flows explain; weekly production "
        "is a model estimate, so part of the residual is estimation error.",
    )


def as_of_label(now):
    return now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

"""Deterministic supply, demand and balance calculations.

Every function takes stored values and returns plain dictionaries. STEO petroleum flows are validated and converted to
thousand barrels per day (kb/d) on the way in. A change is always computed inside one source release,
never across two releases or two sources. Nothing is forecast here; STEO forecast months are EIA's and are labelled.
"""

from calendar import monthrange
from statistics import median

from backend.collectors.steo.units import flow_points, demand_period
from backend.common.stats import midpoint_percentile

from backend.markets.energy.countries import country as country_info

KBD = 1000.0  # mb/d -> kb/d
MIN_SAMPLE = 12

CAVEAT = (
    "Supply minus demand is an implied stock change, not measured world inventories. Recent STEO months are EIA "
    "estimates that are routinely revised by more than many monthly moves; the uncertainty shown is the typical "
    "size of those revisions in the stored archive, not a statistical confidence interval."
)


# Periods ------------------------------------------------------------------------------------------------------------
def month_index(period):
    return int(period[:4]) * 12 + int(period[5:7]) - 1


def add_months(period, n):
    t = month_index(period) + n
    return f"{t // 12:04d}-{t % 12 + 1:02d}"


def days_in(period):
    return monthrange(int(period[:4]), int(period[5:7]))[1]


def magnitude_percentile(sample, x):
    """Midpoint percentile of |x| among the absolute sample magnitudes."""
    value = midpoint_percentile(
        abs(x) if x is not None else None, [abs(s) for s in sample], MIN_SAMPLE
    )
    return _r(value)


def level_percentile(sample, x):
    return _r(midpoint_percentile(x, sample, MIN_SAMPLE))


def _r(x, digits=1):
    return None if x is None else round(x, digits)


# STEO release access ---------------------------------------------------------------------------------------------------
class Release:
    """One STEO release with values in kb/d. ``history_end`` is the last month EIA reports as history."""

    def __init__(self, raw):
        self.raw = raw
        self.vintage, self.released = raw["vintage"], raw["released"]
        self.points = {}
        for code, points in raw["curves"].items():
            meta = raw["series"].get(code, {})
            if code == "pasc_oecd_t3":
                # This code was also used for net withdrawals in older editions.
                if meta.get("unit") != "million bbl":
                    continue
                validated = points
            else:
                validated = flow_points(points, meta, "kb/d", include_previous=True)
            if validated:
                self.points[code] = {point["period"]: point for point in validated}
        self.history_end = self.latest_historical("papr_world")

    def latest_historical(self, code):
        return max(
            (
                p
                for p, v in self.points.get(code, {}).items()
                if v["status"] == "historical"
            ),
            default=None,
        )

    def historical_value(self, code, period):
        if self.status(code, period) == "historical":
            return self.value(code, period)
        return None

    def has(self, code):
        return code in self.points

    def value(self, code, period):
        p = self.points.get(code, {}).get(period)
        return None if p is None else p["value"]

    def previous(self, code, period):
        p = self.points.get(code, {}).get(period)
        if p is None or p.get("previous") is None:
            return None
        return p["previous"]

    def status(self, code, period):
        p = self.points.get(code, {}).get(period)
        return None if p is None else p["status"]

    def history(self, code):
        return {
            p: v["value"]
            for p, v in self.points.get(code, {}).items()
            if v["status"] == "historical"
        }

    def lag(self, period):
        return month_index(self.vintage) - month_index(period)

    def label(self, code):
        return (self.raw["series"].get(code) or {}).get("label") or code


# World history stitched across releases --------------------------------------------------------------------------------
def _world_rates(edition, code):
    points = [
        {"period": period, "value": value}
        for period, value in (edition.get(code) or {}).items()
    ]
    meta = {
        "unit": edition.get(f"{code}_unit"),
        "frequency": edition.get(f"{code}_frequency"),
        "context": edition.get(f"{code}_context"),
    }
    return {p["period"]: p["value"] for p in flow_points(points, meta, "kb/d")}


def stitched_world(world_history, code):
    """{period: {value, mom, yoy, vintage}}: each month from the newest release that reports it as history.

    The month-on-month and year-on-year changes come from that same release, so no change spans two vintages."""
    out = {}
    for release in reversed(sorted(world_history, key=lambda r: r["vintage"])):
        values = _world_rates(release, code)
        for period, value in values.items():
            if period in out:
                continue
            prior, year_ago = (
                values.get(add_months(period, -1)),
                values.get(add_months(period, -12)),
            )
            out[period] = dict(
                value=value,
                vintage=release["vintage"],
                edition=release.get("file"),
                mom=value - prior if prior is not None else None,
                yoy=value - year_ago if year_ago is not None else None,
            )
    return out


def world_summary(kind, release, stitched, cfg):
    """Latest reported month of world supply or demand with changes, range, significance and seasonal norm."""
    th = cfg["thresholds"]
    code = cfg["steo"]["world_supply" if kind == "supply" else "world_demand"]
    end = release.latest_historical(code)
    if end is None:
        return dict(
            available=False,
            reason=f"{code} has no reported history in STEO {release.vintage}",
        )
    value = release.historical_value(code, end)
    prev, year_ago = (
        release.historical_value(code, add_months(end, -1)),
        release.historical_value(code, add_months(end, -12)),
    )
    mom = value - prev if prev is not None else None
    yoy = value - year_ago if year_ago is not None else None
    first = add_months(end, -12 * th["history_years"])
    window = {p: s for p, s in stitched.items() if first <= p < end}
    levels = [s["value"] for s in window.values()]
    moms = [s["mom"] for s in window.values() if s["mom"] is not None]
    yoys = [s["yoy"] for s in window.values() if s["yoy"] is not None]
    calendar = [
        s["mom"]
        for p, s in stitched.items()
        if p[5:7] == end[5:7]
        and add_months(end, -12 * th["seasonal_years"]) <= p < end
        and s["mom"] is not None
    ]
    norm = median(calendar) if len(calendar) >= th["seasonal_years"] else None
    return dict(
        available=True,
        kind=kind,
        code=code,
        label=release.label(code),
        period=end,
        value=_r(value),
        previous=dict(period=add_months(end, -1), value=_r(prev)),
        mom=_r(mom),
        yoy=_r(yoy),
        yoy_pct=_r(yoy / year_ago * 100, 2) if yoy is not None and year_ago else None,
        lag_months=release.lag(end),
        recent_estimate=release.lag(end) <= 2,
        range=dict(
            years=th["history_years"],
            start=min(window) if window else None,
            minimum=_r(min(levels)) if levels else None,
            maximum=_r(max(levels)) if levels else None,
            percentile=level_percentile(levels, value),
            n=len(levels),
        ),
        mom_percentile=magnitude_percentile(moms, mom),
        yoy_percentile=magnitude_percentile(yoys, yoy),
        seasonal=dict(
            norm=_r(norm),
            deviation=_r(mom - norm) if norm is not None and mom is not None else None,
            years=len(calendar),
            basis=f"Median {end[5:7]}-month change of the prior {th['seasonal_years']} years (each from one release)"
            if norm is not None
            else f"Fewer than {th['seasonal_years']} prior same-month changes in the archive",
        ),
        source=f"EIA STEO {release.vintage}",
        released=release.released,
        history=_vintages(window),
    )


def _vintages(window):
    used = sorted({s["vintage"] for s in window.values()})
    return dict(
        releases=len(used),
        oldest=used[0] if used else None,
        newest=used[-1] if used else None,
        note="Range and significance use world totals stitched from archived releases: each month from the newest "
        "release reporting it, each change from a single release.",
    )


# Components -----------------------------------------------------------------------------------------------------------
def _check(total, parts, tolerance):
    return (
        total is not None
        and all(p is not None for p in parts)
        and abs(total - sum(parts)) <= tolerance
    )


def supply_components(release, cfg, periods):
    """Non-overlapping components of world supply that add up to papr_world in this release.

    OPEC members are itemized when they reconcile to the OPEC total; each non-OPEC region is its itemized countries plus
    an 'other' remainder. Returns (components, warnings); each component carries {period: value}."""
    steo, tol = cfg["steo"], cfg["thresholds"]["reconcile_tolerance_kbd"]
    world = steo["world_supply"]
    by_region = {}
    for p in steo["producers"]:
        by_region.setdefault(p["region"], []).append(p)
    comps, warnings = [], []
    for region in steo["supply_regions"]:
        members = [
            p for p in by_region.get(region["id"], []) if release.has(p["liquids"])
        ]
        totals = {t: release.historical_value(region["code"], t) for t in periods}
        if any(v is None for v in totals.values()):
            warnings.append(
                f"{region['label']}: total {region['code']} missing in STEO {release.vintage}; region not decomposed."
            )
            continue
        values = {
            p["iso2"]: {t: release.historical_value(p["liquids"], t) for t in periods}
            for p in members
        }
        if region["id"] == "opec":
            if (
                all(
                    _check(totals[t], [values[p["iso2"]][t] for p in members], tol)
                    for t in periods
                )
                and members
            ):
                comps += [_comp(p, values[p["iso2"]]) for p in members]
            else:
                warnings.append(
                    f"OPEC members in the configuration do not add up to the OPEC total in STEO {release.vintage} "
                    "(membership changed); OPEC is shown as one block."
                )
                comps.append(
                    dict(
                        id="opec",
                        label="OPEC (not itemized)",
                        kind="aggregate",
                        region="opec",
                        values=totals,
                    )
                )
            continue
        rest = {
            t: totals[t] - sum(values[p["iso2"]][t] or 0 for p in members)
            for t in periods
        }
        if any(rest[t] < -tol for t in periods) or any(
            values[p["iso2"]][t] is None for p in members for t in periods
        ):
            warnings.append(
                f"{region['label']}: itemized countries exceed or miss the regional total; region shown as one block."
            )
            comps.append(
                dict(
                    id=region["id"],
                    label=region["label"],
                    kind="aggregate",
                    region=region["id"],
                    values=totals,
                )
            )
            continue
        comps += [_comp(p, values[p["iso2"]]) for p in members]
        comps.append(
            dict(
                id=f"other:{region['id']}",
                label=f"Other {region['label'].replace(' (non-OPEC)', '')}",
                kind="other",
                region=region["id"],
                values=rest,
            )
        )
    covered = {t: sum(c["values"][t] for c in comps) for t in periods}
    gaps = {}
    for t in periods:
        world_val = release.historical_value(world, t)
        if world_val is None:
            warnings.append(
                f"World supply ({world}) missing in STEO {release.vintage} for {t}."
            )
            gaps[t] = 0.0
            continue
        gap = world_val - covered[t]
        gaps[t] = gap
        if abs(gap) > tol:
            warnings.append(
                f"Components leave {gap:+.0f} kb/d of world supply unallocated in {t}."
            )
    if any(abs(g) > 0.5 for g in gaps.values()):
        comps.append(
            dict(
                id="unallocated",
                label="Unallocated (rounding / regions missing)",
                kind="other",
                region=None,
                values=gaps,
            )
        )
    return comps, warnings


def _comp(p, values):
    return dict(
        id=p["iso2"],
        label=p["name"],
        kind="country",
        iso2=p["iso2"],
        region=p["region"],
        opec=p["opec"],
        opecplus=p.get("opecplus"),
        values=values,
    )


def demand_components(release, cfg, periods):
    """Table 3a consumption parts, with the four separately published countries split out of their part."""
    dc, tol = (
        cfg["steo"]["demand_components"],
        cfg["thresholds"]["reconcile_tolerance_kbd"],
    )
    comps, warnings = [], []
    for part in dc["parts"]:
        total = {t: release.historical_value(part["code"], t) for t in periods}
        if any(v is None for v in total.values()):
            warnings.append(
                f"{part['label']}: {part['code']} missing in STEO {release.vintage}."
            )
            continue
        split = part.get("split")
        country = (
            {t: release.historical_value(split["code"], t) for t in periods}
            if split
            else None
        )
        if (
            split
            and all(v is not None for v in country.values())
            and all(total[t] - country[t] >= -tol for t in periods)
        ):
            comps.append(
                dict(
                    id=split["id"],
                    label=split["label"],
                    kind="country",
                    bloc=part["bloc"],
                    values=country,
                )
            )
            comps.append(
                dict(
                    id=part["id"],
                    label=f"{part['label']} excl. {split['label']}",
                    kind="other",
                    bloc=part["bloc"],
                    values={t: total[t] - country[t] for t in periods},
                )
            )
        else:
            comps.append(
                dict(
                    id=part["id"],
                    label=part["label"],
                    kind="aggregate",
                    bloc=part["bloc"],
                    values=total,
                )
            )
    world = cfg["steo"]["world_demand"]
    gaps = {}
    for t in periods:
        world_val = release.historical_value(world, t)
        if world_val is None:
            warnings.append(
                f"World demand ({world}) missing in STEO {release.vintage} for {t}."
            )
            gaps[t] = 0.0
            continue
        g = world_val - sum(c["values"][t] for c in comps)
        gaps[t] = g
        if abs(g) > tol:
            warnings.append(
                f"Consumption parts leave {g:+.0f} kb/d of world demand unallocated in {t}."
            )
    if any(abs(g) > 0.5 for g in gaps.values()):
        comps.append(
            dict(
                id="unallocated",
                label="Unallocated (parts missing)",
                kind="other",
                bloc=None,
                values=gaps,
            )
        )
    return comps, warnings


def contributions(comps, start, end, total_change):
    rows = []
    for c in comps:
        a, b = c["values"].get(start), c["values"].get(end)
        change = b - a if a is not None and b is not None else None
        rows.append(
            dict(
                {k: v for k, v in c.items() if k != "values"},
                start=_r(a),
                end=_r(b),
                change=_r(change),
                share=_r(change / total_change * 100)
                if change is not None and total_change and abs(total_change) >= 1
                else None,
            )
        )
    return rows


def waterfall(kind, release, cfg, basis):
    """Start, itemized positive and negative changes, grouped remainders, end. Steps add up to the end exactly."""
    code = cfg["steo"]["world_supply" if kind == "supply" else "world_demand"]
    end = release.latest_historical(code)
    if end is None:
        return dict(
            available=False,
            reason=f"{code} has no reported history in STEO {release.vintage}",
        )
    start = add_months(end, -1 if basis == "mom" else -12)
    a, b = release.historical_value(code, start), release.historical_value(code, end)
    if a is None:
        return dict(
            available=False,
            reason=f"{code} has no reported value for {start} in STEO {release.vintage}",
        )
    builder = supply_components if kind == "supply" else demand_components
    comps, warnings = builder(release, cfg, [start, end])
    rows = [
        r for r in contributions(comps, start, end, b - a) if r["change"] is not None
    ]
    top = cfg["thresholds"]["top_contributors"]
    ups = sorted([r for r in rows if r["change"] > 0], key=lambda r: -r["change"])
    downs = sorted([r for r in rows if r["change"] < 0], key=lambda r: r["change"])
    steps = [dict(id="start", label=f"{start}", type="total", value=_r(a))]
    for group, sign, word in ((ups, 1, "increases"), (downs, -1, "decreases")):
        for r in group[:top]:
            steps.append(
                dict(
                    id=r["id"],
                    label=r["label"],
                    type="increase" if sign > 0 else "decrease",
                    value=r["change"],
                    kind=r["kind"],
                    share=r["share"],
                )
            )
        rest = group[top:]
        if rest:
            total = sum(r["change"] for r in rest)
            steps.append(
                dict(
                    id=f"rest_{word}",
                    label=f"{len(rest)} other {word}",
                    type="increase" if sign > 0 else "decrease",
                    value=_r(total),
                    kind="grouped",
                    share=_r(total / (b - a) * 100) if abs(b - a) >= 1 else None,
                    members=[r["label"] for r in rest],
                )
            )
    steps.append(dict(id="end", label=f"{end}", type="total", value=_r(b)))
    return dict(
        available=True,
        kind=kind,
        basis=basis,
        start=start,
        end=end,
        start_value=_r(a),
        end_value=_r(b),
        change=_r(b - a),
        gross_increases=_r(sum(r["change"] for r in ups)),
        gross_decreases=_r(sum(r["change"] for r in downs)),
        steps=steps,
        warnings=warnings,
        source=f"EIA STEO {release.vintage}",
        note="Every step is a published STEO series or a remainder computed inside the same release, so the steps close exactly.",
    )


def blocks(release, cfg, kind):
    """Region / bloc table for supply or demand with m/m and y/y changes."""
    if kind == "supply":
        items = [
            dict(id=g["id"], label=g["label"], code=g["code"])
            for g in cfg["steo"]["supply_regions"]
        ]
        world = cfg["steo"]["world_supply"]
    else:
        dc = cfg["steo"]["demand_components"]
        items = [
            dict(id="oecd", label="OECD", code=dc["oecd"]),
            dict(id="non_oecd", label="Non-OECD", code=dc["non_oecd"]),
        ]
        items += [
            dict(id=r["id"], label=r["label"], code=r["code"]) for r in dc["regions"]
        ]
        world = cfg["steo"]["world_demand"]
    end = release.latest_historical(world)
    if end is None:
        return []
    w = {
        t: release.historical_value(world, t)
        for t in (end, add_months(end, -1), add_months(end, -12))
    }
    out = []
    for item in items:
        if not release.has(item["code"]):
            continue
        v = {t: release.historical_value(item["code"], t) for t in w}
        mom = (
            v[end] - v[add_months(end, -1)]
            if None not in (v[end], v[add_months(end, -1)])
            else None
        )
        yoy = (
            v[end] - v[add_months(end, -12)]
            if None not in (v[end], v[add_months(end, -12)])
            else None
        )
        wm = (
            w[end] - w[add_months(end, -1)]
            if None not in (w[end], w[add_months(end, -1)])
            else None
        )
        wy = (
            w[end] - w[add_months(end, -12)]
            if None not in (w[end], w[add_months(end, -12)])
            else None
        )
        out.append(
            dict(
                item,
                period=end if v[end] is not None else None,
                value=_r(v[end]),
                mom=_r(mom),
                yoy=_r(yoy),
                mom_share=_r(mom / wm * 100)
                if mom is not None and wm and abs(wm) >= 1
                else None,
                yoy_share=_r(yoy / wy * 100)
                if yoy is not None and wy and abs(wy) >= 1
                else None,
            )
        )
    return out


# Groups and OPEC+ --------------------------------------------------------------------------------------------------------
def groups(release, cfg):
    """OPEC / non-OPEC / OPEC+ rows from the release, with membership checks against the published totals."""
    steo, tol = cfg["steo"], cfg["thresholds"]["reconcile_tolerance_kbd"]
    end = release.history_end
    world_mom = _change(release, steo["world_supply"], end, 1)
    world_yoy = _change(release, steo["world_supply"], end, 12)
    rows, warnings = [], []
    for g in steo["groups"]:
        if not release.has(g["code"]):
            continue
        mom, yoy = (
            _change(release, g["code"], end, 1),
            _change(release, g["code"], end, 12),
        )
        rows.append(
            dict(
                id=g["id"],
                label=g["label"],
                code=g["code"],
                note=g.get("note"),
                value=_r(release.historical_value(g["code"], end)),
                mom=_r(mom),
                yoy=_r(yoy),
                mom_share=_share(mom, world_mom),
                yoy_share=_share(yoy, world_yoy),
            )
        )
    producers = steo["producers"]
    subject = [p for p in producers if p.get("opecplus") == "subject"]
    other = [p for p in producers if p.get("opecplus") == "other"]
    checks = dict(
        opecplus_opec=("papr_opecplus_opec", subject),
        opecplus_other=("papr_opecplus_other", other),
    )
    supported = {}
    for key, (code, members) in checks.items():
        total = release.historical_value(code, end)
        parts = [release.historical_value(p["liquids"], end) for p in members]
        supported[key] = _check(total, parts, tol) if release.has(code) else False
        if release.has(code) and not supported[key]:
            warnings.append(
                f"{key}: configured countries do not add up to {code} in STEO {release.vintage}; country attribution "
                "within this group is not shown."
            )
    return dict(
        rows=rows,
        warnings=warnings,
        classification_supported=supported,
        period=end,
        classification_note=release.raw["table_notes"].get("3ctab", [])[1:4],
    )


def _change(release, code, end, months):
    a, b = (
        release.historical_value(code, add_months(end, -months)),
        release.historical_value(code, end),
    )
    return b - a if a is not None and b is not None else None


def _share(x, total):
    return _r(x / total * 100) if x is not None and total and abs(total) >= 1 else None


def spare_capacity(release, cfg):
    steo = cfg["steo"]
    code, cap, crude = (
        steo["spare_capacity"],
        steo["opec_crude_capacity"],
        steo["opec_crude"],
    )
    end = release.history_end
    if not release.has(code) or release.historical_value(code, end) is None:
        return dict(
            available=False, reason=f"{code} not published in STEO {release.vintage}"
        )
    hist = release.history(code)
    return dict(
        available=True,
        period=end,
        value=_r(release.historical_value(code, end)),
        mom=_r(_change(release, code, end, 1)),
        yoy=_r(_change(release, code, end, 12)),
        capacity=_r(release.historical_value(cap, end)),
        crude=_r(release.historical_value(crude, end)),
        minimum=_r(min(hist.values())),
        maximum=_r(max(hist.values())),
        history_start=min(hist),
        source=f"EIA STEO {release.vintage} table 3d",
        label=release.label(code),
        note="EIA estimate of OPEC surplus crude production capacity (capacity that can be brought online within 30 days "
        "and sustained for 90). It is a model estimate, not an observed quantity, and OPEC publishes no capacity "
        "figure in the stored reports.",
    )


def opec_momr(report_bundle, cfg):
    """Secondary-source country production for the latest month of the newest MOMR, with direct-communication gaps."""
    report = report_bundle["report"]
    rows = [
        r
        for r in report.get("production", [])
        if r.get("quantity") == "crude_production"
    ]
    months = sorted({r["period"] for r in rows})
    if not months:
        return dict(available=False, reason="the MOMR holds no production rows")
    latest = months[-1]
    sec = {
        r["country"]: r
        for r in rows
        if r["basis"] == "secondary" and r["period"] == latest
    }
    direct = {
        r["country"]: r
        for r in report.get("production", [])
        if r["basis"] == "direct" and r["period"] == latest
    }
    totals = {k: sec.get(k) for k in ("Total OPEC", "Total Non-OPEC DoC", "Total DoC")}
    doc_change = (totals["Total DoC"] or {}).get("change")
    iso = {p.get("momr"): p["iso2"] for p in cfg["steo"]["producers"] if p.get("momr")}
    countries = []
    for name, r in sec.items():
        if name.startswith("Total"):
            continue
        d = direct.get(name)
        dval = d["value"] if d and d.get("quantity") == "crude_production" else None
        countries.append(
            dict(
                country=name,
                iso2=iso.get(name),
                opec_member=r.get("opec_member"),
                value=r["value"],
                change=r.get("change"),
                published_change=r.get("published_change"),
                share_of_doc_change=_share(r.get("change"), doc_change),
                direct=dval,
                direct_status="footnoted (excluded)"
                if d and d.get("quantity") == "footnoted_unclassified"
                else "not reported"
                if d is not None and dval is None
                else None
                if d is None
                else "reported",
                direct_minus_secondary=_r(dval - r["value"])
                if dval is not None and r["value"] is not None
                else None,
                target=r.get("target"),
                deviation=r.get("deviation"),
                target_status=r.get("target_status"),
            )
        )
    countries.sort(key=lambda c: -abs(c["change"] or 0))
    with_target = [
        c
        for c in countries
        if c["target_status"] == "net_required" and c["deviation"] is not None
    ]
    quotas = dict(
        available=bool(with_target),
        countries=len(with_target),
        reason=None
        if with_target
        else (
            "No net required production level is applicable to this report month in the prepared OPEC data. Target "
            "attachments must match reviewed transcriptions and are excluded when they cannot be verified; "
            "compliance is therefore not computed. See /opec for the target registry and its limitations."
        ),
        total_deviation=None,
        note="Deviation = secondary-source crude production minus the applicable net required level; compensation "
        "schedules are not included, so this is not an official conformity assessment.",
    )
    notes = [
        n["text"]
        for n in report.get("notes", [])
        if "supply to the market" in n.get("text", "")
        or "production was" in n.get("text", "")
    ]
    return dict(
        available=True,
        vintage=report["vintage"],
        released=report["released"],
        period=latest,
        months=months,
        totals={
            k: dict(value=v["value"], change=v.get("change")) if v else None
            for k, v in totals.items()
        },
        countries=countries,
        quotas=quotas,
        notes=notes[:2],
        url=report.get("url"),
        licensing=report_bundle.get("licensing"),
        unit="kb/d",
        definition="Crude oil excluding condensate. Secondary-source estimates and direct communications are separate series.",
    )


def production_vs_exports(jodi, cfg):
    """JODI crude production next to JODI crude exports for OPEC+ producers, same month, same reporter.

    A country whose latest common month is more than six months behind JODI's newest month is marked stale."""
    newest = max((max(v) for v in jodi.values() if v), default=None)
    out = []
    for p in cfg["steo"]["producers"]:
        if not p.get("opecplus") and not p.get("opec"):
            continue
        prod, exp = (
            jodi.get(("production", p["iso2"]), {}),
            jodi.get(("exports", p["iso2"]), {}),
        )
        common = sorted(set(prod) & set(exp))
        if not common:
            out.append(
                dict(
                    iso2=p["iso2"],
                    country=p["name"],
                    available=False,
                    reason="JODI holds no month with both crude production and crude exports for this country",
                )
            )
            continue
        m = common[-1]
        pv, ev = prod[m][0], exp[m][0]
        prev = add_months(m, -1)
        out.append(
            dict(
                iso2=p["iso2"],
                country=p["name"],
                available=True,
                period=m,
                production=_r(pv),
                exports=_r(ev),
                stale=newest is not None and month_index(newest) - month_index(m) > 6,
                export_share=_r(ev / pv * 100) if pv else None,
                production_change=_r(pv - prod[prev][0]) if prev in prod else None,
                exports_change=_r(ev - exp[prev][0]) if prev in exp else None,
            )
        )
    return out


# Balance ------------------------------------------------------------------------------------------------------------------
def revision_stats(world_history, release, cfg):
    """Median and 90th-percentile absolute revision of supply minus demand by publication lag.

    For each archived release at least ``revision_settled_months`` older than the selected one, a month reported at lag k
    is compared with the selected release's value (or, for older months, the newest release reporting it)."""
    th = cfg["thresholds"]
    ref_supply, ref_demand = (
        stitched_world(world_history, "papr_world"),
        stitched_world(world_history, "patc_world"),
    )
    newest = month_index(release.vintage)
    by_lag = {}
    sampled = set()
    for r in world_history:
        if r["vintage"] in sampled:
            continue
        sampled.add(r["vintage"])
        age = newest - month_index(r["vintage"])
        if (
            age < th["revision_settled_months"]
            or age > 12 * th["revision_window_years"]
        ):
            continue
        demand = _world_rates(r, "patc_world")
        for period, s in _world_rates(r, "papr_world").items():
            d = demand.get(period)
            lag = month_index(r["vintage"]) - month_index(period)
            if (
                d is None
                or not 1 <= lag <= 6
                or period not in ref_supply
                or period not in ref_demand
            ):
                continue
            if (
                ref_supply[period]["vintage"] != ref_demand[period]["vintage"]
                or ref_supply[period]["edition"] != ref_demand[period]["edition"]
            ):
                continue
            first = s - d
            final = ref_supply[period]["value"] - ref_demand[period]["value"]
            by_lag.setdefault(lag, []).append(abs(final - first))
    out = []
    for lag in sorted(by_lag):
        values = sorted(by_lag[lag])
        out.append(
            dict(
                lag=lag,
                n=len(values),
                median_abs=_r(median(values)),
                p90_abs=_r(
                    values[min(len(values) - 1, int(round(0.9 * (len(values) - 1))))]
                ),
            )
        )
    return out


def balance(release, cfg, revisions):
    th, steo = cfg["thresholds"], cfg["steo"]
    supply, demand = steo["world_supply"], steo["world_demand"]
    supply_points, demand_points = (
        release.points.get(supply, {}),
        release.points.get(demand, {}),
    )
    paired = sorted(supply_points.keys() & demand_points.keys())
    reported = [
        t
        for t in paired
        if release.status(supply, t) == release.status(demand, t) == "historical"
    ]
    end = reported[-1] if reported else None
    latest = max(
        (
            t
            for t in (
                release.latest_historical(supply),
                release.latest_historical(demand),
            )
            if t
        ),
        default=release.vintage,
    )
    start = add_months(end or latest, -max(th["balance_months"], 6) + 1)
    stop = add_months(latest, th["forecast_months"])
    sc = steo["stock_change"]
    by_lag = {r["lag"]: r for r in revisions}
    uncertainty_for = lambda lag: (
        by_lag.get(lag) or by_lag.get(max(by_lag)) if by_lag and lag >= 1 else None
    )
    rows = []
    for t in paired:
        if not start <= t <= stop:
            continue
        supply_status, demand_status = (
            release.status(supply, t),
            release.status(demand, t),
        )
        statuses = {supply_status, demand_status}
        if not statuses <= {"historical", "estimate_forecast"}:
            continue
        status = "reported" if statuses == {"historical"} else "forecast"
        s, d = release.value(supply, t), release.value(demand, t)
        ps, pd = release.previous(supply, t), release.previous(demand, t)
        previous_reported = (
            supply_points[t].get("previous_status")
            == demand_points[t].get("previous_status")
            == "historical"
        )
        lag = release.lag(t)
        u = uncertainty_for(lag) if status == "reported" and lag <= 6 else None
        withdrawals = {
            k: release.historical_value(code, t) if status == "reported" else None
            for k, code in sc.items()
        }
        oecd = (
            -(withdrawals["us"] + withdrawals["other_oecd"])
            if withdrawals["us"] is not None and withdrawals["other_oecd"] is not None
            else None
        )
        level, level_prev = (
            release.historical_value(steo["oecd_stocks"], t)
            if status == "reported"
            else None,
            release.historical_value(steo["oecd_stocks"], add_months(t, -1)),
        )
        stocks = (
            (level - level_prev) * 1000 / days_in(t)
            if level is not None and level_prev is not None
            else None
        )
        rows.append(
            dict(
                period=t,
                status=status,
                steo_status=supply_status,
                demand_status=demand_status,
                previous_reported=previous_reported,
                lag_months=lag,
                supply=_r(s),
                demand=_r(d),
                balance=_r(s - d),
                revision_vs_previous=_r((s - d) - (ps - pd))
                if ps is not None and pd is not None
                else None,
                uncertainty=u["median_abs"] if u else None,
                uncertainty_p90=u["p90_abs"] if u else None,
                reported_oecd_build=_r(oecd),
                residual_build=_r(-withdrawals["residual"])
                if withdrawals["residual"] is not None
                else None,
                oecd_stock_change=_r(stocks),
            )
        )
    reported_rows = {r["period"]: r for r in rows if r["status"] == "reported"}
    window = [add_months(end, offset) for offset in range(-5, 1)] if end else []
    if not window or any(t not in reported_rows for t in window):
        return dict(
            available=False,
            reason="the latest paired historical month has no six consecutive reported months of supply and demand",
            rows=rows,
        )
    prior3 = [reported_rows[t] for t in window[:3]]
    last3 = [reported_rows[t] for t in window[3:]]
    avg = lambda rs, k="balance": sum(r[k] for r in rs) / len(rs)

    def unc(rs):
        vals = [r["uncertainty"] for r in rs if r["uncertainty"] is not None]
        return sum(vals) / len(vals) if vals and len(vals) == len(rs) else None

    a3, p3, u3 = avg(last3), avg(prior3), unc(last3)
    delta = a3 - p3
    margin = max(th["direction_min_kbd"], u3 or 0)
    direction = (
        "tightening"
        if delta <= -margin
        else "loosening"
        if delta >= margin
        else "no_clear_direction"
    )
    state = (
        "deficit"
        if a3 < -(u3 or 0)
        else "surplus"
        if a3 > (u3 or 0)
        else "within_uncertainty"
    )
    oecd_rows = [r for r in last3 if r["reported_oecd_build"] is not None]
    oecd_avg = avg(oecd_rows, "reported_oecd_build") if len(oecd_rows) == 3 else None
    agreement = None
    if oecd_avg is not None:
        agreement = (
            "same_direction" if (oecd_avg < 0) == (a3 < 0) else "opposite_direction"
        )
    return dict(
        available=True,
        period=last3[-1]["period"],
        recent_estimate=last3[-1]["lag_months"] <= 2,
        rows=rows,
        avg3=_r(a3),
        prior_avg3=_r(p3),
        change=_r(delta),
        uncertainty_avg3=_r(u3),
        direction=direction,
        state=state,
        direction_margin=_r(margin),
        last3=[r["period"] for r in last3],
        prior3=[r["period"] for r in prior3],
        oecd_avg3=_r(oecd_avg),
        oecd_agreement=agreement,
        revisions=revisions,
        source=f"EIA STEO {release.vintage}",
        released=release.released,
        rule=(
            f"Direction compares the average implied balance of the last three reported months with the three before. It is "
            f"tightening (or loosening) only when the change exceeds the larger of {th['direction_min_kbd']} kb/d and the "
            "typical revision of those months; otherwise there is no clear direction."
        ),
        coverage=[
            "Supply and demand are EIA world totals from one STEO release (all countries; recent months are EIA estimates).",
            "OECD consumption is product supplied; non-OECD consumption is apparent consumption including refinery fuel and bunkers.",
            "Reported OECD stock change is EIA's US plus other-OECD total crude and other liquids inventory change from the same "
            'table. The residual ("other inventory draws and balance") holds non-OECD stocks, oil in transit and statistical '
            "discrepancy; it is not observed.",
            "OECD commercial stock change is the month-on-month change of EIA's reported OECD commercial stock level, converted "
            "with calendar days; it excludes government stocks.",
            "Forecast months are EIA's published forecast, shown for context and excluded from every reading here.",
        ],
        caveat=CAVEAT,
    )


# Country contributions -------------------------------------------------------------------------------------------------------
def steo_countries(release, cfg):
    end = release.history_end
    world = cfg["steo"]["world_supply"]
    wm, wy = _change(release, world, end, 1), _change(release, world, end, 12)
    out = []
    for p in cfg["steo"]["producers"]:
        code = p["liquids"]
        if not release.has(code) or release.historical_value(code, end) is None:
            continue
        hist = release.history(code)
        periods = sorted(hist)
        moms = [
            hist[b] - hist[a]
            for a, b in zip(periods, periods[1:])
            if b < end and month_index(b) - month_index(a) == 1
        ]
        mom, yoy = _change(release, code, end, 1), _change(release, code, end, 12)
        out.append(
            dict(
                iso2=p["iso2"],
                country=p["name"],
                region=p["region"],
                opec=p["opec"],
                opecplus=p.get("opecplus"),
                period=end,
                value=_r(release.historical_value(code, end)),
                mom=_r(mom),
                yoy=_r(yoy),
                mom_share=_share(mom, wm),
                yoy_share=_share(yoy, wy),
                percentile=magnitude_percentile(moms, mom),
                sample=len(moms),
                sample_start=periods[0] if periods else None,
                source=f"EIA STEO {release.vintage}",
                definition="Total petroleum and other liquids",
                lag_months=release.lag(end),
            )
        )
    return out


def eia_international_countries(series, values, world_id, cfg):
    """Country contributions on EIA International's complete country coverage, for its latest world month."""
    th = cfg["thresholds"]
    world = values.get(world_id) or {}
    if not world:
        return dict(
            available=False,
            reason="EIA International world aggregate not in the energy catalog",
        )
    end = max(world)
    wm = (
        world[end][0] - world[add_months(end, -1)][0]
        if add_months(end, -1) in world
        else None
    )
    wy = (
        world[end][0] - world[add_months(end, -12)][0]
        if add_months(end, -12) in world
        else None
    )
    first = add_months(end, -12 * th["history_years"])
    rows, total, total_prev = [], 0.0, 0.0
    for s in series:
        if not s["country"]:
            continue
        v = values.get(s["id"]) or {}
        if end not in v:
            continue
        cur, prev, ago = (
            v[end][0],
            v.get(add_months(end, -1)),
            v.get(add_months(end, -12)),
        )
        total += cur
        if prev is not None:
            total_prev += prev[0]
        periods = sorted(p for p in v if first <= p < end)
        moms = [
            v[b][0] - v[a][0]
            for a, b in zip(periods, periods[1:])
            if month_index(b) - month_index(a) == 1
        ]
        mom = cur - prev[0] if prev is not None else None
        yoy = cur - ago[0] if ago is not None else None
        if cur == 0 and not mom and not yoy:
            continue
        rows.append(
            dict(
                iso2=s["country"],
                country=_name(s["country"]),
                region=s["region"],
                series=s["source_series_id"],
                period=end,
                value=_r(cur),
                mom=_r(mom),
                yoy=_r(yoy),
                mom_share=_share(mom, wm),
                yoy_share=_share(yoy, wy),
                percentile=magnitude_percentile(moms, mom),
                sample=len(moms),
                recorded_at=v[end][1],
                source="EIA International",
            )
        )
    rows.sort(key=lambda r: -abs(r["mom"] or 0))
    return dict(
        available=True,
        period=end,
        world=_r(world[end][0]),
        world_mom=_r(wm),
        world_yoy=_r(wy),
        sum_of_countries=_r(total),
        unallocated=_r(world[end][0] - total),
        rows=rows,
        note="EIA publishes the world total separately. The difference from the sum of countries is shown, never "
        "distributed among countries.",
    )


def _name(iso2):
    try:
        return country_info(iso2)["display_name"]
    except (KeyError, ValueError):
        return iso2


# Source agreement ---------------------------------------------------------------------------------------------------------------
def world_supply_agreement(release, cfg, eia_world):
    """STEO world supply vs EIA International world total liquids for common months (same agency, different vintages)."""
    code = cfg["steo"]["world_supply"]
    rows = []
    for period in sorted(eia_world)[-12:]:
        s = release.historical_value(code, period)
        if s is None:
            continue
        e = eia_world[period][0]
        rows.append(
            dict(
                period=period,
                steo=_r(s),
                eia_international=_r(e),
                difference=_r(s - e),
                steo_status=release.status(code, period),
            )
        )
    return dict(
        available=bool(rows),
        rows=rows,
        comparability="same_definition",
        explanation=(
            'Both are EIA "total petroleum and other liquids". Differences come from timing: STEO is the newer '
            "vintage and revises recent months first; EIA International is updated later and less often."
        ),
        reason=None
        if rows
        else "no common month between the selected STEO release and EIA International",
    )


def world_demand_agreement(release, cfg, opec_bundle):
    """STEO quarterly average consumption next to OPEC world oil demand. Indicative only: definitions differ."""
    if not opec_bundle:
        return dict(available=False, reason="OPEC MOMR unavailable", rows=[])
    report = opec_bundle["report"]
    code = cfg["steo"]["world_demand"]
    opec = {
        f["period"]: f["value"]
        for f in report.get("forecasts", [])
        if f.get("definition") == "world_oil_demand"
        and f.get("region") == "Total World"
        and f.get("unit") == "mb/d"
        and f.get("value") is not None
    }
    rows = []
    rates = {
        m: p["value"]
        for m, p in release.points.get(code, {}).items()
        if p["status"] in ("historical", "estimate_forecast")
    }
    for period in sorted(opec):
        months, steo_avg = demand_period(rates, period)
        if steo_avg is None:
            continue
        statuses = {release.status(code, m) for m in months}
        rows.append(
            dict(
                period=period,
                steo=_r(steo_avg),
                opec=_r(opec[period] * KBD),
                difference=_r(steo_avg - opec[period] * KBD),
                steo_basis="reported"
                if statuses == {"historical"}
                else "includes forecast",
                opec_basis="OPEC estimate/forecast in MOMR " + report["vintage"],
            )
        )
    return dict(
        available=bool(rows),
        rows=rows,
        comparability="different_definitions",
        opec_vintage=report["vintage"],
        opec_sha256=report.get("sha256"),
        opec_publication=report.get("publication"),
        explanation=(
            "Not the same measure. EIA counts petroleum and other liquids consumption (OECD product supplied, "
            "non-OECD apparent consumption, including biofuels); OPEC world oil demand uses its own "
            "definitions and country balances. A persistent level gap is definitional; changes in the gap "
            "between reports are the informative part. Neither series is adjusted to the other."
        ),
        reason=None if rows else "no quarter covered by both reports",
    )


def crude_agreement(cfg, release, eia_crude, jodi, opec_bundle):
    """Country crude production across sources at the latest month the sources share, with each source's latest."""
    momr = {}
    if opec_bundle:
        for r in opec_bundle["report"].get("production", []):
            if r.get("quantity") == "crude_production" and r.get("value") is not None:
                momr[(r["basis"], r["country"], r["period"])] = r["value"]
    out = []
    for p in cfg["steo"]["producers"]:
        sources = {}
        sources["eia_international"] = {
            m: v[0] for m, v in (eia_crude.get(p["iso2"]) or {}).items()
        }
        if p.get("crude") and release.has(p["crude"]):
            sources["steo"] = release.history(p["crude"])
        if p.get("momr"):
            for basis in ("secondary", "direct"):
                sources[f"opec_{basis}"] = {
                    per: v
                    for (b, c, per), v in momr.items()
                    if b == basis and c == p["momr"]
                }
        sources["jodi"] = {
            m: v[0] for m, v in (jodi.get(("production", p["iso2"])) or {}).items()
        }
        sources = {k: v for k, v in sources.items() if v}
        if len(sources) < 2:
            continue
        months = sorted(set().union(*sources.values()))
        common = [m for m in months if sum(1 for v in sources.values() if m in v) >= 2]
        if not common:
            continue
        m = common[-1]
        at = {k: _r(v[m]) for k, v in sources.items() if m in v}
        spread = max(at.values()) - min(at.values())
        reference = max(at.values())
        out.append(
            dict(
                iso2=p["iso2"],
                country=p["name"],
                opec=p["opec"],
                period=m,
                values=at,
                latest={
                    k: dict(period=max(v), value=_r(v[max(v)]))
                    for k, v in sources.items()
                },
                spread=_r(spread),
                spread_pct=_r(spread / reference * 100) if reference else None,
                sources=len(at),
            )
        )
    out.sort(key=lambda r: -(r["spread"] or 0))
    return out


# Signals --------------------------------------------------------------------------------------------------------------------------
def score(change, percentile, cfg):
    th = cfg["thresholds"]
    if change is None:
        return None
    magnitude = min(abs(change) / th["magnitude_scale_kbd"], 1.0)
    return round(
        100 * magnitude * ((percentile if percentile is not None else 50.0) / 100.0), 1
    )


def tier(value, cfg):
    th = cfg["thresholds"]
    if value is None:
        return "low"
    return (
        "high"
        if value >= th["tier_high"]
        else "medium"
        if value >= th["tier_medium"]
        else "low"
    )


def signals(cfg, supply, demand, bal, steo_rows, eia_rows, spare, momr):
    """Ranked supply / demand changes. Effect: supply up loosens, demand up tightens, a falling balance tightens."""
    th = cfg["thresholds"]
    out = []

    def add(
        id_,
        title,
        change,
        percentile,
        effect,
        detail,
        period,
        source,
        link,
        kind,
        current=None,
        previous=None,
    ):
        s = score(change, percentile, cfg)
        out.append(
            dict(
                id=id_,
                title=title,
                change=_r(change),
                unit="kb/d",
                percentile=percentile,
                score=s,
                tier=tier(s, cfg),
                effect=effect,
                detail=detail,
                period=period,
                source=source,
                link=link,
                kind=kind,
                current=_r(current),
                previous=_r(previous),
            )
        )

    for label, w, sign in (("World supply", supply, -1), ("World demand", demand, 1)):
        if not w.get("available"):
            continue
        for basis, change, pct in (
            ("m/m", w["mom"], w["mom_percentile"]),
            ("y/y", w["yoy"], w["yoy_percentile"]),
        ):
            if change is None:
                continue
            effect = (
                "tightening"
                if change * sign > 0
                else "loosening"
                if change
                else "neutral"
            )
            add(
                f"{w['kind']}:{basis}",
                f"{label} {basis} {'+' if change > 0 else '−'}{abs(change):,.0f} kb/d",
                change,
                pct,
                effect,
                f"{w['period']}; {pct if pct is not None else '—'} percentile of {th['history_years']}-year {basis} moves"
                + ("; recent month is an EIA estimate" if w["recent_estimate"] else ""),
                w["period"],
                w["source"],
                "/supply-demand#" + w["kind"],
                w["kind"],
                w["value"],
                w["value"] - change,
            )
        if w["kind"] == "demand" and w["seasonal"]["deviation"] is not None:
            dev = w["seasonal"]["deviation"]
            add(
                "demand:seasonal",
                f"Demand {'above' if dev > 0 else 'below'} seasonal norm by {abs(dev):,.0f} kb/d",
                dev,
                None,
                "tightening" if dev > 0 else "loosening",
                w["seasonal"]["basis"],
                w["period"],
                w["source"],
                "/supply-demand#demand",
                "demand",
                w["mom"],
                w["seasonal"]["norm"],
            )
    if bal.get("available") and bal["direction"] != "no_clear_direction":
        add(
            "balance:direction",
            f"Implied balance {bal['direction']} ({bal['change']:+,.0f} kb/d, 3-month average)",
            bal["change"],
            None,
            bal["direction"],
            f"3-month average through {bal['period']} {bal['avg3']:+,.0f} kb/d vs {bal['prior_avg3']:+,.0f}; typical revision ±{bal['uncertainty_avg3'] or 0:,.0f}",
            bal["period"],
            bal["source"],
            "/supply-demand#balance",
            "balance",
            bal["avg3"],
            bal["prior_avg3"],
        )
    if bal.get("available"):
        recent = [
            r
            for r in bal["rows"]
            if r["period"] in bal["last3"]
            and r["previous_reported"]
            and r["revision_vs_previous"] is not None
        ]
        if len(recent) == 3:
            rev = sum(r["revision_vs_previous"] for r in recent) / len(recent)
            add(
                "balance:revision",
                f"STEO revised reported balance {rev:+,.0f} kb/d vs previous release",
                rev,
                None,
                "tightening" if rev < 0 else "loosening" if rev > 0 else "neutral",
                f"Average revision for {', '.join(r['period'] for r in recent)}",
                recent[-1]["period"],
                bal["source"],
                "/supply-demand#balance",
                "revision",
                sum(r["balance"] for r in recent) / len(recent),
                sum(r["balance"] - r["revision_vs_previous"] for r in recent)
                / len(recent),
            )
    for r in steo_rows:
        if r["mom"] is None or abs(r["mom"]) < th["country_min_change_kbd"]:
            continue
        if (
            r["percentile"] is not None
            and r["percentile"] < th["significant_percentile"]
        ):
            continue
        add(
            f"country:{r['iso2']}",
            f"{r['country']} production {r['mom']:+,.0f} kb/d m/m",
            r["mom"],
            r["percentile"],
            "tightening" if r["mom"] < 0 else "loosening",
            f"{r['period']}; {r['mom_share'] if r['mom_share'] is not None else '—'}% of world change; "
            f"{r['percentile'] if r['percentile'] is not None else '—'} percentile of its moves since {r['sample_start']}",
            r["period"],
            r["source"],
            f"/supply-demand?country={r['iso2']}",
            "country",
            r["value"],
            r["value"] - r["mom"],
        )
    if (
        spare.get("available")
        and spare["mom"] is not None
        and abs(spare["mom"]) >= th["country_min_change_kbd"]
    ):
        add(
            "spare",
            f"OPEC spare capacity {spare['mom']:+,.0f} kb/d m/m (EIA estimate)",
            spare["mom"],
            None,
            "tightening" if spare["mom"] < 0 else "loosening",
            f"{spare['value']:,.0f} kb/d in {spare['period']}",
            spare["period"],
            spare["source"],
            "/supply-demand#opec",
            "opec",
            spare["value"],
            spare["value"] - spare["mom"],
        )
    if momr and momr.get("available"):
        doc = momr["totals"].get("Total DoC") or {}
        if (
            doc.get("change") is not None
            and abs(doc["change"]) >= th["country_min_change_kbd"]
        ):
            add(
                "momr:doc",
                f"OPEC+ (DoC) crude {doc['change']:+,.0f} kb/d m/m (secondary sources)",
                doc["change"],
                None,
                "tightening" if doc["change"] < 0 else "loosening",
                f"MOMR {momr['vintage']}, {momr['period']}",
                momr["period"],
                f"OPEC MOMR {momr['vintage']}",
                "/supply-demand#opec",
                "opec",
                doc["value"],
                doc["value"] - doc["change"],
            )
    out.sort(key=lambda s: -(s["score"] or 0))
    return out


def methodology(thresholds):
    """How the balance direction and state are built and how their numbers were chosen."""
    return dict(
        id="sd_balance_direction",
        layer="interpretation",
        calibration="editorial",
        scope="World liquids supply minus consumption from one EIA STEO release (implied stock change, not observed stocks)",
        horizon="latest three months with paired reported STEO supply and demand",
        window="3-month average vs the prior 3 months, with six consecutive paired historical months",
        thresholds=[
            f"direction: |change| > max({thresholds['direction_min_kbd']} kb/d, typical revision of those months)",
            "state: deficit or surplus only when the 3-month average exceeds its typical revision",
            f"ranked signals: high >= {thresholds['tier_high']}, medium >= {thresholds['tier_medium']} "
            f"(score scale {thresholds['magnitude_scale_kbd']} kb/d)",
        ],
        weights=None,
        note="Direction (is the balance getting tighter?) and state (is it in deficit?) answer different questions and "
        "can legitimately differ. Thresholds are editorial; recent STEO months are EIA estimates.",
        documentation="docs/oil-research.md",
    )


def reading(supply, demand, bal, wf_supply, wf_demand):
    """One-paragraph explanation built only from the computed numbers above."""
    if not bal.get("available"):
        return dict(
            direction="unknown",
            state="unknown",
            text="The selected STEO release does not support a balance reading.",
        )
    words = dict(
        tightening="tightening",
        loosening="loosening",
        no_clear_direction="without a clear direction",
    )
    state = dict(
        deficit="a stock draw",
        surplus="a stock build",
        within_uncertainty="a balance within revision uncertainty",
    )
    parts = [
        f"Over {bal['last3'][0]} to {bal['last3'][-1]}, EIA's supply and demand imply {state[bal['state']]} averaging "
        f"{bal['avg3']:+,.0f} kb/d (typical revision ±{bal['uncertainty_avg3'] or 0:,.0f}), {words[bal['direction']]} "
        f"against the prior three months ({bal['change']:+,.0f} kb/d)."
    ]
    for wf, noun in ((wf_supply, "Supply"), (wf_demand, "Demand")):
        if not wf.get("available"):
            continue
        movers = [
            s
            for s in wf["steps"]
            if s["type"] != "total" and s.get("kind") != "grouped"
        ]
        movers.sort(key=lambda s: -abs(s["value"]))
        named = ", ".join(f"{s['label']} {s['value']:+,.0f}" for s in movers[:3])
        parts.append(
            f"{noun} {wf['change']:+,.0f} kb/d m/m in {wf['end']}"
            + (f", led by {named}." if named else ".")
        )
    if supply.get("recent_estimate"):
        parts.append(
            f"{supply['period']} is the first month EIA reports as history and is an estimate."
        )
    return dict(direction=bal["direction"], state=bal["state"], text=" ".join(parts))

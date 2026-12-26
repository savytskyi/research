"""Regional weekly product inventories: the tracked storage hubs (US, ARA, Singapore, Fujairah, Japan) plus China's
weekly commercial survey.

Config: config/inventory_intel.json ``regional_products``. Each region is either
``collected`` (panels, one native weekly series each) or ``not_collected`` (the official source, its licence, access
and free alternatives, and the native categories it would supply).

Rules that keep regions and categories honest:

- A panel is one stored weekly series, unchanged: no sums, no unit conversion, no interpolation. Its unit must match
  the region's unit and the catalog's unit, or the panel is unavailable.
- Categories come from a fixed taxonomy. A broad native category (Singapore light distillates = gasoline + naphtha +
  reformate; middle distillates = gasoil + jet) is its own category and is never shown as one of the narrower ones.
- ``compatibility`` decides what can sit side by side across regions: levels only for the same category, frequency and
  unit (kb is never compared with kt); seasonal position (percentile, distance from the range) for the same category
  and frequency. A monthly series never stands in for a weekly one.

Seasonal statistics reuse ``us_detail.chart_payload`` (aligned weeks, five prior calendar years, completed-year
percentile), so a US panel here shows the same numbers as the US Petroleum Inventory Detail charts. Added here: the
five-year low/high of the aligned week and the distance from each, the same week in each previous year with its own
w/w change, and the rank of the latest week among the aligned week of every stored year.

``weekly_summary`` is the cross-region weekly change table. It is a fixed basket of the collected hubs, never global
inventories: a basket total exists only for one category in one unit, when every collected member is fresh, reports a
week within ``summary.week_tolerance_days`` of the others, and no two members' storage scopes overlap. Otherwise the
category row lists the regions side by side with the reason there is no total.
"""

from datetime import date, timedelta

from .seasonal import SeasonalSeries, rank_percentile
from . import us_detail

COLLECTED, NOT_COLLECTED = "collected", "not_collected"


def validate(cfg):
    """Reject configurations that would mix categories, units or reporting scopes."""
    cats, units = cfg["categories"], cfg["units"]
    for name, cat in cats.items():
        for inner in cat.get("contains", []):
            if inner not in cats or cats[inner].get("contains"):
                raise ValueError(
                    f"category {name}: contains must list narrow categories, got {inner}"
                )
    seen = set()
    ids = {r["id"] for r in cfg["regions"]}
    for region in cfg["regions"]:
        rid = region["id"]
        for other in region.get("overlaps", []):
            if other not in ids or other == rid:
                raise ValueError(
                    f"{rid}: overlaps must name other configured regions, got {other}"
                )
        if region["status"] == COLLECTED and not isinstance(
            region.get("max_age_days"), int
        ):
            raise ValueError(
                f"{rid}: a collected region needs max_age_days (when its latest week counts as stale)"
            )
        if region["status"] not in (COLLECTED, NOT_COLLECTED):
            raise ValueError(f"{rid}: unknown status {region['status']}")
        if region["frequency"] != "weekly":
            raise ValueError(
                f"{rid}: weekly regions only; monthly stocks are not a weekly substitute"
            )
        if region["unit"] not in units:
            raise ValueError(f"{rid}: unknown unit {region['unit']}")
        panels = region.get("panels", [])
        if region["status"] == NOT_COLLECTED and panels:
            raise ValueError(f"{rid}: a region that is not collected has no panels")
        if region["status"] == COLLECTED and not panels:
            raise ValueError(f"{rid}: a collected region needs panels")
        categories = [p["category"] for p in panels] + list(
            region.get("native_categories", [])
        )
        for c in categories:
            if c not in cats:
                raise ValueError(f"{rid}: unknown category {c}")
        if len(set(categories)) != len(categories):
            raise ValueError(f"{rid}: a category appears twice")
        for p in panels:
            if p["id"] in seen:
                raise ValueError(f"duplicate panel id {p['id']}")
            seen.add(p["id"])
            if not isinstance(p.get("series_id"), str) or not p["series_id"]:
                raise ValueError(f"{p['id']}: a panel is exactly one native series")
        # A broad category and one of the narrow categories it contains would overlap within the region.
        for c in categories:
            overlap = set(cats[c].get("contains", [])) & set(categories)
            if overlap:
                raise ValueError(f"{rid}: {c} overlaps {', '.join(sorted(overlap))}")


def compatibility(a, b):
    """Two panels/categories as dicts with category, frequency, unit -> what may be compared side by side."""
    reasons = []
    if a["category"] != b["category"]:
        reasons.append(f"different categories ({a['category']} vs {b['category']})")
    if a["frequency"] != b["frequency"]:
        reasons.append(f"different frequencies ({a['frequency']} vs {b['frequency']})")
    seasonal = not reasons
    if a["unit"] != b["unit"]:
        reasons.append(
            f"different units ({a['unit']} vs {b['unit']}); no conversion is applied"
        )
    return dict(levels=not reasons, seasonal_position=seasonal, reasons=reasons)


def seasonal_extras(chart, points, cfg, seasonal_cfg):
    """Range distance, same week in previous years and all-history rank for an available chart payload."""
    latest = chart["latest"]
    year = int(latest["period"][:4])
    row = next(
        r
        for r in reversed(chart["rows"])
        if r["periods"].get(str(year)) == latest["period"]
    )
    low, high = row.get("average_min"), row.get("average_max")
    value = latest["value"]
    position = None
    if low is not None and high is not None:
        position = "below" if value < low else "above" if value > high else "within"
    s = SeasonalSeries(
        points,
        "weekly",
        tolerance_days=seasonal_cfg["align_tolerance_days"],
        neighbour_weeks=seasonal_cfg["percentile_neighbour_weeks"],
    )
    same_week = []
    for k in range(1, cfg["same_week_years"] + 1):
        y = str(year - k)
        period = row["periods"].get(y)
        if period is None:
            same_week.append(
                dict(
                    year=year - k, period=None, value=None, change=None, difference=None
                )
            )
            continue
        same_week.append(
            dict(
                year=year - k,
                period=period,
                value=row["values"][y],
                # That year's own w/w change into the aligned week (None without the exact prior week).
                change=s.change(s.index[date.fromisoformat(period)]),
                difference=value - row["values"][y],
            )
        )
    prior = [v for y, v in row["values"].items() if int(y) < year]
    return dict(
        range_low=low,
        range_high=high,
        distance_to_low=value - low if low is not None else None,
        distance_to_high=value - high if high is not None else None,
        range_position=position,
        # 0 = at the five-year low of the aligned week, 100 = at the high; outside the range it goes below 0 / above 100.
        range_position_pct=(value - low) / (high - low) * 100
        if low is not None and high is not None and high > low
        else None,
        same_week=same_week,
        all_years_percentile=rank_percentile(sorted(prior), value)
        if len(prior) >= cfg["average_years"]
        else None,
        all_years_n=len(prior),
        all_years_first=min(
            (int(y) for y in row["values"] if int(y) < year), default=None
        ),
    )


def freshness(period, region, today):
    """Age of the latest week against the region's normal publication lag; stale observations are flagged, never hidden."""
    if period is None:
        return dict(age_days=None, max_age_days=region.get("max_age_days"), stale=None)
    age = (today - date.fromisoformat(period)).days
    limit = region["max_age_days"]
    return dict(
        age_days=age,
        max_age_days=limit,
        stale=age > limit,
        stale_after=(date.fromisoformat(period) + timedelta(days=limit)).isoformat(),
    )


def panel_payload(panel, region, data, cfg, seasonal_cfg, today=None):
    cat = cfg["categories"][panel["category"]]
    base = dict(
        id=panel["id"],
        region=region["id"],
        category=panel["category"],
        category_label=cat["label"],
        title=panel["title"],
        definition=panel["definition"],
        series_id=panel["series_id"],
        sources=panel["sources"],
        unit=region["unit"],
        unit_label=cfg["units"][region["unit"]],
        frequency=region["frequency"],
    )
    base.update(catalog_source=panel.get("catalog_source", "EIA"))
    if data is None:
        return dict(
            base,
            available=False,
            reason=f"{panel['series_id']} is not in the energy catalog",
        )
    if not data.points:
        return dict(
            base,
            available=False,
            reason=f"{panel['series_id']} has no observation released by this date",
        )
    if data.unit != region["unit"]:
        return dict(
            base,
            available=False,
            reason=f"{panel['series_id']} is stored in {data.unit}, the region reports {region['unit']}",
        )
    if data.frequency != region["frequency"]:
        return dict(
            base,
            available=False,
            reason=f"{panel['series_id']} is {data.frequency}, the region is {region['frequency']}",
        )
    cut = max((b["period"] for b in data.breaks), default=None)
    points = [p for p in data.points if cut is None or p.period >= cut]
    start = (
        f"{cfg['history_first_year']}-01-01" if cfg.get("history_first_year") else None
    )
    _, missing = us_detail.combine([(1, data)], start)
    detail = dict(
        average_years=cfg["average_years"],
        history_first_year=cfg.get("history_first_year"),
    )
    chart = us_detail.chart_payload(
        dict(id=panel["id"]),
        points,
        [m for m in missing if not cut or m >= cut],
        detail,
        seasonal_cfg,
    )
    # The generic chart fields, so the page can draw it with the US seasonal chart component.
    chart = dict(
        chart,
        group="regional",
        formula=panel["series_id"],
        note=panel["definition"],
        includes_spr=False,
        components=[
            dict(
                key=panel["category"],
                series_id=panel["series_id"],
                label=panel["title"],
                sign=1,
            )
        ],
        breaks=data.breaks,
        source_url=data.source_url,
    )
    out = dict(
        base, **chart, seasonal=seasonal_extras(chart, points, cfg, seasonal_cfg)
    )
    out["freshness"] = freshness(out["latest"]["period"], region, today or date.today())
    # Coverage warnings: what the reader must know before trusting this panel's seasonal statistics.
    warnings = []
    if out["latest"].get("average") is None:
        warnings.append(
            f"No {cfg['average_years']}-year range or average: history starts {out['history_start']}, so the aligned week "
            f"is not in all of {out['reference']['years'][0]}–{out['reference']['years'][-1]}."
        )
    if out["freshness"]["stale"]:
        warnings.append(
            f"Stale: latest week {out['latest']['period']} is {out['freshness']['age_days']} days old "
            f"(normally ≤ {region['max_age_days']})."
        )
    if out["latest"].get("change") is None:
        warnings.append("No week-on-week change: the exact prior week is missing.")
    if out.get("missing_weeks"):
        warnings.append(
            f"{len(out['missing_weeks'])} missing week(s) in the stored history (lines break; nothing is filled)."
        )
    out["warnings"] = warnings
    return out


def comparison(cfg, regions):
    """Per category: what each region offers and whether it can sit beside the others."""
    out = []
    for key, cat in cfg["categories"].items():
        cells = []
        for region in regions:
            panel = next((p for p in region["panels"] if p["category"] == key), None)
            if panel:
                cells.append(
                    dict(
                        region=region["id"],
                        status="available" if panel["available"] else "unavailable",
                        panel=panel["id"],
                    )
                )
                continue
            if key in region.get("native_categories", []):
                cells.append(dict(region=region["id"], status="not_collected"))
                continue
            broader = next(
                (
                    c
                    for c in region.get("native_categories", [])
                    if key in cfg["categories"][c].get("contains", [])
                ),
                None,
            )
            narrower = [
                c
                for c in cat.get("contains", [])
                if c in region.get("native_categories", [])
                or any(p["category"] == c for p in region["panels"])
            ]
            if broader:
                cells.append(
                    dict(
                        region=region["id"],
                        status="not_comparable",
                        reason=f"{region['name']} reports only {cfg['categories'][broader]['label']}, which also holds other products",
                    )
                )
            elif narrower:
                cells.append(
                    dict(
                        region=region["id"],
                        status="not_comparable",
                        reason=f"{region['name']} reports {' and '.join(cfg['categories'][c]['label'] for c in narrower)} separately; "
                        "they are not summed into this aggregate",
                    )
                )
            else:
                cells.append(dict(region=region["id"], status="not_reported"))
        if any(c["status"] != "not_reported" for c in cells):
            out.append(
                dict(
                    category=key,
                    label=cat["label"],
                    definition=cat["definition"],
                    cells=cells,
                )
            )
    return out


def weekly_summary(cfg, regions):
    """Cross-region weekly builds/draws by category, plus a tracked-hub basket total only where it is valid.

    Rows keep each region's own reporting week, publication time and unit. Nothing is converted or estimated, and a
    region that is not collected is listed as missing coverage, never filled in."""
    rules = cfg.get("summary", {})
    tolerance = rules.get("week_tolerance_days", 3)
    by_id = {r["id"]: r for r in regions}
    rows = []
    for key, cat in cfg["categories"].items():
        members, missing = [], []
        for region in regions:
            panel = next((p for p in region["panels"] if p["category"] == key), None)
            if panel is not None:
                if not panel["available"]:
                    missing.append(
                        dict(
                            region=region["id"],
                            name=region["name"],
                            reason=panel["reason"],
                        )
                    )
                    continue
                l, s = panel["latest"], panel["seasonal"]
                members.append(
                    dict(
                        region=region["id"],
                        name=region["name"],
                        panel=panel["id"],
                        series_id=panel["series_id"],
                        unit=panel["unit"],
                        week_basis=region.get("week_basis"),
                        period=l["period"],
                        previous_period=l["previous_period"],
                        released_at=l["released_at"],
                        level=l["value"],
                        change=l["change"],
                        change_pct=l["change"] / (l["value"] - l["change"]) * 100
                        if l["change"] is not None and l["value"] != l["change"]
                        else None,
                        year_change=l["year_change"],
                        year_change_pct=l["year_change_pct"],
                        year_ago_period=l["year_ago_period"],
                        percentile=l["percentile"],
                        percentile_reason=l["percentile_reason"],
                        range_position=s["range_position"],
                        range_position_pct=s["range_position_pct"],
                        stale=panel["freshness"]["stale"],
                        age_days=panel["freshness"]["age_days"],
                        warnings=panel["warnings"],
                    )
                )
            elif key in region.get("native_categories", []):
                missing.append(
                    dict(
                        region=region["id"],
                        name=region["name"],
                        reason=f"published by {region['source']['publisher']} but not collected (licence)",
                    )
                )
        if not members and not missing:
            continue
        rows.append(
            dict(
                category=key,
                label=cat["label"],
                members=members,
                missing=missing,
                basket=basket(members, by_id, tolerance),
            )
        )
    note = rules.get("note")
    return dict(
        kind="tracked_hub_basket",
        note=note.replace("{days}", str(tolerance)) if note else None,
        week_tolerance_days=tolerance,
        collected=[r["id"] for r in regions if r["status"] == COLLECTED],
        not_collected=[
            dict(region=r["id"], name=r["name"])
            for r in regions
            if r["status"] != COLLECTED
        ],
        rows=rows,
    )


def basket(members, regions, tolerance):
    """A sum over the category's collected members, or the reasons there is none. Never a global figure."""
    reasons = []
    if len(members) < 2:
        reasons.append(
            "only one collected region reports this category"
            if members
            else "no collected region reports this category"
        )
    units = sorted({m["unit"] for m in members})
    if len(units) > 1:
        reasons.append(
            f"units differ ({' vs '.join(units)}); barrels and tonnes are never converted"
        )
    stale = [m["name"] for m in members if m["stale"]]
    if stale:
        reasons.append(f"stale: {', '.join(stale)}")
    if any(m["change"] is None for m in members):
        reasons.append("a member has no week-on-week change")
    periods = sorted(date.fromisoformat(m["period"]) for m in members)
    if len(periods) > 1 and (periods[-1] - periods[0]).days > tolerance:
        reasons.append(
            f"reporting weeks differ by {(periods[-1] - periods[0]).days} days "
            f"({', '.join(m['name'] + ' ' + m['period'] for m in members)}; tolerance {tolerance})"
        )
    ids = {m["region"] for m in members}
    overlapping = sorted(
        {
            tuple(sorted((m["region"], o)))
            for m in members
            for o in regions[m["region"]].get("overlaps", [])
            if o in ids
        }
    )
    if overlapping:
        reasons.append(
            "storage scopes overlap ("
            + "; ".join(f"{a}/{b}" for a, b in overlapping)
            + "), which would double count"
        )
    if reasons:
        return dict(available=False, reasons=reasons)
    return dict(
        available=True,
        unit=units[0],
        regions=sorted(ids),
        level=sum(m["level"] for m in members),
        change=sum(m["change"] for m in members),
        label=f"Tracked-hub basket of {len(members)} collected regions; not global inventories",
    )


def build(load, cfg, today=None):
    """`load(series_id, source)` returns stored SeriesData or None. Every configured region is returned, collected or not.
    `today` (the request date, or the as_of date) decides which latest weeks are stale."""
    rp = cfg["regional_products"]
    validate(rp)
    today = today or date.today()
    regions = []
    for region in rp["regions"]:
        panels = [
            panel_payload(
                p,
                region,
                load(p["series_id"], p.get("catalog_source", "EIA")),
                rp,
                cfg["seasonal"],
                today,
            )
            for p in region.get("panels", [])
        ]
        regions.append(
            dict(
                {k: v for k, v in region.items() if k != "panels"},
                unit_label=rp["units"][region["unit"]],
                panels=panels,
            )
        )
    return dict(
        average_years=rp["average_years"],
        same_week_years=rp["same_week_years"],
        units=rp["units"],
        categories=rp["categories"],
        regions=regions,
        comparison=comparison(rp, regions),
        weekly_summary=weekly_summary(rp, regions),
        today=today.isoformat(),
    )

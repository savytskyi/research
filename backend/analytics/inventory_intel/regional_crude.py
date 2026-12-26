"""Regional crude inventory comparison on /inventories: United States, EU-27, Japan and China side by side.

Config: config/inventory_intel.json ``regional_crude``.

Each region keeps its own source, scope, unit basis and native frequency. Nothing is summed across regions and nothing
is interpolated: a monthly series stays monthly, a weekly one weekly. Every region is compared only with its own
same-season history, so the comparison across regions is of relative tightness (percent from the region's own
five-year average and its seasonal percentile), never of barrels added together.

Inputs (all already collected; nothing new is fetched):

* United States: EIA weekly commercial crude excluding SPR (WCESTUS1) and the SPR (WCSSTUS1), from the energy catalog,
  thousand barrels.
* EU-27: Eurostat nrg_stk_oilm member-state snapshots summed over all 27 members (inventory_intel/eu_crude.py rules: a
  month counts only when every member reports). Commercial = STKCL_EUE_NAT_CEO_DIR, emergency = STKCL_EUE_NAT
  (eu_crude_breakdown.py). Thousand tonnes, converted with the eu_crude factor.
* Japan: METI Petroleum Statistics surveyed crude inventory (refiners and crude producers), and the ANRE stockpiling
  report's government (national) stockpile crude, both kilolitres (data/clean/asian_oil/meti.json,
  data/clean/official_inventories/japan.json).
* China: no reported crude stock level exists in stored data (JODI China closing stocks are empty). Only the China
  crude balance's implied stock change (inventory_intel/china_balance.py) is shown, labelled as a model estimate and
  never as a level.
* OECD (context only): EIA STEO commercial crude and other liquids. It includes products and contains the United
  States, the European OECD members and Japan, so it is never a row of the table and never compared or added.

Statistics per series (latest observation, or the common observation month):
* change since the exact previous period; year to date since the last observation of the previous year;
* five-year seasonal average, deviation (mb and %), min-max, using the five prior years' same week (+/- 3 days) or
  same month, all five years required (SeasonalSeries.seasonal_level);
* seasonal percentile in the same-season sample of the five completed prior years (SeasonalSeries);
* trend: change over the last 4 weeks / 3 months, stable when smaller than a quarter of the same-season standard
  deviation of such changes, and its z-score against same-season changes ("relative to normal seasonal behaviour").
"""

import calendar
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path

from . import analysis, china_balance
from .data import Obs
from .eu_crude import (
    InputError as EuInputError,
    aggregate,
    kt_to_mb,
    load_members,
    validate as validate_eu,
)
from .seasonal import SeasonalSeries, mean

METI_FILE = "data/clean/asian_oil/meti.json"
ANRE_FILE = "data/clean/official_inventories/japan.json"
INPUT_FILES = (METI_FILE, ANRE_FILE)
EU_CACHE = "regional_crude_eu_members.json"


class InputError(Exception):
    pass


TREND = {
    "rising": "building",
    "falling": "drawing",
    "flat": "stable",
    "unknown": "unknown",
}
CHINA_SLOTS = (
    "Jan–Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def validate(rc):
    if rc["window"] != 5:
        raise ValueError(
            "regional_crude: the comparison is defined on a five-year seasonal window"
        )
    if not 6.2 < rc["barrels_per_kl"] < 6.4:
        raise ValueError(
            "regional_crude: barrels_per_kl is the volume factor 6.28981 bbl per kl"
        )
    ids = [r["id"] for r in rc["regions"]]
    if ids != ["us", "eu", "japan", "china"]:
        raise ValueError(
            "regional_crude: regions are us, eu, japan, china in that order"
        )
    for r in rc["regions"]:
        for kind in ("commercial", "strategic"):
            spec = r.get(kind)
            if spec and spec.get("source") not in (
                "eia",
                "eurostat",
                "meti",
                "anre",
                "china_balance",
                None,
            ):
                raise ValueError(f"regional_crude: unknown source {spec.get('source')}")


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def period_end(d, frequency):
    return d if frequency == "weekly" else month_end(d)


def _date(value):
    if not value:
        return None
    return date.fromisoformat(str(value)[:10])


# ------------------------------------------------------------------------------------------------------- inputs
class Series:
    """One region's stock series in million barrels, with the metadata the table shows."""

    def __init__(
        self,
        points,
        frequency,
        *,
        published=None,
        published_kind=None,
        notes=(),
        provisional=(),
        stale_after_days,
    ):
        self.points = points  # [Obs] in mb, ascending
        self.frequency = frequency
        self.published = published  # {period YYYY-MM-DD: date the value became public (or was first stored)}
        self.published_kind = published_kind
        self.notes = list(notes)
        self.provisional = list(provisional)
        self.stale_after_days = stale_after_days


def eia_series(inputs, cfg, metric_id, spec):
    metric = next(m for m in cfg["metrics"] if m["id"] == metric_id)
    data = inputs.metric(metric)
    if data is None or not data.points:
        return None, inputs.problems.get(
            metric_id
        ) or f"no stored {metric_id} observations"
    if data.unit != "kb":
        return None, f"{metric_id}: expected thousand barrels, stored {data.unit}"
    pts = [Obs(p.period, p.value / 1000, p.released_at) for p in data.points]
    published = {p.period: _date(p.released_at) for p in pts}
    return Series(
        pts,
        "weekly",
        published=published,
        published_kind="WPSR release",
        stale_after_days=spec["stale_after_days"],
    ), None


def eu_series(eu_members, eu_cfg, spec):
    flow = spec["stk_flow"]
    members = eu_cfg["members"]
    absent = [
        m
        for m in members
        if not eu_members[m]["available"] or not eu_members[m]["flows"].get(flow)
    ]
    if absent:
        return None, f"no stored {flow} crude stocks for {', '.join(absent)}"
    by_member = {
        m: {p: v for p, (v, _) in eu_members[m]["flows"][flow].items()} for m in members
    }
    complete, incomplete = aggregate(by_member, members)
    if not complete:
        return None, "no month is reported by all 27 member states"
    factor = eu_cfg["barrels_per_tonne"]
    pts = [Obs(f"{p}-01", kt_to_mb(kt, factor), None) for p, kt in complete]
    last = complete[-1][0]
    pending = [r for r in incomplete if r["period"] > last]
    gaps = [r["period"] for r in incomplete if complete[0][0] < r["period"] < last]
    notes = []
    if pending:
        notes.append(
            f"{len(pending)} later month(s) pending: {pending[0]['period']} lacks {', '.join(pending[0]['missing'])}"
        )
    recent_gaps = [g for g in gaps if g >= f"{int(last[:4]) - 1}-01"]
    if recent_gaps:
        notes.append(f"incomplete EU-27 month(s) not drawn: {', '.join(recent_gaps)}")
    provisional = [
        m
        for m in members
        if eu_members[m]["flows"][flow].get(last, [None, None])[1] == "p"
    ]
    updated = max(
        (
            _date(eu_members[m].get("updated"))
            for m in members
            if eu_members[m].get("updated")
        ),
        default=None,
    )
    # Eurostat keeps no per-observation release date: the dataset update time is an upper bound for the latest month.
    return Series(
        pts,
        "monthly",
        published={pts[-1].period: updated},
        published_kind="Eurostat dataset update (upper bound)",
        notes=notes,
        provisional=provisional,
        stale_after_days=spec["stale_after_days"],
    ), None


def _kl_series(rows, factor, spec, published_kind, notes=()):
    pts = [Obs(f"{p}-01", v * factor / 1e6, None) for p, v, _ in rows]
    published = {f"{p}-01": d for p, _, d in rows}
    return Series(
        pts,
        "monthly",
        published=published,
        published_kind=published_kind,
        notes=notes,
        stale_after_days=spec["stale_after_days"],
    )


def meti_series(root, rc, spec):
    path = Path(root) / METI_FILE
    if not path.exists():
        return None, f"{METI_FILE} not stored"
    records = json.loads(path.read_text())["records"]
    best = {}
    for r in records:
        if (r["metric"], r["product"], r.get("scope")) != (
            "stocks",
            spec["product"],
            spec["meti_scope"],
        ) or r.get("value") is None:
            continue
        if r["unit"] != "m3 oil" or r["original_unit"] != "kl":
            raise InputError(
                f"METI {r['period']}: unexpected unit {r['unit']} / {r['original_unit']}"
            )
        if r["period"] not in best or (r.get("release_order") or "") > (
            best[r["period"]].get("release_order") or ""
        ):
            best[r["period"]] = r
    if not best:
        return None, "no METI crude stock records stored"
    rows = [
        (
            p,
            best[p]["value"],
            _date(best[p].get("release_order") or best[p].get("retrieved_at")),
        )
        for p in sorted(best)
    ]
    return _kl_series(rows, rc["barrels_per_kl"], spec, "METI release"), None


def anre_series(root, rc, spec):
    path = Path(root) / ANRE_FILE
    if not path.exists():
        return None, f"{ANRE_FILE} not stored"
    doc = json.loads(path.read_text())
    series = next((s for s in doc["series"] if s["code"] == spec["code"]), None)
    if series is None or not series["points"]:
        return None, f"ANRE series {spec['code']} not stored"
    if series["unit"] != "m3 oil":
        raise InputError(f"ANRE {spec['code']}: unexpected unit {series['unit']}")
    stored = _date(doc.get("retrieved_at"))
    rows = sorted(
        (p["period"], p["value"], stored)
        for p in series["points"]
        if p.get("value") is not None
    )
    # Earlier months were published long before this capture; only the latest month's capture date is shown as a lag.
    published = rows[-1][2]
    rows = [
        (p, v, published if i == len(rows) - 1 else None)
        for i, (p, v, _) in enumerate(rows)
    ]
    return _kl_series(
        rows, rc["barrels_per_kl"], spec, "ANRE report, first stored (upper bound)"
    ), None


# --------------------------------------------------------------------------------------------------- statistics
def ytd_base(s, i):
    """Index of the last observation of the previous calendar year (December for monthly series), or None."""
    d = s.dates[i]
    if s.frequency == "monthly":
        return s.index.get(date(d.year - 1, 12, 1))
    dec31 = date(d.year - 1, 12, 31)
    cands = [j for j in range(i, -1, -1) if s.dates[j] <= dec31]
    j = cands[0] if cands else None
    return j if j is not None and (dec31 - s.dates[j]).days < 7 else None


def level_class(pct, deviation, th):
    if pct is None:
        return "unknown"
    return (
        "below"
        if pct <= th["level_low_pct"]
        else "above"
        if pct >= th["level_high_pct"]
        else "near"
    )


def vs_normal_class(z, th):
    if z is None:
        return "unknown"
    return (
        "tighter"
        if z <= -th["directional_z"]
        else "looser"
        if z >= th["directional_z"]
        else "in_line"
    )


def stats_at(s, i, cfg, *, label_period=None):
    """Level, changes, seasonal deviation, percentile and trend of observation i (all against its own history)."""
    rc, sc, th = cfg["regional_crude"], cfg["seasonal"], cfg["thresholds"]
    window = rc["window"]
    d, value = s.dates[i], s.values[i]
    p = s.previous(i)
    y = ytd_base(s, i)
    level = s.seasonal_level(d, value, window)
    pct = s.seasonal_percentile(d, value, window, completed_years=True)
    trend_n = sc["trend_periods"][s.frequency]
    tc = s.change(i, trend_n)
    tr = s.seasonal_change(
        d, tc, window, sc["change_sample_min"][s.frequency], periods=trend_n
    )
    z = tr.get("z") if tr.get("available") else None
    percentile = pct.get("percentile") if pct.get("available") else None
    out = dict(
        period=d.isoformat(),
        period_label=label_period
        or (d.isoformat() if s.frequency == "weekly" else d.isoformat()[:7]),
        value=value,
        change=value - s.values[p] if p is not None else None,
        previous_period=s.dates[p].isoformat() if p is not None else None,
        change_reason=None
        if p is not None
        else f"previous period {s.back(d, 1).isoformat()[:10]} not reported",
        ytd_change=value - s.values[y] if y is not None else None,
        ytd_base=s.dates[y].isoformat() if y is not None else None,
        ytd_reason=None if y is not None else f"no end-{d.year - 1} observation",
        average=level.get("average"),
        deviation=level.get("deviation"),
        deviation_pct=level.get("deviation_pct"),
        minimum=level.get("minimum"),
        maximum=level.get("maximum"),
        seasonal_periods=level.get("periods"),
        seasonal_reason=None if level.get("available") else level.get("reason"),
        percentile=percentile,
        percentile_basis=pct.get("basis"),
        percentile_reason=None if pct.get("available") else pct.get("reason"),
        level_class=level_class(percentile, level.get("deviation"), th),
        trend=dict(
            periods=trend_n,
            change=tc,
            direction=TREND[analysis._trend_direction(tc, tr.get("sample_std"))],
            norm=tr.get("norm"),
            deviation=tr.get("deviation"),
            z=z,
            vs_normal=vs_normal_class(z, th),
            reason=None if tr.get("available") else tr.get("reason"),
        ),
    )
    if level.get("available"):
        out["range_position"] = (
            "below"
            if value < level["minimum"]
            else "above"
            if value > level["maximum"]
            else "within"
        )
    return out


def freshness(series, s, today):
    d = s.dates[-1]
    end = period_end(d, series.frequency)
    published = (series.published or {}).get(s.points[-1].period)
    age = (today - end).days
    return dict(
        period_end=end.isoformat(),
        age_days=age,
        published=published.isoformat() if published else None,
        published_kind=series.published_kind,
        lag_days=(published - end).days if published else None,
        stale_after_days=series.stale_after_days,
        stale=age > series.stale_after_days,
    )


def quality(entry, series, spec):
    """'observed' | 'stale' | 'caveat' with the reasons shown next to it."""
    flags = list(spec.get("quality_notes", [])) + series.notes
    if series.provisional:
        flags.append(f"provisional values from {', '.join(series.provisional)}")
    status = (
        "stale" if entry["freshness"]["stale"] else "caveat" if flags else "observed"
    )
    return dict(status=status, notes=flags)


def series_payload(series, spec, cfg, today):
    rc = cfg["regional_crude"]
    s = SeasonalSeries(
        series.points,
        series.frequency,
        tolerance_days=cfg["seasonal"]["align_tolerance_days"],
        neighbour_weeks=cfg["seasonal"]["percentile_neighbour_weeks"],
    )
    i = len(s.points) - 1
    latest = stats_at(s, i, cfg)
    rows, short = s.chart(
        s.dates[i].year, rc["window"], cfg["seasonal"]["quantile_min_years"]
    )
    entry = dict(
        available=True,
        kind="observed",
        label=spec["label"],
        scope=spec["scope"],
        source=spec["source_label"],
        source_url=spec.get("source_url"),
        unit="mb",
        basis=spec["basis"],
        frequency=series.frequency,
        history_start=s.dates[0].isoformat(),
        latest=latest,
        chart=dict(
            year=s.dates[i].year,
            window=rc["window"],
            rows=rows,
            slots_without_full_history=short,
        ),
    )
    entry["freshness"] = freshness(series, s, today)
    entry["quality"] = quality(entry, series, spec)
    return entry, s


def at_month(s, month):
    """Index of the observation for calendar month `month` (YYYY-MM): that month (monthly) or the week ending nearest
    its last day (weekly, within the alignment tolerance). Never a later observation than exists."""
    first = date.fromisoformat(f"{month}-01")
    if s.frequency == "monthly":
        return s.index.get(first), None
    j = s.find(month_end(first))
    return j, (s.dates[j].isoformat() if j is not None else None)


# -------------------------------------------------------------------------------------------------------- China
def china_payload(root, cfg, today):
    """China's implied stock change (model residual), never a level. Rates in mb/d; January–February is one period."""
    rc = cfg["regional_crude"]
    spec = next(r for r in rc["regions"] if r["id"] == "china")["commercial"]
    try:
        bal = china_balance.load(root, cfg["china_balance"], None)
    except china_balance.InputError as error:
        return dict(
            available=False, kind="estimated", label=spec["label"], reason=str(error)
        )
    if not bal.get("available"):
        return dict(
            available=False,
            kind="estimated",
            label=spec["label"],
            reason=bal.get("reason"),
        )
    rows = [r for r in bal["rows"] if r.get("residual") is not None]
    if not rows:
        return dict(
            available=False,
            kind="estimated",
            label=spec["label"],
            reason="no period has all four balance inputs",
        )
    slot = lambda r: (
        0 if r["kind"] == china_balance.JAN_FEB else int(r["period"][5:7]) - 2
    )
    year = lambda r: int(r["period"][:4])
    by = {(year(r), slot(r)): r for r in rows}
    latest = rows[-1]
    ly, ls = year(latest), slot(latest)
    need = analysis_required(rc["window"], rc["china_min_year_share"])
    ref = list(range(ly - rc["window"], ly))

    def ytd(y):
        parts = [by.get((y, k)) for k in range(ls + 1)]
        return (
            None
            if any(p is None for p in parts)
            else sum(p["residual_mb"] for p in parts)
        )

    cur_ytd = ytd(ly)
    hist_ytd = {y: v for y in ref if (v := ytd(y)) is not None}
    chart = []
    for k, name in enumerate(CHINA_SLOTS):
        hist = [by[(y, k)]["residual"] for y in ref if (y, k) in by]
        row = dict(
            slot=k,
            label=name,
            current=by[(ly, k)]["residual"] if (ly, k) in by else None,
            previous_year=by[(ly - 1, k)]["residual"] if (ly - 1, k) in by else None,
            n=len(hist),
        )
        if len(hist) >= need:
            row.update(mean=mean(hist), min=min(hist), max=max(hist))
        chart.append(row)
    norm = chart[ls].get("mean")
    hist_vals = [by[(y, ls)]["residual"] for y in ref if (y, ls) in by]
    ytd_norm = mean(list(hist_ytd.values())) if len(hist_ytd) >= need else None
    end = date.fromisoformat(latest["end"])
    published = _date(latest.get("available_date"))
    return dict(
        available=True,
        kind="estimated",
        label=spec["label"],
        scope=spec["scope"],
        source=spec["source_label"],
        unit="mb/d",
        volume_unit="mb",
        frequency="monthly (January–February combined)",
        identity=bal["identity"],
        latest=dict(
            period=latest["period"],
            days=latest["days"],
            residual=latest["residual"],
            residual_mb=latest["residual_mb"],
            norm=norm,
            deviation=latest["residual"] - norm if norm is not None else None,
            norm_years=[y for y in ref if (y, ls) in by],
            norm_reason=None
            if norm is not None
            else f"{len(hist_vals)} of {rc['window']} prior years have this period; {need} required",
            direction="implied build"
            if latest["residual"] > 0
            else "implied draw"
            if latest["residual"] < 0
            else "no implied change",
            ytd_mb=cur_ytd,
            ytd_through=latest["period"],
            ytd_norm_mb=ytd_norm,
            ytd_norm_years=sorted(hist_ytd),
            ytd_reason=None
            if cur_ytd is not None
            else f"a {ly} period up to {latest['period']} lacks an input",
        ),
        chart=dict(
            year=ly,
            window=rc["window"],
            rows=chart,
            min_years=need,
            reference_years=ref,
        ),
        freshness=dict(
            period_end=end.isoformat(),
            age_days=(today - end).days,
            published=published.isoformat() if published else None,
            published_kind="latest input availability (JODI date estimated)",
            lag_days=(published - end).days if published else None,
            stale_after_days=spec["stale_after_days"],
            stale=(today - end).days > spec["stale_after_days"],
        ),
        quality=dict(
            status="estimated", notes=spec["quality_notes"] + bal["caveats"][2:4]
        ),
        gaps=[g["period"] for g in bal["gaps"]],
    )


def analysis_required(window, share):
    return math.ceil(round(share * window, 9))


# --------------------------------------------------------------------------------------------------- interpret
def _fmt_pct(x):
    return "—" if x is None else f"{x:+.1f}%"


def interpretation(regions, common, th):
    """Descriptive physical-market statements; no trading recommendation and no change to the tightness score."""
    out = []
    observed = [
        r
        for r in regions
        if r["commercial"].get("available") and r["commercial"]["kind"] == "observed"
    ]
    known = [
        r for r in observed if r["commercial"]["latest"]["level_class"] != "unknown"
    ]
    groups = {
        k: [r for r in known if r["commercial"]["latest"]["level_class"] == k]
        for k in ("below", "near", "above")
    }

    def names(rs, show=True):
        return (
            ", ".join(
                f"{r['label']} ({_fmt_pct(r['commercial']['latest']['deviation_pct'])}, {r['commercial']['latest']['period_label']})"
                if show
                else r["label"]
                for r in rs
            )
            or "none"
        )

    out.append(
        dict(
            kind="levels",
            title="Commercial crude vs seasonal norms (latest observation of each region)",
            text=f"Below norm (≤ {th['level_low_pct']}th seasonal percentile): {names(groups['below'])}. "
            f"Near norm: {names(groups['near'])}. Above norm (≥ {th['level_high_pct']}th): {names(groups['above'])}.",
        )
    )
    tighter = [
        r for r in known if r["commercial"]["latest"]["trend"]["vs_normal"] == "tighter"
    ]
    looser = [
        r for r in known if r["commercial"]["latest"]["trend"]["vs_normal"] == "looser"
    ]
    inline = [
        r for r in known if r["commercial"]["latest"]["trend"]["vs_normal"] == "in_line"
    ]
    trend_txt = lambda rs: (
        ", ".join(
            f"{r['label']} ({r['commercial']['latest']['trend']['direction']})"
            for r in rs
        )
        or "none"
    )
    out.append(
        dict(
            kind="momentum",
            title="Recent change vs normal seasonal behaviour",
            text=f"Drawing more (or building less) than the seasonal norm: {trend_txt(tighter)}. "
            f"Building more (or drawing less) than normal: {trend_txt(looser)}. In line with the norm: {trend_txt(inline)}.",
        )
    )
    # Breadth: among regions with an observed level only.
    n, nb = len(known), len(groups["below"])
    if n == 0:
        breadth = "No region has an observed level with a seasonal comparison, so breadth cannot be assessed."
    elif nb == n:
        breadth = f"Every observed region ({n} of {n}) is below its seasonal norm: tightness is broad across the observed regions."
    elif nb == 0:
        breadth = f"None of the {n} observed regions is below its seasonal norm."
    else:
        breadth = (
            f"Concentrated: {nb} of {n} observed regions are below their seasonal norm "
            f"({', '.join(r['label'] for r in groups['below'])}); {', '.join(r['label'] for r in known if r not in groups['below'])} "
            "are not."
        )
    dates = sorted(r["commercial"]["latest"]["period"] for r in known)
    if (
        len(dates) > 1
        and (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days > 45
    ):
        breadth += f" Latest observations span {dates[0][:7]} to {dates[-1][:10]}, so they describe different months."
    if common and common.get("month"):
        cb = [
            r
            for r in common["regions"]
            if r.get("commercial") and r["commercial"].get("level_class") == "below"
        ]
        ck = [
            r
            for r in common["regions"]
            if r.get("commercial")
            and r["commercial"].get("level_class") not in (None, "unknown")
        ]
        breadth += (
            f" In the common month {common['month']}: {len(cb)} of {len(ck)} below norm"
            f"{' (' + ', '.join(r['label'] for r in cb) + ')' if cb else ''}."
        )
    breadth += " China has no observed stock level and is not part of this count."
    out.append(dict(kind="breadth", title="Broad or concentrated?", text=breadth))
    # Strategic vs commercial.
    parts = []
    for r in regions:
        c, s = r["commercial"], r.get("strategic") or {}
        if not (c.get("available") and c["kind"] == "observed" and s.get("available")):
            continue
        cd, sd = c["latest"]["trend"]["direction"], s["latest"]["trend"]["direction"]
        rel = "same direction" if cd == sd else "different directions"
        parts.append(
            f"{r['label']}: commercial {cd}, {s['label']} {sd} ({rel}; over the last "
            f"{s['latest']['trend']['periods']} {'weeks' if s['frequency'] == 'weekly' else 'months'}, through {s['latest']['period_label']})"
        )
    levels = []
    for r in regions:
        s = r.get("strategic") or {}
        if s.get("available"):
            L = s["latest"]
            levels.append(
                f"{r['label']} {s['label']} {_fmt_pct(L['deviation_pct'])} vs its 5-yr average "
                f"({L['level_class']} norm, {L['period_label']})"
            )
    text = (
        "; ".join(parts) + "."
        if parts
        else "No region has both a commercial and a strategic series."
    )
    if levels:
        text += (
            " Levels: "
            + "; ".join(levels)
            + ". These scopes differ (EU emergency includes obligated company stocks)."
        )
    out.append(
        dict(
            kind="strategic",
            title="Strategic and emergency stocks vs commercial",
            text=text,
        )
    )
    china = next((r["commercial"] for r in regions if r["id"] == "china"), None)
    if china and china.get("available"):
        L = china["latest"]
        t = f"Implied stock change {L['residual']:+.2f} mb/d in {L['period']} ({L['direction']})"
        if L["norm"] is not None:
            t += f" vs a {L['norm']:+.2f} mb/d average for that period in {', '.join(map(str, L['norm_years']))}"
        if L["ytd_mb"] is not None and L["ytd_norm_mb"] is not None:
            t += (
                f"; year to date {L['ytd_mb']:+.0f} mb vs {L['ytd_norm_mb']:+.0f} mb on average "
                f"({', '.join(map(str, L['ytd_norm_years']))})"
            )
        t += (
            ". A model residual with a known build bias, read against its own history only; it is not an observed "
            "stock level and is not counted above."
        )
        out.append(dict(kind="china", title="China (estimate)", text=t))
    return out


# ------------------------------------------------------------------------------------------------------- build
def build(root, cfg, inputs, today=None):
    rc = cfg["regional_crude"]
    validate(rc)
    today = today or datetime.now(timezone.utc).date()
    eu_cfg = cfg["eu_crude"]
    validate_eu(eu_cfg)
    eu_flows = [
        r[k]["stk_flow"]
        for r in rc["regions"]
        if r["id"] == "eu"
        for k in ("commercial", "strategic")
    ]
    eu_members = None
    eu_problem = None
    try:
        eu_members = load_members(root, eu_cfg, eu_flows, cache_name=EU_CACHE)
    except EuInputError as error:
        eu_problem = str(error)

    def load(spec):
        src = spec["source"]
        if src == "eia":
            return eia_series(inputs, cfg, spec["metric"], spec)
        if src == "eurostat":
            return (
                (None, eu_problem)
                if eu_members is None
                else eu_series(eu_members, eu_cfg, spec)
            )
        if src == "meti":
            return meti_series(root, rc, spec)
        if src == "anre":
            return anre_series(root, rc, spec)
        raise ValueError(src)

    regions, seasonal = [], {}
    for r in rc["regions"]:
        out = {k: r[k] for k in ("id", "label", "benchmark", "relevance")}
        for kind in ("commercial", "strategic"):
            spec = r.get(kind)
            if r["id"] == "china" and kind == "commercial":
                out[kind] = china_payload(root, cfg, today)
                out[kind]["level"] = dict(available=False, reason=spec["level_reason"])
                continue
            if not spec or not spec.get("source"):
                out[kind] = dict(
                    available=False,
                    kind="unavailable",
                    label=(spec or {}).get("label", kind),
                    reason=(spec or {}).get("reason", "not collected"),
                )
                continue
            series, problem = load(spec)
            if series is None:
                out[kind] = dict(
                    available=False,
                    kind="unavailable",
                    label=spec["label"],
                    reason=problem,
                )
                continue
            out[kind], seasonal[(r["id"], kind)] = series_payload(
                series, spec, cfg, today
            )
        regions.append(out)

    # Common observation month: the latest month every region with an observed commercial level has reached.
    def common_view(kind):
        have = [
            (r, seasonal[(r["id"], kind)])
            for r in regions
            if (r["id"], kind) in seasonal
        ]
        if len(have) < 2:
            return None
        month = min(s.dates[-1].isoformat()[:7] for _, s in have)
        rows = []
        for r, s in have:
            i, week = at_month(s, month)
            if i is None:
                rows.append(
                    dict(
                        id=r["id"],
                        label=r["label"],
                        available=False,
                        reason=f"no observation for {month}",
                    )
                )
                continue
            st = stats_at(
                s, i, cfg, label_period=(f"week ending {week}" if week else month)
            )
            rows.append(
                dict(
                    id=r["id"],
                    label=r["label"],
                    available=True,
                    frequency=s.frequency,
                    **st,
                )
            )
        return dict(month=month, rows=rows)

    common = {k: common_view(k) for k in ("commercial", "strategic")}
    commercial_common = (
        dict(
            month=common["commercial"]["month"],
            regions=[
                dict(label=x["label"], commercial=x if x.get("available") else None)
                for x in common["commercial"]["rows"]
            ],
        )
        if common["commercial"]
        else None
    )
    oecd = oecd_context(inputs, cfg, today)
    return dict(
        title="Regional crude inventories",
        window=rc["window"],
        unit="mb",
        unit_label="million barrels",
        barrels_per_kl=rc["barrels_per_kl"],
        eu_barrels_per_tonne=eu_cfg["barrels_per_tonne"],
        regions=regions,
        common=common,
        oecd=oecd,
        interpretation=interpretation(regions, commercial_common, cfg["thresholds"]),
        thresholds=dict(
            level_low_pct=cfg["thresholds"]["level_low_pct"],
            level_high_pct=cfg["thresholds"]["level_high_pct"],
            directional_z=cfg["thresholds"]["directional_z"],
        ),
        method=rc["method"],
        not_possible=rc["not_possible"],
        today=today.isoformat(),
    )


def oecd_context(inputs, cfg, today):
    """STEO OECD commercial crude and other liquids: shown as context, never a region, never compared or added."""
    spec = cfg["regional_crude"]["oecd"]
    metric = next(m for m in cfg["metrics"] if m["id"] == spec["metric"])
    data = inputs.metric(metric)
    if data is None or not data.points:
        return dict(
            available=False,
            label=spec["label"],
            reason=inputs.problems.get(metric["id"]) or "not stored",
        )
    s = SeasonalSeries(data.points, data.frequency)
    st = stats_at(s, len(s.points) - 1, cfg)
    end = period_end(s.dates[-1], "monthly")
    return dict(
        available=True,
        label=spec["label"],
        scope=spec["scope"],
        note=spec["note"],
        unit=data.unit,
        source=f"EIA STEO {data.vintage.get('newest_release') or ''}".strip(),
        latest=st,
        freshness=dict(period_end=end.isoformat(), age_days=(today - end).days),
    )

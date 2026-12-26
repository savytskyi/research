"""China crude balance on Market Pulse: crude imports, domestic production and refinery processing, and the implied
stock change they leave (a model residual, not reported inventory).

Inputs, nothing collected again (all from the clean files the existing collectors write):
* Imports: GACC / China Customs `CHINA_CRUDE_OIL_IMPORTS`, metric tonnes (data/clean/gacc/china_crude_oil_imports.csv).
* Production and refinery processing: NBS energy-production releases, million tonnes, enterprises above designated size
  (data/clean/asian_oil/nbs.json). January–February is published as one combined period and stays one period here.
* Exports: JODI China crude `TOTEXPSB`, kb/d (data/clean/jodi/crude_exports_kbd.csv). Small (tens of kb/d) but needed
  to close the identity.

JODI China refinery intake (`REFINOBS`) is never used: since 2021 it equals production + imports − exports to within
0.3 kb/d every month, i.e. it is computed from the other flows, not measured. Only the NBS processing volume is.

    implied stock change = imports + production − refinery processing − exports

A period gets a residual only when all four inputs exist for exactly that period. Nothing is interpolated, carried
forward or split: a combined January–February NBS figure is matched with the sum of GACC January and February and of
JODI January and February volumes, and the rate is over the 59 or 60 days.

Tonnes are converted with one factor for every tonne input (config `barrels_per_tonne`), so a factor error scales the
residual rather than biasing it. JODI exports are already barrels (JODI's own conversion).

Availability: each input observation carries the date it became public. A period is available on the latest of its
inputs' dates. GACC: the posting date of the table used (`available_date`; historical vintages are unknown). NBS: the
release date in the English press-release URL (can trail the Chinese release). JODI: no per-country capture exists, so
the scheduled JODI release two months after the observation month (config/jodi_release_calendar.json), else the first
day of the third month; both estimates. With `as_of`, observations not yet available are dropped before anything is
combined. Values are today's stored values, not first-release vintages.
"""

import calendar
from datetime import date, datetime
import json
from pathlib import Path

from backend.storage.path_io import data_exists, read_data_rows
from backend.common.seasonal_dates import add_months

GACC_FILE = "data/clean/gacc/china_crude_oil_imports.csv"
NBS_FILE = "data/clean/asian_oil/nbs.json"
JODI_FILE = "data/clean/jodi/crude_exports_kbd.csv"
JODI_CALENDAR = "config/jodi_release_calendar.json"
INPUT_FILES = (GACC_FILE, NBS_FILE, JODI_FILE, JODI_CALENDAR)

FLOWS = ("imports", "production", "throughput", "exports")
JAN_FEB = "jan_feb_combined"
SOURCE = dict(imports="GACC", production="NBS", throughput="NBS", exports="JODI")
EQUAL_TOLERANCE = 1e-9

CAVEATS = [
    "Model residual, not a reported inventory change: imports + production − refinery processing − exports.",
    "China publishes no crude stock levels. JODI China closing stocks are empty in every stored month, so there is no "
    "reported level to check this against.",
    "Missing flows land in the residual: crude used outside refineries reported to NBS, condensate and other feedstocks, "
    "and any statistical difference between Customs and NBS.",
    "NBS processing covers enterprises above designated size and is widely thought to under-report independent "
    "(teapot) refinery runs, which biases the residual towards builds. Read changes against its own history, not the level.",
    "Customs timing: imports are counted when cleared, not when discharged. Cargoes held in bonded storage and "
    "clearance delays move barrels between months.",
    "Strategic and commercial stocks are not separated.",
    "One tonnes-to-barrels factor for all tonne inputs; imported crude quality varies by month.",
]


class InputError(ValueError):
    pass


def month_days(month):
    year, mon = int(month[:4]), int(month[5:7])
    return calendar.monthrange(year, mon)[1]


def _date(value):
    if not value:
        return None
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def jodi_available(month, release_calendar):
    """(date, quality) on which a JODI observation for `month` is assumed public: the scheduled release in month M+2."""
    target = add_months(month, 2)
    dates = (release_calendar or {}).get(target[:4], {}).get("dates") or []
    scheduled = [d for d in dates if d[:7] == target]
    if scheduled:
        return scheduled[
            0
        ], "estimated: scheduled JODI release two months after the observation month"
    return (
        f"{add_months(month, 3)}-01",
        "estimated: first day of the third month (no transcribed JODI schedule)",
    )


def _obs(
    flow, period, kind, value, unit, available, quality, source_url, label, extra=None
):
    return dict(
        flow=flow,
        period=period,
        kind=kind,
        value=value,
        unit=unit,
        available_date=available,
        availability_quality=quality,
        source=SOURCE[flow],
        source_url=source_url,
        label=label,
        **(extra or {}),
    )


def gacc_observations(rows, rejected):
    out = []
    for r in rows:
        if r.get("series") != "CHINA_CRUDE_OIL_IMPORTS":
            continue
        period = (r.get("period") or "")[:7]
        unit = r.get("canonical_unit") or r.get("units")
        try:
            value = float(r["value"])
        except (KeyError, TypeError, ValueError):
            rejected.append(
                dict(source="GACC", period=period, reason="no numeric value")
            )
            continue
        if unit != "metric_tonnes":
            rejected.append(
                dict(source="GACC", period=period, reason=f"unexpected unit {unit!r}")
            )
            continue
        if value < 0:
            rejected.append(
                dict(source="GACC", period=period, reason="negative imports")
            )
            continue
        available = _date(r.get("available_date")) or _date(r.get("published_at"))
        out.append(
            _obs(
                "imports",
                period,
                "month",
                value,
                "metric_tonnes",
                available,
                r.get("availability_quality") or "posting date",
                r.get("source_url"),
                r.get("title"),
                dict(derivation=r.get("derivation")),
            )
        )
    return out


NBS_FLOWS = {"production": "production", "throughput": "throughput"}


def nbs_observations(records, rejected):
    out = []
    for r in records:
        flow = NBS_FLOWS.get(r.get("metric"))
        if (
            flow is None
            or r.get("product") != "crude"
            or r.get("country", "CN") != "CN"
        ):
            continue
        period, kind = r.get("period"), r.get("period_kind")
        if r.get("status") != "reported":
            rejected.append(
                dict(
                    source="NBS",
                    flow=flow,
                    period=period,
                    reason=f"status {r.get('status')!r}",
                )
            )
            continue
        if kind not in ("month", JAN_FEB) or (
            kind == JAN_FEB and not str(period).endswith("-02")
        ):
            rejected.append(
                dict(
                    source="NBS",
                    flow=flow,
                    period=period,
                    reason=f"unsupported period kind {kind!r}",
                )
            )
            continue
        if (
            r.get("unit") != "Mt"
            or not isinstance(r.get("value"), (int, float))
            or r["value"] < 0
        ):
            rejected.append(
                dict(
                    source="NBS",
                    flow=flow,
                    period=period,
                    reason=f"unexpected unit or value ({r.get('unit')!r})",
                )
            )
            continue
        out.append(
            _obs(
                flow,
                period,
                kind,
                r["value"] * 1e6,
                "metric_tonnes",
                _date(r.get("release_order")),
                "English release date from the press-release URL",
                r.get("source_url"),
                r.get("title"),
                dict(
                    native_value=r["value"],
                    native_unit="Mt",
                    native_text=r.get("native_period_text"),
                ),
            )
        )
    return out


def jodi_observations(rows, release_calendar, rejected):
    out = []
    for r in rows:
        # Exports only. REFINOBS (refinery intake) is computed by JODI for China and must never enter this model.
        if (r.get("REF_AREA"), r.get("ENERGY_PRODUCT"), r.get("FLOW_BREAKDOWN")) != (
            "CN",
            "CRUDEOIL",
            "TOTEXPSB",
        ):
            continue
        period = r.get("TIME_PERIOD")
        if r.get("UNIT_MEASURE") != "KBD":
            rejected.append(
                dict(
                    source="JODI",
                    flow="exports",
                    period=period,
                    reason=f"unexpected unit {r.get('UNIT_MEASURE')!r}",
                )
            )
            continue
        try:
            value = float(r["OBS_VALUE"])
        except (KeyError, TypeError, ValueError):
            rejected.append(
                dict(
                    source="JODI",
                    flow="exports",
                    period=period,
                    reason="no numeric value",
                )
            )
            continue
        if value < 0:
            rejected.append(
                dict(
                    source="JODI",
                    flow="exports",
                    period=period,
                    reason="negative exports",
                )
            )
            continue
        available, quality = jodi_available(period, release_calendar)
        out.append(
            _obs(
                "exports",
                period,
                "month",
                value * month_days(period) * 1000,
                "barrels",
                available,
                quality,
                "https://www.jodidata.org/oil/database/data-downloads.aspx",
                "JODI China crude exports (TOTEXPSB)",
                dict(
                    native_value=value,
                    native_unit="kb/d",
                    assessment_code=r.get("ASSESSMENT_CODE"),
                ),
            )
        )
    return out


def resolve(observations, conflicts):
    """{(flow, period, kind): obs}. Identical duplicates collapse to the earliest available; conflicting ones are dropped
    for that period and listed, never chosen between."""
    groups = {}
    for o in observations:
        groups.setdefault((o["flow"], o["period"], o["kind"]), []).append(o)
    out = {}
    for key, items in groups.items():
        values = {round(o["value"], 6) for o in items}
        if max(o["value"] for o in items) - min(
            o["value"] for o in items
        ) > EQUAL_TOLERANCE * max(1.0, abs(items[0]["value"])):
            conflicts.append(
                dict(
                    flow=key[0],
                    source=items[0]["source"],
                    period=key[1],
                    kind=key[2],
                    values=sorted(values),
                    reason="conflicting duplicate observations; period left empty",
                )
            )
            continue
        out[key] = min(items, key=lambda o: o["available_date"] or "9999-12-31")
    return out


def _period_slots(first, last, combined_years):
    """Monthly slots from first to last, with January and February merged where NBS publishes them combined."""
    slots, month = [], first
    while month <= last:
        year = month[:4]
        if year in combined_years and month[5:] in ("01", "02"):
            if month[5:] == "01":
                slots.append(
                    dict(
                        period=f"{year}-01/02",
                        kind=JAN_FEB,
                        months=[f"{year}-01", f"{year}-02"],
                    )
                )
            month = add_months(month, 1)
            continue
        slots.append(dict(period=month, kind="month", months=[month]))
        month = add_months(month, 1)
    return slots


def _combine(flow, slot, resolved, factor):
    """Barrels for one flow over one slot, with the observations used; (None, reason) when it cannot be formed."""
    if slot["kind"] == JAN_FEB and flow in ("production", "throughput"):
        o = resolved.get((flow, slot["months"][1], JAN_FEB))
        if o is None:
            return None, [], "combined January–February release not stored"
        return o["value"] * factor, [o], None
    used = []
    for month in slot["months"]:
        o = resolved.get((flow, month, "month"))
        if o is None:
            return (
                None,
                [],
                f"{month} not stored" if slot["kind"] == JAN_FEB else "not stored",
            )
        used.append(o)
    barrels = sum(
        o["value"] * (factor if o["unit"] == "metric_tonnes" else 1) for o in used
    )
    return barrels, used, None


def build(gacc_rows, nbs_records, jodi_rows, cfg, release_calendar=None, as_of=None):
    factor = cfg["barrels_per_tonne"]
    rejected, conflicts = [], []
    observations = (
        gacc_observations(gacc_rows, rejected)
        + nbs_observations(nbs_records, rejected)
        + jodi_observations(jodi_rows, release_calendar, rejected)
    )
    cutoff = as_of.date().isoformat() if isinstance(as_of, datetime) else as_of
    if cutoff:
        observations = [
            o
            for o in observations
            if o["available_date"] and o["available_date"] <= cutoff
        ]
    resolved = resolve(observations, conflicts)
    combined_years = {p[:4] for (flow, p, kind) in resolved if kind == JAN_FEB}
    months = sorted(
        p for (flow, p, kind) in resolved if flow in ("production", "throughput")
    )
    if not months:
        return dict(
            available=False,
            reason="No NBS refinery processing observations are stored.",
            rows=[],
            gaps=[],
            conflicts=conflicts,
            rejected=rejected,
        )
    first = max(cfg["start"], months[0][:7])
    first = (
        f"{first[:4]}-01"
        if first[:4] in combined_years and first[5:] == "02"
        else first
    )
    last = max(p for (_, p, _) in resolved)[:7]
    rows, gaps = [], []
    for slot in _period_slots(first, last, combined_years):
        days = sum(month_days(m) for m in slot["months"])
        flows, provenance, missing = {}, {}, {}
        for flow in FLOWS:
            barrels, used, reason = _combine(flow, slot, resolved, factor)
            if barrels is None:
                missing[flow] = reason
                flows[flow] = None
                continue
            flows[flow] = barrels / days / 1e6
            provenance[flow] = [
                dict(
                    period=o["period"],
                    kind=o["kind"],
                    value=o["value"],
                    unit=o["unit"],
                    native_value=o.get("native_value"),
                    native_unit=o.get("native_unit"),
                    available_date=o["available_date"],
                    availability_quality=o["availability_quality"],
                    source=o["source"],
                    source_url=o["source_url"],
                    label=o["label"],
                    derivation=o.get("derivation"),
                    assessment_code=o.get("assessment_code"),
                )
                for o in used
            ]
        complete = not missing
        residual = (
            (
                flows["imports"]
                + flows["production"]
                - flows["throughput"]
                - flows["exports"]
            )
            if complete
            else None
        )
        dates = [p["available_date"] for items in provenance.values() for p in items]
        row = dict(
            period=slot["period"],
            kind=slot["kind"],
            start=f"{slot['months'][0]}-01",
            end=f"{slot['months'][-1]}-{month_days(slot['months'][-1]):02d}",
            days=days,
            imports=flows["imports"],
            production=flows["production"],
            throughput=flows["throughput"],
            exports=flows["exports"],
            residual=residual,
            residual_mb=None if residual is None else residual * days,
            available_date=max(dates) if complete and all(dates) else None,
            missing=missing,
            inputs=provenance,
        )
        rows.append(row)
        if missing:
            gaps.append(dict(period=slot["period"], kind=slot["kind"], missing=missing))
    while rows and all(rows[-1][f] is None for f in FLOWS):
        rows.pop()
        gaps.pop()
    complete_rows = [r for r in rows if r["residual"] is not None]
    return dict(
        available=bool(complete_rows),
        reason=None if complete_rows else "No period has all four inputs.",
        rows=rows,
        gaps=gaps,
        conflicts=conflicts,
        rejected=rejected,
        first_period=rows[0]["period"] if rows else None,
        last_period=rows[-1]["period"] if rows else None,
        latest_complete=complete_rows[-1]["period"] if complete_rows else None,
        coverage={flow: _coverage(rows, flow) for flow in FLOWS + ("residual",)},
        barrels_per_tonne=factor,
        factor_source=cfg["factor_source"],
        unit="mb/d",
        volume_unit="million bbl",
        identity="implied stock change = imports + production − refinery processing − exports",
        point_in_time=cutoff is not None,
        provenance="reconstructed" if cutoff else "current",
        values_note="Stored current values; GACC, NBS and JODI China "
        "first-release vintages are not kept, so a point-in-time view filters by availability only.",
        sources=_sources(),
        excluded_series=cfg["excluded_series"],
        caveats=CAVEATS,
    )


def _coverage(rows, flow):
    present = [r["period"] for r in rows if r[flow] is not None]
    return dict(
        first=present[0] if present else None,
        last=present[-1] if present else None,
        periods=len(present),
        missing=[r["period"] for r in rows if r[flow] is None],
    )


def _sources():
    return [
        dict(
            flow="imports",
            source="GACC / China Customs",
            series="CHINA_CRUDE_OIL_IMPORTS",
            native_unit="metric tonnes",
            url="http://english.customs.gov.cn/statics/report/monthly.html",
            availability="Posting date of the table used; historical vintages unknown.",
        ),
        dict(
            flow="production",
            source="NBS",
            series="Crude oil production, enterprises above designated size",
            native_unit="million tonnes",
            url="https://www.stats.gov.cn/english/PressRelease/",
            availability="English release date; January–February published combined.",
        ),
        dict(
            flow="throughput",
            source="NBS",
            series="Crude oil processing, enterprises above designated size",
            native_unit="million tonnes",
            url="https://www.stats.gov.cn/english/PressRelease/",
            availability="English release date; January–February published combined.",
        ),
        dict(
            flow="exports",
            source="JODI",
            series="CN CRUDEOIL TOTEXPSB",
            native_unit="kb/d",
            url="https://www.jodidata.org/oil/database/data-downloads.aspx",
            availability="Estimated from the JODI release schedule (M+2); no per-country capture.",
        ),
    ]


def _read_csv(path, keep=None):
    return [r for r in read_data_rows(path) if keep is None or keep(r)]


def load(root, cfg, as_of=None):
    root = Path(root)
    missing = [
        name
        for name in (GACC_FILE, NBS_FILE, JODI_FILE)
        if not data_exists(root / name)
    ]
    if missing:
        raise InputError(f"China balance input missing: {', '.join(missing)}")
    gacc = _read_csv(root / GACC_FILE)
    nbs = json.loads((root / NBS_FILE).read_text())["records"]
    jodi = _read_csv(root / JODI_FILE, lambda r: r.get("REF_AREA") == "CN")
    path = root / JODI_CALENDAR
    release_calendar = json.loads(path.read_text())["years"] if path.exists() else {}
    return build(gacc, nbs, jodi, cfg, release_calendar, as_of)

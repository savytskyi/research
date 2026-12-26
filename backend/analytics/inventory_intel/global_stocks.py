"""World oil stock change: observed OECD stocks vs the unobserved remainder.

Question: is the world building or drawing oil, and how much of that is observed?

No free source publishes a measured world inventory level or oil on water: the IEA's "global observed inventories"
and oil-on-water series are in the subscription Oil Market Report (built on licensed Kpler/Kayrros data). EIA STEO
table 3a publishes, in one release, the world implied stock change (supply minus consumption) and its split into:

* United States (50 states): change in US commercial stocks plus the Strategic Petroleum Reserve,
* Other OECD: change in other-OECD commercial stocks (equal to the change in the published level, checked below),
* "Other inventory draws and balance": the residual. It holds non-OECD stocks, oil on water (in transit and floating
  storage), OECD government stocks outside the US, and every supply/demand measurement error, inseparably.

STEO also publishes US and OECD commercial levels, so the US figure splits into commercial and SPR
(SPR = US total − US commercial; matches EIA weekly WCSSTUS1 month-end changes within timing differences). Oil on
water is not double counted: it is not observed anywhere here, it is only part of the residual.

All values are crude oil and other liquids (includes products, NGLs, biofuels), signed as builds (+) and draws (−),
in mb/d and in million barrels per calendar month (mb/d × days).

Release acceptance: every component of a month comes from one release, and a release is used only when, for every
checkable historical month, US + Other OECD + residual = world and Other OECD = −Δ(OECD − US commercial level)/days
(both within TOLERANCE). Before the November 2019 release "Other OECD" also held government stocks, so those releases
fail the second identity and are excluded rather than mixed in. Each month comes from the newest accepted release
that reports its world total as history. The component split also needs both commercial levels for the month
and the month before. Forecast months come only from the newest accepted release.
"""

import calendar
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from backend.analytics.supply_demand.analysis import add_months, days_in
from backend.analytics.supply_demand.data import (
    InputError as SteoInputError,
    cache_steo_rows,
    cached_steo_rows,
    historical_points,
    read_steo_release,
    steo_edition_stamps,
    steo_index,
)

from .data import steo_compatible
from backend.collectors.steo.units import flow_points

WORLD, US, OTHER_OECD, RESIDUAL = (
    "t3_stchange_world",
    "t3_stchange_us",
    "t3_stchange_ooecd",
    "t3_stchange_noecd",
)
US_LEVEL, OECD_LEVEL = "pasc_us", "pasc_oecd_t3"
FLOWS = (WORLD, US, OTHER_OECD, RESIDUAL)
LEVELS = (US_LEVEL, OECD_LEVEL)
UNCHECKED = "no month where Other OECD can be checked against the commercial level"
TOLERANCE = 0.005  # mb/d; the published rows are rounded far below this
COMPONENTS = ("us_commercial", "us_spr", "other_oecd", "residual")
STOCK_CHANGES = ("world", "observed") + COMPONENTS
EXTRACTION_VERSION = 2
EXTRACTION_DIR = Path("state/inventory_intel/global_stocks")
WINDOWS = ((1, "Latest month"), (3, "Last 3 months"), (12, "Last 12 months"))


class InputError(Exception):
    pass


def previous_month(period):
    return add_months(period, -1)


def _curve(code, meta, points):
    if code in LEVELS:
        return (
            {p["period"][:7]: float(p["value"]) for p in points}
            if steo_compatible(meta)
            else {}
        )
    if "withdrawal" not in (meta.get("context") or "").lower():
        return {}
    return {p["period"]: p["value"] for p in flow_points(points, meta)}


def components(c, period):
    """Builds (+) / draws (−) in mb/d for one month of one release's curves {code: {period: value}}; None if incomplete."""
    prev = previous_month(period)
    if any(period not in c[k] for k in FLOWS) or any(
        k not in c[code] for code in LEVELS for k in (period, prev)
    ):
        return None
    days = days_in(period)
    us_commercial = (c[US_LEVEL][period] - c[US_LEVEL][prev]) / days
    return dict(
        us_commercial=us_commercial,
        us_spr=-c[US][period] - us_commercial,
        other_oecd=-c[OTHER_OECD][period],
        residual=-c[RESIDUAL][period],
        world=-c[WORLD][period],
    )


def check_release(c):
    """None when the release satisfies both identities for every checkable historical month, else the reason."""
    checked = 0
    for period in sorted(c[WORLD]):
        if all(period in c[k] for k in FLOWS):
            gap = (
                c[US][period]
                + c[OTHER_OECD][period]
                + c[RESIDUAL][period]
                - c[WORLD][period]
            )
            if abs(gap) > TOLERANCE:
                return f"{period}: US + Other OECD + residual differs from world by {gap:+.3f} mb/d"
        prev = previous_month(period)
        if period in c[OTHER_OECD] and all(
            k in c[code] for code in LEVELS for k in (period, prev)
        ):
            level = (
                (c[OECD_LEVEL][period] - c[US_LEVEL][period])
                - (c[OECD_LEVEL][prev] - c[US_LEVEL][prev])
            ) / days_in(period)
            gap = c[OTHER_OECD][period] + level
            if abs(gap) > TOLERANCE:
                return f"{period}: Other OECD withdrawals differ from the Other OECD commercial level change by {gap:+.3f} mb/d (government stocks included)"
            checked += 1
    if not checked:
        # Without a level cross-check the historical scope of Other OECD
        # is unknown. Only the independently published total is usable.
        return UNCHECKED
    return None


def _extract_release(release, vintage):
    series = release.get("series") or {}
    points = release.get("curves") or {}
    history = {}
    for code in FLOWS + LEVELS:
        reported = (
            dict(period=p["period"][:7], value=p["value"])
            for p in historical_points(points.get(code, []))
        )
        history[code] = _curve(code, series.get(code) or {}, reported)
    problem = check_release(history) if history[WORLD] else None
    if problem == UNCHECKED:
        history = {k: history[k] if k == WORLD else {} for k in history}

    forecast = []
    if history[WORLD] and problem in (None, UNCHECKED):
        full, periods = forecast_curves(series, points)
        for period in sorted(periods):
            comp = components(full, period) if history[OTHER_OECD] else None
            forecast.append(
                _row(
                    period,
                    comp if comp is not None else {"world": -full[WORLD][period]},
                    vintage,
                    "estimate_forecast",
                )
            )
    return dict(
        source=release.get("source"),
        world_reported=bool(series.get(WORLD)),
        history=history,
        problem=problem,
        forecast=forecast,
    )


def _prepared_release(root, item, stamps, release=None):
    # Reuse the same extraction at every eligible cutoff. Keep publication
    # metadata in the index so a cache hit cannot change edition selection.
    cache = Path(root) / EXTRACTION_DIR / Path(item["file"]).name
    editions = [item]
    key = dict(
        version=EXTRACTION_VERSION,
        vintage=item["vintage"],
        sha256=item.get("sha256"),
        stamps=stamps,
    )
    cached = cached_steo_rows(cache, key, "releases")
    if cached is not None and len(cached) == 1:
        return cached[0]
    if release is None:
        release = read_steo_release(root, item)
    extraction = _extract_release(release, item["vintage"])
    cache_steo_rows(root, editions, cache, key, "releases", [extraction])
    return extraction


def prepare_release(root, item, release):
    """Populate the extraction while the STEO publisher holds the verified page."""
    return _prepared_release(root, item, steo_edition_stamps(root, [item]), release)


def load_releases(root, as_of=None):
    """Select one publication index, then reuse the checksum-verified edition extractions."""
    try:
        items, _ = steo_index(root, as_of, all_editions=True)
        # Bound concurrent metadata reads on the archive disk. Full page
        # decoding stays sequential when rebuilding missing extractions.
        if len(items) <= 8:
            stamps = steo_edition_stamps(root, items)
        else:
            with ThreadPoolExecutor(max_workers=8) as workers:
                stamps = [
                    stamp
                    for (stamp,) in workers.map(
                        partial(steo_edition_stamps, root), ([item] for item in items)
                    )
                ]
        return [
            (item, _prepared_release(root, item, [stamp]))
            for item, stamp in zip(items, stamps, strict=True)
        ]
    except (SteoInputError, OSError, ValueError) as error:
        raise InputError(str(error)) from error


def forecast_curves(series, curves):
    """Known historical and forecast inputs, plus the world forecast months."""
    full, forecast_periods = {}, set()
    for code in FLOWS + LEVELS:
        points = [
            dict(p, value=float(p["value"]))
            for p in curves.get(code, [])
            if p.get("status") in ("historical", "estimate_forecast")
            and p.get("value") is not None
        ]
        full[code] = _curve(code, series.get(code) or {}, points)
        if code == WORLD:
            forecast_periods = {
                p["period"][:7] for p in points if p["status"] == "estimate_forecast"
            } & full[code].keys()
    return full, forecast_periods


def _row(period, comp, vintage, status):
    days = days_in(period)
    mbd = dict.fromkeys(STOCK_CHANGES)
    mbd.update(comp)
    if status == "historical" and all(k in comp for k in COMPONENTS):
        mbd["observed"] = comp["us_commercial"] + comp["us_spr"] + comp["other_oecd"]
    return dict(
        period=period,
        days=days,
        vintage=vintage,
        status=status,
        mbd={k: round(v, 4) if v is not None else None for k, v in mbd.items()},
        mb={k: round(v * days, 2) if v is not None else None for k, v in mbd.items()},
    )


def summarize(rows):
    """Report each aggregate only with evidence for every month of its calendar window."""
    if not rows:
        return []
    by_period = {row["period"]: row["mb"] for row in rows}
    earliest, latest = min(by_period), max(by_period)
    windows = [
        (n, label)
        for n, label in WINDOWS
        if n != 12 or earliest <= add_months(latest, 1 - n)
    ]
    windows.append((int(latest[5:7]), f"{latest[:4]} to date"))
    out = []
    for n, label in windows:
        periods = [add_months(latest, offset) for offset in range(1 - n, 1)]
        span = [by_period.get(period, {}) for period in periods]
        days = sum(days_in(period) for period in periods)
        missing = {
            k: [p for p, values in zip(periods, span) if values.get(k) is None]
            for k in STOCK_CHANGES
        }
        mb = {
            k: None if missing[k] else round(sum(values[k] for values in span), 1)
            for k in STOCK_CHANGES
        }
        out.append(
            dict(
                label=label,
                months=n,
                start=periods[0],
                end=latest,
                mb=mb,
                mbd={
                    k: round(v / days, 3) if v is not None else None
                    for k, v in mb.items()
                },
                coverage=dict(
                    missing_world_months=missing["world"],
                    missing_component_months=sorted(
                        {p for k in COMPONENTS for p in missing[k]}
                    ),
                ),
            )
        )
    return out


def signed(v, digits):
    text = f"{abs(v):.{digits}f}"
    return text if float(text) == 0 else ("+" if v > 0 else "\u2212") + text


def month_label(period):
    return f"{calendar.month_abbr[int(period[5:7])]} {period[:4]}"


def direction(mb, stable):
    return "build" if mb > stable else "draw" if mb < -stable else "roughly flat"


def reading(summary, stable_mb):
    """Descriptive sentence for the last three calendar months; never calls the residual observed."""
    s = next(
        (x for x in summary if x["months"] == 3 and x["label"] == "Last 3 months"), None
    )
    if s is None or s["mb"]["world"] is None:
        return None
    w, o, r = s["mb"]["world"], s["mb"]["observed"], s["mb"]["residual"]
    head = f"{month_label(s['start'])} to {month_label(s['end'])}: the world balance implies a {direction(w, stable_mb)} of {abs(w):.0f} mb ({signed(s['mbd']['world'], 2)} mb/d)."
    missing = s["coverage"]["missing_component_months"]
    if missing:
        months = ", ".join(month_label(p) for p in missing)
        return dict(
            headline=head,
            text=f"Component coverage is incomplete for {months}.",
            caveat=None,
        )
    text = (
        f"Observed OECD stocks (US commercial and SPR, other OECD commercial) show a {direction(o, stable_mb)} of {abs(o):.0f} mb. "
        f"The remaining {signed(r, 0)} mb is an unobserved residual, not a measured inventory: it may reflect non-OECD stocks, oil on water, other OECD government stocks or balance error, inseparably."
    )
    caveat = None
    if abs(r) > abs(o) and abs(r) > stable_mb:
        caveat = "Most of the implied change is outside observed stocks, so this period cannot be confirmed from inventory data."
    if (o > stable_mb and w < -stable_mb) or (o < -stable_mb and w > stable_mb):
        caveat = (
            "Observed OECD stocks and the world balance point in opposite directions."
        )
    return dict(headline=head, text=text, caveat=caveat)


def build(root, as_of=None, stable_mb=5.0):
    accepted, excluded, malformed = [], [], []
    for edition, extraction in load_releases(root, as_of):
        if not extraction["world_reported"]:
            continue
        if not extraction["history"][WORLD]:
            malformed.append(edition["vintage"])
        elif (problem := extraction["problem"]) not in (None, UNCHECKED):
            excluded.append(dict(vintage=edition["vintage"], reason=problem))
        else:
            accepted.append((edition, extraction))
    if not accepted:
        if not excluded:
            raise InputError(
                "no STEO release with verified world stock change was published by the requested date"
            )
        raise InputError("no STEO release passes the stock-change identities")
    rows, chosen = {}, set()
    for edition, extraction in reversed(accepted):  # newest world total wins each month
        curves = extraction["history"]
        periods = set().union(*(curves[k] for k in FLOWS))
        for period in periods:
            if period in rows and rows[period]["mb"]["world"] is not None:
                continue
            if period in curves[WORLD]:
                comp = components(curves, period)
                if comp is None:
                    comp = {"world": -curves[WORLD][period]}
                rows[period] = _row(period, comp, edition["vintage"], "historical")
                chosen.add(edition["file"])
            elif period not in rows:
                # Other historical flows establish the period even if its world total is missing.
                rows[period] = _row(period, {}, edition["vintage"], "historical")
    history = [rows[p] for p in sorted(rows)]
    newest, extraction = accepted[-1]
    newest_vintage = newest["vintage"]
    historical = extraction["history"]
    last = history[-1]["period"] if history else ""
    forecast = [row for row in extraction["forecast"] if row["period"] > last]
    level = None
    period = max(
        historical[OECD_LEVEL].keys() & historical[US_LEVEL].keys(), default=None
    )
    if period is not None:
        level = dict(
            period=period,
            status="historical",
            oecd_commercial_mb=round(historical[OECD_LEVEL][period], 1),
            us_commercial_mb=round(historical[US_LEVEL][period], 1),
        )
    summary = summarize(history)
    first_accepted = accepted[0][0]["vintage"]
    return dict(
        title="World oil stock change: observed vs implied",
        unit="mb/d",
        volume_unit="million barrels",
        history=history,
        forecast=forecast,
        summary=summary,
        reading=reading(summary, stable_mb),
        oecd_level=level,
        stable_mb=stable_mb,
        source=dict(
            name="EIA Short-Term Energy Outlook, table 3a",
            newest_release=newest_vintage,
            released=newest["released"],
            url=extraction["source"],
            releases_used=len(chosen),
            first_accepted_release=first_accepted,
            excluded_releases=len(excluded) + len(malformed),
            excluded_example=(excluded[-1] if excluded else None),
        ),
        coverage=dict(
            first_period=history[0]["period"] if history else None,
            last_period=history[-1]["period"] if history else None,
            months=sum(r["mb"]["world"] is not None for r in history),
            forecast_through=forecast[-1]["period"] if forecast else None,
        ),
        point_in_time=as_of is not None,
    )

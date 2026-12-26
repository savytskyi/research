"""Precomputed, release-specific dashboard data; no browser history joins."""

import calendar
import re
from datetime import date

from backend.collectors.steo.publication import available_at, edition_boundaries
from backend.collectors.steo.units import FLOW_CODE, WORLD_FLOWS, flow_points

LIMITATIONS = [
    "Historical means EIA reported history; it can include estimates and later revisions. Gray or italic cells are estimates/forecasts, not observations.",
    "Supply minus consumption is an implied global inventory build (+) or draw (−), not measured worldwide stocks. Monthly volume uses calendar days.",
    "Only published country values are included; missing forecasts remain absent. Country and region series overlap and must not be summed together.",
    "Errors compare an ex-ante forecast with the latest subsequently reported value in the stored archive with a matching definition. Reported history is revisable, not final actuals.",
    "Vintage spread measures revisions across EIA releases, not a probability interval or independent forecaster disagreement. Market-implied uncertainty is separately sourced where published.",
    "Archive gaps, rejected workbooks and missing series are explicit. Missing Brent values in older releases are not inferred from WTI.",
]


def _flow(release, code):
    return flow_points(
        release["values"].get(code, []), release.get("series", {}).get(code, {})
    )


def balance(release):
    return _balance({code: _flow(release, code) for code in WORLD_FLOWS})


def _balance(values):
    supply = {p["period"]: p for p in values.get("papr_world", [])}
    demand = {p["period"]: p for p in values.get("patc_world", [])}
    return [
        {
            "period": period,
            "value": p["value"] - demand[period]["value"],
            "volume": (p["value"] - demand[period]["value"])
            * calendar.monthrange(*map(int, period.split("-")))[1],
            "status": "historical"
            if p["status"] == demand[period]["status"] == "historical"
            else "estimate_forecast",
        }
        for period, p in supply.items()
        if period in demand
    ]


def definition(release, code):
    if code == "balance":
        return tuple(
            release["series"].get(c, {}).get("definition") for c in WORLD_FLOWS
        )
    return release["series"].get(code, {}).get("definition")


def _prepare_flows(release):
    series = release["series"].copy()
    values = release["values"].copy()
    notes = list(release.get("coverage_notes", []))
    for code, points in release["values"].items():
        if not FLOW_CODE.match(code):
            continue
        meta = series.get(code, {})
        validated = _flow(release, code)
        if len(validated) != len(points):
            notes.append(
                f"{code}: withheld {len(points) - len(validated)} points with unverified flow units or periods."
            )
        if validated:
            values[code] = validated
            series[code] = {**meta, "unit": "mb/d"}
            if meta["unit"] != "mb/d":
                series[code]["original_unit"] = meta["unit"]
        else:
            values.pop(code)
            series.pop(code, None)
    return {**release, "values": values, "series": series, "coverage_notes": notes}


def build_pages(releases, *, all_editions=False):
    releases = [_prepare_flows(release) for release in releases]
    boundaries = list(edition_boundaries(releases))
    unranked = [release for release in releases if available_at(release) is None]
    for _, _, rows, ordered in boundaries:
        if not ordered:
            unranked.extend(rows)
    ordered = [
        (vintage, instant, release)
        for vintage, instant, _, editions in sorted(
            boundaries, key=lambda group: group[1]
        )
        for release in editions or [None]
    ] + [(release["vintage"], None, release) for release in unranked]
    values_by_edition = {
        id(r): {**r["values"], "balance": _balance(r["values"])} for r in releases
    }
    # Keep earlier observations as evidence when a later workbook omits a
    # period. Ranking by issue month then edition gives the latest report as of
    # a reader's cutoff without erasing any of the earlier comparisons.
    reported = {}
    observed_keys = {}
    for vintage, instant, _, editions in boundaries:
        keys = observed_keys.setdefault(vintage, set())
        if not editions:
            for key in keys:
                reported[key].append((vintage, instant, None))
            keys.clear()
        for release in editions:
            for code, points in values_by_edition[id(release)].items():
                key = (code, definition(release, code))
                for point in points:
                    if point["status"] == "historical":
                        observed_key = (*key, point["period"])
                        keys.add(observed_key)
                        reported.setdefault(observed_key, []).append(
                            (vintage, instant, point["value"])
                        )
    pages, ranges = [], {}
    prior_forecasts = {}
    available, current = {}, {}
    spread_codes = {"papr_world", "patc_world", "brepuus", "wtipuus", "balance"}
    for vintage, instant, release in ordered:
        if release is None:
            available.pop(vintage, None)
            current.pop(vintage, None)
            for key in prior_forecasts.pop(vintage, ()):
                ranges[key].pop(vintage)
            continue
        y, m = map(int, vintage.split("-"))
        prior_month = date(y - (m == 1), 12 if m == 1 else m - 1, 1).strftime("%Y-%m")
        previous = available.get(prior_month) if instant is not None else None
        values = values_by_edition[id(release)]
        prior_values = values_by_edition[id(previous)] if previous else {}
        if instant is not None:
            available[vintage] = release
            for key in prior_forecasts.get(vintage, ()):
                ranges[key].pop(vintage)
        edition_forecasts = prior_forecasts[vintage] = set()
        series = {
            **release["series"],
            "balance": {
                "label": "Global supply minus demand",
                "unit": "mb/d",
                "definition": "balance-v1",
                "table": "derived",
                "context": "Petroleum and other liquids",
                "notes": [],
            },
        }
        if not values["balance"]:
            values = {
                code: points for code, points in values.items() if code != "balance"
            }
            series.pop("balance")
        curves, errors, spreads = {}, [], []
        for code, points in values.items():
            prior = {p["period"]: p for p in prior_values.get(code, [])}
            compatible = previous is not None and definition(
                previous, code
            ) == definition(release, code)
            output = []
            for p in points:
                q = prior.get(p["period"]) if compatible else None
                row = {key: value for key, value in p.items() if key != "cell"}
                row.update(
                    previous=q["value"] if q else None,
                    revision=p["value"] - q["value"] if q else None,
                    previous_status=q["status"] if q else None,
                )
                if code == "balance":
                    row.update(
                        previous_volume=q["volume"] if q else None,
                        volume_revision=p["volume"] - q["volume"] if q else None,
                    )
                output.append(row)
                period = p["period"]
                if (
                    instant is None
                    or p["status"] != "estimate_forecast"
                    or period < vintage
                ):
                    continue
                key = (code, definition(release, code), period)
                comparisons = [
                    [reported_vintage, actual_at.isoformat(), actual]
                    for reported_vintage, actual_at, actual in reported.get(key, [])
                    if reported_vintage > vintage and actual_at > instant
                ]
                if comparisons and (all_editions or comparisons[-1][2] is not None):
                    reported_vintage, reported_at, actual = comparisons[-1]
                    error = {
                        "series": code,
                        "period": period,
                        "forecast": p["value"],
                        "reported": actual,
                        "error": p["value"] - actual if actual is not None else None,
                        "reported_vintage": reported_vintage,
                        "reported_available_at": reported_at,
                    }
                    if all_editions and len(comparisons) > 1:
                        error["reported_editions"] = comparisons
                    errors.append(error)
                if code in spread_codes:
                    editions = ranges.setdefault(key, {})
                    editions[vintage] = p["value"]
                    edition_forecasts.add(key)
                    sample = [
                        value
                        for edition, value in editions.items()
                        if edition <= vintage
                    ]
                    if len(sample) >= 2:
                        spreads.append(
                            {
                                "series": code,
                                "period": period,
                                "count": len(sample),
                                "min": min(sample),
                                "max": max(sample),
                                "range": max(sample) - min(sample),
                            }
                        )
            curves[code] = output
        table_notes = {meta["table"]: meta["notes"] for meta in series.values()}
        series = {
            code: {key: value for key, value in meta.items() if key != "notes"}
            for code, meta in series.items()
        }
        page = {
            "coverage_notes": release.get("coverage_notes", []),
            "classification_warnings": release.get("classification_warnings", []),
            "table_notes": table_notes,
            "vintage": vintage,
            "released": release.get("released"),
            "publication": release.get("publication"),
            "source": release["url"],
            "sha256": release["sha256"],
            "previous_vintage": previous["vintage"] if previous else None,
            "series": series,
            "curves": curves,
            "errors": errors,
            "spreads": spreads,
            "limitations": LIMITATIONS,
        }
        pages.append(page)
        if instant is not None or (
            available_at(release) is None and vintage not in available
        ):
            current[vintage] = page
    if all_editions:
        return pages
    return dict(sorted(current.items()))


OPEC_SEASONAL_FIRST_YEAR = 2021
# Aggregates are published to 0.001 mb/d and country rows to 0.01 mb/d; a splice must reproduce the newest
# release's settled overlapping history within this tolerance or it is refused.
SPLICE_TOLERANCE = 0.01
# Months this close to the older release are still being revised by EIA; they are reported, not used to verify.
SETTLED_MONTHS = 12


def _note_list(text):
    """'A, B, and C' / 'A and B' -> names."""
    return [
        name.strip()
        for name in re.split(r",\s*(?:and\s+)?|\s+and\s+", text)
        if name.strip()
    ]


def opec_members(release, code="copr_opec"):
    """OPEC member list from the release's own OPEC footnote on `code`, or None when it is not published."""
    for note in release["series"].get(code, {}).get("notes", []):
        match = re.match(
            r"\(\w\) OPEC = Organization of the Petroleum Exporting Countries: (.+?)\.?$",
            note.strip(),
        )
        if match:
            return sorted(_note_list(match[1]))
    return None


def opec_plus_members(release):
    """OPEC+ participants from the release's own table 3d footnotes: OPEC members subject to the OPEC+ agreements plus
    the listed other participants, or None when any of those footnotes is missing."""
    opec, others, exempt = opec_members(release, "copr_opecplus"), None, None
    for note in release["series"].get("copr_opecplus", {}).get("notes", []):
        if match := re.match(
            r"\(\w\) OPEC\+ total = OPEC members subject to OPEC\+ agreements plus (.+?)\.?$",
            note.strip(),
        ):
            others = _note_list(match[1])
        elif match := re.match(
            r"\(\w\) (.+?) (?:are|is) not s\w+ to the OPEC\+ agreements\.?$",
            note.strip(),
        ):
            exempt = _note_list(match[1])
    if opec is None or others is None or exempt is None:
        return None
    return sorted((set(opec) - set(exempt)) | set(others))


def _historical(release, code):
    return {
        p["period"]: p["value"]
        for p in _flow(release, code)
        if p["status"] == "historical"
    }


def _crude_seasonal(
    releases, code, label, members_of, first_year=OPEC_SEASONAL_FIRST_YEAR
):
    """Monthly crude production of a membership aggregate (`code`, mb/d) for calendar-year overlays, in one
    membership definition (`members_of(release)`).

    EIA restates OPEC and OPEC+ history to the current membership in every release, so the newest release defines the
    members for every year. Months older than the newest release's window come from the newest older release that reports
    them, minus the published crude rows of countries that are no longer members. The splice is used only when the
    adjusted older release reproduces every settled overlapping month (at least SETTLED_MONTHS before the older
    release) of the newest release within SPLICE_TOLERANCE; differences in newer months are ordinary revisions.
    Reported history only; estimates and forecasts are excluded.
    """
    releases = sorted(
        (r for r in releases if _historical(r, code)), key=lambda r: r["vintage"]
    )
    if not releases:
        return None
    latest = releases[-1]
    start = f"{first_year}-01"
    history = {m: v for m, v in _historical(latest, code).items() if m >= start}
    if not history:
        return None
    members = members_of(latest)
    points = {
        m: {"period": m, "value": v, "vintage": latest["vintage"]}
        for m, v in history.items()
    }
    splice, notes = None, []
    earliest = min(history)
    older = next(
        (
            r
            for r in reversed(releases[:-1])
            if any(start <= m < earliest for m in _historical(r, code))
        ),
        None,
    )
    if earliest > start and older is not None:
        old_members = members_of(older)
        removed = sorted(set(old_members or []) - set(members or []))
        codes = {
            meta["label"]: c
            for c, meta in older["series"].items()
            if c.startswith("copr_") and meta.get("table") == "3dtab"
        }
        problem = None
        if members is None or old_members is None:
            problem = "a release does not publish its member list"
        elif set(members) - set(old_members):
            problem = f"the {older['vintage']} release lacks members {', '.join(sorted(set(members) - set(old_members)))}"
        elif any(name not in codes for name in removed):
            problem = f"the {older['vintage']} release has no crude row for {', '.join(n for n in removed if n not in codes)}"
        adjusted = {}
        if problem is None:
            removed_rows = [_historical(older, codes[name]) for name in removed]
            for month, value in _historical(older, code).items():
                if month >= start and all(month in row for row in removed_rows):
                    adjusted[month] = value - sum(row[month] for row in removed_rows)
            y, m = map(int, older["vintage"].split("-"))
            settled_before = f"{y - SETTLED_MONTHS // 12}-{m:02d}"
            overlap = sorted(set(adjusted) & set(history))
            settled = [m for m in overlap if m < settled_before]
            difference = max(
                (abs(adjusted[m] - history[m]) for m in settled), default=None
            )
            revised = max((abs(adjusted[m] - history[m]) for m in overlap), default=0)
            gap = sorted(m for m in adjusted if m < earliest)
            if not settled:
                problem = f"the {older['vintage']} release has no settled month in common with {latest['vintage']} to verify the splice"
            elif difference > SPLICE_TOLERANCE:
                problem = f"the adjusted {older['vintage']} release differs from {latest['vintage']} by up to {difference:.3f} mb/d over {len(settled)} settled common months"
            elif gap:
                splice = {
                    "vintage": older["vintage"],
                    "released": older["released"],
                    "source": older["url"],
                    "months": gap,
                    "removed_members": removed,
                    "verified_months": [settled[0], settled[-1]],
                    "verified_count": len(settled),
                    "max_abs_difference": round(difference, 4),
                    "max_recent_revision": round(revised, 4),
                }
                points.update(
                    {
                        m: {
                            "period": m,
                            "value": round(adjusted[m], 3),
                            "vintage": older["vintage"],
                        }
                        for m in gap
                    }
                )
        if problem:
            notes.append(f"Months before {earliest} are not shown: {problem}.")
    rows = [points[m] for m in sorted(points)]
    return {
        "series": code,
        "label": label,
        "table": latest["series"][code].get("table"),
        "unit": "mb/d",
        "members": members,
        "definition": latest["series"][code].get("definition"),
        "vintage": latest["vintage"],
        "released": latest["released"],
        "source": latest["url"],
        "first_month": rows[0]["period"],
        "latest_month": rows[-1]["period"],
        "splice": splice,
        "notes": notes,
        "points": rows,
    }


def opec_crude_seasonal(releases):
    """OPEC (table 3a `copr_opec`); OPEC+ rows are never used."""
    return _crude_seasonal(
        releases, "copr_opec", "OPEC crude oil production", opec_members
    )


def opec_plus_crude_seasonal(releases):
    """OPEC+ (table 3d `copr_opecplus`): OPEC members subject to the OPEC+ agreements plus the other participants."""
    return _crude_seasonal(
        releases, "copr_opecplus", "OPEC+ crude oil production", opec_plus_members
    )

"""Point-in-time calculations with explicit target and forecast definitions."""

from datetime import date
import calendar

from backend.collectors.opec.publication import previous_month

METHODOLOGY = [
    "Copyright OPEC. Secondary-source estimates and direct communications are separate, revisable series; neither measures capacity.",
    "Country changes use adjacent months within the selected report. Published changes may differ by rounding; gaps are not filled.",
    "Target deviations are secondary-source crude production minus an explicitly applicable net required level. Positive = above target. Formal ceilings alone are not net voluntary targets.",
    "Targets are selected using their announcement date and full-month effective interval. Missing targets, exemptions and compensation schedules are never treated as zero.",
    "Forecast revisions compare identical definitions, regions and periods in consecutive monthly reports only. Annual and quarterly forecasts are not monthly observations.",
    "Non-DoC liquids excludes Declaration of Cooperation participants; it is not non-OPEC supply. OPEC totals retain the membership of each source report.",
    "Footnoted direct-communication cells are unclassified and excluded from production comparisons pending review of their notes.",
    "EIA STEO differences require an explicitly reviewed definition mapping and equal aggregation period; no automatic mapping is currently certified.",
]


def target_for(targets, country, period, as_of):
    year, month = map(int, period.split("-"))
    first = period + "-01"
    last = f"{period}-{calendar.monthrange(year, month)[1]:02}"
    eligible = [
        t
        for t in targets
        if t["country"] == country
        and t["announced"] <= as_of
        and t["effective_from"] <= first
        and t["effective_to"] >= last
        and t["kind"] in {"net_required", "exemption"}
    ]
    if not eligible:
        return None
    newest = max(t["announced"] for t in eligible)
    selected = [t for t in eligible if t["announced"] == newest]
    if len(selected) != 1:
        raise ValueError("Ambiguous applicable target")
    return selected[0]


def forecast_revisions(release, previous):
    def key(row):
        return row["definition"], row["region"], row["period"], row.get("unit")

    old = {
        key(row): row["value"]
        for row in (previous or {}).get("forecasts", [])
        if row.get("unit") == "mb/d" and row.get("value") is not None
    }
    return [
        {
            **row,
            "previous": old.get(key(row)),
            "revision": row["value"] - old[key(row)]
            if key(row) in old and row.get("value") is not None
            else None,
        }
        for row in release.get("forecasts", [])
    ]


def build_pages(releases, targets):
    pages = {}
    previous = None
    for release in sorted(releases, key=lambda r: r["vintage"]):
        vintage = release["vintage"]
        consecutive = previous is not None and previous["vintage"] == previous_month(
            vintage
        )
        revisions = forecast_revisions(release, previous if consecutive else None)
        points = {
            (r["basis"], r["country"], r["period"]): r for r in release["production"]
        }
        production = []
        for r in release["production"]:
            y, m = map(int, r["period"].split("-"))
            prior = points.get(
                (
                    r["basis"],
                    r["country"],
                    f"{y - (m == 1)}-{12 if m == 1 else m - 1:02}",
                )
            )
            comparable = (
                prior
                and prior.get("unit") == r.get("unit") == "tb/d"
                and prior["quantity"] == r["quantity"] == "crude_production"
                and prior["value"] is not None
                and r["value"] is not None
            )
            target = (
                target_for(targets, r["country"], r["period"], release["released"])
                if r["basis"] == "secondary"
                and r.get("unit") == "tb/d"
                and r.get("quantity") == "crude_production"
                else None
            )
            if target and target.get("unit") != "tb/d":
                target = None
            deviation = (
                r["value"] - target["value"]
                if target
                and target["kind"] == "net_required"
                and r["value"] is not None
                else None
            )
            production.append(
                {
                    **r,
                    "change": r["value"] - prior["value"] if comparable else None,
                    "target": target["value"] if target else None,
                    "target_source": target["source"] if target else None,
                    "target_status": target["kind"] if target else "unavailable",
                    "deviation": deviation,
                }
            )
        pages[vintage] = {
            **release,
            "production": production,
            "forecasts": revisions,
            "targets": [t for t in targets if t["announced"] <= release["released"]],
            "methodology": METHODOLOGY,
            "steo_differences": [],
            "steo_status": "Unavailable: no reviewed matching definitions",
            "previous_vintage": previous["vintage"] if consecutive else None,
        }
        previous = release
    return pages


def freshness(latest, today=None):
    if latest is None:
        return "unavailable"
    return (
        "stale"
        if ((today or date.today()) - date.fromisoformat(latest + "-01")).days > 65
        else "current"
    )

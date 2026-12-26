"""Calendar-safe analytics and reporting coverage from already collected data."""

from datetime import datetime, timezone
import calendar
import json
from pathlib import Path
from backend.storage.path_io import read_data_rows
from backend.collectors.official_production.io import (
    atomic_write_json,
    atomic_write_bytes,
    sha,
    read_bytes,
    read_text,
)
from backend.collectors.official_production.validate import read_snapshot
from backend.collectors.steo.publication import publication_evidence


def shift(period, months):
    y, m = map(int, period.split("-"))
    n = y * 12 + m - 1 + months
    return f"{n // 12:04}-{n % 12 + 1:02}"


def analytics(points):
    lookup = {p["period"]: p["value"] for p in points}
    result = []
    for p in points:
        value = p["value"]
        period = p["period"]
        row = dict(p)
        for key, lag in (("mom", 1), ("yoy", 12)):
            prior = lookup.get(shift(period, -lag))
            row[key] = (
                value - prior if value is not None and prior is not None else None
            )
            row[key + "_pct"] = (
                100 * (value / prior - 1)
                if value is not None and prior not in (None, 0)
                else None
            )
        for window in (3, 12):
            values = [lookup.get(shift(period, -i)) for i in range(window)]
            row[f"ma{window}"] = (
                sum(values) / window if all(v is not None for v in values) else None
            )
        result.append(row)
    return result


def coverage(points, now=None):
    first, last = points[0]["period"], points[-1]["period"]
    expected = []
    month = first
    while month <= last:
        expected.append(month)
        month = shift(month, 1)
    lookup = {p["period"]: p["value"] for p in points}
    last_value = next(
        (p["period"] for p in reversed(points) if p["value"] is not None), None
    )
    freshness_period = last_value or last
    end = datetime(
        int(freshness_period[:4]),
        int(freshness_period[5:]),
        calendar.monthrange(int(freshness_period[:4]), int(freshness_period[5:]))[1],
        tzinfo=timezone.utc,
    )
    age = max(0, ((now or datetime.now(timezone.utc)) - end).days)
    recent = [p["contributors"] for p in points if p["period"] >= shift(last, -11)]
    return dict(
        age_days=age,
        last_value_period=last_value,
        freshness="unavailable"
        if last_value is None
        else "stale"
        if age > 150
        else "current",
        recent_max_contributors=max(recent),
        possible_partial_latest=points[-1]["contributors"] < max(recent),
        first=first,
        last=last,
        expected_months=len(expected),
        reported_months=sum(lookup.get(p) is not None for p in expected),
        missing_months=[p for p in expected if lookup.get(p) is None],
        latest_contributors=points[-1]["contributors"],
    )


def jodi_value(row):
    import math

    if (
        row.get("UNIT_MEASURE") != "KBD"
        or row.get("ENERGY_PRODUCT") != "CRUDEOIL"
        or row.get("FLOW_BREAKDOWN") != "INDPROD"
    ):
        raise ValueError("Unexpected JODI comparison definition")
    raw = row.get("OBS_VALUE", "").strip()
    if raw.lower() in ("", "nan", "na", "null", ".."):
        return None
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite JODI comparison value")
    return value


def common_growth_period(contributions, countries=("CA", "BR", "NO")):
    periods = None
    for country in countries:
        available = {
            p["period"]
            for p in contributions
            if p["country"] == country and p["growth_kbd"] is not None
        }
        periods = available if periods is None else periods & available
    return max(periods) if periods else None


def jodi_comparisons(series, jodi):
    """Use only the verified ANP oil+condensate / JODI crude boundary.

    Residuals compare latest revised histories, not historical release vintages.
    CA condensate type, NO net-saleable and UK mass boundaries remain unbridged.
    """
    candidates = [
        s
        for s in series
        if s["source"] == "ANP"
        and s["country"] == "BR"
        and s["area"] == "national"
        and s["metric"] == "production"
        and s["product"] == "crude_and_condensate"
        and s["unit"] == "kb/d"
    ]
    if len(candidates) > 1:
        raise ValueError("Ambiguous ANP national comparison")
    if not candidates:
        return []
    official = candidates[0]
    points = {p["period"]: p["value"] for p in official["points"]}
    reference_points = {}
    for row in jodi:
        if row["country"] != "BR":
            continue
        period = row["period"]
        if period in reference_points:
            raise ValueError("Duplicate JODI Brazil production month")
        reference_points[period] = row["value"]
    if not reference_points:
        return []
    result = []
    for period in sorted(set(points) | set(reference_points)):
        actual = points.get(period)
        reference = reference_points.get(period)
        difference = None if actual is None or reference is None else actual - reference
        result.append(
            dict(
                country="BR",
                period=period,
                official_value=actual,
                jodi_value=reference,
                difference_kbd=difference,
                difference_pct=None
                if difference is None or reference == 0
                else 100 * difference / reference,
                unit="kb/d",
                series_id=official["source_series_id"],
                definition="ANP oil plus condensate, excluding NGL, versus JODI crude including lease condensate and excluding NGL. Residual = ANP minus JODI. Latest revised histories; reporting methods and revisions can differ.",
            )
        )
    return sorted(result, key=lambda p: p["period"])


def prepare(root, state):
    root = Path(root)
    series = []
    for name, health in sorted(state["files"].items()):
        if not health.get("clean_sha256"):
            continue
        data = read_snapshot(root, name, health)
        for s in data["series"]:
            points = analytics(s["points"])
            series.append(
                {
                    **s,
                    "points": points,
                    "coverage": coverage(points),
                    "source_url": data["url"],
                    "captured_at": data["captured_at"],
                    "poll_status": health.get("status", "unknown"),
                }
            )
    comparisons = []
    jodi = root / "data/clean/jodi/crude_production_kbd.csv"
    for row in read_data_rows(jodi):
        if row["REF_AREA"] in ("CA", "BR", "NO", "GB"):
            comparisons.append(
                dict(
                    source="JODI",
                    country=row["REF_AREA"],
                    period=row["TIME_PERIOD"],
                    value=jodi_value(row),
                    unit="kb/d",
                    definition="Reported JODI CRUDEOIL/INDPROD; definition alignment required before computing a difference.",
                )
            )
    # Reuse preserved STEO vintages; do not fetch or copy a second forecast archive.
    forecasts = []
    manifest = root / "data/clean/steo/manifest.json"
    if manifest.exists():
        steo = json.loads(read_text(manifest))
        releases, issues = steo.get("releases", {}), steo.get("published_issues", {})
        for vintage, item in sorted(releases.items())[-24:]:
            if not item.get("file"):
                continue
            if Path(item["file"]).name != item["file"]:
                raise ValueError("Invalid STEO release path")
            path = manifest.parent / item["file"]
            if not path.exists():
                continue
            content = read_bytes(path)
            if (
                item.get("normalized_sha256")
                and sha(content) != item["normalized_sha256"]
            ):
                raise ValueError("STEO comparison release checksum mismatch")
            d = json.loads(content)
            if d.get("vintage", vintage) != vintage:
                raise ValueError("STEO comparison vintage mismatch")
            released = publication_evidence(
                vintage,
                d.get("archive_listed_date") or item.get("archive_listed_date"),
                issues.get(vintage, {}).get("date"),
                d.get("fetched_at_utc"),
            )["published_date"]
            for country, key in (
                ("CA", "papr_ca"),
                ("BR", "papr_br"),
                ("NO", "papr_no"),
                ("GB", "papr_uk"),
            ):
                meta = d.get("series", {}).get(key)
                if not meta:
                    continue
                if meta["unit"] != "mb/d":
                    raise ValueError("Unexpected STEO country forecast unit")
                for p in d.get("values", {}).get(key, []):
                    if p.get("status") != "forecast" and not (
                        p.get("status") == "estimate_forecast" and p["period"] > vintage
                    ):
                        continue
                    forecasts.append(
                        dict(
                            country=country,
                            vintage=vintage,
                            released=released,
                            period=p["period"],
                            value=p["value"],
                            unit=meta["unit"],
                            definition=meta.get("context", ""),
                            notes=meta.get("notes", []),
                        )
                    )
    # Growth contributions in kb/d retain product identity. No percentage of global
    # non-OPEC growth: the four-country panel is not a global denominator.
    contributions = []
    for s in series:
        if (
            s["area"] == "national"
            and s["metric"] == "production"
            and s["unit"] == "kb/d"
            and s["source_series_id"].split("/")[1]
            in (
                "Crude oil production",
                "Condensate",
                "Pentanes plus",
                "petroleo",
                "prfPrdOilNetMillSm3",
                "prfPrdCondensateNetMillSm3",
                "prfPrdNGLNetMillSm3",
            )
        ):
            for p in s["points"]:
                contributions.append(
                    dict(
                        country=s["country"],
                        product=s["product"],
                        source=s["source"],
                        period=p["period"],
                        growth_kbd=p["yoy"],
                        mom_kbd=p["mom"],
                        series_id=s["source_series_id"],
                    )
                )
    payload = dict(
        schema_version=1,
        published_at=datetime.now(timezone.utc).isoformat(),
        sources=state["files"],
        series=series,
        jodi=comparisons,
        forecasts=forecasts,
        contributions=contributions,
        jodi_comparisons=jodi_comparisons(series, comparisons),
        limitations=[
            "Country growth is an absolute contribution in kb/d by published product. This panel does not cover all non-OPEC supply; no global percentage or mixed-product sum is calculated.",
            "Numerical JODI residuals are available for Brazil only: ANP metadata confirms oil plus condensate excluding NGL. Canada condensate type, Norway net-saleable and UK mass boundaries remain unbridged.",
            (
                "The comparison panel exposes the last 24 locally preserved STEO vintages. Gray "
                "estimate/forecast cells are included only for months after the release month, excluding "
                "contemporaneous estimates; older vintages remain in the existing STEO archive. STEO "
                "country forecasts cover petroleum and other liquids including processing gains. The "
                "collected national oil series do not match this boundary; forecast errors are deliberately "
                "unavailable."
            ),
            "Source capture dates are not historical release dates. Revision archives begin at first collection.",
            "Field counts describe reported contributors, not proof that every active field has reported. Recent field totals may be incomplete.",
        ],
    )
    # Index carries only the latest point; histories are immutable, lazy-loaded shards.
    index_series = []
    for s in series:
        content = json.dumps(
            {"source_series_id": s["source_series_id"], "points": s["points"]},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        digest = sha(content)
        filename = f"history/{digest}.json"
        path = root / "data/clean/official_production/prepared" / filename
        if not path.exists() or sha(read_bytes(path)) != digest:
            atomic_write_bytes(path, content)
        index_series.append(
            {
                **s,
                "points": s["points"][-1:],
                "history_file": filename,
                "history_sha256": digest,
            }
        )
    payload["series"] = index_series
    payload["growth_period"] = common_growth_period(contributions)
    payload["growth_countries"] = sorted(
        {
            p["country"]
            for p in contributions
            if p["period"] == payload["growth_period"] and p["growth_kbd"] is not None
        }
    )
    payload["missing_growth_countries"] = [
        c for c in ("CA", "BR", "NO", "GB") if c not in payload["growth_countries"]
    ]
    payload["comparison_status"] = {
        c: "Numerical comparison unavailable: product definitions have not been reconciled."
        for c in ("CA", "NO", "GB")
    }
    payload["comparison_status"]["BR"] = (
        "Verified oil-plus-condensate boundary; residuals use the locally collected JODI history."
    )
    atomic_write_bytes(
        root / "data/clean/official_production/prepared/production.json",
        json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode(),
    )
    atomic_write_json(
        dict(
            published_at=payload["published_at"],
            sources=state["files"],
            series=[
                {
                    k: s[k]
                    for k in (
                        "source_series_id",
                        "source",
                        "country",
                        "product",
                        "area",
                        "coverage",
                    )
                }
                for s in series
            ],
            limitations=payload["limitations"],
        ),
        root / "reports/official_production_completeness.json",
    )

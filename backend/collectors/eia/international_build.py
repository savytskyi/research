"""Prepare frontend coverage, calendar changes and explicitly unmatched source comparisons."""

from pathlib import Path
import json
import hashlib
import uuid
import shutil
import math
from datetime import datetime, timezone, timedelta
import pandas as pd
from backend.collectors.eia.international_integrity import (
    PRODUCTS,
    REGIONS,
    country_map,
    PRIORITY,
    NOTE,
    SERIES_KEY,
    validate,
)
from backend.collectors.eia.petroleum_build import indicators

OPEC_COUNTRIES = {
    "Algeria": "DZ",
    "Angola": "AO",
    "Congo": "CG",
    "Equatorial Guinea": "GQ",
    "Gabon": "GA",
    "Iran": "IR",
    "Iraq": "IQ",
    "Kuwait": "KW",
    "Libya": "LY",
    "Nigeria": "NG",
    "Saudi Arabia": "SA",
    "United Arab Emirates": "AE",
    "Venezuela": "VE",
    "Ecuador": "EC",
    "Qatar": "QA",
    "Indonesia": "ID",
    "Azerbaijan": "AZ",
    "Bahrain": "BH",
    "Brunei": "BN",
    "Kazakhstan": "KZ",
    "Malaysia": "MY",
    "Mexico": "MX",
    "Oman": "OM",
    "Russia": "RU",
    "Sudan": "SD",
    "South Sudan": "SS",
}
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_csv


def comparison_inputs(root, source):
    others = []
    if source == "JODI":
        jodi = root / "data/clean/jodi/crude_production_kbd.csv"
        if data_exists(jodi):
            d = read_dataset_csv(jodi, dtype={"REF_AREA": str}, keep_default_na=False)
            for country, rows in d.groupby("REF_AREA"):
                valid = rows[
                    (rows.ENERGY_PRODUCT == "CRUDEOIL")
                    & (rows.FLOW_BREAKDOWN == "INDPROD")
                    & (rows.UNIT_MEASURE == "KBD")
                ]
                others.append(
                    (
                        "JODI",
                        country,
                        "JODI crude oil; verify lease-condensate reporting conventions",
                        {
                            r.TIME_PERIOD: float(r.OBS_VALUE)
                            for r in valid.itertuples()
                            if r.OBS_VALUE != ""
                        },
                        None,
                    )
                )
        if not data_exists(jodi):
            raise FileNotFoundError("JODI comparison input unavailable")
    elif source == "EIA domestic":
        domestic = root / "data/clean/eia_petroleum/production.csv"
        if data_exists(domestic):
            d = read_dataset_csv(domestic, keep_default_na=False)
            d = d[
                (d.duoarea == "NUS") & (d.units == "MBBL/D") & (d["product"] == "EPC0")
            ]
            others.append(
                (
                    "EIA domestic",
                    "US",
                    "Domestic monthly crude including lease condensate",
                    {r.period: float(r.value) for r in d.itertuples() if r.value != ""},
                    None,
                )
            )
        if not data_exists(domestic):
            raise FileNotFoundError("EIA domestic comparison input unavailable")
    elif source == "OPEC":
        manifest = root / "data/clean/opec/manifest.json"
        if manifest.exists():
            # Only checksum-verified retained reports; unclassified footnoted cells excluded.
            from backend.collectors.opec.sync import load_releases

            releases = load_releases(root, json.loads(manifest.read_text()))
            known = {}
            for release in sorted(releases, key=lambda r: r["vintage"]):
                for row in release["production"]:
                    if (
                        row["quantity"] == "crude_production"
                        and row["value"] is not None
                        and not row["country"].startswith("Total ")
                    ):
                        code = OPEC_COUNTRIES[row["country"]]
                        if row["unit"] != "tb/d":
                            raise ValueError("Unexpected OPEC production unit")
                        known[(row["basis"], code, row["period"])] = (
                            row["value"],
                            release["vintage"],
                        )
            for basis, country in sorted({(b, c) for b, c, p in known}):
                values = {
                    p: v[0]
                    for (b, c, p), v in known.items()
                    if b == basis and c == country
                }
                vintages = {
                    p: v[1]
                    for (b, c, p), v in known.items()
                    if b == basis and c == country
                }
                others.append(
                    (
                        "OPEC " + basis,
                        country,
                        "OPEC crude excludes condensate; definition differs from EIA",
                        values,
                        vintages,
                    )
                )
        if not manifest.exists():
            raise FileNotFoundError("OPEC comparison input unavailable")
    return others


def comparisons(root, eia, health=None):
    result = []
    others = []
    health = health if health is not None else {}
    for source in ["JODI", "EIA domestic", "OPEC"]:
        try:
            inputs = comparison_inputs(root, source)
            if any(
                not math.isfinite(value) or value < 0
                for _, _, _, values, _ in inputs
                for value in values.values()
            ):
                raise ValueError("Invalid numeric comparison input")
            others.extend(inputs)
            health[source] = {"status": "ok"}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            health[source] = {
                "status": "unavailable"
                if isinstance(exc, FileNotFoundError)
                else "error",
                "error": str(exc),
            }
    for source, country, definition, values, vintages in others:
        native = eia.get(country, {})
        points = []
        for period in sorted(set(native) & set(values)):
            if native[period] is None:
                continue
            a, b = native[period], values[period]
            points.append(
                {
                    "date": period + "-01",
                    "eia": a,
                    "other": b,
                    "difference": a - b,
                    "difference_pct": 100 * (a - b) / b if b else None,
                    "other_vintage": vintages.get(period) if vintages else None,
                }
            )
        if points:
            result.append(
                {
                    "source": source,
                    "country": country,
                    "unit": "kb/d",
                    "definition": definition,
                    "interpretation": "Same-month source difference, not an error estimate or condensate estimate. Definitions, estimation and revision vintages can differ.",
                    "first_common": points[0]["date"],
                    "last_common": points[-1]["date"],
                    "observations": len(points),
                    "latest": points[-1],
                    "points": points,
                }
            )
    return result


def _build(root):
    root = Path(root)
    base = root / "data/derived/eia_international"
    generation = uuid.uuid4().hex
    destination = base / "generations" / generation
    catalog = []
    eia = {}
    coverage = []
    state_path = root / "state/eia_international.json"
    try:
        health = json.loads(state_path.read_text()) if state_path.exists() else {}
    except (OSError, ValueError) as exc:
        health = {"collector_state": {"status": "error", "error": str(exc)}}
    prior_path = base / "catalog.json"
    prior = json.loads(prior_path.read_text()) if prior_path.exists() else {}
    for frequency in ["monthly", "annual"]:
        for activity, label in [("1", "production"), ("2", "consumption")]:
            name = f"{frequency}_{label}"
            from backend.collectors.eia.international_integrity import verified_clean

            try:
                frame = validate(
                    verified_clean(root, name).to_dict("records"), frequency, activity
                )
            except (OSError, ValueError, KeyError) as exc:
                health[name] = {
                    **health.get(name, {}),
                    "status": "error",
                    "error": str(exc),
                }
                # Preserve only checksum-verified prior presentation bytes.
                for meta in prior.get("series", []):
                    if (
                        meta.get("dataset", meta["frequency"] + "_" + meta["metric"])
                        != name
                    ):
                        continue
                    prior_generation = prior.get("generation", "")
                    if len(prior_generation) != 32 or any(
                        c not in "0123456789abcdef" for c in prior_generation
                    ):
                        raise ValueError("Invalid prior presentation generation")
                    content = (
                        base
                        / "generations"
                        / prior_generation
                        / "series"
                        / f"{meta['id']}.json"
                    ).read_bytes()
                    if hashlib.sha256(content).hexdigest() != meta.get("sha256"):
                        raise ValueError(
                            "Prior international presentation checksum mismatch"
                        )
                    from backend.storage.path_io import atomic_write_bytes

                    atomic_write_bytes(
                        destination / "series" / f"{meta['id']}.json", content
                    )
                    meta = {**meta, "sync_status": "error", "cached_fallback": True}
                    catalog.append(meta)
                    coverage.append(
                        {k: v for k, v in meta.items() if k not in ["latest", "sha256"]}
                    )
                    if (
                        frequency == "monthly"
                        and meta["product"] == "crude_and_condensate"
                        and meta["country"]
                    ):
                        eia[meta["country"]] = {
                            p["date"][:7]: p["value"]
                            for p in json.loads(content)["points"]
                        }
                continue
            for (geo, product, _), rows in frame.groupby(SERIES_KEY):
                rows = rows.sort_values("period")
                country = country_map().get(geo)
                code = f"{frequency}_{product}_{activity}_{geo}"
                points = [
                    {
                        "date": str(r.period)
                        + ("-01" if frequency == "monthly" else "-01-01"),
                        "value": None if pd.isna(r.value) else float(r.value),
                        "data_flag": None
                        if pd.isna(r.dataFlagId) or r.dataFlagId == ""
                        else str(r.dataFlagId),
                        "data_flag_description": None
                        if pd.isna(r.dataFlagDescription)
                        else r.dataFlagDescription,
                        "first_seen_at": getattr(r, "first_seen_at", None),
                        "last_changed_at": getattr(r, "last_changed_at", None),
                        "release_date": None,
                    }
                    for r in rows.itertuples()
                ]
                # calendar-based helper uses exact prior month/year, never previous available row.
                if frequency == "monthly":
                    indicators(points, frequency)
                else:
                    lookup = {p["date"]: p["value"] for p in points}
                    for p in points:
                        old = lookup.get(str(int(p["date"][:4]) - 1) + p["date"][4:])
                        value = p["value"]
                        p["yoy_pct"] = (
                            100 * (value - old) / abs(old)
                            if value is not None and old not in (None, 0)
                            else None
                        )
                        p["change_pct"] = None
                numeric = [p for p in points if p["value"] is not None]
                last = numeric[-1] if numeric else None
                period_end = (
                    pd.Timestamp(last["date"])
                    + (
                        pd.offsets.MonthEnd(0)
                        if frequency == "monthly"
                        else pd.offsets.YearEnd(0)
                    )
                    if last
                    else None
                )
                age = (
                    (
                        pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
                        - period_end
                    ).days
                    if period_end is not None
                    else None
                )
                expected = len(
                    pd.period_range(
                        rows.period.iloc[0],
                        rows.period.iloc[-1],
                        freq="M" if frequency == "monthly" else "Y",
                    )
                )
                meta = {
                    "id": code,
                    "dataset": name,
                    "country": country,
                    "geography": geo,
                    "name": str(rows.countryRegionName.iloc[0]),
                    "region": REGIONS.get(geo),
                    "product": PRODUCTS[product][0],
                    "title": PRODUCTS[product][1],
                    "metric": label,
                    "frequency": frequency,
                    "unit": "kb/d",
                    "first_period": rows.period.iloc[0],
                    "last_period": rows.period.iloc[-1],
                    "first_numeric_period": numeric[0]["date"] if numeric else None,
                    "last_numeric_period": last["date"] if last else None,
                    "observations": len(points),
                    "numeric_observations": len(numeric),
                    "expected_periods": expected,
                    "missing_periods": expected - len(points),
                    "null_observations": len(points) - len(numeric),
                    "reporting_delay_days": age
                    if age is not None and age >= 0
                    else None,
                    "publication_lag_days": None,
                    "freshness": "missing"
                    if age is None
                    else "future"
                    if age < 0
                    else "stale"
                    if age > (180 if frequency == "monthly" else 730)
                    else "fresh",
                    "latest": last,
                    "checked_at": health.get(name, {}).get("checked_at"),
                    "sync_status": health.get(name, {}).get("status", "unknown"),
                }
                body = {"meta": meta, "points": points}
                raw = json.dumps(body, allow_nan=False).encode()
                meta["sha256"] = hashlib.sha256(raw).hexdigest()
                from backend.storage.path_io import atomic_write_bytes

                atomic_write_bytes(destination / "series" / f"{code}.json", raw)
                catalog.append(meta)
                coverage.append(
                    {k: v for k, v in meta.items() if k not in ["latest", "sha256"]}
                )
                if frequency == "monthly" and product == "57" and country:
                    eia[country] = {p["date"][:7]: p["value"] for p in points}
    comparison_health = {}
    comparisons_data = comparisons(root, eia, comparison_health)
    comparison_meta = []
    for index, item in enumerate(comparisons_data):
        code = f"comparison_{index}"
        points = item.pop("points")
        item["id"] = code
        comparison_path = destination / "series" / f"{code}.json"
        atomic_write_json({"meta": item, "points": points}, comparison_path)
        item["sha256"] = hashlib.sha256(comparison_path.read_bytes()).hexdigest()
        comparison_meta.append(item)
    actual = {
        m["geography"] for m in catalog if m["country"] and m["numeric_observations"]
    }
    output = {
        "generation": generation,
        "generated_at": utc_now(),
        "series": catalog,
        "comparisons": comparison_meta,
        "health": health,
        "comparison_health": comparison_health,
        "methodology": NOTE,
        "priority_coverage": {
            c: sorted(
                m["id"]
                for m in catalog
                if m["geography"] == c and m["numeric_observations"]
            )
            for c in PRIORITY
        },
        "countries_with_numeric_data": len(actual),
        "requested_countries": len(country_map()),
        "aggregate_method": "Published EIA world and regions; never add overlapping region/country totals. Country rankings cover reporting countries only.",
    }
    atomic_write_csv(
        pd.DataFrame(coverage), root / "reports/eia_international_coverage.csv"
    )
    atomic_write_json(
        {"generated_at": output["generated_at"], "comparisons": comparison_meta},
        root / "reports/eia_international_comparisons.json",
    )
    atomic_write_json(output, destination / "catalog.json")
    atomic_write_json(output, base / "catalog.json")
    # Retention is housekeeping; a malformed old generation must not turn
    # successfully published source data into a collector failure.
    try:
        prune_generations(base, generation)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        output["retention_health"] = {"status": "error", "error": str(exc)}
        atomic_write_json(output, destination / "catalog.json")
        atomic_write_json(output, base / "catalog.json")
    return output


def prune_generations(base, current, now=None):
    """Keep the latest three generations and a 24-hour browser pinning grace.

    Only generated presentation directories expire. Immutable raw evidence and
    observation revision chains are never removed.
    """
    now = now or datetime.now(timezone.utc)
    candidates = []
    for path in (base / "generations").iterdir():
        if (
            path.is_symlink()
            or len(path.name) != 32
            or any(c not in "0123456789abcdef" for c in path.name)
        ):
            continue
        manifest = path / "catalog.json"
        if not manifest.exists():
            # An interrupted build contains only regenerable presentation files.
            if (
                path.name != current
                and now.timestamp() - path.stat().st_mtime > 24 * 3600
            ):
                shutil.rmtree(path)
            continue
        metadata = json.loads(manifest.read_text())
        created = datetime.fromisoformat(metadata["generated_at"])
        candidates.append((created, path))
    candidates.sort(key=lambda item: item[0], reverse=True)
    keep = {path.name for _, path in candidates[:3]} | {current}
    for created, path in candidates:
        if path.name not in keep and now - created > timedelta(hours=24):
            shutil.rmtree(path)


def build(root):
    from backend.common.file_lock import locked

    with locked(Path(root), "eia_international_presentation"):
        return _build(root)

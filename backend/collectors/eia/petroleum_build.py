"""Gap-aware indicators and frontend artifacts; no resampling across survey frequencies."""

from pathlib import Path
import hashlib
import json
import math
from bisect import bisect_left, bisect_right, insort
from collections import deque
import pandas as pd
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import data_digest, data_exists, read_csv_if_exists
from backend.markets.energy.time import shift, prior_year
from backend.markets.energy.analytics import summary
from backend.collectors.eia.petroleum_data import (
    config,
    clean_path,
    COMPANY_NOTE,
    read_company,
    validate_api,
    validate_company,
)


def finite(value):
    return float(value) if pd.notna(value) and math.isfinite(float(value)) else None


def indicators(points, frequency, stocks=False, denominator=None):
    values = {p["date"]: p["value"] for p in points}
    shares = {
        d: 100 * v / denominator[d]
        if v is not None and denominator and denominator.get(d) and denominator[d] > 0
        else None
        for d, v in values.items()
    }
    history = deque()
    ordered = []
    first_numeric = next((p["date"] for p in points if p["value"] is not None), None)
    for p in points:
        d, v = p["date"], p["value"]
        previous = values.get(shift(d, frequency, -1))
        year = values.get(prior_year(d, frequency))
        cutoff = prior_year(d, "monthly", 5)
        if cutoff is None:
            cutoff = f"{int(d[:4]) - 5:04d}" + d[4:8] + "28"
        while history and history[0][0] < cutoff:
            _, expired = history.popleft()
            ordered.pop(bisect_left(ordered, expired))
        minimum = 208 if frequency == "weekly" else 48
        p["percentile5y"] = (
            100
            * (
                bisect_left(ordered, v)
                + 0.5 * (bisect_right(ordered, v) - bisect_left(ordered, v))
            )
            / len(ordered)
            if v is not None
            and first_numeric
            and first_numeric <= cutoff
            and len(ordered) >= minimum
            else None
        )
        if v is not None:
            history.append((d, v))
            insort(ordered, v)
        p["change"] = v - previous if v is not None and previous is not None else None
        p["change_pct"] = (
            100 * p["change"] / abs(previous)
            if p["change"] is not None and previous
            else None
        )
        p["yoy"] = v - year if v is not None and year is not None else None
        p["yoy_pct"] = (
            100 * p["yoy"] / abs(year) if p["yoy"] is not None and year else None
        )
        if frequency == "weekly":
            window = [values.get(shift(d, frequency, -n)) for n in range(4)]
            p["average4"] = (
                sum(window) / 4 if all(x is not None for x in window) else None
            )
        else:
            window = [values.get(shift(d, frequency, -n)) for n in range(3)]
            p["average3m"] = (
                sum(window) / 3 if all(x is not None for x in window) else None
            )
        if stocks:
            seasonal = [values.get(prior_year(d, frequency, n)) for n in range(1, 6)]
            p["seasonal_years"] = sum(x is not None for x in seasonal)
            average = (
                sum(seasonal) / 5 if all(x is not None for x in seasonal) else None
            )
            p["seasonal_average"] = average
            p["seasonal_deviation"] = (
                v - average if v is not None and average is not None else None
            )
            p["seasonal_deviation_pct"] = (
                100 * (v - average) / average if v is not None and average else None
            )
        if denominator is not None:
            p["origin_share_pct"] = shares[d]
            prior = shares.get(shift(d, frequency, -1))
            p["share_change_pp"] = (
                shares[d] - prior
                if shares[d] is not None and prior is not None
                else None
            )
    return points


def api_series(name, frame, cfg):
    for series, group in frame.groupby("series", sort=True):
        first = group.iloc[0]
        points = [
            {
                "date": str(r.period)
                + ("-01" if cfg["frequency"] == "monthly" else ""),
                "value": finite(r.value),
                "release_date": None
                if pd.isna(r.get("release_date"))
                else r.get("release_date"),
                "first_seen_at": r.get("first_seen_at"),
                "last_changed_at": r.get("last_changed_at"),
                "native_value": None
                if pd.isna(r.get("source_value"))
                else str(r.get("source_value")),
                "reporting_status": "reported"
                if finite(r.value) is not None
                else "missing_or_withheld",
            }
            for _, r in group.sort_values("period").iterrows()
        ]
        product = cfg.get("product_by_series", {}).get(series, cfg["product"])
        if name == "stocks":
            product = "propane" if series == "WPRSTUS1" else "fuel_oil"
        if name == "prices":
            product = "diesel_gasoil" if series.startswith("EMD") else "gasoline"
        yield dict(
            id=series,
            dataset=name,
            title=first["series-description"],
            frequency=cfg["frequency"],
            unit=cfg["unit"],
            geography=first.duoarea,
            product=product,
            metric=cfg["metric"],
            sections=cfg["sections"],
            publication_status=cfg["status"],
            note=cfg["note"],
            source_url=first.source_url,
            points=points,
        )


def company_series(frame):
    # Normalize code formatting, preserving the source columns. Missing codes
    # fall back to the source name so unrelated origins never merge.
    frame = frame.copy()

    def code_key(value, name, width):
        if pd.notna(value) and str(value).strip():
            text = str(value).strip()
            if text.endswith(".0"):
                text = text[:-2]
            return "code:" + text.zfill(width) if text.isdigit() else "code:" + text
        return (
            "name:" + str(name).strip().upper()
            if pd.notna(name) and str(name).strip()
            else "unreported"
        )

    frame["port_key"] = [
        code_key(code, name, 4) for code, name in zip(frame.PORT_CODE, frame.PORT_CITY)
    ]
    frame["origin_key"] = [
        code_key(code, name, 3)
        for code, name in zip(frame.GCTRY_CODE, frame.CNTRY_NAME)
    ]
    latest_period = frame.period.max()
    # Independent marginal views; never sum across company/port/origin views.
    for dimension, column, label in [
        ("company", "R_S_NAME", "Company"),
        ("port", "port_key", "Port"),
        ("origin", "origin_key", "Origin"),
    ]:
        for key, group in frame.groupby(column, dropna=False, sort=True):
            points = []
            for period, month in group.groupby("period", sort=True):
                numeric = month.value.notna().sum()
                value = finite(month.value.sum()) if numeric == len(month) else None
                releases = (
                    month.release_date.dropna() if "release_date" in month else []
                )
                points.append(
                    {
                        "date": period + "-01",
                        "value": value,
                        "reported_rows": len(month),
                        "numeric_rows": int(numeric),
                        "release_date": max(releases) if len(releases) else None,
                        "publication_status": month.publication_status.iloc[0],
                    }
                )
            latest_observed = points[-1].copy()
            if latest_observed["date"] < latest_period + "-01":
                points.append(
                    {
                        "date": latest_period + "-01",
                        "value": None,
                        "reported_rows": 0,
                        "numeric_rows": 0,
                        "release_date": None,
                        "publication_status": None,
                        "coverage_status": "not_reported",
                    }
                )
            native_title = (
                group.PORT_CITY.iloc[-1]
                if dimension == "port"
                else group.CNTRY_NAME.iloc[-1]
                if dimension == "origin"
                else key
            )
            title = (
                str(native_title) if pd.notna(native_title) else "Unspecified in source"
            )
            sid = (
                "company_"
                + hashlib.sha256((dimension + ":" + str(key)).encode()).hexdigest()[:24]
            )
            yield dict(
                id=sid,
                dataset="company",
                dimension=dimension,
                dimension_key=str(key),
                title=f"{label}: {title} · reported crude imports",
                frequency="monthly",
                unit="MBBL",
                geography="reported EIA-814 ports including territories",
                product="crude",
                metric="imports",
                sections=["trade", "supply"],
                publication_status="monthly_revisable_or_final_archive",
                latest_observed=latest_observed,
                note=COMPANY_NOTE,
                source_url="https://www.eia.gov/petroleum/imports/companylevel/",
                points=points,
            )


def _published(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def build(root=ROOT):
    root = Path(root)
    base = root / "data/derived/eia_petroleum"
    catalog = []
    cfgs = config(root)
    fingerprint = hashlib.sha256(json.dumps(cfgs, sort_keys=True).encode())
    inputs = [clean_path(root, name) for name in cfgs] + [
        clean_path(root, "company"),
        root / "data/clean/eia/us_crude_imports_weekly.csv",
    ]
    for path in inputs:
        fingerprint.update(str(path.relative_to(root)).encode())
        fingerprint.update(
            bytes.fromhex(data_digest(path)) if data_exists(path) else b"missing"
        )
    fingerprint.update(b"petroleum-artifacts-v3")
    generation = fingerprint.hexdigest()[:32]
    target = base / "generations" / generation
    health = {}
    for name in ["eia_petroleum", "eia_company"]:
        path = root / "state" / f"{name}.json"
        health[name] = (
            json.loads(path.read_text()) if path.exists() else {"status": "missing"}
        )
    published = _published(target / "catalog.json")
    if published is not None:
        # Same inputs, same generation: its series files are already complete (they are written before its catalog).
        # Rewriting ~900 identical files per run was pure HDD churn; only refresh the catalog when collector health changed.
        if published.get("health") != health or not (base / "catalog.json").exists():
            payload = dict(published, health=health, generated_at=utc_now())
            atomic_write_json(payload, target / "catalog.json")
            atomic_write_json(payload, base / "catalog.json")
        return published["series"]
    target.mkdir(parents=True, exist_ok=True)
    total = read_csv_if_exists(root / "data/clean/eia/us_crude_imports_weekly.csv")
    denominator = (
        {str(r.period): finite(r.value) for _, r in total.iterrows()}
        if not total.empty
        else {}
    )
    sources = []
    for name, cfg in cfgs.items():
        frame = read_csv_if_exists(clean_path(root, name))
        if not frame.empty:
            verified = validate_api(frame.to_dict("records"), cfg)
            if len(verified) != len(frame):
                raise ValueError(f"{name}: clean file contains excluded observations")
            sources.extend(api_series(name, frame, cfg))
    company = read_company(clean_path(root, "company"))
    if not company.empty:
        validate_company(company)
        sources.extend(company_series(company))
    for series in sources:
        points = series.pop("points")
        indicators(
            points,
            series["frequency"],
            series["metric"] == "stocks",
            denominator if series["dataset"] == "origins" else None,
        )
        series["summary"] = summary(points, series["frequency"])
        if points[-1]["value"] is None and series["summary"]:
            series["summary"]["percentile_5y"] = None
        # Summary follows the actual latest reported period, even if it is withheld.
        series["latest_period"] = points[-1]["date"]
        series["latest_value"] = points[-1]["value"]
        series["latest_indicators"] = points[-1]
        series["history_start"] = points[0]["date"]
        series["observations"] = len(points)
        series["generation"] = generation
        atomic_write_json(
            {"meta": series, "points": points},
            target / "series" / f"{series['id']}.json",
        )
        catalog.append(series)
    # Publish a self-contained generation before swapping the current catalog.
    # Existing readers retain their selected generation throughout a rebuild.
    payload = {
        "generated_at": utc_now(),
        "generation": generation,
        "series": catalog,
        "health": health,
        "methodology": (
            "Changes require exact adjacent periods. Weekly YoY uses 52 weeks. Four-week averages "
            "require four numeric contiguous observations. Seasonal stocks use the same 52-week "
            "position in each of five prior years. Five-year percentiles use prior observations with at "
            "least 208 weeks or 48 months and five years of span. Unknown release dates remain null; "
            "first-seen is collector possession time."
        ),
    }
    atomic_write_json(payload, target / "catalog.json")
    atomic_write_json(payload, base / "catalog.json")
    return catalog

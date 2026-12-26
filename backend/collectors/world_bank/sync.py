"""Official WDI API: full initial history, five-year revision window, annual full refresh."""

from pathlib import Path
import argparse
from datetime import datetime, timezone
import json
import math
import hashlib
from backend.markets.energy.countries import country
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.http import get
from backend.collectors.world_bank.indicators import (
    INDICATORS,
    SOURCES,
    aggregate_codes,
    aggregate_region,
)

BASE = "https://api.worldbank.org/v2"


def wb_get(url, params=None):
    return get(url, params=params, timeout=60)


def fetch_pages(path, params=None, request=wb_get):
    rows, expected, total = [], None, None
    page = 1
    while True:
        body = request(
            f"{BASE}/{path}",
            params={
                "format": "json",
                "per_page": 10000,
                **(params or {}),
                "page": page,
            },
        ).json()
        if (
            not isinstance(body, list)
            or len(body) != 2
            or not isinstance(body[0], dict)
        ):
            raise ValueError(f"Invalid World Bank response: {path}")
        meta, values = body
        pages = int(meta.get("pages", 0))
        count = int(meta.get("total", -1))
        if page == 1:
            expected, total = pages, count
        if (
            pages != expected
            or count != total
            or int(meta.get("page", 0)) != page
            or pages < 1
            or not isinstance(values, list)
        ):
            raise ValueError(f"Inconsistent World Bank pagination: {path}")
        rows.extend(values)
        if page == pages:
            if len(rows) != total:
                raise ValueError("Incomplete World Bank result")
            return rows
        page += 1


def normalize(rows, indicator, mapping):
    result = {}
    for row in rows:
        native_code = row.get("countryiso3code") or row.get("country", {}).get("id")
        code = (
            native_code
            if aggregate_region(indicator, native_code)
            else mapping.get(native_code)
        )
        if code is None:  # Ignore unselected aggregates and unmapped territories.
            continue
        if row.get("indicator", {}).get("id") != indicator:
            raise ValueError("Unexpected indicator")
        year = str(row["date"])
        if (
            not year.isdigit()
            or not 1960 <= int(year) <= datetime.now(timezone.utc).year
        ):
            raise ValueError("Invalid annual period")
        value = row["value"]
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid World Bank observation")
        key = (code, year)
        if key in result:
            raise ValueError("Duplicate country/year")
        result[key] = {
            "period": f"{year}-01-01",
            "value": value,
            "footnote": row.get("footnote", ""),
        }
    return result


def sync(root=ROOT, full=False, request=wb_get, indicator_ids=None):
    root = Path(root)
    with locked(root, "world_bank"):
        state_path = root / "state/world_bank.json"
        state = (
            json.loads(state_path.read_text())
            if state_path.exists()
            else {"indicators": {}}
        )
        now = datetime.now(timezone.utc)
        year = now.year
        failures, pending = [], []
        for indicator in INDICATORS:
            if indicator_ids and indicator not in indicator_ids:
                continue
            path = root / f"data/clean/world_bank/{indicator}.json"
            previous = state["indicators"].get(indicator, {})
            valid_digest = (
                path.exists()
                and previous.get("sha256")
                == hashlib.sha256(path.read_bytes()).hexdigest()
            )
            corrupted = path.exists() and previous.get("sha256") and not valid_digest
            aggregate_changed = bool(aggregate_codes(indicator)) and previous.get(
                "aggregate_codes"
            ) != aggregate_codes(indicator)
            backfill = (
                full
                or not path.exists()
                or corrupted
                or previous.get("full_refresh_year") != year
                or aggregate_changed
            )
            try:
                checked = (
                    datetime.fromisoformat(previous["checked_at"])
                    if previous.get("checked_at")
                    else None
                )
                age = (now - checked).total_seconds() if checked else None
            except (ValueError, TypeError):
                age = None  # A damaged checkpoint triggers a refresh, not an abort.
            cadence = 86400 if indicator == "IS.AIR.DPRT" else 7 * 86400
            if (
                not backfill
                and previous.get("status") == "ok"
                and age is not None
                and 0 <= age < cadence
                and valid_digest
            ):
                print(f"World Bank {indicator}: cached check not due", flush=True)
                continue
            pending.append((indicator, path, previous, backfill, corrupted))
        if not pending:
            return []  # No network dependency while every checked snapshot is current.

        def record_failure(indicator, previous, exc):
            failures.append(indicator)
            state["indicators"][indicator] = {
                **previous,
                "status": "error",
                "detail": str(exc),
            }
            print(f"World Bank {indicator}: {exc}", flush=True)

        try:
            economies = fetch_pages("country", request=request)
            mapping = {}
            for row in economies:
                if row["region"]["id"] == "NA":
                    continue
                try:
                    mapping[row["id"]] = country(row["id"])["iso2"]
                except ValueError:
                    continue
            if not mapping:
                raise ValueError("No canonical World Bank countries")
        except Exception as exc:
            for indicator, _, previous, _, _ in pending:
                record_failure(indicator, previous, exc)
            atomic_write_json(state, state_path)
            return failures
        for indicator, path, previous, backfill, corrupted in pending:
            _, unit, _ = INDICATORS[indicator]
            source_id = SOURCES.get(indicator, 2)
            start = 1960 if backfill else year - 5
            try:
                metadata = fetch_pages(
                    f"indicator/{indicator}", {"source": source_id}, request
                )
                if len(metadata) != 1 or metadata[0]["id"] != indicator:
                    raise ValueError("Unexpected indicator metadata")
                # Refuse silent price-base changes in GDP and PPP series.
                for basis in ("2015", "2021"):
                    if basis in unit and basis not in metadata[0]["name"]:
                        raise ValueError(f"Price basis changed: {metadata[0]['name']}")
                rows = fetch_pages(
                    f"country/all/indicator/{indicator}",
                    {"source": source_id, "date": f"{start}:{year}", "footnote": "y"},
                    request,
                )
                values = normalize(rows, indicator, mapping)
                if not values:
                    raise ValueError("No canonical-country rows in response")
                old = (
                    json.loads(path.read_text())
                    if previous.get("sha256") and not corrupted and path.exists()
                    else {"series": []}
                )
                # An explicit null is a provider revision. An omitted key isn't
                # evidence of a withdrawal, even during a full refresh.
                by_country = {
                    s["country"]: {p["period"]: p for p in s["points"]}
                    for s in old["series"]
                }
                for (code, _), point in values.items():
                    by_country.setdefault(code, {})[point["period"]] = point
                series = [
                    {
                        "country": code,
                        "points": sorted(points.values(), key=lambda p: p["period"]),
                    }
                    for code, points in sorted(by_country.items())
                    if any(p["value"] is not None for p in points.values())
                ]
                if not series:
                    raise ValueError(
                        "No numeric canonical-country observations; previous snapshot retained"
                    )
                snapshot = {
                    "schema_version": 1,
                    "source": "World Bank",
                    "indicator": indicator,
                    "metadata": metadata[0],
                    "retrieved_at": utc_now(),
                    "series": series,
                }
                changed = any(
                    snapshot[key] != old.get(key)
                    for key in (
                        "schema_version",
                        "source",
                        "indicator",
                        "metadata",
                        "series",
                    )
                )
                if changed:
                    from backend.collectors.world_bank.adapter import load

                    list(load(json.dumps(snapshot)))
                    atomic_write_json(snapshot, path)
                state["indicators"][indicator] = {
                    "checked_at": utc_now(),
                    "full_refresh_year": year
                    if backfill
                    else previous.get("full_refresh_year"),
                    "aggregate_codes": aggregate_codes(indicator),
                    "status": "ok",
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
                print(
                    f"World Bank {indicator}: {len(series)} countries, {start}–{year}",
                    flush=True,
                )
            except Exception as exc:
                record_failure(indicator, previous, exc)
            atomic_write_json(state, state_path)
        return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--indicator", choices=INDICATORS, action="append")
    args = parser.parse_args()
    raise SystemExit(bool(sync(full=args.full, indicator_ids=args.indicator)))

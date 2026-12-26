"""EIA International Energy Statistics: distinct definitions and retained vintages."""

from pathlib import Path
from datetime import datetime, timezone
import argparse
import json
from decimal import Decimal
import os
import pandas as pd
from backend.common.app_settings import load_environment
from backend.storage.path_io import data_digest, data_exists, read_dataset_csv
from backend.common.common import ROOT, utc_now, atomic_write_json
from backend.storage.path_io import atomic_write_csv
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.collectors.eia._sync import _fetch_all_pages, _get_page
from backend.collectors.eia.international_integrity import (
    country_map,
    KEY,
    NOTE as NOTE,
    PRIORITY as PRIORITY,
    PRODUCTS as PRODUCTS,
    REGIONS,
    SERIES_KEY,
    validate as validate,
    verified_clean,
)

URL = "https://api.eia.gov/v2/international/data/"
GEOGRAPHIES = "https://api.eia.gov/v2/international/facet/countryRegionId"


def read_clean(path):
    return (
        read_dataset_csv(path, dtype=str, keep_default_na=False)
        if data_exists(path)
        else pd.DataFrame()
    )


def withdrawn_geographies(missing, key):
    """The geographies in ``missing`` that EIA's own catalog no longer lists."""
    facets = _get_page(GEOGRAPHIES, {"api_key": key}, key, 90).json()
    listed = {row["id"] for row in facets["response"]["facets"]}
    if "WORL" not in listed:
        raise ValueError("EIA geography catalog is incomplete; history retained")
    return set(missing) - listed


def sync_dataset(root, frequency, activity, full=False):
    root = Path(root)
    name = f"{frequency}_{'production' if activity == '1' else 'consumption'}"
    key = os.getenv("EIA_API_KEY")
    if not key:
        raise RuntimeError("EIA_API_KEY missing")
    path = root / "data/clean/eia_international" / f"{name}.csv"

    old = verified_clean(root, name) if data_exists(path) else pd.DataFrame()
    state_path = root / "state/eia_international.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    previous = state.get(name, {})
    last_full = previous.get("last_full_at")
    audit = (
        full
        or old.empty
        or not last_full
        or (datetime.now(timezone.utc) - datetime.fromisoformat(last_full)).days >= 365
    )
    params = {
        "api_key": key,
        "frequency": frequency,
        "data[0]": "value",
        "facets[unit][]": "TBPD",
        "facets[activityId][]": activity,
        "facets[productId][]": ["53", "57", "58"] if activity == "1" else ["54"],
        "facets[countryRegionId][]": sorted(set(country_map()) | set(REGIONS)),
    }
    for i, col in enumerate(["period", *SERIES_KEY]):
        params[f"sort[{i}][column]"] = col
        params[f"sort[{i}][direction]"] = "asc"
    if not audit:
        # Bound routine refreshes to three years. Newly resumed countries are
        # queried too; the annual full audit reconciles older gaps/revisions.
        latest = old.period.max()
        params["start"] = (pd.Timestamp(latest) - pd.DateOffset(years=3)).strftime(
            "%Y-%m" if frequency == "monthly" else "%Y"
        )
    # Bound URLs below the publisher's request-length limit, and full-history
    # shards below the size at which EIA's sorted query returns 504. Every shard
    # must complete before committing any observation in this dataset.
    geographies = params["facets[countryRegionId][]"]
    combined = []
    totals = []
    shard = 40 if "start" in params else 20
    for offset in range(0, len(geographies), shard):
        shard_params = {
            **params,
            "facets[countryRegionId][]": geographies[offset : offset + shard],
        }
        _, page = _fetch_all_pages(URL, shard_params, key, 90)
        combined.extend(page["response"]["data"])
        totals.append(page["response"]["total"])
    payload = {
        "response": {"data": combined, "total": str(len(combined))},
        "shard_totals": totals,
    }
    capture(
        root,
        "eia_international",
        name + "_received",
        json.dumps(payload, sort_keys=True).encode(),
        URL,
    )
    new = validate(combined, frequency, activity)
    queried = (
        old[old.period.ge(params["start"])]
        if not old.empty and "start" in params
        else old
    )
    gone = set()
    if not queried.empty:
        a = queried.groupby(SERIES_KEY).period.max()
        b = new.groupby(SERIES_KEY).period.max()
        absent = {k[0] for k in a.index if k[0] not in set(new.countryRegionId)}
        if absent:
            gone = withdrawn_geographies(absent, key)
        if any(
            k[0] not in gone and (k not in b.index or b.loc[k] < v)
            for k, v in a.items()
        ):
            raise ValueError(
                "EIA omits or regresses a cached series; retained for review"
            )
    # A geography EIA stopped publishing keeps its collected history unchanged.
    frozen = queried[queried.countryRegionId.isin(gone)] if gone else pd.DataFrame()
    now = utc_now()
    new["first_seen_at"] = now
    new["last_changed_at"] = now
    added = len(new)
    revised = 0
    if not old.empty:
        known = old.set_index(KEY)
        for idx, row in new.iterrows():
            pair = tuple(row[c] for c in KEY)
            if pair in known.index:
                before = known.loc[pair]
                new.at[idx, "first_seen_at"] = before.first_seen_at
                added -= 1
                # Compare publisher decimal strings, avoiding CSV float-parser
                # rounding that otherwise creates false source revisions.
                a = before.source_value
                b = "" if pd.isna(row.source_value) else str(row.source_value)
                same_value = (
                    (Decimal(a) == Decimal(b))
                    if pd.notna(row.value) and before.value != ""
                    else a == b
                )
                flags_equal = str(before.dataFlagId or "") == str(
                    row.dataFlagId if pd.notna(row.dataFlagId) else ""
                )
                if same_value and flags_equal:
                    new.at[idx, "last_changed_at"] = before.last_changed_at
                else:
                    revised += 1
    old_keys = (
        set(map(tuple, queried[KEY].itertuples(index=False, name=None)))
        if not queried.empty
        else set()
    )
    new_keys = set(map(tuple, new[KEY].itertuples(index=False, name=None)))
    withdrawn = sum(k[0] not in gone for k in old_keys - new_keys)
    new["source_url"] = URL
    new["release_date"] = None
    receipt = capture(
        root,
        "eia_international",
        name,
        json.dumps(payload, sort_keys=True).encode(),
        URL,
    )
    if not old.empty:
        capture(
            root,
            "eia_international",
            name + "_clean",
            old.to_csv(index=False).encode(),
            URL,
        )
    retained = (
        old[old.period.lt(params["start"])]
        if not old.empty and "start" in params
        else pd.DataFrame()
    )
    merged = pd.concat([retained, frozen, new], ignore_index=True).sort_values(KEY)
    atomic_write_csv(merged, path)
    state[name] = {
        "status": "ok",
        "checked_at": now,
        "last_full_at": now if audit else last_full,
        "rows": len(merged),
        "numeric_rows": int(pd.to_numeric(merged.value, errors="coerce").notna().sum()),
        "added": added,
        "revised": revised,
        "withdrawn": withdrawn,
        "withdrawn_geographies": sorted(gone),
        "query_start": params.get("start"),
        "clean_sha256": data_digest(path),
        "receipt": receipt,
        "source_url": URL,
    }
    atomic_write_json(state, state_path)
    append_run_log(
        "EIA International",
        name,
        "ok",
        len(old),
        len(merged),
        added,
        revised,
        note=f"withdrawn={withdrawn}; full_history={audit}"
        + (f"; no longer published: {', '.join(sorted(gone))}" if gone else ""),
    )
    return len(merged)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    load_environment(ROOT)
    failures = []
    if not args.build_only:
        for frequency in ["monthly", "annual"]:
            for activity in ["1", "2"]:
                name = (
                    f"{frequency}_{'production' if activity == '1' else 'consumption'}"
                )
                try:
                    print(
                        name,
                        sync_dataset(ROOT, frequency, activity, args.full),
                        "rows",
                        flush=True,
                    )
                except Exception as exc:
                    message = redact_sensitive_text(exc)
                    failures.append(name)
                    path = ROOT / "state/eia_international.json"
                    state = json.loads(path.read_text()) if path.exists() else {}
                    state[name] = {
                        **state.get(name, {}),
                        "status": "error",
                        "attempted_at": utc_now(),
                        "error": message,
                    }
                    atomic_write_json(state, path)
                    append_run_log("EIA International", name, "error", note=message)
                    print(name, message, flush=True)
    from backend.collectors.eia.international_build import build

    build(ROOT)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    from backend.common.file_lock import locked

    with locked(ROOT, "eia_international"):
        main()

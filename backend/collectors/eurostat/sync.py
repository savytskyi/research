"""Backfill full monthly histories; refresh changed datasets including old revisions."""

from pathlib import Path
import argparse
import gzip
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from backend.common.http import mount_https_retries
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.common.file_lock import locked
from backend.collectors.eurostat.adapter import (
    API,
    DATASETS as EXISTING_DATASETS,
    PARTNER_DATASETS,
    PARTNER_PRODUCTS,
    categories,
    geo_country,
    load,
    upstream,
)

from backend.collectors.eurostat.macro import MACRO

from backend.common.data_providers import require

DATASETS = (*EXISTING_DATASETS, *MACRO)


def dataset_filters(dataset):
    if dataset in MACRO:
        return MACRO[dataset][1]
    if dataset == "avia_paoc":
        from backend.collectors.aviation.eurostat import FILTERS

        return FILTERS
    if dataset in PARTNER_DATASETS:
        return {"siec": list(PARTNER_PRODUCTS)}
    return {"partner": "TOTAL"} if dataset in ("nrg_ti_oilm", "nrg_te_oilm") else {}


def fetch(dataset, **params):
    with requests.Session() as session:
        mount_https_retries(session, total=3, allowed_methods={"GET"})
        require("eurostat")
        response = session.get(
            API + (MACRO[dataset][0] if dataset in MACRO else upstream(dataset)),
            params={"lang": "EN", "freq": "M", **params},
            timeout=(15, 180),
            allow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        if response.status_code != 200 or payload.get("class") != "dataset":
            raise ValueError(
                "Incomplete/asynchronous Eurostat response; previous snapshot retained"
            )
        return payload


def refresh(root, dataset, geo, updated, previous, full=False, *, since=None):
    # Partner snapshots are mostly structural zeros; deterministic gzip keeps them ~10x smaller.
    suffix = ".json.gz" if dataset in PARTNER_DATASETS else ".json"
    path = root / "data/clean/eurostat" / f"{dataset}{f'_{geo}' if geo else ''}{suffix}"
    # Monthly full audit also catches a correction with an unchanged update marker.
    month = utc_now()[:7]
    if (
        not full
        and previous.get("updated") == updated
        and previous.get("audit_month") == month
        and path.exists()
    ):
        if hashlib.sha256(path.read_bytes()).hexdigest() == previous.get("sha256"):
            return {
                **previous,
                "status": "ok",
                "last_checked_at": utc_now(),
                "collection_state": "cached",
            }
    if path.exists() and (since or "") > (previous.get("since") or ""):
        raise ValueError("Shorter history window than the stored snapshot refused")
    window = {"sinceTimePeriod": since} if since else {}
    payload = fetch(
        dataset, **({"geo": geo} if geo else {}), **window, **dataset_filters(dataset)
    )
    envelope = {
        "dataset": dataset,
        "geo": geo,
        "payload": payload,
        "retrieved_at": utc_now(),
    }
    if dataset in PARTNER_DATASETS:
        envelope.update(
            upstream_dataset=upstream(dataset),
            requested={"since": since, **dataset_filters(dataset)},
        )
    content = json.dumps(envelope, separators=(",", ":"), allow_nan=False).encode()
    if dataset in PARTNER_DATASETS:
        content = gzip.compress(content, mtime=0)
    batches = list(load(content))
    if not batches or not any(o.value is not None for _, obs in batches for o in obs):
        # Explicit unsupported/no-data coverage is allowed only before a first snapshot.
        if path.exists():
            raise ValueError("Empty replacement refused")
        return {
            "updated": payload.get("updated"),
            "last_sync": utc_now(),
            "status": "no_data",
        }
    if dataset in MACRO and path.exists():
        try:
            prior = json.loads(path.read_bytes())
        except (ValueError, UnicodeError):
            prior = {}
        if isinstance(prior, dict) and prior.get("payload") == payload:
            return {
                **previous,
                "updated": payload.get("updated"),
                "audit_month": month,
                "last_sync": utc_now(),
                "status": "ok",
                "collection_state": "upstream",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
    sha = hashlib.sha256(content).hexdigest()
    atomic_write_bytes(root / "data/raw/eurostat" / f"{sha}{suffix}", content)
    atomic_write_bytes(path, content)
    return {
        "updated": payload.get("updated"),
        "sha256": sha,
        "last_sync": utc_now(),
        "audit_month": month,
        "status": "ok",
        "collection_state": "upstream",
        **({"since": since} if since else {}),
    }


def sync(root=ROOT, *, full=False, countries=None, dataset_ids=None, since=None):
    root = Path(root)
    with locked(root, "eurostat"):
        state_path = root / "state/eurostat_sync.json"
        state = (
            json.loads(state_path.read_text()) if state_path.exists() else {"files": {}}
        )
        errors = []
        # Reporters Eurostat added that have no canonical country (Kosovo 'XK' in avia_paoc, 2026-11):
        # skipped and listed, so one new code no longer stops every other reporter of the dataset.
        unmapped = {}
        # Partner datasets are opt-in by name: a default run never starts their backfill, but keeps the
        # reporters already backfilled current (same window), so a stored partner series never silently ages.
        for dataset in (*DATASETS, *PARTNER_DATASETS):
            maintained = None
            if dataset in PARTNER_DATASETS and not dataset_ids:
                maintained = {
                    key.removeprefix(f"{dataset}_"): item.get("since")
                    for key, item in state["files"].items()
                    if key.startswith(f"{dataset}_") and item.get("sha256")
                }
            if dataset_ids and dataset not in dataset_ids or maintained == {}:
                continue
            try:
                probe = fetch(dataset, lastTimePeriod=1, **dataset_filters(dataset))
                if dataset in MACRO:
                    state["files"][dataset] = refresh(
                        root,
                        dataset,
                        None,
                        probe.get("updated"),
                        state["files"].get(dataset, {}),
                        full,
                    )
                    print(
                        f"Eurostat {dataset}: {state['files'][dataset]['status']}",
                        flush=True,
                    )
                    atomic_write_json(state, state_path)
                    continue
                geos = []
                for geo in categories(probe, "geo"):
                    # Aggregates are never collected: members are stored individually, and the
                    # EU27 partner breakdown would duplicate Comext's EU27 extra-EU flows.
                    if geo.startswith("EU") or geo.startswith("EA"):
                        continue
                    try:
                        geo_country(
                            geo
                        )  # Unknown countries must be explicitly mapped, never inferred.
                    except ValueError:
                        unmapped.setdefault(dataset, []).append(geo)
                        continue
                    if (not countries or geo in countries) and (
                        maintained is None or geo in maintained
                    ):
                        geos.append(geo)
                with ThreadPoolExecutor(max_workers=3) as pool:
                    jobs = {
                        pool.submit(
                            refresh,
                            root,
                            dataset,
                            geo,
                            probe.get("updated"),
                            state["files"].get(f"{dataset}_{geo}", {}),
                            full,
                            since=None
                            if dataset not in PARTNER_DATASETS
                            else maintained[geo]
                            if maintained is not None
                            else since,
                        ): geo
                        for geo in geos
                    }
                    for future in as_completed(jobs):
                        key = f"{dataset}_{jobs[future]}"
                        try:
                            state["files"][key] = future.result()
                            print(
                                f"Eurostat {key}: {state['files'][key]['status']}",
                                flush=True,
                            )
                        except Exception as exc:
                            errors.append(f"{key}: {exc}")
                        state.update(
                            status="error" if errors else "ok",
                            errors=errors,
                            last_attempt=utc_now(),
                        )
                        atomic_write_json(state, state_path)
            except Exception as exc:
                errors.append(f"{dataset}: {exc}")
                if dataset in MACRO:
                    state["files"][dataset] = {
                        **state["files"].get(dataset, {}),
                        "status": "error",
                        "detail": str(exc),
                        "checked_at": utc_now(),
                    }
        state.update(
            status="error" if errors else "ok",
            errors=errors,
            last_attempt=utc_now(),
            unmapped_reporters=unmapped,
        )
        atomic_write_json(state, state_path)
        for dataset, geos in unmapped.items():
            print(
                f"Eurostat {dataset}: reporter(s) {', '.join(geos)} not collected: no canonical country "
                f"(add an explicit alias in config/countries.json to collect them)",
                flush=True,
            )
        for error in errors:
            print(error, file=sys.stderr)
        return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    parser.add_argument(
        "--countries",
        nargs="+",
        help="Optional Eurostat country codes for targeted repair",
    )
    parser.add_argument(
        "--dataset",
        action="append",
        choices=(*DATASETS, *PARTNER_DATASETS),
        help="Optional dataset for targeted backfill; partner datasets run only when named",
    )
    parser.add_argument(
        "--since",
        help="Earliest month (YYYY-MM) for partner datasets; default full history",
    )
    args = parser.parse_args()
    raise SystemExit(
        sync(
            full=args.full,
            countries=args.countries,
            dataset_ids=args.dataset,
            since=args.since,
        )
    )

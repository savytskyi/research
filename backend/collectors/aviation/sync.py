"""BTS full backfill, daily checks, revision overlap and monthly full audit."""

from pathlib import Path
from datetime import date, datetime, timedelta, timezone
import argparse
import hashlib
import json
import sys
import requests
from backend.common.http import mount_https_retries
from backend.collectors.aviation.bts import BASE, DAILY, DATASETS, FILTER, row_key, load
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes

from backend.common.data_providers import collection_url


def get_json(url, params=None):
    with requests.Session() as session:
        mount_https_retries(session, total=3, allowed_methods={"GET"})
        response = session.get(collection_url(url), params=params, timeout=(15, 60))
        response.raise_for_status()
        return response.json()


def metadata(dataset, request):
    body = request(f"{BASE}/api/views/{dataset}.json")
    if (
        body.get("id") != dataset
        or body.get("licenseId") != "USGOV_WORKS"
        or not body.get("rowsUpdatedAt")
    ):
        raise ValueError(
            "Unexpected dataset or changed/missing BTS licence/update marker"
        )
    return {
        k: body.get(k)
        for k in (
            "id",
            "name",
            "description",
            "licenseId",
            "license",
            "attribution",
            "rowsUpdatedAt",
        )
    }


def fetch_rows(dataset, start, request, page_size=5000):
    where = FILTER if dataset == DAILY else "1=1"
    if start:
        where += f" AND date >= '{start}T00:00:00.000'"
    url = f"{BASE}/resource/{dataset}.json"
    tally = request(url, {"$select": "count(*) as n", "$where": where})
    expected = int(tally[0]["n"])
    rows = []
    for offset in range(0, expected, page_size):
        body = request(
            url,
            {
                "$where": where,
                "$order": "date,indicator" if dataset == DAILY else "date",
                "$select": "date,indicator,current"
                if dataset == DAILY
                else "date,domestic_departures,outbound_international",
                "$offset": offset,
                "$limit": page_size,
            },
        )
        if not isinstance(body, list) or len(body) != min(page_size, expected - offset):
            raise ValueError("Truncated BTS response; previous snapshot retained")
        rows.extend(body)
    if len({row_key(row, dataset) for row in rows}) != len(rows):
        raise ValueError("Duplicate/unstable BTS pagination")
    if start and any(row["date"][:10] < start for row in rows):
        raise ValueError("BTS ignored incremental date filter")
    return rows


def sync(root=ROOT, *, full=False, request=get_json):
    root = Path(root)
    with locked(root, "aviation_bts"):
        state_path = root / "state/aviation_bts.json"
        state = (
            json.loads(state_path.read_text()) if state_path.exists() else {"files": {}}
        )
        errors = []
        for dataset in DATASETS:
            previous = state["files"].get(dataset, {})
            path = root / f"data/clean/aviation/{dataset}.json"
            try:
                meta = metadata(dataset, request)
                valid = path.exists() and hashlib.sha256(
                    path.read_bytes()
                ).hexdigest() == previous.get("sha256")
                audit = (
                    full
                    or not valid
                    or previous.get("audit_month") != date.today().isoformat()[:7]
                )
                if not audit and meta["rowsUpdatedAt"] == previous.get(
                    "rows_updated_at"
                ):
                    state["files"][dataset] = {
                        **{k: v for k, v in previous.items() if k != "detail"},
                        "last_checked_at": utc_now(),
                        "collection_state": "cached",
                        "status": "ok",
                    }
                    print(
                        f"BTS {dataset}: unchanged; observation through {previous.get('last_period')}",
                        flush=True,
                    )
                    continue
                old = json.loads(path.read_text()) if valid else {"rows": []}
                last = max((row["date"][:10] for row in old["rows"]), default=None)
                start = (
                    None
                    if audit or not last
                    else (
                        date.fromisoformat(last)
                        - timedelta(days=90 if dataset == DAILY else 730)
                    ).isoformat()
                )
                rows = fetch_rows(dataset, start, request)
                if not rows or (last and max(row["date"][:10] for row in rows) < last):
                    raise ValueError(
                        "Empty/truncated BTS replacement; previous snapshot retained"
                    )
                if metadata(dataset, request)["rowsUpdatedAt"] != meta["rowsUpdatedAt"]:
                    raise ValueError(
                        "BTS dataset changed during pagination; retry next sync"
                    )
                rows = [
                    row for row in old["rows"] if start and row["date"][:10] < start
                ] + rows
                missing = {row_key(row, dataset) for row in old["rows"]} - {
                    row_key(row, dataset) for row in rows
                }
                if missing:
                    raise ValueError(
                        f"BTS replacement removes {len(missing)} historical rows; previous snapshot retained pending review"
                    )
                snapshot = {
                    "schema_version": 1,
                    "dataset": dataset,
                    "source_metadata": meta,
                    "source_updated_at": datetime.fromtimestamp(
                        meta["rowsUpdatedAt"], timezone.utc
                    ).isoformat(),
                    "retrieved_at": utc_now(),
                    "rows": sorted(rows, key=lambda row: row_key(row, dataset)),
                }
                content = json.dumps(
                    snapshot, separators=(",", ":"), allow_nan=False
                ).encode()
                list(load(content))
                sha = hashlib.sha256(content).hexdigest()
                atomic_write_bytes(root / f"data/raw/aviation/{sha}.json", content)
                atomic_write_bytes(path, content)
                state["files"][dataset] = {
                    "status": "ok",
                    "sha256": sha,
                    "last_sync": utc_now(),
                    "collection_state": "upstream",
                    "rows_updated_at": meta["rowsUpdatedAt"],
                    "audit_month": date.today().isoformat()[:7],
                    "last_period": max(row["date"][:10] for row in rows),
                }
                print(
                    f"BTS {dataset}: {len(rows)} observations, through {state['files'][dataset]['last_period']}",
                    flush=True,
                )
            except Exception as exc:
                errors.append(f"{dataset}: {exc}")
                state["files"][dataset] = {
                    **previous,
                    "status": "error",
                    "detail": str(exc),
                }
            finally:
                state.update(
                    status="error" if errors else "ok",
                    errors=errors,
                    last_attempt=utc_now(),
                )
                atomic_write_json(state, state_path)
        for error in errors:
            print(error, file=sys.stderr)
        return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    raise SystemExit(sync(full=parser.parse_args().full))

"""Backfill and refresh reviewed publisher macro series."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.data_providers import enabled, environment
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.markets.macro_market.data import DATASETS, load, parse
from backend.markets.macro_market.publisher_series import FULL_SNAPSHOTS, IMF_FLOWS


def sync(root=ROOT, dataset_ids=None, full=False, request=get):
    root = Path(root)
    failures = []
    env = environment(root)
    # Both IMF flows request full snapshots even on an ordinary refresh.
    allowed = env.get("IMF_MACRO_ALLOWED_DATASETS") or ""
    imf_datasets = {item.strip() for item in allowed.split(",")}
    permission = (env.get("IMF_MACRO_PERMISSION_REF") or "").strip()
    with locked(root, "macro_market"):
        state_path = root / "state/macro_market.json"
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        now = datetime.now(timezone.utc)
        for dataset, (provider, url, frequency) in DATASETS.items():
            if dataset_ids and dataset not in dataset_ids:
                continue
            if provider == "IMF" and (
                not permission
                or not enabled("imf", root)
                or dataset not in imf_datasets
            ):
                continue
            path = root / "data/clean/macro_market" / f"{dataset}.json"
            status = state.get(dataset, {})
            try:
                old = json.loads(path.read_text()) if path.exists() else {"series": {}}
                params = {
                    "format": {"ECB": "csvdata", "OECD": "csvfile"}.get(provider, "csv")
                }
                request_options = {}
                if dataset in IMF_FLOWS:
                    request_options["headers"] = {
                        "Accept": "application/vnd.sdmx.data+csv;version=2.0.0"
                    }
                backfill = (
                    full
                    or dataset in FULL_SNAPSHOTS
                    or not old["series"]
                    or status.get("full_refresh_year") != now.year
                )
                if not backfill:
                    years = 1 if frequency == "daily" else 3
                    params["startPeriod"] = (
                        f"{now.year - years}-01-01"
                        if frequency in ("daily", "weekly")
                        else (
                            f"{now.year - years}-01"
                            if frequency == "monthly"
                            else f"{now.year - years}-Q1"
                        )
                    )
                response = request(url, params=params, timeout=90, **request_options)
                new = parse(dataset, response.content)
                if not any(
                    point["value"] is not None
                    for item in new.values()
                    for point in item["points"].values()
                ):
                    raise ValueError("No numeric provider observations")
                if dataset in FULL_SNAPSHOTS:
                    for key, entry in old["series"].items():
                        current = new[key]["points"]
                        if any(
                            point["value"] is not None and date not in current
                            for date, point in entry["points"].items()
                        ):
                            raise ValueError(
                                f"Publisher snapshot lost previously observed periods: {key}"
                            )
                    merged = new
                else:
                    merged = {**old["series"]}
                    for key, item in new.items():
                        merged[key] = {
                            **item,
                            "points": {
                                **merged.get(key, {}).get("points", {}),
                                **item["points"],
                            },
                        }
                snapshot = {"dataset": dataset, "series": merged}
                changed = merged != old["series"]
                if changed:
                    list(load(json.dumps(snapshot, allow_nan=False)))
                receipt = capture(
                    root,
                    provider.lower().replace(" ", "_"),
                    dataset,
                    response.content,
                    response.url,
                )
                if changed:
                    atomic_write_json(snapshot, path)
                state[dataset] = {
                    "status": "ok",
                    "checked_at": utc_now(),
                    "receipt": receipt,
                    "full_refresh_year": now.year
                    if backfill
                    else status.get("full_refresh_year"),
                }
                print(f"{provider} {dataset}: {len(merged)} series", flush=True)
            except Exception as exc:
                detail = redact_sensitive_text(exc)
                state[dataset] = {
                    **status,
                    "status": "error",
                    "detail": detail,
                    "checked_at": utc_now(),
                }
                failures.append(dataset)
                print(f"{provider} {dataset}: {detail}", file=sys.stderr, flush=True)
            atomic_write_json(state, state_path)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", action="append", choices=DATASETS)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    raise SystemExit(bool(sync(dataset_ids=args.dataset, full=args.full)))

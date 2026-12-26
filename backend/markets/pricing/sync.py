"""Collect preserved EIA daily history and prepare frontend pricing artifacts."""

import argparse
import json
from pathlib import Path

from backend.collectors.eia._sync import sync_eia
from backend.common.common import atomic_write_json, utc_now
from backend.common.redaction import redact_sensitive_text
from backend.markets.pricing.build import prepare
from backend.markets.pricing.validation import validate_frame
from backend.markets.pricing.contracts import collect
from backend.common.paths import ROOT


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)
    root = Path(root)
    config_path = root / "config/pricing_series.json"
    config = json.loads(config_path.read_text())
    failures = []
    health_path = root / "state/pricing_health.json"
    try:
        previous_health = json.loads(health_path.read_text())
    except FileNotFoundError:
        previous_health = {}
    previous_collection = previous_health.get("lastCollection")
    if previous_collection is None and previous_health.get("finishedAt"):
        previous_collection = {
            key: previous_health[key]
            for key in ("status", "finishedAt", "failures")
            if key in previous_health
        }
    if args.prepare_only:
        failures = (previous_collection or {}).get("failures", [])
    last_collection = previous_collection
    started = utc_now()
    atomic_write_json(
        dict(status="running", startedAt=started, lastCollection=last_collection),
        health_path,
    )
    if not args.prepare_only:
        try:
            contract_health = collect(root)
            failures.extend(
                dict(series="contracts:" + outcome["source"], error=outcome["error"])
                for outcome in contract_health["sources"]
                if outcome["status"] == "failed"
            )
        except Exception as exc:
            failures.append(dict(series="contracts", error=redact_sensitive_text(exc)))
        for name in config:
            try:
                sync_eia(
                    name,
                    full=args.full,
                    config_path=config_path,
                    validate_frame=validate_frame,
                )
            except Exception as exc:
                failures.append(dict(series=name, error=redact_sensitive_text(exc)))
                print(f"Pricing {name}: {failures[-1]['error']}", flush=True)
        last_collection = dict(
            status="partial" if failures else "ok",
            finishedAt=utc_now(),
            failures=failures,
        )
    try:
        catalog = prepare(
            root,
            config,
            failures,
            collection_mode="not_polled" if args.prepare_only else "polled",
        )
    except Exception as exc:
        atomic_write_json(
            dict(
                status="failed",
                startedAt=started,
                finishedAt=utc_now(),
                error=redact_sensitive_text(exc),
                failures=failures,
                lastCollection=last_collection,
            ),
            health_path,
        )
        raise
    atomic_write_json(
        dict(
            status="partial" if failures else "ok",
            startedAt=started,
            finishedAt=utc_now(),
            failures=failures,
            lastCollection=last_collection,
            collectionMode=catalog["collectionMode"],
        ),
        health_path,
    )
    for item in catalog["series"]:
        print(f"{item['id']}: {item['status']}, latest {item['latestDate']}")
    print("Contract-level market prices:", catalog["contractPrices"]["status"])
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

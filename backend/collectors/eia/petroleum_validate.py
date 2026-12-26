"""Validate primary histories and the published frontend generation offline."""

from pathlib import Path
import json
import sys
import math
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import read_csv_if_exists
from backend.collectors.eia.petroleum_build import company_series
from backend.collectors.eia.petroleum_data import (
    validate_company,
    config,
    clean_path,
    validate_api,
    read_company,
)


def validate_groups(root=ROOT):
    root = Path(root)
    results = {}
    for name, cfg in config(root).items():
        try:
            frame = read_csv_if_exists(clean_path(root, name))
            verified = validate_api(frame.to_dict("records"), cfg)
            if len(verified) != len(frame):
                raise ValueError("Clean file contains excluded observations")
            if (
                frame.publication_status.isna().any()
                or not frame.publication_status.eq(cfg["status"]).all()
            ):
                raise ValueError("Publication status does not match survey")
            results[name] = {"status": "ok", "rows": len(frame)}
        except Exception as exc:
            results[name] = {"status": "error", "error": str(exc)}
    try:
        validate_company(read_company(clean_path(root, "company")))
        results["company"] = {"status": "ok"}
    except Exception as exc:
        results["company"] = {"status": "error", "error": str(exc)}
    return results


def validate(root=ROOT):
    root = Path(root)
    groups = validate_groups(root)
    errors = [
        name + ": " + item["error"]
        for name, item in groups.items()
        if item["status"] == "error"
    ]
    base = root / "data/derived/eia_petroleum"
    try:
        catalog = json.loads((base / "catalog.json").read_text())
        generation = catalog.get("generation")
        target = base / "generations" / generation if generation else base
        ids = [meta["id"] for meta in catalog["series"]]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate frontend series IDs")
        expected = set()
        for name in config(root):
            frame = read_csv_if_exists(clean_path(root, name))
            if not frame.empty:
                expected.update(frame.series)
        company = read_company(clean_path(root, "company"))
        if not company.empty:
            expected.update(s["id"] for s in company_series(company))
        if set(ids) != expected:
            raise ValueError("Frontend series coverage differs from clean histories")
        for meta in catalog["series"]:
            payload = json.loads((target / "series" / f"{meta['id']}.json").read_text())
            points = payload["points"]
            dates = [p["date"] for p in points]
            if not dates or dates != sorted(set(dates)):
                raise ValueError(meta["id"] + ": dates not unique/sorted")
            if payload["meta"] != meta:
                raise ValueError(meta["id"] + ": catalog/history generation mismatch")
            if (
                meta["latest_period"] != dates[-1]
                or meta["latest_value"] != points[-1]["value"]
            ):
                raise ValueError(meta["id"] + ": latest observation mismatch")
            if any(
                isinstance(v, float) and not math.isfinite(v)
                for p in points
                for v in p.values()
            ):
                raise ValueError(meta["id"] + ": nonfinite value")
        groups["frontend"] = {
            "status": "ok",
            "series": len(ids),
            "generation": generation,
        }
    except Exception as exc:
        errors.append("frontend artifacts: " + str(exc))
        groups["frontend"] = {"status": "error", "error": str(exc)}
    atomic_write_json(
        {"checked_at": utc_now(), "groups": groups},
        root / "state/eia_petroleum_validation.json",
    )
    return errors


if __name__ == "__main__":
    errors = validate()
    print("\n".join(errors) if errors else "EIA petroleum validation passed")
    sys.exit(bool(errors))

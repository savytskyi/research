"""Weekly working gas observations and collection coverage at one Energy generation."""

from backend.common.common import load_json
from backend.common.paths import CHECKOUT

NATIONAL = "us_working_gas_storage_weekly"
PREFIX = "us_working_gas_storage_"


def definitions(root):
    path = root / "config/eia_series.json"
    return {
        name: cfg
        for name, cfg in load_json(
            path if path.is_file() else CHECKOUT / "config/eia_series.json"
        ).items()
        if cfg.get("release_schedule") == "eia_wngsr"
    }


def published(view, configured):
    by_code = {cfg["series_id"]: name for name, cfg in configured.items()}
    items = {
        item["id"]: by_code[item["source_series_id"]]
        for item in view.provider_series("EIA", list(by_code))
    }
    runs = {
        run["dataset"]: run
        for run in view.runs()
        if run["source"] == "EIA" and run["dataset"] in configured
    }
    result = {}
    for name, cfg in configured.items():
        run = runs.get(name, {})
        result[name] = dict(
            id=name,
            label=cfg["description"],
            code=cfg["series_id"],
            points=[],
            status=run.get("status", "unavailable"),
            checked_at=run.get("finished_at"),
            last_success_at=run.get("last_upstream_success_at"),
            detail=run.get("detail") if run.get("status") == "error" else None,
        )
    for sid, _, history, error in view.histories(items):
        if error is not None:
            result[items[sid]].update(
                status="unavailable", detail="Published storage history is unavailable"
            )
            continue
        result[items[sid]]["points"] = [
            dict(date=p["date"], value=p["value"]) for p in history["points"]
        ]
    return result


def incomplete(series):
    return [
        name
        for name, item in series.items()
        if item["status"] != "ok" or not item["points"]
    ]

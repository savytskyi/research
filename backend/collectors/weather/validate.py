"""Validate every configured weather snapshot before catalog ingestion."""

import json
from backend.common.common import ROOT
from backend.collectors.weather.core import validate_config
from backend.collectors.weather.sync import validate_snapshot


def validate(root=ROOT):
    cfg = json.loads((root / "config/weather_regions.json").read_text())
    validate_config(cfg)
    for region in cfg["regions"] + cfg.get("supplemental", {}).get("regions", []):
        path = root / "data/clean/weather" / f"{region['id']}.json"
        data = json.loads(path.read_text())
        if data.get("region", {}).get("id") != region["id"]:
            raise ValueError("Weather snapshot region mismatch")
        validate_snapshot(data)
    if cfg.get("supplemental", {}).get("enabled"):
        from backend.collectors.weather.supplemental import validate_supplemental

        validate_supplemental(root)


if __name__ == "__main__":
    validate()
    print("Configured weather snapshots validated")

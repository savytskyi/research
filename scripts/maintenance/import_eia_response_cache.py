"""Seed missing weekly EIA history from exported EIA API response caches."""

import argparse
import base64
import csv
import hashlib
import json
from pathlib import Path

import pandas as pd

from backend.collectors.eia.gas_weekly import repair_regional_storage
from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_csv, read_csv_if_exists
from backend.common.snapshots import capture


def recover(root, cache, apply):
    configs = json.loads((root / "config/eia_series.json").read_text())
    if apply:
        repair_regional_storage(root, configs)
    names = {
        cfg["series_id"]: name
        for name, cfg in configs.items()
        if name.startswith("us_working_gas_storage_")
        or name == "us_total_petroleum_product_supplied_weekly"
    }
    for path in sorted(cache.glob("*/*.csv")):
        with path.open(newline="") as file:
            parts = list(csv.DictReader(file))
        if not parts:
            continue
        header = parts[0]
        url = header["request_url"]
        code = (
            url.split(".")[-2]
            if url.startswith("https://api.eia.gov/v2/seriesid/")
            else ""
        )
        if code not in names:
            continue
        parts.sort(key=lambda row: int(row["chunk_index"]))
        if len(parts) != int(header["chunk_count"]) or any(
            row["body_encoding"] != "base64"
            or int(row["chunk_index"]) != index
            or row["response_sha256"] != header["response_sha256"]
            for index, row in enumerate(parts)
        ):
            raise ValueError(f"Incomplete cache export for {code}")
        payload = base64.b64decode(
            "".join(row["body_chunk"] for row in parts), validate=True
        )
        if hashlib.sha256(payload).hexdigest() != header["response_sha256"]:
            raise ValueError(f"Invalid cached checksum for {code}")
        name = names[code]
        frame = pd.DataFrame(json.loads(payload)["response"]["data"])
        if (
            set(frame["series"]) != {code}
            or set(frame["units"]) != {configs[name]["expected_unit"]}
            or frame["period"].duplicated().any()
        ):
            raise ValueError(f"Unexpected cached data for {code}")
        frame["value"] = pd.to_numeric(frame["value"], errors="raise")
        frame["first_seen_at"] = header["cached_at"]
        frame = frame[
            [
                "period",
                "series",
                "series-description",
                "value",
                "units",
                "first_seen_at",
            ]
        ]
        output = root / "data/clean/eia" / f"{name}.csv"
        current = read_csv_if_exists(output)
        if not current.empty:
            frame = frame.loc[~frame["period"].isin(current["period"])]
        if not frame.empty:
            print(
                f"{name}: {len(frame)} cached rows, {frame.period.min()} to {frame.period.max()}"
            )
            if apply:
                capture(
                    root,
                    "eia",
                    # Recorded capture name: keeps the origin and matches earlier imports.
                    name + "_fundamental_lab",
                    payload,
                    url,
                    retrieved_at=header["cached_at"],
                )
                atomic_write_csv(
                    pd.concat([current, frame]).sort_values("period"), output
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    recover(ROOT, args.cache, args.apply)

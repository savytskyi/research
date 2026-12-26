"""Refresh Lower 48 and regional working gas storage on the WNGSR calendar."""

import argparse

import pandas as pd

from .sync_all_eia import sync_series
from backend.common.common import ROOT
from backend.storage.path_io import read_data_bytes
from backend.common.file_lock import locked
from backend.markets.energy.gas_storage import definitions
from backend.markets.energy.store import archive_input
from backend.markets.energy.sync import publish_weekly_gas_storage
from backend.storage import datasets, for_root


def repair_regional_storage(root, configured):
    """Move observations by publisher code, preserving existing observation clocks."""
    names = {
        f"clean.eia.{name}": cfg["series_id"]
        for name, cfg in configured.items()
        if name.startswith("us_working_gas_storage_")
        and name != "us_working_gas_storage_weekly"
    }
    storage = for_root(root)

    def snapshots():
        return {key: datasets.read(storage, key) for key in names}

    def misassigned(data):
        return {
            key
            for key, frame in data.items()
            if not frame.empty and set(frame["series"]) != {names[key]}
        }

    with storage.read("fundamentals"):
        needs_repair = misassigned(snapshots())
    if not needs_repair:
        return
    with storage.write("fundamentals"):
        current = snapshots()
        needs_repair = misassigned(current)
        if not needs_repair:
            return
        rows = pd.concat([frame for frame in current.values() if not frame.empty])
        if not set(rows["series"]).issubset(names.values()):
            raise ValueError("Unexpected publisher series in regional storage history")
        for key, code in names.items():
            existing = current[key]
            misplaced = rows.loc[rows["series"].eq(code)]
            if key not in needs_repair and len(misplaced) == len(existing):
                continue
            if misplaced.groupby("period")["value"].nunique(dropna=False).gt(1).any():
                raise ValueError(f"Conflicting retained values for {code}")
            # Duplicate copies can have different collection clocks. Preserve the
            # earliest known one without converting the original timestamp text.
            corrected = (
                misplaced.assign(
                    _seen=pd.to_datetime(
                        misplaced["first_seen_at"], utc=True, format="mixed"
                    )
                )
                .sort_values("_seen", kind="stable")
                .drop_duplicates("period")
                .drop(columns="_seen")
                .sort_values("period")
            )
            path = root / f"data/clean/eia/{key.removeprefix('clean.eia.')}.csv"
            if not existing.empty:
                archive = archive_input(root, read_data_bytes(path))
                print(f"Retained pre-repair {key} as {archive}")
            datasets.write(storage, key, corrected, legacy_path=path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repair-only",
        action="store_true",
        help="Repair and publish retained history without contacting EIA",
    )
    args = parser.parse_args(argv)
    configured = definitions(ROOT)
    with locked(ROOT, "eia_gas_weekly"):
        repair_regional_storage(ROOT, configured)
        failed = {} if args.repair_only else sync_series(configured)
        generation = publish_weekly_gas_storage(ROOT, configured, failed=failed)
    return int(bool(generation["incomplete_storage"]))


if __name__ == "__main__":
    raise SystemExit(main())

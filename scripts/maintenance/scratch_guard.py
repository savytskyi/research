"""Check before creating a development/benchmark data copy (CLAUDE.md, "Development data").

    /usr/bin/python3 maintenance/scratch_guard.py                       # free space + existing copies
    /usr/bin/python3 maintenance/scratch_guard.py --copy data/clean/eia_petroleum state/foo.json
    /usr/bin/python3 maintenance/scratch_guard.py --planned-gb 3

Refuses (exit 1) when a requested source is a whole production tree (data, state, data/energy,
data/energy/objects, data/derived, data/clean, data/raw, data/derived/petroleum_trade...) or when free space
after the copy would fall below MIN_FREE_GB. Warns about existing scratchpad copies of production
data (they pin production blocks; maintenance/scratch_copies.py). Never deletes or copies anything.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

from backend.common.storage_local import host_layout  # noqa: E402
from scripts.maintenance import scratch_copies  # noqa: E402
from backend.common.paths import ROOT

MIN_FREE_GB = 50
WHOLE_TREES = {
    "data",
    "state",
    "data/energy",
    "data/energy/objects",
    "data/energy/raw",
    "data/derived",
    "data/clean",
    "data/raw",
    "data/derived/petroleum_trade",
    "data/derived/petroleum_trade/slices",
    "data/derived/oil_market",
    "state/oil_market_history_cache",
}


def tree_bytes(path):
    path = Path(path)
    if path.is_file():
        return path.stat().st_size
    total = 0
    for dirpath, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def check(
    copy=(),
    planned_bytes=0,
    production=None,
    scratch_root=scratch_copies.SCRATCH_ROOT,
    free=None,
):
    """(errors, warnings, details)."""
    if production is None:
        production = host_layout(ROOT).get("root") or ROOT
    production = Path(production).resolve()
    protected = {(production / relative).resolve() for relative in WHOLE_TREES}
    protected.add(production)
    errors, warnings = [], []
    for source in copy:
        path = (production / source).resolve()
        if path in protected:
            errors.append(
                f"{source}: copying a whole production tree is not allowed; copy the files the task reads, "
                "or symlink read-only inputs"
            )
        elif path.exists():
            planned_bytes += tree_bytes(path)
        else:
            errors.append(f"{source}: does not exist")
    free = shutil.disk_usage(production).free if free is None else free
    after = free - planned_bytes
    if after < MIN_FREE_GB * 1e9:
        errors.append(
            f"free space after the copy would be {after / 1e9:.1f} GB (< {MIN_FREE_GB} GB); "
            "remove finished scratch data first"
        )
    existing = [str(p) for p in scratch_copies.find(scratch_root)]
    if existing:
        warnings.append(
            f"{len(existing)} scratchpad copies of production data exist (they keep production blocks "
            "allocated); delete them when their task is done: " + ", ".join(existing)
        )
    return (
        errors,
        warnings,
        dict(free_bytes=free, planned_bytes=planned_bytes, existing_copies=existing),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--copy",
        nargs="*",
        default=[],
        help="production paths (relative to the checkout) to be copied",
    )
    parser.add_argument(
        "--planned-gb",
        type=float,
        default=0.0,
        help="additional bytes the task will write, in GB",
    )
    args = parser.parse_args(argv)
    errors, warnings, details = check(args.copy, int(args.planned_gb * 1e9))
    print(
        f"free {details['free_bytes'] / 1e9:.1f} GB, planned {details['planned_bytes'] / 1e9:.2f} GB"
    )
    for warning in warnings:
        print(f"WARNING {warning}")
    for error in errors:
        print(f"REFUSED {error}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

# fmt: off
"""Sync the configured EIA series (config/eia_series.json), or only the named ones.

    python -m backend.collectors.eia.sync_all_eia                          # every series except natural gas storage
    python -m backend.collectors.eia.sync_all_eia us_crude_exports_weekly  # one series
"""
# fmt: on

import argparse

from backend.common.common import CONFIG, load_json
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text
from ._sync import sync_eia


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "series",
        nargs="*",
        help="series names from config/eia_series.json (default: all)",
    )
    names = parser.parse_args(argv).series
    configured = load_json(CONFIG / "eia_series.json")
    unknown = sorted(set(names) - set(configured))
    if unknown:
        parser.error(f"unknown EIA series: {', '.join(unknown)}")
    selected = {
        name: cfg
        for name, cfg in configured.items()
        if (
            name in names
            if names
            else cfg.get("release_schedule") not in {"eia_wngsr", "eia_930"}
        )
    }
    return int(bool(sync_series(selected)))


def sync_series(names):
    """Refresh each dataset and return the failures by name."""
    failed = {}
    for name in names:
        try:
            sync_eia(name)
        except Exception as e:
            message = redact_sensitive_text(e)
            failed[name] = message
            append_run_log("EIA", name, "error", note=message)
            print(f"\nERROR syncing {name}: {message}")
    if failed:
        name, message = next(iter(failed.items()))
        print(f"\nEIA sync failed for {len(failed)} dataset(s). {name}: {message}")
    return failed


if __name__ == "__main__":
    raise SystemExit(main())

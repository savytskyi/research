"""Validate retained IES histories without HTTP."""

from pathlib import Path
from backend.common.common import ROOT


def check(root=ROOT):
    from backend.collectors.eia.international_integrity import DATASETS, verified_clean
    from backend.common.common import atomic_write_json, utc_now

    groups = {}
    for name in DATASETS:
        try:
            verified_clean(root, name)
            groups[name] = {"status": "ok"}
        except (OSError, ValueError, KeyError) as exc:
            groups[name] = {"status": "error", "error": str(exc)}
    atomic_write_json(
        {"checked_at": utc_now(), "groups": groups},
        Path(root) / "state/eia_international_validation.json",
    )
    errors = [
        name + ": " + item["error"]
        for name, item in groups.items()
        if item["status"] == "error"
    ]
    if errors:
        raise ValueError("; ".join(errors))
    return len(groups)


if __name__ == "__main__":
    print("EIA international validated:", check(), "datasets")

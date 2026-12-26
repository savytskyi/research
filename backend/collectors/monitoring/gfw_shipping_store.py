"""Repack retained GFW shipping generations using the current storage format."""

import argparse

from backend.common.paths import ROOT
from backend.common.file_lock import locked
from backend.collectors.monitoring.gfw_shipping import load, publish


def migrate(root):
    """Local-only atomic migration; old generations and raw evidence are retained."""
    with locked(root, "gfw_shipping"):
        manifest, tables = load(root)
        if not manifest:
            return False
        publish(root, manifest, tables)
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Local shipping storage maintenance (no provider requests)"
    )
    parser.add_argument("command", choices=("migrate",))
    parser.parse_args()
    print(
        "Shipping storage migrated; archives retained"
        if migrate(ROOT)
        else "No shipping history to migrate"
    )

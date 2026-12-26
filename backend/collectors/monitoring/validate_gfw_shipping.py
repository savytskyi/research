import argparse

from backend.collectors.monitoring.gfw_shipping import load, validate
from backend.collectors.monitoring.gfw_shipping_summary import validate_prepared
from backend.common.common import ROOT

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Verify committed shipping snapshots; optionally audit all raw history"
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Revalidate every archived receipt, revision, withdrawal and daily metric",
    )
    args = parser.parse_args()
    manifest, tables = load(ROOT)
    if manifest:
        full = args.full or manifest.get("validation_policy") != "incremental_v1"
        if full:
            validate(ROOT, manifest, tables)
        validate_prepared(ROOT, manifest, tables)
        print(
            "GFW shipping PASS: "
            + (
                "full history and raw provenance"
                if full
                else "snapshot checksums and prepared data; new evidence validated at publication"
            )
            + " verified"
        )
    else:
        print("GFW shipping validation SKIPPED: no committed history")

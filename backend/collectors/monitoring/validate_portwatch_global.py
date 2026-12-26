import sys
from backend.collectors.monitoring.portwatch_global import (
    validate_committed,
    load_config,
)
from backend.common.common import ROOT

if __name__ == "__main__":
    try:
        report = validate_committed(ROOT, load_config(ROOT))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    counts = report.groupby(["dataset", "status"]).size().to_dict()
    print("PortWatch global integrity PASS; coverage status: " + str(counts))
    for dataset, freshness in (
        report.groupby("dataset")["dataset_freshness"].first().items()
    ):
        if freshness != "fresh":
            print(f"WARN {dataset}: latest observation is {freshness}", file=sys.stderr)

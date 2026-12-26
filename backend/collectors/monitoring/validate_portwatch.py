import sys
from backend.collectors.monitoring.portwatch import validate_committed
from backend.common.common import ROOT, load_json

if __name__ == "__main__":
    try:
        print(validate_committed(ROOT, load_json(ROOT / "config/portwatch.json")))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)

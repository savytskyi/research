import sys
from backend.collectors.monitoring.copernicus import validate_committed
from backend.common.common import ROOT

if __name__ == "__main__":
    try:
        print(validate_committed(ROOT))
    except Exception as exc:
        print("Copernicus validation failed: " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)

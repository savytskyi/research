"""Verify downloaded research copies without creating an OPEC data archive."""

import argparse
import hashlib
import json
from pathlib import Path

from backend.collectors.opec.collector import parse_pdf


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pdf", action="append", required=True, help="YYYY-MM=/absolute/path.pdf"
    )
    args = parser.parse_args()
    results, failed = [], False
    for item in args.pdf:
        vintage, filename = item.split("=", 1)
        content = Path(filename).read_bytes()
        row = {"vintage": vintage, "sha256": hashlib.sha256(content).hexdigest()}
        try:
            release = parse_pdf(content, vintage)
            row.update(
                status="verified",
                released=release["released"],
                production_cells=len(release["production"]),
                production_months=sorted({r["period"] for r in release["production"]}),
                forecast_cells=len(release["forecasts"]),
                forecast_periods=sorted({r["period"] for r in release["forecasts"]}),
                basket_months=sorted({r["period"] for r in release["basket"]}),
            )
        except Exception as exc:
            row.update(status="rejected", error=str(exc))
            failed = True
        results.append(row)
    print(json.dumps(results, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

"""Build infrastructure research from local evidence only; historical cutoffs use UTC."""

from pathlib import Path
import argparse
import json
from datetime import datetime, timedelta, timezone
from backend.collectors.monitoring.infrastructure import (
    evaluate,
    load_inputs,
    stamp,
    write_outputs,
    validate_config,
)
from backend.common.common import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "config/infrastructure_rules.json",
        help="Versioned rule configuration, or a saved status JSON for exact parameter replay",
    )
    parser.add_argument("--as-of", help="Timezone-aware cutoff; defaults to now")
    parser.add_argument(
        "--start-date", help="Optional historical daily range start (YYYY-MM-DD)"
    )
    args = parser.parse_args()
    cutoff = stamp(args.as_of) if args.as_of else datetime.now(timezone.utc)
    saved = json.loads(args.config.read_text())
    config = saved.get("rule_parameters", saved)
    validate_config(config)
    inputs = load_inputs(ROOT)
    cutoffs = []
    if args.start_date:
        day = datetime.fromisoformat(args.start_date).replace(tzinfo=timezone.utc)
        if day.date() > cutoff.date():
            parser.error("start-date exceeds cutoff")
        while day.date() < cutoff.date():
            cutoffs.append(day + timedelta(days=1) - timedelta(microseconds=1))
            day += timedelta(days=1)
    cutoffs.append(cutoff)
    results = [
        evaluate(inputs, a, config, c) for c in cutoffs for a in config["assets"]
    ]
    write_outputs(ROOT, results)
    print(
        "Infrastructure status: "
        + str(len(results))
        + " rows; data/derived/infrastructure_status_daily.csv"
    )


if __name__ == "__main__":
    main()

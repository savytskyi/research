"""Read-only data-quality audit of the published energy catalog.

    python -m backend.markets.energy.quality_report [--source EIA --source JODI]

Summarizes the quality findings of the latest published energy generation (fundamentals.duckdb): energy.quality runs
on every series when a generation is published (energy/derive.py) and its findings are stored with the series; this
report reads them (no re-derivation, no file) and writes reports/data_quality.json.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path


from backend.common.common import atomic_write_json, utc_now
from backend.markets.energy.quality import RULESET_VERSION, delay_status
from backend.common.paths import ROOT

TOP_ISSUES = 300


def summarize(series, now=None):
    """Counts by quality status, finding code, delay status and source."""
    now = now or datetime.now(timezone.utc)
    by_source, codes, delays, issues = {}, Counter(), Counter(), []
    for item in series:
        quality = item.get("quality") or {}
        delay = delay_status(item, now)
        delays[delay["status"]] += 1
        codes.update(quality.get("counts", {}))
        row = by_source.setdefault(
            item["source"],
            dict(
                series=0,
                numeric_series=0,
                quality=Counter(),
                delay=Counter(),
                codes=Counter(),
            ),
        )
        row["series"] += 1
        row["numeric_series"] += int(
            (item.get("summary") or {}).get("latest_value") is not None
        )
        row["quality"][quality.get("status", "unchecked")] += 1
        row["delay"][delay["status"]] += 1
        row["codes"].update(quality.get("counts", {}))
        for finding in quality.get("findings", []):
            if finding["severity"] != "info":
                issues.append(
                    dict(
                        series_id=item["id"],
                        source=item["source"],
                        title=item["title"],
                        country=item.get("country") or item.get("region"),
                        unit=item["unit"],
                        **finding,
                    )
                )
    issues.sort(
        key=lambda f: (
            f["severity"] != "error",
            f["source"],
            f["title"],
            f["period"] or "",
        )
    )
    return dict(
        series=len(series),
        quality=dict(
            Counter((s.get("quality") or {}).get("status", "unchecked") for s in series)
        ),
        finding_counts=dict(codes.most_common()),
        delay=dict(delays.most_common()),
        sources={
            k: {
                **v,
                "quality": dict(v["quality"]),
                "delay": dict(v["delay"]),
                "codes": dict(v["codes"]),
            }
            for k, v in sorted(by_source.items())
        },
        issues=issues[:TOP_ISSUES],
        issues_total=len(issues),
    )


def build(root, sources=None, now=None, generation=None):
    from backend.markets.energy.catalog import Catalog

    with Catalog(Path(root)).at(generation) as view:
        where, params = (
            ("d.source = ANY(?::VARCHAR[])", [sorted(sources)])
            if sources
            else (None, ())
        )
        selected = view.items(where, params, public=True)
        return dict(
            generated_at=utc_now(),
            ruleset=view.info["ruleset"],
            quality_ruleset=RULESET_VERSION,
            generation=view.generation,
            catalog_published_at=view.published_at,
            scope="Public catalog series (bilateral UN Comtrade pairs excluded)",
            **summarize(selected, now),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source", action="append", help="Limit to a catalog source (repeatable)"
    )
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--output", default="reports/data_quality.json")
    args = parser.parse_args(argv)
    report = build(args.root, set(args.source) if args.source else None)
    atomic_write_json(report, Path(args.root) / args.output)
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "series",
                    "quality",
                    "finding_counts",
                    "delay",
                    "issues_total",
                )
            },
            indent=1,
        )
    )


if __name__ == "__main__":
    main()

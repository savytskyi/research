"""Read grain fundamentals for the commodity pages."""

import argparse
from datetime import date
import json

import backend.storage as storage
from backend.common.paths import ROOT

CROPS = ("corn", "wheat", "soybeans")
SOURCES = ("wasde", "psd", "crop_progress", "export_sales", "quick_stats")
SELECT = """
WITH current_releases AS (
    SELECT * FROM agriculture.releases WHERE source = ?
    QUALIFY row_number() OVER (PARTITION BY url ORDER BY retrieved_at DESC) = 1
), available AS (
    SELECT o.region, metric, period, published, unit, value, status, variant, r.retrieved_at
    FROM agriculture.observations o JOIN current_releases r USING (source, url, sha256)
    WHERE crop = ? AND region = ?
      AND NOT (o.source = 'wasde' AND region = 'United States' AND unit = 'million metric tons')
)
SELECT * FROM available
QUALIFY row_number() OVER (
    PARTITION BY metric, period, published, unit, CASE WHEN ? = 'wasde' THEN '' ELSE variant END,
        CASE WHEN ? = 'export_sales' THEN status ELSE '' END
    ORDER BY variant DESC, retrieved_at DESC
) = 1
ORDER BY period, published, metric, variant
"""


def stocks_to_use(rows, source, region):
    if source not in ("psd", "wasde"):
        return []
    grouped = {}
    for row in rows:
        key = (
            row["period"],
            row["published"],
            row["unit"],
            row["variant"] if source == "wasde" else "",
        )
        grouped.setdefault(key, {})[row["metric"]] = row
    ratios = []
    for metrics in grouped.values():
        stocks = metrics.get("ending_stocks")
        domestic = metrics.get("domestic_use")
        exports = metrics.get("exports")
        if not stocks:
            continue
        if region == "World":
            use = domestic["value"] if domestic else None
        elif total := metrics.get("total_use"):
            use = total["value"]
        else:
            use = domestic["value"] + exports["value"] if domestic and exports else None
        if use is not None and use > 0:
            ratios.append(
                dict(
                    stocks,
                    metric="stocks_to_use",
                    unit="%",
                    value=100 * stocks["value"] / use,
                )
            )
    return ratios


def read(root, crop, source, region):
    result = {"regions": [], "region": region, "points": [], "sources": []}
    db = storage.for_root(root).database("fundamentals")
    if not db.path.exists():
        return result
    with db.read() as con:
        if not con.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'agriculture' AND table_name = 'observations'"
        ).fetchone():
            return result
        result["sources"] = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT source FROM agriculture.observations WHERE crop = ? ORDER BY source",
                [crop],
            ).fetchall()
        ]
        result["regions"] = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT region FROM agriculture.observations WHERE crop = ? AND source = ? ORDER BY region",
                [crop, source],
            ).fetchall()
        ]
        if not result["regions"]:
            return result
        if region not in result["regions"]:
            region = next(
                (
                    name
                    for name in ("World", "United States")
                    if name in result["regions"]
                ),
                result["regions"][0],
            )
        result["region"] = region
        cur = con.execute(SELECT, [source, crop, region, source, source])
        names = [col[0] for col in cur.description]
        points = [
            dict(zip(names, (v.isoformat() if isinstance(v, date) else v for v in row)))
            for row in cur.fetchall()
        ]
    result["points"] = points + stocks_to_use(points, source, region)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("crop", choices=CROPS)
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("region")
    args = parser.parse_args()
    print(json.dumps(read(ROOT, args.crop, args.source, args.region), allow_nan=False))


if __name__ == "__main__":
    main()

"""Read the latest metals observations and their archived revisions."""

import argparse
from datetime import date
import json

import backend.storage as storage
from backend.common.common import atomic_write_json
from backend.storage.path_io import read_data_bytes
from backend.markets.metals.data import METALS
from backend.common.paths import ROOT

PUBLICATION = "state/metals_charts.json"
MARKET_INPUTS = (
    "data/clean/world_bank/pink_sheet_metals.csv",
    "data/clean/us_macro/real_yield_10y_daily.csv",
    "data/clean/us_macro/treasury_yield_10_daily.csv",
    "data/clean/us_macro/inflation_breakeven_10y_daily.csv",
    "data/clean/us_macro/broad_usd_index_daily.csv",
)
CURRENT = """
SELECT * EXCLUDE (metal) FROM metals.observations WHERE metal = ?
QUALIFY row_number() OVER (PARTITION BY metric, period ORDER BY
    CASE source WHEN 'usgs_mcs' THEN 3 WHEN 'usgs_myb' THEN 2 ELSE 1 END DESC,
    edition DESC, retrieved_at DESC) = 1
ORDER BY metric, period
"""


def records(cursor):
    names = [col[0] for col in cursor.description]
    return [
        dict(zip(names, (v.isoformat() if isinstance(v, date) else v for v in row)))
        for row in cursor.fetchall()
    ]


def read(root, metal, metric=None, period=None):
    empty = {"points": [], "revisions": []}
    db = storage.for_root(root).database("fundamentals")
    if not db.path.exists():
        return empty
    with db.read() as con:
        if not con.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'metals' AND table_name = 'observations'"
        ).fetchone():
            return empty
        if metric is None:
            return dict(empty, points=records(con.execute(CURRENT, [metal])))
        return dict(
            empty,
            revisions=records(
                con.execute(
                    "SELECT * EXCLUDE (metal) FROM metals.observations WHERE metal = ? AND metric = ? AND period = ? "
                    "ORDER BY published DESC NULLS LAST, edition DESC, retrieved_at DESC",
                    [metal, metric, period],
                )
            ),
        )


def publish(root, db):
    """Project the chart inputs from DuckDB for interactive reads."""
    with db.read() as con:
        points = {metal: records(con.execute(CURRENT, [metal])) for metal in METALS}
        revisions = records(
            con.execute(
                "SELECT * FROM metals.observations "
                "ORDER BY published DESC NULLS LAST, edition DESC, retrieved_at DESC"
            )
        )
        market = {}
        for path in MARKET_INPUTS:
            try:
                market[path] = read_data_bytes(root / path).decode("utf-8")
            except FileNotFoundError:
                market[path] = None
    atomic_write_json(
        {"points": points, "revisions": revisions, "market": market}, root / PUBLICATION
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metal", choices=METALS)
    parser.add_argument("--metric")
    parser.add_argument("--period", type=date.fromisoformat)
    args = parser.parse_args()
    if bool(args.metric) != bool(args.period):
        parser.error("--metric and --period must be supplied together")
    print(json.dumps(read(ROOT, args.metal, args.metric, args.period), allow_nan=False))


if __name__ == "__main__":
    main()

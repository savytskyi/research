"""Compare current futures identities with retained qualified IBKR editions."""

import argparse
from contextlib import closing
from itertools import groupby
import json
from pathlib import Path

import duckdb

from backend.markets.instruments import FUTURES, futures_multiplier_conflict
from backend.markets.options.duck import Connection
from backend.markets.pricing.contract_editions import FIELDS, qualified_terms


def _terms(row):
    return tuple(row[field] for field in FIELDS)


def check(options_path, ibkr_path):
    """Report differences, including ambiguous evidence and newer current observations."""
    current = {}
    for name, path in (("options", options_path), ("ibkr", ibkr_path)):
        with closing(duckdb.connect(str(path), read_only=True)) as raw:
            current[name] = {
                row["con_id"]: row
                for row in Connection(raw).rows("SELECT * FROM futures_contracts")
            }
    with closing(duckdb.connect(str(ibkr_path), read_only=True)) as raw:
        db = Connection(raw)
        observed = (
            "coalesce(observed_at, available_at)"
            if "observed_at" in db.columns("futures_contract_editions")
            else "available_at"
        )
        editions = db.rows(
            f"""SELECT id, con_id, {observed} AS observation, available_at, {", ".join(FIELDS)}
                FROM futures_contract_editions ORDER BY con_id, observation DESC, id"""
        )
    best_by_id = {}
    report = []
    for con_id, rows in groupby(editions, key=lambda row: row["con_id"]):
        versions = list(rows)
        best = next((row for row in versions if qualified_terms(row)), None)
        if best is None:
            continue
        best_by_id[con_id] = best
        ambiguous = any(
            row["observation"] == best["observation"]
            and _terms(row) != _terms(best)
            and not futures_multiplier_conflict(row["symbol"], row["multiplier"])
            for row in versions
        )
        for name, catalog in current.items():
            entry = catalog.get(con_id)
            if (
                entry
                and entry["sec_type"] == "FUT"
                and futures_multiplier_conflict(entry["symbol"], entry["multiplier"])
            ):
                continue  # Report fixed-size conflicts even without an eligible edition.
            if ambiguous:
                status = "ambiguous_edition"
            elif entry is None:
                status = "missing_current"
            elif _terms(entry) == _terms(best) and entry["sec_type"] == "FUT":
                continue
            elif (at := entry.get("metadata_observed_at")) and at > best["observation"]:
                status = "current_observed_later"
            elif any(
                row["observation"] < best["observation"]
                and _terms(row) == _terms(entry)
                for row in versions
            ):
                status = "matches_older_edition"
            else:
                status = "different_terms"
            report.append(
                dict(
                    database=name,
                    con_id=con_id,
                    status=status,
                    current=entry,
                    edition=best,
                )
            )
    for name, catalog in current.items():
        for con_id, entry in catalog.items():
            if entry["sec_type"] == "FUT" and futures_multiplier_conflict(
                entry["symbol"], entry["multiplier"]
            ):
                report.append(
                    dict(
                        database=name,
                        con_id=con_id,
                        status="multiplier_conflicts_with_reviewed_spec",
                        expected_multiplier=FUTURES[entry["symbol"]].multiplier,
                        current=entry,
                        edition=best_by_id.get(con_id),
                    )
                )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("options_database", type=Path)
    parser.add_argument("ibkr_database", type=Path)
    args = parser.parse_args(argv)
    if not all(path.is_file() for path in (args.options_database, args.ibkr_database)):
        parser.error("both database files must exist")
    report = check(args.options_database, args.ibkr_database)
    print(json.dumps(report, indent=2, default=str))
    return int(bool(report))


if __name__ == "__main__":
    raise SystemExit(main())

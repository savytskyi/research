"""Remove the energy publication generations (migration energy/0002_publication) so code from before it can open
fundamentals.duckdb again. REPORT-ONLY unless --apply is given.

    /usr/bin/python3 maintenance/revert_energy_publication_schema.py [--root DIR] [--apply]

Code refuses a database with an applied migration it does not know (storage.migrations.check), so after migration
0002 a code rollback below commit "energy: publish generations into fundamentals.duckdb" fails every energy job until
this runs. 0002 only added tables (generations, derived rows, overview groups, source health) and a sequence: dropping
them loses only derived, rebuildable data. Observations, revisions, vintages, sync runs and every other table are
untouched. Order (deploy/README.md, *Schema-compatible rollback*): switch the checkout to the rollback tag first, then
run this from a checkout that still has 0002 (a worktree of the newer commit), so nothing reapplies 0002 in between.
It refuses if a later energy migration is applied.
"""

import argparse
import json
from pathlib import Path
from backend.common.paths import ROOT


COMPONENT, VERSION = "energy", 2
OBJECTS = (
    ("TABLE", "energy_source_health"),
    ("TABLE", "energy_overview_groups"),
    ("TABLE", "energy_series_derived"),
    ("TABLE", "energy_publication_sources"),
    ("TABLE", "energy_publications"),
    ("SEQUENCE", "energy_publication_seq"),
)


def revert(root, apply=False):
    from backend.markets.energy.db import Database

    db = Database(root)
    if not db.exists():
        return dict(applied=False, reason="no database")
    with db.write() as con:
        versions = [
            r[0]
            for r in con.execute(
                "SELECT version FROM _schema_migrations WHERE component = ?",
                [COMPONENT],
            ).fetchall()
        ]
        if VERSION not in versions:
            return dict(
                applied=False, reason="migration 0002 is not applied", versions=versions
            )
        if max(versions) > VERSION:
            raise SystemExit(
                f"later energy migrations are applied ({versions}): revert those first"
            )
        generations = con.execute(
            "SELECT status, COUNT(*) FROM energy_publications GROUP BY status"
        ).fetchall()
        report = dict(
            applied=apply,
            generations={s: n for s, n in generations},
            derived_rows=con.execute(
                "SELECT COUNT(*) FROM energy_series_derived"
            ).fetchone()[0],
        )
        if apply:
            for kind, name in OBJECTS:
                con.execute(f"DROP {kind} IF EXISTS {name}")
            con.execute(
                "DELETE FROM _schema_migrations WHERE component = ? AND version = ?",
                [COMPONENT, VERSION],
            )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument(
        "--apply", action="store_true", help="Drop the tables and the migration record"
    )
    args = parser.parse_args(argv)
    print(json.dumps(revert(Path(args.root), args.apply), indent=1))


if __name__ == "__main__":
    main()

"""Report Energy heads contradicted by retained revisions in a read-only DuckDB snapshot."""

import argparse
from contextlib import closing
import json
from pathlib import Path

import duckdb


def check(path, source="EIA", limit=25):
    with closing(duckdb.connect(str(path), read_only=True)) as db:
        columns = {row[0] for row in db.execute("DESCRIBE sync_runs").fetchall()}
        acquired = (
            "TRY_CAST(s.input_acquired_at AS TIMESTAMPTZ)"
            if "input_acquired_at" in columns
            else "NULL::TIMESTAMPTZ"
        )
        validated = (
            "TRY_CAST(s.input_validated_at AS TIMESTAMPTZ)"
            if "input_validated_at" in columns
            else "NULL::TIMESTAMPTZ"
        )
        rows = db.execute(
            f"""WITH unique_receipts AS (
                SELECT input_sha256
                FROM sync_runs WHERE input_sha256 IS NOT NULL
                GROUP BY input_sha256 HAVING count(*) = 1
            ), receipts AS (
                SELECT s.id, s.input_sha256, s.dataset,
                       COALESCE({acquired}, TRY_CAST(a.captured_at AS TIMESTAMPTZ)) AS acquired_at,
                       TRY_CAST(s.started_at AS TIMESTAMPTZ) AS started_at,
                       TRY_CAST(s.finished_at AS TIMESTAMPTZ) AS finished_at,
                       {validated} AS validated_at
                FROM sync_runs s
                JOIN raw_inputs raw ON raw.sha256=s.input_sha256
                -- Attribute legacy raw captures only to a single retained run for the digest.
                LEFT JOIN unique_receipts u ON u.input_sha256=raw.sha256
                LEFT JOIN raw_inputs a ON a.sha256=u.input_sha256 AND s.source <> 'UN Comtrade'
                WHERE s.source=? AND s.status='ok' AND s.id > 0
            ), revisions AS (
                SELECT d.dataset, r.id, r.series_id, r.period, r.content_hash, r.is_deleted,
                       r.run_id, s.acquired_at
                FROM dataset_series d JOIN observation_revisions r USING (series_id)
                JOIN receipts s ON s.id=r.run_id AND s.input_sha256=r.raw_sha256 AND s.dataset=d.dataset
                WHERE d.source=? AND s.acquired_at >= s.started_at AND s.finished_at >= s.started_at
                  AND s.acquired_at <= COALESCE(s.validated_at, s.finished_at + INTERVAL '1 second')
            ), conflicts AS (
                SELECT newer.dataset, h.series_id, h.period, h.revision_id AS head_revision_id,
                       head.run_id AS head_run_id, head.acquired_at AS head_acquired_at,
                       newer.id AS newer_revision_id, newer.run_id AS newer_run_id,
                       newer.acquired_at AS newer_acquired_at
                FROM observation_heads h
                JOIN revisions head ON head.id=h.revision_id
                JOIN revisions newer ON newer.series_id=h.series_id AND newer.period=h.period
                    AND newer.acquired_at > head.acquired_at
                QUALIFY row_number() OVER (
                    PARTITION BY h.series_id, h.period ORDER BY newer.acquired_at DESC, newer.id DESC
                ) = 1
                AND (newer.is_deleted <> head.is_deleted
                     OR (newer.is_deleted = 0 AND newer.content_hash <> head.content_hash))
            )
            SELECT *, count(*) OVER () AS count FROM conflicts
            ORDER BY dataset, series_id, period LIMIT ?""",
            [source, source, limit],
        )
        names = [col[0] for col in rows.description]
        samples = [dict(zip(names, row)) for row in rows.fetchall()]
    count = samples[0]["count"] if samples else 0
    for sample in samples:
        del sample["count"]
    return dict(source=source, count=count, samples=samples)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "database", type=Path, help="consistent snapshot of fundamentals.duckdb"
    )
    parser.add_argument("--source", default="EIA")
    parser.add_argument("--limit", type=int, default=25)
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    if not args.database.is_file():
        parser.error("database file does not exist")
    report = check(args.database, args.source, args.limit)
    print(json.dumps(report, indent=2, default=str))
    return int(bool(report["count"]))


if __name__ == "__main__":
    raise SystemExit(main())

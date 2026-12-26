"""Backfill and update public copper, gold and silver physical-market observations."""

import argparse
from datetime import date, datetime, timezone
import sys


import pyarrow as pa

import backend.storage as storage
from backend.collectors.comtrade.client import (
    BASE as COMTRADE_URL,
    Client,
    BudgetReached,
)
from backend.collectors.monitoring.official_store import read_json
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.http import get, request
from backend.common.redaction import redact_sensitive_text
from backend.markets.metals import data
from backend.markets.metals.read import publish

SCIENCEBASE = "https://www.sciencebase.gov/catalog/"
YEARBOOK = "6ad0d6581ba49b1dd2a0b8a0"
SUMMARY_2026 = "696a75d5d4be0228872d3bf8"
WORKBOOKS = (
    "https://d9-wret.s3.us-west-2.amazonaws.com/assets/palladium/production/"
    "s3fs-public/media/files/"
)
TREASURY = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/gold_reserve"
JOBS = ("usgs_metals", "treasury_gold", "comtrade_metals")

COLUMNS = ("metal", "metric", "period", "value", "note", "edition")
INSERT = """
INSERT INTO metals.observations BY NAME
WITH latest AS (
    SELECT * FROM metals.observations WHERE source = ?
    QUALIFY row_number() OVER (PARTITION BY metal, metric, period, edition ORDER BY retrieved_at DESC) = 1
), changes AS (
    SELECT batch.*
    FROM metals_batch batch LEFT JOIN latest USING (metal, metric, period, edition)
    WHERE batch.value IS DISTINCT FROM latest.value OR batch.note IS DISTINCT FROM latest.note
       OR batch.published IS DISTINCT FROM latest.published
)
SELECT ? AS source, ? AS retrieved_at, ? AS url, * FROM changes
RETURNING period
"""


def save(db, source, url, published, rows):
    stamp = datetime.now(timezone.utc)
    points = {}
    for row in rows:
        point = dict(
            zip(COLUMNS, (*row, 0) if len(row) == 5 else row), published=published
        )
        key = tuple(point[name] for name in ("metal", "metric", "period", "edition"))
        if key in points and point != points[key]:
            raise ValueError(f"Conflicting {source} observations for {key}")
        points[key] = point
    if not points:
        raise ValueError(f"No recognized observations from {source}")
    with db.write(priority="bulk") as con:
        con.register("metals_batch", pa.Table.from_pylist(list(points.values())))
        try:
            return len(con.execute(INSERT, [source, source, stamp, url]).fetchall())
        finally:
            con.unregister("metals_batch")


def item(identifier):
    return get(
        SCIENCEBASE + "item/" + identifier, params={"format": "json"}, timeout=35
    ).json()


def publication(meta):
    return next(
        date.fromisoformat(d["dateString"][:10])
        for d in meta["dates"]
        if d["type"] == "Publication"
    )


def summary_items():
    yield 2026, SUMMARY_2026
    for year in range(2027, date.today().year + 1):
        title = f"Mineral Commodity Summaries {year} Data Release"
        result = get(
            SCIENCEBASE + "items",
            params={"format": "json", "q": title, "max": 100},
            timeout=35,
        ).json()
        for candidate in result["items"]:
            if candidate["title"] == title:
                yield year, candidate["id"]
                break


def usgs(db, status, full):
    inserted = 0
    files = status.setdefault("files", {})
    for metal, (end, published, _) in data.HISTORY.items():
        name = f"ds140-{metal}-{end}.xlsx"
        if name not in files or full:
            response = get(WORKBOOKS + name, timeout=45)
            inserted += save(
                db,
                "usgs_ds140",
                response.url,
                date.fromisoformat(published),
                data.history(response.content, metal),
            )
            files[name] = response.url
    meta = item(YEARBOOK)
    archive = next(
        f
        for f in meta["files"]
        if f["name"] == "USGS_MYB_V1_Production_Data_Release.csv"
    )
    if files.get(archive["name"]) != archive["url"] or full:
        # Stream this one large historical file once per revision. Only the selected rows are retained.
        with request("GET", archive["url"], stream=True, timeout=(15, 90)) as response:
            lines = (
                line.decode("utf-8-sig") + "\n"
                for line in response.iter_lines(chunk_size=65536)
            )
            rows = data.yearbook(lines)
        inserted += save(db, "usgs_myb", archive["url"], publication(meta), rows)
        files[archive["name"]] = archive["url"]
    for year, identifier in summary_items():
        meta = item(identifier)
        name = f"MCS{year}_Commodities_Data.csv"
        summary = next((f for f in meta["files"] if f["name"] == name), None)
        if summary is None:
            children = get(
                SCIENCEBASE + "items",
                params={"format": "json", "filter": f"parentId={identifier}"},
                timeout=35,
            ).json()["items"]
            for child in children:
                if child["title"].endswith(
                    "Commodity Salient U.S. and World Statistics"
                ):
                    summary = next(
                        (f for f in item(child["id"])["files"] if f["name"] == name),
                        None,
                    )
        if summary is None:
            raise ValueError(f"ScienceBase item {identifier} is missing {name}")
        if files.get(name) != summary["url"] or full:
            response = get(summary["url"], timeout=90)
            rows = list(data.summaries(response.content))
            if {r[0] for r in rows if r[1] == "mine"} != set(data.METALS):
                raise ValueError(
                    f"{name} lacks one or more global mine production series"
                )
            inserted += save(db, "usgs_mcs", response.url, publication(meta), rows)
            files[name] = summary["url"]
    return inserted


def treasury(db, status, full):
    params = {
        "sort": "record_date,src_line_nbr",
        "page[size]": 1000,
        "fields": "record_date,fine_troy_ounce_qty,src_line_nbr",
    }
    year = date.today().year
    if status.get("full_refresh_year") == year and not full:
        params["filter"] = f"record_date:gte:{year - 1}-01-01"
    rows = []
    page = 1
    while True:
        document = get(
            TREASURY, params=dict(params, **{"page[number]": page}), timeout=45
        ).json()
        rows.extend(document["data"])
        if page >= document["meta"]["total-pages"]:
            break
        page += 1
    inserted = save(db, "treasury_gold", TREASURY, None, data.reserves(rows))
    status["full_refresh_year"] = year
    return inserted


def comtrade(root, db, status, full, budget):
    client = Client(root, "", budget=budget + 1)
    filters = {
        "reporterCode": 156,
        "partnerCode": 0,
        "partner2Code": 0,
        "customsCode": "C00",
        "motCode": 0,
        "cmdCode": ",".join(data.TRADE),
        "flowCode": "M,X",
        "maxRecords": 500,
    }
    response = client.request("public/v1/getDA/C/A/HS", {"reporterCode": 156})
    releases = {
        int(row["period"]): row
        for row in response["data"]
        if row["reporterCode"] == 156
        and row["isOriginalClassification"]
        and int(row["period"]) >= 2000
    }
    if not releases:
        raise ValueError("Comtrade returned no China annual releases")
    seen = status.setdefault("releases", {})
    inserted = 0
    for year, release in sorted(releases.items(), reverse=True):
        identity = [release["lastReleased"], release["datasetChecksum"]]
        if seen.get(str(year)) == identity and not full:
            continue
        path = "public/v1/preview/C/A/HS"
        try:
            body = client.request(path, dict(filters, period=year))
        except BudgetReached:
            if client.calls >= client.budget:
                break
            raise
        if len(body["data"]) >= filters["maxRecords"] or body["count"] != len(
            body["data"]
        ):
            raise ValueError(f"Incomplete Comtrade response for {year}")
        published = date.fromisoformat(release["lastReleased"][:10])
        inserted += save(
            db,
            "comtrade_metals",
            COMTRADE_URL + path,
            published,
            data.trade(body["data"], year),
        )
        seen[str(year)] = identity
    status["import"] = {"pending": len(set(map(str, releases)) - seen.keys())}
    return inserted


def sync(root=ROOT, *, only=None, full=False, trade_budget=6):
    db = storage.for_root(root).database("fundamentals")
    failures = []
    with locked(root, "metals"):
        for job in JOBS if not only else (only,):
            path = root / "state" / f"{job}.json"
            status = read_json(path, {})
            try:
                if job == "comtrade_metals":
                    inserted = comtrade(root, db, status, full, trade_budget)
                else:
                    inserted = {"usgs_metals": usgs, "treasury_gold": treasury}[job](
                        db, status, full
                    )
                source_filter = "usgs_%" if job == "usgs_metals" else job
                with db.read() as con:
                    count, start, end = con.execute(
                        "SELECT count(DISTINCT (metal, metric, period)), min(period), max(period) "
                        "FROM metals.observations WHERE source LIKE ?",
                        [source_filter],
                    ).fetchone()
                status.update(
                    status="ok",
                    last_success_at=utc_now(),
                    detail=None,
                    records=count,
                    first=str(start),
                    last=str(end),
                )
                print(
                    f"{job}: {inserted} new or revised observations, {count} observations in coverage",
                    flush=True,
                )
            except Exception as exc:
                detail = redact_sensitive_text(exc)
                status.update(status="error", detail=detail)
                failures.append(job)
                print(f"{job}: {detail}", file=sys.stderr, flush=True)
            status["checked_at"] = utc_now()
            atomic_write_json(status, path)
        try:
            publish(root, db)
        except Exception as exc:
            print(
                f"metals chart publication: {redact_sensitive_text(exc)}",
                file=sys.stderr,
                flush=True,
            )
            failures.append("metals_charts")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=JOBS)
    parser.add_argument(
        "--full", action="store_true", help="Recheck already collected releases"
    )
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="Refresh chart data from stored observations",
    )
    parser.add_argument(
        "--trade-budget",
        type=int,
        default=6,
        help="Maximum Comtrade period requests per run",
    )
    args = parser.parse_args()
    if args.trade_budget < 1:
        parser.error("--trade-budget must be positive")
    if args.publish_only:
        with locked(ROOT, "metals"):
            publish(ROOT, storage.for_root(ROOT).database("fundamentals"))
        return 0
    return bool(sync(only=args.source, full=args.full, trade_budget=args.trade_budget))


if __name__ == "__main__":
    sys.exit(main())

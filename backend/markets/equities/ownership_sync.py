"""Incremental SEC bulk archives, structured beneficial filings and FINRA settlements."""

import argparse
from datetime import UTC, date, datetime
import csv
from io import BytesIO, StringIO
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


import requests

from backend.markets.equities.catalog import research_config
from backend.markets.equities.research_sync import fetch
from backend.markets.equities.store import EquityStore
from backend.common import app_settings
from backend.common.file_lock import state_lock as flock
from backend.storage import for_root
from backend.common.paths import ROOT

from backend.common.data_providers import collection_url, enabled, require

SEC_SITE = "https://www.sec.gov"
SEC_DATASETS = SEC_SITE + "/data-research/sec-markets-data/"
FINRA = "https://api.finra.org"
FINRA_TOKEN = "https://ews.fip.finra.org/fip/rest/ews/oauth2/access_token"
FINRA_PATH = "/group/otcMarket/name/consolidatedShortInterest"
ARCHIVES = {
    "13f": ("form-13f-data-sets", "form13f", 6),
    "form4": ("insider-transactions-data-sets", "form345", 8),
}


def archive_urls(html, suffix):
    return list(
        dict.fromkeys(
            SEC_SITE + path
            for path in re.findall(
                rf'href="(/files/[^"]+_{suffix}\.zip)"', html, flags=re.I
            )
        )
    )


def tsv(con, directory, name):
    # All strings preserves CUSIPs and accession identifiers with leading zeroes.
    con.execute(
        f"""CREATE TEMP TABLE {name} AS SELECT * FROM read_csv(
        ?, delim='\t', header=true, all_varchar=true, quote='', escape='', null_padding=true
    )""",
        [str(directory / f"{name}.tsv")],
    )


def import_13f(con, directory):
    for name in ("SUBMISSION", "COVERPAGE", "INFOTABLE"):
        tsv(con, directory, name)
    # Keep every report as filed. Restatements replace the base report in the
    # read view and subsequent "new holdings" amendments add information rows.
    con.execute("""
        INSERT INTO ownership_13f_reports
        SELECT s.accession_number, s.cik::BIGINT, trim(c.filingmanager_name),
               strptime(c.reportcalendarorquarter, '%d-%b-%Y')::DATE,
               strptime(s.filing_date, '%d-%b-%Y')::DATE, coalesce(c.amendmentno::INTEGER, 0),
               lower(coalesce(trim(c.amendmenttype), 'original'))
        FROM SUBMISSION s JOIN COVERPAGE c USING (accession_number)
        WHERE s.submissiontype IN ('13F-HR', '13F-HR/A') AND c.reportcalendarorquarter IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    con.execute("""
        INSERT INTO ownership_13f_positions
        SELECT i.accession_number, upper(trim(i.cusip)), i.nameofissuer, i.titleofclass,
               coalesce(nullif(upper(trim(i.putcall)), ''), upper(trim(i.sshprnamttype)), 'OTHER'),
               try_cast(i.sshprnamt AS DOUBLE),
               try_cast(i.value AS DOUBLE) * CASE WHEN r.filed < '2023-01-03' THEN 1000 ELSE 1 END
        FROM INFOTABLE i JOIN ownership_13f_reports r ON i.accession_number = r.accession
        LEFT JOIN (SELECT DISTINCT accession FROM ownership_13f_positions) prior ON prior.accession = r.accession
        WHERE i.cusip IS NOT NULL AND i.nameofissuer IS NOT NULL AND prior.accession IS NULL
    """)


def import_form4(con, directory):
    for name in (
        "SUBMISSION",
        "REPORTINGOWNER",
        "NONDERIV_TRANS",
        "DERIV_TRANS",
        "FOOTNOTES",
    ):
        tsv(con, directory, name)
    con.execute("""
        CREATE TEMP TABLE form4_owners AS
        SELECT accession_number, to_json(list(DISTINCT struct_pack(
            cik := try_cast(rptownercik AS BIGINT), name := rptownername,
            relationship := rptowner_relationship, title := rptowner_title, other := rptowner_txt
        ))) AS owners
        FROM REPORTINGOWNER GROUP BY accession_number
    """)
    con.execute("""
        CREATE TEMP TABLE form4_venues AS
        SELECT t.accession_number, t.nonderiv_trans_sk,
               CASE WHEN bool_or(regexp_matches(lower(f.footnote_txt), '(^|[^a-z])open[ -]market([^a-z]|$)'))
                       AND NOT bool_or(regexp_matches(lower(f.footnote_txt), 'privat|off[ -]market|not[^.]{0,40}open[ -]market'))
                    THEN 'open-market mentioned'
                    WHEN bool_or(regexp_matches(lower(f.footnote_txt), 'privately negotiated|private (sale|purchase|transaction|placement)'))
                       AND NOT bool_or(regexp_matches(lower(f.footnote_txt), 'open[ -]market'))
                    THEN 'private transaction mentioned' END AS venue_evidence
        FROM NONDERIV_TRANS t
        CROSS JOIN unnest(string_split(concat_ws(',', t.trans_shares_fn, t.trans_pricepershare_fn), ',')) AS ref(id)
        JOIN FOOTNOTES f ON f.accession_number = t.accession_number AND f.footnote_id = trim(ref.id)
        WHERE t.trans_code IN ('P', 'S')
        GROUP BY t.accession_number, t.nonderiv_trans_sk
    """)
    for table, derivative in [("NONDERIV_TRANS", False), ("DERIV_TRANS", True)]:
        total = "try_cast(t.trans_total_value AS DOUBLE)" if derivative else "NULL"
        venue = "NULL" if derivative else "v.venue_evidence"
        join = (
            ""
            if derivative
            else "LEFT JOIN form4_venues v USING (accession_number, nonderiv_trans_sk)"
        )
        con.execute(f"""
            INSERT INTO ownership_form4
            SELECT t.accession_number, '{table}:' || t.{table}_sk,
                   try_cast(s.issuercik AS BIGINT), s.issuername, s.issuertradingsymbol,
                   strptime(s.filing_date, '%d-%b-%Y')::DATE, s.document_type,
                   try_strptime(s.date_of_orig_sub, '%d-%b-%Y')::DATE,
                   try_strptime(t.trans_date, '%d-%b-%Y')::DATE, t.security_title, {derivative},
                   t.trans_code, t.trans_acquired_disp_cd, try_cast(t.trans_shares AS DOUBLE),
                   try_cast(t.trans_pricepershare AS DOUBLE), {total},
                   coalesce(t.equity_swap_involved IN ('1', 'true', 'Y'), false),
                   {venue}, coalesce(o.owners, '[]'::JSON)
            FROM {table} t JOIN SUBMISSION s USING (accession_number)
            LEFT JOIN form4_owners o USING (accession_number)
            {join}
            WHERE s.document_type IN ('4', '4/A') AND try_cast(s.issuercik AS BIGINT) > 0
            ON CONFLICT DO NOTHING
        """)


def complete(con, dataset, source):
    con.execute(
        "INSERT INTO ownership_imports (dataset, source) VALUES (?, ?) ON CONFLICT DO NOTHING",
        [dataset, source],
    )


def imported(db):
    if not db.path.exists():
        return set()
    with db.read() as con:
        exists = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'ownership_imports'"
        ).fetchone()[0]
        if exists:
            return set(
                con.execute("SELECT dataset, source FROM ownership_imports").fetchall()
            )
    return set()


def collect_archives(db, dataset, done, limit):
    page, suffix, history = ARCHIVES[dataset]
    urls = archive_urls(fetch(SEC_DATASETS + page).text, suffix)
    if not urls:
        raise ValueError(f"SEC returned no {dataset} archive links")
    pending = [url for url in urls[:history] if (dataset, url) not in done]
    for url in pending[:limit]:
        tables = (
            ("SUBMISSION", "COVERPAGE", "INFOTABLE")
            if dataset == "13f"
            else (
                "SUBMISSION",
                "REPORTINGOWNER",
                "NONDERIV_TRANS",
                "DERIV_TRANS",
                "FOOTNOTES",
            )
        )
        with TemporaryDirectory(prefix="ownership-") as scratch:
            directory = Path(scratch)
            with ZipFile(BytesIO(fetch(url).content)) as archive:
                members = {Path(name).name.upper(): name for name in archive.namelist()}
                for table in tables:
                    with (
                        archive.open(members[f"{table}.TSV"]) as source,
                        (directory / f"{table}.tsv").open("wb") as target,
                    ):
                        shutil.copyfileobj(source, target)
            with db.write(priority="bulk", heavy=True) as con:
                if dataset == "13f":
                    import_13f(con, directory)
                else:
                    import_form4(con, directory)
                complete(con, dataset, url)
        print(f"{dataset} imported {url}", flush=True)


def finra_session():
    """A session that sends the operator's FINRA API credential when one is configured."""
    values = app_settings.environment(ROOT)
    pair = (values.get("FINRA_API_CLIENT_ID"), values.get("FINRA_API_CLIENT_SECRET"))
    session = requests.Session()
    if not any(pair):
        print(
            "FINRA: no API credential is configured. FINRA's terms call for one. "
            "See docs/data-sources.md.",
            flush=True,
        )
        return session
    if not all(pair):
        raise ValueError(
            "Set both FINRA_API_CLIENT_ID and FINRA_API_CLIENT_SECRET, or neither"
        )
    response = session.post(
        collection_url(FINRA_TOKEN),
        params={"grant_type": "client_credentials"},
        auth=pair,
        timeout=30,
    )
    response.raise_for_status()
    session.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    return session


def collect_short(db, done, limit):
    with finra_session() as session:
        collect_settlements(db, done, limit, session)


def collect_settlements(db, done, limit, session):
    response = session.get(
        collection_url(FINRA + "/partitions" + FINRA_PATH), timeout=30
    )
    response.raise_for_status()
    partitions = sorted(
        {item["partitions"][0] for item in response.json()["availablePartitions"]},
        reverse=True,
    )
    pending = [day for day in partitions[:24] if ("short", day) not in done]
    for day in pending[:limit]:
        rows = {}
        for offset in range(0, 100000, 5000):
            require("finra")
            response = session.post(
                FINRA + "/data" + FINRA_PATH,
                timeout=30,
                json={
                    "limit": 5000,
                    "offset": offset,
                    "compareFilters": [
                        {
                            "compareType": "EQUAL",
                            "fieldName": "settlementDate",
                            "fieldValue": day,
                        }
                    ],
                    "sortFields": [
                        "symbolCode",
                        "marketClassCode",
                        "issuerServicesGroupExchangeCode",
                    ],
                },
            )
            response.raise_for_status()
            batch = list(csv.DictReader(StringIO(response.text)))
            if any(row["settlementDate"] != day for row in batch):
                raise ValueError("FINRA returned a different settlement date")
            for row in batch:
                key = (day, row["symbolCode"], row["marketClassCode"])
                shares = row["currentShortPositionQuantity"]
                if not shares or not key[1]:
                    continue
                value = (
                    *key,
                    row["issueName"],
                    int(shares),
                    row["previousShortPositionQuantity"] or None,
                    row["daysToCoverQuantity"] or None,
                )
                if key in rows and value != rows[key]:
                    raise ValueError(f"Conflicting FINRA observations for {key}")
                rows[key] = value
            if len(batch) < 5000:
                break
        else:
            raise ValueError("FINRA settlement exceeded the pagination limit")
        if not rows:
            raise ValueError(f"FINRA returned zero rows for {day}")
        import pyarrow as pa

        columns = (
            "settlement",
            "symbol",
            "market",
            "issuer",
            "short_shares",
            "prior_shares",
            "days_to_cover",
        )
        table = pa.Table.from_pylist(
            [dict(zip(columns, row, strict=True)) for row in rows.values()]
        )
        with db.write(priority="bulk") as con:
            con.register("short_batch", table)
            try:
                con.execute(
                    "INSERT INTO ownership_short_interest SELECT * FROM short_batch ON CONFLICT DO NOTHING"
                )
            finally:
                con.unregister("short_batch")
            complete(con, "short", day)
        print(f"FINRA {day}: {len(rows):,} symbols and markets", flush=True)


def parse_beneficial(text, accession, form, filed, path):
    xml = re.search(r"<XML>\s*(.*?)\s*</XML>", text, re.S)
    if not xml:
        return []
    document = ElementTree.fromstring(xml[1])
    for node in document.iter():
        node.tag = node.tag.rsplit("}", 1)[-1].lower()

    def field(node, *tags):
        return next(
            (
                value.strip()
                for tag in tags
                if (value := node.findtext(tag)) and value.strip()
            ),
            None,
        )

    cover = document.find("./formdata/coverpageheader")
    if cover is None:
        return []
    issuer_cik = field(cover, "issuerinfo/issuercik")
    event = filed_event_date(
        field(cover, "dateofevent", "eventdaterequiresfilingthisstatement")
    )
    if not issuer_cik:
        return []
    rows = []
    owners = document.findall("./formdata/reportingpersons/reportingpersoninfo")
    owners += document.findall("./formdata/coverpageheaderreportingpersondetails")
    for line, owner in enumerate(owners):
        name = field(owner, "reportingpersonname")
        if not name:
            continue
        rows.append(
            (
                accession,
                line,
                int(issuer_cik),
                field(cover, "issuerinfo/issuername") or "",
                field(owner, "reportingpersoncik"),
                name,
                field(cover, "securitiesclasstitle"),
                field(cover, "issuerinfo/issuercusips/issuercusipnumber"),
                number(
                    field(
                        owner,
                        "aggregateamountowned",
                        "reportingpersonbeneficiallyownedaggregatenumberofshares",
                    )
                ),
                number(field(owner, "percentofclass", "classpercent")),
                event,
                filed,
                form,
                path,
            )
        )
    return rows


def filed_event_date(value):
    if value:
        for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, pattern).date()
            except ValueError:
                continue
    return None


def number(value):
    try:
        return float(value.replace(",", "").rstrip("%")) if value else None
    except ValueError:
        return None


def collect_beneficial(db, root, done, limit):
    today = datetime.now(UTC).date()
    quarter = today.year * 4 + (today.month - 1) // 3
    ciks = {
        int(row["cik"])
        for row in research_config(root / "config").values()
        if row.get("cik")
    }
    pending = {}
    for year, qtr in (divmod(i, 4) for i in range(quarter, quarter - 4, -1)):
        source = f"{year}/QTR{qtr + 1}"
        if ("beneficial-index", source) in done:
            continue
        index = fetch(f"{SEC_SITE}/Archives/edgar/full-index/{source}/master.idx").text
        candidates = {}
        for row in index.splitlines():
            if row.count("|") != 4 or not row[0].isdigit():
                continue
            cik, _, form, filed, path = row.split("|")
            if (
                form
                not in (
                    "SCHEDULE 13D",
                    "SCHEDULE 13D/A",
                    "SCHEDULE 13G",
                    "SCHEDULE 13G/A",
                )
                or int(cik) not in ciks
            ):
                continue
            accession = Path(path).stem
            if ("beneficial", accession) not in done and re.fullmatch(
                r"edgar/data/\d+/[\d-]+\.txt", path
            ):
                candidates[accession] = (form, date.fromisoformat(filed), path)
        pending.update(candidates)
        if not candidates and source != f"{today.year}/QTR{(today.month - 1) // 3 + 1}":
            with db.write(priority="bulk") as con:
                complete(con, "beneficial-index", source)
    checked = 0
    failed = []
    for accession, (form, filed, path) in sorted(
        pending.items(), key=lambda item: item[1][1], reverse=True
    )[:limit]:
        try:
            rows = parse_beneficial(
                fetch(f"{SEC_SITE}/Archives/{path}").text, accession, form, filed, path
            )
        except (ElementTree.ParseError, ValueError) as error:
            failed.append(f"{accession}: {error}")
            continue
        checked += 1
        with db.write(priority="bulk") as con:
            if rows:
                con.executemany(
                    "INSERT INTO ownership_beneficial VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    rows,
                )
            complete(con, "beneficial", accession)
    print(f"Schedules 13D/G: {checked:,} filings checked", flush=True)
    if failed:
        raise ValueError(f"{len(failed)} filings could not be parsed: {failed[0]}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["13f", "form4", "short", "beneficial"])
    parser.add_argument(
        "--limit",
        type=int,
        help="Maximum new archives, settlements or filings per source",
    )
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    db = EquityStore(for_root(ROOT)).db
    with flock("equity_ownership", blocking=False) as acquired:
        if not acquired:
            return 0
        done = imported(db)
        collectors = {
            "13f": (collect_archives, (db, "13f", done), 2),
            "form4": (collect_archives, (db, "form4", done), 4),
            "short": (collect_short, (db, done), 4),
            "beneficial": (collect_beneficial, (db, ROOT, done), 100),
        }
        problems = 0
        for key in [args.dataset] if args.dataset else collectors:
            if not enabled("finra" if key == "short" else "sec"):
                continue
            collect, parameters, limit = collectors[key]
            try:
                collect(*parameters, args.limit or limit)
            except (
                requests.RequestException,
                KeyError,
                ValueError,
                BadZipFile,
                ElementTree.ParseError,
            ) as error:
                print(f"{key}: {error}", file=sys.stderr, flush=True)
                problems += 1
        return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())

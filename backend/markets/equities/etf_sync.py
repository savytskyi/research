"""Collect ETF disclosures published by EDGAR for the configured benchmark funds."""

import argparse
from calendar import monthrange
import csv
from datetime import UTC, date, datetime
import math
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


import requests
from bs4 import BeautifulSoup

from backend.markets.equities.etfs import config
from backend.markets.equities.research_sync import fetch, sec_user_agent
from backend.common.common import atomic_write_json
from backend.common.file_lock import state_lock as flock
from backend.storage import for_root
from backend.common.paths import ROOT

from backend.common.data_providers import require

SEC = "https://www.sec.gov"
INDEX = SEC + "/data-research/sec-markets-data/form-n-port-data-sets"
NPORT = "SEC N-PORT"
FACTS = "SEC financial statements"
PORTFOLIO = "SEC Schedule of Investments"


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def day(value):
    return datetime.strptime(value, "%d-%b-%Y").date() if value else None


def month_end(period, months_back):
    year, month = divmod(period.year * 12 + period.month - 1 - months_back, 12)
    return date(year, month + 1, monthrange(year, month + 1)[1])


def table(archive, name, wanted=None):
    """Filter large position files on their first TSV column before decoding."""
    with archive.open(name + ".tsv") as stream:
        header = stream.readline().decode("utf-8-sig").rstrip("\r\n").split("\t")
        keys = {key.encode() for key in wanted} if wanted is not None else None
        lines = (
            line.decode("utf-8")
            for line in stream
            if keys is None or line.partition(b"\t")[0] in keys
        )
        yield from csv.DictReader(
            lines, fieldnames=header, delimiter="\t", quoting=csv.QUOTE_NONE
        )


def batch(con, table_name, records):
    if records:
        # DuckDB ingests a columnar batch in one statement. Filed amendments win over older vintages.
        import pyarrow as pa

        con.register("etf_batch", pa.Table.from_pylist(records))
        try:
            if table_name == "etf_observations":
                con.execute("""
                    DELETE FROM etf_observations existing USING etf_batch incoming
                    WHERE existing.symbol = incoming.symbol AND existing.date = incoming.date
                      AND existing.source = incoming.source AND existing.cadence = incoming.cadence
                      AND (existing.filed, existing.accession) < (incoming.filed, incoming.accession)
                """)
            con.execute(
                f"INSERT INTO {table_name} BY NAME SELECT * FROM etf_batch ON CONFLICT DO NOTHING"
            )
        finally:
            con.unregister("etf_batch")


def snapshot(con, symbol, period, source, filed, accession, positions):
    previous = con.execute(
        "SELECT filed, accession FROM etf_holdings_snapshots WHERE symbol=? AND date=? AND source=?",
        [symbol, period, source],
    ).fetchone()
    if previous and previous >= (filed, accession):
        return
    con.execute(
        "DELETE FROM etf_holdings WHERE symbol=? AND date=? AND source=?",
        [symbol, period, source],
    )
    con.execute(
        "INSERT OR REPLACE INTO etf_holdings_snapshots VALUES (?, ?, ?, ?, ?)",
        [symbol, period, source, filed, accession],
    )
    batch(con, "etf_holdings", positions)


def flow_rows(symbol, period, filed, accession, row):
    for month in range(1, 4):
        sales = number(row[f"SALES_FLOW_MON{month}"])
        redemptions = number(row[f"REDEMPTION_FLOW_MON{month}"])
        if sales is not None and redemptions is not None:
            yield dict(
                symbol=symbol,
                date=month_end(period, 3 - month),
                source=NPORT,
                cadence="monthly",
                filed=filed,
                accession=accession,
                net_flow=sales - redemptions,
            )


def read_nport(archive, funds):
    series = {
        fund["series"]: symbol for symbol, fund in funds.items() if fund.get("series")
    }
    trusts = {
        str(fund["cik"]): symbol
        for symbol, fund in funds.items()
        if fund.get("unit_trust")
    }
    trust_reports = {
        row["ACCESSION_NUMBER"]: trusts[row["CIK"].lstrip("0")]
        for row in table(archive, "REGISTRANT")
        if row["CIK"].lstrip("0") in trusts
    }
    submissions = {
        row["ACCESSION_NUMBER"]: row
        for row in table(archive, "SUBMISSION")
        if row["SUB_TYPE"] in ("NPORT-P", "NPORT-P/A") and row["REPORT_DATE"]
    }
    reports = {}
    observations = {}
    for row in table(archive, "FUND_REPORTED_INFO"):
        accession = row["ACCESSION_NUMBER"]
        symbol = series.get(row["SERIES_ID"]) or trust_reports.get(accession)
        if not symbol or accession not in submissions:
            continue
        submission = submissions[accession]
        period, filed = day(submission["REPORT_DATE"]), day(submission["FILING_DATE"])
        reports[accession] = (symbol, period, filed)
        metrics = [
            dict(
                symbol=symbol,
                date=period,
                source=NPORT,
                cadence="snapshot",
                filed=filed,
                accession=accession,
                aum=number(row["NET_ASSETS"]),
            ),
            *flow_rows(symbol, period, filed, accession, row),
        ]
        for metric in metrics:
            key = symbol, metric["date"], metric["cadence"]
            old = observations.get(key)
            if old is None or (filed, accession) > (old["filed"], old["accession"]):
                observations[key] = metric
    holdings = {}
    for row in table(archive, "FUND_REPORTED_HOLDING", reports):
        accession, key = row["ACCESSION_NUMBER"], row["HOLDING_ID"]
        symbol, period, _ = reports[accession]
        holdings[key] = (
            accession,
            dict(
                symbol=symbol,
                date=period,
                source=NPORT,
                row_id=key,
                name=row["ISSUER_TITLE"]
                or row["ISSUER_NAME"]
                or "Unidentified security",
                ticker=None,
                isin=None,
                cusip=row["ISSUER_CUSIP"]
                if row["ISSUER_CUSIP"] not in ("", "000000000", "N/A")
                else None,
                country=row["INVESTMENT_COUNTRY"] or None,
                weight=number(row["PERCENTAGE"]),
                quantity=number(row["BALANCE"]),
                unit=row["OTHER_UNIT_DESC"] or row["UNIT"],
                asset=row["OTHER_ASSET"] or row["ASSET_CAT"],
                maturity=None,
            ),
        )
    for row in table(archive, "IDENTIFIERS", holdings):
        _, holding = holdings[row["HOLDING_ID"]]
        for field in ("ticker", "isin"):
            if not holding[field] and row["IDENTIFIER_" + field.upper()] not in (
                "",
                "N/A",
            ):
                holding[field] = row["IDENTIFIER_" + field.upper()]
    for row in table(archive, "DEBT_SECURITY", holdings):
        _, holding = holdings[row["HOLDING_ID"]]
        holding["maturity"] = day(row["MATURITY_DATE"])
    positions = {}
    for accession, holding in holdings.values():
        positions.setdefault(accession, []).append(holding)
    return list(observations.values()), reports, positions


def load_archive(db, path, funds):
    if not re.fullmatch(r"\d{4}q[1-4]_nport\.zip", path.name):
        raise ValueError("Expected an SEC quarterly N-PORT archive name")
    with ZipFile(path) as archive:
        metrics, reports, holdings = read_nport(archive, funds)
    if not reports or not holdings:
        raise ValueError(f"No benchmark holdings in {path.name}")
    # Keep network and archive processing outside the shared database write lease.
    with db.write() as con:
        # PyArrow uses the first row to infer columns.
        metrics = [dict(aum=None, net_flow=None) | row for row in metrics]
        batch(con, "etf_observations", metrics)
        for accession, (symbol, period, filed) in reports.items():
            if accession in holdings:
                snapshot(
                    con, symbol, period, NPORT, filed, accession, holdings[accession]
                )
        con.execute(
            "INSERT INTO etf_imports (archive) VALUES (?) ON CONFLICT DO NOTHING",
            [path.name],
        )
    return len(reports)


def financial_rows(symbol, fund, facts):
    gaap = facts.get("us-gaap", {})
    metrics = {}
    specs = (
        ("assets", gaap, "Assets", "USD"),
        ("liabilities", gaap, "Liabilities", "USD"),
        ("aum", gaap, "StockholdersEquity", "USD"),
        ("nav", gaap, "NetAssetValuePerShare", "USD/shares"),
        ("shares", gaap, "CommonStockSharesOutstanding", "shares"),
        ("shares", gaap, "SharesOutstanding", "shares"),
        ("shares", gaap, "TemporaryEquitySharesOutstanding", "shares"),
        (
            "shares",
            facts.get("dei", {}),
            "EntityCommonStockSharesOutstanding",
            "shares",
        ),
    )
    if fund.get("physical") in ("Gold", "Silver"):
        unit = "XAU" if fund["physical"] == "Gold" else "oz"
        specs += (("quantity", gaap, "InvestmentOwnedBalanceOtherMeasure", unit),)
    for field, groups, tag, unit in specs:
        for record in groups.get(tag, {}).get("units", {}).get(unit, []):
            if record.get("start") or record.get("form") not in (
                "10-K",
                "10-Q",
                "10-K/A",
                "10-Q/A",
            ):
                continue
            period = date.fromisoformat(record["end"])
            filed = date.fromisoformat(record["filed"])
            if period > filed or (
                fund.get("inception") and record["end"] < fund["inception"]
            ):
                continue
            fields = metrics.setdefault(period, {})
            old = fields.get(field)
            # Prefer the most recent filed value for a given observation date.
            if old is None or (filed, record["accn"]) > old[:2]:
                fields[field] = (filed, record["accn"], number(record["val"]))
    for period, fields in metrics.items():
        filed, accession, _ = max(fields.values(), key=lambda value: value[:2])
        values = {key: value[2] for key, value in fields.items()}
        aum = values.get("aum")
        if (
            aum is None
            and values.get("assets") is not None
            and values.get("liabilities") is not None
        ):
            aum = values["assets"] - values["liabilities"]
        nav, shares = values.get("nav"), values.get("shares")
        if aum is None and nav and shares:
            aum = nav * shares
        if nav is None and shares and aum:
            nav = aum / shares
        quantity = values.get("quantity")
        if any(value is not None for value in (aum, nav, shares, quantity)):
            yield dict(
                symbol=symbol,
                date=period,
                source=FACTS,
                cadence="snapshot",
                filed=filed,
                accession=accession,
                nav=nav,
                aum=aum,
                shares=shares,
                quantity=quantity,
                quantity_unit="troy oz" if quantity is not None else None,
            )


def collect_financials(db, funds):
    errors = {}
    for symbol, fund in funds.items():
        if not fund.get("cik") or fund.get("unit_trust"):
            continue
        try:
            url = (
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{fund['cik']:010}.json"
            )
            observations = list(
                financial_rows(symbol, fund, fetch(url).json()["facts"])
            )
            with db.write() as con:
                batch(con, "etf_observations", observations)
            if fund["kind"] in ("Commodity futures", "Physical commodity", "Crypto"):
                collect_portfolios(db, symbol, fund)
        except (requests.RequestException, ValueError, KeyError) as error:
            errors[symbol] = str(error)
    return errors


def inline_number(tag):
    value = number(tag.get_text(strip=True).replace(",", ""))
    if value is None:
        return None
    return (
        value
        * (10 ** int(tag.get("scale", "0")))
        * (-1 if tag.get("sign") == "-" else 1)
    )


def portfolio_rows(content, symbol, fund, period):
    soup = BeautifulSoup(content, "html.parser")
    contexts = {
        tag.get("id"): tag.find("xbrli:instant").get_text(strip=True)
        for tag in soup.find_all("xbrli:context")
        if tag.find("xbrli:instant")
    }
    physical = fund.get("physical")
    tag_name = (
        "cryptoassetnumberofunits"
        if fund["kind"] == "Crypto"
        else "investmentownedbalanceothermeasure"
        if physical
        else "investmentownedbalancecontracts"
    )
    holdings = {}
    for tag in soup.find_all("ix:nonfraction"):
        if tag.get("name", "").split(":")[-1].lower() != tag_name or contexts.get(
            tag.get("contextref")
        ) != str(period):
            continue
        row = tag.find_parent("tr")
        first = row.find("td", recursive=False) if row else None
        if not first:
            continue
        name = first.get_text(" ", strip=True).rstrip(" *")
        quantity = inline_number(tag)
        if quantity is None or not name:
            continue
        if physical:
            if physical == "Silver" and name.casefold() == "ending balance":
                name = "Silver bullion"
            elif not re.fullmatch(
                rf"(?:investment in )?{re.escape(physical)}(?: bullion)?", name, re.I
            ):
                continue
        if not physical and "futures" not in name.lower():
            continue
        asset = fund["kind"] if physical else "Futures contract"
        unit = (
            physical
            if fund["kind"] == "Crypto"
            else "troy oz"
            if physical
            else "contracts"
        )
        weight_tag = next(
            (
                value
                for value in row.find_all("ix:nonfraction")
                if value.get("name", "").split(":")[-1].lower()
                in ("investmentownedpercentofnetassets", "percentageofpartnerscapital")
            ),
            None,
        )
        pct = inline_number(weight_tag) if weight_tag and physical else None
        holdings[name] = dict(
            symbol=symbol,
            date=period,
            source=PORTFOLIO,
            row_id=name,
            name=name,
            asset=asset,
            quantity=quantity,
            unit=unit,
            weight=pct * 100 if pct is not None else None,
        )
    return list(holdings.values())


def collect_portfolios(db, symbol, fund):
    cik = fund["cik"]
    recent = fetch(f"https://data.sec.gov/submissions/CIK{cik:010}.json").json()[
        "filings"
    ]["recent"]
    with db.read() as con:
        saved = {
            row[0]
            for row in con.execute(
                """
            SELECT accession FROM etf_holdings_snapshots WHERE symbol=? AND source=?
        """,
                [symbol, PORTFOLIO],
            ).fetchall()
        }
    filings = [
        index
        for index, form in enumerate(recent["form"])
        if form in ("10-K", "10-Q", "10-K/A", "10-Q/A") and recent["reportDate"][index]
    ][:5]
    for index in reversed(filings):
        accession = recent["accessionNumber"][index]
        if accession in saved:
            continue
        period, filed = (
            date.fromisoformat(recent[key][index])
            for key in ("reportDate", "filingDate")
        )
        document = recent["primaryDocument"][index]
        url = f"{SEC}/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
        positions = portfolio_rows(fetch(url).content, symbol, fund, period)
        if positions:
            with db.write() as con:
                snapshot(con, symbol, period, PORTFOLIO, filed, accession, positions)
                if fund.get("physical") and len(positions) == 1:
                    batch(
                        con,
                        "etf_observations",
                        [
                            dict(
                                symbol=symbol,
                                date=period,
                                source=PORTFOLIO,
                                cadence="snapshot",
                                filed=filed,
                                accession=accession,
                                quantity=positions[0]["quantity"],
                                quantity_unit=positions[0]["unit"],
                            )
                        ],
                    )


def collect_archives(db, funds, count):
    urls = sorted(
        set(
            re.findall(
                r'href="(/files/dera/data/form-n-port-data-sets/\d{4}q[1-4]_nport\.zip)"',
                fetch(INDEX).text,
            )
        ),
        reverse=True,
    )
    if not urls:
        raise ValueError("SEC N-PORT archive links were not found")
    with db.read() as con:
        imported = {
            row[0] for row in con.execute("SELECT archive FROM etf_imports").fetchall()
        }
    for url in reversed(urls[:count]):
        name = url.rsplit("/", 1)[-1]
        if name in imported:
            continue
        with TemporaryDirectory(prefix="etf-nport-") as tmp:
            path = Path(tmp) / name
            require("sec")
            with requests.get(
                SEC + url,
                headers={"User-Agent": sec_user_agent()},
                stream=True,
                timeout=(15, 60),
            ) as response:
                response.raise_for_status()
                with path.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        handle.write(chunk)
            print(f"{name}: {load_archive(db, path, funds)} fund reports", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive",
        type=Path,
        action="append",
        help="Import a downloaded SEC archive instead",
    )
    parser.add_argument("--quarters", type=int, default=1, choices=range(1, 9))
    parser.add_argument("--financials-only", action="store_true")
    args = parser.parse_args(argv)
    funds = config(ROOT)
    with flock("equity_etfs", blocking=False) as acquired:
        if not acquired:
            return 0
        db = for_root(ROOT).database("equities")
        if args.archive:
            for path in args.archive:
                print(
                    f"{path.name}: {load_archive(db, path, funds)} fund reports",
                    flush=True,
                )
            return 0
        errors = collect_financials(db, funds)
        if not args.financials_only:
            try:
                collect_archives(db, funds, args.quarters)
            except (requests.RequestException, ValueError) as error:
                errors["N-PORT"] = str(error)
        with db.read() as con:
            count, latest = con.execute(
                "SELECT count(DISTINCT symbol), max(date) FROM etf_observations"
            ).fetchone()
        atomic_write_json(
            dict(
                checked_at=datetime.now(UTC).isoformat(),
                data_through=str(latest) if latest else None,
                funds=count,
                status="partial" if errors else "ok",
                errors=errors,
            ),
            ROOT / "state/equity_etfs.json",
        )
        print(f"{count} funds through {latest}; errors: {errors}", flush=True)
        return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())

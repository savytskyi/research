"""Read-only company and market-wide ownership research."""

from datetime import date
import json
import re

from .catalog import research_config
from .store import EquityStore


def rows(con, sql, args=()):
    result = con.execute(sql, args)
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def key(symbol):
    return re.sub(r"[. /-]", "", symbol.upper())


def crosswalk(root, catalog):
    path = root / "config/equity_ownership.json"
    symbols = {
        key(symbol): cusip
        for symbol, cusip in (
            json.loads(path.read_text())["cusips"] if path.exists() else {}
        ).items()
    }
    companies = research_config(root / "config")
    listings = {
        item.id: item
        for item in catalog.values()
        if item.currency == "USD"
        and item.kind == "stock"
        and item.venue in FINRA_MARKETS
    }
    mapped = {
        item_id: symbols[key(item.symbol)]
        for item_id, item in listings.items()
        if key(item.symbol) in symbols
    }
    sectors = {
        cusip: companies.get(item_id, {}).get("sector")
        for item_id, cusip in mapped.items()
    }
    return companies, listings, mapped, sectors


MARKET_QUARTERS = """
    SELECT period FROM ownership_13f_effective_reports WHERE is_base
    GROUP BY period HAVING count(*) >= 1000
"""


def coverage(con):
    return rows(
        con,
        f"""
        SELECT '13f' AS dataset, min(period) AS first, max(period) AS latest, max(filed) AS filed_through,
               count(DISTINCT manager_cik) AS entities, NULL AS records
        FROM ownership_13f_reports WHERE period IN ({MARKET_QUARTERS})
        UNION ALL
        SELECT 'form4', min(filed), max(filed), max(filed), count(DISTINCT issuer_cik), count(*)
        FROM ownership_form4
        UNION ALL
        SELECT 'beneficial', min(filed), max(filed), max(filed), count(DISTINCT issuer_cik), count(*)
        FROM ownership_beneficial
        UNION ALL
        SELECT 'short', min(settlement), max(settlement), NULL, count(DISTINCT symbol), count(*)
        FROM ownership_short_interest
    """,
    )


def periods(con, manager=None):
    if manager is not None:
        return [
            row["period"]
            for row in rows(
                con,
                """
            SELECT DISTINCT period FROM ownership_13f_effective_reports
            WHERE is_base AND manager_cik = ? ORDER BY period DESC
        """,
                [manager],
            )
        ]
    return [
        row["period"]
        for row in rows(con, MARKET_QUARTERS + "ORDER BY period DESC LIMIT 20")
    ]


def compare_dates(available, selected, comparison, market_periods=None):
    if not available:
        return None, None
    period = selected or available[0]
    if period not in available:
        raise ValueError("Choose an available reporting period")
    choices = available if market_periods is None else market_periods
    if comparison is None:
        comparison = next((day for day in choices if day < period), None)
        if comparison not in available:
            comparison = None
    if comparison is not None and (comparison not in available or comparison >= period):
        raise ValueError("Choose an earlier reporting period")
    return period, comparison


CHANGE = """
    CASE WHEN NOT comparable THEN NULL
         WHEN shares IS NULL AND prior_shares IS NOT NULL THEN 'Exited'
         WHEN prior_shares IS NULL AND shares IS NOT NULL THEN 'New'
         WHEN shares > prior_shares THEN 'Increased'
         WHEN shares < prior_shares THEN 'Reduced'
         WHEN shares = prior_shares THEN 'Unchanged' END AS change
"""

STATUS_KEYS = {"New", "Exited", "Increased", "Reduced", "Unchanged"}


def holder_positions(con, cusip, period, comparison, page, change):
    return rows(
        con,
        f"""
        WITH positions AS (
            SELECT r.manager_cik, r.period, arg_max(r.manager, r.filed) AS manager,
                   max(r.filed) AS filed, arg_max(r.accession, r.filed) AS accession,
                   sum(p.shares) AS shares, sum(p.value_usd) AS value_usd
            FROM ownership_13f_effective_reports r
            JOIN ownership_13f_positions p USING (accession)
            WHERE p.cusip = ? AND p.instrument_type = 'SH' AND r.period IN (?, ?)
            GROUP BY r.manager_cik, r.period
        ), comparable AS (
            SELECT manager_cik FROM ownership_13f_effective_reports
            WHERE is_base AND period IN (?, ?) GROUP BY manager_cik HAVING count(DISTINCT period) = 2
        ), paired AS (
            SELECT manager_cik, coalesce(a.manager, b.manager) AS manager,
                   a.shares, b.shares AS prior_shares, a.value_usd, b.value_usd AS prior_value_usd,
                   a.filed, b.filed AS prior_filed, a.accession, b.accession AS prior_accession,
                   c.manager_cik IS NOT NULL AS comparable
            FROM (SELECT * FROM positions WHERE period = ?) a
            FULL JOIN (SELECT * FROM positions WHERE period = ?) b USING (manager_cik)
            LEFT JOIN comparable c USING (manager_cik)
            WHERE a.period IS NOT NULL OR c.manager_cik IS NOT NULL
        )
        SELECT *, count(*) OVER () AS total FROM (SELECT *, {CHANGE} FROM paired)
        WHERE ? IS NULL OR change = ?
        ORDER BY shares DESC NULLS LAST, prior_shares DESC NULLS LAST, manager_cik LIMIT 50 OFFSET ?
    """,
        [
            cusip,
            period,
            comparison,
            period,
            comparison,
            period,
            comparison,
            change,
            change,
            (page - 1) * 50,
        ],
    )


def portfolio(con, manager, period, comparison, page, change, sectors):
    positions = rows(
        con,
        f"""
        WITH positions AS (
            SELECT p.cusip, p.instrument_type, r.period, arg_max(p.issuer, r.filed) AS issuer,
                   arg_max(p.security_class, r.filed) AS security_class,
                   sum(p.shares) AS shares, sum(p.value_usd) AS value_usd
            FROM ownership_13f_effective_reports r JOIN ownership_13f_positions p USING (accession)
            WHERE r.manager_cik = ? AND r.period IN (?, ?)
            GROUP BY p.cusip, p.instrument_type, r.period
        ), paired AS (
            SELECT cusip, instrument_type, coalesce(a.issuer, b.issuer) AS issuer,
                   coalesce(a.security_class, b.security_class) AS security_class,
                   a.shares, b.shares AS prior_shares, a.value_usd, b.value_usd AS prior_value_usd,
                   ?::DATE IS NOT NULL AS comparable
            FROM (SELECT * FROM positions WHERE period = ?) a
            FULL JOIN (SELECT * FROM positions WHERE period = ?) b USING (cusip, instrument_type)
        )
        SELECT *, {CHANGE} FROM paired
        ORDER BY value_usd DESC NULLS LAST, prior_value_usd DESC NULLS LAST, cusip, instrument_type
    """,
        [manager, period, comparison, comparison, period, comparison],
    )
    exposures, stock_values = {}, []
    for position in positions:
        sector = (
            sectors.get(position["cusip"])
            if position["instrument_type"] == "SH"
            else None
        )
        position["sector"] = sector
        if position["instrument_type"] == "SH" and position["value_usd"] is not None:
            value = position["value_usd"]
            stock_values.append(value)
            exposures[sector or "Unclassified"] = (
                exposures.get(sector or "Unclassified", 0) + value
            )
    total_value = sum(stock_values)
    filtered = [
        position
        for position in positions
        if change is None or position["change"] == change
    ]
    reports = rows(
        con,
        """
        SELECT period, filed, accession, manager, report_type FROM ownership_13f_effective_reports
        WHERE manager_cik = ? AND period IN (?, ?) ORDER BY period DESC, filed DESC
    """,
        [manager, period, comparison],
    )
    return dict(
        rows=filtered[(page - 1) * 50 : page * 50],
        total=len(filtered),
        reports=reports,
        long_share_value=total_value,
        top_five_percent=sum(stock_values[:5]) * 100 / total_value
        if total_value
        else None,
        sectors=[
            dict(sector=sector, value_usd=value, percent=value * 100 / total_value)
            for sector, value in sorted(exposures.items(), key=lambda pair: -pair[1])
        ]
        if total_value
        else [],
    )


MARKET_OR_PRIVATE = "NOT derivative AND NOT swap AND (code = 'P' AND direction = 'A' OR code = 'S' AND direction = 'D')"
# SEC codes P and S encompass both open-market and private transactions.
# Use the as-filed code, without claiming private trades were identified.
FORM4_VALUE = "coalesce(reported_value, shares * price)"
INSIDER_SCOPE = (
    """
    WHERE form = '4' AND transacted BETWEEN anchor - INTERVAL 89 DAY AND anchor
    AND """
    + MARKET_OR_PRIVATE
)


def insider_summary(con, cik=None, search=""):
    return rows(
        con,
        f"""
        WITH cutoff AS (SELECT max(filed) AS anchor FROM ownership_form4)
        SELECT issuer_cik, arg_max(issuer, filed) AS issuer, arg_max(symbol, filed) AS symbol,
               sum({FORM4_VALUE}) FILTER (WHERE code = 'P') AS purchases,
               sum({FORM4_VALUE}) FILTER (WHERE code = 'S') AS sales,
               sum({FORM4_VALUE}) FILTER (
                   WHERE code = 'P' AND venue_evidence = 'open-market mentioned') AS open_market_purchases,
               sum({FORM4_VALUE}) FILTER (
                   WHERE code = 'S' AND venue_evidence = 'open-market mentioned') AS open_market_sales,
               count(*) FILTER (WHERE code = 'P') AS purchase_lines,
               count(*) FILTER (WHERE code = 'S') AS sale_lines,
               max(anchor) AS through
        FROM ownership_form4 CROSS JOIN cutoff {INSIDER_SCOPE}
        AND (?::BIGINT IS NULL OR issuer_cik = ?)
        AND (contains(lower(issuer), ?) OR contains(lower(coalesce(symbol, '')), ?))
        GROUP BY issuer_cik ORDER BY purchases DESC NULLS LAST, sales DESC NULLS LAST
    """,
        [cik, cik, search, search],
    )


def insider_activity(con, cik, code, page):
    return rows(
        con,
        f"""
        SELECT *, {FORM4_VALUE} AS value,
               ({MARKET_OR_PRIVATE}) AS purchase_sale, count(*) OVER () AS total
        FROM ownership_form4 WHERE issuer_cik = ? AND (? IS NULL OR code = ?)
        ORDER BY CASE WHEN transacted <= filed THEN transacted END DESC NULLS LAST,
                 filed DESC, accession DESC, line_id LIMIT 50 OFFSET ?
    """,
        [cik, code, code, (page - 1) * 50],
    )


def beneficial(con, cik, search, page):
    return rows(
        con,
        """
        WITH compared AS (
            SELECT *, percent - lag(percent) OVER (
                PARTITION BY issuer_cik, coalesce(cusip, upper(security)),
                             coalesce(CAST(owner_cik AS VARCHAR), upper(trim(owner_name)))
                ORDER BY coalesce(event_date, filed), filed, accession, line
            ) AS change_points
            FROM ownership_beneficial WHERE (?::BIGINT IS NULL OR issuer_cik = ?)
        )
        SELECT *, count(*) OVER () AS total FROM compared
        WHERE contains(lower(issuer), ?) OR contains(lower(owner_name), ?) OR CAST(issuer_cik AS VARCHAR) = ?
        ORDER BY filed DESC, accession DESC, line LIMIT 50 OFFSET ?
    """,
        [cik, cik, search, search, search, (page - 1) * 50],
    )


def short_interest(con, symbol, market, settlement, search, page):
    return rows(
        con,
        """
        SELECT *, CASE WHEN prior_shares > 0 THEN (short_shares - prior_shares) * 100.0 / prior_shares END AS change_percent,
               count(*) OVER () AS total
        FROM ownership_short_interest
        WHERE (? IS NULL OR regexp_replace(symbol, '[. /-]', '', 'g') = ?)
          AND (?::VARCHAR[] IS NULL OR market IN (SELECT unnest(?::VARCHAR[])))
          AND (?::DATE IS NULL OR settlement = ?)
          AND (contains(lower(symbol), ?) OR contains(lower(coalesce(issuer, '')), ?))
        ORDER BY CASE WHEN ? IS NULL THEN short_shares END DESC, settlement DESC, symbol, market
        LIMIT 50 OFFSET ?
    """,
        [
            symbol,
            symbol,
            market,
            market,
            settlement,
            settlement,
            search,
            search,
            symbol,
            (page - 1) * 50,
        ],
    )


def screener(con, companies, listings):
    activity = {row["issuer_cik"]: row for row in insider_summary(con)}
    short = rows(
        con,
        """
        SELECT symbol, market, short_shares, days_to_cover, settlement
        FROM ownership_short_interest WHERE settlement = (SELECT max(settlement) FROM ownership_short_interest)
    """,
    )
    short_by_symbol = {(key(row["symbol"]), row["market"]): row for row in short}
    metrics = {}
    for item_id, item in listings.items():
        cik = companies.get(item_id, {}).get("cik")
        trades = activity.get(int(cik), {}) if cik else {}
        interest = next(
            (
                short_by_symbol[key(item.symbol), market]
                for market in FINRA_MARKETS[item.venue]
                if (key(item.symbol), market) in short_by_symbol
            ),
            {},
        )
        if trades or interest:
            metrics[item_id] = dict(
                insider_purchases=trades.get("purchases"),
                insider_sales=trades.get("sales"),
                insider_through=trades.get("through"),
                short_shares=interest.get("short_shares"),
                days_to_cover=interest.get("days_to_cover"),
                short_settlement=interest.get("settlement"),
            )
    return metrics


FINRA_MARKETS = {
    "XNYS": ["NYSE"],
    "XNAS": ["NNM", "SC", "NASDAQ"],
    "XASE": ["AMEX"],
    "ARCX": ["ARCA"],
    "BATS": ["BZX", "BATS"],
}


def summary(result):
    total = result[0]["total"] if result else 0
    for row in result:
        del row["total"]
    return dict(rows=result, total=total)


def get(root, catalog, params):
    from backend.storage import for_root

    view = params.get("view", "coverage")
    if view not in {
        "coverage",
        "securities",
        "holders",
        "managers",
        "portfolio",
        "insiders",
        "transactions",
        "beneficial",
        "short",
        "screener",
    }:
        return 400, {"error": "Unknown ownership view"}
    try:
        page = int(params.get("page", "1"))
        if not 1 <= page <= 10000:
            raise ValueError("Invalid page")
        period = date.fromisoformat(params["period"]) if params.get("period") else None
        previous = (
            date.fromisoformat(params["compare"]) if params.get("compare") else None
        )
        cik = int(params["cik"]) if params.get("cik") else None
        manager = int(params["manager"]) if params.get("manager") else None
        if any(
            value is not None and not 0 < value <= 9999999999
            for value in (cik, manager)
        ):
            raise ValueError("Invalid SEC identifier")
        change = params.get("change") or None
        if change and change not in STATUS_KEYS:
            raise ValueError("Unknown position change")
    except ValueError as error:
        return 400, {"error": str(error)}

    store = EquityStore(for_root(root))
    if not store.db.path.exists():
        return 200, {"rows": [], "coverage": [], "pending": True}
    companies, listings, mapped, sectors = crosswalk(root, catalog)
    item_id = params.get("id")
    if item_id is not None and item_id not in catalog:
        return 404, {"error": "Instrument not found"}
    with store.db.read() as con:
        if not con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'ownership_imports'"
        ).fetchone()[0]:
            return 200, {"rows": [], "coverage": [], "pending": True}
        try:
            return 200, query(
                con,
                view,
                params,
                page,
                change,
                period,
                previous,
                cik,
                manager,
                item_id,
                companies,
                listings,
                mapped,
                sectors,
            )
        except ValueError as error:
            return 400, {"error": str(error)}


def query(
    con,
    view,
    params,
    page,
    change,
    period,
    previous,
    cik,
    manager,
    item_id,
    companies,
    listings,
    mapped,
    sectors,
):
    search = params.get("q", "").strip().lower()
    if view == "coverage":
        return dict(coverage=coverage(con), mapped_securities=len(mapped))
    if view == "screener":
        return dict(metrics=screener(con, companies, listings))
    if view == "securities":
        if not search:
            return dict(rows=[])
        return dict(
            rows=rows(
                con,
                """
            SELECT cusip, arg_max(issuer, period) AS issuer, arg_max(security_class, period) AS security_class
            FROM ownership_13f_positions JOIN ownership_13f_reports USING (accession)
            WHERE instrument_type = 'SH' AND (contains(lower(issuer), ?) OR lower(cusip) = ?)
            GROUP BY cusip ORDER BY max(period) DESC, count(*) DESC, cusip LIMIT 30
        """,
                [search, search],
            )
        )
    if view == "managers":
        return dict(
            rows=rows(
                con,
                """
            SELECT manager_cik, arg_max(manager, struct_pack(period := period, filed := filed)) AS manager, max(period) AS period,
                   count(DISTINCT period) AS periods
            FROM ownership_13f_effective_reports WHERE is_base AND (contains(lower(manager), ?) OR CAST(manager_cik AS VARCHAR) = ?)
            GROUP BY manager_cik ORDER BY max(period) DESC, manager, manager_cik LIMIT 40
        """,
                [search, search],
            )
        )
    if view in ("holders", "portfolio"):
        portfolio_view = view == "portfolio"
        cusip = mapped.get(item_id) if item_id else params.get("cusip", "").upper()
        if portfolio_view and manager is None or not portfolio_view and not cusip:
            return dict(rows=[], mapped=False)
        if not portfolio_view and not re.fullmatch(r"[A-Z0-9*@#]{9}", cusip):
            raise ValueError("Invalid CUSIP")
        available = periods(con, manager if portfolio_view else None)
        selected, comparison = compare_dates(
            available, period, previous, periods(con) if portfolio_view else None
        )
        meta = dict(
            periods=available, period=selected, comparison=comparison, mapped=True
        )
        if not selected:
            return dict(meta, rows=[])
        if portfolio_view:
            return dict(
                meta,
                **portfolio(con, manager, selected, comparison, page, change, sectors),
            )
        (security,) = rows(
            con,
            """
            SELECT arg_max(issuer, r.period) AS issuer, arg_max(security_class, r.period) AS security_class
            FROM ownership_13f_positions p JOIN ownership_13f_reports r USING (accession)
            WHERE cusip = ? AND instrument_type = 'SH'
        """,
            [cusip],
        )
        return dict(
            meta,
            security=security,
            **summary(holder_positions(con, cusip, selected, comparison, page, change)),
        )
    if item_id:
        value = companies.get(item_id, {}).get("cik")
        cik = int(value) if value else None
    if view == "insiders":
        ranked = sorted(
            (
                row
                for row in insider_summary(con, search=search)
                if row["open_market_purchases"] is not None
            ),
            key=lambda row: (-row["open_market_purchases"], row["issuer_cik"]),
        )
        return dict(rows=ranked[(page - 1) * 50 : page * 50], total=len(ranked))
    if view == "transactions":
        result = (
            insider_activity(con, cik, params.get("code") or None, page) if cik else []
        )
        for row in result:
            row["owners"] = json.loads(row["owners"])
        return dict(
            mapped=bool(cik),
            overview=insider_summary(con, cik) if cik else [],
            **summary(result),
        )
    if view == "beneficial":
        return dict(
            mapped=bool(cik) if item_id else True,
            **summary(beneficial(con, cik, search, page) if cik or not item_id else []),
        )
    if view == "short":
        item = listings.get(item_id)
        if item_id and not item:
            return dict(rows=[], mapped=False)
        available = [
            row["settlement"]
            for row in rows(
                con,
                """
            SELECT DISTINCT settlement FROM ownership_short_interest ORDER BY settlement DESC
        """,
            )
        ]
        if not item and period is None and available:
            period = available[0]
        if period is not None and period not in available:
            raise ValueError("Choose an available settlement date")
        return dict(
            mapped=True,
            periods=available,
            period=period,
            **summary(
                short_interest(
                    con,
                    key(item.symbol) if item else None,
                    FINRA_MARKETS[item.venue] if item else None,
                    period,
                    search,
                    page,
                )
            ),
        )
    raise ValueError("Unknown ownership view")

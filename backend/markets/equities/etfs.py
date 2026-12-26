"""Fund profiles, holdings look-through and flows from the local equities archive."""

from datetime import date
import json

from backend.storage import SchemaPending, StorageUnavailable, for_root

from .ownership import crosswalk, rows


def config(root):
    path = root / "config/equity_etfs.json"
    funds = json.loads(path.read_text()) if path.exists() else {}
    for fund in funds.values():
        if sector := fund.get("sector"):
            fund.update(
                issuer="State Street",
                kind="Sector equity",
                expense=0.08,
                benchmark=f"{sector} Select Sector Index",
            )
    return funds


def profiles(root, catalog):
    listed = {
        item.symbol: item
        for item in catalog.values()
        if item.kind == "etf" and item.currency == "USD"
    }
    funds = config(root)
    return {
        symbol: dict(
            symbol=symbol,
            name=item.name if item else symbol,
            instrument_id=item.id if item else None,
            **funds.get(symbol, {}),
            priority=symbol in funds,
            objective=objective(funds.get(symbol, {})),
        )
        for symbol in sorted(set(listed) | set(funds))
        if (item := listed.get(symbol)) or symbol in funds
    }


def objective(fund):
    if fund.get("kind") == "Physical commodity" or fund.get("kind") == "Crypto":
        return f"Provides exposure to {fund['physical'].lower()} held by the trust."
    if benchmark := fund.get("benchmark"):
        return f"Seeks to track {benchmark}."
    return None


COVERAGE = """
    SELECT symbol, min(date) FILTER (WHERE net_flow IS NOT NULL) AS flow_start,
           max(date) FILTER (WHERE net_flow IS NOT NULL) AS flow_end,
           arg_max(net_flow, date) AS flow, min(date) AS history_start,
           arg_max(aum, date) AS aum, max(date) FILTER (WHERE aum IS NOT NULL) AS aum_date
    FROM etf_observations GROUP BY symbol
"""
HOLDINGS_DATES = """
    SELECT symbol, min(date) AS holdings_start, max(date) AS holdings_end, count(DISTINCT date) AS snapshots
    FROM etf_holdings_snapshots GROUP BY symbol
"""


def snapshot(con, symbol, period=None, *, source=None, through=None):
    observed = rows(
        con,
        """
        SELECT date, source, filed, accession FROM etf_holdings_snapshots
        WHERE symbol=? AND (?::DATE IS NULL OR date=?::DATE)
          AND (?::VARCHAR IS NULL OR source=?)
          AND (?::DATE IS NULL OR (date<=?::DATE AND filed BETWEEN date AND ?::DATE))
        ORDER BY date DESC, filed DESC, source LIMIT 1
    """,
        [symbol, period, period, source, source, through, through, through],
    )
    if not observed:
        return None, []
    header = observed[0]
    return header, rows(
        con,
        """
        SELECT * EXCLUDE (symbol, date, source, row_id) FROM etf_holdings
        WHERE symbol=? AND date=? AND source=? ORDER BY weight DESC NULLS LAST, name
    """,
        [symbol, header["date"], header["source"]],
    )


def enrich(positions, companies, listings, cusips):
    by_cusip = {cusip: item_id for item_id, cusip in cusips.items()}
    by_symbol = {item.symbol: item_id for item_id, item in listings.items()}
    for position in positions:
        item_id = by_cusip.get(position["cusip"]) or by_symbol.get(position["ticker"])
        company = (
            companies.get(item_id, {}) if position["asset"] in ("EC", "EP") else {}
        )
        position.update(sector=company.get("sector"), industry=company.get("industry"))


def exposure(positions, period):
    result = {key: {} for key in ("asset", "sector", "industry", "country", "maturity")}
    for row in positions:
        weight = row["weight"]
        if weight is None:
            continue
        for key in ("asset", "sector", "industry", "country"):
            label = row[key] or "Unclassified"
            groups = result[key]
            groups[label] = groups.get(label, 0) + weight
        if row["asset"] == "DBT":
            years = (
                ((row["maturity"] - period).days / 365.25) if row["maturity"] else None
            )
            label = (
                "Unclassified"
                if years is None
                else "Under 1 year"
                if years < 1
                else "1–3 years"
                if years < 3
                else "3–5 years"
                if years < 5
                else "5–10 years"
                if years < 10
                else "10–20 years"
                if years < 20
                else "20+ years"
            )
            groups = result["maturity"]
            groups[label] = groups.get(label, 0) + weight
    return {
        key: sorted(groups.items(), key=lambda entry: -entry[1])
        for key, groups in result.items()
    }


def weight_map(positions):
    weights = {}
    for row in positions:
        if row["weight"] is None:
            continue
        isin = row["isin"]
        key = row["cusip"] or (
            isin[2:-1] if isin and isin.startswith("US") and len(isin) == 12 else isin
        )
        if key:
            previous = weights.get(key, (0, row["name"]))
            weights[key] = (previous[0] + row["weight"], row["name"])
    return weights


def compare(left, right):
    left, right = weight_map(left), weight_map(right)
    shared = [
        dict(
            name=left[key][1],
            left=left[key][0],
            right=right[key][0],
            overlap=min(left[key][0], right[key][0]),
        )
        for key in left.keys() & right.keys()
        if left[key][0] > 0 and right[key][0] > 0
    ]
    shared.sort(key=lambda row: (-row["overlap"], row["name"]))
    return dict(
        weight=sum(row["overlap"] for row in shared) if left and right else None,
        left_covered=sum(value for value, _ in left.values()),
        right_covered=sum(value for value, _ in right.values()),
        count=len(shared),
        positions=shared,
    )


def changes(current, previous):
    latest, prior = weight_map(current), weight_map(previous)
    if not latest or not prior:
        return []
    result = []
    for key in latest.keys() | prior.keys():
        left, right = latest.get(key), prior.get(key)
        name = (left or right)[1]
        delta = (left[0] if left else 0) - (right[0] if right else 0)
        if delta:
            result.append(
                dict(
                    name=name,
                    weight=left[0] if left else None,
                    prior=right[0] if right else None,
                    change=delta,
                )
            )
    return sorted(result, key=lambda row: (-abs(row["change"]), row["name"]))


def market_price(con, fund, nav):
    if not fund.get("instrument_id"):
        return None, None
    price = rows(
        con,
        """
        SELECT session_date AS date, close, provider, basis FROM equity_latest_bars
        WHERE instrument_id=? AND interval='1d' AND basis IN ('unadjusted', 'split_adjusted')
          AND origin='historical'
        ORDER BY session_date DESC, basis='unadjusted' DESC, observed_at DESC LIMIT 1
    """,
        [fund["instrument_id"]],
    )
    if not nav:
        return next(iter(price), None), None
    comparable = rows(
        con,
        """
        SELECT close FROM equity_latest_bars
        WHERE instrument_id=? AND interval='1d' AND basis='unadjusted' AND origin='historical' AND session_date=?
        ORDER BY observed_at DESC LIMIT 1
    """,
        [fund["instrument_id"], nav["date"]],
    )
    premium = (
        (comparable[0]["close"] / nav["nav"] - 1) * 100
        if comparable and nav["nav"] > 0
        else None
    )
    return next(iter(price), None), premium


def overview(con, funds):
    coverage = {row["symbol"]: row for row in rows(con, COVERAGE)}
    holdings = {row["symbol"]: row for row in rows(con, HOLDINGS_DATES)}
    data = [
        fund | coverage.get(symbol, {}) | holdings.get(symbol, {})
        for symbol, fund in funds.items()
    ]
    return {
        "funds": sorted(data, key=lambda fund: (not fund["priority"], fund["symbol"]))
    }


def detail(con, root, catalog, fund, period, other, view=None):
    symbol = fund["symbol"]
    result = dict(fund=fund)
    if view != "holdings":
        history = rows(
            con,
            """
            SELECT date, source, cadence, filed, accession, nav, aum, shares, net_flow, quantity, quantity_unit
            FROM etf_observations WHERE symbol=? ORDER BY date, source, cadence
        """,
            [symbol],
        )
        result["history"] = history
        if view != "history":
            last_nav = next(
                (row for row in reversed(history) if row["nav"] is not None), None
            )
            result["price"], result["premium"] = market_price(con, fund, last_nav)
        if view is not None:
            return result
    holding_dates = [
        row["date"]
        for row in rows(
            con,
            """
        SELECT DISTINCT date FROM etf_holdings_snapshots WHERE symbol=? ORDER BY date DESC
    """,
            [symbol],
        )
    ]
    header, positions = snapshot(con, symbol, period)
    if header:
        enrich(positions, *crosswalk(root, catalog)[:3])
    prior = (
        next((value for value in holding_dates if value < header["date"]), None)
        if header
        else None
    )
    _, previous = snapshot(con, symbol, prior) if prior else (None, [])
    peer_header, peer = (
        snapshot(con, other, header["date"] if header else None)
        if other
        else (None, [])
    )
    if other and not peer_header:
        peer_header, peer = snapshot(con, other)
    top_ten = sorted(
        (
            row["weight"]
            for row in positions
            if row["weight"] is not None and row["weight"] > 0
        ),
        reverse=True,
    )[:10]
    return dict(
        result,
        holdings=positions,
        snapshot=header,
        holding_dates=holding_dates,
        concentration_history=rows(
            con,
            """
                    SELECT date, sum(weight) FILTER (WHERE rank <= 10) AS weight FROM (
                      SELECT date, weight, row_number() OVER (PARTITION BY date ORDER BY weight DESC) AS rank
                      FROM etf_holdings WHERE symbol=? AND source='SEC N-PORT' AND weight > 0
                    ) GROUP BY date ORDER BY date
                """,
            [symbol],
        ),
        prior=prior,
        changes=changes(positions, previous),
        exposure=exposure(positions, header["date"]) if header else {},
        concentration=sum(top_ten) if top_ten else None,
        comparison=(
            compare(positions, peer) | {"snapshot": peer_header, "symbol": other}
        )
        if other
        else None,
    )


def get(root, catalog, params):
    funds = profiles(root, catalog)
    symbol = params.get("symbol", "").upper()
    other = params.get("compare", "").upper()
    view = params.get("view")
    if view is not None and (
        not symbol or view not in ("profile", "holdings", "history")
    ):
        return 400, {"error": "Choose a fund research view"}
    if (symbol and symbol not in funds) or (other and other not in funds):
        return 404, {"error": "Fund not found"}
    try:
        period = date.fromisoformat(params["date"]) if params.get("date") else None
    except ValueError:
        return 400, {"error": "Choose an ISO holdings date"}
    db = for_root(root, overrides={"lock_timeout": 3, "read_idle_seconds": 0}).database(
        "equities"
    )
    if not db.path.exists():
        return (
            (200, {"funds": list(funds.values())})
            if not symbol
            else (503, {"error": "ETF collection has yet to initialize"})
        )
    try:
        with db.read() as con:
            if not symbol:
                return 200, overview(con, funds)
            result = detail(con, root, catalog, funds[symbol], period, other, view)
            if view == "holdings":
                result["comparison_symbols"] = sorted(
                    row["symbol"]
                    for row in rows(con, HOLDINGS_DATES)
                    if row["symbol"] in funds and row["symbol"] != symbol
                )
            return 200, result
    except SchemaPending as error:
        raise StorageUnavailable(
            "ETF research storage has a pending migration"
        ) from error

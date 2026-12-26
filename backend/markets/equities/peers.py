"""Issuer-level comparisons on matched SEC fiscal periods and price dates."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
import json
from statistics import quantiles

from .catalog import load_universe, research_config
from .quotes import MAX_AGE, archived_prices, latest_quotes
from .fundamentals import add_metrics, period_at, read_actions

ANNUAL = (
    "revenue",
    "revenue_growth",
    "net_income",
    "earnings_growth",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "roe",
    "roic",
    "assets",
    "cash",
    "equity",
    "liabilities",
    "debt",
    "debt_to_equity",
    "current_ratio",
    "operating_cash_flow",
    "free_cash_flow",
    "dividends_paid",
    "dividend_payout",
)
VALUATION = ("pe", "ps", "pb", "ev_ebitda", "fcf_yield", "dividends_to_cap")
FISCAL_ALIGNMENT = timedelta(days=150)
VALUATION_ALIGNMENT = timedelta(days=100)
SNAPSHOT = "state/equity_peers.json"


def statistics(rows, keys):
    result = {}
    for key in keys:
        values = sorted(row[key] for row in rows if row.get(key) is not None)
        if values:
            low, middle, high = (
                quantiles(values, n=4, method="inclusive")
                if len(values) > 1
                else values * 3
            )
            result[key] = dict(
                n=len(values),
                median=middle,
                p25=low,
                p75=high,
                min=values[0],
                max=values[-1],
            )
    return result


def stored_data(store, now):
    profiles, periods = {}, defaultdict(list)
    if not store.db.path.exists():
        return dict(profiles=profiles, periods=periods, prices={})
    with store.db.read() as con:
        profiles = {
            key: json.loads(raw)
            for key, raw in con.execute(
                "SELECT instrument_id, profile FROM equity_company_profiles"
            ).fetchall()
        }
        for key, raw in con.execute("""
            SELECT instrument_id, details FROM equity_company_periods
            QUALIFY row_number() OVER (PARTITION BY instrument_id, frequency ORDER BY period_end DESC)
                <= CASE frequency WHEN 'annual' THEN 7 ELSE 5 END
            ORDER BY period_end, frequency
        """).fetchall():
            if (period := period_at(raw)) is not None:
                periods[key].append(period)
        prices = archived_prices(con, now)
        actions = read_actions(con)
    return dict(profiles=profiles, periods=periods, prices=prices, actions=actions)


def compare(rows, target, groups):
    years = target["annual"][-6:]
    for row in rows:
        series = row.pop("annual")
        row["periods"] = {}
        for anchor in years:
            end = date.fromisoformat(anchor["end"])
            closest = min(
                series,
                key=lambda period: abs(date.fromisoformat(period["end"]) - end),
                default=None,
            )
            if (
                closest
                and abs(date.fromisoformat(closest["end"]) - end) <= FISCAL_ALIGNMENT
            ):
                row["periods"][anchor["end"]] = dict(
                    end=closest["end"],
                    metrics={
                        key: value
                        for key in ANNUAL
                        if (value := closest["metrics"].get(key)) is not None
                    },
                )
    valuation_end = target["latest_period"]
    if valuation_end:
        end = date.fromisoformat(valuation_end)
        for row in rows:
            value = row["valuation"]
            if (
                value
                and abs(date.fromisoformat(value["period_end"]) - end)
                > VALUATION_ALIGNMENT
            ):
                row["valuation"] = {}
    aggregates = {}
    for name, members in groups.items():
        aggregates[name] = dict(
            covered=sum(bool(row["periods"]) for row in members),
            annual={
                anchor["end"]: statistics(
                    [
                        row["periods"].get(anchor["end"], {}).get("metrics", {})
                        for row in members
                    ],
                    ANNUAL,
                )
                for anchor in years
            },
            valuation=statistics([row["valuation"] for row in members], VALUATION),
        )
    return [anchor["end"] for anchor in years], aggregates


def read_snapshot(root):
    try:
        return json.loads((root / SNAPSHOT).read_text())
    except (OSError, ValueError):
        return None


def publish_snapshot(root, store):
    from backend.common.common import atomic_write_json

    now = datetime.now(UTC)
    snapshot = stored_data(store, now)
    atomic_write_json(dict(snapshot, generated_at=now.isoformat()), root / SNAPSHOT)


def peer_response(root, catalog, item, snapshot):
    profiles, periods = snapshot["profiles"], snapshot["periods"]
    actions = snapshot.get("actions", {})
    config = research_config(root / "config")
    universe = load_universe(root / "config")
    now = datetime.now(UTC)
    minimum_date = (now - MAX_AGE).date().isoformat()
    quotes = {
        key: row
        for key, row in snapshot["prices"].items()
        if row["date"] >= minimum_date
    }
    for key, row in latest_quotes(root, now).items():
        if row["date"] >= quotes.get(key, {}).get("date", ""):
            quotes[key] = row
    target_profile = profiles.get(item.id, {})
    sector = config.get(item.id, {}).get("sector") or target_profile.get("sector")
    industry = target_profile.get("industry")
    sic = target_profile.get("sic")
    rows = []
    companies = {}
    subject = None
    for key, spec in sorted(
        config.items(), key=lambda pair: (not bool(periods.get(pair[0])), pair[0])
    ):
        listing = catalog.get(key)
        if not listing or listing.currency != item.currency:
            continue
        profile = profiles.get(key, {})
        company_periods = periods.get(key, [])
        annual = [
            row
            for row in company_periods
            if row["frequency"] == "annual"
            and 320
            <= (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days
            <= 400
        ]
        current = add_metrics(
            company_periods,
            actions.get(key),
            quote=quotes.get(key) if profile.get("share_class_count", 1) == 1 else None,
        )
        valuation = (
            {
                metric: current[metric]
                for metric in (*VALUATION, "price_date", "price_source", "period_end")
                if current.get(metric) is not None
            }
            if current.get("price_date")
            else {}
        )
        row = dict(
            id=key,
            cik=spec["cik"],
            symbol=listing.symbol,
            name=listing.name,
            sector=spec.get("sector") or profile.get("sector"),
            industry=profile.get("industry"),
            sic=profile.get("sic"),
            annual=annual,
            valuation=valuation,
            broad=key in universe,
            latest_period=current.get("period_end"),
        )
        companies.setdefault(row["cik"], row)
        if key == item.id:
            subject = row
        rows.append(row)
    if subject is None:
        return dict(
            target=None,
            rows=[],
            years=[],
            groups={},
            options=[],
            suggested=[],
            industry=None,
            sector=None,
            currency=item.currency,
        )
    companies.pop(subject["cik"], None)
    broad = [row for row in companies.values() if row["broad"]]
    sector_peers = [
        row for row in companies.values() if sector and row["sector"] == sector
    ]
    industry_peers = [
        row
        for row in sector_peers
        if industry
        and (row["sic"] == sic if sic and row["sic"] else row["industry"] == industry)
    ]
    groups = dict(industry=industry_peers, sector=sector_peers, market=broad)
    years, aggregates = compare(rows, subject, groups)
    for name, members in groups.items():
        aggregates[name]["companies"] = len(members)
    # Send the covered peer choices and include uncollected entries only as a lightweight directory.
    options = [
        dict(id=row["id"], symbol=row["symbol"], name=row["name"])
        for row in rows
        if row["cik"] != subject["cik"]
    ]
    suggested = sorted(
        (row for row in industry_peers if row["periods"]), key=lambda row: row["symbol"]
    )[:6]
    active = [row for row in rows if row["periods"] or row["valuation"]]
    for row in [*active, subject]:
        for key in ("cik", "sic", "broad", "latest_period"):
            row.pop(key, None)
    return dict(
        target=subject,
        rows=[row for row in active if row["id"] != item.id],
        years=years,
        groups=aggregates,
        options=options,
        suggested=[row["id"] for row in suggested],
        industry=industry,
        sector=sector,
        currency=item.currency,
    )

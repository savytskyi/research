"""Earnings calendar and fiscal-quarter results backed by the company research archive."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
import json

from zoneinfo import ZoneInfo

from backend.common.common import read_json

from .catalog import research_config
from .quotes import archived_prices, latest_quotes
from .fundamentals import eps_growth, growth, next_earnings, period_at, read_actions
from .sessions import regular_hours
from .valuation_basis import market_cap, splits_by_date

NY = ZoneInfo("America/New_York")
DAY = timedelta(days=1)


def issuer_events(root):
    return read_json(root / "config/equity_earnings.json", {}) or {}


def filing_url(cik, accession):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.html"


def release(item, profile, period, issuer):
    accession = period.get("earnings_accession")
    cik = profile.get("cik")
    evidence = filing_url(cik, accession) if cik and accession else None
    if override := issuer.get("releases", {}).get(period["end"]):
        return dict(
            override,
            status="reported",
            evidence="Issuer release",
            earnings_filing=evidence,
        )
    announced = period.get("announced")
    if not announced:
        return {}
    filed = period.get("earnings_filed")
    filing = dict(earnings_filed=filed or announced, earnings_filing=evidence)
    if not filed:
        return filing
    accepted = period.get("earnings_accepted")
    timestamp = datetime.fromisoformat(accepted) if accepted else None
    local = timestamp.astimezone(NY) if timestamp and timestamp.tzinfo else None
    day = date.fromisoformat(announced)
    published_same_day = local is not None and local.date() == day
    # The 8-K cover date is the earliest event in the document. An unrelated
    # item can precede the results, so retain conflicting dates as filing evidence.
    if announced != filed and not published_same_day:
        return filing
    before_open = (
        published_same_day and local.time() < time(9, 30) and regular_hours(item, day)
    )
    return dict(
        date=announced,
        status="reported",
        evidence="SEC-matched date",
        session="before_market" if before_open else None,
        source=evidence,
        **filing,
    )


def result_rows(item, profile, periods, issuer, actions=()):
    rows = []
    by_end = [(date.fromisoformat(row["end"]), row) for row in periods]
    for index, (end, period) in enumerate(by_end):
        prior = by_end[max(0, index - 6) : index]
        year = next(
            (
                row
                for day, row in reversed(prior)
                if abs((end - day).days - 365) <= 14
                and row["quarter"] == period["quarter"]
            ),
            {},
        )
        quarter = next(
            (row for day, row in reversed(prior) if 75 <= (end - day).days <= 110), {}
        )
        metrics = period["metrics"]
        cik = profile.get("cik")
        row = dict(
            period_end=period["end"],
            fiscal_year=period["fiscal_year"],
            quarter=period["quarter"],
            eps=metrics.get("eps"),
            revenue=metrics.get("revenue"),
            derived_eps=period.get("estimated_eps", False),
            filing=filing_url(cik, period["accession"]) if cik else None,
            filed=period["filed"],
            values_available_on=period.get("available_on"),
            **release(item, profile, period, issuer),
        )
        for label, base in (("yoy", year), ("qoq", quarter)):
            row[f"eps_{label}"] = eps_growth(period, base, actions)
            row[f"revenue_{label}"] = growth(
                metrics.get("revenue"), base.get("metrics", {}).get("revenue")
            )
        rows.append(row)
    return rows


def upcoming_rows(root, catalog, profiles, periods, today):
    configured = research_config(root / "config")
    overrides = issuer_events(root)
    return {
        key: event
        for key in (profiles.keys() | overrides.keys()) & catalog.keys()
        if (
            event := next_earnings(
                {**profiles.get(key, {}), **configured.get(key, {})},
                [
                    row
                    for row in periods.get(key, [])
                    if row["frequency"] == "quarterly"
                ],
                today,
                issuer=overrides.get(key),
            )
        )
    }


def calendar_data(root, catalog, store, start, end, now):
    profiles, periods, prices, actions = {}, defaultdict(list), {}, {}
    config = research_config(root / "config")
    overrides = issuer_events(root)
    if store.db.path.exists():
        with store.db.read() as con:
            profiles = {
                key: json.loads(value)
                for key, value in con.execute(
                    "SELECT instrument_id, profile FROM equity_company_profiles"
                ).fetchall()
            }
            for key, raw in con.execute(
                """
                SELECT instrument_id, details FROM equity_company_periods
                WHERE frequency = 'quarterly' AND period_end >= ? ORDER BY period_end
            """,
                [min(start, now.date()) - timedelta(days=1550)],
            ).fetchall():
                if (period := period_at(raw)) is not None:
                    periods[key].append(period)
            prices = archived_prices(con, now)
            actions = read_actions(con)
    for key, quote in latest_quotes(root, now).items():
        if quote["date"] >= prices.get(key, {}).get("date", ""):
            prices[key] = quote

    today = now.astimezone(NY).date()
    next_events = upcoming_rows(root, catalog, profiles, periods, today)
    output = dict(upcoming=[], recent=[], today=str(today), companies=len(profiles))
    for key in (profiles.keys() | overrides.keys()) & catalog.keys():
        item, profile = catalog[key], profiles.get(key, {})
        periods_for_stock = periods[key]
        prices_for_stock = prices.get(key, {})
        share_period = next(
            (
                row
                for row in reversed(periods_for_stock)
                if row["metrics"].get("shares")
                and (row.get("available_on") or row["filed"])
                < prices_for_stock.get("date", "")
            ),
            None,
        )
        cap = (
            market_cap(
                share_period,
                prices_for_stock,
                splits_by_date(
                    actions.get(key), date.fromisoformat(prices_for_stock["date"])
                ),
            )
            if share_period and profile.get("share_class_count", 1) == 1
            else None
        )
        metadata = dict(
            id=key,
            symbol=item.symbol,
            name=item.name,
            sector=profile.get("sector") or config.get(key, {}).get("sector"),
            currency=item.currency,
            market_cap=cap,
            market_cap_as_of=prices_for_stock.get("date") if cap else None,
        )
        event = next_events.get(key)
        if (
            event
            and event.get("start", event.get("date")) <= str(end)
            and event.get("end", event.get("date")) >= str(start)
        ):
            output["upcoming"].append(dict(metadata, **event))
        for row in result_rows(
            item, profile, periods_for_stock, overrides.get(key, {}), actions.get(key)
        ):
            if str(start) <= row.get("date", "") <= str(min(end, today)):
                output["recent"].append(dict(metadata, **row))
    output["upcoming"].sort(
        key=lambda row: (row.get("start", row.get("date")), row["symbol"])
    )
    output["recent"].sort(key=lambda row: (row["date"], row["symbol"]), reverse=True)
    return output

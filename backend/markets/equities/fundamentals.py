"""Select stored company statements and derive their metrics, growth and multiples."""

from datetime import date, timedelta
import json

from .actions import action_details
from .split_evidence import read_split_evidence
from .valuation_basis import (
    dividend_total,
    splits_by_date,
    statement_units,
    valuation_inputs,
)

TTM_FIELDS = (
    "revenue",
    "net_income",
    "gross_profit",
    "operating_income",
    "depreciation",
    "free_cash_flow",
    "income_tax",
    "pretax_income",
    "dividends_paid",
)


def ratio(numerator, denominator, scale=1):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return scale * numerator / denominator


def total(*values):
    return sum(values) if all(value is not None for value in values) else None


def growth(current, prior):
    relative = ratio(current, prior)
    return 100 * (relative - 1) if relative is not None else None


def cash_and_short_investments(metrics):
    return total(metrics.get("cash"), metrics.get("short_term_investments"))


def capital(metrics):
    cash = cash_and_short_investments(metrics)
    funding = total(metrics.get("debt"), metrics.get("equity"))
    return funding - cash if funding is not None and cash is not None else None


def profitability(metrics, ttm, previous):
    operating_income = ttm.get("operating_income")
    tax = ratio(ttm.get("income_tax"), ttm.get("pretax_income"))
    nopat = (
        operating_income * (1 - tax)
        if operating_income is not None and tax is not None and 0 <= tax <= 1
        else None
    )
    net = ttm.get("net_income")
    average_assets = total(metrics.get("assets"), previous.get("assets"))
    average_equity = total(metrics.get("equity"), previous.get("equity"))
    average_capital = total(capital(metrics), capital(previous))
    return dict(
        gross_margin=ratio(metrics.get("gross_profit"), metrics.get("revenue"), 100),
        operating_margin=ratio(
            metrics.get("operating_income"), metrics.get("revenue"), 100
        ),
        net_margin=ratio(metrics.get("net_income"), metrics.get("revenue"), 100),
        roe=ratio(net, average_equity, 200),
        roa=ratio(net, average_assets, 200),
        roic=ratio(nopat, average_capital, 200),
    )


def trailing_quarters(quarters, key):
    year, quarter = key
    return [
        quarters.get(
            (year, quarter - ago) if quarter > ago else (year - 1, quarter - ago + 4)
        )
        for ago in range(4)
    ]


def eps_growth(row, previous, actions):
    if not previous or actions is None:
        return None
    cutoff = date.fromisoformat(statement_available(row))
    splits = splits_by_date(actions, cutoff)
    return growth(
        statement_units(row, "eps", cutoff, splits),
        statement_units(previous, "eps", cutoff, splits),
    )


def statement_available(row):
    return row.get("available_on") or row["filed"]


def valuation_terms(period, ttm, cap):
    """Numerator and denominator of each multiple."""
    metrics = period["metrics"]
    debt_and_cap = total(metrics.get("debt"), cap)
    cash = cash_and_short_investments(metrics)
    ev = debt_and_cap - cash if debt_and_cap is not None and cash is not None else None
    ebitda = total(ttm.get("operating_income"), ttm.get("depreciation"))
    return dict(
        pe=(cap, ttm.get("net_income")),
        ps=(cap, ttm.get("revenue")),
        pb=(cap, metrics.get("equity")),
        ev_ebitda=(ev, ebitda),
        fcf_yield=(ttm.get("free_cash_flow"), cap),
        dividends_to_cap=(ttm.get("dividends_paid"), cap),
    )


def valuation(period, ttm, bar, provider, actions, *, current=False):
    price_date = date.fromisoformat(bar["date"])
    splits = splits_by_date(actions, price_date)
    price, shares, cap = valuation_inputs(period, bar, splits)
    terms = valuation_terms(period, ttm, cap)
    ev, ebitda = terms["ev_ebitda"]
    dividends = (
        dividend_total(actions, splits, price_date) if price is not None else None
    )
    return dict(
        **({"shares": shares} if current else {}),
        price=price,
        price_date=bar["date"],
        price_source=provider,
        market_cap=cap,
        pe=ratio(*terms["pe"]),
        ps=ratio(*terms["ps"]),
        pb=ratio(*terms["pb"]),
        ev_ebitda=ratio(ev, ebitda) if ev is not None and ev > 0 else None,
        fcf_yield=ratio(*terms["fcf_yield"], 100),
        dividend_yield=ratio(dividends, price, 100),
        dividends_to_cap=ratio(*terms["dividends_to_cap"], 100),
    )


def next_earnings(profile, periods, today, *, issuer=None):
    issuer = issuer or {}
    for confirmed in (issuer.get("upcoming"), profile.get("next_earnings")):
        if confirmed and confirmed["date"] >= today.isoformat():
            return dict(confirmed, status="confirmed")
    if not periods:
        return None
    latest = periods[-1]
    quarter = latest["quarter"] % 4 + 1
    date_basis = latest.get("end") or latest.get("announced")
    if not date_basis:
        return None
    target = date.fromisoformat(date_basis) + timedelta(
        days=125 if latest.get("end") else 90
    )
    candidates = []
    for row in reversed(periods):
        if row["quarter"] != quarter:
            continue
        observed = issuer.get("releases", {}).get(row.get("end"), {}).get("date")
        observed = observed or row.get("announced")
        if observed:
            observed = date.fromisoformat(observed)
            years = round((target - observed).days / 365.25)
            candidates.append(observed + timedelta(days=round(365.25 * years)))
        if len(candidates) == 3:
            break
    if len(candidates) >= 2:
        start, end = (
            min(candidates) - timedelta(days=3),
            max(candidates) + timedelta(days=3),
        )
        if today <= end <= today + timedelta(days=150):
            return dict(status="projected", start=str(start), end=str(end))
    return None


def statement_index(periods):
    annual_by_end = {row["end"]: row for row in periods if row["frequency"] == "annual"}
    quarterly = {
        (row["fiscal_year"], row["quarter"]): row
        for row in periods
        if row["frequency"] == "quarterly"
    }
    return annual_by_end, quarterly


def latest_statement(periods):
    return max(periods, key=lambda row: (row["end"], row["frequency"] == "annual"))


def trailing_results(row, annual_by_end, quarterly):
    """Trailing 12 months ending with a statement, and the date its last input was filed."""
    year = annual_by_end.get(row["end"])
    if year:
        return year["metrics"], statement_available(year)
    trailing = trailing_quarters(quarterly, (row["fiscal_year"], row["quarter"]))
    if not all(trailing):
        return {}, statement_available(row)
    ttm = {
        field: total(*(quarter["metrics"].get(field) for quarter in trailing))
        for field in TTM_FIELDS
    }
    if ttm["net_income"] is None:
        ttm["profit_including_minorities"] = total(
            *(
                quarter["metrics"].get(
                    "net_income", quarter["metrics"].get("profit_including_minorities")
                )
                for quarter in trailing
            )
        )
    return ttm, max(map(statement_available, trailing))


def add_metrics(periods, actions, *, quote=None):
    if not periods:
        return {}
    annual_by_end, quarterly = statement_index(periods)
    annual = {row["fiscal_year"]: row for row in annual_by_end.values()}
    latest = latest_statement(periods)
    current = {}
    for row in periods:
        fiscal_year, quarter = row["fiscal_year"], row["quarter"]
        prev = (
            annual.get(fiscal_year - 1)
            if quarter is None
            else quarterly.get((fiscal_year - 1, quarter))
        )
        ttm, ttm_available_on = trailing_results(row, annual_by_end, quarterly)
        metrics = row["metrics"]
        previous = prev["metrics"] if prev else {}
        metrics.update(profitability(metrics, ttm, previous))
        metrics.update(
            current_ratio=ratio(
                metrics.get("current_assets"), metrics.get("current_liabilities")
            ),
            debt_to_equity=ratio(metrics.get("debt"), metrics.get("equity")),
            dividend_payout=ratio(
                metrics.get("dividends_paid"), metrics.get("net_income"), 100
            ),
        )
        metrics["revenue_growth"] = growth(
            metrics.get("revenue"), previous.get("revenue")
        )
        metrics["earnings_growth"] = growth(
            metrics.get("net_income"), previous.get("net_income")
        )
        metrics["eps_growth"] = eps_growth(row, prev, actions)
        if row is latest:
            current = {
                key: value
                for key, value in metrics.items()
                if key
                in (
                    "shares",
                    "roe",
                    "roa",
                    "roic",
                    "gross_margin",
                    "operating_margin",
                    "net_margin",
                    "eps_growth",
                    "revenue_growth",
                    "earnings_growth",
                )
            }

            # A filing dated the same day as the close may have appeared after it.
            if quote and quote["date"] > statement_available(row):
                known = ttm if quote["date"] > ttm_available_on else {}
                current.update(
                    valuation(
                        row, known, quote, quote["provider"], actions, current=True
                    )
                )
            current["period_end"] = row["end"]
    return current


def period_at(details, as_of=None):
    """Select a current statement or a date-level vintage from SEC evidence."""
    return statement_at(json.loads(details), as_of)


def statement_at(row, as_of=None):
    row = dict(row)
    vintages = row.pop("vintages", [])
    if as_of is None:
        if vintages and vintages[-1]["metrics"] is None:
            return None
        period = dict(row, available_on=row.get("available_on"))
        versions = vintages
    else:
        versions = [version for version in vintages if version["available_on"] <= as_of]
        if not versions or versions[-1]["metrics"] is None:
            return None
        period = dict(
            {
                field: row[field]
                for field in ("frequency", "end", "form", "filed", "accession")
            },
            **versions[-1],
        )
    period.pop("amendments", None)
    period["metrics"] = dict(period["metrics"])
    for field in ("shares", "eps"):
        value = period["metrics"].get(field)
        if value is not None:
            # Keep the first date of the current numeric observation. Repeating an
            # unchanged fact in a later vintage supplies no evidence of rebasing.
            first_seen = period.get("available_on")
            for version in reversed(versions):
                if (version["metrics"] or {}).get(field) != value:
                    break
                first_seen = version["available_on"]
            period.setdefault(f"{field}_available_on", first_seen)
            original = None
            for version in versions:
                if version["metrics"] is None:
                    original = None
                elif (
                    original is None
                    and (value := version["metrics"].get(field)) is not None
                ):
                    original = dict(value=value, available_on=version["available_on"])
            if original is not None:
                period[f"original_{field}"] = original
    return period


def read_actions(con, instrument_id=None):
    """Issuer actions, or the split intervals proved by prices where there are none."""
    where = "" if instrument_id is None else "WHERE instrument_id = ?"
    rows = con.execute(
        f"""
        SELECT instrument_id, kind, action_date, details FROM equity_company_actions
        {where} ORDER BY action_date, kind, action_type
        """,
        [] if instrument_id is None else [instrument_id],
    ).fetchall()
    result = {}
    for key, kind, effective_or_payment, details in rows:
        action = dict(
            json.loads(details), kind=kind, date=effective_or_payment.isoformat()
        )
        result.setdefault(key, []).append(action_details(action))
    return read_split_evidence(con, instrument_id) | result


def read_statements(con, instrument_id):
    """Every stored period with its dated vintages."""
    return [
        json.loads(details)
        for (details,) in con.execute(
            """
            SELECT details FROM equity_company_periods
            WHERE instrument_id = ? ORDER BY period_end, frequency
            """,
            [instrument_id],
        ).fetchall()
    ]


def periods_at(statements, as_of=None):
    return [
        period for row in statements if (period := statement_at(row, as_of)) is not None
    ]

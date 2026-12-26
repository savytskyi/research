"""Company multiples at past closes, using only SEC statements public by each close.

A daily ratio values one session. A filing valuation is the daily ratio at the first
close after a periodic report, so both views share one calculation.
"""

from bisect import bisect_left, bisect_right
from datetime import date, timedelta

from .fundamentals import (
    latest_statement,
    periods_at,
    statement_index,
    trailing_results,
    valuation,
    valuation_terms,
)
from .valuation_basis import session_bar, splits_by_date, usable_on

RATIOS = ("pe", "ps", "pb", "ev_ebitda", "fcf_yield", "dividend_yield")
VALUES = ("price", "market_cap", *RATIOS)
FILING_CLOSE_GAP = timedelta(days=7)
# A 10-K can follow its quarter end by about 180 days including the next quarter.
# An older statement means a later report is missing from SEC Company Facts.
MAX_STATEMENT_AGE = timedelta(days=200)


def company_limit(profile, actions, bars):
    """Why no historical ratio can be calculated for this company, if so."""
    if profile.get("share_class_count", 1) != 1:
        return "multiple_share_classes"
    if actions is None:
        return "split_history_unavailable"
    if not bars:
        return "price_history_unavailable"
    return None


class ValuationHistory:
    def __init__(self, statements, actions, provider):
        self.statements = statements
        self.actions = actions
        self.provider = provider
        self.splits = splits_by_date(actions)
        filed = {
            version["available_on"]: version.get("accepted_at")
            for row in statements
            for version in row.get("vintages", ())
        }
        timeline = sorted(
            (usable_on(day, accepted).isoformat(), day)
            for day, accepted in filed.items()
        )
        self.usable = [usable for usable, _ in timeline]
        self.filed = [day for _, day in timeline]
        self.known = {}

    def statement(self, index):
        """The latest report and its trailing results after one filing day."""
        if index not in self.known:
            periods = periods_at(self.statements, self.filed[index])
            if periods:
                row = latest_statement(periods)
                row["usable_on"] = usable_on(
                    row["available_on"], row.get("accepted_at")
                ).isoformat()
                ttm, _ = trailing_results(row, *statement_index(periods))
                self.known[index] = row, ttm
            else:
                self.known[index] = None
        return self.known[index]

    def at(self, bar):
        index = bisect_right(self.usable, bar["date"]) - 1
        known = self.statement(index) if index >= 0 else None
        point = dict(date=bar["date"], **dict.fromkeys(VALUES))
        if known is None:
            return dict(point, reasons=dict.fromkeys(VALUES, "no_public_statement"))
        row, ttm = known
        point.update(period_end=row["end"], statement_available_on=row["available_on"])
        age = date.fromisoformat(bar["date"]) - date.fromisoformat(row["end"])
        if age > MAX_STATEMENT_AGE:
            return dict(point, reasons=dict.fromkeys(VALUES, "statement_outdated"))
        result = valuation(
            row, ttm, session_bar(bar, self.splits), self.provider, self.actions
        )
        point.update((key, result[key]) for key in VALUES)
        return dict(point, reasons=missing_reasons(point, row, ttm))

    def after_filing(self, row, bars):
        """The first close that could reflect a period's original report."""
        first = next(iter(row.get("vintages", ())), {}).get("available_on")
        if first != row["filed"]:
            return dict(reason="original_values_unavailable")
        usable = self.usable[self.filed.index(first)]
        index = bisect_left(bars, usable, key=lambda bar: bar["date"])
        if index == len(bars) or (
            date.fromisoformat(bars[index]["date"]) - date.fromisoformat(usable)
            > FILING_CLOSE_GAP
        ):
            return dict(reason="price_history_unavailable")
        point = self.at(bars[index])
        if point.get("period_end") != row["end"]:
            return dict(reason="later_statement_already_public")
        return point


def missing_reasons(point, row, ttm):
    reasons = {}
    if point["price"] is None:
        reasons["price"] = "split_basis_unverified"
    if point["market_cap"] is None:
        reasons["market_cap"] = (
            "shares_not_reported"
            if row["metrics"].get("shares") is None
            else "split_basis_unverified"
        )
    for key, inputs in valuation_terms(row, ttm, point["market_cap"]).items():
        if key not in RATIOS or point[key] is not None:
            continue
        if "market_cap" in reasons:
            reasons[key] = reasons["market_cap"]
        elif None not in inputs:
            reasons[key] = "not_positive"
        elif key == "pe" and ttm.get("profit_including_minorities") is not None:
            reasons[key] = "minority_interest_unresolved"
        elif not ttm and key != "pb":
            reasons[key] = "trailing_year_incomplete"
        else:
            reasons[key] = "input_not_reported"
    if point["dividend_yield"] is None:
        reasons["dividend_yield"] = "dividend_history_unverified"
    return reasons


def filing_valuations(profile, statements, actions, series, bars):
    """Map each period to its valuation at the first close after its original filing."""
    reason = company_limit(profile, actions, bars)
    if reason:
        return {
            (row["frequency"], row["end"]): dict(reason=reason) for row in statements
        }
    history = ValuationHistory(statements, actions, series["provider"])
    return {
        (row["frequency"], row["end"]): history.after_filing(row, bars)
        for row in statements
    }


def daily_valuations(profile, statements, actions, series, bars):
    reason = company_limit(profile, actions, bars)
    points = []
    if not reason:
        history = ValuationHistory(statements, actions, series["provider"])
        points = [history.at(bar) for bar in bars]
    return dict(
        reason=reason,
        currency=profile.get("currency"),
        price_source=series["provider"] if series else None,
        points=points,
    )

"""Strict CL outcomes use listed identities and same-contract marks witnessed by each UTC evaluation.
Missing sessions remain in the exchange calendar. Neither archival ranks nor spot fill gaps.
"""

from datetime import date, timedelta
import math

from backend.analytics.quantlab import data
from backend.analytics.quantlab.dated_prices import usable_close
from backend.markets.pricing import clprices
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION, sessions

from .engine import eval_instant


def capture(root, start, end):
    prices = data.futures(root, "CL", dated=True).through(end)
    # Include the trailing risk and regime windows. Never move an entry past
    # a missing session to the first later day with a witnessed settlement.
    days = sessions(str(date.fromisoformat(start) - timedelta(days=420)), end)
    rows = []
    held = previous = None
    for day in days:
        cutoff = eval_instant(day) + timedelta(microseconds=1)
        incoming, mark, outgoing, change, _ = prices.settlement(
            day, cutoff, held, previous
        )
        rows.append(
            dict(
                day=day,
                contract=incoming,
                price=mark,
                log_return=change,
                usd=outgoing - previous if change is not None else None,
            )
        )
        held, previous = incoming, mark
    return dict(end=end, roll_version=LISTED_ROLL_VERSION, rows=rows)


class VerifiedCL(clprices.ContinuousCL):
    """Use the continuous series path and audit helpers on frozen daily observations."""

    def __init__(self, evidence, end):
        if (
            not evidence
            or evidence["end"] != end
            or evidence["roll_version"] != LISTED_ROLL_VERSION
        ):
            raise ValueError(
                "Missing or incompatible verified CL inputs. Rebuild the research run."
            )
        self.evidence = evidence
        rows = evidence["rows"]
        self.days = [r["day"] for r in rows]
        self.contract = [
            str(r["contract"]) if r["contract"] is not None else None for r in rows
        ]
        self.prices = [r["price"] for r in rows]
        self.usd = [r["usd"] for r in rows]
        self.log_returns = [r["log_return"] for r in rows]
        self.returns = [
            math.expm1(r) if r is not None else None for r in self.log_returns
        ]
        self.roll_days = clprices.ROLL_DAYS
        self.held = self.last_trade = self.sessions_to_last_trade = [None] * len(rows)
        self.ranks = {1: {}, 2: {}, 3: {}}
        self.stale = {}
        self.expiries = []
        self.verification = clprices.verify_calendar(self.ranks, [])
        self.spread_verification = clprices.verify_calendar_spreads(self.ranks, [])

    def next_session_after(self, day):
        i = super().next_session_after(day)
        return i if i is not None and usable_close(self.prices[i]) else None

    def describe(self):
        valid = [
            day for day, price in zip(self.days, self.prices) if usable_close(price)
        ]
        return dict(
            super().describe(),
            source="IBKR verified CL daily bars",
            first=valid[0] if valid else None,
            last=valid[-1] if valid else None,
            method=__doc__,
            roll_version=self.evidence["roll_version"],
            limitation="Only verified daily marks by 23:59:59 UTC. Unverified OVX and curve regimes are omitted.",
        )

    def audit(self):
        return None

"""Daily CL log returns for the momentum features, from the existing roll-adjusted research bases.

Bases, in order of preference for each session (no price levels are spliced; only same-contract daily returns are
chained, so rolls never create jumps):

  cl_eia   trading_signals.clprices.ContinuousCL: EIA archival CL contract ranks, roll 5 sessions before last trade,
           1983 – 2024-04-05 (EIA discontinued the series)
  cl_ibkr  IBKR listed CL daily bars and identities known by each New York session end
  spot     EIA Cushing WTI spot (RWTC) day-over-day log return, only on sessions where neither CL basis has a return:
           the 2024-04-08 – 2024-10-15 gap between the two CL bases, and sessions after the last CL bar

The spot return is a substitute (clprices_ibkr validates median |CL − spot| daily return difference at about 0.1 %, but
with single-day outliers), so every session carries its basis and every weekly estimate reports how many of the
sessions in its feature window were spot-based.
"""

import math
from pathlib import Path

from backend.storage.path_io import read_data_rows

SPOT = "data/clean/eia/pricing_wti_spot.csv"
IBKR_DB = "data/options/options.sqlite3"  # legacy SQLite path; IBKR bars now live in the storage 'ibkr' database


class DailyReturns:
    """Sorted sessions, each with the log return from the previous session (None = unknown) and its basis."""

    def __init__(self, sessions, log_returns, bases):
        if not (len(sessions) == len(log_returns) == len(bases)):
            raise ValueError("sessions, returns and bases must have the same length")
        if any(b >= a for a, b in zip(sessions[1:], sessions)):
            raise ValueError("sessions must be strictly increasing")
        self.sessions, self.log_returns, self.bases = (
            list(sessions),
            list(log_returns),
            list(bases),
        )
        self.index = {d: i for i, d in enumerate(self.sessions)}

    def __len__(self):
        return len(self.sessions)

    def session_on_or_before(self, day, max_lag_days=None):
        """Index of the last session on or before ``day`` (ISO), within ``max_lag_days`` calendar days, else None."""
        from bisect import bisect_right
        from datetime import date

        i = bisect_right(self.sessions, day) - 1
        if i < 0:
            return None
        if (
            max_lag_days is not None
            and (date.fromisoformat(day) - date.fromisoformat(self.sessions[i])).days
            > max_lag_days
        ):
            return None
        return i

    def window_complete(self, i, n):
        """True when the ``n`` returns ending at index ``i`` all exist."""
        return i - n + 1 >= 1 and all(
            r is not None for r in self.log_returns[i - n + 1 : i + 1]
        )

    def cumulative(self, i, n):
        """Sum of the ``n`` log returns ending at ``i`` (inclusive), or None if incomplete."""
        return (
            sum(self.log_returns[i - n + 1 : i + 1])
            if self.window_complete(i, n)
            else None
        )

    def sd(self, i, n):
        """Sample sd of the ``n`` daily log returns ending at ``i``, or None if incomplete."""
        if not self.window_complete(i, n):
            return None
        w = self.log_returns[i - n + 1 : i + 1]
        m = sum(w) / n
        return math.sqrt(sum((x - m) ** 2 for x in w) / (n - 1))

    def spot_count(self, i, n):
        return sum(1 for b in self.bases[max(1, i - n + 1) : i + 1] if b == "spot")


def combine(primary, spot, fill):
    """Merge per-session CL returns (``{session: (log_return, basis)}``) with spot returns (``{session: log_return}``).

    Spot fills only sessions inside ``fill``, a list of (after, before) ISO bounds (exclusive; None = open), which are the
    stretches no CL basis covers. Inside a CL span a session the CL file lacks is never filled from spot: the next CL
    return already spans that day, so a spot return there would count the move twice."""

    def fillable(d):
        return any((a is None or d > a) and (b is None or d < b) for a, b in fill)

    merged = dict(primary)
    for d, r in spot.items():
        if d not in merged and fillable(d):
            merged[d] = (r, "spot")
    days = sorted(merged)
    return DailyReturns(
        days, [merged[d][0] for d in days], [merged[d][1] for d in days]
    )


def spot_log_returns(prices):
    """{session: log return vs the previous stored session}; None where either price is not positive."""
    out, prev = {}, None
    for d in sorted(prices):
        p = prices[d]
        if prev is not None:
            p0 = prices[prev]
            out[d] = math.log(p / p0) if p0 > 0 and p > 0 else None
        prev = d
    return out


def load_spot(root):
    out = {}
    path = Path(root) / SPOT
    for r in read_data_rows(path):
        try:
            v = float(r["value"])
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            out[r["period"][:10]] = v
    return out


def load(root, db_path=None, since="2004-01-01"):
    """(DailyReturns, coverage) from the stored bases. Missing IBKR history is reported, never an error."""
    from backend.markets.pricing.clprices import ContinuousCL

    root = Path(root)
    primary, coverage = {}, {}
    eia = ContinuousCL(root)
    n = 0
    for d, r in zip(eia.days, eia.log_returns):
        if (
            d >= since
        ):  # a missing CL return stays missing (its windows are incomplete), never spot-filled
            primary[d] = (r, "cl_eia")
            n += r is not None
    coverage["cl_eia"] = dict(
        first=next((d for d in eia.days if d >= since), None), last=eia.last, sessions=n
    )
    # db_path: the application root or a legacy backend.markets.options.sqlite3 path under it (clprices_ibkr.storage_root).
    from backend.markets.pricing.clprices_ibkr import bars_available

    db = Path(db_path) if db_path else root
    coverage["cl_ibkr"] = dict(first=None, last=None, sessions=0)
    if bars_available(db):
        try:
            from backend.storage.path_io import storage_root
            from backend.analytics.quantlab.data import listed_futures

            dated = listed_futures(storage_root(db), "CL", dated=True)
            if dated.sessions:
                ib = dated.as_traded(dated.sessions[-1])
                got = [
                    (d, float(r) if math.isfinite(r) else None)
                    for d, r in zip(ib.sessions, ib.trade_ret, strict=True)
                    if d > eia.last
                ]
                valid = [d for d, r in got if r is not None]
                if valid:  # the span runs from the first to the last return; missing returns inside it stay missing
                    for d, r in got:
                        if valid[0] <= d <= valid[-1]:
                            primary[d] = (r, "cl_ibkr")
                    coverage["cl_ibkr"] = dict(
                        first=valid[0], last=valid[-1], sessions=len(valid)
                    )
        except Exception as error:  # an unreadable options store leaves the IBKR basis missing, with the reason
            coverage["cl_ibkr"]["error"] = str(error)
    spot = {d: r for d, r in spot_log_returns(load_spot(root)).items() if d >= since}
    ib = coverage["cl_ibkr"]
    fill = (
        [(eia.last, ib["first"]), (ib["last"], None)]
        if ib["first"]
        else [(eia.last, None)]
    )
    series = combine(primary, spot, fill)
    used = [d for d, b in zip(series.sessions, series.bases) if b == "spot"]
    coverage["spot"] = dict(
        first=used[0] if used else None,
        last=used[-1] if used else None,
        sessions=len(used),
        gap_sessions=sum(
            1 for d in used if d <= (coverage["cl_ibkr"]["first"] or "9999")
        ),
        tail_sessions=sum(
            1
            for d in used
            if coverage["cl_ibkr"]["last"] and d > coverage["cl_ibkr"]["last"]
        ),
    )
    return series, coverage

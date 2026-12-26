"""Inputs for the positioning predictability study: COT reports with point-in-time availability, and CL prices.

COT (current stored vintage; first-release values are not archived):
  wti    data/clean/cftc/cl_nymex.csv   NYMEX WTI futures-only disaggregated report, 2006-06 onward
  brent  data/clean/cftc/brent_ice.csv  ICE Futures Europe Brent futures-only COT, 2011-01 onward
Categories: pmpu (producer/merchant/processor/user), sd (swap dealers), mm (managed money), oth (other reportables).
Net = long - short; spread positions are excluded (they are balanced by construction).

Availability (when a report could first be acted on):
  * From the December 2026 transition, scheduled weekly finals use the later of the calendar and capture day.
  * Previously CFTC released at 15:30 New York on the Friday after the Tuesday position date, after the 14:30 CL settlement.
  * A US federal holiday (or an extra federal closure) between the Monday before the position date and that Friday
    postpones the release; the rule used here moves it to the next business day after the Friday (Monday, or Tuesday
    after a Monday holiday). CFTC has usually released on the Monday in such weeks; when it released earlier, this rule
    is late, which only costs information and can never introduce look-ahead.
  * The 2013, 2018-19 and 2025 shutdown catch-ups (common.cot.CFTC_DELAYS) apply to CFTC reports.
  * In legacy reconstructed history ICE Brent reports are not delayed by US shutdowns. ICE publishes them in the same weekly cycle; this study treats
    each as available one business day after the CFTC-rule day (conservative, unverified per week).
A report becomes a decision only if no newer report of the same market is available the same day (a shutdown backlog
published at once counts once, as its newest report).

Prices: the existing roll-adjusted research bases (no spliced levels; every daily return compares one contract):
  cl_eia   trading_signals.clprices.ContinuousCL, EIA CL contract ranks 1-3, to 2024-04-05
  cl_ibkr  trading_signals.clprices_ibkr.IbkrContinuousCL, IBKR daily bars of listed CL contracts, 2024-10-16 onward
Both hold contract 1 until the close 5 sessions before its last trade day, then contract 2.
Tradable outcome returns come only from these two bases. The 2024-04-08 - 2024-10-15 gap has only Cushing spot (RWTC):
spot fills *information* features (momentum, volatility) there, because spot was public, but never an outcome return.
"""

from datetime import date, timedelta
from backend.common.cot import CFTC_DELAYS, START, final, scheduled, evidence_day
from backend.common.federal_calendar import is_holiday
import math
from pathlib import Path

import numpy as np

from backend.storage.path_io import read_data_rows, read_dataset_csv
from backend.common.common import finite_float

COT = dict(wti="data/clean/cftc/cl_nymex.csv", brent="data/clean/cftc/brent_ice.csv")
CATEGORIES = dict(
    pmpu="producer_merchant",
    sd="swap_dealer",
    mm="managed_money",
    oth="other_reportable",
)
CATEGORY_LABELS = dict(
    pmpu="Producers/Merchants/Processors/Users",
    sd="Swap Dealers",
    mm="Managed Money",
    oth="Other Reportables",
)
MARKET_LABELS = dict(wti="NYMEX WTI", brent="ICE Brent")
SPOT = "data/clean/eia/pricing_wti_spot.csv"
IBKR_DB = "data/options/options.sqlite3"  # legacy SQLite path; IBKR bars now live in the storage 'ibkr' database
# Federal closures outside the standard holiday list (executive orders and national days of mourning).
EXTRA_FEDERAL_CLOSURES = {
    "2007-01-02",
    "2012-10-29",
    "2012-10-30",
    "2012-12-24",
    "2014-12-26",
    "2015-12-24",
    "2018-12-05",
    "2018-12-24",
    "2019-12-24",
    "2020-12-24",
    "2024-12-24",
    "2025-01-09",
    "2025-12-24",
    "2025-12-26",
}


# Calendar -------------------------------------------------------------------------------------------------------------
def is_federal_business_day(d):
    return (
        d.weekday() < 5
        and not is_holiday(d)
        and d.isoformat() not in EXTRA_FEDERAL_CLOSURES
    )


def next_business_day(d):
    d += timedelta(days=1)
    while not is_federal_business_day(d):
        d += timedelta(days=1)
    return d


def cftc_release(position_date):
    """(release day ISO, holiday-shifted?) for a Tuesday position date under the conservative rule above."""
    t = date.fromisoformat(position_date)
    if t >= START:
        release = scheduled(t).date()
        return release.isoformat(), (release - t).days != 2
    friday = t + timedelta(days=(4 - t.weekday()) % 7)
    monday = friday - timedelta(days=4)
    week = [monday + timedelta(days=k) for k in range(5)]
    if all(is_federal_business_day(d) for d in week):
        return friday.isoformat(), False
    return next_business_day(friday).isoformat(), True


def availability(market, position_date):
    """(available day ISO, note or None) for one report."""
    if position_date >= START.isoformat():
        return scheduled(
            date.fromisoformat(position_date), market == "brent"
        ).date().isoformat(), "Publisher calendar, subject to collection evidence"
    release, shifted = cftc_release(position_date)
    note = "holiday week: release moved to the next business day" if shifted else None
    if market == "brent":
        return next_business_day(
            date.fromisoformat(release)
        ).isoformat(), "ICE: one business day after the CFTC-rule day" + (
            "; holiday week" if shifted else ""
        )
    for d in CFTC_DELAYS:
        if d["observed"][0] <= position_date <= d["observed"][1]:
            return max(d["available"], release), d["note"]
    return release, note


# COT ------------------------------------------------------------------------------------------------------------------
def load_cot(root, market):
    """Sorted report dicts: date, available, note, oi and per category long/short (contracts)."""
    path = Path(root) / COT[market]
    rows = []
    for r in read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict(
        "records"
    ):
        if not final(r["observation_date"], market == "brent"):
            continue
        unit = (r.get("unit") or "").upper()
        if "1,000 BARRELS" not in unit:
            raise ValueError(
                f"{market} {r['observation_date']}: contract unit {unit!r} is not 1,000 barrels"
            )
        row = dict(date=r["observation_date"], oi=finite_float(r.get("open_interest")))
        ok = row["oi"] is not None and row["oi"] > 0
        for c, col in CATEGORIES.items():
            lo, sh = (
                finite_float(r.get(f"{col}_long")),
                finite_float(r.get(f"{col}_short")),
            )
            ok = ok and lo is not None and sh is not None
            row[c] = (lo, sh)
        if ok:
            row["available"], row["note"] = availability(market, row["date"])
            row["available"] = max(
                row["available"], evidence_day(r), r.get("release_date") or ""
            )
            if row["available"] != "9999-12-31":
                rows.append(row)
    rows.sort(key=lambda r: r["date"])
    # A late correction or backfill after a newer decision cannot enter its
    # trailing statistics. Exclude overtaken editions in this single-vintage study.
    earliest = "9999-12-31"
    ordered = []
    for r in reversed(rows):
        if r["available"] <= earliest:
            ordered.append(r)
            earliest = r["available"]
    rows = ordered[::-1]
    # A report published together with a newer one (shutdown backlog) is not a separate decision.
    for i, r in enumerate(rows):
        r["decision"] = not any(
            q["available"] <= r["available"] for q in rows[i + 1 : i + 30]
        )
    return rows


# Prices ---------------------------------------------------------------------------------------------------------------
class Prices:
    """Daily CL series on one session calendar.

    trade_ret  log return of the held contract (cl_eia / cl_ibkr only), NaN where unknown -> outcome windows
    info_ret   trade_ret, with Cushing spot filling the gap between the two CL bases (features only)
    price      settlement/close of the held contract (for converting tick costs into returns)
    roll       True when the held contract at this close differs from the previous close (a roll trade)
    term       (P_k - P_k+1) / P_k for held rank k: positive = backwardation; NaN where ranks are missing
    basis      'cl_eia' | 'cl_ibkr' | 'spot' | 'none'
    """

    def __init__(self, sessions, trade_ret, info_ret, price, roll, term, basis):
        self.sessions = list(sessions)
        self.trade_ret, self.info_ret = (
            np.asarray(trade_ret, float),
            np.asarray(info_ret, float),
        )
        self.price, self.roll, self.term = (
            np.asarray(price, float),
            np.asarray(roll, bool),
            np.asarray(term, float),
        )
        self.basis = list(basis)
        self.index = {d: i for i, d in enumerate(self.sessions)}
        # Cumulative tradable log return with NaN propagation handled by window checks.
        self.cum_trade = np.concatenate(
            [
                [0.0],
                np.cumsum(
                    np.where(np.isfinite(self.trade_ret[1:]), self.trade_ret[1:], 0.0)
                ),
            ]
        )
        bad = (~np.isfinite(self.trade_ret)).astype(int)
        bad[:1] = 0
        self.bad_cum = np.cumsum(bad)

    def first_after(self, day):
        """Index of the first session strictly after ``day``, or None."""
        from bisect import bisect_right

        i = bisect_right(self.sessions, day)
        return i if i < len(self.sessions) else None

    def last_on_or_before(self, day):
        from bisect import bisect_right

        i = bisect_right(self.sessions, day) - 1
        return i if i >= 0 else None

    def window_ok(self, e, h):
        """All tradable returns of sessions e+1 .. e+h exist."""
        return (
            0 <= e < e + h < len(self.sessions)
            and self.bad_cum[e + h] == self.bad_cum[e]
        )

    def forward(self, e, h):
        """(log return, min path, max path) from the close of session e to the close of e+h, or None."""
        if e is None or not self.window_ok(e, h):
            return None
        path = self.cum_trade[e + 1 : e + h + 1] - self.cum_trade[e]
        return float(path[-1]), float(min(0.0, path.min())), float(max(0.0, path.max()))

    def info_window(self, i, n):
        w = self.info_ret[i - n + 1 : i + 1]
        if i - n + 1 < 1 or np.isnan(w).any():
            return None
        return w


def _held_series(cl, days):
    """(log returns, price, roll, term) of a ContinuousCL-like object on its own days."""
    lr = np.array([np.nan if r is None else r for r in cl.log_returns], float)
    price = np.array([np.nan if p is None else p for p in cl.prices], float)
    roll = np.zeros(len(days), bool)
    term = np.full(len(days), np.nan)
    for i, d in enumerate(days):
        if (
            i
            and cl.contract[i] is not None
            and cl.contract[i - 1] is not None
            and cl.contract[i] != cl.contract[i - 1]
        ):
            roll[i] = True
        k = cl.held[i]
        if k is not None and k + 1 in cl.ranks:
            a, b = cl.ranks[k].get(d), cl.ranks[k + 1].get(d)
            if a is not None and b is not None and a > 0 and b > 0:
                term[i] = (a - b) / a
    return lr, price, roll, term


def load_spot(root):
    out = {}
    path = Path(root) / SPOT
    for r in read_data_rows(path):
        v = finite_float(r.get("value"))
        if v is not None and math.isfinite(v):
            out[r["period"][:10]] = v
    return out


def load_prices(root, since="2005-06-01", db_path=None):
    """(Prices, coverage) from the stored bases."""
    from backend.markets.pricing.clprices import ContinuousCL

    root = Path(root)
    eia = ContinuousCL(root)
    series = {}  # day -> (trade_ret, price, roll, term, basis)
    lr, price, roll, term = _held_series(eia, eia.days)
    for i, d in enumerate(eia.days):
        if d >= since:
            series[d] = (lr[i], price[i], roll[i], term[i], "cl_eia")
    coverage = dict(cl_eia=dict(first=since, last=eia.last))
    # db_path: the application root or a legacy backend.markets.options.sqlite3 path under it (clprices_ibkr.storage_root).
    from backend.markets.pricing.clprices_ibkr import (
        IbkrContinuousCL,
        bars_available,
        load_bars,
        sessions,
    )

    db = Path(db_path) if db_path else root
    ib_first = ib_last = None
    if bars_available(db):
        closes, contracts, _ = load_bars(db)
        if closes:
            first = min(min(v) for v in closes.values())
            last = max(max(v) for v in closes.values())
            ib = IbkrContinuousCL(closes, sessions(first, last), contracts)
            lr, price, roll, term = _held_series(ib, ib.days)
            valid = [d for d, r in zip(ib.days, lr) if d > eia.last and not np.isnan(r)]
            if valid:
                ib_first, ib_last = valid[0], valid[-1]
                for i, d in enumerate(ib.days):
                    if ib_first <= d <= ib_last:
                        series[d] = (lr[i], price[i], roll[i], term[i], "cl_ibkr")
    coverage["cl_ibkr"] = dict(first=ib_first, last=ib_last)
    spot = load_spot(root)
    spot_days = sorted(
        d for d in spot if d > eia.last and (ib_first is None or d < ib_first)
    )
    for d in spot_days:
        series.setdefault(d, (np.nan, np.nan, False, np.nan, "spot"))
    days = sorted(series)
    trade = np.array([series[d][0] for d in days], float)
    info = trade.copy()
    basis = [series[d][4] for d in days]
    # Spot fills information returns only in the gap, as same-day log changes of RWTC.
    prev = None
    for i, d in enumerate(days):
        if basis[i] == "spot":
            p, q = spot.get(d), spot.get(prev) if prev else None
            if p is not None and q is not None and p > 0 and q > 0:
                info[i] = math.log(p / q)
        prev = d if d in spot else prev
    # The first IBKR return starts at a settlement absent from the joined series.
    # Its endpoint can be used as an entry, but a position carried through the join has no tradable return.
    if ib_first is not None:
        i = days.index(ib_first)
        trade[i] = info[i] = np.nan
    if days:
        trade[0] = info[0] = np.nan
    coverage["spot_info_only"] = dict(
        first=spot_days[0] if spot_days else None,
        last=spot_days[-1] if spot_days else None,
        sessions=len(spot_days),
    )
    prices = Prices(
        days,
        trade,
        info,
        [series[d][1] for d in days],
        [series[d][2] for d in days],
        [series[d][3] for d in days],
        basis,
    )
    return prices, coverage

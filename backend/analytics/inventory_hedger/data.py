"""Inputs for the inventory-hedger study. Nothing is collected here: every series is already stored by another pipeline.

Inventories (EIA WPSR, weekly, week ending Friday):
  crude  data/clean/eia/us_commercial_crude_stocks_weekly.csv  WCESTUS1, US commercial crude excl. SPR, 1982-08 onward
  cush   data/clean/eia/cushing_crude_stocks_weekly.csv        W_EPC0_SAX_YCUOK_MBBL, Cushing OK, 2004-04 onward
  Release instant: the events database (inventory_intel.data.Events, 2010 onward, holiday shifts included). Earlier
  weeks use the Wednesday 10:30 ET rule plus one day (a holiday week released on Thursday), which is conservative.

CL curve (fixed-contract arithmetic; no constant-maturity interpolation, no spliced levels):
  EIA archival contract ranks 1-4 (trading_signals.clprices), to 2024-04-05
  IBKR listed-contract daily bars ranks 1-8 (trading_signals.clprices_ibkr), from the first session with a full curve
  Both use the existing roll rule: hold contract 1 until 5 sessions before its last trade, then contract 2. On each
  session the *held* contract k is the front leg and k+m-1 the back leg of the "CL1-CLm" spread, so the spread never
  includes a contract in its final five sessions.
  Spread level  s_m = (P_k - P_k+m-1) / P_k   (positive = backwardation; % of the front price)
  Spread return the same-contract change of (P_k - P_k+m-1) from one session to the next, divided by the previous
               front price: the P&L of long front / short back per barrel of front notional. A roll switches both legs
               at the close (like the outright series), so a holding window never spans different contracts.
  CL1-CL6 needs rank 6 and exists only in the IBKR span; it is described, not tested.

Brent - WTI: EIA daily spot assessments (RBRTE - RWTC), lagged 10 calendar days, because EIA publishes daily spot prices
with a delay of up to about a week. Listed BZ-CL history starts 2025-10, too short to test.

COT: positioning_research.data.load_cot (NYMEX WTI disaggregated, conservative release days, shutdown catch-ups).
"""

from backend.common.seasonal_dates import shift_year
from datetime import date, datetime, time, timedelta
from bisect import bisect_right
from pathlib import Path

import numpy as np

from backend.storage.path_io import read_data_rows
from backend.markets.pricing.clprices import (
    ContinuousCL,
    clean_ranks,
    business_days,
    last_trade_dates,
    EXPIRY_OVERRIDES,
    load_ranks,
)
from backend.markets.pricing.clprices_ibkr import (
    IbkrContinuousCL,
    sessions,
    load_bars,
    bars_available,
)
from backend.common.common import finite_float

INVENTORIES = dict(
    crude="data/clean/eia/us_commercial_crude_stocks_weekly.csv",
    cush="data/clean/eia/cushing_crude_stocks_weekly.csv",
)
INVENTORY_LABELS = dict(
    crude="US commercial crude (excl. SPR)", cush="Cushing, OK crude"
)
BRENT_SPOT = "data/clean/eia/pricing_brent_spot.csv"
WTI_SPOT = "data/clean/eia/pricing_wti_spot.csv"
IBKR_DB = "data/options/options.sqlite3"  # legacy SQLite path; IBKR bars now live in the storage 'ibkr' database
SPREADS = (2, 3, 6)  # CL1-CL2, CL1-CL3, CL1-CL6
SPOT_LAG_DAYS = 10


def read_series(path):
    """{period YYYY-MM-DD: value} from an EIA clean CSV (empty when the file is missing)."""
    out = {}
    for r in read_data_rows(path):
        v = finite_float(r.get("value"))
        if v is not None:
            out[r["period"][:10]] = v
    return out


# Inventories ----------------------------------------------------------------------------------------------------------
def wpsr_release_times(root):
    """(callable period -> release datetime (aware), number of periods covered by recorded events)."""
    from backend.analytics.inventory_intel.data import Events, parse_instant, NEW_YORK

    events = Events(root)
    recorded = set(events.release) if events.available else set()

    def release(period):
        if period in recorded:
            return parse_instant(events.released_at(period))
        d = date.fromisoformat(period) + timedelta(
            days=6
        )  # Wednesday rule + 1 day: Thursday 10:30 ET
        return datetime.combine(d, time(10, 30), NEW_YORK)

    return release, len(recorded)


def load_inventories(root):
    return {k: read_series(Path(root) / p) for k, p in INVENTORIES.items()}


def seasonal(values, years=5):
    """Point-in-time seasonal statistics per week, each using only the prior ``years`` years of the same series.

    For week ending d and year offset k = 1..years, the matched week is the stored week ending within +-3 days of the
    same calendar date k years earlier (EIA weeks all end on Friday, so exactly one matches). All ``years`` must exist.
      norm   mean level of the matched weeks          dev_pct  100 * (value / norm - 1)
      dchg   value - value 7 days earlier (exact)      surprise dchg - mean of the matched weeks' dchg (seasonal change)
    """
    periods = sorted(values)
    pdates = [date.fromisoformat(p) for p in periods]

    def match(d):
        i = bisect_right(pdates, d + timedelta(days=3)) - 1
        return periods[i] if i >= 0 and abs((pdates[i] - d).days) <= 3 else None

    def dchg(p):
        prev = (date.fromisoformat(p) - timedelta(days=7)).isoformat()
        return values[p] - values[prev] if prev in values else None

    out = {}
    for p in periods:
        d = date.fromisoformat(p)
        matches = [match(shift_year(d, k)) for k in range(1, years + 1)]
        row = dict(value=values[p], dchg=dchg(p))
        if all(matches):
            norm = float(np.mean([values[m] for m in matches]))
            row["norm"] = norm
            row["dev"] = values[p] - norm
            row["dev_pct"] = 100.0 * (values[p] / norm - 1) if norm > 0 else None
            past = [dchg(m) for m in matches]
            if row["dchg"] is not None and all(x is not None for x in past):
                row["surprise"] = row["dchg"] - float(np.mean(past))
        out[p] = row
    return out


# CL curve -------------------------------------------------------------------------------------------------------------
class EiaCurve(ContinuousCL):
    """ContinuousCL on EIA ranks 1-4 (rank 4 lets the held contract carry a CL1-CL3 back leg through the roll window)."""

    def __init__(self, root, roll_days=5):
        self.raw_ranks = load_ranks(root, ranks=(1, 2, 3, 4))
        self.ranks, self.stale = clean_ranks(self.raw_ranks)
        self.roll_days = roll_days
        self.days = sorted(self.ranks[1])
        self.business = business_days(self.days, self.stale)
        self.expiries = last_trade_dates(self.days, self.business, EXPIRY_OVERRIDES)
        self._build()


class IbkrCurve(IbkrContinuousCL):
    """IbkrContinuousCL with ranks 1-8 (same contract calendar and roll rule)."""

    def __init__(self, closes, days, contracts, n_ranks=8, roll_days=5):
        super().__init__(closes, days, contracts, roll_days, n_ranks=n_ranks)


def spread_series(cl, m):
    """{day: (level, usd, daily_ret)} of the held CL1-CLm spread on ``cl``'s sessions (values None when a leg is missing)."""
    days, c, held = cl.days, cl.ranks, cl.held
    expired = set(cl.expiries)
    out = {}
    for i, d in enumerate(days):
        k = held[i]
        level = usd = ret = None
        if k is not None and k + m - 1 in c:
            a, b = c[k].get(d), c[k + m - 1].get(d)
            if a is not None and b is not None:
                usd = a - b
                if a > 0:
                    level = usd / a
        if i and held[i - 1] is not None:
            prev, kp = days[i - 1], held[i - 1]
            kn = kp - (1 if prev in expired else 0)
            if kn >= 1 and kp + m - 1 in c and kn + m - 1 in c:
                a0, b0 = c[kp].get(prev), c[kp + m - 1].get(prev)
                a1, b1 = c[kn].get(d), c[kn + m - 1].get(d)
                if None not in (a0, b0, a1, b1) and a0 > 0:
                    ret = ((a1 - b1) - (a0 - b0)) / a0
        out[d] = (level, usd, ret)
    return out


def load_curve(root, sessions_list, eia_last, ib_first, db_path=None):
    """Arrays on ``sessions_list`` (the outright Prices calendar): level[m], usd[m], ret[m] for m in SPREADS.

    EIA serves sessions up to ``eia_last``; IBKR from ``ib_first`` (the first IBKR session the outright series uses).
    Sessions in neither span (the 2024 gap) stay NaN."""
    root = Path(root)
    n = len(sessions_list)
    out = {
        m: dict(
            level=np.full(n, np.nan), usd=np.full(n, np.nan), ret=np.full(n, np.nan)
        )
        for m in SPREADS
    }
    eia = EiaCurve(root)
    series = {m: spread_series(eia, m) for m in SPREADS if m <= 3}
    # db_path: the application root or a legacy backend.markets.options.sqlite3 path under it (clprices_ibkr.storage_root).
    db = Path(db_path) if db_path else root
    ib_series = {}
    if ib_first and bars_available(db):
        closes, contracts, _ = load_bars(db)
        if closes:
            first = min(min(v) for v in closes.values())
            last = max(max(v) for v in closes.values())
            ib = IbkrCurve(closes, sessions(first, last), contracts)
            ib_series = {m: spread_series(ib, m) for m in SPREADS}
    for i, d in enumerate(sessions_list):
        src = (
            series
            if d <= eia_last
            else ib_series
            if ib_first and d >= ib_first
            else None
        )
        if not src:
            continue
        for m in SPREADS:
            v = src.get(m, {}).get(d)
            if v:
                for j, key in enumerate(("level", "usd", "ret")):
                    if v[j] is not None:
                        out[m][key][i] = v[j]
        # The first IBKR session's return would compare with an EIA close: drop it.
        if ib_first and d == ib_first:
            for m in SPREADS:
                out[m]["ret"][i] = np.nan
    return out


# Brent - WTI ----------------------------------------------------------------------------------------------------------
def load_brent_wti(root):
    """Sorted [(day, Brent - WTI USD/bbl)] on days where both spot assessments exist."""
    brent, wti = (
        read_series(Path(root) / BRENT_SPOT),
        read_series(Path(root) / WTI_SPOT),
    )
    return sorted((d, brent[d] - wti[d]) for d in brent if d in wti)

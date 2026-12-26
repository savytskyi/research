"""Event-aligned daily price windows for catalyst evidence.

Inputs are committed tables only; nothing is fetched.
  * CL M1/M2 settlements: EIA RCLC1/RCLC2 (continuous front months, 1983 - April 2024) and the
    contract-specific IBKR history in data/derived/pricing/contract_history.csv (October 2026 on).
  * OVX is unavailable without an entitled Cboe feed.

A reaction is the change from the last settlement at or before the event to the first settlement after
it. A CL settlement is the session's 14:30 New York close (DST-aware), so a 10:30 ET release is measured
over its own session and a 15:30 ET release over the next one. The window contains everything else
that happened in that session: it shows association, never causation.

M1 and M2 are the contracts trading in the session that contains the event, and both settlements of a
window are of those same contracts. After an expiry the old front month is gone, so on the first session
of a new front month the earlier price is that contract's settlement as M2 (EIA RCLC2, or its own IBKR
row); the spread then uses RCLC2-RCLC3 for the earlier side. A missing settlement is reported, never filled.
"""

from bisect import bisect_right
from datetime import date, datetime, time, timedelta, timezone
import math
from pathlib import Path
import statistics
from zoneinfo import ZoneInfo

from backend.storage.path_io import read_data_rows
from backend.common.common import finite_float

NEW_YORK = ZoneInfo("America/New_York")


def _read(path):
    return read_data_rows(path)


def cl_last_trade(year, month, business_days):
    """CL last trading day for delivery in the month after (year, month): 3 business days before the 25th,
    or 4 business days before it when the 25th is not a business day. business_days: a set of dates.
    None when the set does not reach far enough back."""
    first = min(business_days)
    day = date(year, month, 25)
    steps = 3 if day in business_days else 4
    while steps:
        day -= timedelta(days=1)
        if day < first:
            return None
        if day in business_days:
            steps -= 1
    return day


class Sessions:
    """Daily CL M1/M2 settlements and OVX closes, with event-window lookups."""

    def __init__(self, cl_rows, ovx_rows, cfg=None):
        cfg = cfg or {}
        zone = ZoneInfo(cfg.get("settlement_timezone", "America/New_York"))
        settle = time.fromisoformat(cfg.get("settlement_time", "14:30"))
        ovx_close = time.fromisoformat(cfg.get("ovx_close_time", "16:15"))
        self.max_gap = cfg.get("max_session_gap_days", 4)
        # cl_rows: {date: {m1, m2, m1_id, m2_id, prices: {contract_id: settle}, source}}
        self.cl_dates = sorted(cl_rows)
        self.cl = cl_rows
        self.cl_instants = [
            datetime.combine(d, settle, zone).astimezone(timezone.utc)
            for d in self.cl_dates
        ]
        self.ovx_dates = sorted(ovx_rows)
        self.ovx = ovx_rows
        self.ovx_instants = [
            datetime.combine(d, ovx_close, NEW_YORK).astimezone(timezone.utc)
            for d in self.ovx_dates
        ]
        continuous = {
            d for d in self.cl_dates if cl_rows[d]["source"] == "eia_continuous"
        }
        self.expiries = set()
        if continuous:
            # Only months whose 25th lies inside the series: beyond its end, missing days are not holidays.
            first, last = min(continuous), max(continuous)
            months = [
                (y, m)
                for y in range(first.year, last.year + 1)
                for m in range(1, 13)
                if first <= date(y, m, 25) <= last
            ]
            self.expiries = {
                d
                for d in (cl_last_trade(y, m, continuous) for y, m in months)
                if d is not None
            }

    @classmethod
    def load(cls, root, cfg=None):
        root = Path(root)
        rows = {}
        m1 = {
            r["period"][:10]: finite_float(r["value"])
            for r in _read(root / "data/clean/eia/pricing_wti_m1.csv")
        }
        m2 = {
            r["period"][:10]: finite_float(r["value"])
            for r in _read(root / "data/clean/eia/pricing_wti_m2.csv")
        }
        m3 = {
            r["period"][:10]: finite_float(r["value"])
            for r in _read(root / "data/clean/eia/pricing_wti_m3.csv")
        }
        for day, price in m1.items():
            if price is None:
                continue
            rows[date.fromisoformat(day)] = dict(
                m1=price,
                m2=m2.get(day),
                m3=m3.get(day),
                m1_id=None,
                m2_id=None,
                prices={},
                source="eia_continuous",
            )
        for record in _read(root / "data/derived/pricing/contract_history.csv"):
            if record.get("product") != "CL":
                continue
            day = date.fromisoformat(record["date"][:10])
            price = finite_float(record.get("settlement"))
            entry = rows.get(day)
            if entry is None or entry["source"] != "ibkr_contracts":
                entry = rows[day] = dict(
                    m1=None,
                    m2=None,
                    m1_id=None,
                    m2_id=None,
                    prices={},
                    source="ibkr_contracts",
                )
            rank = record.get("rank")
            if rank in ("1", "2"):
                # Rank identifies the contract even on a day its settlement is missing (near expiry).
                entry[f"m{rank}_id"] = record["contract_id"]
                entry[f"m{rank}"] = price
            if price is not None:
                entry["prices"][record["contract_id"]] = price
        return cls(
            {d: r for d, r in rows.items() if r["m1"] is not None or r["prices"]},
            {},
            cfg,
        )

    # Windows ----------------------------------------------------------------------------------------
    def _window(self, dates, instants, moment):
        """(before, after) dates around an instant, or a reason string."""
        i = bisect_right(instants, moment)
        if i == 0:
            return "before_history"
        if i >= len(dates):
            return "pending" if (moment - instants[-1]).days < 7 else "no_prices"
        before, after = dates[i - 1], dates[i]
        if (after - before).days > 31:
            return "no_prices"
        if (after - before).days > self.max_gap:
            return "gap"
        return before, after

    def cl_change(self, before, after):
        """{cl, cl_pct, spread, contract, next_contract} for the event session's M1/M2 between two settlements."""
        a, b = self.cl[before], self.cl[after]
        result = dict(
            cl=None,
            cl_pct=None,
            spread=None,
            contract=b["m1_id"],
            next_contract=b["m2_id"],
            basis=b["source"],
            excluded=None,
        )
        if a["source"] == "eia_continuous" and b["source"] == "eia_continuous":
            if before in self.expiries:
                # New front month: its earlier settlement is yesterday's M2 (and the spread's second leg M3).
                p0, p1, q0, q1 = a["m2"], b["m1"], a.get("m3"), b["m2"]
                result["basis"] = "eia_continuous_roll"
            else:
                p0, p1, q0, q1 = a["m1"], b["m1"], a["m2"], b["m2"]
        elif a["source"] == "ibkr_contracts" and b["source"] == "ibkr_contracts":
            p0, p1 = a["prices"].get(b["m1_id"]), b["prices"].get(b["m1_id"])
            q0, q1 = a["prices"].get(b["m2_id"]), b["prices"].get(b["m2_id"])
        else:
            result["excluded"] = "mixed_sources"
            return result
        if p0 is None or p1 is None:
            result["excluded"] = "missing_settlement"
            return result
        result["cl"] = round(p1 - p0, 4)
        result["cl_pct"] = round(100 * (p1 - p0) / abs(p0), 4) if p0 else None
        if None not in (q0, q1):
            result["spread"] = round((p1 - q1) - (p0 - q0), 4)
        return result

    def reaction(self, moment):
        """Event-aligned daily reaction for one instant (UTC)."""
        out = dict(
            at=moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        window = self._window(self.cl_dates, self.cl_instants, moment)
        if isinstance(window, str):
            out.update(
                cl=None, cl_pct=None, spread=None, cl_window=None, cl_status=window
            )
        else:
            change = self.cl_change(*window)
            out.update(
                change,
                cl_window=[window[0].isoformat(), window[1].isoformat()],
                cl_status=change.pop("excluded") or "ok",
            )
            out.pop("excluded", None)
        window = self._window(self.ovx_dates, self.ovx_instants, moment)
        if isinstance(window, str):
            out.update(ovx=None, ovx_window=None, ovx_status=window)
        else:
            out.update(
                ovx=round(self.ovx[window[1]] - self.ovx[window[0]], 4),
                ovx_window=[window[0].isoformat(), window[1].isoformat()],
                ovx_status="ok",
            )
        return out

    def all_changes(self):
        """Every valid consecutive-session change: {(before, after): change} for CL and for OVX."""
        cl, ovx = {}, {}
        for before, after in zip(self.cl_dates, self.cl_dates[1:]):
            if (after - before).days <= self.max_gap:
                change = self.cl_change(before, after)
                if change["excluded"] is None:
                    cl[(before, after)] = change
        for before, after in zip(self.ovx_dates, self.ovx_dates[1:]):
            if (after - before).days <= self.max_gap:
                ovx[(before, after)] = self.ovx[after] - self.ovx[before]
        return cl, ovx


# Statistics --------------------------------------------------------------------------------------------
def mann_whitney_z(a, b):
    """Normal-approximation z of the Mann-Whitney U test that values in a tend to exceed values in b.

    Rank-based, so a few extreme sessions (April 2020) cannot dominate it. Ties get average ranks; the
    variance carries the tie correction."""
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return None
    pooled = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks, ties, i = [0.0] * len(pooled), 0.0, 0
    while i < len(pooled):
        j = i
        while j + 1 < len(pooled) and pooled[j + 1][0] == pooled[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[k] = (i + j) / 2 + 1
        ties += (j - i + 1) ** 3 - (j - i + 1)
        i = j + 1
    rank_a = sum(r for r, (_, group) in zip(ranks, pooled) if group == 0)
    u = rank_a - n1 * (n1 + 1) / 2
    n = n1 + n2
    variance = n1 * n2 / 12 * ((n + 1) - ties / (n * (n - 1)))
    return None if variance <= 0 else (u - n1 * n2 / 2) / math.sqrt(variance)


def summarize(values):
    values = [v for v in values if v is not None]
    if not values:
        return dict(n=0, mean=None, median=None, p10=None, p90=None)
    ordered = sorted(values)

    def q(p):
        k = (len(ordered) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)

    return dict(
        n=len(values),
        mean=round(statistics.fmean(values), 4),
        median=round(q(0.5), 4),
        p10=round(q(0.1), 4),
        p90=round(q(0.9), 4),
    )

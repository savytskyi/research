"""Roll-adjusted CL front-contract returns from IBKR daily bars, built with the research methodology of
trading_signals/clprices.py, and the checks that must pass before they may extend the EIA-based research history.
Read-only: nothing here changes a research input or result.

Source: ``futures_daily_bars`` (pricing/futures_history.py) in the ``ibkr`` DuckDB database (storage layer, docs/storage.md),
one row per contract and session, TRADES, all hours. Bars
dated on a CME holiday (IBKR's abbreviated Globex trading; CME settles none) are dropped, so every price is the close of
a CME settlement session.

Rank by listed delivery month and use the explicitly reported last trade date from IBKR contract details.
Switch at the close ROLL_DAYS CME settlement sessions before last trade. The switch session's return
uses the outgoing contract. Missing marks leave a gap.

Checks (``validate``), all of which must pass:
  calendar      the rule's last trade day equals IBKR's for every stored CL contract
  settlements   bar closes equal the canonical settlements (pricing.contracts) on every shared contract-session
  repeats       no session repeats the previous session's three ranks exactly (a carried-forward row)
  spot          daily returns track EIA Cushing spot (RWTC) on the overlap as closely as the verified EIA basis does:
                median |difference| <= SPOT_MAX_MEDIAN and a share >= SPOT_MIN_WITHIN of sessions within 1 %. Calibrated
                on ContinuousCL vs RWTC: every five-year period since 2005, and 2020, passes (median 0.06-0.15 %,
                91-98 % within 1 %). Pearson correlation is reported, not gated: a few spot outliers dominate it (RWTC
                carried forward on Veterans Day 2024; -11 % / +17 % on 2026-09-25/28 while CLX26 moved -2 % / 0 %).
  prices        every held price is positive and no daily return exceeds MAX_ABS_RETURN

The EIA ranks end 2024-04-05 and the oldest contract IBKR still lists (CLZ4) became contract 1 only in 2024-10, so the
two bases share no contract-session: there is no direct overlap to compare, and the report says so.

    python -m backend.analytics.trading_signals.clprices_ibkr              # report (JSON)
    python -m backend.analytics.trading_signals.clprices_ibkr --write      # also data/derived/research/cl_ibkr_validation_v2.json + cl_ibkr_continuous_v2.csv
"""

from bisect import bisect_left
import csv
import io
from datetime import date, timedelta
import json
import math
from pathlib import Path
import sys

from backend.storage.path_io import read_dataset_csv
from backend.markets.instruments import FUTURES
from backend.markets.pricing.clprices import (
    ROLL_DAYS,
    ContinuousCL,
    last_trade_dates,
)
from backend.markets.pricing import cme_calendar
from backend.common.paths import ROOT
from backend.common.seasonal_dates import add_months
from backend.storage.path_io import storage_root

DB = "data/options/options.sqlite3"  # legacy SQLite location; only used to recognise old db_path arguments
IBKR_DATABASE = (
    "ibkr"  # storage database holding futures_daily_bars (config/storage.json)
)
SPOT = "data/clean/eia/pricing_wti_spot.csv"
EIA_RANK_END = "2024-04-05"
SPOT_MAX_MEDIAN = 0.0015
SPOT_MIN_WITHIN = 0.90
MAX_ABS_RETURN = 0.25
LISTED_ROLL_VERSION = 2
SETTLEMENT_TOLERANCE = FUTURES["CL"].tick_size / 2


def delivery_month(expiry):
    y, m = int(expiry[:4]), int(expiry[5:7])
    return f"{y + 1}-01" if m == 12 else f"{y}-{m + 1:02d}"


def bars_available(source):
    """True when the ibkr database of ``source``'s root exists (no file is created to find out)."""
    import backend.storage as storage

    return storage.for_root(storage_root(source)).database(IBKR_DATABASE).path.exists()


def load_bars(source):
    """Return observed closes by delivery, independent listing metadata, and dropped holiday bars.

    The listing includes qualified contracts without prices. ``source`` is the application
    root or a legacy options.sqlite3 path under it (see ``storage_root``).
    """
    import backend.storage as storage

    from backend.markets.energy.db import Connection
    from backend.markets.pricing.futures_history import known_identities
    from backend.markets.pricing.ibkr_futures import ibkr_source

    closes, contracts, dropped = {}, {}, []
    if not bars_available(source):
        return closes, contracts, dropped
    with storage.for_root(storage_root(source)).read(IBKR_DATABASE) as con:
        if not con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'futures_daily_bars'"
        ).fetchall():
            return closes, contracts, dropped
        source_config, _ = ibkr_source(ROOT)
        identities = known_identities(
            Connection(con),
            "CL",
            source_config["products"]["CL"],
            require_last_trade=True,
        )
        by_id = {contract["con_id"]: contract for contract in identities}
        contracts = {
            c["delivery_month"]: (c["local_symbol"], c["expiration_date"])
            for c in identities
        }
        rows = con.execute(
            "SELECT con_id, session_date, close FROM futures_daily_bars "
            "WHERE product = 'CL' AND what_to_show = 'TRADES' AND use_rth = 0 "
            "ORDER BY session_date, con_id"
        ).fetchall()
    for con_id, session, close in rows:
        contract = by_id.get(con_id)
        if contract is None:
            continue
        month = contract["delivery_month"]
        symbol = contract["local_symbol"]
        if not cme_calendar.is_session(date.fromisoformat(session)):
            dropped.append((symbol, session))
            continue
        closes.setdefault(month, {})[session] = close
    return closes, contracts, dropped


def sessions(first, last):
    out, day = [], date.fromisoformat(first)
    while day.isoformat() <= last:
        if cme_calendar.is_session(day):
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


class IbkrContinuousCL(ContinuousCL):
    """Continuous CL from verified delivery months and expiry dates, with observed coverage."""

    def __init__(self, closes, days, contracts, roll_days=ROLL_DAYS, *, n_ranks=3):
        from backend.markets.pricing.ibkr_futures import contract_code

        self.days = self.business = days
        self.roll_days = roll_days
        ordered = sorted((expiry, month) for month, (_, expiry) in contracts.items())
        self.expiries = [expiry for expiry, _ in ordered]
        rolls = [
            cme_calendar.roll_session(expiry, roll_days) for expiry in self.expiries
        ]
        self.ranks = {n: {} for n in range(1, n_ranks + 1)}
        held, labels, last_trade, to_expiry = [], [], [], []
        for day in days:
            j = bisect_left(self.expiries, day)
            rank = label = expiry = distance = None
            if j < len(ordered):
                _, front = ordered[j]
                # Before the front's expiry month, its prior month's expiry has
                # to be known to establish that the earlier contract has stopped trading.
                prior_month_known = j > 0 and ordered[j - 1][1] == add_months(front, -1)
                if prior_month_known or day[:7] >= add_months(front, -1):
                    for n, marks in self.ranks.items():
                        month = add_months(front, n - 1)
                        if month in contracts and day in closes.get(month, {}):
                            marks[day] = closes[month][day]
                    candidate = 1 if day < rolls[j] else 2
                    month = add_months(front, candidate - 1)
                    if month in contracts:
                        rank = candidate
                        label = contract_code("CL", month.replace("-", ""))
                        expiry = contracts[month][1]
                        distance = cme_calendar.sessions_between(
                            date.fromisoformat(day), date.fromisoformat(expiry)
                        )
            held.append(rank)
            labels.append(label)
            last_trade.append(expiry)
            to_expiry.append(distance)
        self.raw_ranks, self.stale = self.ranks, {}
        self._build_returns(held, labels, last_trade, to_expiry, set(self.expiries))


def load_spot(root):
    out = {}
    for r in read_dataset_csv(
        Path(root) / SPOT, dtype=str, keep_default_na=False
    ).to_dict("records"):
        try:
            out[r["period"][:10]] = float(r["value"])
        except (TypeError, ValueError):
            continue
    return out


def correlation(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return sxy / (sx * sy) if sx and sy else None


def coverage(series):
    """Span of sessions with a return, and the runs of sessions without one inside and before it."""
    have = [d for d, r in zip(series.days, series.returns) if r is not None]
    if not have:
        return dict(first=None, last=None, sessions=0, gaps=[])
    gaps, start, prev = [], None, None
    for d, r in zip(series.days, series.returns):
        if d < have[0] or d > have[-1]:
            continue
        if r is None and start is None:
            start = d
        elif r is not None and start is not None:
            gaps.append([start, prev])
            start = None
        prev = d
    return dict(first=have[0], last=have[-1], sessions=len(have), gaps=gaps)


def validate(root=ROOT, db_path=None):
    root = Path(root)
    closes, contracts, dropped = load_bars(db_path or root)
    first = min(min(v) for v in closes.values())
    last = max(max(v) for v in closes.values())
    days = sessions(first, last)
    series = IbkrContinuousCL(closes, days, contracts)
    checks = {}

    observed_expiry_years = [contracts[month][1][:4] for month in closes]
    rule = {
        delivery_month(e): e
        for e in last_trade_dates(
            sessions(
                f"{min(observed_expiry_years)}-01-01",
                f"{max(observed_expiry_years)}-12-31",
            )
        )
    }
    mismatches = [
        dict(contract=symbol, ibkr=expiry, rule=rule.get(month))
        for month, (symbol, expiry) in sorted(contracts.items())
        if month in closes and rule.get(month) != expiry
    ]
    checks["calendar"] = dict(
        passed=not mismatches, contracts=len(closes), mismatches=mismatches
    )

    from backend.markets.pricing.contracts import settlement_history
    from backend.markets.options.volatility.settlements import local_symbol

    by_symbol = {symbol: month for month, (symbol, _) in contracts.items()}
    pairs, diffs = 0, []
    for row in settlement_history(root, "CL"):
        month = by_symbol.get(local_symbol(row["contract_id"]))
        close = closes.get(month, {}).get(row["date"]) if month else None
        if close is None or row["settlement"] is None:
            continue
        pairs += 1
        if abs(close - row["settlement"]) > SETTLEMENT_TOLERANCE:
            diffs.append(
                dict(
                    contract=row["contract_id"],
                    date=row["date"],
                    bar=close,
                    settlement=row["settlement"],
                )
            )
    checks["settlements"] = dict(
        passed=pairs > 0 and not diffs,
        pairs=pairs,
        mismatches=diffs[:20],
        mismatch_count=len(diffs),
    )

    repeats = [
        d
        for i, d in enumerate(days[1:], 1)
        if all(
            series.ranks[n].get(d) is not None
            and series.ranks[n].get(d) == series.ranks[n].get(days[i - 1])
            for n in (1, 2, 3)
        )
    ]
    checks["repeats"] = dict(passed=not repeats, sessions=repeats)

    spot = load_spot(root)
    xs, ys, dates, prev = [], [], [], None
    for d, r in zip(series.days, series.returns):
        if r is not None and prev and d in spot and prev in spot and spot[prev] > 0:
            xs.append(r)
            ys.append(spot[d] / spot[prev] - 1)
            dates.append(d)
        prev = d
    rho = correlation(xs, ys)
    gaps = sorted(abs(x - y) for x, y in zip(xs, ys))
    median = gaps[len(gaps) // 2] if gaps else None
    within = sum(g <= 0.01 for g in gaps) / len(gaps) if gaps else None
    outliers = sorted(
        ((abs(x - y), d, x, y) for x, y, d in zip(xs, ys, dates)), reverse=True
    )[:5]
    checks["spot"] = dict(
        passed=bool(gaps) and median <= SPOT_MAX_MEDIAN and within >= SPOT_MIN_WITHIN,
        pairs=len(xs),
        median_abs_difference=median and round(median, 5),
        max_median=SPOT_MAX_MEDIAN,
        share_within_1pct=within and round(within, 4),
        min_share_within=SPOT_MIN_WITHIN,
        p95_abs_difference=gaps and round(gaps[int(len(gaps) * 0.95)], 5),
        correlation=rho and round(rho, 4),
        largest=[
            dict(session=d, futures=round(x, 4), spot=round(y, 4))
            for _, d, x, y in outliers
        ],
        basis="EIA Cushing spot (RWTC) vs held CL contract; not the same instrument, a plausibility check",
    )

    held = [p for p in series.prices if p is not None]
    returns = [r for r in series.returns if r is not None]
    worst = max(returns, key=abs) if returns else None
    checks["prices"] = dict(
        passed=bool(held)
        and min(held) > 0
        and (worst is None or abs(worst) <= MAX_ABS_RETURN),
        min_held_price=min(held, default=None),
        max_abs_return=worst and round(worst, 4),
    )

    span = coverage(series)
    return dict(
        passed=all(c["passed"] for c in checks.values()),
        roll_method_version=LISTED_ROLL_VERSION,
        checks=checks,
        bars=dict(
            contracts=len(contracts),
            sessions=len(days),
            first_session=first,
            last_session=last,
            holiday_bars_dropped=len(dropped),
            holiday_bar_dates=sorted({d for _, d in dropped}),
            per_contract=[
                dict(
                    contract=symbol,
                    last_trade=expiry,
                    sessions=len(closes[month]),
                    first=min(closes[month]),
                    last=max(closes[month]),
                )
                for month, (symbol, expiry) in sorted(contracts.items())
                if month in closes
            ],
        ),
        returns=span,
        roll_days=series.roll_days,
        research_gap=dict(
            eia_last_session=EIA_RANK_END,
            first_ibkr_return=span["first"],
            still_missing=[
                _next_session(EIA_RANK_END),
                _previous_session(span["first"]),
            ]
            if span["first"]
            else None,
            overlap_with_eia_sessions=sum(
                1
                for d in days
                if d <= EIA_RANK_END and series.returns[series.index[d]] is not None
            ),
        ),
        series=series,
    )


def _next_session(day):
    return cme_calendar.next_session(
        date.fromisoformat(day) + timedelta(days=1)
    ).isoformat()


def _previous_session(day):
    return cme_calendar.previous_session(date.fromisoformat(day)).isoformat()


def write(report, root=ROOT):
    out = Path(root) / "data/derived/research"
    out.mkdir(parents=True, exist_ok=True)
    series = report["series"]
    handle = io.StringIO(newline="")
    writer = csv.writer(handle)
    writer.writerow(
        [
            "session",
            "held_rank",
            "contract",
            "held_price",
            "return",
            "usd_change",
            "cl1",
            "cl2",
            "cl3",
        ]
    )
    for i, d in enumerate(series.days):
        writer.writerow(
            [
                d,
                series.held[i],
                series.contract[i],
                series.prices[i],
                series.returns[i],
                series.usd[i],
                *(series.ranks[n].get(d) for n in (1, 2, 3)),
            ]
        )
    # A data/derived dataset: stored in DuckDB with these exact bytes; the file is its export.
    from backend.storage.path_io import atomic_write_bytes

    atomic_write_bytes(
        out / f"cl_ibkr_continuous_v{LISTED_ROLL_VERSION}.csv",
        handle.getvalue().encode("utf-8"),
    )
    body = {k: v for k, v in report.items() if k != "series"}
    atomic_write_bytes(
        out / f"cl_ibkr_validation_v{LISTED_ROLL_VERSION}.json",
        json.dumps(body, indent=1).encode("utf-8"),
    )
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    report = validate()
    if "--write" in argv:
        write(report)
    print(json.dumps({k: v for k, v in report.items() if k != "series"}, indent=1))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

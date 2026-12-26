"""Roll-adjusted CL front-contract returns from EIA archival futures ranks, for historical signal research.

Source: EIA "Cushing, OK Crude Oil Future Contract n" daily prices (RCLC1..RCLC3, ``data/clean/eia/pricing_wti_m{n}.csv``),
1983 (contract 1) / 1985 (contracts 2-3) through 2024-04-05, when EIA discontinued them. EIA publishes no contract IDs or
roll dates, so contract identity comes from the NYMEX CL last-trade rule, applied to the trading days present in the data:

    trading terminates 3 business days before the 25th calendar day of the month before delivery; when the 25th is not
    a business day, 3 business days before the business day preceding the 25th.

On the first trading day after a last-trade date contract n becomes the previous contract n+1. ``verify_calendar``
checks the inferred dates against the prices themselves (after a true expiry, contract 1 continues contract 2's price
path, not contract 1's) on expiries where the front spread is at least MIN_CHECK_SPREAD, and reports the match rate.

Continuous series (no spliced price levels): hold contract 1 until the close ``ROLL_DAYS`` trading days before its last
trade date, then contract 2 (which becomes contract 1 after expiry). Each daily return compares the same contract on two
consecutive trading days, so rolls never create price gaps, and the held contract is never in its final
``ROLL_DAYS`` sessions (this also skips the negative May 2020 settlement). A day whose held contract has no positive
price on both days has no return; every forward window containing it is incomplete and is not used.

Session calendar. The EIA file is not an exchange calendar: from 2013 to 2019 it carries the previous session's prices
forward on NYMEX holidays (Christmas 2018, Good Friday 2019, ...), and it omits some open sessions (the day after
Thanksgiving in 2001, 2016 and 2017, Columbus and Veterans Days 2014-17). A row whose three ranks all repeat the previous
row exactly is not a price session (``clean_ranks``); on a standard NYMEX holiday or a known closure it is not a business
day either, otherwise (a data gap on an open day) it still counts as a business day for the last-trade rule. Omitted open
sessions cannot be recovered from the data, so the three affected November expiries are set in ``EXPIRY_OVERRIDES``;
the spread-continuity check confirms the overrides where the curve is wide enough to tell.

Dollars. Each session also has the same-contract change in USD/bbl (``usd``); summed along a holding window it is the
P&L of one barrel held through the rolls, and it equals the change of the additive back-adjusted series. Percentage
returns are only defined on positive prices; dollar changes are defined on any price, but the held contract never has
a non-positive settlement (``audit``).

Settlement closes only: excursions are measured on daily settlements, not intraday highs and lows.
"""

from bisect import bisect_left, bisect_right
from datetime import date
import math
from pathlib import Path

from backend.storage.path_io import read_dataset_csv
from backend.markets.pricing import cme_calendar

SOURCE = "data/clean/eia/pricing_wti_m{n}.csv"
ROLL_DAYS = 5
MIN_CHECK_SPREAD = (
    0.30  # USD/bbl: front spread wide enough for the calendar check to discriminate
)
TRADING_DAYS_PER_YEAR = 252
# Full-day NYMEX closures outside the standard holiday rules (``exchange_holidays``).
KNOWN_CLOSURES = {
    "1994-04-27": "national day of mourning (Nixon)",
    "1996-01-08": "blizzard",
    "2001-09-11": "September 11",
    "2001-09-12": "September 11",
    "2001-09-13": "September 11",
    "2004-06-11": "national day of mourning (Reagan)",
    "2007-01-02": "national day of mourning (Ford)",
}
# Last-trade dates the EIA file cannot give: the open session after Thanksgiving falls inside the counting window and is
# missing from the file, so counting only the sessions present lands one session early.
EXPIRY_OVERRIDES = {
    "2001-11": "2001-11-19",
    "2016-11": "2016-11-21",
    "2017-11": "2017-11-20",
}
# Exchange-published last-trade dates used as fixed reference points (tests and ``audit``).
REFERENCE_EXPIRIES = {
    "CLF09": "2008-12-19",
    "CLK20": "2020-04-21",
    "CLM20": "2020-05-19",
}
# Stress windows compared across raw rank-1 levels, the back-adjusted series and the contract-holding returns.
STRESS_WINDOWS = (
    ("2008-12-01", "2009-01-30", "December 2008 contango and the CLF09/CLG09 expiries"),
    ("2014-11-20", "2015-01-30", "OPEC November 2014 meeting and the slide to $45"),
    (
        "2020-03-02",
        "2020-05-29",
        "COVID collapse, negative CLK20 settlement on 2020-04-20",
    ),
    ("2022-02-22", "2022-03-31", "Russia invasion of Ukraine, CL above $120"),
)


def load_ranks(root, ranks=(1, 2, 3)):
    """{rank: {date: price}} from the EIA archival rank files."""
    out = {}
    for n in ranks:
        prices = {}
        for r in read_dataset_csv(
            Path(root) / SOURCE.format(n=n), dtype=str, keep_default_na=False
        ).to_dict("records"):
            try:
                value = float(r["value"])
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                prices[r["period"][:10]] = value
        out[n] = prices
    return out


def exchange_holidays(y):
    """Standard full-day NYMEX holidays of year ``y`` (ISO). Used only to classify repeated EIA rows and to count business
    days for listed contracts; a row with genuine new prices always counts as a session."""
    return {day.isoformat() for day in cme_calendar.holidays(y)}


def clean_ranks(ranks):
    """(ranks without repeated rows, {day: reason}) — a row whose ranks 1-3 all equal the previous row's is not a session."""
    days = sorted(ranks[1])
    stale = {}
    for prev, day in zip(days, days[1:]):
        same = [
            ranks[n].get(day) is not None and ranks[n].get(day) == ranks[n].get(prev)
            for n in (1, 2, 3)
        ]
        if all(same):
            holiday = day in exchange_holidays(int(day[:4]))
            stale[day] = (
                "exchange holiday"
                if holiday
                else KNOWN_CLOSURES.get(day) or "repeated prices on a business day"
            )
    return {
        n: {d: v for d, v in series.items() if d not in stale}
        for n, series in ranks.items()
    }, stale


def business_days(sessions, stale=()):
    """Sessions plus repeated-price rows that fall on business days (a data gap, not a closure)."""
    return sorted(
        set(sessions)
        | {
            d
            for d, why in dict(stale).items()
            if why == "repeated prices on a business day"
        }
    )


def last_trade_dates(days, business=None, overrides=None):
    """CL last-trade dates (ISO) for every month covered by the sorted trading ``days`` (ISO strings).

    ``business`` (default: ``days``) are the business days counted by the rule; ``overrides`` ({YYYY-MM: date}) replace
    the rule where the data omits an open session. A date that is not in ``days`` maps to the last session before it."""
    if not days:
        return []
    business = business or days
    present, out = set(business), []
    y, m = int(days[0][:4]), int(days[0][5:7])
    while date(y, m, 25).isoformat() <= days[-1]:
        d25 = date(y, m, 25).isoformat()
        prior = business[: bisect_left(business, d25)]
        k = (
            3 if d25 in present else 4
        )  # 3 sessions before the 25th, or before the session preceding it
        found = (overrides or {}).get(d25[:7]) or (
            prior[-k] if len(prior) >= k and prior[-k][:7] == d25[:7] else None
        )
        if found and found >= days[0]:
            out.append(days[bisect_right(days, found) - 1])
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def delivery_label(expiry):
    """Contract code for the contract whose last trade date is ``expiry`` (delivery = following month), e.g. CLM20."""
    codes = "FGHJKMNQUVXZ"
    y, m = int(expiry[:4]), int(expiry[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"CL{codes[m - 1]}{y % 100:02d}"


def _next_label(label):
    codes = "FGHJKMNQUVXZ"
    m, y = codes.index(label[2]) + 1, 2000 + int(label[3:])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"CL{codes[m - 1]}{y % 100:02d}"


def verify_calendar(ranks, expiries, since=None):
    """Share of inferred expiries after which contract 1 continues contract 2's path (and not contract 1's).

    Compares |C1(next) − C2(expiry)| with |C1(next) − C1(expiry)| and C2(next) with C3(expiry); a roll is confirmed
    when the cross-rank distance is smaller. Also tests the calendar shifted one session earlier and later."""
    days = sorted(d for d in ranks[1] if d in ranks[2])
    index = {d: i for i, d in enumerate(days)}

    def score(shift):
        checked = matched = 0
        for e in expiries:
            if since and e < since or e not in index:
                continue
            i = index[e] + shift
            if i < 0 or i + 1 >= len(days):
                continue
            a, b = days[i], days[i + 1]
            if a not in ranks[3] or abs(ranks[1][a] - ranks[2][a]) < MIN_CHECK_SPREAD:
                continue  # a flat front spread cannot tell the two paths apart
            same = abs(ranks[1][b] - ranks[1][a]) + abs(ranks[2][b] - ranks[2][a])
            cross = abs(ranks[1][b] - ranks[2][a]) + abs(ranks[2][b] - ranks[3][a])
            checked += 1
            matched += cross < same
        return dict(
            checked=checked,
            matched=matched,
            rate=round(matched / checked, 4) if checked else None,
        )

    return dict(
        rule=score(0),
        one_session_earlier=score(-1),
        one_session_later=score(1),
        note="Share of inferred last-trade dates (front spread at least MIN_CHECK_SPREAD) after which the rank prices "
        "follow a roll rather than a continuation. A stable curve shape makes the two paths look alike, so the "
        "test is weak alone; the evidence is the rule scoring well above the calendars shifted by one session.",
    )


def verify_calendar_spreads(ranks, expiries, since=None, min_gap=0.10):
    """Spread-continuity check of the inferred expiries: after a true expiry the new C1 − C2 continues yesterday's C2 − C3,
    not yesterday's C1 − C2. Calendar spreads move far less than outright prices, so this check discriminates better than
    ``verify_calendar``. Only expiries where C1 − C2 and C2 − C3 differ by at least ``min_gap`` are checked."""
    days = sorted(d for d in ranks[1] if d in ranks[2] and d in ranks[3])
    index = {d: i for i, d in enumerate(days)}
    s12 = lambda d: ranks[1][d] - ranks[2][d]
    s23 = lambda d: ranks[2][d] - ranks[3][d]

    def score(shift):
        checked = matched = 0
        for e in expiries:
            if since and e < since or e not in index:
                continue
            i = index[e] + shift
            if i < 0 or i + 1 >= len(days):
                continue
            a, b = days[i], days[i + 1]
            if abs(s12(a) - s23(a)) < min_gap:
                continue
            checked += 1
            matched += abs(s12(b) - s23(a)) < abs(s12(b) - s12(a))
        return dict(
            checked=checked,
            matched=matched,
            rate=round(matched / checked, 4) if checked else None,
        )

    return dict(
        rule=score(0),
        one_session_earlier=score(-1),
        one_session_later=score(1),
        note="Share of checked expiries after which C1 − C2 continues the previous C2 − C3 (a roll). Expiry-day "
        "dislocations of the expiring contract can make a neighbouring session look like the roll.",
    )


class ContinuousCL:
    """Roll-adjusted front-contract daily returns, dollar changes and a cumulative index on CL trading days."""

    def __init__(self, root, roll_days=ROLL_DAYS):
        self.raw_ranks = load_ranks(root)
        self.ranks, self.stale = clean_ranks(self.raw_ranks)
        self.roll_days = roll_days
        self.days = sorted(self.ranks[1])
        self.business = business_days(self.days, self.stale)
        self.expiries = last_trade_dates(self.days, self.business, EXPIRY_OVERRIDES)
        self.expiries_uncorrected = last_trade_dates(sorted(self.raw_ranks[1]))
        self.verification = verify_calendar(
            self.ranks, self.expiries, since="2000-01-01"
        )
        self.spread_verification = verify_calendar_spreads(
            self.ranks, self.expiries, since="1990-01-01"
        )
        self._build()

    def _build(self):
        days = self.days
        idx = {d: i for i, d in enumerate(days)}
        # Next last-trade date on or after each day, and whether the day falls inside the roll window.
        exp_i = [idx[e] for e in self.expiries if e in idx]
        labels = [delivery_label(e) for e in self.expiries if e in idx]
        held, contract, last_trade, to_expiry, j = [], [], [], [], 0
        for i in range(len(days)):
            while j < len(exp_i) and exp_i[j] < i:
                j += 1
            if j < len(exp_i):
                k = (
                    2 if exp_i[j] - i <= self.roll_days else 1
                )  # from the close ROLL_DAYS sessions before last trade
                held.append(k)
                contract.append(labels[j] if k == 1 else _next_label(labels[j]))
                last_trade.append(
                    days[exp_i[j]]
                    if k == 1
                    else days[exp_i[j + 1]]
                    if j + 1 < len(exp_i)
                    else None
                )
                to_expiry.append(
                    exp_i[j] - i
                    if k == 1
                    else exp_i[j + 1] - i
                    if j + 1 < len(exp_i)
                    else None
                )
            elif exp_i:  # after the last in-data expiry: the next one lies beyond the data, far outside the roll window
                held.append(1)
                contract.append(_next_label(labels[-1]))
                last_trade.append(None)
                to_expiry.append(None)
            else:
                held.append(None)
                contract.append(None)
                last_trade.append(None)
                to_expiry.append(None)
        self._build_returns(
            held, contract, last_trade, to_expiry, {days[i] for i in exp_i}
        )

    def _build_returns(self, held, contract, last_trade, to_expiry, expired_after):
        days, c = self.days, self.ranks
        returns = [None] if days else []
        usd = returns.copy()
        prices = [c.get(rank, {}).get(day) for day, rank in zip(days, held)]
        for i in range(1, len(days)):
            prev, cur = days[i - 1], days[i]
            k = held[i - 1]
            r = dollars = None
            if k is not None:
                k_now = k - (1 if prev in expired_after else 0)
                p0, p1 = c.get(k, {}).get(prev), c.get(k_now, {}).get(cur)
                if k_now >= 1 and p0 is not None and p1 is not None:
                    dollars = p1 - p0
                    if (
                        p0 > 0 and p1 > 0
                    ):  # a percentage return needs positive prices on both days
                        r = p1 / p0 - 1
            returns.append(r)
            usd.append(dollars)
        self.held, self.contract, self.returns, self.usd, self.prices = (
            held,
            contract,
            returns,
            usd,
            prices,
        )
        self.last_trade, self.sessions_to_last_trade = last_trade, to_expiry
        self.log_returns = [
            math.log1p(r) if r is not None and r > -1 else None for r in returns
        ]
        self.index = {d: i for i, d in enumerate(days)}

    # Lookups ---------------------------------------------------------------------------------------------------------
    @property
    def first(self):
        return self.days[0]

    @property
    def last(self):
        return self.days[-1]

    def next_session_after(self, day):
        """Index of the first trading day strictly after ``day`` (ISO), or None."""
        i = bisect_right(self.days, day)
        return i if i < len(self.days) else None

    def spread(self, day):
        """C1 − C2 on ``day`` (rank spread, USD/bbl), or None."""
        a, b = self.ranks[1].get(day), self.ranks[2].get(day)
        return a - b if a is not None and b is not None else None

    def trailing_sd(self, i, n):
        """Sample sd of the ``n`` daily log returns ending at index ``i`` (inclusive); None if any is missing."""
        if i - n + 1 < 1:
            return None
        window = self.log_returns[i - n + 1 : i + 1]
        if any(x is None for x in window):
            return None
        mean = sum(window) / n
        return math.sqrt(sum((x - mean) ** 2 for x in window) / (n - 1))

    def path(self, i, h):
        """Log returns of the ``h`` sessions after index ``i`` (entry at i's settlement), or None if incomplete."""
        if i + h >= len(self.days):
            return None
        window = self.log_returns[i + 1 : i + h + 1]
        return None if any(x is None for x in window) else window

    def trend(self, i, n=200):
        """Cumulative log return over the last ``n`` sessions ending at ``i`` (sign = trend regime), or None."""
        if i - n + 1 < 1:
            return None
        window = self.log_returns[i - n + 1 : i + 1]
        return None if any(x is None for x in window) else sum(window)

    def usd_path(self, i, h):
        """Same-contract USD/bbl changes of the ``h`` sessions after index ``i``, or None if incomplete."""
        if i + h >= len(self.days):
            return None
        window = self.usd[i + 1 : i + h + 1]
        return None if any(x is None for x in window) else window

    # Audit -----------------------------------------------------------------------------------------------------------
    def back_adjusted(self):
        """Additive back-adjusted level: the held contract's last settlement, minus the later same-contract changes.
        Its daily differences are the holding dollar changes, so rolls never appear as price gaps (None before a gap)."""
        out = [None] * len(self.days)
        level = self.prices[-1]
        for i in range(len(self.days) - 1, -1, -1):
            out[i] = level
            if i:  # below a gap, restart at the then-held settlement
                level = (
                    level - self.usd[i]
                    if level is not None and self.usd[i] is not None
                    else self.prices[i - 1]
                )
        return out

    def contract_rows(self):
        """Every session: raw ranks, the held contract and rank, its settlement, last trade, and the three return bases."""
        raw1 = self.ranks[1]
        rows, adjusted = [], self.back_adjusted()
        for i, d in enumerate(self.days):
            prev = self.days[i - 1] if i else None
            naive = None
            if (
                prev is not None
                and raw1.get(prev) is not None
                and raw1.get(d) is not None
            ):
                naive = raw1[d] - raw1[prev]
            rows.append(
                dict(
                    day=d,
                    contract=self.contract[i],
                    held_rank=self.held[i],
                    held_price=self.prices[i],
                    last_trade=self.last_trade[i],
                    sessions_to_last_trade=self.sessions_to_last_trade[i],
                    rank1=raw1.get(d),
                    rank2=self.ranks[2].get(d),
                    rank3=self.ranks[3].get(d),
                    usd=self.usd[i],
                    ret_pct=None if self.returns[i] is None else self.returns[i] * 100,
                    rank1_usd=naive,
                    rank1_pct=(naive / raw1[prev] * 100)
                    if naive is not None and raw1[prev] > 0 and raw1[d] > 0
                    else None,
                    back_adjusted=adjusted[i],
                    roll_day=prev is not None
                    and self.contract[i] != self.contract[i - 1],
                )
            )
        return rows

    def compare_window(self, start, end, rows=None):
        """Raw rank-1 levels, the additive back-adjusted series and contract-holding returns over [start, end]."""
        rows = [r for r in (rows or self.contract_rows()) if start <= r["day"] <= end]
        if len(rows) < 2:
            return None
        first, last = rows[0], rows[-1]
        held = rows[1:]
        usd = [r["usd"] for r in held]
        rets = [r["ret_pct"] for r in held]
        dollars_complete = all(x is not None for x in usd)
        compounded = None
        if all(x is not None for x in rets):
            compounded = 1.0
            for x in rets:
                compounded *= 1 + x / 100
            compounded = (compounded - 1) * 100
        naive_pct = [r["rank1_pct"] for r in held if r["rank1_pct"] is not None]
        return dict(
            start=first["day"],
            end=last["day"],
            sessions=len(rows),
            contracts=sorted({r["contract"] for r in rows if r["contract"]}),
            rolls=sum(1 for r in held if r["roll_day"]),
            rank1_first=first["rank1"],
            rank1_last=last["rank1"],
            rank1_min=min(r["rank1"] for r in rows if r["rank1"] is not None),
            rank1_change_usd=last["rank1"] - first["rank1"]
            if None not in (first["rank1"], last["rank1"])
            else None,
            rank1_change_pct=(last["rank1"] / first["rank1"] - 1) * 100
            if first["rank1"]
            and first["rank1"] > 0
            and last["rank1"]
            and last["rank1"] > 0
            else None,
            rank1_worst_day_pct=min(naive_pct) if naive_pct else None,
            rank1_nonpositive_days=[
                r["day"] for r in rows if r["rank1"] is not None and r["rank1"] <= 0
            ],
            held_min_price=min(
                r["held_price"] for r in rows if r["held_price"] is not None
            ),
            holding_usd=sum(usd) if dollars_complete else None,
            holding_pct=compounded,
            holding_worst_day_pct=min(x for x in rets if x is not None)
            if any(x is not None for x in rets)
            else None,
            back_adjusted_change=(last["back_adjusted"] - first["back_adjusted"])
            if dollars_complete
            else None,
        )

    def audit(self, since="2005-01-01"):
        """Checks behind the return series: non-positive settlements, held-contract prices, reference expiries, the
        calendar corrections and the stress windows."""
        rows = self.contract_rows()
        nonpositive = [
            dict(day=d, rank=n, price=v)
            for n in (1, 2, 3)
            for d, v in sorted(self.ranks[n].items())
            if v <= 0
        ]
        held = [
            (r["held_price"], r["day"]) for r in rows if r["held_price"] is not None
        ]
        big = sorted(
            (r for r in rows if r["ret_pct"] is not None and r["day"] >= since),
            key=lambda r: abs(r["ret_pct"]),
            reverse=True,
        )[:10]
        by_label = {delivery_label(e): e for e in self.expiries}
        reference = [
            dict(
                contract=c,
                exchange=e,
                inferred=by_label.get(c),
                ok=by_label.get(c) == e,
            )
            for c, e in REFERENCE_EXPIRIES.items()
        ]
        changed = sorted(set(self.expiries) ^ set(self.expiries_uncorrected))
        roll_window_min = min(
            (
                r["sessions_to_last_trade"]
                for r in rows
                if r["sessions_to_last_trade"] is not None
            ),
            default=None,
        )
        return dict(
            nonpositive_settlements=nonpositive,
            held_min_price=min(held) if held else None,
            held_nonpositive=[d for p, d in held if p <= 0],
            min_sessions_to_last_trade_held=roll_window_min,
            largest_daily_returns=[
                dict(
                    day=r["day"],
                    contract=r["contract"],
                    ret_pct=r["ret_pct"],
                    usd=r["usd"],
                    held_price=r["held_price"],
                )
                for r in big
            ],
            reference_expiries=reference,
            calendar_corrections=dict(
                repeated_rows=len(self.stale),
                repeated_rows_by_reason={
                    why: sum(1 for w in self.stale.values() if w == why)
                    for why in sorted(set(self.stale.values()))
                },
                overrides=EXPIRY_OVERRIDES,
                expiries_changed=[
                    dict(uncorrected=d)
                    if d in self.expiries_uncorrected
                    else dict(corrected=d)
                    for d in changed
                ],
            ),
            stress_windows=[
                dict(label=label, **(self.compare_window(a, b, rows) or {}))
                for a, b, label in STRESS_WINDOWS
            ],
            note=(
                "Percentage returns are same-contract ratios of positive settlements; dollar changes are same-contract "
                "differences. Raw rank-1 changes splice two contracts at every expiry and include the negative CLK20 "
                "settlement, so they are shown only for comparison and never used."
            ),
        )

    def describe(self):
        complete = sum(1 for r in self.returns[1:] if r is not None)
        return dict(
            source="EIA RCLC1-RCLC3 (archival NYMEX CL contract 1-3 daily settlements)",
            first=self.first,
            last=self.last,
            sessions=len(self.days),
            returns=complete,
            missing_returns=len(self.days) - 1 - complete,
            expiries=len(self.expiries),
            roll_days_before_last_trade=self.roll_days,
            calendar_check=self.verification,
            spread_calendar_check=self.spread_verification,
            repeated_rows_removed=len(self.stale),
            method=(
                "Hold contract 1 until the close "
                + str(self.roll_days)
                + " sessions before its last trade date, then "
                "contract 2; daily returns and USD/bbl changes compare the same contract on consecutive sessions (no spliced "
                "levels). Repeated-price EIA rows are not sessions; three November expiries are set where the "
                "file omits an open session."
            ),
            limitation="Ends 2024-04-05 (EIA discontinued the series). Listed IBKR settlements begin 2026-10-09; the "
            "gap is not bridged and spot prices are never substituted.",
        )

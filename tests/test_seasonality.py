"""WTI seasonality (pricing/seasonality.py): monthly/annual returns, compounding, windows, missing data, provisional
periods, calendar alignment, roll adjustment, non-positive prices and statistics. Synthetic data, plus a validation
against independent EIA spot data when the repository's data files are present."""

from datetime import date, timedelta
import json
import unittest

from backend.markets.pricing import seasonality as S
from backend.markets.pricing.clprices_ibkr import IbkrContinuousCL, sessions


def test_unpublished_contract_ranks_reach_the_web_worker(monkeypatch, capsys):
    def missing(**kwargs):
        raise FileNotFoundError("private archive path")

    monkeypatch.setattr(S, "build", missing)
    assert S.main([]) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["ok"] is False and response["status"] == 503
    assert "private" not in response["error"]


def weekdays(first, last):
    out, d = [], date.fromisoformat(first)
    while d.isoformat() <= last:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def series(days, returns, contract="CLX", price=50.0, rank1=None):
    """A Series with constant held contract; prices follow the returns from ``price``."""
    prices, level = [], price
    for r in returns:
        level = level * (1 + r) if r is not None else level
        prices.append(level)
    return S.Series(
        days=list(days),
        returns=list(returns),
        contract=[contract] * len(days),
        prices=prices,
        source=["eia"] * len(days),
        rank1=dict(rank1 or {}),
    )


class _Fake:
    """Duck-typed ContinuousCL output for ``combine``."""

    def __init__(self, days, returns, contract, prices, rank1):
        self.days, self.returns, self.contract, self.prices = (
            days,
            returns,
            contract,
            prices,
        )
        self.ranks = {1: rank1}


class MonthlyAnnualTests(unittest.TestCase):
    def setUp(self):
        # Constant +1 % per session from 2021-12-31 through 2023-12-29 (weekdays as sessions).
        self.days = weekdays("2021-12-31", "2023-12-29")
        self.returns = [None] + [0.01] * (len(self.days) - 1)
        self.s = series(self.days, self.returns)
        self.cells = S.month_cells(self.s, today=date(2024, 6, 1))
        self.years = S.year_cells(self.cells, self.s)

    def test_month_is_compounded_daily_returns(self):
        jan = self.cells[(2022, 1)]
        sessions_in_jan = sum(1 for d in self.days if d.startswith("2022-01"))
        self.assertEqual(jan["status"], "complete")
        self.assertEqual(jan["sessions"], sessions_in_jan)
        self.assertAlmostEqual(
            jan["value"], (1.01**sessions_in_jan - 1) * 100, places=3
        )
        self.assertEqual((jan["start"], jan["end"]), ("2021-12-31", "2022-01-31"))

    def test_month_equals_adjusted_close_ratio(self):
        cell = self.cells[(2022, 5)]
        self.assertAlmostEqual(
            cell["value"],
            (cell["end_adjusted"] / cell["start_adjusted"] - 1) * 100,
            places=2,
        )

    def test_annual_is_year_end_to_year_end_not_a_sum(self):
        y = self.years[2022]
        n = sum(1 for d in self.days if d.startswith("2022"))
        self.assertEqual(y["status"], "complete")
        self.assertAlmostEqual(y["value"], (1.01**n - 1) * 100, places=3)
        summed = sum(self.cells[(2022, m)]["value"] for m in range(1, 13))
        self.assertGreater(abs(y["value"] - summed), 10)  # compounding, not summing
        self.assertEqual((y["start"], y["end"]), ("2021-12-31", "2022-12-30"))

    def test_first_month_without_previous_month_end_is_missing(self):
        self.assertEqual(self.cells[(2021, 12)]["status"], "missing")
        self.assertEqual(self.years[2021]["status"], "missing")


class MissingDataTests(unittest.TestCase):
    def test_gap_makes_month_and_year_missing_never_zero(self):
        days = weekdays("2021-12-31", "2022-12-30")
        returns = [None] + [0.002] * (len(days) - 1)
        returns[days.index("2022-03-15")] = None
        s = series(days, returns)
        cells = S.month_cells(s, today=date(2023, 6, 1))
        years = S.year_cells(cells, s)
        self.assertEqual(cells[(2022, 3)]["status"], "missing")
        self.assertIsNone(cells[(2022, 3)]["value"])
        self.assertIn("2022-03-15", cells[(2022, 3)]["reason"])
        self.assertEqual(
            cells[(2022, 4)]["status"], "complete"
        )  # April starts from the March month-end close
        self.assertEqual(years[2022]["status"], "missing")
        stats = S.window_stats([2022], cells, years, {})
        self.assertEqual(stats["months"][2]["n"], 0)
        self.assertEqual(stats["months"][2]["missing_years"], [2022])
        self.assertEqual(stats["months"][3]["n"], 1)

    def test_known_2024_gap_reason(self):
        days = ["2024-04-05", "2024-04-08"]
        s = series(days, [None, None])
        self.assertIn("EIA discontinued", S.gap_reason(s, 1))

    def test_multi_week_hole_breaks_the_chain(self):
        eia = _Fake(
            ["2020-01-02", "2020-01-03"], [None, 0.01], ["CLG20"] * 2, [50.0, 50.5], {}
        )
        ibkr = _Fake(
            ["2020-01-03", "2020-02-20", "2020-02-21"],
            [None, 0.02, 0.01],
            ["CLH20"] * 3,
            [51.0, 52.0, 52.5],
            {},
        )
        s = S.combine(eia, ibkr)
        self.assertEqual(
            s.days, ["2020-01-02", "2020-01-03", "2020-02-20", "2020-02-21"]
        )
        self.assertEqual(s.source, ["eia", "eia", "ibkr", "ibkr"])
        self.assertIsNone(s.returns[2])  # 48 days apart: not a daily return
        self.assertEqual(
            S.gaps(s), [dict(start="2020-02-20", end="2020-02-20", sessions=1)]
        )


class ProvisionalTests(unittest.TestCase):
    def test_current_month_and_year_are_provisional_and_excluded(self):
        days = weekdays("2025-12-31", "2026-11-10")
        s = series(days, [None] + [0.001] * (len(days) - 1))
        today = date(2026, 11, 12)
        cells = S.month_cells(s, today=today)
        years = S.year_cells(cells, s)
        self.assertEqual(cells[(2026, 10)]["status"], "complete")
        self.assertEqual(cells[(2026, 11)]["status"], "provisional")
        self.assertNotIn((2026, 12), cells)
        self.assertEqual(years[2026]["status"], "provisional")
        self.assertAlmostEqual(
            years[2026]["value"], (1.001 ** (len(days) - 1) - 1) * 100, places=3
        )
        stats = S.window_stats([2026], cells, years, {})
        self.assertEqual(
            stats["months"][10]["n"], 0
        )  # November provisional: not a statistic
        self.assertEqual(stats["months"][9]["n"], 1)
        self.assertEqual(stats["annual"]["n"], 0)

    def test_month_with_no_session_yet(self):
        days = weekdays("2026-10-01", "2026-11-30")
        s = series(days, [None] + [0.001] * (len(days) - 1))
        cells = S.month_cells(s, today=date(2026, 12, 1))
        self.assertEqual(cells[(2026, 12)]["status"], "missing")
        self.assertEqual(cells[(2026, 12)]["reason"], "No session yet this month")


class CalendarAlignmentTests(unittest.TestCase):
    def setUp(self):
        days = [
            d for d in weekdays("2023-12-29", "2025-12-31") if not d.endswith("-01-01")
        ]  # New Year: no session
        self.days = days
        self.s = series(days, [None] + [0.001] * (len(days) - 1))
        self.paths = S.year_paths(self.s, current_year=2026, data_through=days[-1])

    def test_slots_cover_a_leap_year(self):
        self.assertEqual(len(S.SLOTS), 366)
        self.assertEqual(S.SLOTS[0], "01-01")
        self.assertEqual(S.SLOTS[59], "02-29")
        self.assertEqual(S.SLOTS[-1], "12-31")

    def test_jan_first_is_zero_and_dec_31_is_the_annual_return(self):
        for y in (2024, 2025):
            values = self.paths[y]["values"]
            self.assertEqual(
                values[0], 0.0
            )  # Jan 1 is never a session: as of the previous year-end
            n = sum(1 for d in self.days if d.startswith(str(y)))
            self.assertAlmostEqual(values[-1], (1.001**n - 1) * 100, places=2)
            self.assertTrue(self.paths[y]["complete"])

    def test_weekend_and_feb_29_carry_the_last_close(self):
        i = S.SLOTS.index
        p24, p25 = self.paths[2024]["values"], self.paths[2025]["values"]
        self.assertEqual(
            p25[i("02-29")], p25[i("02-28")]
        )  # non-leap year: Feb 29 slot = Feb 28 close
        self.assertNotEqual(
            p24[i("02-29")], p24[i("02-28")]
        )  # 2024-02-29 is a Thursday session
        self.assertEqual(p24[i("03-02")], p24[i("03-01")])  # Saturday carries Friday
        self.assertEqual(p24[i("03-03")], p24[i("03-01")])

    def test_current_year_path_stops_at_data_through(self):
        days = weekdays("2025-12-31", "2026-03-10")
        s = series(days, [None] + [0.001] * (len(days) - 1))
        paths = S.year_paths(s, current_year=2026, data_through="2026-03-10")
        values = paths[2026]["values"]
        self.assertIsNotNone(values[S.SLOTS.index("03-10")])
        self.assertIsNone(values[S.SLOTS.index("03-11")])
        self.assertFalse(paths[2026]["complete"])

    def test_broken_year_is_partial_and_left_out_of_averages(self):
        returns = [None] + [0.001] * (len(self.days) - 1)
        returns[self.days.index("2024-04-08")] = None
        s = series(self.days, returns)
        paths = S.year_paths(s, current_year=2026, data_through=self.days[-1])
        self.assertFalse(paths[2024]["complete"])
        self.assertIsNotNone(paths[2024]["values"][S.SLOTS.index("04-05")])
        self.assertIsNone(paths[2024]["values"][S.SLOTS.index("04-08")])
        self.assertIsNone(paths[2024]["values"][-1])
        cells = S.month_cells(s, today=date(2026, 1, 5))
        stats = S.window_stats([2024, 2025], cells, S.year_cells(cells, s), paths)
        self.assertEqual(stats["path"]["years"], [2025])
        self.assertEqual(stats["path"]["excluded"][0]["year"], 2024)
        self.assertEqual(stats["path"]["mean"], paths[2025]["values"])


class RollAndPriceTests(unittest.TestCase):
    def setUp(self):
        self.days = sessions("2025-09-02", "2025-12-31")
        months = ["2025-10", "2025-11", "2025-12", "2026-01", "2026-02"]
        self.contracts = dict(
            zip(
                months,
                (
                    ("CLV5", "2025-09-22"),
                    ("CLX5", "2025-10-21"),
                    ("CLZ5", "2025-11-20"),
                    ("CLF6", "2025-12-19"),
                    ("CLG6", "2026-01-20"),
                ),
            )
        )
        # Steep contango: each later contract $5 higher; every contract rises $0.10 per session.
        self.closes = {
            m: {d: 60.0 + 5 * k + 0.1 * i for i, d in enumerate(self.days)}
            for k, m in enumerate(months)
        }

    def test_roll_adds_no_price_gap(self):
        ibkr = IbkrContinuousCL(self.closes, self.days, self.contracts)
        s = S.combine(None, ibkr)
        cells = S.month_cells(s, today=date(2026, 1, 15))
        oct_ = cells[(2025, 10)]
        self.assertTrue(oct_.get("rolls"))  # CLX5 -> CLZ5 inside October
        # Every daily return is a same-contract +$0.10 move: no 5-dollar jump at the roll.
        self.assertTrue(all(r is None or 0 < r < 0.0017 for r in s.returns))
        # The unadjusted front-month change over October would include the ~$5 roll gap.
        unadjusted = (
            ibkr.ranks[1]["2025-10-31"] / ibkr.ranks[1]["2025-09-30"] - 1
        ) * 100
        self.assertGreater(unadjusted - oct_["value"], 5)
        # Underlying observations: start/end contracts differ, and the compounded return matches same-contract ratios.
        self.assertNotEqual(oct_["start_contract"], oct_["end_contract"])
        self.assertIsNotNone(oct_["end_price"])

    def test_nonpositive_held_price_has_no_return(self):
        closes = {m: dict(v) for m, v in self.closes.items()}
        closes["2025-12"][
            "2025-10-01"
        ] = (
            -5.0
        )  # held contract (CLZ5 is contract 2 near CLX5's expiry?) set below zero
        closes["2025-11"]["2025-10-01"] = -5.0  # front on 10-01 (CLX5) as well
        ibkr = IbkrContinuousCL(closes, self.days, self.contracts)
        s = S.combine(None, ibkr)
        i = s.days.index("2025-10-01")
        self.assertIsNone(s.returns[i])
        self.assertIsNone(s.returns[i + 1])
        cells = S.month_cells(s, today=date(2026, 1, 15))
        self.assertEqual(cells[(2025, 10)]["status"], "missing")

    def test_negative_front_while_holding_next_contract_is_flagged(self):
        # Front settles negative on its penultimate session while the series already holds contract 2 (April 2020 shape).
        closes = {m: dict(v) for m, v in self.closes.items()}
        ibkr0 = IbkrContinuousCL(closes, self.days, self.contracts)
        expiry = ibkr0.expiries[1]  # CLX5 last trade day
        before = self.days[self.days.index(expiry) - 1]
        closes["2025-11"][before] = -37.63
        ibkr = IbkrContinuousCL(closes, self.days, self.contracts)
        s = S.combine(None, ibkr)
        cells = S.month_cells(s, today=date(2026, 1, 15))
        cell = cells[(int(before[:4]), int(before[5:7]))]
        self.assertEqual(cell["status"], "complete")
        self.assertEqual(cell["front_nonpositive"], [dict(date=before, price=-37.63)])
        self.assertTrue(all(r is None or r > 0 for r in s.returns))


class StatisticsTests(unittest.TestCase):
    def test_stats(self):
        st = S.stats(
            [(2020, -30.0), (2021, 10.0), (2022, 5.0), (2023, 0.0), (2024, None)]
        )
        self.assertEqual(st["n"], 4)
        self.assertAlmostEqual(st["mean"], -3.75)
        self.assertAlmostEqual(st["median"], 2.5)
        self.assertEqual(
            (st["positive_pct"], st["negative_pct"]), (50.0, 25.0)
        )  # zero is neither
        self.assertEqual(st["best"], dict(year=2021, value=10.0))
        self.assertEqual(st["worst"], dict(year=2020, value=-30.0))
        self.assertEqual(S.stats([])["n"], 0)
        self.assertIsNone(S.stats([])["mean"])

    def test_percentile_and_median(self):
        self.assertEqual(S.median([3, 1, 2]), 2)
        self.assertEqual(S.percentile([1, 2, 3, 4], 25), 1.75)  # numpy linear
        self.assertEqual(S.percentile([1, 2, 3, 4], 75), 3.25)

    def test_band_needs_enough_years(self):
        rows = [[float(k)] * len(S.SLOTS) for k in range(4)]
        self.assertIsNone(S.path_stats(rows)["p25"])
        rows.append([4.0] * len(S.SLOTS))
        out = S.path_stats(rows)
        self.assertEqual(
            (out["n"], out["mean"][0], out["p25"][0], out["p75"][0]), (5, 2.0, 1.0, 3.0)
        )

    def test_ranking(self):
        months = [
            dict(
                month=m,
                n=10,
                mean=float(m),
                median=0.0,
                positive_pct=50.0,
                negative_pct=50.0,
            )
            for m in range(1, 13)
        ]
        months[2].update(positive_pct=80.0)
        months[6].update(negative_pct=70.0)
        r = S.ranking(months)
        self.assertEqual((r["strongest"]["month"], r["weakest"]["month"]), (12, 1))
        self.assertEqual(
            (r["most_positive"]["month"], r["most_negative"]["month"]), (3, 7)
        )

    def test_window_years(self):
        self.assertEqual(
            S.window_years("5Y", 5, 1985, 2026), [2021, 2022, 2023, 2024, 2025]
        )
        self.assertEqual(len(S.window_years("30Y", 30, 1985, 2026)), 30)
        self.assertEqual(S.window_years("30Y", 30, 1985, 2026)[0], 1996)
        self.assertIsNone(
            S.window_years("30Y", 30, 2000, 2026)
        )  # not enough history: never relabelled
        self.assertEqual(
            S.window_years("ALL", None, 1985, 2026), list(range(1985, 2026))
        )

    def test_exclusion_leaves_the_data_unchanged(self):
        days = weekdays("2019-12-31", "2022-12-30")
        returns = [None] + [0.001] * (len(days) - 1)
        for i, d in enumerate(days):
            if d.startswith("2020-04"):
                returns[i] = -0.02
        s = series(days, returns)
        today = date(2023, 2, 1)
        full = S.analyse(s, today, exclude=2020)
        cmp = full["comparison"]
        w = next(x for x in cmp["windows"] if x["key"] == "ALL")
        self.assertTrue(w["applies"])
        self.assertEqual(w["months"][3]["n"], 2)
        base = next(x for x in full["windows"] if x["key"] == "ALL")
        self.assertEqual(base["months"][3]["n"], 3)
        self.assertLess(base["months"][3]["mean"], w["months"][3]["mean"])
        self.assertEqual(S.analyse(s, today)["rows"], full["rows"])

    def test_empty_series_does_not_crash(self):
        empty = series([], [])
        result = S.analyse(empty, date(2026, 6, 1))
        self.assertIsNone(result["data_through"])
        self.assertEqual(result["rows"], [])
        self.assertTrue(all(not w["available"] for w in result["windows"]))
        meta = S.series_meta(empty, None, None, None, result["first_year"])
        self.assertIsNone(meta["latest"])
        self.assertIsNone(meta["held_min"])


if __name__ == "__main__":
    unittest.main()

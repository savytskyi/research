"""IBKR-bar CL continuous series (trading_signals/clprices_ibkr.py): same roll rule as the EIA research basis, CME
holiday bars dropped, ranks from listed last-trade metadata. Synthetic prices only."""

from pathlib import Path
import tempfile
import unittest

import pytest

import backend.storage as storage
from backend.markets.pricing.clprices import ROLL_DAYS
from backend.markets.pricing.clprices_ibkr import (
    IbkrContinuousCL,
    bars_available,
    coverage,
    delivery_month,
    load_bars,
    sessions,
)
from backend.storage.path_io import storage_root


def write_bars(root, bars):
    """bars: [(con_id, session, local_symbol, contract_id, delivery_month, expiration_date, close)] into <root>'s ibkr
    database (its futures_daily_bars comes from the storage schema, storage/schema/ibkr)."""
    with storage.for_root(root).write("ibkr") as con:
        for con_id, day, local, contract, month, expiry, close in bars:
            con.execute(
                """INSERT INTO futures_contracts
                   (con_id, symbol, local_symbol, exchange, currency, trading_class, multiplier,
                    contract_month, last_trade_date, first_seen_at, last_seen_at)
                   VALUES (?, 'CL', ?, 'NYMEX', 'USD', 'CL', 1000, ?, ?, '2026-10-29', '2026-10-29')
                   ON CONFLICT (con_id) DO NOTHING""",
                [con_id, local, month.replace("-", ""), expiry.replace("-", "")],
            )
            con.execute(
                "INSERT INTO futures_daily_bars (con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, open, high, low, close, volume, source, quality, "
                "first_fetched_at, fetched_at, revisions, request_id) VALUES (?, ?, 'TRADES', 0, 'CL', ?, ?, ?, ?, "
                "?, ?, ?, ?, 1, 'ibkr_historical_bars', 'historical_bar', '2026-10-29', '2026-10-29', 0, NULL)",
                [
                    con_id,
                    day,
                    local,
                    contract,
                    month,
                    expiry,
                    close,
                    close,
                    close,
                    close,
                ],
            )


class IbkrContinuousTests(unittest.TestCase):
    def setUp(self):
        # Sessions 2025-09-02 .. 2025-12-31; CLV5 last trades 2025-09-22, CLX5 2025-10-21, CLZ5 2025-11-20.
        self.days = sessions("2025-09-02", "2025-12-31")
        self.months = ["2025-10", "2025-11", "2025-12", "2026-01", "2026-02"]
        self.contracts = dict(
            zip(
                self.months,
                (
                    ("CLV5", "2025-09-22"),
                    ("CLX5", "2025-10-21"),
                    ("CLZ5", "2025-11-20"),
                    ("CLF6", "2025-12-19"),
                    ("CLG6", "2026-01-20"),
                ),
            )
        )
        self.closes = {
            m: {d: 60.0 + k + 0.01 * i for i, d in enumerate(self.days)}
            for k, m in enumerate(self.months)
        }

    def test_roll_rule_and_same_contract_returns(self):
        series = IbkrContinuousCL(self.closes, self.days, self.contracts)
        self.assertEqual(
            series.expiries[:3], ["2025-09-22", "2025-10-21", "2025-11-20"]
        )
        i = series.index[
            "2025-10-14"
        ]  # 5 sessions before CLX5's last trade day: contract 2 is held
        self.assertEqual((series.held[i], series.contract[i]), (2, "CLZ25"))
        self.assertEqual(series.held[series.index["2025-10-13"]], 1)
        self.assertEqual(series.expiries[1], self.days[i + ROLL_DAYS])
        # Every return compares one contract on two sessions: +0.01 per session on a ~60 price.
        returns = [r for r in series.returns if r is not None]
        self.assertTrue(all(0 < r < 0.0002 for r in returns))
        self.assertEqual(coverage(series)["gaps"], [])

    def test_missing_held_contract_has_no_return(self):
        closes = dict(self.closes)
        del closes["2025-11"]  # CLX5 missing: no return while it is held
        series = IbkrContinuousCL(closes, self.days, self.contracts)
        span = coverage(series)
        self.assertEqual(series.returns[series.index["2025-10-01"]], None)
        self.assertEqual(span["first"], "2025-09-03")  # CLV5 is held first
        self.assertEqual(
            span["gaps"][0][0], "2025-09-16"
        )  # from CLV5's roll (5 sessions before 09-22) to CLX5's

    def test_holiday_bars_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_bars(
                tmp,
                [
                    (
                        1,
                        day,
                        "CLF6",
                        "CLF26",
                        "2026-01",
                        "2025-12-19",
                        close,
                    )  # 27th: Thanksgiving
                    for day, close in (
                        ("2025-11-26", 58.0),
                        ("2025-11-27", 58.5),
                        ("2025-11-28", 59.0),
                    )
                ],
            )
            closes, contracts, dropped = load_bars(tmp)
            # A legacy backend.markets.options.sqlite3 path under the root reads the same storage database (the file is never opened).
            self.assertEqual(
                load_bars(Path(tmp) / "data/options/options.sqlite3"),
                (closes, contracts, dropped),
            )
        self.assertEqual(sorted(closes["2026-01"]), ["2025-11-26", "2025-11-28"])
        self.assertEqual(closes["2026-01"]["2025-11-28"], 59.0)
        self.assertEqual(dropped, [("CLF6", "2025-11-27")])
        self.assertEqual(contracts["2026-01"], ("CLF6", "2025-12-19"))

    def test_missing_database_is_no_data_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(bars_available(tmp))
            self.assertEqual(load_bars(tmp), ({}, {}, []))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            with storage.for_root(tmp).write("ibkr"):
                pass  # database exists, no bars yet: still no data
            self.assertTrue(bars_available(tmp))
            self.assertEqual(load_bars(tmp), ({}, {}, []))

    def test_storage_root_of_legacy_paths(self):
        self.assertEqual(
            storage_root("/srv/app/data/options/options.sqlite3"), Path("/srv/app")
        )
        self.assertEqual(storage_root("/nonexistent.sqlite3"), Path("/"))

    def test_delivery_month(self):
        self.assertEqual(delivery_month("2024-11-20"), "2024-12")
        self.assertEqual(delivery_month("2025-12-19"), "2026-01")


def test_append_keeps_every_cl_prefix_including_partial_expiry_month():
    from backend.analytics.inventory_hedger.data import IbkrCurve, spread_series

    contracts = {
        "2026-12": ("CLZ6", "2026-11-20"),
        "2027-01": ("CLF7", "2026-12-21"),
        "2027-02": ("CLG7", "2027-01-20"),
    }
    days = sessions("2026-11-12", "2026-12-04")
    prices = {
        month: {day: 100 + j * 10 + j * i for i, day in enumerate(days)}
        for j, month in enumerate(contracts)
    }
    prices["2027-01"].pop("2026-11-27")  # missing mark on a shortened session
    long = IbkrCurve(prices, days, contracts)
    roll = days.index("2026-11-13")
    assert long.contract[roll - 1 : roll + 2] == ["CLZ26", "CLF27", "CLF27"]
    assert long.returns[roll] == 0
    assert long.returns[roll + 1] == pytest.approx(112 / 111 - 1)
    assert "2026-11-26" not in days
    assert long.returns[days.index("2026-11-27")] is None
    long_spread = spread_series(long, 2)
    for count in range(1, len(days)):
        prefix = days[:count]
        short = IbkrCurve(
            {
                month: {d: p for d, p in marks.items() if d <= prefix[-1]}
                for month, marks in prices.items()
            },
            prefix,
            contracts,
        )
        for attr in (
            "contract",
            "held",
            "last_trade",
            "sessions_to_last_trade",
            "prices",
            "returns",
            "log_returns",
            "usd",
        ):
            assert getattr(short, attr) == getattr(long, attr)[:count], attr
        assert spread_series(short, 2) == {d: long_spread[d] for d in prefix}


def test_roll_uses_verified_expiry_even_when_rule_would_pick_another_day():
    days = sessions("2026-11-23", "2026-11-30")
    contracts = {
        "2026-12": ("CLZ6", "2026-12-03"),
        "2027-01": ("CLF7", "2026-12-21"),
    }
    series = IbkrContinuousCL({}, days, contracts)
    # Five sessions from Dec 3 count the shortened Nov 27 and skip Thanksgiving.
    assert days == [
        "2026-11-23",
        "2026-11-24",
        "2026-11-25",
        "2026-11-27",
        "2026-11-30",
    ]
    assert series.contract == ["CLZ26", "CLZ26", "CLF27", "CLF27", "CLF27"]
    assert series.last_trade[2] == "2026-12-21"
    assert (
        IbkrContinuousCL({}, days, dict(list(contracts.items())[:1])).contract[2]
        is None
    )


def test_quantlab_cl_archive_append_at_roll(tmp_path):
    from backend.analytics.quantlab.data import futures

    front = (1, "CLZ6", "CLZ26", "2026-12", "2026-11-20")
    back = (2, "CLF7", "CLF27", "2027-01", "2026-12-21")

    def bar(contract, day, close):
        cid, local, label, month, expiry = contract
        return cid, day, local, label, month, expiry, close

    write_bars(
        tmp_path,
        [
            bar(front, "2026-11-12", 100),
            bar(back, "2026-11-12", 110),
            bar(front, "2026-11-13", 102),
            bar(back, "2026-11-13", 111),
            bar(front, "2026-11-16", 103),
            bar(back, "2026-11-16", 112),
        ],
    )
    prefix = futures(tmp_path, "CL", listed_only=True)
    assert prefix.sessions[-1] == "2026-11-16"
    assert prefix.lineage["held_contracts"] == ["CLZ26", "CLF27", "CLF27"]

    # Extend with observations only. The expiry copied into a later bar cannot
    # override the verified last-trade date in the contract registry.
    write_bars(
        tmp_path,
        [
            bar(front, "2026-11-20", 104),
            bar((*back[:-1], "2026-12-22"), "2026-11-30", 114),
        ],
    )
    extended = futures(tmp_path, "CL", listed_only=True)
    n = len(prefix.sessions)
    assert extended.sessions[-1] == "2026-11-30"
    assert extended.sessions[:n] == prefix.sessions
    assert extended.lineage["contracts"] == prefix.lineage["contracts"]
    assert extended.lineage["held_contracts"][:n] == prefix.lineage["held_contracts"]
    assert extended.trade_ret[:n].tolist() == pytest.approx(
        prefix.trade_ret, nan_ok=True
    )


if __name__ == "__main__":
    unittest.main()

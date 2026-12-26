"""Options analytics over stored snapshots: synthetic multi-snapshot database, no IBKR."""

from datetime import date, datetime, timedelta, timezone
import unittest

import duckdb

from backend.markets.options.analytics import AnalyticsSettings, OptionsAnalytics
from backend.markets.options.analytics import formulas as f
from backend.markets.options.analytics import queries, snapshots
from backend.markets.options.analytics.session import Session
from backend.markets.options.store import OptionsStore

FUT, OTHER_FUT = 1001, 1002


class Fixture:
    """Builds runs/contracts/observations directly in a fresh options database (a temporary storage root;
    ``path`` is a legacy options.sqlite3 path naming the root). ``db`` is an analytics Session: ``with db:`` is
    one write transaction, reads share one read connection."""

    def __init__(self, path=":memory:"):
        self.store = OptionsStore(path)
        self.db = Session(self.store)
        self.contracts = {}
        with self.db:
            for con_id, local in ((FUT, "CLZ6"), (OTHER_FUT, "CLF7")):
                self.db.execute(
                    "INSERT INTO futures_contracts(con_id,symbol,local_symbol,exchange,currency,"
                    "last_trade_date,multiplier,trading_class,first_seen_at,last_seen_at) "
                    "VALUES (?,'CL',?,'NYMEX','USD','20261120',1000,'CL','t','t')",
                    (con_id, local),
                )
        self.lo = self.expiry(FUT, "LO", "20261117", [90.0, 95.0, 100.0])
        self.weekly = self.expiry(FUT, "LO1", "20261106", [90.0, 95.0, 100.0])
        self.far = self.expiry(OTHER_FUT, "LO", "20261216", [95.0])
        self.run_id = 0

    def expiry(self, future, trading_class, expiry, strikes):
        with self.db:
            expiry_id = self.db.execute(
                "INSERT INTO option_expiries(underlying_con_id,trading_class,expiry,exchange,multiplier,"
                "first_seen_at,last_seen_at) VALUES (?,?,?,'NYMEX',1000,'t','t') RETURNING id",
                (future, trading_class, expiry),
            ).fetchone()[0]
            for strike in strikes:
                for right in "CP":
                    con_id = 10_000 * expiry_id + int(strike * 10) * 2 + (right == "P")
                    self.contracts[(expiry_id, strike, right)] = self.db.execute(
                        "INSERT INTO option_contracts(con_id,underlying_con_id,expiry_id,symbol,local_symbol,"
                        'trading_class,exchange,currency,expiry,strike,"right",multiplier,first_seen_at,last_seen_at) '
                        "VALUES (?,?,?,'CL',?,?,'NYMEX','USD',?,?,?,1000,'t','t') RETURNING id",
                        (
                            con_id,
                            future,
                            expiry_id,
                            f"{trading_class} {right}{strike}",
                            trading_class,
                            expiry,
                            strike,
                            right,
                        ),
                    ).fetchone()[0]
        return expiry_id

    def run(
        self,
        trading_date,
        time="20:00:00",
        status="ok",
        rows=None,
        price=95.0,
        expiry_id=None,
    ):
        """rows: {(strike, right): {column: value}}; default expiry is the LO monthly."""
        captured = f"{trading_date}T{time}.000Z"
        expiry_id = expiry_id or self.lo
        with self.db:
            # The id comes from the table's sequence (later inserts without an id must not collide).
            self.run_id = self.db.execute(
                "INSERT INTO option_snapshot_runs(symbol,exchange,started_at,finished_at,trading_date,"
                "status) VALUES ('CL','NYMEX',?,?,?,?) RETURNING id",
                (captured, captured, trading_date, status),
            ).fetchone()[0]
            for (strike, right), values in (rows or {}).items():
                expiry, strike = (
                    (expiry_id, strike) if not isinstance(strike, tuple) else strike
                )
                values = dict(values)
                columns = dict(
                    run_id=self.run_id,
                    option_contract_id=self.contracts[(expiry, strike, right)],
                    captured_at=values.pop("captured_at", captured),
                    trading_date=trading_date,
                    underlying_con_id=FUT,
                    underlying_price=values.pop("price", price),
                    status="partial",
                    **values,
                )
                self.db.execute(
                    f"INSERT INTO option_observations({','.join(columns)}) "
                    f"VALUES ({','.join('?' * len(columns))})",
                    tuple(columns.values()),
                )
        return self.run_id

    def analytics(self, **settings):
        return OptionsAnalytics(self.db, AnalyticsSettings(**settings))


def obs(oi=None, volume=None, iv=None, gamma=None, **extra):
    return dict(
        open_interest=oi, volume=volume, model_iv=iv, model_gamma=gamma, **extra
    )


def full_chain(oi=100.0, volume=10.0, iv=0.40, gamma=0.05):
    return {
        (k, r): obs(oi, volume, iv, gamma) for k in (90.0, 95.0, 100.0) for r in "CP"
    }


class SnapshotResolutionTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.r1 = self.fx.run("2026-09-01", rows=full_chain())
        self.r2 = self.fx.run("2026-10-05", "13:00:00", rows=full_chain())
        self.r3 = self.fx.run("2026-10-05", "20:00:00", rows=full_chain())
        self.r_empty = self.fx.run(
            "2026-10-09", rows={(95.0, "C"): obs()}
        )  # ok run, no data for LO
        self.r4 = self.fx.run("2026-10-12", rows=full_chain())
        self.r_failed = self.fx.run(
            "2026-10-12", "21:00:00", status="failed", rows=full_chain()
        )
        self.r_running = self.fx.run(
            "2026-10-12", "22:00:00", status="running", rows=full_chain()
        )
        self.a = self.fx.analytics()

    def resolved(self, **kw):
        return {
            p: (r["snapshot"] or {}).get("run_id")
            for p, r in snapshots.resolve_presets(self.fx.db, self.fx.lo, **kw).items()
        }

    def test_current_and_previous(self):
        got = self.resolved()
        self.assertEqual(
            got["current"], self.r4
        )  # failed / running / empty runs never count
        self.assertEqual(
            got["previous"], self.r3
        )  # latest snapshot of the previous trading date

    def test_previous_is_the_prior_trading_date(self):
        # r2 (13:00) and r3 (20:00) share 2026-10-05: previous skips the same-day r2 (OI changes daily).
        got = self.resolved(as_of="2026-10-05T23:00:00Z")
        self.assertEqual((got["current"], got["previous"]), (self.r3, self.r1))
        result = snapshots.resolve(
            self.fx.db, self.fx.lo, "previous", as_of="2026-10-05T23:00:00Z"
        )
        self.assertEqual(result["requested_date"], "2026-10-05")
        # The same-day snapshot stays reachable as a datetime target.
        self.assertEqual(
            snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-05T19:59:59Z")[
                "snapshot"
            ]["run_id"],
            self.r2,
        )
        first = snapshots.resolve(
            self.fx.db, self.fx.lo, "previous", as_of="2026-09-01T23:00:00Z"
        )
        self.assertEqual((first["status"], first["snapshot"]), ("no_data", None))

    def test_one_week(self):
        result = snapshots.resolve(self.fx.db, self.fx.lo, "1w")
        self.assertEqual(result["requested_date"], "2026-10-05")
        self.assertEqual(
            result["snapshot"]["run_id"], self.r3
        )  # latest snapshot of that date
        self.assertEqual(result["snapshot"]["captured_at"], "2026-10-05T20:00:00.000Z")

    def test_one_month(self):
        result = snapshots.resolve(self.fx.db, self.fx.lo, "1m")
        self.assertEqual(result["requested_date"], "2026-09-12")
        self.assertEqual(result["snapshot"]["run_id"], self.r1)  # nearest at or before
        self.assertEqual(result["snapshot"]["trading_date"], "2026-09-01")
        self.assertEqual(
            snapshots.minus_months(date(2026, 3, 31), 1), date(2026, 2, 28)
        )
        self.assertEqual(
            snapshots.minus_months(date(2026, 1, 15), 1), date(2025, 12, 15)
        )

    def test_target_date_and_time(self):
        self.assertEqual(
            snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-06")["snapshot"][
                "run_id"
            ],
            self.r3,
        )
        self.assertEqual(
            snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-05T15:00:00Z")[
                "snapshot"
            ]["run_id"],
            self.r2,
        )
        missing = snapshots.resolve(self.fx.db, self.fx.lo, "2026-08-01")
        self.assertEqual((missing["status"], missing["snapshot"]), ("no_data", None))

    def test_as_of_is_compared_in_utc(self):
        # r3 was captured 2026-10-05T20:00:00.000Z; all of these mean "before r3" or "at r3".
        for as_of, expected in (
            ("2026-10-05T21:59:00+02:00", self.r2),
            ("2026-10-05T19:59:59.999Z", self.r2),
            ("2026-10-05T19:59:59", self.r2),
            ("2026-10-05T22:00:00+02:00", self.r3),
            (
                datetime(2026, 10, 5, 16, 0, tzinfo=timezone(timedelta(hours=-4))),
                self.r3,
            ),
        ):
            self.assertEqual(self.resolved(as_of=as_of)["current"], expected, as_of)
        target = snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-05T21:59:00+02:00")
        self.assertEqual(
            (target["snapshot"]["run_id"], target["requested_at"]),
            (self.r2, "2026-10-05T19:59:00.000Z"),
        )
        term = self.a.term_structure(
            "CL", as_of="2026-10-05T21:59:00+02:00", scope="all"
        )
        self.assertEqual(term["reference"]["run_id"], self.r2)

    def test_catalog_is_idempotent_and_follows_status_changes(self):
        self.assertEqual(snapshots.refresh_catalog(self.fx.db), 0)
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_snapshot_runs SET status='aborted', finished_at='x' WHERE id=?",
                (self.r4,),
            )
        self.assertEqual(snapshots.refresh_catalog(self.fx.db), 1)
        self.assertEqual(self.resolved()["current"], self.r3)
        with (
            self.fx.db
        ):  # a run finishing later is catalogued once it is no longer running
            self.fx.db.execute(
                "UPDATE option_snapshot_runs SET status='ok', finished_at='y' WHERE id=?",
                (self.r_running,),
            )
        snapshots.refresh_catalog(self.fx.db)
        self.assertEqual(self.resolved()["current"], self.r_running)


class NoHistoryTests(unittest.TestCase):
    def test_single_snapshot_has_no_comparisons(self):
        fx = Fixture()
        fx.run("2026-10-12", rows=full_chain())
        resolved = fx.analytics().snapshots((FUT, "20261117"))["snapshots"]
        self.assertEqual(resolved["current"]["status"], "ok")
        for preset in ("previous", "1w", "1m"):
            self.assertEqual(resolved[preset]["status"], "no_data")
            self.assertIsNone(resolved[preset]["snapshot"])
            self.assertTrue(resolved[preset]["reason"])
        row = fx.analytics().chain((FUT, "20261117"))["contracts"][0]
        self.assertIsNone(row["oi_change_previous"])
        self.assertEqual(row["oi_change_flag_1w"], "no_base")
        self.assertIsNone(row["volume_spike"])
        self.assertEqual(row["volume_spike_flag"], "insufficient_history")

    def test_expiry_without_any_data(self):
        fx = Fixture()
        fx.run("2026-10-12", rows=full_chain())
        a = fx.analytics()
        for result in (
            a.chain(("CLF7", "20261216")),
            a.strikes(("CLF7", "20261216")),
            a.smile(("CLF7", "20261216")),
            a.heatmap(("CLF7", "20261216"), "oi"),
            a.strike_history(("CLF7", "20261216"), 95, "C"),
        ):
            self.assertEqual(result["status"], "no_data")
        term = a.term_structure("CL", scope="all")
        self.assertEqual(
            {r["expiry"]: r["status"] for r in term["rows"]}["20261117"], "ok"
        )

    def test_empty_database(self):
        self.assertEqual(
            Fixture().analytics().term_structure("CL")["status"], "no_data"
        )

    def test_unknown_or_ambiguous_expiry(self):
        a = Fixture().analytics()
        with self.assertRaises(LookupError):
            a.expiry("CLZ6", "20991231")


class FormulaTests(unittest.TestCase):
    def test_moneyness(self):
        self.assertAlmostEqual(f.moneyness(90.0, 100.0), 0.9)
        self.assertAlmostEqual(f.moneyness_pct(105.0, 100.0), 5.0)
        self.assertIsNone(f.moneyness(90.0, None))
        self.assertIsNone(f.moneyness(90.0, 0.0))

    def test_canonical_iv_fallback(self):
        self.assertEqual(
            f.canonical_iv(
                dict(model_iv=0.45, bid_iv=0.40, ask_iv=0.50, implied_volatility=0.6)
            ),
            (0.45, "model"),
        )
        self.assertEqual(
            f.canonical_iv(dict(model_iv=None, bid_iv=0.40, ask_iv=0.50)),
            (0.45, "bid_ask_mid"),
        )
        self.assertEqual(
            f.canonical_iv(
                dict(model_iv=-1.0, bid_iv=0.50, ask_iv=0.40, implied_volatility=0.42)
            ),
            (0.42, "tick24"),
        )  # invalid model, inverted bid/ask
        self.assertEqual(
            f.canonical_iv(dict(bid_iv=0.40, implied_volatility=0.42)), (0.42, "tick24")
        )
        self.assertEqual(
            f.canonical_iv(dict(last_iv=0.5)), (None, None)
        )  # last_iv is never used

    def test_canonical_iv_sql_matches_python(self):
        db = duckdb.connect()
        db.execute(
            "CREATE TABLE o(model_iv DOUBLE, bid_iv DOUBLE, ask_iv DOUBLE, implied_volatility DOUBLE, "
            "last_iv DOUBLE)"
        )
        cases = [
            (0.45, 0.4, 0.5, 0.6, None),
            (None, 0.4, 0.5, None, None),
            (0.0, 0.5, 0.4, 0.42, None),
            (None, None, 0.5, None, 0.3),
            (None, None, None, None, 0.3),
            (None, 0.4, 0.4, None, None),
            (float("nan"), 0.4, 0.5, None, None),
            (float("inf"), 0.4, float("inf"), 0.42, None),
            (None, None, None, float("inf"), None),
        ]
        db.executemany("INSERT INTO o VALUES (?,?,?,?,?)", cases)
        sql = db.execute(
            f"SELECT {f.canonical_iv_sql('o')}, {f.iv_source_sql('o')} FROM o"
        ).fetchall()
        keys = ("model_iv", "bid_iv", "ask_iv", "implied_volatility", "last_iv")
        self.assertEqual(sql, [f.canonical_iv(dict(zip(keys, c))) for c in cases])

    def test_canonical_greek_sql_matches_python(self):
        cases = [
            (0.25, 0.4, 0.6, (0.25, "model")),
            (50, 0.4, 0.6, (0.5, "bid_ask_mean")),
            (None, 0.4, 0.6, (0.5, "bid_ask_mean")),
            (None, 1.1, -0.5, (None, None)),
            (None, 0.5, -1.1, (None, None)),
            (50, 50, -50, (None, None)),
            (None, None, 0.5, (None, None)),
            (-1, None, None, (-1, "model")),
            (1, None, None, (1, "model")),
            (None, -1, 1, (0, "bid_ask_mean")),
            (0, 0.4, 0.6, (0, "model")),
            (float("nan"), 0.4, 0.6, (0.5, "bid_ask_mean")),
            (float("inf"), 0.5, float("-inf"), (None, None)),
            (-2, -0.4, -0.6, (-0.5, "bid_ask_mean")),
            (float(2**31 - 1), -0.4, float(2**63 - 1), (None, None)),
            (1.7976931348623157e308, 0.4, 0.6, (0.5, "bid_ask_mean")),
        ]
        with duckdb.connect() as db:
            db.execute(
                "CREATE TABLE o(id INTEGER, model_delta DOUBLE, bid_delta DOUBLE, ask_delta DOUBLE)"
            )
            db.executemany(
                "INSERT INTO o VALUES (?,?,?,?)",
                [(i, *case[:3]) for i, case in enumerate(cases)],
            )
            sql = db.execute(
                f"SELECT {f.canonical_greek_sql('delta')}, {f.canonical_greek_source_sql('delta')} FROM o ORDER BY id"
            ).fetchall()
        keys = ("model_delta", "bid_delta", "ask_delta")
        expected = [case[3] for case in cases]
        self.assertEqual(sql, expected)
        self.assertEqual(
            [
                f.canonical_greek_with_source(dict(zip(keys, row[:3])), "delta")
                for row in cases
            ],
            expected,
        )

    def test_oi_change_and_percentage(self):
        self.assertEqual(
            f.oi_change(150.0, 100.0), dict(change=50.0, pct=50.0, flag=None)
        )
        self.assertEqual(
            f.oi_change(80.0, 100.0), dict(change=-20.0, pct=-20.0, flag=None)
        )
        self.assertEqual(
            f.oi_change(50.0, 0.0), dict(change=50.0, pct=None, flag="from_zero")
        )
        self.assertEqual(
            f.oi_change(0.0, 0.0), dict(change=0.0, pct=None, flag="zero_to_zero")
        )

    def test_null_oi(self):
        self.assertEqual(
            f.oi_change(150.0, None), dict(change=None, pct=None, flag="no_base")
        )
        self.assertEqual(
            f.oi_change(None, 100.0), dict(change=None, pct=None, flag="no_current")
        )

    def test_iv_difference(self):
        result = f.iv_change(0.54, 0.47)
        self.assertAlmostEqual(result["change"], 0.07)
        self.assertAlmostEqual(result["vol_points"], 7.0)
        self.assertEqual(
            f.iv_change(0.54, None), dict(change=None, vol_points=None, flag="no_base")
        )

    def test_volume_spike(self):
        kw = dict(min_periods=3, min_baseline=1.0)
        self.assertEqual(f.volume_spike(50.0, 10.0, 5, **kw), (5.0, None))
        self.assertEqual(
            f.volume_spike(50.0, 10.0, 2, **kw), (None, "insufficient_history")
        )
        self.assertEqual(f.volume_spike(50.0, 0.0, 5, **kw), (None, "zero_baseline"))
        self.assertEqual(f.volume_spike(50.0, 0.2, 5, **kw), (None, "low_baseline"))
        self.assertEqual(f.volume_spike(None, 10.0, 5, **kw), (None, "no_current"))
        self.assertEqual(f.volume_oi_ratio(30.0, 60.0), 0.5)
        self.assertIsNone(f.volume_oi_ratio(30.0, 0.0))
        self.assertIsNone(f.volume_oi_ratio(None, 60.0))

    def test_gamma_oi_and_exposures(self):
        self.assertAlmostEqual(f.gamma_oi(0.05, 200.0), 10.0)
        self.assertIsNone(f.gamma_oi(None, 200.0))
        self.assertIsNone(f.gamma_oi(0.05, None))
        gross = f.gross_gamma_exposure(0.05, 200.0, 1000.0, 100.0)
        self.assertAlmostEqual(
            gross, 0.05 * 200 * 1000 * 100 * 100 * 0.01
        )  # 1,000,000 USD per 1% move
        self.assertIsNone(f.gross_gamma_exposure(0.05, 200.0, None, 100.0))
        self.assertEqual(f.signed_gex_proxy(gross, "C"), gross)
        self.assertEqual(f.signed_gex_proxy(gross, "P"), -gross)
        self.assertIsNone(f.signed_gex_proxy(None, "C"))

    def test_otm_smile_point(self):
        band = 0.01
        self.assertEqual(f.smile_point(90.0, 100.0, 0.30, 0.50, band), (0.50, "P"))
        self.assertEqual(f.smile_point(110.0, 100.0, 0.30, 0.50, band), (0.30, "C"))
        self.assertEqual(f.smile_point(100.0, 100.0, 0.30, 0.50, band), (0.40, "blend"))
        iv, source = f.smile_point(100.5, 100.0, 0.30, 0.50, band)  # w_call = 0.75
        self.assertAlmostEqual(iv, 0.35)
        self.assertEqual(source, "blend")
        self.assertEqual(
            f.smile_point(100.5, 100.0, None, 0.50, band), (0.50, "P")
        )  # ATM fallback
        self.assertEqual(
            f.smile_point(110.0, 100.0, None, 0.50, band), (None, None)
        )  # never the ITM side
        self.assertEqual(f.smile_point(100.0, 100.0, 0.30, 0.50, 0), (0.40, "blend"))
        self.assertEqual(f.smile_point(99.9, 100.0, 0.30, 0.50, 0), (0.50, "P"))
        self.assertAlmostEqual(f.interpolate_at([(90, 0.5), (100, 0.4)], 95), 0.45)
        self.assertIsNone(f.interpolate_at([(90, 0.5), (100, 0.4)], 101))


class ChainTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        base = full_chain(oi=100.0)
        base[(95.0, "C")] = obs(None, 5.0, 0.47, 0.05)  # NULL historical OI
        base[(100.0, "P")] = obs(0.0, 5.0, 0.47, 0.05)  # zero historical OI
        self.fx.run("2026-10-02", rows=base)
        self.fx.run("2026-10-05", rows=full_chain(oi=100.0, iv=0.47))
        current = full_chain(oi=150.0, volume=40.0, iv=0.54, gamma=0.05)
        current[(90.0, "P")] = obs(None, None, None, None)
        current[(100.0, "P")] = obs(25.0, 3.0, 0.60, 0.04)
        # Other expiry in the same run must never leak into this expiry.
        current.update({((self.fx.weekly, 95.0), "C"): obs(9999.0, 9999.0, 0.99, 0.5)})
        self.fx.run("2026-10-12", rows=current, price=96.0)
        self.a = self.fx.analytics()
        self.chain = {
            (r["strike"], r["right"]): r
            for r in self.a.chain(("CLZ6", "20261117"))["contracts"]
        }

    def test_moneyness_in_chain(self):
        self.assertAlmostEqual(self.chain[(90.0, "C")]["moneyness"], 90.0 / 96.0)
        self.assertAlmostEqual(
            self.chain[(100.0, "C")]["moneyness_pct"], (100.0 / 96.0 - 1) * 100
        )

    def test_oi_delta_and_pct(self):
        row = self.chain[(90.0, "C")]
        self.assertEqual(
            (
                row["oi_previous"],
                row["oi_change_previous"],
                row["oi_change_pct_previous"],
            ),
            (100.0, 50.0, 50.0),
        )
        self.assertEqual(row["oi_change_1w"], 50.0)  # 2026-10-05
        self.assertIsNone(row["oi_change_1m"])  # no snapshot on/before 2026-09-12

    def test_null_and_zero_oi(self):
        null_base = self.chain[(95.0, "C")]
        self.assertEqual(null_base["oi_change_previous"], 50.0)
        self.assertEqual(
            null_base["oi_change_1w"], 50.0
        )  # 1W resolves to 2026-10-05, which has OI
        week = self.a.chain(("CLZ6", "20261117"), as_of="2026-10-05T23:00:00Z")[
            "contracts"
        ]
        week = {(r["strike"], r["right"]): r for r in week}
        self.assertIsNone(
            week[(95.0, "C")]["oi_change_previous"]
        )  # historical NULL -> NULL
        self.assertEqual(week[(95.0, "C")]["oi_change_flag_previous"], "no_base")
        self.assertEqual(
            week[(100.0, "P")]["oi_change_previous"], 100.0
        )  # from zero: change yes,
        self.assertIsNone(week[(100.0, "P")]["oi_change_pct_previous"])  # percentage no
        self.assertEqual(week[(100.0, "P")]["oi_change_flag_previous"], "from_zero")
        missing_now = self.chain[(90.0, "P")]
        self.assertIsNone(missing_now["open_interest"])
        self.assertIsNone(missing_now["oi_change_previous"])
        self.assertIsNone(missing_now["gamma_oi"])

    def test_iv_change_in_chain(self):
        row = self.chain[(90.0, "C")]
        self.assertAlmostEqual(row["iv_change_previous"], 0.07)
        self.assertAlmostEqual(row["iv_change_vol_points_previous"], 7.0)
        self.assertEqual(row["iv_source"], "model")

    def test_gamma_measures_match_formulas(self):
        row = self.chain[(100.0, "P")]
        self.assertAlmostEqual(row["gamma_oi"], f.gamma_oi(0.04, 25.0))
        gross = f.gross_gamma_exposure(0.04, 25.0, 1000.0, 96.0)
        self.assertAlmostEqual(row["gross_gamma_exposure"], gross)
        self.assertAlmostEqual(row["signed_gex_proxy"], -gross)
        self.assertAlmostEqual(
            self.chain[(100.0, "C")]["signed_gex_proxy"],
            f.gross_gamma_exposure(0.05, 150.0, 1000.0, 96.0),
        )

    def test_volume_oi(self):
        self.assertAlmostEqual(self.chain[(90.0, "C")]["volume_oi"], 40.0 / 150.0)

    def test_expiries_are_not_mixed(self):
        self.assertEqual(len(self.chain), 6)
        self.assertNotIn(9999.0, [r["open_interest"] for r in self.chain.values()])


class VolumeBaselineTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        for day, vol in (
            ("2026-10-01", 10.0),
            ("2026-10-02", 20.0),
            ("2026-10-05", 30.0),
            ("2026-10-06", 40.0),
        ):
            self.fx.run(
                day,
                "14:00:00",
                rows={(95.0, "C"): obs(100.0, 999.0), (95.0, "P"): obs(100.0, 1.0)},
            )
            self.fx.run(
                day,
                "20:00:00",
                rows={(95.0, "C"): obs(100.0, vol), (95.0, "P"): obs(100.0, 0.0)},
            )
        self.fx.run(
            "2026-10-07", "14:00:00", rows={(95.0, "C"): obs(100.0, 777.0)}
        )  # same trading date as current
        self.fx.run(
            "2026-10-07",
            "20:00:00",
            rows={(95.0, "C"): obs(100.0, 105.0), (95.0, "P"): obs(100.0, 4.0)},
        )

    def test_trailing_average_uses_last_snapshot_per_prior_trading_date(self):
        a = self.fx.analytics(volume_lookback=3, volume_min_periods=3)
        chain = a.chain(("CLZ6", "20261117"))
        row = {r["right"]: r for r in chain["contracts"]}["C"]
        self.assertEqual(
            chain["baseline"]["trading_dates"],
            ["2026-10-02", "2026-10-05", "2026-10-06"],
        )
        self.assertAlmostEqual(
            row["volume_baseline_mean"], 30.0
        )  # (20+30+40)/3; intraday & current day excluded
        self.assertEqual(row["volume_baseline_count"], 3)
        self.assertAlmostEqual(row["volume_spike"], 3.5)

    def test_default_lookback_and_min_periods(self):
        a = (
            self.fx.analytics()
        )  # lookback 20, min periods 5: only 4 prior trading dates exist
        row = {r["right"]: r for r in a.chain(("CLZ6", "20261117"))["contracts"]}["C"]
        self.assertEqual(
            (row["volume_baseline_count"], row["volume_baseline_mean"]), (4, 25.0)
        )
        self.assertEqual(
            (row["volume_spike"], row["volume_spike_flag"]),
            (None, "insufficient_history"),
        )

    def test_intraday_current_uses_same_session_time(self):
        # Current = the 14:00Z (10:00 ET) snapshot of 2026-10-07: compared with the 14:00Z snapshots of
        # prior dates, not with their full sessions.
        a = self.fx.analytics(volume_lookback=3, volume_min_periods=3)
        chain = a.chain(("CLZ6", "20261117"), as_of="2026-10-07T15:00:00Z")
        row = {r["right"]: r for r in chain["contracts"]}["C"]
        self.assertEqual(
            chain["baseline"]["captured_at"],
            [f"{d}T14:00:00.000Z" for d in ("2026-10-02", "2026-10-05", "2026-10-06")],
        )
        self.assertEqual(chain["baseline"]["current_seconds_to_close"], 7 * 3600)
        self.assertAlmostEqual(row["volume_baseline_mean"], 999.0)
        self.assertAlmostEqual(row["volume_spike"], 777.0 / 999.0)

    def test_dates_without_a_snapshot_near_the_session_time_are_skipped(self):
        fx = Fixture()
        fx.run("2026-10-05", "20:00:00", rows={(95.0, "C"): obs(100.0, 30.0)})
        fx.run(
            "2026-10-06", "14:00:00", rows={(95.0, "C"): obs(100.0, 5.0)}
        )  # only a morning snapshot
        fx.run("2026-10-07", "20:30:00", rows={(95.0, "C"): obs(100.0, 60.0)})
        chain = fx.analytics(volume_lookback=2, volume_min_periods=1).chain(
            ("CLZ6", "20261117")
        )
        row = {r["right"]: r for r in chain["contracts"]}["C"]
        self.assertEqual(chain["baseline"]["trading_dates"], ["2026-10-05"])
        self.assertEqual(chain["baseline"]["unmatched_trading_dates"], ["2026-10-06"])
        self.assertEqual((row["volume_baseline_count"], row["volume_spike"]), (1, 2.0))
        loose = fx.analytics(
            volume_lookback=2, volume_min_periods=1, volume_time_tolerance_minutes=None
        )
        self.assertEqual(
            loose.chain(("CLZ6", "20261117"))["baseline"]["trading_dates"],
            ["2026-10-05", "2026-10-06"],
        )

    def test_session_clock(self):
        snap = dict(
            trading_date="2026-10-07", captured_at="2026-10-07T20:00:00.000Z"
        )  # 16:00 EDT
        self.assertEqual(snapshots.seconds_to_close(snap), 3600)
        self.assertEqual(
            snapshots.seconds_to_close(
                dict(snap, captured_at="2026-10-07T21:30:00.000Z")
            ),
            0,
        )  # after close
        sunday = dict(
            trading_date="2026-10-12", captured_at="2026-10-11T22:00:00.000Z"
        )  # Sunday 18:00 EDT open
        self.assertEqual(snapshots.seconds_to_close(sunday), 23 * 3600)
        winter = dict(
            trading_date="2026-12-07", captured_at="2026-12-07T21:00:00.000Z"
        )  # 16:00 EST
        self.assertEqual(snapshots.seconds_to_close(winter), 3600)

    def test_zero_baseline(self):
        a = self.fx.analytics(volume_lookback=4, volume_min_periods=2)
        row = {r["right"]: r for r in a.chain(("CLZ6", "20261117"))["contracts"]}["P"]
        self.assertEqual(
            (row["volume_spike"], row["volume_spike_flag"]), (None, "zero_baseline")
        )

    def test_strike_level_spikes(self):
        a = self.fx.analytics(volume_lookback=3, volume_min_periods=3)
        row = a.strikes(("CLZ6", "20261117"))["strikes"][0]
        self.assertAlmostEqual(row["call_volume_spike"], 3.5)
        self.assertEqual(row["put_volume_spike_flag"], "zero_baseline")
        self.assertAlmostEqual(
            row["volume_spike"], 109.0 / 30.0
        )  # combined: 105+4 vs (20+30+40)/3 + 0


class AggregationTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        rows = {
            (90.0, "C"): obs(10.0, 1.0, 0.50, 0.01),
            (90.0, "P"): obs(300.0, 50.0, 0.52, 0.02),
            (95.0, "C"): obs(200.0, 20.0, 0.45, 0.06),
            (95.0, "P"): obs(100.0, 30.0, 0.46, 0.06),
            (100.0, "C"): obs(400.0, 80.0, 0.48, 0.03),
            (100.0, "P"): obs(None, 5.0, 0.49, 0.03),
        }
        self.fx.run("2026-10-09", rows={k: obs(100.0, 1.0, 0.40, 0.05) for k in rows})
        self.fx.run("2026-10-12", rows=rows, price=95.0)
        self.a = self.fx.analytics()
        self.strikes = {
            r["strike"]: r for r in self.a.strikes(("CLZ6", "20261117"))["strikes"]
        }

    def test_call_put_combined_by_strike(self):
        s = self.strikes[95.0]
        self.assertEqual(
            (s["call_open_interest"], s["put_open_interest"], s["open_interest"]),
            (200.0, 100.0, 300.0),
        )
        self.assertEqual(
            (s["call_volume"], s["put_volume"], s["volume"]), (20.0, 30.0, 50.0)
        )
        self.assertEqual(
            (
                s["call_oi_change_previous"],
                s["put_oi_change_previous"],
                s["oi_change_previous"],
            ),
            (100.0, 0.0, 100.0),
        )
        gross_c, gross_p = (
            f.gross_gamma_exposure(0.06, oi, 1000.0, 95.0) for oi in (200.0, 100.0)
        )
        self.assertAlmostEqual(s["gross_gamma_exposure"], gross_c + gross_p)
        self.assertAlmostEqual(s["signed_gex_proxy"], gross_c - gross_p)
        self.assertAlmostEqual(s["gamma_oi"], 0.06 * 300)
        self.assertEqual((s["call_gamma"], s["put_gamma"]), (0.06, 0.06))
        self.assertAlmostEqual(s["iv"], 0.455)  # ATM blend of 0.45 / 0.46
        self.assertEqual(s["iv_source_right"], "blend")
        self.assertEqual(self.strikes[90.0]["iv"], 0.52)  # OTM put
        self.assertEqual(self.strikes[100.0]["iv"], 0.48)  # OTM call

    def test_combined_is_null_when_a_side_is_missing(self):
        s = self.strikes[100.0]
        self.assertEqual(s["call_open_interest"], 400.0)
        self.assertIsNone(s["open_interest"])
        self.assertIsNone(s["oi_change_previous"])
        self.assertIsNone(s["gross_gamma_exposure"])
        self.assertEqual(s["volume"], 85.0)

    def test_expiry_totals_and_ratio(self):
        row = {
            r["expiry"]: r for r in self.a.term_structure("CL", scope="all")["rows"]
        }["20261117"]
        self.assertEqual(
            (row["call_open_interest"], row["put_open_interest"]), (610.0, 400.0)
        )
        self.assertEqual(
            (row["put_open_interest_count"], row["call_open_interest_count"]), (2, 3)
        )  # coverage
        self.assertAlmostEqual(row["put_call_oi_ratio"], 400.0 / 610.0)
        self.assertEqual((row["call_volume"], row["put_volume"]), (101.0, 85.0))
        self.assertAlmostEqual(row["atm_iv"], 0.455)
        self.assertEqual(row["dte"], 36)

    def test_movers_by_side(self):
        calls = self.a.movers(("CLZ6", "20261117"), "oi", "calls")["rows"]
        self.assertEqual([r["strike"] for r in calls], [100.0, 95.0, 90.0])
        puts = self.a.movers(("CLZ6", "20261117"), "oi_increase", "puts")["rows"]
        self.assertEqual(
            [(r["strike"], r["rank_value"]) for r in puts], [(90.0, 200.0)]
        )  # 95P unchanged, 100P NULL
        decreases = self.a.movers(("CLZ6", "20261117"), "oi_decrease", "calls")["rows"]
        self.assertEqual(
            [(r["strike"], r["rank_value"]) for r in decreases], [(90.0, -90.0)]
        )
        combined = self.a.movers(("CLZ6", "20261117"), "volume", "combined", limit=2)[
            "rows"
        ]
        self.assertEqual(
            [(r["strike"], r["volume"]) for r in combined],
            [(100.0, 85.0), (90.0, 51.0)],
        )
        gex = self.a.movers(("CLZ6", "20261117"), "signed_gex_abs", "combined")["rows"]
        self.assertEqual(gex[0]["strike"], 95.0)
        iv_up = self.a.movers(("CLZ6", "20261117"), "iv_increase", "combined")["rows"]
        self.assertEqual(iv_up[0]["strike"], 90.0)

    def test_smile_output(self):
        smile = self.a.smile(("CLZ6", "20261117"))
        points = {p["strike"]: p for p in smile["points"]}
        self.assertEqual(points[90.0]["source_right"], "P")
        self.assertEqual(points[100.0]["source_right"], "C")
        self.assertEqual(set(points[95.0]["raw"]), {"C", "P"})
        self.assertEqual(points[95.0]["raw"]["C"]["iv_source"], "model")
        self.assertAlmostEqual(smile["atm_iv"], 0.455)
        previous = self.a.smile(("CLZ6", "20261117"), "previous")
        self.assertEqual(previous["snapshot"]["snapshot"]["trading_date"], "2026-10-09")
        self.assertEqual(self.a.smile(("CLZ6", "20261117"), "1m")["status"], "no_data")


class HistoryAndHeatmapTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        # Inserted out of chronological order; one failed run in between.
        self.late = self.fx.run(
            "2026-10-12", rows={(95.0, "C"): obs(300.0, 30.0, 0.50, 0.05)}, price=97.0
        )
        self.early = self.fx.run(
            "2026-10-05",
            rows={
                (95.0, "C"): obs(100.0, 10.0, 0.40, 0.05),
                (90.0, "P"): obs(50.0, 5.0, 0.6, 0.02),
            },
            price=95.0,
        )
        self.fx.run("2026-10-07", status="failed", rows={(95.0, "C"): obs(999.0)})
        self.mid = self.fx.run(
            "2026-10-06", rows={(95.0, "C"): obs(200.0, 20.0, 0.45, 0.05)}, price=96.0
        )
        self.a = self.fx.analytics()

    def test_strike_history_ordering(self):
        history = self.a.strike_history(("CLZ6", "20261117"), 95, "C")["history"]
        self.assertEqual(
            [h["run_id"] for h in history], [self.early, self.mid, self.late]
        )
        self.assertEqual([h["open_interest"] for h in history], [100.0, 200.0, 300.0])
        self.assertEqual([h["future_price"] for h in history], [95.0, 96.0, 97.0])
        h = history[-1]
        self.assertAlmostEqual(h["gamma_oi"], 15.0)
        self.assertAlmostEqual(
            h["signed_gex_proxy"], f.gross_gamma_exposure(0.05, 300.0, 1000.0, 97.0)
        )
        for key in (
            "captured_at",
            "volume",
            "iv",
            "delta",
            "gamma",
            "theta",
            "vega",
            "gross_gamma_exposure",
        ):
            self.assertIn(key, h)
        ranged = self.a.strike_history(
            ("CLZ6", "20261117"), 95, "C", start="2026-10-06", end="2026-10-06"
        )["history"]
        self.assertEqual([h["run_id"] for h in ranged], [self.mid])

    def test_heatmap(self):
        heat = self.a.heatmap(("CLZ6", "20261117"), "oi", "calls")
        self.assertEqual(
            [x["trading_date"] for x in heat["x"]],
            ["2026-10-05", "2026-10-06", "2026-10-12"],
        )
        self.assertEqual(heat["y"], [95.0])
        self.assertEqual(heat["values"], [[100.0, 200.0, 300.0]])
        change = self.a.heatmap(
            ("CLZ6", "20261117"), "oi_change", "calls", start="2026-10-06"
        )
        self.assertEqual(
            change["values"], [[100.0, 100.0]]
        )  # first column compares with 2026-10-05
        puts = self.a.heatmap(("CLZ6", "20261117"), "oi_change", "puts")
        self.assertEqual(
            puts["y"], []
        )  # 90P only observed once: no change ever, row dropped
        iv = self.a.heatmap(("CLZ6", "20261117"), "iv_change", "calls")
        self.assertEqual(
            [None if v is None else round(v, 4) for v in iv["values"][0]],
            [None, 0.05, 0.05],
        )
        with self.assertRaises(ValueError):
            self.a.heatmap(("CLZ6", "20261117"), "nonsense")

    def test_snapshot_heatmap_oi_change_is_against_prior_trading_date(self):
        fx = Fixture()
        fx.run("2026-10-05", rows={(95.0, "C"): obs(100.0, iv=0.40)})
        fx.run("2026-10-06", "14:00:00", rows={(95.0, "C"): obs(150.0, iv=0.42)})
        fx.run("2026-10-06", "20:00:00", rows={(95.0, "C"): obs(150.0, iv=0.45)})
        a = fx.analytics()
        oi = a.heatmap(
            ("CLZ6", "20261117"),
            "oi_change",
            "calls",
            granularity="snapshot",
            start="2026-10-06",
        )
        self.assertEqual(
            oi["values"], [[50.0, 50.0]]
        )  # both 10-06 snapshots vs 10-05, not 0 intraday
        iv = a.heatmap(
            ("CLZ6", "20261117"),
            "iv_change",
            "calls",
            granularity="snapshot",
            start="2026-10-06",
        )
        self.assertEqual(
            [round(v, 4) for v in iv["values"][0]], [0.02, 0.03]
        )  # previous column

    def test_heatmap_volume_spike_uses_trailing_daily_baseline(self):
        fx = Fixture()
        for day, vol in (
            ("2026-10-01", 10.0),
            ("2026-10-02", 20.0),
            ("2026-10-05", 30.0),
            ("2026-10-06", 80.0),
        ):
            fx.run(
                day, "14:00:00", rows={(95.0, "C"): obs(100.0, 999.0)}
            )  # intraday: not a baseline
            fx.run(day, "20:00:00", rows={(95.0, "C"): obs(100.0, vol)})
        a = fx.analytics(volume_lookback=2, volume_min_periods=2)
        heat = a.heatmap(
            ("CLZ6", "20261117"), "volume_spike", "calls", start="2026-10-05"
        )
        self.assertEqual(
            [x["trading_date"] for x in heat["x"]], ["2026-10-05", "2026-10-06"]
        )
        # 10-05: 30 / mean(10, 20); 10-06: 80 / mean(20, 30)
        self.assertEqual([round(v, 4) for v in heat["values"][0]], [2.0, 3.2])
        first = a.heatmap(("CLZ6", "20261117"), "volume_spike", "calls")
        self.assertEqual(first["values"][0][:2], [None, None])  # not enough history yet


class HotQueryTests(unittest.TestCase):
    def test_hot_queries_run_on_one_read_connection(self):
        # (The SQLite EXPLAIN QUERY PLAN index checks do not apply to DuckDB.)
        fx = Fixture()
        run = fx.run("2026-10-12", rows=full_chain())
        snapshots.refresh_catalog(fx.db)
        self.assertTrue(
            queries.chain_rows(fx.db, fx.lo, run, {"previous": None}, [run])
        )
        self.assertTrue(queries.strike_rows(fx.db, [(fx.lo, run)]))
        self.assertTrue(queries.expiry_totals(fx.db, [(fx.lo, run)]))
        self.assertTrue(queries.contract_history(fx.db, fx.lo, 95.0, "C"))
        self.assertEqual(snapshots.latest_snapshot(fx.db, fx.lo)["run_id"], run)
        fx.db.close()


if __name__ == "__main__":
    unittest.main()

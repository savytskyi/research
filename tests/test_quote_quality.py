"""All-listed vs active-market quote coverage (options/quote_quality.py): only provably inactive expiry groups leave
the active-market denominator; failures, missing metadata, outages and expiries that lost their quotes never do."""

import json
from pathlib import Path
import tempfile
import unittest

from backend.markets.options.quote_quality import RULE, assess
from backend.markets.options.store import OptionsStore
from backend.markets.options.duck import OneShot  # noqa: E402

BAND, MIN = 0.05, 0.8
PRICE = 60.0


class QuoteQualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OptionsStore(Path(self.temp.name) / "options.sqlite3")
        self.addCleanup(self.store.close)
        self.db = OneShot(self.store)
        self.db.execute(
            "INSERT INTO futures_contracts(con_id, symbol, local_symbol, exchange, currency, last_trade_date, "
            "first_seen_at, last_seen_at) VALUES (1, 'CL', 'CLF7', 'NYMEX', 'USD', '20261218', 'x', 'x')"
        )
        self.next_contract = 1000
        self.contracts = {}

    def run_row(self, run_id, status="partial", started="2026-11-13T13:00:00+00:00"):
        self.db.execute(
            "INSERT INTO option_snapshot_runs(id, symbol, exchange, started_at, finished_at, trading_date, status) "
            "VALUES (?, 'CL', 'NYMEX', ?, ?, '2026-11-13', ?)",
            (run_id, started, started, status),
        )

    def group(self, expiry, trading_class, n=10):
        if (expiry, trading_class) in self.contracts:
            return self.contracts[(expiry, trading_class)]
        cur = self.db.execute(
            "INSERT INTO option_expiries(underlying_con_id, trading_class, expiry, exchange, first_seen_at, "
            "last_seen_at) VALUES (1, ?, ?, 'NYMEX', '2026-11-12', 'x') RETURNING id",
            (trading_class, expiry),
        )
        expiry_id = cur.fetchone()[0]
        ids = []
        for i in range(n):  # strikes 57.5 .. 62 around 60: all near money
            self.next_contract += 1
            cid = self.db.execute(
                "INSERT INTO option_contracts(con_id, underlying_con_id, expiry_id, symbol, local_symbol, trading_class, exchange, "
                "currency, expiry, strike, \"right\", first_seen_at, last_seen_at) VALUES (?, 1, ?, 'CL', ?, ?, 'NYMEX', 'USD', ?, ?, ?, "
                "'2026-11-12T13:00:00+00:00', 'x') RETURNING id",
                (
                    self.next_contract,
                    expiry_id,
                    f"{trading_class}{i}",
                    trading_class,
                    expiry,
                    57.5 + 0.5 * i,
                    "CP"[i % 2],
                ),
            ).fetchone()[0]
            ids.append(cid)
        self.contracts[(expiry, trading_class)] = ids
        return ids

    def observe(
        self,
        run_id,
        expiry,
        trading_class,
        *,
        bid=1.0,
        ask=1.1,
        oi=10.0,
        volume=5.0,
        last=1.05,
        status="partial",
        only=None,
        per=None,
    ):
        for i, cid in enumerate(self.group(expiry, trading_class)):
            if only is not None and i not in only:
                continue
            values = dict(
                bid=bid, ask=ask, oi=oi, volume=volume, last=last, status=status
            )
            values.update((per or {}).get(i, {}))
            self.db.execute(
                "INSERT INTO option_observations(run_id, option_contract_id, captured_at, trading_date, underlying_con_id, "
                "underlying_price, status, bid, ask, last, open_interest, volume) VALUES (?, ?, 'x', '2026-11-13', 1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    cid,
                    PRICE,
                    values["status"],
                    values["bid"],
                    values["ask"],
                    values["last"],
                    values["oi"],
                    values["volume"],
                ),
            )

    def inactive(self, run_id, expiry, trading_class, per=None):
        self.observe(
            run_id,
            expiry,
            trading_class,
            bid=None,
            ask=None,
            oi=0.0,
            volume=0.0,
            last=None,
            per=per,
        )

    def assess(self, run_id, **kw):
        return assess(self.db, run_id, BAND, MIN, **kw)

    def excluded(self, result):
        return [
            (e["expiry"], e["trading_class"])
            for e in result["active_market"]["excluded"]
        ]

    def test_new_inactive_weekly_is_excluded_and_explains_the_shortfall(self):
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(47, "20261217", "XL3")
        result = self.assess(47)
        self.assertEqual(result["rule"], RULE)
        self.assertEqual(result["all_listed"]["share"], 0.5)  # unchanged rule: 10 of 20
        self.assertEqual(result["active_market"]["share"], 1.0)
        self.assertEqual(self.excluded(result), [("20261217", "XL3")])
        self.assertEqual(result["quality"], "inactive_listings")
        item = result["active_market"]["excluded"][0]
        self.assertEqual(
            (item["contracts"], item["near_money_contracts"], item["first_seen"]),
            (10, 10, "2026-11-12"),
        )

    def test_missing_oi_or_volume_is_not_zero(self):
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(
            47, "20261210", "XL2", per={3: dict(oi=None)}
        )  # one contract without OI
        self.inactive(47, "20261209", "WL2", per={0: dict(volume=None)})
        self.assertEqual(self.excluded(self.assess(47)), [])

    def test_failed_request_or_interrupted_run_excludes_nothing(self):
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(47, "20261217", "XL3", per={2: dict(status="failed")})
        self.assertEqual(self.excluded(self.assess(47)), [])
        self.run_row(48)
        self.observe(48, "20261216", "LO")
        self.inactive(48, "20261217", "XL3")
        self.assertEqual(self.excluded(self.assess(48, interrupted=True)), [])
        self.assertEqual(
            self.excluded(self.assess(48, discovery_errors=["LO3 months"])), []
        )
        self.assertEqual(self.excluded(self.assess(48)), [("20261217", "XL3")])

    def test_a_group_with_any_quote_or_market_evidence_stays(self):
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(
            47, "20261217", "XL3", per={4: dict(ask=0.05)}
        )  # one one-sided quote
        self.inactive(47, "20261209", "WL2", per={5: dict(oi=3.0)})  # open interest
        self.inactive(47, "20261208", "NL2", per={6: dict(last=0.2)})  # a trade
        self.assertEqual(self.excluded(self.assess(47)), [])

    def test_genuinely_broken_quotes_in_an_active_expiry_stay_in_the_denominator(self):
        self.run_row(47)
        # The front expiry has OI and volume but lost most quotes: real degradation, never excluded.
        self.observe(
            47, "20261216", "LO", per={i: dict(bid=None, ask=None) for i in range(8)}
        )
        self.observe(47, "20270114", "LO")
        result = self.assess(47)
        self.assertEqual(self.excluded(result), [])
        self.assertEqual(result["quality"], "degraded")

    def test_previously_active_expiry_losing_its_quotes_stays(self):
        self.run_row(40, status="ok", started="2026-11-12T13:00:00+00:00")
        self.observe(40, "20261216", "LO")
        self.observe(
            40,
            "20261207",
            "ML1",
            bid=None,
            ask=None,
            oi=0.0,
            volume=0.0,
            last=None,
            per={0: dict(oi=2.0)},
        )
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(
            47, "20261207", "ML1"
        )  # no market now, but it had open interest yesterday
        self.assertEqual(self.excluded(self.assess(47)), [])
        # A later, failed run's evidence does not count; an earlier failed run's does not either.
        self.run_row(30, status="failed", started="2026-11-10T13:00:00+00:00")
        self.observe(30, "20261217", "XL3", per={0: dict(bid=1.0)})
        self.inactive(47, "20261217", "XL3")
        self.assertEqual(self.excluded(self.assess(47)), [("20261217", "XL3")])

    def test_market_data_outage_is_never_reclassified(self):
        self.run_row(47)
        for expiry, cls in (
            ("20261216", "LO"),
            ("20270114", "LO"),
            ("20261217", "XL3"),
        ):
            self.inactive(
                47, expiry, cls
            )  # no quotes anywhere: an outage, not inactive listings
        result = self.assess(47)
        self.assertEqual(self.excluded(result), [])
        self.assertEqual(result["all_listed"]["share"], 0.0)
        self.assertEqual(result["quality"], "degraded")

    def test_meets_minimum_and_no_near_money(self):
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.assertEqual(self.assess(47)["quality"], "ok")
        self.run_row(48)
        self.assertIsNone(self.assess(48)["quality"])

    def test_sync_history_annotates_newest_runs_without_changing_status(self):
        from backend.markets.options import sync_history

        root = Path(self.temp.name)
        (root / "config").mkdir()
        (root / "config/options.json").write_text(
            json.dumps(
                {
                    "collection": {
                        "validation": {
                            "near_money_pct": BAND,
                            "min_near_money_quote_share": MIN,
                        }
                    }
                }
            )
        )
        self.run_row(47)
        self.observe(47, "20261216", "LO")
        self.inactive(47, "20261217", "XL3")
        self.db.execute(
            "INSERT INTO option_run_events(run_id, recorded_at, stage, level, message, context) VALUES "
            "(47, 'x', 'validate', 'warning', 'partial', ?)",
            (
                json.dumps(
                    {"session_lost": None, "uncollected": 0, "discovery_errors": 0}
                ),
            ),
        )
        days = [
            dict(
                date="2026-11-13",
                runs=[
                    dict(
                        id=47,
                        started_at="2026-11-13T13:00:00+00:00",
                        finished_at="2026-11-13T13:00:00+00:00",
                        status="partial",
                        usable=True,
                    )
                ],
            )
        ]
        sync_history.quote_quality(
            root,
            self.store.path
            if hasattr(self.store, "path")
            else Path(self.temp.name) / "options.sqlite3",
            days,
        )
        run = days[0]["runs"][0]
        self.assertEqual(run["status"], "partial")
        self.assertEqual(run["quote_quality"]["quality"], "inactive_listings")
        cached = json.loads((root / sync_history.QUALITY_CACHE).read_text())
        self.assertEqual(len(cached), 1)
        # Without a validation record the run counts as possibly interrupted: nothing is excluded.
        days[0]["runs"][0] = dict(
            days[0]["runs"][0], finished_at="2026-11-13T13:05:00+00:00"
        )
        self.db.execute("DELETE FROM option_run_events")
        sync_history.quote_quality(root, Path(self.temp.name) / "options.sqlite3", days)
        self.assertEqual(
            days[0]["runs"][0]["quote_quality"]["active_market"]["excluded"], []
        )


if __name__ == "__main__":
    unittest.main()

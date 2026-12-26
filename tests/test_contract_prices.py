"""Market-data integrity and calculation regressions; synthetic fixtures are tests only."""

import copy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

import pytest

from backend.markets.pricing import (
    cme_calendar,
    contracts,
    oil_sessions,
    snapshot_integrity,
)
from backend.markets.pricing.contracts import (
    collect,
    validate_snapshot,
    spread_values,
    prepare_dashboard,
    freshness,
)

NOW = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)
REFERENCE = (
    "https://www.cftc.gov/media/5296/InterimStaffReportNYMEX_WTICrudeOil/download"
)


def snapshot(
    day="2026-10-09", kind="settlement", prices=(80, 81, 82, 83, 84, 85), product="CL"
):
    codes = "FGHJKMNQUVXZ"
    unit = (
        "USD/gallon"
        if product in {"HO", "RB"}
        else "USD/tonne"
        if product == "GASOIL"
        else "USD/barrel"
    )
    rows = []
    for i, price in enumerate(prices):
        n = 2026 * 12 + 10 + i  # November 2026 onward
        year, m = n // 12, n % 12 + 1
        delivery = f"{year:04d}-{m:02d}"
        exp_month = m - 1 or 12
        exp_year = year - (m == 1)
        rows.append(
            dict(
                product=product,
                exchange="ICE" if product in {"BRENT", "GASOIL"} else "NYMEX",
                contract_id=f"{product}{codes[m - 1]}{year % 100:02d}",
                delivery_month=delivery,
                expiration_date=f"{exp_year}-{exp_month:02d}-20",
                identity_source="synthetic test calendar",
                unit=unit,
                price=price,
                price_at=f"{day}T18:30:00Z",
            )
        )
    return dict(
        source="test",
        observed_at=f"{day}T19:00:00Z",
        trading_date=day,
        price_type=kind,
        price_field="settlement" if kind == "settlement" else "last",
        delay_seconds=600 if kind == "delayed" else 0,
        settlement_status="final",
        front_months={product: "2026-11"},
        contracts=rows,
    )


def combine(*snapshots):
    s = copy.deepcopy(snapshots[0])
    s["contracts"] = [r for sn in snapshots for r in copy.deepcopy(sn["contracts"])]
    s["front_months"] = {
        p: m for sn in snapshots for p, m in sn["front_months"].items()
    }
    return s


def configure(root):
    (root / "config").mkdir()
    cfg = dict(
        primary_source="test",
        max_quote_skew_seconds=60,
        sources=[
            dict(
                id="test",
                enabled=True,
                snapshot_file="input.json",
                license_reference="test only",
                display_permitted=True,
                storage_permitted=True,
                derived_permitted=True,
            )
        ],
    )
    (root / "config/contract_prices.json").write_text(json.dumps(cfg))
    return cfg


class ContractPriceTests(unittest.TestCase):
    def test_all_requested_spreads_units_and_month_matching(self):
        s = combine(
            snapshot(prices=(80, 81, 82, 83, 84, 85)),
            snapshot(product="HO", prices=(2, 2.1)),
            snapshot(product="RB", prices=(3, 3.1)),
            snapshot(product="BRENT", prices=(85, 86)),
        )
        validate_snapshot(s, "test", NOW)
        spreads = {r["id"]: r for r in spread_values(s)}
        expected = {
            "cl1_cl2": -1,
            "cl1_cl3": -2,
            "cl1_cl6": -5,
            "brent1_brent2": -1,
            "brent_wti_contract": 5,
            "ho_crack": 4,
            "rb_crack": 46,
            "ho1_ho2": -0.1,
            "rb1_rb2": -0.1,
        }
        for key, value in expected.items():
            self.assertAlmostEqual(spreads[key]["value"], value)
        self.assertEqual(spreads["ho1_ho2"]["unit"], "USD/gallon")
        self.assertEqual(spreads["cl1_cl2"]["regime"], "contango")
        self.assertEqual(spreads["ho_crack"]["legs"][0]["deliveryMonth"], "2026-11")

    def test_actual_negative_wti_contract_settlement_spread(self):
        # CFTC interim report: May 2020 settled -37.63 on April 20, expiry April 21;
        # May-June settlement spread -58.06 (footnote 39). June 20.43 is also
        # reported by Congressional Research Service IN11354 (April 22, 2020).
        s = snapshot("2020-04-20", prices=(-37.63, 20.43))
        s["front_months"] = {"CL": "2020-05"}
        for row, symbol, month, expiry in zip(
            s["contracts"],
            ["CLK20", "CLM20"],
            ["2020-05", "2020-06"],
            ["2020-04-21", "2020-05-19"],
        ):
            row.update(
                contract_id=symbol,
                delivery_month=month,
                expiration_date=expiry,
                identity_source=REFERENCE,
            )
        validate_snapshot(s, "test", NOW)
        spread = spread_values(s)[0]
        self.assertAlmostEqual(spread["value"], -58.06)
        self.assertEqual(spread["regime"], "contango")
        self.assertEqual(spread["legs"][0]["contractId"], "CLK20")

    def test_missing_front_does_not_shift_rank_and_gaps_rejected(self):
        s = snapshot(prices=(None, 81, 82, 83, 84, 85))
        validate_snapshot(s, "test", NOW)
        self.assertIsNone(spread_values(s)[0]["value"])
        s["contracts"].pop(0)
        with self.assertRaisesRegex(ValueError, "front month"):
            validate_snapshot(s, "test", NOW)
        s = snapshot()
        s["contracts"].pop(2)
        with self.assertRaisesRegex(ValueError, "gaps"):
            validate_snapshot(s, "test", NOW)

    def test_mismatched_month_not_equal_rank_crack(self):
        ho = snapshot(product="HO", prices=(2, 2.1))
        ho["contracts"].pop(0)
        ho["front_months"]["HO"] = "2026-12"
        s = combine(snapshot(), ho)
        validate_snapshot(s, "test", NOW)
        self.assertIsNone(
            next(r for r in spread_values(s) if r["id"] == "ho_crack")["value"]
        )

    def test_timestamp_guards_and_explicit_basis(self):
        s = snapshot()
        s["contracts"][1]["price_at"] = "2026-10-09T18:28:59Z"
        self.assertIsNone(spread_values(s)[0]["value"])
        for mutate in [
            lambda s: s.update(price_type="close"),
            lambda s: s.update(settlement_status="preliminary"),
            lambda s: s.update(price_field="mid"),
            lambda s: s.update(delay_seconds=-1),
            lambda s: s.update(price_type="delayed"),
            lambda s: s["contracts"][0].update(price_at="2026-10-09T18:30:00"),
            lambda s: s["contracts"][0].update(price=float("nan")),
            lambda s: s["contracts"][0].update(contract_id="CLZ26"),
            lambda s: s["contracts"][0].update(expiration_date="2026-10-08"),
            lambda s: s["contracts"][0].update(price_at="2026-10-09T20:00:00Z"),
            lambda s: s["contracts"][0].update(unit="cents/gallon"),
        ]:
            malformed = snapshot()
            mutate(malformed)
            with self.assertRaises((ValueError, KeyError)):
                validate_snapshot(malformed, "test", NOW)
        quotes = snapshot(kind="live")
        self.assertIsNone(spread_values(quotes)[0]["value"])  # 30-minute-old quote
        for r in quotes["contracts"]:
            r["price_at"] = quotes["observed_at"]
        self.assertEqual(spread_values(quotes)[0]["value"], -1)

    def test_import_idempotency_retention_and_all_or_nothing_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            s = snapshot()
            (root / "input.json").write_text(json.dumps([s]))
            self.assertEqual(collect(root)["sources"][0]["imported"], 1)
            self.assertEqual(collect(root)["sources"][0]["imported"], 0)
            revised = copy.deepcopy(s)
            revised["contracts"][0]["price"] = 82
            (root / "input.json").write_text(json.dumps([revised]))
            collect(root)
            files = list((root / "data/clean/pricing/contracts/test").glob("*.json"))
            self.assertEqual(len(files), 2)
            broken = copy.deepcopy(s)
            broken["contracts"][0]["price"] = "bad"
            (root / "input.json").write_text(
                json.dumps([snapshot("2026-10-08"), broken])
            )
            self.assertEqual(collect(root)["status"], "partial")
            self.assertEqual(len(list(files[0].parent.glob("*.json"))), 2)
            dashboard = prepare_dashboard(root, NOW)
            self.assertEqual(len(dashboard["snapshots"]), 1)
            self.assertEqual(dashboard["health"]["status"], "partial")
            files[0].write_text("{}")
            prepare_dashboard(root, NOW)
            register = snapshot_integrity.load(root)
            self.assertEqual(register["status"], "damage_recorded")
            self.assertEqual(
                [row["path"] for row in register["files"]],
                [files[0].relative_to(root).as_posix()],
            )

    def test_license_gates_disable_reads_and_presentation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = configure(root)
            cfg["sources"][0]["derived_permitted"] = False
            (root / "config/contract_prices.json").write_text(json.dumps(cfg))
            self.assertEqual(collect(root)["sources"][0]["status"], "unavailable")
            d = prepare_dashboard(root, NOW)
            self.assertEqual(d["status"], "unavailable")
            self.assertIsNone(d["latest"])
            self.assertEqual(len(d["spreads"]), 15)
            self.assertEqual(len(d["curves"]), 7)

    def test_fixed_contract_changes_no_roll_artifact_and_baseline_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            first = snapshot("2026-10-08")
            second = snapshot("2026-10-09", prices=(82, 83, 84, 85, 86, 87))
            (root / "input.json").write_text(json.dumps([first, second]))
            collect(root)
            d = prepare_dashboard(root, NOW)
            changes = d["curves"][0]["changes"]
            self.assertEqual(changes["1D"]["baselineDate"], "2026-10-08")
            self.assertEqual(changes["1D"]["values"][0]["value"], 2)
            self.assertIsNone(changes["60D"]["values"][0]["value"])
            self.assertEqual(d["spreads"][0]["changes"]["1D"]["value"], 0)
            # Simulate a legitimate roll: prior M2 is today's M1. Change must be
            # against that SAME contract, rather than yesterday's M1.
            second["contracts"].pop(0)
            second["front_months"]["CL"] = "2026-12"
            (root / "input.json").write_text(json.dumps([second]))
            collect(root)
            d = prepare_dashboard(root, NOW)
            self.assertEqual(d["curves"][0]["changes"]["1D"]["values"][0]["value"], 2)
            self.assertTrue(d["spreads"][0]["history"][-1]["roll"])

    def test_published_front_and_spread_keep_identity_null_sessions_and_roll(self):
        # The Market Pulse WTI structure chart (frontend/src/lib/wtiStructure.ts) reads contract_cl1 and
        # contract_cl1_cl2 as published: actual legs per session, null when a leg is unpriced, one roll flag.
        from backend.markets.pricing.build import contract_series

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            backwardated = snapshot("2026-10-07", prices=(82, 81, 80))
            unpriced = snapshot("2026-10-08", prices=(None, 81.5, 80.5))
            rolled = snapshot("2026-10-09", prices=(81, 79.5, 80))
            rolled["contracts"].pop(0)
            rolled["front_months"]["CL"] = "2026-12"
            (root / "input.json").write_text(
                json.dumps([backwardated, unpriced, rolled])
            )
            collect(root)
            published = {
                key: points
                for key, _, points in contract_series(
                    prepare_dashboard(root, NOW), NOW.date()
                )
            }
            self.assertEqual(
                published["contract_cl1_cl2"],
                [
                    ("2026-10-07", 1, ["CLX26", "CLZ26"], False),
                    ("2026-10-08", None, ["CLX26", "CLZ26"], False),
                    ("2026-10-09", -0.5, ["CLZ26", "CLF27"], True),
                ],
            )
            self.assertEqual(
                published["contract_cl1"],
                [
                    ("2026-10-07", 82, ["CLX26"], False),
                    ("2026-10-08", None, ["CLX26"], False),
                    ("2026-10-09", 79.5, ["CLZ26"], True),
                ],
            )

    def test_statistical_history_has_no_future_leakage_and_rv_uses_one_contract(self):
        import math
        import statistics
        import pandas as pd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            dates = [
                d
                for d in pd.bdate_range(end="2026-10-09", periods=300)
                if cme_calendar.is_session(d.date())
            ][-270:]
            observations = [
                snapshot(d.strftime("%Y-%m-%d"), prices=(80 + i / 10, 81 + i / 20))
                for i, d in enumerate(dates)
            ]
            (root / "input.json").write_text(json.dumps(observations[:252]))
            collect(root)
            early = prepare_dashboard(root, NOW)["spreads"][0]["history"]
            self.assertIsNone(early[250]["percentile5y"])
            self.assertAlmostEqual(early[251]["percentile5y"], 100 * 251.5 / 252)
            (root / "input.json").write_text(json.dumps(observations[252:]))
            collect(root)
            dashboard = prepare_dashboard(root, NOW)
            self.assertEqual(early, dashboard["spreads"][0]["history"][:252])
            self.assertAlmostEqual(
                dashboard["spreads"][0]["percentile5y"], 100 * 269.5 / 270
            )
            self.assertEqual(
                sum(m["count"] for m in dashboard["spreads"][0]["seasonality"]), 270
            )
            rv = next(v for v in dashboard["volatility"] if v["id"] == "CL_RV20")
            prices = [s["contracts"][0]["price"] for s in observations[-21:]]
            expected = (
                statistics.stdev([math.log(b / a) for a, b in zip(prices, prices[1:])])
                * math.sqrt(252)
                * 100
            )
            self.assertAlmostEqual(rv["value"], expected)
            self.assertEqual(rv["contractId"], "CLX26")

    def test_freshness_coverage_indicator_and_percentile_minimum(self):
        self.assertEqual(freshness(snapshot(), NOW), "current")
        self.assertEqual(freshness(snapshot("2026-10-01"), NOW), "stale")
        self.assertEqual(freshness(snapshot(kind="delayed"), NOW), "stale")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            s = snapshot(prices=tuple(range(80, 92)))
            s["indicators"] = [
                dict(id="OVX", unit="percent", value=45, price_at=s["observed_at"])
            ]
            (root / "input.json").write_text(json.dumps([s]))
            collect(root)
            d = prepare_dashboard(root, NOW)
            self.assertTrue(d["curves"][0]["complete12"])
            self.assertEqual(d["curves"][0]["shape"], "contango")
            self.assertEqual(
                next(v for v in d["volatility"] if v["id"] == "OVX")["current"][
                    "value"
                ],
                45,
            )
            self.assertIsNone(d["spreads"][0]["percentile5y"])
            self.assertEqual(d["spreads"][0]["sampleCount"], 1)
            self.assertIsNone(
                next(v for v in d["volatility"] if v["id"] == "CL_RV20")["value"]
            )


@pytest.mark.parametrize("product", ["BRENT", "GASOIL", "CL", "BZ"])
def test_rv_requires_each_products_thanksgiving_settlement(product):
    # ICE settles both Nov 26 and 27. CME skips Nov 26 and settles Nov 27.
    thanksgiving = date(2026, 11, 26)
    end = date(2026, 11, 30)
    days = [
        thanksgiving + timedelta(days=offset)
        for offset in range(-32, (end - thanksgiving).days + 1)
        if (thanksgiving + timedelta(days=offset)).weekday() < 5
    ]
    rows = []
    for i, day in enumerate(days):
        if day == thanksgiving and product in {"CL", "BZ"}:
            continue
        row = dict(product=product, contract_id="test", price=80 + i % 4)
        rows.append(dict(trading_date=day.isoformat(), contracts=[row]))
    rv = contracts.realized_volatility
    assert rv(rows, product, "test", end.isoformat()) > 0
    holiday_rv = rv(rows, product, "test", thanksgiving.isoformat())
    assert (holiday_rv is not None) == (product in {"BRENT", "GASOIL"})
    missing = [row for row in rows if row["trading_date"] != thanksgiving.isoformat()]
    if product in {"BRENT", "GASOIL"}:
        assert rv(missing, product, "test", end.isoformat()) is None


def test_settlement_horizons_use_exact_venue_and_common_sessions(tmp_path, monkeypatch):
    before, after = "2026-09-04", "2026-09-08"
    rows = [
        combine(snapshot(day), snapshot(day, product="BRENT"))
        for day in (before, after)
    ]
    monkeypatch.setattr(contracts, "load_snapshots", lambda *_: rows)
    # The fixture stands in for selected settlements, which carry a quality per row.
    for snap in rows:
        for leg in snap["contracts"]:
            leg["quality"] = "settlement"
    output = prepare_dashboard(tmp_path, NOW)
    changes = {c["product"]: c["changes"]["1D"] for c in output["curves"]}
    assert changes["CL"]["baselineDate"] == before
    assert changes["CL"]["values"][0]["value"] == 0
    assert changes["BRENT"]["baselineDate"] == "2026-09-07"
    assert changes["BRENT"]["values"][0]["value"] is None
    spreads = {s["id"]: s["changes"]["1D"] for s in output["spreads"]}
    assert spreads["brent_wti_contract"]["baselineDate"] == before
    assert spreads["brent1_brent2"]["baselineDate"] == "2026-09-07"
    assert spreads["brent1_brent2"]["value"] is None


def test_ice_settlement_schedule_and_freshness():
    utc = timezone.utc
    assert oil_sessions.is_session(date(2025, 12, 26), "ICE")
    assert oil_sessions.is_session(date(2026, 4, 6), "ICE")
    assert oil_sessions.is_session(date(2026, 12, 28), "ICE")
    assert oil_sessions.is_session(date(2027, 12, 24), "ICE")
    assert not oil_sessions.is_session(date(2027, 12, 24), "NYMEX")
    assert not oil_sessions.is_session(date(2026, 4, 3), "ICE")
    assert not oil_sessions.is_session(date(2026, 4, 3), "NYMEX")

    # Thanksgiving is the fifth subsequent ICE settlement from Nov 19.
    brent = snapshot("2026-11-19", product="BRENT")
    gasoil = snapshot("2026-11-19", product="GASOIL")
    cutoff = datetime(2026, 11, 26, 18, tzinfo=utc)
    assert contracts.settlement_stale_at(brent) == cutoff
    assert freshness(brent, cutoff - timedelta(seconds=1)) == "current"
    assert freshness(brent, cutoff) == "stale"
    assert contracts.settlement_stale_at(gasoil) == cutoff.replace(hour=16, minute=30)
    assert contracts.settlement_stale_at(snapshot("2026-11-19")) == datetime(
        2026, 11, 27, 19, 30, tzinfo=utc
    )
    # Christmas Eve's shortened sessions still settle, at distinct London times.
    christmas_eve = date(2026, 12, 24)
    assert oil_sessions.settlement_end(christmas_eve, "BRENT", "ICE") == datetime(
        2026, 12, 24, 18, 30, tzinfo=utc
    )
    assert oil_sessions.settlement_end(christmas_eve, "GASOIL", "ICE") == datetime(
        2026, 12, 24, 12, 30, tzinfo=utc
    )

    # UK clocks have already changed back, while New York remains on EDT.
    dst_gap = date(2026, 10, 28)
    assert oil_sessions.settlement_end(dst_gap, "BRENT", "ICE") == datetime(
        2026, 10, 28, 18, 30, tzinfo=utc
    )
    assert oil_sessions.settlement_end(dst_gap, "GASOIL", "ICE") == datetime(
        2026, 10, 28, 16, 30, tzinfo=utc
    )
    assert (
        contracts.settlement_stale_at(snapshot("2024-12-20", product="BRENT")) is None
    )


def test_ice_quote_does_not_inherit_the_cme_close():
    # Friday 21:59 London in October is just before 17:00 New York, but
    # Brent's regular close is 23:00 London.
    snap = snapshot(kind="live", product="BRENT")
    snap["observed_at"] = "2026-10-09T20:59:00Z"
    assert contracts.market_closed_window(snap) is None


if __name__ == "__main__":
    unittest.main()

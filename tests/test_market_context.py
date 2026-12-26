from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest


from backend.storage.path_io import atomic_write_bytes
from backend.analytics.market_context.core import (
    parse_tsa,
    parse_outlook,
    features,
    chart_points,
    weekly_activity,
)
from backend.analytics.market_context.sync import track, sync
from backend.analytics.market_context.prepare import prepare, revisions
from backend.markets.energy.store import Store
from backend.markets.energy.models import Series, Observation
from backend.markets.energy.adapters import macro_csv
from backend.collectors.weather.core import validate_config


def write_eia_wti(root, rows):
    path = root / "data/clean/eia/pricing_wti_spot.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(
        path,
        (
            "period,series,series-description,value,units\n"
            + "".join(f"{d},RWTC,WTI,{v},$/BBL\n" for d, v in rows)
        ).encode(),
    )


class ContextTests(unittest.TestCase):
    def test_trading_quotes_skip_holidays_without_calendar_averages(self):
        points = features({"2026-01-02": 10, "2026-01-05": 11}, "daily", trading=True)
        self.assertAlmostEqual(points[-1]["change"], 10)
        self.assertEqual(points[-1]["change_absolute"], 1)
        self.assertIsNone(points[-1]["average7"])
        self.assertIsNone(points[-1]["weekly_change"])
        self.assertIsNone(
            features({"2026-01-02": 10, "2026-01-15": 11}, "daily", trading=True)[-1][
                "change"
            ]
        )

    def test_complete_weekly_totals_changes_and_gap_rows(self):
        values = {
            (date(2026, 1, 5) + timedelta(days=i)).isoformat(): 100 if i < 7 else 120
            for i in range(15)
        }
        weeks = weekly_activity(values)
        self.assertEqual([w["value"] for w in weeks], [700, 840, None])
        self.assertAlmostEqual(weeks[1]["change"], 20)
        self.assertEqual(weeks[-1]["reported_days"], 1)
        del values["2026-01-06"]
        self.assertIsNone(weekly_activity(values)[1]["change"])
        chart = chart_points({"2026-01-01": 1, "2026-01-03": 3}, "daily")
        self.assertEqual(chart[1], {"date": "2026-01-02", "value": None})
        self.assertEqual(
            chart_points({"2026-01-01": 1, "2026-03-01": 3}, "monthly")[1]["value"],
            None,
        )

    def test_feature_validation_rejects_invalid_values_and_periods(self):
        for values, frequency in [
            ({"2026-01-01": float("nan")}, "daily"),
            ({"2026-01-01": float("inf")}, "daily"),
            ({"2026-01-01": True}, "daily"),
            ({"2026-01-02": 1}, "monthly"),
            ({"2026-02-30": 1}, "daily"),
        ]:
            with self.assertRaises(ValueError):
                features(values, frequency)
        self.assertEqual(
            parse_tsa(
                "<table></table><table><tr><th>Date</th><th>Numbers</th></tr><tr><td>1/1/2026</td><td>0</td></tr></table>"
            ),
            {"2026-01-01": 0},
        )

    def test_bad_dependency_and_metadata_do_not_break_other_prepared_series(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "data/clean/fred").mkdir(parents=True)
            cfg = {
                n: dict(series_id=s, description=n, frequency="daily", expected_unit=u)
                for n, s, u in [
                    ("wti_daily", "WTI", "USD/barrel"),
                    ("henry_hub_daily", "HH", "USD/MMBtu"),
                    ("test_daily", "TEST", "%"),
                ]
            }
            (root / "config/fred_series.json").write_text(json.dumps(cfg))
            for name, c in cfg.items():
                atomic_write_bytes(
                    root / f"data/clean/fred/{name}.csv",
                    (f"observation_date,{c['series_id']}\n2026-01-01,3\n").encode(),
                )
            write_eia_wti(root, [("2026-01-01", 3)])
            self.assertEqual(prepare(root), 0)
            # WTI health is the canonical EIA series' collection health, not the frozen FRED copy's.
            (root / "state").mkdir(exist_ok=True)
            (root / "state/pricing_health.json").write_text(
                json.dumps(
                    {
                        "status": "partial",
                        "lastCollection": {
                            "status": "partial",
                            "finishedAt": "2026-10-11T00:00:00Z",
                            "failures": [
                                {"series": "pricing_wti_spot", "error": "outage"}
                            ],
                        },
                    }
                )
            )
            self.assertEqual(prepare(root), 0)
            data = json.loads(
                (root / "data/clean/market_context/prepared.json").read_text()
            )
            self.assertEqual(
                next(s for s in data["series"] if s["id"] == "oil_gas_relative_price")[
                    "status"
                ],
                "error",
            )
            corrupt = b"observation_date,HH\n2026-01-01,NaN\n"
            path = root / "data/clean/fred/henry_hub_daily.csv"
            atomic_write_bytes(path, corrupt)
            self.assertEqual(prepare(root), 0)
            data = json.loads(
                (root / "data/clean/market_context/prepared.json").read_text()
            )
            for name in ("henry_hub_daily", "test_daily"):
                series = next(s for s in data["series"] if s["id"] == name)
                self.assertEqual(series["status"], "unavailable")
                self.assertEqual(series["points"], [])
            from backend.storage.path_io import read_data_bytes

            self.assertEqual(read_data_bytes(path), corrupt)

    def test_collector_replays_cache_and_retains_history_after_schema_failure(self):
        class Response:
            status_code = 200
            headers = {"ETag": "test"}

            def __init__(self, text):
                self.text = text

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def raise_for_status(self):
                pass

            def iter_content(self, n):
                yield self.text.encode()

        class Session:
            headers = {}
            invalid = False

            def get(self, url, **kwargs):
                if "tsa.gov" in url:
                    return Response(
                        "Access denied"
                        if self.invalid
                        else "<table><tr><th>Date</th><th>Numbers</th></tr><tr><td>1/1/2020</td><td>100</td></tr></table>"
                    )
                horizon = "6-10" if "610" in url else "8-14"
                start, end = ("07", "11") if horizon == "6-10" else ("09", "15")
                return Response(
                    f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>{horizon} Day Temperature Outlook - Created: 01/01/2020 - Valid: 01/{start}/2020 - 01/{end}/2020</name><Placemark><name>60.0% Chance of Above Normal Temperature</name></Placemark></Document></kml>'
                )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session = Session()
            self.assertEqual(sync(root, session), 0)
            path = root / "data/clean/market_context/tsa.json"
            original = json.loads(path.read_text())
            self.assertEqual(sync(root, session), 0)
            self.assertEqual(json.loads(path.read_text())["new_observations"], 0)
            session.invalid = True
            self.assertEqual(sync(root, session), 1)
            retained = json.loads(path.read_text())
            self.assertEqual(retained["values"], original["values"])
            self.assertEqual(retained["events"], original["events"])
            self.assertEqual(retained["status"], "error")

    def test_release_report_uses_catalog_supersession(self):
        from backend.markets.macro_market.us_data import BLS

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = Store(root)
            for source in ("FRED", BLS):
                s = Series(
                    source,
                    "test",
                    "US",
                    "economy",
                    "economy",
                    "industrial_activity",
                    "monthly",
                    "index",
                    "Test index",
                )
                path = root / "input.csv"
                for value in range(100, 106):
                    path.write_text(str(value))
                    self.assertTrue(
                        store.ingest(
                            source,
                            "test",
                            lambda content: [
                                (
                                    s,
                                    [
                                        Observation(
                                            "2026-01-01",
                                            float(content),
                                            float(content),
                                            "index",
                                            {},
                                        )
                                    ],
                                )
                            ],
                            path,
                        )
                    )
            store.close()
            rows = revisions(root)
            self.assertEqual({r["source"] for r in rows}, {BLS})
            self.assertEqual(len(rows), 5)
            oldest = rows[-1]
            self.assertEqual((oldest["previous"], oldest["current"]), (100, 101))
            self.assertEqual(oldest["kind"], "revised")
            self.assertEqual(oldest["title"], "Test index")
            self.assertIsNone(oldest["publication_date"])

    def test_tsa_explicit_year_and_comparison_column(self):
        text = "<table><tr><th>Date</th><th>2026 Traveler Throughput</th><th>2025 Traveler Throughput</th></tr><tr><td>10/10/2026</td><td>2,000,001</td><td>1,000,000</td></tr></table>"
        self.assertEqual(parse_tsa(text), {"2026-10-10": 2000001})
        self.assertEqual(
            parse_tsa(
                "<table><tr><th>Date</th><th>Numbers</th></tr><tr><td>10/10/2026</td><td>2,000,001</td></tr></table>"
            ),
            {"2026-10-10": 2000001},
        )
        for bad in (
            text.replace("2026 Traveler", "2024 Traveler"),
            text.replace("2,000,001", "NaN"),
            text.replace("10/10/2026", "10/32/2026"),
            "<html>Access denied</html>",
        ):
            with self.assertRaises(ValueError):
                parse_tsa(bad)

    def test_cpc_issue_dates_probabilities_not_degree_days(self):
        text = (
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>6-10 Day Temperature Outlook - '
            "Created: 10/10/2026 - Valid: 10/16/2026 - 10/20/2026</name><Placemark><name>60.0% Chance "
            "of Above Normal Temperature</name></Placemark></Document></kml>"
        )
        parsed = parse_outlook(text, "6-10")
        self.assertEqual(parsed["publication_date"], "2026-10-10")
        self.assertEqual(parsed["categories"][0]["maximum_probability"], 60)
        self.assertNotIn("cdd", parsed)
        for bad in (
            text.replace("60.0", "160.0"),
            text.replace("10/16", "10/17"),
            text.replace("6-10", "8-14"),
        ):
            with self.assertRaises(ValueError):
                parse_outlook(bad, "6-10")

    def test_revision_chain_preserves_return_to_prior_and_missing_periods(self):
        a = track({}, {"2026-01-01": 10}, "a")
        b = track(a, {"2026-01-01": 12}, "b")
        c = track(b, {"2026-01-01": 10}, "c")
        self.assertEqual([e["previous"] for e in c["events"]], [None, 10, 12])
        self.assertEqual(c["revised_observations"], 1)
        self.assertEqual(track(c, {}, "d")["values"], c["values"])
        self.assertEqual(len(track(c, c["values"], "d")["events"]), 3)

    def test_exact_calendar_windows_missing_baselines_and_no_lookahead(self):
        values = {
            (date(2026, 1, 1) + timedelta(days=i)).isoformat(): float(i + 1)
            for i in range(14)
        }
        latest = features(values, "daily")[-1]
        self.assertEqual(latest["average7"], 11)
        self.assertAlmostEqual(latest["weekly_change"], 175)
        self.assertIsNone(latest["yoy"])
        values.pop("2026-01-10")
        self.assertIsNone(features(values, "daily")[-1]["average7"])
        monthly = {"2025-01-01": 100, "2026-01-01": 110, "2026-02-01": 121}
        self.assertAlmostEqual(features(monthly, "monthly")[-1]["change"], 10)
        prefix = features(monthly, "monthly")
        monthly["2027-01-01"] = 10000
        self.assertEqual(features(monthly, "monthly")[:3], prefix)

    def test_new_fred_dimensions_and_weather_configuration(self):
        root = Path(__file__).resolve().parents[1]
        cfg = json.loads((root / "config/fred_series.json").read_text())
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp)
            config = fixture / "config/fred_series.json"
            config.parent.mkdir()
            config.write_text(json.dumps(cfg))
            for name in (
                "vehicle_miles_monthly",
                "henry_hub_daily",
                "industrial_production_monthly",
                "inflation_breakeven_10y_daily",
            ):
                c = cfg[name]
                content = f"observation_date,{c['series_id']}\n2026-01-01,1\n".encode()
                series, points = next(macro_csv(content, c, "FRED", {}))
                self.assertEqual(series.frequency, c["frequency"])
                self.assertNotEqual(series.commodity, "oil")
                self.assertEqual(points[0].value, 1)
        validate_config(json.loads((root / "config/weather_regions.json").read_text()))

    def test_preparation_absent_sources_and_same_day_ratio(self):
        from backend.markets.pricing.spot_prices import spot_path

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = {
                n: dict(series_id=s, description=n, frequency="daily", expected_unit=u)
                for n, s, u in [
                    ("wti_daily", "WTI", "USD/barrel"),
                    ("henry_hub_daily", "HH", "USD/MMBtu"),
                ]
            }
            cfg["real_gdp_quarterly"] = dict(
                series_id="GDPC1",
                description="Real GDP",
                frequency="quarterly",
                expected_unit="billion chained 2017 USD",
                publisher={"release": "bea-gdp", "key": "A191RX"},
            )
            (root / "config/fred_series.json").write_text(json.dumps(cfg))
            (root / "data/clean/fred").mkdir(parents=True)
            # A frozen FRED WTI copy is ignored: the ratio reads EIA RWTC.
            atomic_write_bytes(
                root / "data/clean/fred/wti_daily.csv",
                ("observation_date,WTI\n2026-01-01,1\n2026-01-02,1\n").encode(),
            )
            write_eia_wti(root, [("2026-01-01", 60), ("2026-01-02", 70)])
            atomic_write_bytes(
                spot_path(root, "henry_hub_daily"),
                b"period,series,value\n2026-01-01,RNGWHHD,3\n2026-01-03,RNGWHHD,5\n",
            )
            self.assertEqual(prepare(root), 0)
            data = json.loads(
                (root / "data/clean/market_context/prepared.json").read_text()
            )
            self.assertNotIn("real_gdp_quarterly", {s["id"] for s in data["series"]})
            ratio = next(
                s for s in data["series"] if s["id"] == "oil_gas_relative_price"
            )
            self.assertEqual(
                [(p["date"], p["value"]) for p in ratio["points"]], [("2026-01-01", 20)]
            )
            self.assertIsNone(
                next(s for s in data["series"] if s["id"] == "tsa")["latest"]
            )


if __name__ == "__main__":
    unittest.main()

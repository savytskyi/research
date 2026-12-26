import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from backend.markets.energy.models import Series, Observation
from backend.markets.energy.publish import publish
from backend.markets.energy.quality import (
    RULESET_VERSION,
    aggregation_level,
    check_series,
    comparability,
    delay_status,
    mark_duplicate_series,
    normalization,
    normalized_value,
    period_days,
    values_digest,
)
from backend.markets.energy.store import Store
from tests import energy_published as published

NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def meta(**kwargs):
    base = dict(
        id="a" * 32,
        source="JODI",
        source_series_id="x",
        country="US",
        region="Americas",
        commodity="oil",
        product="crude",
        metric="production",
        frequency="monthly",
        unit="kb/d",
        scope="national",
        facility=None,
        origin_country=None,
        destination_country=None,
        title="Crude production",
        stale_after_days=120,
        metadata={},
        warning_counts={},
    )
    return {**base, **kwargs}


def monthly(values, start=2020):
    return [
        dict(
            date=f"{start + i // 12}-{i % 12 + 1:02d}-01", value=v, original_unit="KBD"
        )
        for i, v in enumerate(values)
    ]


def codes(result):
    return {f["code"] for f in result["findings"]}


class NormalizationTests(unittest.TestCase):
    def test_scale_units_map_to_canonical_units(self):
        self.assertEqual(normalization(meta(unit="mb/d"))["target_unit"], "kb/d")
        self.assertEqual(normalization(meta(unit="mb/d"))["factor"], 1000)
        stocks = normalization(meta(metric="stocks", unit="kb"))
        self.assertEqual(
            (stocks["target_unit"], stocks["method"], stocks["factor"]),
            ("mb", "scale", 0.001),
        )
        self.assertEqual(normalization(meta(unit="kb/d"))["method"], "identity")
        self.assertEqual(
            normalization(meta(metric="price", unit="USD/bbl"))["target_unit"],
            "USD/bbl",
        )

    def test_per_period_volume_flows_use_exact_calendar_days(self):
        plan = normalization(meta(unit="kb", metric="production"))
        self.assertEqual((plan["target_unit"], plan["method"]), ("kb/d", "period_days"))
        self.assertEqual(
            normalized_value(2900, plan, "2024-02-01", "monthly"), 100
        )  # leap February
        self.assertEqual(normalized_value(2800, plan, "2025-02-01", "monthly"), 100)
        self.assertIsNone(normalized_value(None, plan, "2025-02-01", "monthly"))
        self.assertEqual(period_days("2024-01-01", "annual"), 366)
        self.assertEqual(period_days("2025-04-01", "quarterly"), 91)
        m3 = normalization(meta(unit="m3 oil", metric="production"))
        self.assertAlmostEqual(
            normalized_value(
                31 * 1000 / 6.289810770432105, m3, "2025-01-01", "monthly"
            ),
            1,
        )

    def test_mass_is_never_converted_to_barrels(self):
        plan = normalization(meta(unit="Mt"))
        self.assertEqual((plan["target_unit"], plan["factor"]), ("kt", 1000))
        self.assertIn("density", plan["note"])

    def test_stock_volumes_are_not_turned_into_rates(self):
        self.assertEqual(
            normalization(meta(metric="stocks", unit="m3 oil"))["method"], "scale"
        )


class CheckTests(unittest.TestCase):
    def test_clean_series_is_ok_and_carries_ruleset(self):
        result = check_series(meta(), monthly([100 + i % 3 for i in range(36)]))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["ruleset"], RULESET_VERSION)
        self.assertEqual(result["findings"], [])

    def test_impossible_values(self):
        self.assertIn(
            "negative_value",
            codes(
                check_series(meta(metric="stocks", unit="kb"), monthly([10, -5, 12]))
            ),
        )
        self.assertEqual(
            check_series(meta(metric="stocks", unit="kb"), monthly([10, -5, 12]))[
                "status"
            ],
            "error",
        )
        # Residual measures may be negative.
        self.assertEqual(
            check_series(meta(metric="stock_change", unit="kb"), monthly([10, -5, 12]))[
                "status"
            ],
            "ok",
        )
        self.assertEqual(
            check_series(meta(metric="product_supplied"), monthly([10, -5, 12]))[
                "status"
            ],
            "ok",
        )
        self.assertEqual(
            check_series(meta(metric="utilization", unit="%"), monthly([80, 250]))[
                "status"
            ],
            "warning",
        )
        self.assertEqual(
            check_series(meta(metric="utilization", unit="%"), monthly([80, 11280]))[
                "status"
            ],
            "error",
        )
        small = check_series(
            meta(metric="stocks", unit="kb"), monthly([1000, -0.5, 1000])
        )
        self.assertEqual(small["status"], "warning")
        self.assertIn(
            "out_of_range", codes(check_series(meta(), monthly([100, 45000])))
        )
        # The ceiling is national; a world aggregate may legitimately exceed it.
        world = meta(country=None, region="World")
        self.assertNotIn(
            "out_of_range", codes(check_series(world, monthly([100_000, 101_000])))
        )

    def test_source_definitions_that_allow_negatives(self):
        net = check_series(
            meta(metric="positioning", unit="contracts"), monthly([-5000, 2000])
        )
        self.assertEqual(net["status"], "ok")
        gain = check_series(meta(product="total_liquids"), monthly([-6.2, 1.0]))
        self.assertEqual(gain["status"], "warning")
        self.assertIn("processing gain", gain["findings"][0]["detail"])

    def test_negative_prices_are_possible_but_bounded(self):
        price = meta(metric="price", unit="USD/bbl", product="crude")
        self.assertEqual(
            check_series(price, monthly([18.0, -37.63, 20.0]))["status"], "ok"
        )
        self.assertIn(
            "out_of_range", codes(check_series(price, monthly([18.0, -370.0])))
        )

    def test_unit_inconsistency(self):
        self.assertIn(
            "unit_metric_mismatch",
            codes(check_series(meta(metric="stocks", unit="kb/d"), monthly([1, 2]))),
        )
        mixed = monthly([1, 2])
        mixed[1]["original_unit"] = "bbl/day"
        result = check_series(meta(), mixed)
        self.assertIn("mixed_original_units", codes(result))
        self.assertEqual(
            result["status"], "ok"
        )  # informational: each value kept its own factor

    def test_thousand_fold_scale_break(self):
        result = check_series(
            meta(metric="imports"), monthly([30.4, 31.0, 32180.8, 33000])
        )
        self.assertIn("scale_break", codes(result))
        self.assertEqual(result["status"], "error")
        # Not across a gap, and not for zero-crossing residuals.
        gapped = monthly([30.4, None, 32180.8])
        self.assertNotIn(
            "scale_break", codes(check_series(meta(metric="imports"), gapped))
        )
        self.assertNotIn(
            "scale_break",
            codes(
                check_series(
                    meta(metric="stock_change", unit="kb"), monthly([-1, -741])
                )
            ),
        )
        # A shut-in month and a recovery are not a unit slip.
        shut_in = monthly([11.0, 10.8, 0.0147, 10.7, 11.1, 10.9])
        self.assertNotIn("scale_break", codes(check_series(meta(), shut_in)))

    def test_discontinuities_spike_versus_shift_and_recency(self):
        values = [100 + (i % 4) for i in range(40)]
        values[38] = 20  # recent spike that reverts
        result = check_series(meta(), monthly(values))
        spikes = [f for f in result["findings"] if f["code"] == "outlier_spike"]
        self.assertEqual(len(spikes), 1)
        self.assertEqual(spikes[0]["severity"], "warning")
        self.assertNotIn("level_shift", codes(result))  # the recovery is the same event
        old = [100 + (i % 4) for i in range(40)]
        for i in range(5, 40):
            old[i] += 200  # old persistent break
        shifted = check_series(meta(), monthly(old))
        self.assertEqual(
            [f["severity"] for f in shifted["findings"] if f["code"] == "level_shift"],
            ["info"],
        )
        self.assertEqual(shifted["status"], "ok")

    def test_field_level_series_skip_discontinuities(self):
        values = [100 + (i % 4) for i in range(40)]
        values[38] = 20
        field = meta(scope="official:field:1630100:SIGYN")
        self.assertNotIn("outlier_spike", codes(check_series(field, monthly(values))))

    def test_future_periods_unless_forecast(self):
        points = monthly([1, 2], start=2027)
        self.assertIn(
            "future_period", codes(check_series(meta(), points, today="2026-10-25"))
        )
        self.assertNotIn(
            "future_period",
            codes(
                check_series(meta(scope="steo_forecast"), points, today="2026-10-25")
            ),
        )

    def test_revisions_and_reused_store_warnings(self):
        result = check_series(
            meta(
                warning_counts={
                    "duplicate": 2,
                    "missing_periods": 1,
                    "irregular_report_date": 4,
                }
            ),
            monthly([100, 101]),
            revisions=[
                ("2020-01-01", 100, 40),
                ("2020-02-01", 101, 100.5),
                ("2020-03-01", 1, None),
            ],
        )
        self.assertEqual(result["revised_periods"], 2)
        self.assertEqual(result["large_revisions"], 1)
        self.assertEqual(
            result["stored_warnings"], {"duplicate": 2, "missing_periods": 1}
        )
        self.assertIn("large_revision", codes(result))

    def test_duplicate_series_across_sources(self):
        values = monthly([1, 2, 3, 4, 5, 6])
        a, b = meta(id="a" * 32, source="EIA"), meta(id="b" * 32, source="FRED")
        c = meta(id="c" * 32, source="FRED", scope="other")
        for item in (a, b, c):
            item["quality"] = check_series(item, values)
        mark_duplicate_series(
            [a, b, c], {x["id"]: values_digest(values) for x in (a, b, c)}
        )
        self.assertIn("duplicate_series", codes(a["quality"]))
        self.assertIn("duplicate_series", codes(b["quality"]))
        self.assertNotIn(
            "duplicate_series", codes(c["quality"])
        )  # different definition
        self.assertIsNone(values_digest(monthly([1, 1, 1, 1, 1, 1])))


class ComparabilityTests(unittest.TestCase):
    def test_same_definition_and_unit_scale(self):
        self.assertEqual(
            comparability(meta(), meta(source="EIA International"))["status"],
            "comparable",
        )
        result = comparability(meta(), meta(source="EIA International", unit="mb/d"))
        self.assertEqual((result["status"], result["unit"]), ("convertible", "kb/d"))
        volume = comparability(meta(), meta(source="X", unit="kb"))
        self.assertEqual(volume["status"], "convertible")

    def test_rejects_different_concepts(self):
        crude_vs_liquids = comparability(meta(), meta(product="total_liquids"))
        self.assertEqual(crude_vs_liquids["status"], "not_comparable")
        self.assertIn("different concepts", crude_vs_liquids["reasons"][0])
        self.assertIn(
            "Different measures",
            comparability(meta(), meta(metric="exports"))["reasons"][0],
        )
        self.assertIn(
            "demand proxy",
            comparability(meta(metric="consumption"), meta(metric="product_supplied"))[
                "reasons"
            ][0],
        )
        self.assertIn(
            "Stock level",
            comparability(
                meta(metric="stocks", unit="kb"), meta(metric="production", unit="kb")
            )["reasons"][0],
        )
        self.assertIn(
            "Incompatible units",
            " ".join(comparability(meta(unit="kt"), meta(unit="kb/d"))["reasons"]),
        )
        self.assertIn(
            "no resampling",
            " ".join(comparability(meta(), meta(frequency="annual"))["reasons"]),
        )
        self.assertIn(
            "Different scopes",
            " ".join(
                comparability(meta(scope="commercial"), meta(scope="strategic"))[
                    "reasons"
                ]
            ),
        )

    def test_rejects_incompatible_aggregates(self):
        region = meta(country=None, region="Europe")
        self.assertEqual(aggregation_level(region), "region")
        self.assertEqual(
            aggregation_level(meta(country=None, region="OECD Europe")),
            "analytical_region",
        )
        self.assertEqual(aggregation_level(meta(country=None, region="World")), "world")
        self.assertIn("aggregation levels", comparability(meta(), region)["reasons"][0])
        self.assertIn(
            "member countries",
            comparability(region, {**region, "source": "Eurostat"})["reasons"][0],
        )
        self.assertEqual(comparability(region, dict(region))["status"], "comparable")
        self.assertIn(
            "Different geography",
            comparability(meta(), meta(country="CA"))["reasons"][0],
        )


class DelayTests(unittest.TestCase):
    def status(self, **kwargs):
        defaults = dict(
            summary={"latest_date": "2026-10-01"},
            sync_status="ok",
            last_upstream_success_at="2026-10-24T06:00:00+00:00",
            last_success_at="2026-10-24T06:05:00+00:00",
        )
        return delay_status(meta(**{**defaults, **kwargs}), NOW)

    def test_current_and_reporting_lag(self):
        self.assertEqual(self.status(source="X")["status"], "current")
        # JODI month M is not due until ~7 weeks after it ends: August data is within lag in October.
        self.assertEqual(
            self.status(summary={"latest_date": "2026-08-01"})["status"], "current"
        )

    def test_late_publisher_with_healthy_sync(self):
        result = self.status(summary={"latest_date": "2026-05-01"})
        self.assertEqual(
            (result["status"], result["broken"]), ("source_delayed", False)
        )
        self.assertEqual(
            self.status(
                summary={"latest_date": "2026-05-01"}, last_upstream_success_at=None
            )["status"],
            "unverified_delay",
        )

    def test_broken_sync_is_distinguished(self):
        failed = self.status(sync_status="error")
        self.assertEqual((failed["status"], failed["broken"]), ("sync_failed", True))
        self.assertEqual(
            self.status(upstream_fetch_status="error")["status"], "sync_failed"
        )
        stale = self.status(last_upstream_success_at="2026-09-01T00:00:00+00:00")
        self.assertEqual((stale["status"], stale["broken"]), ("sync_stale", True))

    def test_release_calendar_awaiting(self):
        # EIA WPSR for week ending 2026-10-16 was due Wed 2026-10-21; the next is due 2026-10-28.
        weekly = dict(source="EIA", frequency="weekly", stale_after_days=21)
        self.assertEqual(
            self.status(summary={"latest_date": "2026-10-16"}, **weekly)["status"],
            "current",
        )
        self.assertEqual(
            self.status(summary={"latest_date": "2026-10-09"}, **weekly)["status"],
            "source_delayed",
        )
        late = delay_status(
            meta(
                summary={"latest_date": "2026-10-16"},
                sync_status="ok",
                **weekly,
                last_upstream_success_at="2026-10-28T15:00:00+00:00",
            ),
            datetime(2026, 10, 28, 16, tzinfo=timezone.utc),
        )
        self.assertEqual(late["status"], "awaiting_release")

    def test_missing_invalid_archival(self):
        self.assertEqual(self.status(summary=None)["status"], "missing")
        self.assertEqual(
            self.status(summary={"latest_date": "2027-01-01"})["status"], "invalid"
        )
        self.assertEqual(
            self.status(summary={"latest_date": "not a date"})["status"], "invalid"
        )
        self.assertEqual(
            self.status(
                metadata={"archival": True}, summary={"latest_date": "2020-01-01"}
            )["status"],
            "archival",
        )


class PublishIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "input.csv"
        self.input.write_text("fixture")
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.definition = Series(
            source="test",
            source_series_id="P",
            country="USA",
            commodity="oil",
            product="crude",
            metric="stocks",
            frequency="monthly",
            unit="kb",
            title="Stocks",
        )

    def ingest(self, values):
        points = [
            Observation(f"2025-{i + 1:02d}", v, v, "kb", {})
            for i, v in enumerate(values)
        ]
        return self.store.ingest(
            "test", "fixture", lambda _: [(self.definition, points)], self.input
        )

    def test_quality_and_provenance_are_published_without_touching_history(self):
        self.assertTrue(self.ingest([100, -4, 102]))
        first = publish(self.store)["series"][0]
        history = published.history(self.root, first)
        self.assertNotIn("quality", history["meta"])
        self.assertEqual(first["quality"]["status"], "error")
        self.assertEqual(first["provenance"]["aggregation_level"], "country")
        self.assertEqual(first["provenance"]["original_units"], ["kb"])
        self.assertEqual(first["provenance"]["normalization"]["target_unit"], "mb")
        self.assertIsNotNone(first["provenance"]["latest_ingested_at"])
        self.assertIsNone(
            first["provenance"]["latest_source_updated_at"]
        )  # not reported, not invented
        # A source correction is a new revision; the negative original stays auditable.
        self.input.write_text("revised")
        self.assertTrue(self.ingest([100, 40, 102]))
        second = publish(self.store)["series"][0]
        self.assertEqual(second["quality"]["status"], "ok")
        self.assertEqual(second["provenance"]["revised_periods"], 1)
        values = [
            r[0]
            for r in self.store.db.execute(
                "SELECT value FROM observation_revisions WHERE period='2025-02-01' ORDER BY id"
            )
        ]
        self.assertEqual(values, [-4, 40])
        pointer = published.catalog(self.root)
        self.assertEqual(pointer["series"][0]["quality"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()

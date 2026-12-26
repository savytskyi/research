"""Regional weekly product inventories (US, China survey; ARA / Singapore / Fujairah / Japan gaps): seasonal statistics,
category/unit compatibility, freshness and the tracked-hub weekly summary."""

from datetime import date, timedelta
import copy
import unittest

from backend.analytics.inventory_intel import api, regional_products as rp
from backend.analytics.inventory_intel.data import Obs, SeriesData
from tests.test_inventory_intel import CFG, fridays

RP = CFG["regional_products"]


TODAY = date(2026, 10, 20)
REGION = {r["id"]: r for r in RP["regions"]}


def series(sid, values, unit="kb", frequency="weekly", source="EIA"):
    return SeriesData(
        key=sid,
        title=sid,
        source=source,
        source_series_id=sid,
        frequency=frequency,
        unit=unit,
        points=[Obs(p, v, f"{p}T14:30:00Z") for p, v in sorted(values.items())],
    )


def stepped(latest, last=date(2026, 10, 16)):
    """Every week of year Y holds 100 x (Y - 2010); the last week holds `latest`."""
    values = {
        d.isoformat(): 100.0 * (d.year - 2010) for d in fridays(date(2010, 1, 1), last)
    }
    values[last.isoformat()] = latest
    return values


def us_panel(data, cfg=None):
    cfg = cfg or copy.deepcopy(CFG)
    out = rp.build(lambda sid, source="EIA": data(sid), cfg, TODAY)
    return {p["id"]: p for p in out["regions"][0]["panels"]}, out


class ConfigTests(unittest.TestCase):
    def test_shipped_config_is_valid_and_routed(self):
        rp.validate(RP)
        self.assertIn("regional_products", api.ENDPOINTS)
        self.assertEqual(
            [r["id"] for r in RP["regions"]],
            ["us", "china", "ara", "singapore", "fujairah", "japan"],
        )

    def test_only_reliable_weekly_sources_are_collected(self):
        status = {r["id"]: r["status"] for r in RP["regions"]}
        self.assertEqual(
            status,
            dict(
                us="collected",
                china="collected",
                ara="not_collected",
                singapore="not_collected",
                fujairah="not_collected",
                japan="not_collected",
            ),
        )
        for r in RP["regions"]:
            self.assertEqual(r["frequency"], "weekly")
            if r["status"] == "not_collected":
                self.assertFalse(r.get("panels"))
                for key in ("publisher", "url", "release", "licence", "access"):
                    self.assertTrue(r["source"].get(key), (r["id"], key))
                self.assertTrue(r["alternatives"])

    def test_us_panels_are_single_native_eia_series_by_category(self):
        us = RP["regions"][0]
        self.assertEqual(
            {p["category"]: p["series_id"] for p in us["panels"]},
            dict(
                crude="WCESTUS1",
                gasoline="WGTSTUS1",
                diesel_gasoil="WDISTUS1",
                jet="WKJSTUS1",
                residual_fuel="WRESTUS1",
                propane="WPRSTUS1",
            ),
        )

    def test_singapore_aggregates_are_not_mapped_to_narrow_products(self):
        sg = next(r for r in RP["regions"] if r["id"] == "singapore")
        self.assertIn("light_distillates", sg["native_categories"])
        self.assertIn("middle_distillates", sg["native_categories"])
        for narrow in ("gasoline", "diesel_gasoil", "jet"):
            self.assertNotIn(narrow, sg["native_categories"])

    def test_ara_reports_tonnes_not_barrels(self):
        ara = next(r for r in RP["regions"] if r["id"] == "ara")
        self.assertEqual(ara["unit"], "kt")

    def test_overlapping_categories_in_one_region_are_rejected(self):
        bad = copy.deepcopy(RP)
        next(r for r in bad["regions"] if r["id"] == "singapore")[
            "native_categories"
        ].append("gasoline")  # inside light distillates
        with self.assertRaisesRegex(ValueError, "light_distillates overlaps gasoline"):
            rp.validate(bad)

    def test_monthly_region_is_rejected(self):
        bad = copy.deepcopy(RP)
        bad["regions"][2]["frequency"] = "monthly"
        with self.assertRaisesRegex(
            ValueError, "monthly stocks are not a weekly substitute"
        ):
            rp.validate(bad)

    def test_unknown_category_unit_and_duplicates_are_rejected(self):
        for mutate, message in [
            (
                lambda c: c["regions"][0]["panels"][0].update(category="diesel"),
                "unknown category diesel",
            ),
            (lambda c: c["regions"][0].update(unit="mb"), "unknown unit mb"),
            (
                lambda c: c["regions"][0]["panels"][1].update(category="crude"),
                "a category appears twice",
            ),
            (
                lambda c: c["regions"][2].update(panels=[c["regions"][0]["panels"][0]]),
                "not collected has no panels",
            ),
            (lambda c: c["regions"][1].pop("max_age_days"), "needs max_age_days"),
            (
                lambda c: c["regions"][0].update(overlaps=["nowhere"]),
                "overlaps must name other configured regions",
            ),
            (
                lambda c: c["regions"][0].update(overlaps=["us"]),
                "overlaps must name other configured regions",
            ),
            (
                lambda c: c["regions"][0]["panels"][0].update(
                    series_id=["WGTSTUS1", "WBCSTUS1"]
                ),
                "exactly one native series",
            ),
        ]:
            bad = copy.deepcopy(RP)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, message):
                rp.validate(bad)


class CompatibilityTests(unittest.TestCase):
    def p(self, category, unit="kb", frequency="weekly"):
        return dict(category=category, unit=unit, frequency=frequency)

    def test_same_category_frequency_and_unit_compare_fully(self):
        self.assertEqual(
            rp.compatibility(self.p("gasoline"), self.p("gasoline")),
            dict(levels=True, seasonal_position=True, reasons=[]),
        )

    def test_barrels_and_tonnes_compare_only_by_seasonal_position(self):
        c = rp.compatibility(
            self.p("diesel_gasoil", "kb"), self.p("diesel_gasoil", "kt")
        )
        self.assertFalse(c["levels"])
        self.assertTrue(c["seasonal_position"])
        self.assertIn("no conversion", c["reasons"][0])

    def test_broad_and_narrow_categories_never_compare(self):
        c = rp.compatibility(self.p("gasoline"), self.p("light_distillates"))
        self.assertEqual((c["levels"], c["seasonal_position"]), (False, False))
        c = rp.compatibility(self.p("jet"), self.p("middle_distillates"))
        self.assertEqual((c["levels"], c["seasonal_position"]), (False, False))

    def test_monthly_never_compares_with_weekly(self):
        c = rp.compatibility(self.p("crude"), self.p("crude", frequency="monthly"))
        self.assertEqual((c["levels"], c["seasonal_position"]), (False, False))

    def test_comparison_table_explains_singapore_and_ara(self):
        out = rp.build(lambda sid, source: None, copy.deepcopy(CFG), TODAY)
        rows = {
            r["category"]: {c["region"]: c for c in r["cells"]}
            for r in out["comparison"]
        }
        self.assertEqual(rows["gasoline"]["singapore"]["status"], "not_comparable")
        self.assertIn("Light distillates", rows["gasoline"]["singapore"]["reason"])
        self.assertEqual(rows["jet"]["singapore"]["status"], "not_comparable")
        self.assertEqual(rows["gasoline"]["ara"]["status"], "not_collected")
        self.assertEqual(rows["middle_distillates"]["us"]["status"], "not_comparable")
        self.assertEqual(rows["residual_fuel"]["singapore"]["status"], "not_collected")
        self.assertEqual(rows["crude"]["ara"]["status"], "not_reported")


class PanelTests(unittest.TestCase):
    def test_wrong_unit_or_frequency_makes_the_panel_unavailable(self):
        weeks = stepped(500.0)
        panels, _ = us_panel(
            lambda sid: series(
                sid,
                weeks,
                unit="mb" if sid == "WKJSTUS1" else "kb",
                frequency="monthly" if sid == "WRESTUS1" else "weekly",
            )
        )
        self.assertFalse(panels["us_jet"]["available"])
        self.assertIn("stored in mb", panels["us_jet"]["reason"])
        self.assertFalse(panels["us_residual"]["available"])
        self.assertIn("is monthly", panels["us_residual"]["reason"])
        self.assertTrue(panels["us_crude"]["available"])

    def test_missing_series_is_reported_not_filled(self):
        panels, _ = us_panel(
            lambda sid: None if sid == "WPRSTUS1" else series(sid, stepped(500.0))
        )
        self.assertFalse(panels["us_propane"]["available"])
        self.assertIn("not in the energy catalog", panels["us_propane"]["reason"])

    def test_below_range_distances_and_same_week_history(self):
        panels, _ = us_panel(lambda sid: series(sid, stepped(50.0)))
        p = panels["us_gasoline"]
        s, latest = p["seasonal"], p["latest"]
        self.assertEqual(latest["period"], "2026-10-16")
        self.assertEqual(latest["change"], 50.0 - 1600.0)
        # Aligned week of 2021..2025 holds 1100..1500.
        self.assertEqual((s["range_low"], s["range_high"]), (1100.0, 1500.0))
        self.assertEqual(
            (s["distance_to_low"], s["distance_to_high"]), (-1050.0, -1450.0)
        )
        self.assertEqual(s["range_position"], "below")
        self.assertAlmostEqual(s["range_position_pct"], -262.5)
        self.assertEqual(
            [w["year"] for w in s["same_week"]], [2025, 2024, 2023, 2022, 2021]
        )
        self.assertEqual(
            [w["value"] for w in s["same_week"]],
            [1500.0, 1400.0, 1300.0, 1200.0, 1100.0],
        )
        self.assertEqual(
            [w["difference"] for w in s["same_week"]],
            [-1450.0, -1350.0, -1250.0, -1150.0, -1050.0],
        )
        self.assertEqual(
            {w["change"] for w in s["same_week"]}, {0.0}
        )  # flat within each year
        self.assertEqual(latest["percentile"], 0.0)
        # History from 2010 (the first stored year, after history_first_year 2006): 16 prior years; only 2010 (0) is lower.
        self.assertEqual(
            (s["all_years_percentile"], s["all_years_n"], s["all_years_first"]),
            (6.25, 16, 2010),
        )

    def test_inside_range_percentiles(self):
        panels, _ = us_panel(lambda sid: series(sid, stepped(1300.0)))
        s = panels["us_crude"]["seasonal"]
        self.assertEqual(s["range_position"], "within")
        self.assertAlmostEqual(s["range_position_pct"], 50.0)
        self.assertEqual((s["distance_to_low"], s["distance_to_high"]), (200.0, -200.0))
        # 2010..2025 = 0..1500; 1300 ties one year: (13 + 0.5) / 16.
        self.assertAlmostEqual(s["all_years_percentile"], 84.375)

    def test_above_range(self):
        s = us_panel(lambda sid: series(sid, stepped(2000.0)))[0]["us_distillate"][
            "seasonal"
        ]
        self.assertEqual(s["range_position"], "above")
        self.assertAlmostEqual(s["range_position_pct"], 225.0)

    def test_missing_prior_year_week_leaves_a_gap_and_no_range(self):
        values = stepped(1300.0)
        del values[
            "2023-10-13"
        ]  # the aligned week of 2023 (nearest 2026-10-16 within 3 days)
        s = us_panel(lambda sid: series(sid, values))[0]["us_jet"]["seasonal"]
        self.assertEqual([w["value"] for w in s["same_week"]][2], None)
        self.assertIsNone(s["range_low"])
        self.assertIsNone(s["range_position"])

    def test_us_panels_match_us_inventory_detail(self):
        """The same seasonal numbers as the US Petroleum Inventory Detail charts (shared chart_payload)."""
        from backend.analytics.inventory_intel import us_detail

        values = stepped(1300.0)
        loader = lambda sid: series(sid, values)
        cfg = copy.deepcopy(CFG)
        cfg["us_detail"]["history_first_year"] = cfg["regional_products"][
            "history_first_year"
        ]
        detail = {c["id"]: c for c in us_detail.build(loader, cfg)["charts"]}
        panel = us_panel(loader, cfg)[0]["us_gasoline"]
        for key in ("value", "change", "average", "percentile", "year_change"):
            self.assertEqual(
                panel["latest"][key], detail["gasoline"]["latest"][key], key
            )


def mysteel_weeks(last=date(2026, 11, 12), start=date(2023, 10, 19), level=10000.0):
    """Thursday survey dates from the first Mysteel week; the last week builds by 300 kt."""
    values, d = {}, start
    while d <= last:
        values[d.isoformat()] = level
        d += timedelta(days=7)
    values[last.isoformat()] = level + 300.0
    return values


def loader(us_values, china_values=None, us_unit="kb"):
    def load(sid, source="EIA"):
        if source == "Mysteel":
            return (
                series(sid, china_values, unit="kt", source="Mysteel")
                if china_values
                else None
            )
        return series(sid, us_values, unit=us_unit)

    return load


class ChinaRegionTests(unittest.TestCase):
    def test_china_is_the_existing_mysteel_survey_in_kt(self):
        china = REGION["china"]
        self.assertEqual(
            (china["status"], china["unit"], china["frequency"]),
            ("collected", "kt", "weekly"),
        )
        self.assertEqual(
            {
                p["category"]: (p["catalog_source"], p["series_id"])
                for p in china["panels"]
            },
            dict(
                gasoline=("Mysteel", "china_gasoline_commercial_inventory_weekly"),
                diesel_gasoil=("Mysteel", "china_diesel_commercial_inventory_weekly"),
            ),
        )
        for words in ("not national total", "strategic", "no crude"):
            self.assertIn(words, china["scope"])

    def test_loader_is_asked_for_the_panel_source(self):
        calls = []
        rp.build(
            lambda sid, source: calls.append((source, sid)), copy.deepcopy(CFG), TODAY
        )
        self.assertIn(("Mysteel", "china_diesel_commercial_inventory_weekly"), calls)
        self.assertIn(("EIA", "WCESTUS1"), calls)

    def test_short_history_has_no_range_and_says_so(self):
        out = rp.build(
            loader(stepped(1300.0, last=date(2026, 11, 6)), mysteel_weeks()),
            copy.deepcopy(CFG),
            date(2026, 11, 16),
        )
        china = {
            p["id"]: p
            for p in next(r for r in out["regions"] if r["id"] == "china")["panels"]
        }
        p = china["china_diesel"]
        self.assertTrue(p["available"])
        self.assertEqual(p["unit"], "kt")
        self.assertEqual(p["latest"]["change"], 300.0)
        self.assertIsNone(p["latest"]["percentile"])
        self.assertIsNone(p["seasonal"]["range_low"])
        self.assertTrue(
            any("No 5-year range" in w and "2023-10-19" in w for w in p["warnings"])
        )
        # Same week last year is still available (2025-11-13 is within 3 days of 2026-11-12 shifted a year).
        self.assertEqual(p["latest"]["year_ago_period"], "2025-11-13")
        self.assertEqual(p["latest"]["year_change"], 300.0)

    def test_restricted_hubs_carry_verified_licence_facts(self):
        self.assertIn(
            "Redistribution of FEDCom/Platts Fujairah Inventory Data is not permitted without a license",
            REGION["fujairah"]["source"]["licence"],
        )
        self.assertIn("cumulating", REGION["japan"]["source"]["licence"])
        for rid in ("ara", "singapore", "fujairah", "japan"):
            self.assertEqual(REGION[rid]["status"], "not_collected")
            self.assertTrue(REGION[rid]["gap"])
        # Fujairah and Singapore publish broad distillate aggregates only.
        self.assertNotIn("gasoline", REGION["fujairah"]["native_categories"])
        self.assertIn("middle_distillates", REGION["fujairah"]["native_categories"])


class FreshnessTests(unittest.TestCase):
    def test_age_against_the_regions_lag(self):
        us = REGION["us"]
        self.assertEqual(
            rp.freshness("2026-11-06", us, date(2026, 11, 16)),
            dict(age_days=10, max_age_days=13, stale=False, stale_after="2026-11-19"),
        )
        self.assertTrue(rp.freshness("2026-11-06", us, date(2026, 11, 20))["stale"])

    def test_stale_panel_is_flagged_not_hidden(self):
        panels, _ = us_panel(
            lambda sid: series(sid, stepped(1300.0))
        )  # latest 2026-10-16, today 2026-10-20
        self.assertFalse(panels["us_crude"]["freshness"]["stale"])
        cfg = copy.deepcopy(CFG)
        out = rp.build(loader(stepped(1300.0)), cfg, date(2026, 11, 16))
        crude = out["regions"][0]["panels"][0]
        self.assertTrue(crude["available"])
        self.assertTrue(crude["freshness"]["stale"])
        self.assertTrue(
            any(
                w.startswith("Stale: latest week 2026-10-16 is 31 days old")
                for w in crude["warnings"]
            )
        )


class WeeklySummaryTests(unittest.TestCase):
    def rows(self, out):
        return {r["category"]: r for r in out["weekly_summary"]["rows"]}

    def test_summary_is_a_tracked_hub_basket_and_lists_missing_hubs(self):
        out = rp.build(
            loader(stepped(1300.0, last=date(2026, 11, 6)), mysteel_weeks()),
            copy.deepcopy(CFG),
            date(2026, 11, 16),
        )
        s = out["weekly_summary"]
        self.assertEqual(s["kind"], "tracked_hub_basket")
        self.assertIn("never global", s["note"])
        self.assertIn("within 3 days of each other", s["note"])
        self.assertEqual(s["collected"], ["us", "china"])
        self.assertEqual(
            [r["region"] for r in s["not_collected"]],
            ["ara", "singapore", "fujairah", "japan"],
        )
        diesel = self.rows(out)["diesel_gasoil"]
        self.assertEqual([m["region"] for m in diesel["members"]], ["us", "china"])
        self.assertEqual({m["region"] for m in diesel["missing"]}, {"ara", "japan"})
        # Singapore and Fujairah report middle distillates only: they are missing from that row, not from diesel.
        self.assertEqual(
            {m["region"] for m in self.rows(out)["middle_distillates"]["missing"]},
            {"singapore", "fujairah"},
        )
        china = diesel["members"][1]
        self.assertEqual(
            (china["unit"], china["period"], china["change"]),
            ("kt", "2026-11-12", 300.0),
        )
        self.assertAlmostEqual(china["change_pct"], 3.0)
        b = diesel["basket"]
        self.assertFalse(b["available"])
        self.assertTrue(any("units differ (kb vs kt)" in r for r in b["reasons"]))
        self.assertTrue(
            any("reporting weeks differ by 6 days" in r for r in b["reasons"])
        )

    def two_barrel_hubs(
        self, overlaps=(), china_last=date(2026, 11, 6), today=date(2026, 11, 10)
    ):
        """China reconfigured as a barrel region reporting Fridays: only then may a basket total exist."""
        cfg = copy.deepcopy(CFG)
        china = next(
            r for r in cfg["regional_products"]["regions"] if r["id"] == "china"
        )
        china["unit"] = "kb"
        china["overlaps"] = list(overlaps)
        values = {
            k: v
            for k, v in mysteel_weeks(last=china_last, start=date(2023, 10, 20)).items()
        }

        def load(sid, source="EIA"):
            return series(
                sid,
                values
                if source == "Mysteel"
                else stepped(1300.0, last=date(2026, 11, 6)),
                unit="kb",
                source=source,
            )

        return self.rows(rp.build(load, cfg, today))

    def test_basket_only_when_unit_week_and_freshness_line_up(self):
        b = self.two_barrel_hubs()["gasoline"]["basket"]
        self.assertTrue(b["available"], b)
        self.assertEqual(b["unit"], "kb")
        self.assertEqual(b["regions"], ["china", "us"])
        self.assertEqual(b["level"], 1300.0 + 10300.0)
        self.assertEqual(b["change"], (1300.0 - 1600.0) + 300.0)
        self.assertIn("not global", b["label"])
        # Single-region categories never get a "basket".
        self.assertFalse(self.two_barrel_hubs()["crude"]["basket"]["available"])

    def test_overlapping_scopes_are_never_summed(self):
        b = self.two_barrel_hubs(overlaps=["us"])["gasoline"]["basket"]
        self.assertFalse(b["available"])
        self.assertTrue(any("double count" in r for r in b["reasons"]))

    def test_stale_member_blocks_the_basket(self):
        b = self.two_barrel_hubs(today=date(2026, 11, 25))["gasoline"]["basket"]
        self.assertFalse(b["available"])
        self.assertTrue(any(r.startswith("stale:") for r in b["reasons"]))

    def test_misaligned_weeks_block_the_basket(self):
        b = self.two_barrel_hubs(
            china_last=date(2026, 10, 30), today=date(2026, 11, 8)
        )["gasoline"]["basket"]
        self.assertFalse(b["available"])
        self.assertTrue(
            any("reporting weeks differ by 7 days" in r for r in b["reasons"])
        )


class InputsTests(unittest.TestCase):
    def test_non_eia_regional_series_read_release_times_from_metadata(self):
        calls = []

        class FakeCatalog:
            def series(
                self, source, sid, events, as_of=None, release_from_metadata=False
            ):
                calls.append((source, sid, release_from_metadata))
                return None

        inputs = api.Inputs.__new__(api.Inputs)
        inputs.catalog, inputs.events, inputs.as_of = FakeCatalog(), None, None
        inputs.cache, inputs.series_cache = {}, {}
        inputs.regional("china_diesel_commercial_inventory_weekly", "Mysteel")
        inputs.regional("WCESTUS1")
        self.assertEqual(
            calls,
            [
                ("Mysteel", "china_diesel_commercial_inventory_weekly", True),
                ("EIA", "WCESTUS1", False),
            ],
        )


if __name__ == "__main__":
    unittest.main()

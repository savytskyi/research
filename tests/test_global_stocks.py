"""inventory_intel/global_stocks.py: observed OECD vs unobserved residual split of the STEO world stock change."""

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from backend.analytics.inventory_intel import api
from backend.analytics.inventory_intel import global_stocks as g
from tests.synthetic_documents import steo_publication

FLOW = dict(
    unit="mb/d",
    context="Total crude oil and other liquids inventory net withdrawals (million barrels per day)",
    table="3atab",
    definition="f",
)
LEVEL = dict(
    unit="million bbl",
    context="End-of-period commercial crude oil and other liquids inventories (million barrels)",
    table="3atab",
    definition="l",
)


def release(months, us_level, oecd_level, us_w, oo_w, res_w, forecast=()):
    """Curves for one release; world = us + other OECD + residual unless overridden."""

    def curve(values, extra=None):
        out = [
            dict(period=p, value=v, status="historical") for p, v in zip(months, values)
        ]
        return out + [
            dict(period=p, value=v, status="estimate_forecast")
            for p, v in (extra or [])
        ]

    world = [a + b + c for a, b, c in zip(us_w, oo_w, res_w)]
    f = dict(forecast)
    return dict(
        series={
            "t3_stchange_world": dict(FLOW, label="World total"),
            "t3_stchange_us": dict(FLOW, label="United States"),
            "t3_stchange_ooecd": dict(FLOW, label="Other OECD"),
            "t3_stchange_noecd": dict(FLOW, label="Other"),
            "pasc_us": dict(LEVEL, label="United States"),
            "pasc_oecd_t3": dict(LEVEL, label="OECD total"),
        },
        curves={
            "t3_stchange_world": curve(world, f.get("world")),
            "t3_stchange_us": curve(us_w, f.get("us")),
            "t3_stchange_ooecd": curve(oo_w, f.get("oo")),
            "t3_stchange_noecd": curve(res_w, f.get("res")),
            "pasc_us": curve(us_level, f.get("us_level")),
            "pasc_oecd_t3": curve(oecd_level, f.get("oecd_level")),
        },
    )


def window_fixture(
    root, missing_world=None, missing_residual=None, months=None, level_changes=None
):
    """Write the investigation's fixture, retaining published world evidence in the residual gap."""
    periods = months or ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04"]
    residual = [0, -1, -1, 5, -1] if months is None else [-1] * len(months)
    n = len(periods)
    body = release(periods, [1200] * n, [2800] * n, [0] * n, [0] * n, residual)
    for code, gap in ((g.WORLD, missing_world), (g.RESIDUAL, missing_residual)):
        body["curves"][code] = [p for p in body["curves"][code] if p["period"] != gap]
    for code in g.LEVELS:
        for point in body["curves"][code]:
            point.update((level_changes or {}).get((code, point["period"]), {}))
    base = root / "data/derived/steo"
    base.mkdir(parents=True, exist_ok=True)
    (root / "config").mkdir(exist_ok=True)
    shutil.copy(
        Path(__file__).resolve().parents[1] / "config/inventory_intel.json",
        root / "config/inventory_intel.json",
    )
    content = json.dumps(dict(body, source="fixture")).encode()
    file = "window.json"
    (base / file).write_bytes(content)
    item = dict(
        vintage="2026-06",
        released="2026-06-09",
        publication=steo_publication("2026-06-09"),
        file=file,
        sha256=hashlib.sha256(content).hexdigest(),
    )
    (base / "index.json").write_text(json.dumps(dict(vintages=[item])))


def fixture_api(root):
    return api.handle(
        "global_stocks", dict(as_of="2026-06-12", provenance="strict"), root=root
    )


class GlobalStocksTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        base = self.root / "data/derived/steo"
        base.mkdir(parents=True)
        (self.root / "config").mkdir()
        shutil.copy(
            Path(__file__).resolve().parents[1] / "config/inventory_intel.json",
            self.root / "config/inventory_intel.json",
        )
        months = ["2026-01", "2026-02", "2026-03"]
        # Old release: Other OECD withdrawals include government stocks (0.1 mb/d off the commercial level change).
        old = release(
            months[:2], [1200, 1172], [2800, 2758], [1.0, 1.0], [0.0, 0.6], [0.5, 0.5]
        )
        # Feb: US commercial −28 mb over 28 days = −1.0 mb/d; US withdrawals 1.5 → SPR draw 0.5 mb/d.
        # Other OECD commercial 1600 → 1586 = −0.5 mb/d → withdrawal 0.5.
        # Mar: US commercial +31 = +1.0 mb/d; US withdrawal −1.0 → SPR 0. Other OECD 1586 → 1617 = +1.0 → withdrawal −1.0.
        new = release(
            months,
            [1200, 1172, 1203],
            [2800, 2758, 2820],
            [0.2, 1.5, -1.0],
            [0.1, 0.5, -1.0],
            [-0.3, 2.0, 0.5],
            forecast={
                "world": [("2026-04", -1.0)],
                "us": [("2026-04", -0.4)],
                "oo": [("2026-04", -0.3)],
                "res": [("2026-04", -0.3)],
                "us_level": [("2026-04", 1215)],
                "oecd_level": [("2026-04", 2841)],
            },
        )
        index = []
        for vintage, released, body in [
            ("2026-03", "2026-03-10", old),
            ("2026-04", "2026-04-07", new),
        ]:
            (base / f"{vintage}.json").write_text(
                json.dumps(dict(body, source=f"https://x/{vintage}"))
            )
            index.append(
                dict(
                    vintage=vintage,
                    released=released,
                    file=f"{vintage}.json",
                    publication=steo_publication(released),
                )
            )
        (base / "index.json").write_text(json.dumps(dict(vintages=index)))

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_components_sum_to_world_and_split_spr(self):
        d = g.build(self.root)
        self.assertEqual(
            [r["period"] for r in d["history"]], ["2026-01", "2026-02", "2026-03"]
        )
        jan, feb, mar = d["history"]
        self.assertEqual(jan["mb"]["world"], 0)
        self.assertIsNone(jan["mb"]["observed"])
        self.assertAlmostEqual(feb["mbd"]["us_commercial"], -1.0)
        self.assertAlmostEqual(feb["mbd"]["us_spr"], -0.5)
        self.assertAlmostEqual(feb["mbd"]["other_oecd"], -0.5)
        self.assertAlmostEqual(feb["mbd"]["residual"], -2.0)
        self.assertAlmostEqual(feb["mbd"]["world"], -4.0)
        self.assertAlmostEqual(feb["mb"]["world"], -112.0)  # 28 days
        for r in (feb, mar):
            parts = sum(r["mbd"][k] for k in g.COMPONENTS)
            self.assertAlmostEqual(parts, r["mbd"]["world"], places=3)
            self.assertAlmostEqual(
                r["mbd"]["observed"] + r["mbd"]["residual"], r["mbd"]["world"], places=3
            )
        self.assertAlmostEqual(mar["mbd"]["us_spr"], 0.0)
        self.assertEqual(mar["vintage"], "2026-04")

    def test_release_with_government_stocks_in_other_oecd_is_excluded(self):
        d = g.build(self.root)
        self.assertEqual(d["source"]["first_accepted_release"], "2026-04")
        self.assertEqual(d["source"]["excluded_releases"], 1)
        self.assertIn("government", d["source"]["excluded_example"]["reason"])

    def test_forecast_months_come_from_newest_release_and_are_labelled(self):
        d = g.build(self.root)
        self.assertEqual(
            [(r["period"], r["status"]) for r in d["forecast"]],
            [("2026-04", "estimate_forecast")],
        )
        self.assertAlmostEqual(d["forecast"][0]["mbd"]["world"], 1.0)
        self.assertAlmostEqual(d["forecast"][0]["mb"]["us_commercial"], 12.0)
        self.assertIsNone(d["forecast"][0]["mb"]["observed"])
        self.assertIsNone(d["forecast"][0]["mbd"]["observed"])
        self.assertEqual(d["coverage"]["last_period"], "2026-03")

    def test_point_in_time_uses_only_published_releases(self):
        with self.assertRaises(
            g.InputError
        ):  # only the old (failing) release was out by then
            g.build(self.root, datetime(2026, 3, 20, tzinfo=timezone.utc))
        with self.assertRaises(g.InputError):
            g.build(self.root, datetime(2026, 1, 1, tzinfo=timezone.utc))

    def test_reading_never_calls_residual_observed(self):
        rows = [
            dict(
                period=p,
                mb=dict(
                    world=w,
                    observed=o,
                    residual=w - o,
                    us_commercial=o,
                    us_spr=0,
                    other_oecd=0,
                ),
            )
            for p, w, o in [
                ("2026-01", 30, -10),
                ("2026-02", 30, -10),
                ("2026-03", 30, -10),
            ]
        ]
        r = g.reading(g.summarize(rows), 5.0)
        self.assertTrue(
            r["headline"].startswith(
                "Jan 2026 to Mar 2026: the world balance implies a build of 90 mb"
            ),
            r["headline"],
        )
        self.assertIn("draw of 30 mb", r["text"])
        self.assertIn("unobserved residual, not a measured inventory", r["text"])
        self.assertIn("opposite directions", r["caveat"])

    def test_investigation_full_and_residual_gap(self):
        for gap in (None, "2026-03"):
            with self.subTest(gap=gap):
                window_fixture(self.root, missing_residual=gap)
                data = fixture_api(self.root)
                monthly = {r["period"]: r["mb"]["world"] for r in data["history"]}
                self.assertEqual(
                    list(monthly.items()),
                    [
                        ("2025-12", 0),
                        ("2026-01", 31),
                        ("2026-02", 28),
                        ("2026-03", -155),
                        ("2026-04", 30),
                    ],
                )
                windows = {s["label"]: s for s in data["summary"]}
                for label, start, volume, days in (
                    ("Last 3 months", "2026-02", -97, 89),
                    ("2026 to date", "2026-01", -66, 120),
                ):
                    aggregate = windows[label]
                    self.assertEqual(
                        (aggregate["start"], aggregate["end"]), (start, "2026-04")
                    )
                    self.assertEqual(aggregate["mb"]["world"], volume)
                    self.assertEqual(aggregate["mbd"]["world"], round(volume / days, 3))
                    self.assertEqual(aggregate["coverage"]["missing_world_months"], [])
                    self.assertEqual(
                        aggregate["coverage"]["missing_component_months"],
                        [gap] if gap else [],
                    )
                    self.assertEqual(
                        aggregate["mb"]["residual"], None if gap else volume
                    )
                    self.assertEqual(aggregate["mb"]["observed"], None if gap else 0)
                    self.assertEqual(
                        aggregate["mb"]["world"],
                        sum(
                            value
                            for period, value in monthly.items()
                            if start <= period <= "2026-04"
                        ),
                    )
                self.assertIn("Feb 2026 to Apr 2026", data["reading"]["headline"])
                self.assertIn("draw of 97 mb", data["reading"]["headline"])
                if gap:
                    self.assertIn(
                        "Component coverage is incomplete for Mar 2026",
                        data["reading"]["text"],
                    )

    def test_investigation_historical_world_with_forecast_oecd_inventory(self):
        window_fixture(
            self.root,
            level_changes={
                (g.OECD_LEVEL, "2026-04"): dict(value=3200, status="estimate_forecast")
            },
        )
        data = fixture_api(self.root)
        self.assertEqual(
            data["oecd_level"],
            dict(
                period="2026-03",
                status="historical",
                oecd_commercial_mb=2800,
                us_commercial_mb=1200,
            ),
        )
        april = data["history"][-1]
        self.assertEqual((april["period"], april["status"]), ("2026-04", "historical"))
        self.assertEqual(april["mb"]["world"], 30)
        self.assertIsNone(april["mb"]["observed"])
        self.assertEqual(data["forecast"], [])
        for summary in data["summary"]:
            self.assertIsNone(summary["mb"]["observed"])
            self.assertEqual(
                summary["coverage"]["missing_component_months"], ["2026-04"]
            )
        self.assertIn(
            "Component coverage is incomplete for Apr 2026", data["reading"]["text"]
        )

    def test_component_gap_and_forecast_do_not_bypass_a_resolved_conflict(self):
        window_fixture(
            self.root,
            missing_residual="2026-03",
            level_changes={
                (g.OECD_LEVEL, "2026-04"): dict(value=3200, status="estimate_forecast")
            },
        )
        index = self.root / "data/derived/steo/index.json"
        archive = json.loads(index.read_bytes())
        start, end = "2026-06-11T18:00:00Z", "2026-06-11T19:00:00Z"
        archive["edition_conflicts"] = [
            dict(
                vintage="2026-06",
                edition_conflict_at=start,
                resolved_at=end,
                error="Active STEO edition is ambiguous",
            )
        ]
        index.write_text(json.dumps(archive))

        def read(at):
            return api.handle(
                "global_stocks", dict(as_of=at, provenance="strict"), root=self.root
            )

        # Warm the resolved view, then replay inside the earlier interval.
        for at in (end, "2026-06-11T17:59:59Z"):
            data = read(at)
            self.assertEqual(data["oecd_level"]["period"], "2026-03")
            self.assertEqual(data["oecd_level"]["oecd_commercial_mb"], 2800)
            self.assertEqual(data["oecd_level"]["us_commercial_mb"], 1200)
            self.assertEqual(
                [s["mb"]["world"] for s in data["summary"]], [30, -97, -66]
            )
            for summary in data["summary"][1:]:
                self.assertEqual(
                    summary["coverage"]["missing_component_months"],
                    ["2026-03", "2026-04"],
                )
                self.assertIsNone(summary["mb"]["observed"])
            for cutoff in (start, "2026-06-11T18:59:59Z"):
                with self.assertRaisesRegex(api.ApiError, "ambiguous") as caught:
                    read(cutoff)
                self.assertEqual(caught.exception.status, 503)

    def test_latest_level_requires_historical_us_and_oecd_in_the_same_month(self):
        for changes, pair, april_observed in (
            ({}, "2026-04", 0),
            (
                {(g.US_LEVEL, "2026-04"): dict(value=1300, status="estimate_forecast")},
                "2026-03",
                None,
            ),
            ({(g.US_LEVEL, "2026-04"): dict(value=None)}, "2026-03", None),
            ({(g.OECD_LEVEL, "2026-04"): dict(value=None)}, "2026-03", None),
            (
                {
                    (g.US_LEVEL, "2026-04"): dict(value=None),
                    (g.OECD_LEVEL, "2026-03"): dict(value=None),
                },
                "2026-02",
                None,
            ),
            (
                {
                    (g.OECD_LEVEL, "2026-03"): dict(
                        value=3200, status="estimate_forecast"
                    ),
                },
                "2026-04",
                None,
            ),
        ):
            with self.subTest(changes=changes):
                window_fixture(self.root, level_changes=changes)
                data = fixture_api(self.root)
                self.assertEqual(
                    data["oecd_level"],
                    dict(
                        period=pair,
                        status="historical",
                        oecd_commercial_mb=2800,
                        us_commercial_mb=1200,
                    ),
                )
                self.assertEqual(data["history"][-1]["mb"]["observed"], april_observed)

    def test_missing_world_months_withhold_only_affected_calendar_windows(self):
        for gap in ("2026-01", "2026-02", "2026-03", "2026-04"):
            with self.subTest(gap=gap):
                window_fixture(self.root, missing_world=gap)
                data = fixture_api(self.root)
                latest, last_three, ytd = data["summary"]
                self.assertEqual(data["coverage"]["last_period"], "2026-04")
                self.assertEqual(data["oecd_level"]["period"], "2026-04")
                self.assertIsNone(
                    next(row for row in data["history"] if row["period"] == gap)["mb"][
                        "world"
                    ]
                )
                for aggregate, start in (
                    (latest, "2026-04"),
                    (last_three, "2026-02"),
                    (ytd, "2026-01"),
                ):
                    self.assertEqual(
                        (aggregate["start"], aggregate["end"]), (start, "2026-04")
                    )
                    if start <= gap:
                        self.assertEqual(
                            aggregate["coverage"]["missing_world_months"], [gap]
                        )
                        self.assertIsNone(aggregate["mb"]["world"])
                        self.assertIsNone(aggregate["mbd"]["world"])
                    else:
                        self.assertEqual(
                            aggregate["coverage"]["missing_world_months"], []
                        )
                        self.assertIsNotNone(aggregate["mb"]["world"])
                if gap == "2026-01":
                    self.assertIn("draw of 97 mb", data["reading"]["headline"])
                else:
                    self.assertIsNone(data["reading"])

    def test_month_without_any_flow_does_not_disappear_from_the_window(self):
        window_fixture(self.root)
        rows = [
            r for r in fixture_api(self.root)["history"] if r["period"] != "2026-03"
        ]
        _, last_three, ytd = g.summarize(rows)
        for aggregate in (last_three, ytd):
            self.assertEqual(aggregate["coverage"]["missing_world_months"], ["2026-03"])
            self.assertEqual(
                aggregate["coverage"]["missing_component_months"], ["2026-03"]
            )
            self.assertIsNone(aggregate["mb"]["world"])
            self.assertIsNone(aggregate["mbd"]["world"])

    def test_calendar_windows_across_year_boundary_and_leap_day(self):
        window_fixture(self.root, months=["2023-11", "2023-12", "2024-01", "2024-02"])
        data = fixture_api(self.root)
        latest, last_three, ytd = data["summary"]
        self.assertEqual(latest["mb"]["world"], 29)
        self.assertEqual(
            (last_three["start"], last_three["end"]), ("2023-12", "2024-02")
        )
        self.assertEqual(last_three["mb"]["world"], 91)
        self.assertEqual(last_three["mbd"]["world"], 1)
        self.assertEqual((ytd["start"], ytd["end"]), ("2024-01", "2024-02"))
        self.assertEqual(ytd["mb"]["world"], 60)
        self.assertEqual(ytd["mbd"]["world"], 1)
        self.assertIn("Dec 2023 to Feb 2024", data["reading"]["headline"])
        self.assertIn("build of 91 mb", data["reading"]["headline"])

    def test_whole_component_missing_or_incompatible_preserves_world(self):
        for code in (g.US_LEVEL, g.OTHER_OECD, g.RESIDUAL):
            with self.subTest(code=code):
                window_fixture(self.root)
                base = self.root / "data/derived/steo"
                path = base / "window.json"
                original = path.read_bytes()
                fixture_api(self.root)  # populate extraction caches
                body = json.loads(original)
                del body["series"][code]
                body["series"][g.WORLD]["unit"] = "kb/d"
                for point in body["curves"][g.WORLD]:
                    point["value"] *= 1000
                path.write_text(json.dumps(body))
                with self.assertRaisesRegex(api.ApiError, "checksum"):
                    fixture_api(self.root)
                index = json.loads((base / "index.json").read_text())
                index["vintages"][0]["sha256"] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                (base / "index.json").write_text(json.dumps(index))
                cold = fixture_api(self.root)
                self.assertEqual(cold, fixture_api(self.root))
                cache = self.root / g.EXTRACTION_DIR / "window.json"
                cached = json.loads(cache.read_text())
                cached["releases"][0]["history"][g.WORLD]["2026-04"] = 99999
                cache.write_text(json.dumps(cached))
                self.assertEqual(cold, fixture_api(self.root))
                summary = next(r for r in cold["summary"] if r["months"] == 3)
                self.assertEqual(summary["mb"]["world"], 28 - 155 + 30)
                self.assertIsNone(summary["mb"]["observed"])
                self.assertEqual(
                    len(summary["coverage"]["missing_component_months"]), 3
                )

    def test_reuses_editions_across_cutoffs_and_reloads_only_revised_evidence(self):
        with patch.object(g, "read_steo_release", wraps=g.read_steo_release) as read:
            current = g.build(self.root)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(g.build(self.root), current)
            with self.assertRaisesRegex(g.InputError, "stock-change identities"):
                g.build(self.root, datetime(2026, 3, 12, tzinfo=timezone.utc))
            self.assertEqual(read.call_count, 2)

            # A legacy edition can be repaired in place under the same index.
            page = self.root / "data/derived/steo/2026-04.json"
            body = json.loads(page.read_bytes())
            for code in (g.WORLD, g.RESIDUAL):
                body["curves"][code][2]["value"] -= 1
            page.write_text(json.dumps(body))
            changed = g.build(self.root)
            self.assertEqual(read.call_count, 3)
            self.assertEqual(changed["history"][-1]["mb"]["world"], 77.5)
            self.assertEqual(g.build(self.root), changed)
            self.assertEqual(read.call_count, 3)

    def test_editions_without_the_world_series_are_not_counted_as_exclusions(self):
        page = self.root / "data/derived/steo/2026-03.json"
        body = json.loads(page.read_bytes())
        del body["series"][g.WORLD]
        page.write_text(json.dumps(body))
        self.assertEqual(g.build(self.root)["source"]["excluded_releases"], 0)

        body["series"][g.WORLD] = dict(FLOW, unit="USD")
        page.write_text(json.dumps(body))
        self.assertEqual(g.build(self.root)["source"]["excluded_releases"], 1)

    def test_api_endpoint(self):
        d = api.handle("global_stocks", {}, root=self.root)
        self.assertEqual(d["coverage"]["months"], 3)
        self.assertFalse(d["point_in_time"])
        with self.assertRaises(api.ApiError) as ctx:
            api.handle("global_stocks", {"as_of": "2026-01-01"}, root=self.root)
        self.assertEqual(ctx.exception.status, 503)


if __name__ == "__main__":
    unittest.main()

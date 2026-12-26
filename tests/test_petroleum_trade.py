import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.storage.path_io import atomic_write_bytes
from backend.collectors.petroleum_trade.normalize import (
    comext,
    census,
    census_port,
    number,
)
from backend.collectors.petroleum_trade.prepare import (
    analyze,
    prepare,
    measure_rows,
    comparisons,
)
from backend.collectors.petroleum_trade.sync import commit, sync, tasks, renormalize

MAPPING = json.loads(Path("config/petroleum_trade.json").read_text())


def cube(
    codes=("27090090",),
    partners=("EXT_EU27_2020", "RU", "US", "DE", "QQ"),
    periods=("2024-01",),
    values=None,
):
    axes = {
        "freq": ["M"],
        "reporter": ["EU27_2020"],
        "partner": list(partners),
        "product": list(codes),
        "flow": ["1"],
        "indicators": ["VALUE_IN_EUROS", "QUANTITY_IN_100KG", "SUPPLEMENTARY_QUANTITY"],
        "time": list(periods),
    }
    return dict(
        version="2.0",
        **{"class": "dataset"},
        id=list(axes),
        size=[len(v) for v in axes.values()],
        dimension={
            k: {
                "category": {
                    "index": {v: i for i, v in enumerate(axis)},
                    "label": {v: v for v in axis},
                }
            }
            for k, axis in axes.items()
        },
        value=values
        if values is not None
        else {
            "0": 100,
            "1": 1000,
            "2": 1,
            "3": 20,
            "4": 200,
            "5": 1,
            "6": 30,
            "7": 300,
            "8": 1,
            "9": 50,
            "10": 500,
            "11": 1,
            "12": 1,
            "13": 10,
            "14": 1,
        },
    )


def census_body(flow="imports", **overrides):
    imp = flow == "imports"
    prefix = "GEN_QY" if imp else "QTY_"
    commodity = "I_COMMODITY" if imp else "E_COMMODITY"
    row = {
        "CTY_CODE": "1220",
        "CTY_NAME": "CANADA",
        "DISTRICT": "-",
        "DIST_NAME": "TOTAL",
        "time": "2024-01",
        commodity: "2709001000",
        commodity + "_LDESC": "Crude petroleum",
        "GEN_VAL_MO" if imp else "ALL_VAL_MO": "100",
        "UNIT_QY1": "BBL",
        "UNIT_QY2": "KG",
        f"{prefix}1_MO": "0",
        f"{prefix}2_MO": "10",
        f"{prefix}1_MO_FLAG": "",
        f"{prefix}2_MO_FLAG": "",
    }
    row.update(overrides)
    return [list(row), list(row.values())]


def point(period, partner, value, kind="country"):
    return dict(period=period, partner=partner, value=value, partner_kind=kind)


class NormalizationTests(TestCase):
    def test_live_comext_schema_measures_and_origin_scope(self):
        rows = comext(cube(), MAPPING, "EU27_2020", "2024-01", "2024-12")
        self.assertEqual(rows[0]["partner_kind"], "total")
        self.assertEqual(rows[1]["partner_kind"], "country")
        self.assertEqual(
            rows[3]["partner_kind"], "excluded"
        )  # EU consignment never origin.
        self.assertEqual(
            rows[4]["partner_kind"], "excluded"
        )  # Unallocated/special code.
        measures = list(measure_rows(rows[0]))
        self.assertEqual(
            measures,
            [("VALUE_IN_EUROS", "EUR", 100), ("QUANTITY_IN_100KG", "tonnes", 100)],
        )
        self.assertIn("SUPPLEMENTARY_QUANTITY", rows[0]["measures"])

    def test_comext_greece_uses_gr_and_never_enters_extra_eu_suppliers(self):
        rows = comext(
            cube(partners=("GR",), values={"0": 100}),
            MAPPING,
            "EU27_2020",
            "2024-01",
            "2024-12",
        )
        self.assertEqual(rows[0]["partner_kind"], "excluded")

    def test_historical_uk_consignment_is_not_treated_as_origin(self):
        old = comext(
            cube(partners=("GB",), periods=("2020-01",), values={"0": 100}),
            MAPPING,
            "EU27_2020",
            "2020-01",
            "2020-12",
        )
        new = comext(
            cube(partners=("GB",), values={"0": 100}),
            MAPPING,
            "EU27_2020",
            "2024-01",
            "2024-12",
        )
        self.assertEqual(old[0]["partner_kind"], "excluded")
        self.assertEqual(new[0]["partner_kind"], "country")

    def test_invalid_or_async_cube_is_rejected(self):
        bad = cube()
        bad["class"] = "error"
        with self.assertRaises(ValueError):
            comext(bad, MAPPING, "EU27_2020", "2024-01", "2024-12")
        with self.assertRaises(ValueError):
            comext(cube(), MAPPING, "DE", "2024-01", "2024-12")
        with self.assertRaises(ValueError):
            comext(cube(), MAPPING, "EU27_2020", "2025-01", "2025-12")

    def test_missing_zero_and_native_quantities(self):
        rows = census(census_body(), MAPPING, "imports", "2024-01", "national", "2709")
        self.assertEqual(rows[0]["measures"]["GEN_QY1_MO"], 0)
        self.assertEqual(rows[0]["classification"], "HTS10")
        missing = census(
            census_body(GEN_QY1_MO_FLAG="M"),
            MAPPING,
            "imports",
            "2024-01",
            "national",
            "2709",
        )
        self.assertIsNone(missing[0]["measures"]["GEN_QY1_MO"])
        self.assertEqual(
            len(list(measure_rows(rows[0]))), 3
        )  # Value + distinct quantities, not a sum.
        for bad in ("nan", "inf", "-1"):
            with self.assertRaises(ValueError):
                number(bad)

    def test_export_fields_schedule_b_and_district_scope(self):
        rows = census(
            census_body("exports", DISTRICT="13"),
            MAPPING,
            "exports",
            "2024-01",
            "district",
            "2709",
        )
        self.assertEqual(rows[0]["classification"], "Schedule B10")
        self.assertEqual(rows[0]["measures"]["QTY_1_MO"], 0)
        with self.assertRaises(ValueError):
            census(
                census_body(DISTRICT="13"),
                MAPPING,
                "imports",
                "2024-01",
                "national",
                "2709",
            )
        self.assertEqual(
            census(census_body(), MAPPING, "imports", "2024-01", "district", "2709"), []
        )

    def test_duplicate_wrong_code_and_missing_fields_fail_closed(self):
        body = census_body()
        body.append(body[1])
        with self.assertRaises(ValueError):
            census(body, MAPPING, "imports", "2024-01", "national", "2709")
        with self.assertRaises(ValueError):
            census(
                census_body(I_COMMODITY="270900"),
                MAPPING,
                "imports",
                "2024-01",
                "national",
                "2709",
            )
        body = census_body()
        body[0].pop()
        body[1].pop()
        with self.assertRaises(ValueError):
            census(body, MAPPING, "imports", "2024-01", "national", "2709")

    def test_echoed_predicate_fields_are_dropped_but_conflicts_fail(self):
        body = census_body()
        echoed = [
            body[0] + ["CTY_CODE", "DISTRICT", "I_COMMODITY"],
            body[1] + ["1220", "-", "2709001000"],
        ]
        self.assertEqual(
            census(echoed, MAPPING, "imports", "2024-01", "national", "2709"),
            census(body, MAPPING, "imports", "2024-01", "national", "2709"),
        )
        echoed[1][-3] = "2010"
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            census(echoed, MAPPING, "imports", "2024-01", "national", "2709")

    def test_census_groupings_are_excluded_and_partner_names_resolve(self):
        from backend.collectors.petroleum_trade.normalize import census_country

        body = census_body()
        for code, name in (
            ("0003", "EUROPEAN UNION"),
            ("0022", "OECD"),
            ("5XXX", "ASIA"),
            ("3070", "VENEZUELA"),
            ("5800", "KOREA, SOUTH"),
        ):
            body.append([*body[1][:2], *body[1][2:]])
            body[-1][0] = code
            body[-1][1] = name
        kinds = {
            r["partner"]: r["partner_kind"]
            for r in census(body, MAPPING, "imports", "2024-01", "national", "2709")
        }
        self.assertEqual(
            kinds,
            {
                "1220": "country",
                "0003": "excluded",
                "0022": "excluded",
                "5XXX": "excluded",
                "3070": "country",
                "5800": "country",
            },
        )
        self.assertEqual(
            [
                census_country(n)["iso2"]
                for n in ("VENEZUELA", "KOREA, SOUTH", "NETHERLANDS", "CANADA")
            ],
            ["VE", "KR", "NL", "CA"],
        )
        with self.assertRaises(ValueError):
            census_country("KOSOVO")

    def test_port_is_hs6_value_and_shipping_weight_not_native_quantity(self):
        native = {
            "CTY_CODE": "1220",
            "CTY_NAME": "CANADA",
            "PORT": "1303",
            "PORT_NAME": "Baltimore",
            "I_COMMODITY": "270900",
            "I_COMMODITY_LDESC": "Crude petroleum",
            "time": "2024-01",
            "GEN_VAL_MO": "100",
            "AIR_WGT_MO": "0",
            "VES_WGT_MO": "30",
        }
        rows = census_port(
            [list(native), list(native.values())], MAPPING, "imports", "2024-01", "2709"
        )
        self.assertEqual(rows[0]["classification"], "HS6")
        self.assertEqual(rows[0]["district"], "port:1303")
        measures = list(measure_rows(rows[0]))
        self.assertIn(("VES_WGT_MO", "shipping kg", 30), measures)
        self.assertNotIn("GEN_QY1_MO", rows[0]["measures"])

    def test_explicit_code_crosswalk_disjoint_and_2025_split(self):
        codes = [r["code"] for r in MAPPING["cn8"]]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertTrue(all(len(c) == 8 and c.isdigit() for c in codes))
        diesel = {r["code"] for r in MAPPING["cn8"] if r["product"] == "diesel_gasoil"}
        self.assertTrue({"27101943", "27101942", "27101944"} <= diesel)
        self.assertNotIn("271019", codes)
        self.assertEqual(MAPPING["hs6"]["271019"], "other_petroleum_oils")


class AnalyticsTests(TestCase):
    def test_sparse_comext_measure_is_missing_not_silent_partial_sum(self):
        rows = comext(
            cube(partners=("RU",), values={"0": 100}),
            MAPPING,
            "EU27_2020",
            "2024-01",
            "2024-12",
        )
        self.assertIn(
            ("QUANTITY_IN_100KG", "tonnes", None), list(measure_rows(rows[0]))
        )

    def test_bad_baseline_denominator_disables_share_changes(self):
        rows = analyze(
            [
                point("2021-01", "TOTAL", 10, "total"),
                point("2021-01", "US", 20),
                point("2024-01", "TOTAL", 100, "total"),
                point("2024-01", "US", 50),
            ]
        )
        current = next(
            r for r in rows if r["period"] == "2024-01" and r["partner"] == "US"
        )
        self.assertEqual(current["share_pct"], 50)
        self.assertIsNone(current["share_change_pp"])

    def test_no_matched_other_suppliers_is_not_zero_replacement(self):
        rows = analyze(
            [
                point("2021-01", "RU", 50),
                point("2024-01", "RU", 10),
                point("2024-01", "TOTAL", 100, "total"),
            ]
        )
        current = next(r for r in rows if r["partner_kind"] == "total")
        self.assertEqual(current["russian_decline_vs_2021"], 40)
        self.assertIsNone(current["non_russian_gains_vs_2021"])
        self.assertIsNone(current["replacement_proxy_pct"])

    def test_exports_have_destination_shares_without_import_replacement(self):
        points = [
            point("2021-01", "TOTAL", 100, "total"),
            point("2021-01", "RU", 60),
            point("2021-01", "US", 40),
            point("2024-01", "TOTAL", 100, "total"),
            point("2024-01", "RU", 10),
            point("2024-01", "US", 90),
        ]
        rows = analyze([dict(p, flow="exports") for p in points])
        current = next(
            r for r in rows if r["period"] == "2024-01" and r["partner_kind"] == "total"
        )
        self.assertIsNone(current["replacement_proxy_pct"])
        self.assertIsNone(current["non_russian_gains_vs_2021"])
        self.assertEqual(current["unidentified_value"], 0)

    def test_comparison_uses_monthly_eia_reported_barrels_separately(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/eia_petroleum/company.csv"
            path.parent.mkdir(parents=True)
            atomic_write_bytes(
                path,
                (
                    "period,units,value,PROD_NAME\n2024-02,MBBL,2,CRUDE OIL\n2024-02,MBBL,3,CRUDE OIL,FOREIGN\n".replace(
                        "3,CRUDE OIL,FOREIGN", '3,"CRUDE OIL,FOREIGN"'
                    )
                ).encode(),
            )
            entry = dict(
                source="Census",
                product="crude",
                flow="imports",
                district="-",
                unit="BBL",
                measure="GEN_QY1_MO",
                rows=[point("2024-02", "-", 5700, "total")],
            )
            result = comparisons(root, [entry])
            self.assertEqual(result["rows"][0]["eia_reported_bbl"], 5000)
            self.assertIsNone(result["rows"][0]["jodi_bbl"])
            self.assertFalse(result["rows"][0]["definition_match"])
            atomic_write_bytes(
                path,
                (
                    "period,units,value,PROD_NAME\n2024-02,MBBL,2,CRUDE OIL\n2024-02,MBBL,,CRUDE OIL\n"
                ).encode(),
            )
            self.assertIsNone(comparisons(root, [entry])["rows"][0]["eia_reported_bbl"])

    def test_invalid_context_source_does_not_publish_nan_or_break_customs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/jodi/crude_imports_kbd.csv"
            path.parent.mkdir(parents=True)
            entry = dict(
                source="Census",
                product="crude",
                flow="imports",
                district="-",
                unit="BBL",
                measure="GEN_QY1_MO",
                rows=[point("2024-02", "-", 57000, "total")],
            )
            for body in (
                "US,2024-02,KBD,nan\n",
                "US,2024-02,KBD,2\nUSA,2024-02,KBD,3\n",
            ):
                atomic_write_bytes(
                    path,
                    ("REF_AREA,TIME_PERIOD,UNIT_MEASURE,OBS_VALUE\n" + body).encode(),
                )
                result = comparisons(root, [entry])
                self.assertEqual(
                    result["sources"]["JODI"], "invalid_or_unreadable_source"
                )
                self.assertEqual(result["rows"], [])
                json.dumps(result, allow_nan=False)

    def test_calendar_yoy_rolling_and_no_gap_bridging(self):
        rows = analyze(
            [
                point("2023-03", "US", 10),
                point("2024-01", "US", 20),
                point("2024-02", "US", 30),
                point("2024-03", "US", 40),
                point("2024-05", "US", 50),
            ]
        )
        march = next(r for r in rows if r["period"] == "2024-03")
        self.assertEqual(march["rolling_3m"], 30)
        self.assertEqual(march["yoy"]["pct"], 300)
        may = rows[-1]
        self.assertIsNone(may["rolling_3m"])
        self.assertIsNone(may["mom"]["change"])

    def test_denominator_not_panel_sum_and_hhi_lower_bound(self):
        rows = analyze(
            [
                point("2024-01", "TOTAL", 100, "total"),
                point("2024-01", "RU", 20),
                point("2024-01", "US", 30),
            ]
        )
        total = next(r for r in rows if r["partner_kind"] == "total")
        self.assertEqual(total["identified_coverage_pct"], 50)
        self.assertEqual(total["hhi_lower_bound"], 1300)
        self.assertEqual(next(r for r in rows if r["partner"] == "RU")["share_pct"], 20)

    def test_supplier_substitution_is_matched_month_not_causal(self):
        rows = analyze(
            [
                point("2021-03", "TOTAL", 100, "total"),
                point("2021-03", "RU", 60),
                point("2021-03", "US", 40),
                point("2024-03", "TOTAL", 100, "total"),
                point("2024-03", "RU", 10),
                point("2024-03", "US", 90),
            ]
        )
        total = next(
            r for r in rows if r["period"] == "2024-03" and r["partner_kind"] == "total"
        )
        self.assertEqual(total["russian_decline_vs_2021"], 50)
        self.assertEqual(total["replacement_proxy_pct"], 100)
        us = next(r for r in rows if r["period"] == "2024-03" and r["partner"] == "US")
        self.assertEqual(us["share_change_pp"], 50)

    def test_absent_russian_row_is_not_assumed_zero(self):
        total = next(
            r
            for r in analyze(
                [
                    point("2021-03", "RU", 50),
                    point("2024-03", "TOTAL", 100, "total"),
                    point("2024-03", "US", 100),
                ]
            )
            if r["partner_kind"] == "total"
        )
        self.assertIsNone(total["russian_decline_vs_2021"])
        self.assertIsNone(total["replacement_proxy_pct"])

    def test_jodi_comparison_only_matches_monthly_national_native_barrels(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/jodi/crude_imports_kbd.csv"
            path.parent.mkdir(parents=True)
            atomic_write_bytes(
                path,
                (
                    "REF_AREA,TIME_PERIOD,UNIT_MEASURE,OBS_VALUE\nUS,2024-02,KBD,2\n"
                ).encode(),
            )
            entry = dict(
                source="Census",
                product="crude",
                flow="imports",
                district="-",
                unit="BBL",
                measure="GEN_QY1_MO",
                rows=[point("2024-02", "-", 57000, "total")],
            )
            result = comparisons(root, [entry])
            self.assertEqual(result["rows"][0]["jodi_bbl"], 58000)
            self.assertFalse(result["rows"][0]["definition_match"])
            self.assertEqual(comparisons(root, [{**entry, "unit": "KG"}])["rows"], [])
            self.assertEqual(
                comparisons(root, [{**entry, "district": "13"}])["rows"], []
            )

    def test_incompatible_totals_disable_shares(self):
        rows = analyze(
            [point("2024-01", "TOTAL", 10, "total"), point("2024-01", "US", 20)]
        )
        self.assertTrue(all(r["share_pct"] is None for r in rows))


class StorageSyncTests(TestCase):
    def setup_root(self, root):
        (root / "config").mkdir()
        (root / "config/petroleum_trade.json").write_text(json.dumps(MAPPING))

    def test_raw_corruption_and_sparse_aggregation_fail_safely(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            task = next(tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc)))
            payload = cube(
                codes=("27090010", "27090090"),
                partners=("EXT_EU27_2020",),
                values={"0": 100, "1": 1000, "3": 200},
            )
            rows = comext(payload, MAPPING, "EU27_2020", "2024-01", "2024-12")
            manifest = {"partitions": {}}
            commit(root, manifest, task, json.dumps(payload).encode(), rows)
            index = prepare(root)
            quantity = next(
                s
                for s in index["slices"]
                if s["unit"] == "tonnes" and s["product"] == "crude"
            )
            self.assertIsNone(
                json.loads(
                    (
                        root / "data/derived/petroleum_trade" / quantity["file"]
                    ).read_text()
                )["rows"][0]["value"]
            )
            entry = manifest["partitions"][task["id"]]
            envelope = json.loads((root / entry["file"]).read_text())
            (root / envelope["raw"]).write_text("{}")
            with self.assertRaisesRegex(ValueError, "Raw trade checksum"):
                prepare(root)

    def test_reporter_checkpoints_verify_changed_shards_without_rebuilding_unchanged_data(
        self,
    ):
        import hashlib
        import os
        from backend.collectors.petroleum_trade import prepare as preparation

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            comtrade = root / "data/clean/comtrade"
            comtrade.mkdir(parents=True)
            raw = b"{}"
            digest = hashlib.sha256(raw).hexdigest()
            raw_path = root / f"data/raw/comtrade/{digest}.json"
            raw_path.parent.mkdir(parents=True)
            raw_path.write_bytes(raw)
            (comtrade / "US.json").write_text(
                json.dumps(
                    dict(
                        reporter_iso="US",
                        periods={"202401": dict(rows=[], raw=[digest])},
                    )
                )
            )
            first = prepare(root)
            self.assertTrue(first["slices"])
            with patch.object(
                preparation, "reused_comtrade", wraps=preparation.reused_comtrade
            ) as rebuild:
                cached = prepare(root)
                rebuild.assert_not_called()
                for key in (
                    "slices",
                    "coverage",
                    "code_reference",
                    "actual_source_summary",
                ):
                    self.assertEqual(cached[key], first[key])
                shard = (
                    root / "data/derived/petroleum_trade" / first["slices"][0]["file"]
                )
                original = shard.read_bytes()
                os.utime(
                    shard,
                    ns=(
                        shard.stat().st_atime_ns,
                        shard.stat().st_mtime_ns + 2_000_000_000,
                    ),
                )
                prepare(root)
                rebuild.assert_not_called()
                checkpoint = root / "state/petroleum_trade_preparation/US.json"
                saved = json.loads(checkpoint.read_bytes().partition(b"\n")[2])
                for stamp in saved["files"].values():
                    stamp[1] = 2**64 - 1  # exFAT's provisional number
                content = json.dumps(saved, separators=(",", ":")).encode()
                checkpoint.write_bytes(
                    hashlib.sha256(content).hexdigest().encode() + b"\n" + content
                )
                prepare(root)
                rebuild.assert_not_called()
                shard.write_bytes(b" " + original[1:])
                prepare(root)
                rebuild.assert_called_once()
                self.assertEqual(shard.read_bytes(), original)
                rebuild.reset_mock()
                shard.unlink()
                prepare(root)
                rebuild.assert_called_once()
                self.assertEqual(shard.read_bytes(), original)
            index = root / "data/derived/petroleum_trade/index.json"
            previous = index.read_bytes()
            raw_path.write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "Comtrade raw checksum mismatch"):
                prepare(root)
            self.assertEqual(index.read_bytes(), previous)

    def test_preparation_failure_is_reported_without_erasing_publication(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": ""}),
        ):
            root = Path(tmp)
            self.setup_root(root)
            index = root / "data/derived/petroleum_trade/index.json"
            index.parent.mkdir(parents=True)
            index.write_text('{"previous":true}')
            with (
                patch("backend.collectors.petroleum_trade.sync.tasks", return_value=[]),
                patch(
                    "backend.collectors.petroleum_trade.prepare.prepare",
                    side_effect=ValueError("bad partition"),
                ),
            ):
                with self.assertRaises(ValueError):
                    sync(root, budget=1)
            self.assertEqual(json.loads(index.read_text()), {"previous": True})
            health = json.loads(
                (root / "state/petroleum_trade_health.json").read_text()
            )
            self.assertEqual(health["errors"][0]["partition"], "preparation")

    def test_reporter_aliases_and_non_eu_reporters_are_rejected(self):
        for reporter in ("EL", "US", "EU28"):
            with self.assertRaises(ValueError):
                list(
                    tasks(
                        {**MAPPING, "reporters": [reporter]},
                        datetime(2024, 2, 1, tzinfo=timezone.utc),
                    )
                )

    def test_revision_lineage_and_checksum_and_prepared_shards(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            task = next(tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc)))
            manifest = {"schema_version": 1, "partitions": {}}
            payload = cube(periods=("2024-01",))
            rows = comext(payload, MAPPING, "EU27_2020", "2024-01", "2024-12")
            commit(root, manifest, task, json.dumps(payload).encode(), rows)
            old = copy.deepcopy(manifest["partitions"][task["id"]])
            payload["value"]["0"] = 200
            rows = comext(payload, MAPPING, "EU27_2020", "2024-01", "2024-12")
            commit(root, manifest, task, json.dumps(payload).encode(), rows)
            self.assertTrue((root / old["file"]).exists())
            self.assertEqual(
                len(
                    list((root / "data/clean/petroleum_trade/revisions").glob("*.json"))
                ),
                1,
            )
            index = prepare(root)
            self.assertEqual(len(index["slices"]), 2)
            self.assertEqual(index["comparisons"]["status"], "unavailable")
            entry = index["slices"][0]
            content = (
                root / "data/derived/petroleum_trade" / entry["file"]
            ).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])
            # Superseded slices survive the grace period for readers of the previous index; after it they are
            # reported, and removed only when deletion is enabled.
            from backend.collectors.petroleum_trade.prepare import (
                cleanup_due,
                prune_slices,
                SLICE_GRACE_DAYS,
            )
            import os

            stale = root / "data/derived/petroleum_trade/slices/old-superseded.json"
            stale.write_text("{}")
            live = {s["file"] for s in index["slices"]}
            self.assertEqual(prune_slices(root, live, delete=True), 0)
            past = (
                datetime.now(timezone.utc).timestamp() - (SLICE_GRACE_DAYS + 1) * 86400
            )
            for path in (root / "data/derived/petroleum_trade/slices").glob("*.json"):
                os.utime(path, (past, past))
            self.assertEqual(prune_slices(root, live), 1)
            self.assertTrue(stale.exists())
            report = json.loads(
                (root / "reports/petroleum_trade_slice_cleanup.json").read_text()
            )
            self.assertEqual(
                (report["candidates"], report["candidate_bytes"], report["deleted"]),
                (1, 2, False),
            )
            checked = datetime.fromisoformat(report["checked_at"])
            self.assertFalse(cleanup_due(root, checked + timedelta(days=1)))
            self.assertTrue(cleanup_due(root, checked + timedelta(days=7)))
            self.assertEqual(prune_slices(root, live, delete=True), 1)
            self.assertFalse(stale.exists())
            self.assertTrue(
                all((root / "data/derived/petroleum_trade" / f).exists() for f in live)
            )
            current = manifest["partitions"][task["id"]]
            (root / current["file"]).write_text("{}")
            with self.assertRaises(ValueError):
                prepare(root)

    def test_budget_partial_and_no_credentials_are_explicit(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": ""}),
        ):
            root = Path(tmp)
            self.setup_root(root)
            payload = cube(partners=("RU",), periods=("2024-01",), values={"0": 10})
            response = Mock(
                status_code=200,
                json=lambda: payload,
                content=json.dumps(payload).encode(),
            )
            transport = Mock(return_value=response)
            self.assertFalse(
                sync(
                    root,
                    budget=1,
                    transport=transport,
                    now=datetime(2024, 2, 1, tzinfo=timezone.utc),
                )
            )
            self.assertEqual(transport.call_count, 1)
            health = json.loads(
                (root / "state/petroleum_trade_health.json").read_text()
            )
            self.assertEqual(health["sources"]["Comext"]["status"], "partial")
            self.assertEqual(
                health["sources"]["Census"]["status"], "credentials_missing"
            )
            self.assertTrue((root / "data/derived/petroleum_trade/index.json").exists())

    def test_outage_never_erases_committed_partition(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": ""}),
        ):
            root = Path(tmp)
            self.setup_root(root)
            response = Mock(status_code=429)
            self.assertTrue(
                sync(
                    root,
                    budget=1,
                    transport=Mock(return_value=response),
                    now=datetime(2024, 2, 1, tzinfo=timezone.utc),
                )
            )
            index = json.loads(
                (root / "data/derived/petroleum_trade/index.json").read_text()
            )
            self.assertEqual(index["slices"], [])
            self.assertEqual(index["health"]["sources"]["Comext"]["status"], "error")

    def test_unpublished_census_partition_defers_without_blocking_older_history(self):
        now = datetime(2024, 2, 1, tzinfo=timezone.utc)
        selected = list(tasks(MAPPING, now))
        comext_task = selected[0]
        census_tasks = [t for t in selected if t["source"] == "Census"][:2]
        task_list = [comext_task, *census_tasks]
        payload = cube(partners=("RU",), periods=("2024-01",), values={"0": 10})
        calls = []

        def transport(url, **kwargs):
            calls.append((url, kwargs["params"]))
            return (
                Mock(
                    status_code=200,
                    json=lambda: payload,
                    content=json.dumps(payload).encode(),
                )
                if "eurostat" in url
                else Mock(status_code=204)
            )

        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": "test-secret"}),
            patch(
                "backend.collectors.petroleum_trade.sync.tasks",
                side_effect=lambda *args: iter(task_list),
            ),
        ):
            root = Path(tmp)
            self.setup_root(root)
            self.assertFalse(sync(root, budget=1, transport=transport, now=now))
            self.assertFalse(sync(root, budget=1, transport=transport, now=now))
            census_calls = [params for url, params in calls if "census.gov" in url]
            # The national probe stands for the unreleased month; its district partition costs nothing.
            self.assertEqual([c["DISTRICT"] for c in census_calls], ["-"])
            health = json.loads(
                (root / "state/petroleum_trade_health.json").read_text()
            )
            self.assertEqual(health["sources"]["Census"]["awaiting_data_partitions"], 2)
            self.assertNotIn("test-secret", json.dumps(health))

    def census_run(self, responses, count=2):
        now = datetime(2024, 2, 1, tzinfo=timezone.utc)
        census_tasks = [t for t in tasks(MAPPING, now) if t["source"] == "Census"][
            :count
        ]
        calls = []

        def transport(url, **kwargs):
            calls.append(url)
            return responses[len(calls) - 1]

        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": "test-secret"}),
            patch(
                "backend.collectors.petroleum_trade.sync.tasks",
                side_effect=lambda *args: iter(census_tasks),
            ),
        ):
            root = Path(tmp)
            self.setup_root(root)
            sync(root, budget=count, transport=transport, now=now)
            manifest = (
                json.loads(
                    (root / "data/clean/petroleum_trade/manifest.json").read_text()
                )
                if (root / "data/clean/petroleum_trade/manifest.json").exists()
                else {"partitions": {}}
            )
            return calls, manifest, census_tasks

    def test_rejected_census_partition_does_not_block_older_history(self):
        def ok(body):
            return Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )

        bad = census_body()
        bad = [bad[0] + ["CTY_CODE"], bad[1] + ["9999"]]
        calls, manifest, selected = self.census_run(
            [ok(bad), ok(census_body(DISTRICT="13"))]
        )
        self.assertEqual(len(calls), 2)
        self.assertNotIn(selected[0]["id"], manifest["partitions"])
        self.assertIn(selected[1]["id"], manifest["partitions"])

    def test_census_outage_still_stops_the_run(self):
        calls, manifest, _ = self.census_run([Mock(status_code=500)] * 3, count=3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(manifest["partitions"], {})

    def test_census_ip_block_pauses_the_source_without_failing_partitions(self):
        """2026-11-08..: api.census.gov answered every request (keyed or not, any dataset) with a Cloudflare
        'you have been blocked' 403 page; each run burned 2 requests and marked 2 partitions failed for days."""
        from backend.collectors.petroleum_trade.sync import census_block
        from backend.collectors.petroleum_trade import census_daily
        from backend.common.source_hold import read_hold

        page = "<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head><body>Sorry, you have been blocked</body></html>"
        blocked = Mock(
            status_code=403,
            headers={
                "Content-Type": "text/html; charset=UTF-8",
                "Server": "cloudflare",
            },
            text=page,
        )

        def ok(body):
            return Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )

        now = datetime(2024, 2, 1, tzinfo=timezone.utc)
        census_tasks = [t for t in tasks(MAPPING, now) if t["source"] == "Census"][:2]
        responses = [blocked]
        calls = []

        def transport(url, **kwargs):
            calls.append(url)
            return responses.pop(0)

        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"CENSUS_API_KEY": "test-secret"}),
            patch(
                "backend.collectors.petroleum_trade.sync.tasks",
                side_effect=lambda *args: iter(census_tasks),
            ),
        ):
            root = Path(tmp)
            self.setup_root(root)
            # The rest of the run is not failed by the block; it is reported as partial coverage.
            self.assertFalse(sync(root, budget=2, transport=transport, now=now))
            self.assertEqual(len(calls), 1)  # one probe, not one 403 per partition
            availability = (
                json.loads(
                    (root / "state/petroleum_trade_availability.json").read_text()
                )
                if (root / "state/petroleum_trade_availability.json").exists()
                else {}
            )
            self.assertFalse(
                any("403" in str(e.get("detail")) for e in availability.values())
            )
            health = json.loads(
                (root / "state/petroleum_trade_health.json").read_text()
            )
            self.assertEqual(health["sources"]["Census"]["status"], "blocked")
            self.assertIn("cloudflare", health["errors"][-1]["detail"])
            self.assertEqual(health["status"], "partial")
            block = census_block(root, now)
            self.assertEqual(
                block["blocked_until"], (now + timedelta(hours=6)).isoformat()
            )
            # While paused: no request at all. A run of Census alone has failed.
            self.assertTrue(
                sync(
                    root,
                    budget=2,
                    transport=transport,
                    now=now + timedelta(hours=1),
                    sources=("Census",),
                    national=False,
                )
            )
            self.assertEqual(len(calls), 1)
            # The scheduler is told to hold the daily job until the pause ends.
            census_daily.hold_while_blocked(root, now + timedelta(hours=1))
            self.assertEqual(
                read_hold(root, "census_trade", now + timedelta(hours=1))["kind"],
                "access_restricted",
            )
            # A second blocked probe doubles the pause; blocked_since is kept.
            responses.append(blocked)
            sync(root, budget=2, transport=transport, now=now + timedelta(hours=7))
            block = census_block(root, now + timedelta(hours=7))
            self.assertEqual(
                (block["consecutive_blocks"], block["blocked_since"]),
                (2, now.isoformat()),
            )
            # Recovery: access returns, partitions a pre-fix run had marked 'HTTP 403' are re-queued, data commits.
            availability = {
                census_tasks[1]["id"]: dict(
                    status="error",
                    attempts=1,
                    checked_at=now.isoformat(),
                    retry_after=(now + timedelta(days=5)).isoformat(),
                    detail="HTTP 403; partition retained",
                )
            }
            (root / "state/petroleum_trade_availability.json").write_text(
                json.dumps(availability)
            )
            responses.extend([ok(census_body()), ok(census_body(DISTRICT="13"))])
            later = now + timedelta(hours=20)
            self.assertFalse(sync(root, budget=2, transport=transport, now=later))
            self.assertIsNone(census_block(root, later))
            manifest = json.loads(
                (root / "data/clean/petroleum_trade/manifest.json").read_text()
            )
            self.assertEqual(
                sorted(manifest["partitions"]), sorted(t["id"] for t in census_tasks)
            )
            census_daily.hold_while_blocked(root, later)
            self.assertIsNone(read_hold(root, "census_trade", later))

    def test_census_query_403_without_block_page_is_still_a_partition_error(self):
        from backend.collectors.petroleum_trade.census_fetch import access_block

        self.assertIsNone(
            access_block(
                Mock(
                    status_code=403,
                    headers={"Content-Type": "text/plain"},
                    text="Invalid Key",
                )
            )
        )
        self.assertIsNone(
            access_block(
                Mock(
                    status_code=500,
                    headers={"Content-Type": "text/html"},
                    text="<!DOCTYPE html>",
                )
            )
        )

    def test_reclassification_uses_archived_raw_without_network(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            task = next(tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc)))
            payload = cube(partners=("RU",), periods=("2024-01",), values={"0": 10})
            rows = comext(payload, MAPPING, "EU27_2020", "2024-01", "2024-12")
            manifest = {"partitions": {}}
            commit(
                root,
                manifest,
                task,
                json.dumps(payload).encode(),
                rows,
                fetched_at="2024-02-01T00:00:00+00:00",
            )
            mapping = copy.deepcopy(MAPPING)
            next(r for r in mapping["cn8"] if r["code"] == "27090090")["product"] = (
                "crude_reclassified"
            )
            (root / "config/petroleum_trade.json").write_text(json.dumps(mapping))
            renormalize(root, manifest, mapping)
            entry = manifest["partitions"][task["id"]]
            snapshot = json.loads((root / entry["file"]).read_text())
            self.assertEqual(snapshot["rows"][0]["product"], "crude_reclassified")
            self.assertEqual(snapshot["fetched_at"], "2024-02-01T00:00:00+00:00")
            event = json.loads(
                next(
                    (root / "data/clean/petroleum_trade/revisions").glob("*.json")
                ).read_text()
            )
            self.assertEqual(event["kind"], "normalization_change")

    def test_monthly_task_fields_and_no_current_census_month(self):
        all_tasks = list(tasks(MAPPING, datetime(2026, 10, 11, tzinfo=timezone.utc)))
        selected = [t for t in all_tasks if t["source"] == "Census"]
        self.assertEqual(selected[0]["period"], "2026-09")
        self.assertEqual(selected[0]["params"]["COMM_LVL"], "HS10")
        self.assertEqual(selected[0]["params"]["SUMMARY_LVL"], "DET")
        self.assertNotIn("key", str(all_tasks))
        self.assertEqual(
            {t["scope"] for t in selected}, {"national", "district", "port"}
        )


UNRELEASED = ("2026-09",)
HS10 = {
    "2709": "2709001000",
    "2710": "2710121500",
    "2711": "2711120000",
    "2713": "2713110000",
}


def census_api(url, params, unreleased=UNRELEASED, fail=()):
    """Census API stand-in answering each partition query with one row for its own dimensions."""
    flow = "imports" if "/imports/" in url else "exports"
    commodity = "I_COMMODITY" if flow == "imports" else "E_COMMODITY"
    heading = params[commodity][:4]
    period = params.get("time") or params["YEAR"] + "-" + params["MONTH"]
    value = "GEN_VAL_MO" if flow == "imports" else "ALL_VAL_MO"
    if (flow, heading, params.get("DISTRICT", "port"), period) in fail:
        return Mock(status_code=500)
    if period in unreleased:
        return Mock(status_code=204)
    if "PORT" in params:
        row = {
            "CTY_CODE": "1220",
            "CTY_NAME": "CANADA",
            "PORT": "3004",
            "PORT_NAME": "PORT",
            "time": period,
            commodity: HS10[heading][:6],
            commodity + "_LDESC": "x",
            value: "100",
            "AIR_WGT_MO": "0",
            "VES_WGT_MO": "5",
        }
        body = [list(row), list(row.values())]
    else:
        body = census_body(
            flow,
            time=period,
            DISTRICT=params["DISTRICT"] if params["DISTRICT"] == "-" else "13",
            **{commodity: HS10[heading]},
        )
    return Mock(status_code=200, json=lambda: body, content=json.dumps(body).encode())


class CensusBackfillSchedulingTests(TestCase):
    """2026-10 audit: the unreleased latest month spent every run's budget; history never started."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/petroleum_trade.json").write_text(json.dumps(MAPPING))
        self.env = patch.dict("os.environ", {"CENSUS_API_KEY": "test-secret"})
        self.env.start()
        self.calls = []

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_census(self, now, budget=12, **kwargs):
        def transport(url, **options):
            self.calls.append(options["params"])
            return census_api(url, options["params"], **kwargs)

        with (
            patch(
                "backend.collectors.petroleum_trade.sync.utc_now",
                return_value=now.isoformat(),
            ),
            patch(
                "backend.collectors.petroleum_trade.partitions.utc_now",
                return_value=now.isoformat(),
            ),
        ):
            sync(
                self.root,
                budget=budget,
                transport=transport,
                now=now,
                sources=("Census",),
                national=False,
                publish=False,
            )
        return (
            json.loads(
                (self.root / "data/clean/petroleum_trade/manifest.json").read_text()
            )["partitions"]
            if (self.root / "data/clean/petroleum_trade/manifest.json").exists()
            else {}
        )

    def state(self, name):
        return json.loads((self.root / f"state/{name}.json").read_text())

    def test_unreleased_month_costs_one_probe_per_flow_and_history_fills_the_budget(
        self,
    ):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        stored = self.run_census(now)
        self.assertEqual(len(self.calls), 12)
        self.assertEqual(
            [c["YEAR"] + "-" + c["MONTH"] for c in self.calls].count("2026-09"), 2
        )
        self.assertEqual(len(stored), 10)
        self.assertTrue(all(k.endswith("2026-08") for k in stored))
        self.assertEqual(sum(e["records"] for e in stored.values()), 10)
        availability = self.state("petroleum_trade_availability")
        self.assertEqual(
            availability["census-imports-2026-09"]["status"], "unpublished"
        )
        self.assertEqual(
            availability["census-exports-2026-09"]["status"], "unpublished"
        )
        self.assertFalse(
            any(
                k.startswith("census-imports-2709-district-2026-09")
                for k in availability
            )
        )
        health = self.state("petroleum_trade_health")["sources"]["Census"]
        self.assertEqual(health["awaiting_data_partitions"], 24)
        self.assertEqual(
            health["unreleased_months"],
            ["census-exports-2026-09", "census-imports-2026-09"],
        )
        self.assertEqual(
            health["next_partitions"][0], "census-imports-2713-district-2026-08"
        )

    def test_repeated_runs_keep_backfilling_older_months_while_month_is_cached(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        for hours in range(0, 30, 6):
            self.run_census(now + timedelta(hours=hours))
        stored = self.run_census(now + timedelta(hours=30))
        # Day one probes both flows; day two (after the 1-day backoff) probes them once more.
        self.assertEqual(
            [c["YEAR"] + "-" + c["MONTH"] for c in self.calls].count("2026-09"), 4
        )
        self.assertEqual(len(stored), len(self.calls) - 4)
        self.assertIn("census-imports-2709-national-2026-06", stored)
        self.assertNotIn("2026-09", " ".join(stored))

    def test_newly_released_month_is_collected_ahead_of_history(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        self.run_census(now)
        self.calls.clear()
        # A week later September is out and October is the new unreleased month.
        stored = self.run_census(now + timedelta(days=7), unreleased=("2026-10",))
        self.assertEqual(
            [c["YEAR"] + "-" + c["MONTH"] for c in self.calls].count("2026-10"), 2
        )
        self.assertEqual(
            [c["YEAR"] + "-" + c["MONTH"] for c in self.calls].count("2026-09"), 10
        )
        self.assertIn("census-imports-2709-national-2026-09", stored)
        self.assertNotIn(
            "census-imports-2026-09", self.state("petroleum_trade_availability")
        )

    def test_negative_cache_backoff_is_bounded(self):
        from backend.collectors.petroleum_trade.sync import defer

        availability = {}
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        delays = []
        for _ in range(8):
            defer(availability, "census-imports-2026-09", "unpublished", now)
            delays.append(
                (
                    datetime.fromisoformat(
                        availability["census-imports-2026-09"]["retry_after"]
                    )
                    - now
                ).days
            )
        self.assertEqual(delays, [1, 2, 3, 3, 3, 3, 3, 3])
        for _ in range(8):
            defer(availability, "x", "no_data", now)
        self.assertEqual(
            availability["x"]["retry_after"], (now + timedelta(days=30)).isoformat()
        )

    def test_old_cache_entries_are_pruned(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        (self.root / "state").mkdir()
        (self.root / "state/petroleum_trade_availability.json").write_text(
            json.dumps(
                {
                    "census-imports-2025-01": {
                        "status": "unpublished",
                        "retry_after": "2099-01-01",
                    },
                    "census-imports-2709-national-2012-01": {
                        "status": "no_data",
                        "retry_after": "2099-01-01",
                    },
                }
            )
        )
        self.run_census(now, budget=1)
        self.assertEqual(
            self.state("petroleum_trade_availability"),
            {
                "census-imports-2026-09": self.state("petroleum_trade_availability")[
                    "census-imports-2026-09"
                ]
            },
        )

    def test_failing_partition_backs_off_and_cannot_starve_the_queue(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        broken = {
            ("imports", "2709", "-", "2026-08")
        }  # head of the queue fails on every attempt
        stored = self.run_census(now, fail=broken)
        self.assertEqual(len(self.calls), 12)
        self.assertEqual(len(stored), 9)
        availability = self.state("petroleum_trade_availability")
        self.assertEqual(
            availability["census-imports-2709-national-2026-08"]["status"], "error"
        )
        self.calls.clear()
        stored = self.run_census(now + timedelta(hours=1), fail=broken)
        self.assertEqual(len(stored), 21)
        self.assertNotIn(
            ("2709*", "-", "2026-08"),
            [
                (c.get("I_COMMODITY"), c.get("DISTRICT"), c["YEAR"] + "-" + c["MONTH"])
                for c in self.calls
            ],
        )
        # Once due, a recent failure is retried in place; an old one waits behind untried history.
        from backend.collectors.petroleum_trade.sync import order

        later = now + timedelta(days=2)
        census_tasks = [t for t in tasks(MAPPING, later) if t["source"] == "Census"]
        availability["census-imports-2709-national-2013-01"] = dict(
            availability["census-imports-2709-national-2026-08"]
        )
        ids = [
            t["id"]
            for t in order(census_tasks, {"partitions": stored}, availability, later)
        ]
        self.assertLess(
            ids.index("census-imports-2709-national-2026-08"),
            ids.index("census-imports-2710-national-2026-07"),
        )
        self.assertGreater(
            ids.index("census-imports-2709-national-2013-01"),
            ids.index("census-exports-2713-port-2013-01"),
        )
        self.calls.clear()
        stored = self.run_census(
            later, budget=5, unreleased=("2026-09", "2026-10")
        )  # 4 month probes, then the retry
        self.assertIn("census-imports-2709-national-2026-08", stored)

    def test_empty_answer_never_replaces_stored_history(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc)
        first = self.run_census(now, budget=1, unreleased=())
        key, entry = next(iter(first.items()))
        stored = self.run_census(
            now + timedelta(days=8), budget=12, unreleased=("2026-09",)
        )
        self.assertEqual(stored[key]["sha256"], entry["sha256"])
        self.assertEqual(
            self.state("petroleum_trade_availability")[key]["status"], "no_data"
        )
        self.assertGreater(len(stored), 1)


class ComextExportsTests(TestCase):
    def test_exports_use_destination_and_separate_partition_ids(self):
        payload = cube()
        payload["dimension"]["flow"]["category"] = {
            "index": {"2": 0},
            "label": {"2": "EXPORT"},
        }
        rows = comext(
            payload, MAPPING, "EU27_2020", "2024-01", "2024-12", native_flow="2"
        )
        self.assertTrue(all(r["flow"] == "exports" for r in rows))
        self.assertIn(
            "destination",
            next(r for r in rows if r["partner"] == "RU")["partner_basis"],
        )
        with self.assertRaisesRegex(ValueError, "dimension mismatch"):
            comext(payload, MAPPING, "EU27_2020", "2024-01", "2024-12")
        planned = [
            t
            for t in tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc))
            if t["source"] == "Comext"
        ]
        self.assertEqual(len({t["id"] for t in planned}), len(planned))
        self.assertEqual({t["native_flow"] for t in planned}, {"1", "2"})


class CensusScheduleBTests(TestCase):
    def test_native_export_edition_preserves_condensate_and_effective_month(self):
        body = census_body("exports", time="2026-07", E_COMMODITY="2709002010")
        rows = census(body, MAPPING, "exports", "2026-07", "national", "2709")
        self.assertEqual(rows[0]["product"], "condensate")
        self.assertTrue(rows[0]["classification_sha256"])
        self.assertIn("/2026/", rows[0]["classification_source"])
        before = census(
            census_body("exports", time="2026-06", E_COMMODITY="2709002010"),
            MAPPING,
            "exports",
            "2026-06",
            "national",
            "2709",
        )
        self.assertEqual(before[0]["product"], "crude")
        self.assertIsNone(before[0]["classification_source"])

    def test_gasoil_residual_and_lubricating_oils_remain_distinct(self):
        for code, expected in [
            ("2710191106", "diesel"),
            ("2710191115", "fuel_oil"),
            ("2710191600", "jet_kerosene"),
            ("2710121520", "jet_naphtha"),
            ("2710193020", "lubricants"),
            ("2710194550", "renewable_fuel_blends"),
        ]:
            rows = census(
                census_body("exports", time="2026-07", E_COMMODITY=code),
                MAPPING,
                "exports",
                "2026-07",
                "national",
                "2710",
            )
            self.assertEqual(rows[0]["product"], expected, code)

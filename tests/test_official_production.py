import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from backend.collectors.official_production.parsers import (
    anp,
    sodir,
    cer,
    statcan,
    nsta,
    rate,
    BBL_M3,
)
from backend.collectors.official_production.prepare import analytics, coverage
from backend.collectors.official_production.sync import sync, nsta_download
from backend.collectors.official_production.validate import validate


@pytest.mark.parametrize("operation", ["bytes", "json", "lock"])
def test_production_write_is_guarded_before_creating_directories(
    tmp_path, monkeypatch, operation
):
    from backend.collectors.official_production.io import (
        atomic_write_bytes,
        atomic_write_json,
        locked,
    )
    from backend.common import testguard

    # Exercise the explicit guard independently of the already-installed audit hook.
    root = tmp_path / "production"
    protected = root / "state"
    monkeypatch.setattr(testguard, "production_paths", lambda: (root, (protected,)))

    with pytest.raises(testguard.TestModeViolation):
        if operation == "bytes":
            atomic_write_bytes(protected / "nested/file", b"data")
        elif operation == "json":
            atomic_write_json({}, protected / "nested/file.json")
        else:
            with locked(root):
                pytest.fail("A production lock was acquired")

    assert not root.exists()


ANP = (
    "ANO;MÊS;GRANDE REGIÃO;UNIDADE DA FEDERAÇÃO;PRODUTO;LOCALIZAÇÃO;PRODUÇÃO\n"
    "2024;FEV;SUDESTE;RIO;PETRÓLEO;MAR;29000\n"
    "2024;FEV;NORDESTE;BAHIA;PETRÓLEO;TERRA;2900\n"
    "2024;MAR;SUDESTE;RIO;PETRÓLEO;MAR;0\n"
).encode()


class ProductionTests(unittest.TestCase):
    def test_leap_month_and_no_mass_conversion(self):
        self.assertAlmostEqual(rate(29000, "2024-02"), BBL_M3)
        self.assertAlmostEqual(rate(28000, "2023-02"), BBL_M3)

    def test_anp_partitions_and_trailing_placeholders(self):
        ss = anp(ANP)
        total = next(s for s in ss if s["area"] == "national")
        self.assertEqual(total["product"], "crude_and_condensate")
        self.assertIn("condensate", total["title"])
        self.assertEqual(len(total["points"]), 1)
        self.assertAlmostEqual(total["points"][0]["value"], 1.1 * BBL_M3)
        self.assertEqual(total["points"][0]["contributors"], 2)

    def test_calendar_lags_and_missing_windows(self):
        points = [
            dict(period="2024-01", value=10),
            dict(period="2024-03", value=15),
            dict(period="2025-01", value=12),
        ]
        out = analytics(points)
        self.assertIsNone(out[1]["mom"])
        self.assertIsNone(out[1]["ma3"])
        self.assertEqual(out[2]["yoy"], 2)
        self.assertAlmostEqual(out[2]["yoy_pct"], 20)
        out = analytics([dict(period=f"2024-{m:02}", value=m) for m in range(1, 13)])
        self.assertEqual(out[-1]["ma12"], 6.5)
        self.assertEqual(out[-1]["ma3"], 11)

    def test_confidential_exports_remain_null(self):
        ss = cer(
            b"Period,Year,Month,PADD,Volume (m3/d),Volume (bbl/d)\n06/01/1985,1985,June,PADD I,Confidential,Confidential\n"
        )
        self.assertIsNone(ss[0]["points"][0]["value"])

    def test_signed_net_saleable_adjustment_is_retained(self):
        content = b"prfInformationCarrier,prfYear,prfMonth,prfPrdOilNetMillSm3,prfPrdNGLNetMillSm3,prfPrdCondensateNetMillSm3,prfNpdidInformationCarrier\nA,2024,2,-0.00001,0,0,1\n"
        ss = sodir(content)
        self.assertLess(ss[0]["points"][0]["value"], 0)
        self.assertEqual({s["product"] for s in ss}, {"crude", "condensate", "ngl"})

    def test_statcan_uses_one_native_unit_and_keeps_components_distinct(self):
        text = "REF_DATE,GEO,Supply and disposition,UOM,SCALAR_FACTOR,VALUE,STATUS\n2024-02,Canada,Crude oil production,Barrels,units,29000,\n2024-02,Canada,Crude oil production,Cubic metres,units,4610,\n2024-02,Canada,Condensate,Barrels,units,2900,\n"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("25100063.csv", text)
        ss = statcan(buf.getvalue())
        self.assertEqual(len(ss), 2)
        self.assertEqual(ss[0]["points"][0]["value"], 1)
        self.assertEqual(ss[1]["product"], "condensate")

    def test_desnz_keeps_mass_and_inclusive_ngl_definition(self):
        from backend.collectors.official_production.parsers import desnz

        rows = [
            ["Monthly (thousand tonnes)"],
            [],
            [],
            [],
            [],
            [
                "Month",
                "Total",
                "Crude oil",
                "NGLs",
                None,
                None,
                None,
                None,
                None,
                "Exports of crude and NGLs",
            ],
            ["February 2024", 110, 100, 10, 0, 0, 0, 0, 0, 80],
        ]
        with patch(
            "backend.collectors.official_production.xlsx.worksheet_rows",
            return_value=rows,
        ):
            ss = desnz(b"workbook")
        self.assertTrue(all(s["unit"] == "kt" for s in ss))
        self.assertIn("condensates", ss[1]["title"])
        self.assertEqual(ss[2]["metric"], "exports")

    def test_nsta_duplicate_reporting_unit_refused(self):
        row = dict(
            PERIODYR="2024",
            PERIODMNTH="2",
            UNITNAME="A",
            UNITTYPCOD="P",
            LOCATION="Offshore",
            FIELDAREA="CNS",
            OILPRODM3=29000,
            GCONDVOL=None,
        )
        with self.assertRaises(ValueError):
            nsta(json.dumps([row, row]).encode())
        self.assertTrue(
            all(s["area"] != "national" for s in nsta(json.dumps([row]).encode()))
        )

    def test_sync_idempotency_revisions_failure_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            response = Mock(status_code=200, content=ANP, headers={})
            session.get.return_value = response
            self.assertEqual(sync(root, only=["anp"], session=session), [])
            state = json.loads((root / "state/official_production.json").read_text())
            old = state["files"]["anp"]["clean_sha256"]
            self.assertEqual(validate(root, required_sources=["anp"]), [])
            self.assertIn("nsta", validate(root))
            sync(root, force=True, only=["anp"], session=session)
            self.assertEqual(
                len(
                    json.loads((root / "state/official_production.json").read_text())[
                        "files"
                    ]["anp"]["revisions"]
                ),
                1,
            )
            response.content = ANP.replace(b"29000", b"58000")
            sync(root, force=True, only=["anp"], session=session)
            state = json.loads((root / "state/official_production.json").read_text())
            self.assertEqual(len(state["files"]["anp"]["revisions"]), 2)
            self.assertNotEqual(state["files"]["anp"]["clean_sha256"], old)
            clean = (root / "data/clean/official_production/anp.json").read_bytes()
            response.content = b"Unexpected layout"
            self.assertEqual(
                sync(root, force=True, only=["anp"], session=session), ["anp"]
            )
            self.assertEqual(
                (root / "data/clean/official_production/anp.json").read_bytes(), clean
            )

    def test_incomplete_nsta_page_refused(self):
        session = Mock()
        session.get.side_effect = [
            Mock(status_code=200, json=lambda: {"editingInfo": {"lastEditDate": 1}}),
            Mock(status_code=200, json=lambda: {"objectIds": [1, 2]}),
            Mock(
                status_code=200,
                json=lambda: {"features": [{"attributes": {"OBJECTID": 1}}]},
            ),
        ]
        with self.assertRaisesRegex(ValueError, "Missing NSTA IDs"):
            nsta_download(session)

    def test_duplicate_anp_and_sodir_refused(self):
        with self.assertRaisesRegex(ValueError, "Duplicate ANP"):
            anp(ANP + ANP.splitlines(keepends=True)[1])
        content = b"prfInformationCarrier,prfYear,prfMonth,prfPrdOilNetMillSm3,prfPrdNGLNetMillSm3,prfPrdCondensateNetMillSm3,prfNpdidInformationCarrier\nA,2024,2,1,0,0,1\nA,2024,2,1,0,0,1\n"
        with self.assertRaisesRegex(ValueError, "Duplicate SODIR"):
            sodir(content)

    def test_all_null_coverage_unavailable(self):
        result = coverage([dict(period="2026-08", value=None, contributors=1)])
        self.assertEqual(result["freshness"], "unavailable")
        self.assertIsNone(result["last_value_period"])

    def test_null_jodi_does_not_break_publication(self):
        from backend.collectors.official_production.prepare import jodi_value

        row = dict(
            UNIT_MEASURE="KBD",
            ENERGY_PRODUCT="CRUDEOIL",
            FLOW_BREAKDOWN="INDPROD",
            OBS_VALUE="NaN",
        )
        self.assertIsNone(jodi_value(row))
        with self.assertRaises(ValueError):
            jodi_value({**row, "UNIT_MEASURE": "KBBL"})

    def test_growth_requires_common_month_without_fallback(self):
        from backend.collectors.official_production.prepare import common_growth_period

        rows = [dict(country=c, period="2025-01", growth_kbd=1) for c in ("CA", "BR")]
        self.assertIsNone(common_growth_period(rows))
        rows.append(dict(country="NO", period="2025-01", growth_kbd=2))
        self.assertEqual(common_growth_period(rows), "2025-01")

    def test_corrupt_clean_snapshot_cannot_publish(self):
        from backend.collectors.official_production.prepare import prepare

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            session.get.return_value = Mock(status_code=200, content=ANP, headers={})
            sync(root, only=["anp"], session=session)
            index = root / "data/clean/official_production/prepared/production.json"
            previous = index.read_bytes()
            state = json.loads((root / "state/official_production.json").read_text())
            (root / "data/clean/official_production/anp.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "checksum"):
                prepare(root, state)
            self.assertEqual(index.read_bytes(), previous)

    def test_native_conversion_and_dates_validated(self):
        from backend.collectors.official_production.validate import validate_payload

        ss = anp(ANP)
        data = dict(schema_version=1, source="ANP", series=ss)
        ss[0]["points"][0]["value"] += 100
        with self.assertRaisesRegex(ValueError, "converted value"):
            validate_payload(data)
        ss = anp(ANP)
        ss[0]["points"][0]["period"] = "2024-13"
        with self.assertRaisesRegex(ValueError, "month"):
            validate_payload(dict(schema_version=1, source="ANP", series=ss))

    def test_http_304_recovers_failed_poll_without_stale_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            response = Mock(status_code=200, content=ANP, headers={"ETag": "v1"})
            session.get.return_value = response
            sync(root, only=["anp"], session=session)
            state_path = root / "state/official_production.json"
            state = json.loads(state_path.read_text())
            state["files"]["anp"].update(status="failed", error="old failure")
            state_path.write_text(json.dumps(state))
            response.status_code = 304
            self.assertEqual(sync(root, only=["anp"], session=session), [])
            item = json.loads(state_path.read_text())["files"]["anp"]
            self.assertEqual(item["status"], "ok")
            self.assertNotIn("error", item)

    def test_sparse_workbook_does_not_expand_to_one_million_rows(self):
        from backend.collectors.official_production.xlsx import worksheet_rows

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "xl/workbook.xml",
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Month" sheetId="1" r:id="r1"/></sheets></workbook>',
            )
            z.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships><Relationship Id="r1" Target="worksheets/s1.xml"/></Relationships>',
            )
            z.writestr(
                "xl/worksheets/s1.xml",
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Header</t></is></c></row><row r="1048517"><c r="B1048517" s="1"/></row></sheetData></worksheet>',
            )
        result = worksheet_rows(buf.getvalue(), "Month")
        self.assertEqual(result[0][0], "Header")
        self.assertEqual(len(result), 2)

    def test_missing_raw_archive_forces_unconditional_repair(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            session.get.return_value = Mock(
                status_code=200, content=ANP, headers={"ETag": "v1"}
            )
            sync(root, only=["anp"], session=session)
            raw = next((root / "data/raw/official_production/anp").glob("*.bin"))
            raw.unlink()
            session.get.reset_mock()
            self.assertEqual(sync(root, only=["anp"], session=session), [])
            self.assertTrue(raw.exists())
            self.assertEqual(session.get.call_args.kwargs["headers"], {})
            self.assertEqual(validate(root, required_sources=["anp"]), [])

    def test_prepare_reuses_history_shards_and_keeps_forecasts_separate(self):
        from backend.collectors.official_production.prepare import prepare

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            session.get.return_value = Mock(status_code=200, content=ANP, headers={})
            sync(root, only=["anp"], session=session)
            index_path = (
                root / "data/clean/official_production/prepared/production.json"
            )
            before = json.loads(index_path.read_text())
            folder = root / "data/clean/steo"
            folder.mkdir(parents=True)
            (folder / "manifest.json").write_text(
                json.dumps({"releases": {"2024-01": {"file": "vintage.json"}}})
            )
            (folder / "vintage.json").write_text(
                json.dumps(
                    {
                        "archive_listed_date": "2024-01-09",
                        "series": {
                            "papr_br": {
                                "unit": "mb/d",
                                "context": "Petroleum and other liquids",
                            }
                        },
                        "values": {
                            "papr_br": [
                                {
                                    "period": "2023-12",
                                    "value": 3,
                                    "status": "historical",
                                },
                                {
                                    "period": "2024-01",
                                    "value": 3.5,
                                    "status": "estimate_forecast",
                                },
                                {
                                    "period": "2024-02",
                                    "value": 4,
                                    "status": "estimate_forecast",
                                },
                            ]
                        },
                    }
                )
            )
            state = json.loads((root / "state/official_production.json").read_text())
            state["files"]["anp"]["status"] = "failed"
            prepare(root, state)
            after = json.loads(index_path.read_text())
            self.assertEqual(
                [s["history_file"] for s in before["series"]],
                [s["history_file"] for s in after["series"]],
            )
            self.assertTrue(all(s["poll_status"] == "failed" for s in after["series"]))
            self.assertEqual(len(after["forecasts"]), 1)
            self.assertEqual(after["forecasts"][0]["period"], "2024-02")
            self.assertEqual(after["forecasts"][0]["released"], "2024-01-09")
            self.assertEqual(after["forecasts"][0]["unit"], "mb/d")
            self.assertIsNone(after["growth_period"])

    def test_statcan_us_and_other_destinations_are_exports(self):
        text = "REF_DATE,GEO,Supply and disposition,UOM,SCALAR_FACTOR,VALUE,STATUS\n2024-02,Canada,Export to the United States,Barrels,units,29000,\n2024-02,Canada,Export to other countries,Barrels,units,2900,\n"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("25100063.csv", text)
        ss = statcan(buf.getvalue())
        self.assertEqual(len(ss), 2)
        self.assertTrue(
            all(s["metric"] == "exports" and s["product"] == "total_oil" for s in ss)
        )
        from backend.collectors.official_production.adapter import load
        from backend.markets.energy.overview import COHORT_FIELDS

        payload = dict(
            source="Statistics Canada",
            url="https://www.statcan.gc.ca",
            raw_sha256="0" * 64,
            schema_version=1,
            series=ss,
        )
        # The adapter must keep total exports, US exports and ex-US exports
        # distinguishable; they cannot be ranked as duplicate country totals.
        definitions = [
            definition for definition, _ in load(json.dumps(payload).encode())
        ]
        self.assertEqual(definitions[0].destination_country, "US")
        self.assertEqual(definitions[1].scope, "official_exports_excluding_us:national")
        self.assertNotEqual(
            [definitions[0].definition().get(k) for k in COHORT_FIELDS],
            [definitions[1].definition().get(k) for k in COHORT_FIELDS],
        )
        provincial = (
            text.replace("Canada", "Alberta")
            .replace("Export to the United States", "Crude oil production")
            .replace("Export to other countries", "Heavy crude oil")
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("25100063.csv", provincial)
        payload["series"] = statcan(buf.getvalue())
        definitions = [
            definition for definition, _ in load(json.dumps(payload).encode())
        ]
        self.assertEqual(definitions[0].scope, "official:Alberta")
        self.assertEqual(
            definitions[1].scope, "official_component:Heavy crude oil:Alberta"
        )

    def test_success_without_a_snapshot_is_incomplete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state").mkdir()
            (root / "state/official_production.json").write_text(
                json.dumps({"files": {"anp": {"status": "ok"}}})
            )
            self.assertEqual(validate(root, required_sources=["anp"]), ["anp"])

    def test_desnz_destinations_preserve_mass_and_do_not_duplicate_total(self):
        from backend.collectors.official_production.parsers import desnz_exports

        rows = [
            ["Monthly (thousand tonnes)"],
            [],
            [],
            [],
            ["Year", "Month ", "Destination [note 6]", "Crude and NGLs"],
            [2024, "February", "Belgium", 10],
            [2024, "February", "Other", 2],
            [2024, "February", "Total exports", 12],
        ]
        with patch(
            "backend.collectors.official_production.xlsx.worksheet_rows",
            return_value=rows,
        ):
            ss = desnz_exports(b"workbook")
            self.assertEqual(len(ss), 2)
            self.assertTrue(
                all(
                    s["metric"] == "exports"
                    and s["unit"] == "kt"
                    and s["area"] != "national"
                    for s in ss
                )
            )
            rows[-1][-1] = 15
            with self.assertRaisesRegex(ValueError, "do not reconcile"):
                desnz_exports(b"workbook")

    def test_parser_migration_uses_verified_raw_after_http_304(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            session = Mock()
            session.headers = {}
            session.get.return_value = Mock(
                status_code=200, content=ANP, headers={"ETag": "v1"}
            )
            sync(root, only=["anp"], session=session)
            state_path = root / "state/official_production.json"
            state = json.loads(state_path.read_text())
            state["files"]["anp"]["parser_version"] = 1
            state_path.write_text(json.dumps(state))
            session.get.return_value = Mock(status_code=304, headers={})
            self.assertEqual(sync(root, only=["anp"], session=session), [])
            from backend.collectors.official_production.sync import VERSION

            result = json.loads(state_path.read_text())["files"]["anp"]
            self.assertEqual(result["parser_version"], VERSION)
            self.assertEqual(len(result["revisions"]), 2)
            self.assertEqual(
                session.get.call_args.kwargs["headers"], {"If-None-Match": "v1"}
            )

    def test_jodi_residual_requires_verified_product_and_preserves_missing(self):
        from backend.collectors.official_production.prepare import jodi_comparisons

        ss = anp(ANP)
        ref = [
            dict(country="BR", period="2024-02", value=6),
            dict(country="BR", period="2024-03", value=None),
        ]
        out = jodi_comparisons(ss, ref)
        self.assertAlmostEqual(out[0]["difference_kbd"], 1.1 * BBL_M3 - 6)
        self.assertAlmostEqual(out[0]["difference_pct"], 100 * (1.1 * BBL_M3 - 6) / 6)
        self.assertIsNone(out[1]["difference_kbd"])
        for s in ss:
            s["product"] = "total_oil"
        self.assertEqual(jodi_comparisons(ss, ref), [])

    def test_http_session_honors_configured_certificate_bundle(self):
        import os
        from backend.collectors.official_production.sync import Session

        response = Mock(status=200, headers={})
        response.read.return_value = b'{"ok":true}'
        opener = Mock()
        opener.__enter__ = Mock(return_value=response)
        opener.__exit__ = Mock(return_value=False)
        with (
            patch.dict(
                os.environ, {"REQUESTS_CA_BUNDLE": "/test/trusted-ca.pem"}, clear=True
            ),
            patch(
                "backend.collectors.official_production.sync.ssl.create_default_context"
            ) as context,
            patch(
                "backend.collectors.official_production.sync.urlopen",
                return_value=opener,
            ),
        ):
            self.assertEqual(
                Session().get("https://example.test/data").json(), {"ok": True}
            )
            context.assert_called_once_with(cafile="/test/trusted-ca.pem")


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_bytes, remove_data
from backend.analytics.trade_mirror import build as mirror

EU = "EU27_2020"


def row(
    period,
    partner,
    value,
    *,
    kind="country",
    basis="country of origin",
    codes=("270900",),
):
    return dict(
        period=period,
        partner=partner,
        partner_iso2=partner if kind == "country" else None,
        partner_kind=kind,
        value=value,
        codes=list(codes),
        partner_basis=basis,
        dataset_kind="customs",
        published_at="2026-10-01",
        first_seen_at="2026-10-02T00:00:00+00:00",
        source_url="https://example.test",
        raw_response_sha256=["ab" * 32],
    )


class Fixture:
    """A minimal root holding the three prepared inputs the mirror layer reads."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        config = json.loads((ROOT / "config/trade_mirror.json").read_text())
        config["priority_exporters"] = ["RU", "IQ"]
        (self.root / "config/trade_mirror.json").write_text(json.dumps(config))
        self.slices = []
        self.company = [
            "period,PROD_NAME,CNTRY_NAME,value,units,source_url,publication_status,first_seen_at"
        ]
        self.jodi = [
            "REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE,SOURCE_YEAR_FILE"
        ]

    def slice(self, source, reporter, product, flow, measure, unit, rows):
        self.slices.append(
            (
                dict(
                    source=source,
                    reporter=reporter,
                    product=product,
                    flow=flow,
                    district="national",
                    measure=measure,
                    unit=unit,
                ),
                rows,
            )
        )

    def eia(self, period, name, mbbl):
        self.company.append(
            f"{period},Crude Oil,{name},{mbbl},MBBL,https://eia.test,monthly_revisable,2026-10-01"
        )

    def jodi_row(self, area, period, value):
        self.jodi.append(
            f"{area},{period},CRUDEOIL,TOTEXPSB,KBD,{value},3,{period[:4]}"
        )

    def write(self):
        base = self.root / "data/derived/petroleum_trade"
        (base / "slices").mkdir(parents=True)
        index = []
        for n, (meta, rows) in enumerate(self.slices):
            content = json.dumps(dict(schema_version=1, meta=meta, rows=rows)).encode()
            digest = hashlib.sha256(content).hexdigest()
            file = f"slices/{n:020d}-{digest[:20]}.json"
            (base / file).write_bytes(content)
            index.append(dict(id=f"{n:020d}", file=file, sha256=digest, **meta))
        (base / "index.json").write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    published_at="2026-10-25T00:00:00+00:00",
                    slices=index,
                )
            )
        )
        for path, lines in (
            ("data/clean/eia_petroleum/company.csv", self.company),
            ("data/clean/jodi/crude_exports_kbd.csv", self.jodi),
        ):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(self.root / path, ("\n".join(lines) + "\n").encode())
        return self

    def build(self):
        index = mirror.build(self.root)
        shards = {
            e["exporter"]: json.loads((self.root / mirror.OUT / e["file"]).read_text())
            for e in index["exporters"]
        }
        return index, shards

    def close(self):
        shutil.rmtree(self.root)


def standard():
    f = Fixture()
    # Comext EU27 aggregate: crude and condensate lines, plus an Iraqi partner for the publication calendar.
    f.slice(
        "Comext",
        EU,
        "crude",
        "imports",
        "QUANTITY_IN_100KG",
        "tonnes",
        [
            row("2026-01", "RU", 100.0, codes=["27090090"]),
            row("2026-02", "RU", 120.0, codes=["27090090"]),
            row("2026-03", "IQ", 50.0, codes=["27090090"]),
            row("2026-03", "WORLD", 900.0, kind="total", codes=["27090090"]),
        ],
    )
    f.slice(
        "Comext",
        EU,
        "condensate",
        "imports",
        "QUANTITY_IN_100KG",
        "tonnes",
        [row("2026-01", "RU", 5.0, codes=["27090010"])],
    )
    f.slice(
        "Comext",
        EU,
        "crude",
        "imports",
        "VALUE_IN_EUROS",
        "EUR",
        [row("2026-01", "RU", 9e6, codes=["27090090"])],
    )
    # A member state's Comtrade report overlaps the aggregate and must not be added to it.
    f.slice(
        "UN Comtrade",
        "DE",
        "crude",
        "imports",
        "netWgt",
        "tonnes",
        [row("2026-01", "RU", 40.0)],
    )
    # India credits the consignment country; a published month without Russia is "not listed", not zero.
    f.slice(
        "India TradeStat",
        "IN",
        "crude",
        "imports",
        "quantity",
        "tonnes",
        [
            row("2026-01", "RU", 300.0, basis="country of consignment"),
            row("2026-02", "RU", None, basis="country of consignment"),
            row("2026-03", "IQ", 70.0, basis="country of consignment"),
        ],
    )
    # Turkey: regulatory partner with an explicit zero.
    f.slice(
        "EPDK regulatory",
        "TR",
        "crude",
        "imports",
        "quantity",
        "tonnes",
        [
            row(
                "2026-01",
                "RU",
                80.0,
                basis="regulatory reported partner; origin basis unverified",
            ),
            row(
                "2026-02",
                "RU",
                0.0,
                basis="regulatory reported partner; origin basis unverified",
            ),
        ],
    )
    # US customs and the EIA-814 survey overlap; customs is preferred while numeric.
    f.slice(
        "Census",
        "US",
        "crude",
        "imports",
        "GEN_QY1_MO",
        "bbl",
        [row("2026-01", "IQ", 1000.0)],
    )
    f.eia("2026-01", "IRAQ", 2)
    f.eia("2026-02", "IRAQ", 3)
    f.eia("2026-02", "IRAQ", 1)
    f.eia("2026-02", "NEUTRAL ZONE", 1)
    # Exporter's own reports: Russia's Comtrade exports to Germany and JODI totals.
    f.slice(
        "UN Comtrade",
        "RU",
        "crude",
        "exports",
        "netWgt",
        "tonnes",
        [
            row(
                "2026-01",
                "DE",
                45.0,
                basis="reported primary partner; imports normally origin, exports destination",
            ),
            row("2026-01", "WORLD", 900.0, kind="total"),
        ],
    )
    for period, value in (
        ("2025-10", "500"),
        ("2025-11", "510"),
        ("2025-12", "0"),
        ("2026-01", ""),
    ):
        f.jodi_row("RU", period, value)
    return f.write()


class TradeMirrorTests(unittest.TestCase):
    def setUp(self):
        self.fixture = standard()
        self.index, self.shards = self.fixture.build()

    def tearDown(self):
        self.fixture.close()

    def coverage(self, exporter, period):
        return next(
            c for c in self.shards[exporter]["coverage"] if c["period"] == period
        )

    def subtotal(self, exporter, period, unit):
        return next(
            s
            for s in self.shards[exporter]["subtotals"]
            if s["period"] == period and s["unit"] == unit
        )

    def test_records_preserve_reporter_partner_product_unit_month_direction_and_provenance(
        self,
    ):
        records = self.shards["RU"]["records"]
        india = next(
            r
            for r in records
            if r["source"] == "India TradeStat" and r["period"] == "2026-01"
        )
        self.assertEqual(
            (
                india["perspective"],
                india["reporting_country"],
                india["partner_country"],
                india["exporter_country"],
                india["importer_country"],
                india["trade_direction"],
                india["product"],
                india["unit"],
                india["measure"],
            ),
            (
                "mirror",
                "IN",
                "RU",
                "RU",
                "IN",
                "imports",
                "crude",
                "tonnes",
                "quantity",
            ),
        )
        self.assertEqual(india["partner_basis_class"], "consignment")
        self.assertTrue(india["provenance"]["slice_sha256"])
        self.assertEqual(india["provenance"]["raw_response_sha256"], ["ab" * 32])
        direct = next(
            r
            for r in records
            if r["source"] == "UN Comtrade"
            and r["reporting_country"] == "RU"
            and r["partner_country"] == "DE"
        )
        self.assertEqual(
            (
                direct["perspective"],
                direct["trade_direction"],
                direct["importer_country"],
            ),
            ("direct", "exports", "DE"),
        )

    def test_subtotals_use_only_importer_records_and_say_they_are_not_national_exports(
        self,
    ):
        s = self.subtotal("RU", "2026-01", "tonnes")
        self.assertFalse(s["is_national_total"])
        self.assertTrue(s["lower_bound"])
        self.assertIn("not national exports", s["label"])
        # EU (crude 100 + condensate 5, Comext) + India 300 + Turkey 80; the exporter's own 900 and JODI never enter.
        self.assertEqual(s["value"], 485.0)
        self.assertEqual({p["market"] for p in s["markets"]}, {EU, "IN", "TR"})
        record = {r["id"]: r for r in self.shards["RU"]["records"]}
        for o in self.shards["RU"]["observations"]:
            self.assertTrue(
                all(record[i]["perspective"] == "mirror" for i in o["record_ids"])
            )

    def test_eu_member_report_is_an_overlap_resolved_to_the_aggregate(self):
        overlap = next(
            o
            for o in self.shards["RU"]["overlaps"]
            if o["market"] == EU and o["period"] == "2026-01"
        )
        self.assertEqual(
            overlap["selected"], dict(source="Comext", reporting_country=EU)
        )
        self.assertEqual(
            {c["reporting_country"] for c in overlap["candidates"]}, {EU, "DE"}
        )
        eu = next(
            p
            for p in self.subtotal("RU", "2026-01", "tonnes")["markets"]
            if p["market"] == EU
        )
        self.assertEqual(eu["value"], 105.0)

    def test_member_reports_form_a_flagged_partial_market_only_without_an_aggregate(
        self,
    ):
        self.fixture.close()
        f = Fixture()
        f.slice(
            "UN Comtrade",
            "DE",
            "crude",
            "imports",
            "netWgt",
            "tonnes",
            [row("2026-01", "RU", 40.0)],
        )
        f.slice(
            "UN Comtrade",
            "FR",
            "crude",
            "imports",
            "netWgt",
            "tonnes",
            [row("2026-01", "RU", 10.0)],
        )
        self.fixture = f.write()
        _, shards = f.build()
        eu = next(o for o in shards["RU"]["observations"] if o["market"] == EU)
        self.assertTrue(eu["partial_market"])
        self.assertEqual((eu["value"], eu["members"]), (50.0, ["DE", "FR"]))

    def test_us_customs_preferred_over_survey_and_survey_used_when_customs_absent(self):
        jan = next(
            o
            for o in self.shards["IQ"]["observations"]
            if o["market"] == "US" and o["period"] == "2026-01"
        )
        feb = next(
            o
            for o in self.shards["IQ"]["observations"]
            if o["market"] == "US" and o["period"] == "2026-02"
        )
        self.assertEqual((jan["source"], jan["value"]), ("Census", 1000.0))
        self.assertEqual(
            (feb["source"], feb["value"]), ("EIA-814", 4000.0)
        )  # Two company lines, MBBL -> bbl.
        self.assertEqual(
            len([o for o in self.shards["IQ"]["overlaps"] if o["market"] == "US"]), 1
        )

    def test_units_are_never_mixed_or_converted(self):
        units = {
            s["unit"]
            for s in self.shards["IQ"]["subtotals"]
            if s["period"] == "2026-03"
        }
        self.assertEqual(units, {"tonnes"})
        self.assertEqual(self.subtotal("IQ", "2026-01", "bbl")["value"], 1000.0)
        for s in self.shards["IQ"]["subtotals"]:
            self.assertEqual(len({s["unit"]}), 1)

    def test_coverage_distinguishes_zero_not_listed_suppressed_and_unpublished(self):
        feb = self.coverage("RU", "2026-02")
        self.assertEqual(
            (feb["observed"], feb["suppressed"], feb["reported_zero"]),
            ([EU], ["IN"], ["TR"]),
        )
        mar = self.coverage("RU", "2026-03")
        # EU and India published March without Russia; Turkey has not published March.
        self.assertEqual(
            (mar["not_listed"], mar["not_published"], mar["observed_count"]),
            ([EU, "IN"], ["TR"], 0),
        )
        self.assertEqual(feb["monitored_markets"], 3)
        self.assertIn("1 of 3 monitored importing markets", feb["indicator"])

    def test_missing_routes_stay_missing(self):
        periods = {
            o["period"]
            for o in self.shards["RU"]["observations"]
            if o["market"] == "TR"
        }
        self.assertNotIn("2026-03", periods)
        self.assertFalse(
            [s for s in self.shards["RU"]["subtotals"] if s["period"] == "2026-03"]
        )
        suppressed = next(
            o
            for o in self.shards["RU"]["observations"]
            if o["market"] == "IN" and o["period"] == "2026-02"
        )
        self.assertIsNone(suppressed["value"])

    def test_direct_view_and_comparison_stay_side_by_side(self):
        comparison = self.shards["RU"]["comparisons"]
        self.assertEqual(len(comparison), 1)
        self.assertEqual(
            (comparison[0]["mirror"]["value"], comparison[0]["direct"]["value"]),
            (40.0, 45.0),
        )
        direct = self.shards["RU"]["direct"]
        self.assertEqual(direct["jodi_last_numeric"], "2025-11")
        self.assertEqual(direct["jodi_suspect_zero_months"], ["2025-12"])
        zero = next(
            r
            for r in self.shards["RU"]["records"]
            if r["source"] == "JODI" and r["period"] == "2025-12"
        )
        self.assertEqual(zero["value"], 0.0)  # Flagged, never repaired.

    def test_index_catalog_checksums_and_blind_spots(self):
        for entry in self.index["exporters"]:
            content = (self.fixture.root / mirror.OUT / entry["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])
        ru = next(e for e in self.index["exporters"] if e["exporter"] == "RU")
        self.assertIn(
            "CN",
            {b["market"] for b in ru["blind_spots"]["unobserved_reference_importers"]},
        )
        # All three published months after Russia's last positive record (Turkey's February is an explicit zero).
        self.assertEqual(
            {
                b["market"]
                for b in ru["blind_spots"]["exporter_absent_from_publishing_markets"]
            },
            {EU, "IN", "TR"},
        )
        # Iraq's latest observed month is March (EU, India); the US sources publish only through February.
        iq = next(e for e in self.index["exporters"] if e["exporter"] == "IQ")
        self.assertEqual(
            iq["blind_spots"]["lagging_markets"],
            [dict(market="US", last_published="2026-02")],
        )
        self.assertEqual(self.index["validation"]["status"], "passed")
        self.assertIn(
            dict(
                source="EIA-814",
                name="NEUTRAL ZONE",
                reason=mirror.json.loads(
                    (ROOT / "config/trade_mirror.json").read_text()
                )["eia_unmapped"]["NEUTRAL ZONE"],
            ),
            self.index["unmapped_partners"],
        )

    def test_missing_inputs_are_reported_not_hidden(self):
        self.assertEqual(self.index["validation"]["missing_inputs"], [])
        remove_data(self.fixture.root / "data/clean/jodi/crude_exports_kbd.csv")
        index = mirror.build(self.fixture.root)
        self.assertEqual(index["validation"]["missing_inputs"], ["JODI crude exports"])

    def test_upstream_checksum_mismatch_is_refused(self):
        slice_file = next(
            (self.fixture.root / mirror.UPSTREAM / "slices").glob("*.json")
        )
        slice_file.write_bytes(slice_file.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "checksum"):
            mirror.build(self.fixture.root)

    def test_overlapping_tariff_lines_are_refused(self):
        with self.assertRaisesRegex(ValueError, "double count"):
            mirror.market_observation(
                [
                    dict(
                        id="a",
                        unit="t",
                        codes=["270900"],
                        value=1.0,
                        product="crude",
                        source="S",
                        reporting_country="X",
                        partner_basis_class="origin",
                        dataset_kind="customs",
                    ),
                    dict(
                        id="b",
                        unit="t",
                        codes=["270900"],
                        value=1.0,
                        product="condensate",
                        source="S",
                        reporting_country="X",
                        partner_basis_class="origin",
                        dataset_kind="customs",
                    ),
                ]
            )

    def test_validation_rejects_exporter_reported_mirror_records(self):
        record = dict(
            id="x",
            perspective="mirror",
            trade_direction="exports",
            reporting_country="RU",
            exporter_country="RU",
            value=1.0,
        )
        self.assertTrue(
            mirror.validate(
                "RU", [record], dict(subtotals=[], observations=[], coverage=[])
            )
        )

    def test_rebuild_is_deterministic_and_removes_superseded_shards(self):
        files = {e["file"] for e in self.index["exporters"]}
        index, _ = self.fixture.build()
        self.assertEqual({e["file"] for e in index["exporters"]}, files)
        on_disk = {
            f"exporters/{p.name}"
            for p in (self.fixture.root / mirror.OUT / "exporters").glob("*.json")
        }
        self.assertEqual(on_disk, files)


class BilateralPairTests(unittest.TestCase):
    """The canonical pairs behind /api/global-trade/bilateral: same precedence and EU rule as the mirror layer."""

    def setUp(self):
        self.fixture = standard()
        # Japan publishes Saudi crude twice (national customs and UN Comtrade); Saudi Arabia reports its own exports.
        self.fixture.slices.append(
            (
                dict(
                    source="UN Comtrade",
                    reporter="JP",
                    product="crude",
                    flow="imports",
                    district="national",
                    measure="netWgt",
                    unit="tonnes",
                ),
                [row("2026-01", "SA", 900.0)],
            )
        )
        self.fixture.slices.append(
            (
                dict(
                    source="Japan Customs",
                    reporter="JP",
                    product="crude",
                    flow="imports",
                    district="national",
                    measure="quantity2",
                    unit="tonnes",
                ),
                [row("2026-01", "SA", 1000.0)],
            )
        )
        self.fixture.slices.append(
            (
                dict(
                    source="UN Comtrade",
                    reporter="SA",
                    product="crude",
                    flow="exports",
                    district="national",
                    measure="netWgt",
                    unit="tonnes",
                ),
                [row("2026-01", "JP", 950.0), row("2026-01", "KR", 400.0)],
            )
        )
        # India's Comtrade report lists Iraq in January, a month India TradeStat published with Russia only.
        self.fixture.slices.append(
            (
                dict(
                    source="UN Comtrade",
                    reporter="IN",
                    product="crude",
                    flow="imports",
                    district="national",
                    measure="netWgt",
                    unit="tonnes",
                ),
                [row("2026-01", "IQ", 60.0), row("2026-01", "RU", 280.0)],
            )
        )
        shutil.rmtree(self.fixture.root / "data")
        self.fixture.write()
        self.index, _ = self.fixture.build()
        self.catalog = self.index["bilateral"]
        entry = next(p for p in self.catalog["products"] if p["product"] == "crude")
        content = (self.fixture.root / mirror.OUT / entry["file"]).read_bytes()
        self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])
        self.shard = json.loads(content)
        self.pairs = {
            (r[0], r[1], r[2]): dict(zip(self.shard["columns"], r))
            for r in self.shard["pairs"]
        }

    def tearDown(self):
        self.fixture.close()

    def test_importer_and_exporter_reports_are_matched_side_by_side(self):
        jp = self.pairs[("SA", "JP", "2026-01")]
        self.assertEqual(
            (
                jp["importer_source"],
                jp["importer_t"],
                jp["exporter_source"],
                jp["exporter_t"],
            ),
            ("Japan Customs", 1000.0, "UN Comtrade", 950.0),
        )
        self.assertEqual(jp["preferred_basis"], "importer")
        kr = self.pairs[("SA", "KR", "2026-01")]
        self.assertEqual(
            (kr["importer_t"], kr["exporter_t"], kr["preferred_basis"]),
            (None, 400.0, "exporter"),
        )

    def test_one_source_per_reporter_partner_month_by_shared_precedence(self):
        self.assertIn(
            dict(kept="Japan Customs", dropped="UN Comtrade", count=1),
            self.shard["duplicates_dropped"],
        )

    def test_eu_member_is_subsumed_only_in_the_view_where_the_aggregate_reports(self):
        de = self.pairs[("RU", "DE", "2026-01")]
        self.assertEqual((de["importer_t"], de["exporter_t"]), (40.0, 45.0))
        self.assertEqual(
            de["subsumed_in_exporter_view"], EU
        )  # Russia's destinations include the EU27 aggregate.
        self.assertIsNone(
            de["subsumed_in_importer_view"]
        )  # Germany's own origins have no aggregate row.
        self.assertEqual(self.pairs[("RU", EU, "2026-01")]["importer_t"], 100.0)

    def test_a_reporter_month_comes_from_one_source_never_a_union(self):
        self.assertNotIn(
            ("IQ", "IN", "2026-01"), self.pairs
        )  # TradeStat speaks for India's January; Comtrade's Iraq row is dropped
        ru = self.pairs[("RU", "IN", "2026-01")]
        self.assertEqual(
            (ru["importer_source"], ru["importer_t"]), ("India TradeStat", 300.0)
        )
        self.assertIn(
            dict(kept="India TradeStat", dropped="UN Comtrade", count=2),
            self.shard["duplicates_dropped"],
        )

    def test_mirror_market_is_not_listed_rather_than_filled_from_another_source(self):
        shard = json.loads(
            (
                self.fixture.root
                / mirror.OUT
                / next(
                    e["file"] for e in self.index["exporters"] if e["exporter"] == "IQ"
                )
            ).read_text()
        )
        self.assertFalse(
            [
                o
                for o in shard["observations"]
                if o["market"] == "IN" and o["period"] == "2026-01"
            ]
        )
        self.assertIn(
            "IN",
            next(c for c in shard["coverage"] if c["period"] == "2026-01")[
                "not_listed"
            ],
        )
        gap = next(
            o
            for o in shard["overlaps"]
            if o["market"] == "IN" and o["period"] == "2026-01"
        )
        self.assertIsNone(gap["selected"])

    def test_mass_only_volumes_excluded_and_totals_kept_apart(self):
        self.assertTrue(
            all(row[0] != "IQ" or row[1] != "US" for row in self.shard["pairs"])
        )
        self.assertIn(
            dict(
                source="Census",
                reporter="US",
                product="crude",
                flow="imports",
                measure="GEN_QY1_MO",
                unit="bbl",
                reason="not a mass unit",
            ),
            self.catalog["excluded"],
        )
        totals = [
            dict(zip(self.shard["total_columns"], t)) for t in self.shard["totals"]
        ]
        self.assertIn(
            dict(
                reporter="RU",
                flow="exports",
                period="2026-01",
                source="UN Comtrade",
                t=900.0,
            ),
            totals,
        )
        self.assertNotIn("WORLD", {r[1] for r in self.shard["pairs"]})

    def test_unchanged_inputs_reuse_the_shard_and_stale_shards_are_removed(self):
        files = {p["file"] for p in self.catalog["products"]}
        index, _ = self.fixture.build()
        self.assertEqual({p["file"] for p in index["bilateral"]["products"]}, files)
        on_disk = {
            f"bilateral/{p.name}"
            for p in (self.fixture.root / mirror.OUT / "bilateral").glob("*.json")
        }
        self.assertEqual(on_disk, files)


if __name__ == "__main__":
    unittest.main()

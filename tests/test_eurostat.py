import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from backend.analytics.assessment.policy import policy
from backend.collectors.eurostat import sync as eurostat_sync
from backend.collectors.eurostat.adapter import (
    PARTNER_PRODUCTS,
    cells,
    geo_country,
    load,
    partner_kind,
    snapshot_name,
)
from backend.markets.energy.units import convert


def payload(
    dataset,
    dimensions,
    codes,
    values,
    *,
    flags=None,
    updated="2026-10-05T23:00:00+0200",
    geo="EL",
):
    ids = list(dimensions)
    axes = list(dimensions.values())
    size = [len(axis) for axis in axes]
    dim = {}
    for name, axis in zip(ids, axes):
        dim[name] = {
            "category": {
                "index": {code: i for i, code in enumerate(axis)},
                "label": {code: code for code in axis},
            }
        }
    body = {
        "class": "dataset",
        "version": "2.0",
        "id": ids,
        "size": size,
        "dimension": dim,
        "value": {str(i): value for i, value in enumerate(values) if value is not None},
        "updated": updated,
    }
    if flags:
        body["status"] = {str(i): flag for i, flag in enumerate(flags) if flag}
    return json.dumps({"dataset": dataset, "geo": geo, "payload": body}).encode()


PARTNERS = [
    "TOTAL",
    "EU27_2020",
    "EU28",
    "AME_LAT",
    "ASI_NME",
    "DE",
    "NO",
    "UK",
    "CN_X_HK",
    "NSP",
    "EUR_OTH",
    "NL",
    "US",
]


def partner_payload(
    dataset="nrg_ti_oilm_partner", geo="NL", values=None, siec=("O4100_TOT",)
):
    # TOTAL 100 = DE 10 + NO 40 + UK 20 + CN 5 + NSP 3 + EUR_OTH 2 + own country 20 + US 0;
    # EU27/EU28 repeat DE (+NL); AME_LAT/ASI_NME are regional aggregates.
    values = values or [100, 30, 50, 0, 5, 10, 40, 20, 5, 3, 2, 20, 0]
    return payload(
        dataset,
        {
            "freq": ["M"],
            "siec": list(siec),
            "partner": PARTNERS,
            "unit": ["THS_T"],
            "geo": [geo],
            "time": ["2026-07"],
        },
        {},
        values * len(siec),
        geo=geo,
    )


class EurostatTests(unittest.TestCase):
    def test_crude_monthly_volume_is_explicitly_converted_to_daily_rate(self):
        content = payload(
            "nrg_cb_cosm",
            {
                "freq": ["M", "A"],
                "nrg_bal": ["PRD", "IMP"],
                "indic_nrg": ["VOL_THS_BBL", "WT_THS_T"],
                "geo": ["EL"],
                "time": ["2024-02"],
            },
            {},
            [2900, None, None, None, None, None, None, None],
        )
        series = list(load(content))
        definition, observations = series[0]
        self.assertEqual(definition.country, "GR")
        self.assertEqual(definition.unit, "kb/d")
        self.assertEqual(observations[0].value, 100)
        self.assertEqual(observations[0].original_value, 2900)
        self.assertEqual(observations[0].conversion, {"days": 29})
        self.assertEqual(definition.metadata["native"]["indic_nrg"], "VOL_THS_BBL")

    def test_stock_product_and_scope_codes_remain_distinct(self):
        content = payload(
            "nrg_stk_oilm",
            {
                "freq": ["M"],
                "stk_flow": [
                    "STK_CL",
                    "STKCL_NAT",
                    "STKCL_EUE_NAT",
                    "STKCL_EUE_ABR_EU_OTH_OA",
                ],
                "siec": ["O4100_TOT", "O4652", "O4671", "O4680"],
                "unit": ["THS_T"],
                "geo": ["EL"],
                "time": ["2024-02"],
            },
            {},
            [100, 20, 5, 10, 80, 15, 4, 9, 70, 14, 3, 8, 60, 13, 2, 7],
        )
        loaded = list(load(content))
        pairs = {(definition.product, definition.scope) for definition, _ in loaded}
        self.assertIn(("crude", "eurostat:STKCL_NAT:O4100_TOT"), pairs)
        self.assertIn(("gasoline", "eurostat:STKCL_NAT:O4652"), pairs)
        self.assertIn(("diesel_gasoil", "eurostat:STKCL_EUE_NAT:O4671"), pairs)
        self.assertIn(("crude", "eurostat:STKCL_EUE_ABR_EU_OTH_OA:O4100_TOT"), pairs)
        self.assertEqual({definition.unit for definition, _ in loaded}, {"kt"})

    def test_partner_total_only_and_native_unit_aliases(self):
        content = payload(
            "nrg_ti_oilm",
            {
                "freq": ["M"],
                "siec": ["O4652"],
                "partner": ["TOTAL", "US"],
                "unit": ["THS_T"],
                "geo": ["EL"],
                "time": ["2024-02"],
            },
            {},
            [11, 2],
        )
        loaded = list(load(content))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0][0].metric, "imports")
        self.assertEqual(loaded[0][1][0].value, 11)
        self.assertEqual(geo_country("EL"), "GR")
        self.assertEqual(convert(100, "THS_T", "kt", source="Eurostat").value, 100)

    def test_cells_include_flagged_missing_and_reject_invalid_categories(self):
        content = payload(
            "nrg_stk_oem",
            {
                "freq": ["M"],
                "stk_flow": ["STK_EUE_DIR"],
                "unit": ["NR"],
                "geo": ["EL"],
                "time": ["2024-02"],
            },
            {},
            [None],
            flags=[":"],
        )
        body = json.loads(content)["payload"]
        self.assertEqual(list(cells(body))[0][2], ":")
        body["size"][0] = 2
        with self.assertRaises(ValueError):
            list(cells(body))


class EurostatPartnerTests(unittest.TestCase):
    def test_partner_selection_and_direction(self):
        loaded = {
            d.metadata["partner_code"]: (d, obs) for d, obs in load(partner_payload())
        }
        # Aggregate partners are dropped; an all-zero partner carries no information.
        self.assertEqual(
            set(loaded), {"DE", "NO", "UK", "CN_X_HK", "NSP", "EUR_OTH", "NL"}
        )
        norway, _ = loaded["NO"]
        self.assertEqual(
            (norway.country, norway.origin_country, norway.destination_country),
            ("NL", "NO", "NL"),
        )
        self.assertEqual(norway.scope, "eurostat_bilateral:O4100_TOT")
        self.assertEqual(
            (norway.metric, norway.unit, norway.product), ("imports", "kt", "crude")
        )
        self.assertEqual(norway.metadata["reporter_scope"], "individual_country")
        self.assertEqual(norway.metadata["dataset"], "nrg_ti_oilm")
        self.assertEqual(loaded["UK"][0].origin_country, "GB")
        self.assertEqual(loaded["CN_X_HK"][0].origin_country, "CN")
        for code in ("NSP", "EUR_OTH", "NL"):
            residual = loaded[code][0]
            self.assertEqual(residual.scope, "eurostat_special_partner:O4100_TOT")
            self.assertIsNone(residual.origin_country)
            self.assertEqual(residual.metadata["partner_kind"], "residual")
        exports = {
            d.metadata["partner_code"]: d
            for d, _ in load(partner_payload("nrg_te_oilm_partner"))
        }
        self.assertEqual(
            (
                exports["NO"].metric,
                exports["NO"].origin_country,
                exports["NO"].destination_country,
            ),
            ("exports", "NL", "NO"),
        )
        self.assertEqual(
            [partner_kind(c)[0] for c in ("EU27_2020", "XK", "AN", "TW_CAP")],
            ["aggregate", "residual", "residual", "country"],
        )

    def test_stored_partners_reconstruct_total_without_aggregate_double_count(self):
        observations = [obs[0] for _, obs in load(partner_payload())]
        self.assertEqual(sum(o.value for o in observations), 100)
        self.assertEqual({o.original_unit for o in observations}, {"THS_T"})
        self.assertEqual(
            {o.metadata["native"]["time"] for o in observations}, {"2026-07"}
        )
        self.assertEqual(
            {
                (o.metadata["breakdown"], o.metadata["reporter_total_kt"])
                for o in observations
            },
            {("consistent", 100)},
        )

    def test_breakdown_that_does_not_reproduce_the_total_is_flagged_never_repaired(
        self,
    ):
        # Eurostat NL 2011-12 crude: "not specified" equals TOTAL beside named partners (published, not a parse error).
        values = [100, 30, 50, 0, 5, 10, 40, 20, 5, 100, 2, 20, 0]
        observations = [
            o for _, obs in load(partner_payload(values=values)) for o in obs
        ]
        self.assertEqual(
            {o.metadata["breakdown"] for o in observations}, {"exceeds_total"}
        )
        self.assertEqual(sum(o.value for o in observations), 197)
        short = [
            o
            for _, obs in load(
                partner_payload(values=[100, 30, 50, 0, 5, 10, 10, 20, 5, 3, 2, 20, 0])
            )
            for o in obs
        ]
        self.assertEqual({o.metadata["breakdown"] for o in short}, {"short_of_total"})

    def test_aggregate_reporters_unknown_products_and_units_rejected(self):
        with self.assertRaises(ValueError):
            list(load(partner_payload(geo="EU27_2020")))
        with self.assertRaises(ValueError):
            list(load(partner_payload(siec=("O4694",))))
        content = json.loads(partner_payload())
        content["payload"]["dimension"]["unit"]["category"] = {
            "index": {"KTOE": 0},
            "label": {"KTOE": "KTOE"},
        }
        with self.assertRaises(ValueError):
            list(load(json.dumps(content).encode()))

    def test_partner_series_do_not_duplicate_totals_snapshot(self):
        totals = list(
            load(
                payload(
                    "nrg_ti_oilm",
                    {
                        "freq": ["M"],
                        "siec": ["O4100_TOT"],
                        "partner": PARTNERS,
                        "unit": ["THS_T"],
                        "geo": ["NL"],
                        "time": ["2026-07"],
                    },
                    {},
                    [100, 30, 50, 0, 5, 10, 40, 20, 5, 3, 2, 20, 0],
                    geo="NL",
                )
            )
        )
        self.assertEqual(len(totals), 1)
        partner_ids = {d.id for d, _ in load(partner_payload())}
        self.assertNotIn(totals[0][0].id, partner_ids)
        self.assertEqual(len(partner_ids), 7)
        # Partner series never vote or join reporter cohorts in the assessment.
        for definition, _ in load(partner_payload()):
            meta = dict(definition.definition())
            self.assertIn("excluded", policy(meta))
        self.assertNotIn("excluded", policy(dict(totals[0][0].definition())))

    def test_gzip_snapshot_round_trip(self):
        compressed = gzip.compress(partner_payload(), mtime=0)
        self.assertEqual(len(list(load(compressed))), 7)
        self.assertEqual(gzip.compress(partner_payload(), mtime=0), compressed)
        self.assertEqual(
            snapshot_name(Path("nrg_ti_oilm_partner_NL.json.gz")),
            "nrg_ti_oilm_partner_NL",
        )
        self.assertEqual(snapshot_name(Path("nrg_ti_oilm_NL.json")), "nrg_ti_oilm_NL")


class EurostatPartnerSyncTests(unittest.TestCase):
    def fake_fetch(self, calls):
        def fetch(dataset, **params):
            calls.append((dataset, params))
            body = json.loads(partner_payload(geo=params.get("geo", "NL")))["payload"]
            if "geo" not in params:
                body["dimension"]["geo"]["category"] = {
                    "index": {"EU27_2020": 0, "EA20": 1, "NL": 2, "NO": 3}
                }
                body["size"][body["id"].index("geo")] = 4
            return body

        return fetch

    def test_partner_datasets_are_opt_in_and_skip_aggregate_reporters(self):
        with TemporaryDirectory() as tmp:
            calls = []
            with (
                patch.object(eurostat_sync, "fetch", self.fake_fetch(calls)),
                patch.object(eurostat_sync, "DATASETS", ("nrg_ti_oilm",)),
            ):
                eurostat_sync.sync(tmp)
                self.assertFalse(any(d.endswith("_partner") for d, _ in calls))
                calls.clear()
                failed = eurostat_sync.sync(
                    tmp, dataset_ids=["nrg_ti_oilm_partner"], since="2025-01"
                )
            self.assertFalse(failed)
            geos = sorted(p["geo"] for d, p in calls if "geo" in p)
            self.assertEqual(geos, ["NL", "NO"])
            self.assertTrue(all(p["siec"] == list(PARTNER_PRODUCTS) for _, p in calls))
            self.assertTrue(
                all(
                    p.get("sinceTimePeriod") == "2025-01"
                    for _, p in calls
                    if "geo" in p
                )
            )
            stored = Path(
                tmp, "data/clean/eurostat/nrg_ti_oilm_partner_NL.json.gz"
            ).read_bytes()
            envelope = json.loads(gzip.decompress(stored))
            self.assertEqual(envelope["upstream_dataset"], "nrg_ti_oilm")
            self.assertEqual(envelope["requested"]["since"], "2025-01")
            state = json.loads(Path(tmp, "state/eurostat_sync.json").read_text())
            self.assertEqual(
                state["files"]["nrg_ti_oilm_partner_NL"]["since"], "2025-01"
            )
            # A later, shorter window may not silently truncate the stored history.
            with patch.object(eurostat_sync, "fetch", self.fake_fetch([])):
                failed = eurostat_sync.sync(
                    tmp, dataset_ids=["nrg_ti_oilm_partner"], since="2026-01", full=True
                )
            self.assertTrue(failed)
            self.assertEqual(
                Path(
                    tmp, "data/clean/eurostat/nrg_ti_oilm_partner_NL.json.gz"
                ).read_bytes(),
                stored,
            )

    def test_unmapped_reporter_is_listed_and_does_not_stop_the_dataset(self):
        """2026-11: Kosovo ('XK') appeared in avia_paoc; the unmapped code failed the whole dataset every run."""

        def fetch(dataset, **params):
            body = json.loads(partner_payload(geo=params.get("geo", "NL")))["payload"]
            if "geo" not in params:
                body["dimension"]["geo"]["category"] = {
                    "index": {"NL": 0, "XK": 1, "NO": 2}
                }
                body["size"][body["id"].index("geo")] = 3
            return body

        with TemporaryDirectory() as tmp:
            with (
                patch.object(eurostat_sync, "fetch", fetch),
                patch.object(eurostat_sync, "DATASETS", ("nrg_ti_oilm",)),
                patch.object(
                    eurostat_sync, "refresh", return_value={"status": "ok"}
                ) as refresh,
            ):
                failed = eurostat_sync.sync(tmp)
            self.assertFalse(failed)
            self.assertEqual(
                sorted(call.args[2] for call in refresh.call_args_list), ["NL", "NO"]
            )
            state = json.loads(Path(tmp, "state/eurostat_sync.json").read_text())
            self.assertEqual(state["unmapped_reporters"], {"nrg_ti_oilm": ["XK"]})
            self.assertEqual(state["errors"], [])
        with self.assertRaises(ValueError):
            geo_country("XK")  # still never inferred

    def test_default_run_keeps_backfilled_partner_reporters_current_without_starting_new_ones(
        self,
    ):
        with TemporaryDirectory() as tmp:
            calls = []
            with (
                patch.object(eurostat_sync, "fetch", self.fake_fetch(calls)),
                patch.object(eurostat_sync, "DATASETS", ("nrg_ti_oilm",)),
            ):
                self.assertFalse(
                    eurostat_sync.sync(
                        tmp,
                        dataset_ids=["nrg_ti_oilm_partner"],
                        countries=["NL"],
                        since="2025-01",
                    )
                )
                calls.clear()
                self.assertFalse(eurostat_sync.sync(tmp, full=True))
            partner = [p for d, p in calls if d == "nrg_ti_oilm_partner" and "geo" in p]
            self.assertEqual(
                [(p["geo"], p.get("sinceTimePeriod")) for p in partner],
                [("NL", "2025-01")],
            )
            self.assertFalse(any(d == "nrg_te_oilm_partner" for d, _ in calls))


if __name__ == "__main__":
    unittest.main()

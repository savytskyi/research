import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from backend.collectors.petroleum_trade.national import korea, fetch_india
from backend.collectors.petroleum_trade.prepare import (
    analyze,
    prepare,
    measure_rows,
    observation_metadata,
)

from tests.synthetic_national_trade import national_trade_config

CONFIG = national_trade_config()
MAPPING = json.loads(Path("config/petroleum_trade.json").read_text())


class NationalCustomsTests(TestCase):
    def test_kcs_xml_dimension_checks_and_no_false_origin(self):
        task = dict(period="2026-07", code="270900", partner="RU")
        content = b"<response><header><resultCode>00</resultCode></header><body><totalCount>1</totalCount><items><item><year>2026.07</year><hsCd>270900</hsCd><statCd>RU</statCd><impWgt>1000</impWgt><impDlr>20</impDlr><expWgt>0</expWgt><expDlr>0</expDlr></item></items></body></response>"
        rows = korea(content, task, CONFIG)
        self.assertEqual(
            list(measure_rows(rows[0])),
            [("net_weight", "tonnes", 1), ("trade_value", "USD", 20)],
        )
        self.assertIsNone(observation_metadata(rows[0], {}, {})["origin_country"])
        self.assertEqual(rows[1]["measures"]["net_weight"], 0)
        for bad in [
            content.replace(b"<totalCount>1", b"<totalCount>2"),
            content.replace(b"2026.07", b"2026.08"),
            content.replace(b"<resultCode>00", b"<resultCode>22"),
        ]:
            with self.assertRaises(ValueError):
                korea(bad, task, CONFIG)

    def test_ranks_and_calendar_supplier_mix_do_not_renormalize_panel(self):
        rows = []
        for period, a, b in [
            ("2025-07", 30, 20),
            ("2026-06", 40, 20),
            ("2026-07", 20, 40),
        ]:
            for partner, value, kind in [
                ("WORLD", 100, "total"),
                ("RU", a, "country"),
                ("SA", b, "country"),
            ]:
                rows.append(
                    dict(period=period, partner=partner, value=value, partner_kind=kind)
                )
        current = [
            r
            for r in analyze(rows)
            if r["period"] == "2026-07" and r["partner"] == "SA"
        ][0]
        self.assertEqual(current["rank"], 1)
        self.assertEqual(current["share_pct"], 40)
        self.assertEqual(current["share_mom_pp"], 20)
        self.assertEqual(current["share_yoy_pp"], 20)
        changed = analyze(
            [
                dict(
                    period="2026-06",
                    partner="RU",
                    value=10,
                    partner_kind="country",
                    codes=["27090010"],
                ),
                dict(
                    period="2026-07",
                    partner="RU",
                    value=20,
                    partner_kind="country",
                    codes=["27090010", "27090090"],
                ),
            ]
        )[-1]
        self.assertFalse(changed["mom_comparable"])
        self.assertIsNone(changed["mom"]["pct"])

    def test_existing_comtrade_is_reused_without_new_clean_dataset(self):
        import hashlib

        fixture = json.loads(
            Path(__file__).with_name("synthetic_comtrade.json").read_text()
        )
        raw = json.dumps(fixture).encode()
        digest = hashlib.sha256(raw).hexdigest()
        snapshot = dict(
            reporter_iso="US",
            periods={
                "202401": dict(
                    rows=fixture["data"],
                    availability={},
                    raw=[digest],
                    fetched_at="2024-03-01T00:00:00Z",
                )
            },
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/comtrade/US.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(snapshot))
            before = path.read_bytes()
            raw_path = root / f"data/raw/comtrade/{digest}.json"
            raw_path.parent.mkdir(parents=True)
            raw_path.write_bytes(raw)
            index = prepare(root)
            self.assertTrue(
                any(
                    s["source"] == "UN Comtrade" and s["reporter"] == "US"
                    for s in index["slices"]
                )
            )
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse((root / "data/clean/petroleum_trade").exists())
            published = (root / "data/derived/petroleum_trade/index.json").read_bytes()
            raw_path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Comtrade raw checksum"):
                prepare(root)
            self.assertEqual(
                (root / "data/derived/petroleum_trade/index.json").read_bytes(),
                published,
            )

    def test_india_fetch_uses_session_fields_and_redacts_csrf_evidence(self):
        form = b'<form><input name="_token" value="secret-token"><input name="cwacexHSCODE"><select name="cwacexYear"></select><select name="cwacexMonth"></select><select name="cwacexReportYear"></select><select name="cwacexReportVal"></select></form>'
        session = Mock()
        session.get.return_value = Mock(content=form)
        session.post.return_value = Mock(
            content=b'<meta name="csrf-token" content="secret-token"><input name="_token" value="secret-token"><p>public report</p>'
        )
        task = dict(
            code="27101920",
            period="2026-07",
            measure="quantity",
            flow="exports",
            url="https://tradestat.commerce.gov.in/",
        )
        content = fetch_india(session, task)
        self.assertNotIn(b"secret-token", content)
        data = session.post.call_args.kwargs["data"]
        self.assertEqual(data["cwacexYear"], "2026")
        self.assertEqual(data["cwacexReportYear"], "2")
        self.assertEqual(data["cwacexHSCODE"], "27101920")


class AuditRegressionTests(TestCase):
    def test_rolling_and_baseline_share_require_same_tariff_cohort(self):
        rows = [
            dict(period=p, partner="RU", partner_kind="country", value=v, codes=c)
            for p, v, c in [
                ("2026-01", 10, ["A"]),
                ("2026-02", 20, ["A"]),
                ("2026-03", 30, ["A", "B"]),
            ]
        ]
        current = analyze(rows)[-1]
        self.assertIsNone(current["rolling_3m"])
        self.assertIsNone(current["mom"]["pct"])


class EpdkTests(TestCase):
    def task(self, kind="pdf"):
        return dict(
            id="epdk-" + kind + "-2026-07",
            source="EPDK regulatory",
            period="2026-07",
            kind=kind,
            url="https://www.epdk.gov.tr/Detay/DownloadDocument?id=fixture",
            published_at="2026-09-15",
            revised_at="2026-09-17",
        )


class ClassificationRegressionTests(TestCase):
    def test_korean_hs10_diesel_year_mapping_and_unknown_year_fail_closed(self):
        task = dict(period="2026-07", code="2710193000", partner="RU")
        xml = b"<response><header><resultCode>00</resultCode></header><body><totalCount>1</totalCount><items><item><year>2026.07</year><hsCd>2710193000</hsCd><statCd>RU</statCd><impWgt>1000</impWgt><impDlr>20</impDlr><expWgt>0</expWgt><expDlr>0</expDlr></item></items></body></response>"
        rows = korea(xml, task, CONFIG)
        self.assertEqual(rows[0]["product"], "diesel_gasoil")
        self.assertEqual(rows[0]["classification"], "HSK10")
        self.assertTrue(rows[0]["classification_source"])
        config = copy.deepcopy(CONFIG)
        config["korea"]["classification_profiles"] = []
        with self.assertRaisesRegex(ValueError, "unverified"):
            korea(xml, task, config)

    def test_published_inconsistent_total_suppresses_shares_without_discarding_values(
        self,
    ):
        rows = [
            dict(
                period="2020-05",
                partner="WORLD",
                partner_kind="total",
                value=100,
                source_total_inconsistent=True,
            ),
            dict(period="2020-05", partner="RU", partner_kind="country", value=50),
        ]
        result = analyze(rows)
        self.assertIsNone(result[0]["share_pct"])
        self.assertEqual(result[0]["value"], 50)
        self.assertEqual(result[0]["denominator_status"], "unavailable_or_inconsistent")


class HistoricalEpdkTests(TestCase):
    def test_exporter_is_not_assumed_to_be_goods_origin(self):
        row = dict(
            source="India TradeStat",
            partner="US",
            reporter="IN",
            flow="exports",
            partner_kind="country",
            period="2026-07",
            partner_basis="customs-declared destination",
        )
        metadata = observation_metadata(row, {}, {})
        self.assertIsNone(metadata["goods_origin_country"])
        self.assertEqual(metadata["exporter_country"], "IN")
        self.assertEqual(metadata["destination_country"], "US")
        row.update(source="EPDK regulatory", dataset_kind="regulatory")
        self.assertIsNone(observation_metadata(row, {}, {})["destination_country"])

    def test_india_revision_vintages_suppress_supplier_shares(self):
        result = analyze(
            [
                dict(
                    source="India TradeStat",
                    period="2026-07",
                    partner="WORLD",
                    partner_kind="total",
                    value=100,
                    published_at="2026-09-01",
                ),
                dict(
                    source="India TradeStat",
                    period="2026-07",
                    partner="RU",
                    partner_kind="country",
                    value=40,
                    published_at="2026-10-01",
                ),
            ]
        )
        self.assertTrue(all(r["share_pct"] is None for r in result))


class EpdkFinalFormatTests(TestCase):
    def test_turkey_country_reference_does_not_invalidate_other_sources(self):
        from backend.collectors.petroleum_trade.sync import mapping_digest

        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/petroleum_trade.json").write_text("{}")
            (root / "config/bilateral_trade.json").write_text("{}")
            reference = root / "config/epdk_countries.json"
            reference.write_text("{}")
            india_before = mapping_digest(root, "India TradeStat")
            epdk_before = mapping_digest(root, "EPDK regulatory")
            reference.write_text('{"countries":{"Irak":"IQ"}}')
            self.assertEqual(india_before, mapping_digest(root, "India TradeStat"))
            self.assertNotEqual(epdk_before, mapping_digest(root, "EPDK regulatory"))


class IndiaIncrementalTests(TestCase):
    def test_fresh_completed_archive_is_not_downloaded_again(self):
        from backend.collectors.petroleum_trade.national import sync_india
        from unittest.mock import MagicMock, patch
        from datetime import datetime, timezone

        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "data/clean/petroleum_trade").mkdir(parents=True)
            (root / "config/bilateral_trade.json").write_text(json.dumps(CONFIG))
            task = dict(
                id="india-fresh", period="2026-07", code="27090010", flow="imports"
            )
            (root / "data/clean/petroleum_trade/manifest.json").write_text(
                json.dumps(
                    {
                        "partitions": {
                            task["id"]: {
                                "source": "India TradeStat",
                                "checked_at": "2026-10-13T01:00:00+00:00",
                            }
                        }
                    }
                )
            )
            session = MagicMock()
            session.__enter__.return_value = session
            session.get.return_value.content = b"Data available: Apr 2018 to Jul 2026"
            with (
                patch(
                    "backend.collectors.petroleum_trade.national.india_tasks",
                    return_value=iter([task]),
                ),
                patch(
                    "backend.collectors.petroleum_trade.national.fetch_india"
                ) as fetch,
            ):
                health = sync_india(
                    root,
                    now=datetime(2026, 10, 13, tzinfo=timezone.utc),
                    session_factory=lambda: session,
                )
            fetch.assert_not_called()
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["planned_partitions"], 1)

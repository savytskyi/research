"""Coverage, checkpoint, and archive parser tests using synthetic observations."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from backend.collectors.entsog.adapter import config_validate, load, flow_summary
from backend.collectors.entsog.archives import archive_records
from backend.collectors.entsog.inventory import migrate
from tests.test_entsog import config, row, snapshot, series


class ExpansionTests(unittest.TestCase):
    def test_country_and_partner_aliases_are_checked_without_a_corridor(self):
        cfg = config()
        cfg["country_aggregates"] = True
        cfg["corridors"] = []
        first = cfg["points"][0]
        alias = copy.deepcopy(first)
        alias.update(
            id="other-reporting-side", operator_id=cfg["points"][1]["operator_id"]
        )
        alias["source_point_direction"] = (
            alias["operator_id"] + alias["point_key"] + alias["direction"]
        )
        cfg["points"] = [first, alias]
        with self.assertRaisesRegex(ValueError, "Country/partner"):
            config_validate(cfg)
        # Successive historical identities can describe the same crossing.
        first["valid_to"] = "2024-01-01"
        alias["valid_from"] = "2024-01-02"
        config_validate(cfg)

    def test_scope_signature_changes_for_corrected_geography_but_not_member_order(self):
        cfg = config()
        rows = [row(p) for p in cfg["points"]]
        original = series(snapshot(rows, cfg))[0][1][0].metadata["coverage_signature"]
        cfg["corridors"][0]["components"].reverse()
        self.assertEqual(
            series(snapshot(rows, cfg))[0][1][0].metadata["coverage_signature"],
            original,
        )
        cfg["points"][0]["destination_country"] = "DE"
        self.assertNotEqual(
            series(snapshot(rows, cfg))[0][1][0].metadata["coverage_signature"],
            original,
        )

    def test_repeat_sync_runs_archives_with_discovery_disabled(self):
        from backend.collectors.entsog.sync import sync

        cfg = config()
        cfg["archives_enabled"] = True
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            client = Mock()
            registry = [
                dict(
                    operatorKey=p["operator_id"],
                    pointKey=p["point_key"],
                    directionKey=p["direction"],
                )
                for p in cfg["points"]
            ]
            client.get.return_value = {"registry": registry}, registry
            client.records.return_value = {"rows": []}, []
            with patch("backend.collectors.entsog.sync.ingest_archives") as archives:
                sync(root, client=client, end="2024-01-01")
                sync(root, client=client, end="2024-01-01")
                self.assertEqual(archives.call_count, 2)

    def test_changed_batches_recheck_stale_history_and_archive_config_changes(self):
        from backend.collectors.entsog.sync import sync
        from backend.markets.energy.models import digest

        cfg = config()
        cfg["batch_size"] = 1
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            config_path = root / "config/entsog.json"
            config_path.write_text(json.dumps(cfg))
            client = Mock()
            client.get.return_value = {"registry": []}, []
            client.records.return_value = {"rows": []}, []
            sync(root, client=client, end="2024-04-30")
            path = root / "data/clean/entsog/flows.json"
            saved = json.loads(path.read_text())
            for w in saved["windows"].values():
                w["checked_at"] = "2000-01-01T00:00:00Z"
            saved["integrity_sha256"] = digest(
                {k: v for k, v in saved.items() if k != "integrity_sha256"}
            )
            path.write_text(json.dumps(saved))
            cfg["batch_size"] = 24
            config_path.write_text(json.dumps(cfg))
            client.records.reset_mock()
            sync(root, client=client, end="2024-04-30")
            self.assertEqual(
                [c.args[1] for c in client.records.call_args_list],
                ["2024-04-01", "2024-03-01", "2024-02-01", "2024-01-01"],
            )
            saved = json.loads(path.read_text())
            self.assertTrue(saved["config_history"])
            for sha in saved["config_history"].values():
                self.assertTrue((root / "data/raw/entsog" / f"{sha}.json").exists())

    def test_changing_membership_reconstructs_earlier_complete_scope(self):
        cfg = config()
        cfg["points"][1]["valid_from"] = "2024-01-02"
        data = snapshot(
            [row(cfg["points"][0]), row(cfg["points"][0], day="2024-01-02")],
            cfg,
            end="2024-01-02",
        )
        _, observations = series(data)[0]
        self.assertEqual(observations[0].value, 1)
        self.assertEqual(observations[0].metadata["component_count"], 1)
        self.assertIsNone(observations[1].value)
        self.assertEqual(observations[1].metadata["reported_subtotal"], 1)
        self.assertEqual(observations[1].metadata["coverage_pct"], 50)

    def test_cross_border_double_counting_rejects_aliases(self):
        cfg = config()
        for p in cfg["points"]:
            p["crossing_id"] = "same-physical-crossing"
        with self.assertRaises(ValueError):
            config_validate(cfg)

    def test_migration_preserves_history_and_refuses_reassigned_identity(self):
        old = config()
        new = copy.deepcopy(old)
        new["points"] = new["points"][:1]
        new["corridors"] = []
        self.assertEqual(len(migrate(old, new)["points"]), 2)
        new["points"][0]["source_point_direction"] = "different"
        with self.assertRaises(ValueError):
            migrate(old, new)

    def test_missing_days_counts_and_membership_suppress_comparisons(self):
        points = [
            dict(
                date=f"2024-01-{i:02}",
                value=0 if i != 4 else None,
                metadata={"coverage_signature": "same"},
            )
            for i in range(1, 8)
        ]
        result = flow_summary(points)
        self.assertIsNone(result["average_7d"])
        self.assertEqual(result["window_7d"]["sample_count"], 6)
        points[3]["value"] = 0
        self.assertEqual(flow_summary(points)["average_7d"], 0)
        points.insert(
            0, dict(date="2023-01-07", value=10, metadata={"coverage_signature": "old"})
        )
        self.assertIsNone(flow_summary(points)["yoy_pct"])
        self.assertFalse(flow_summary(points)["yoy_comparable"])

    def test_country_totals_exclude_unreconciled_shares_and_keep_lng_distinct(self):
        cfg = config()
        cfg["country_aggregates"] = True
        cfg["points"][1]["aggregate_eligible"] = False
        data = snapshot([row(p) for p in cfg["points"]], cfg)
        totals = [
            (s, o)
            for s, o in load(json.dumps(data))
            if s.metadata["level"] == "country"
            and s.metadata["indicator"] == "Physical Flow"
        ]
        self.assertTrue(totals)
        self.assertTrue(all("b" not in s.metadata["component_ids"] for s, _ in totals))
        self.assertEqual(next(o[0].value for s, o in totals if s.country == "BE"), 1)

    def test_capacity_unavailability_differs_from_zero_utilization(self):
        cfg = config()
        data = snapshot([row(p, value=0) for p in cfg["points"]], cfg)
        _, obs = series(data, "Capacity utilization")[0]
        self.assertIsNone(obs[0].value)
        data = snapshot(
            [
                row(p, indicator=i, value=0 if i == "Physical Flow" else 1_000_000)
                for p in cfg["points"]
                for i in ["Physical Flow", "Firm Technical"]
            ],
            cfg,
        )
        _, obs = series(data, "Capacity utilization")[0]
        self.assertEqual(obs[0].value, 0)
        self.assertEqual(
            obs[0].metadata["capacity_status"], "matched_positive_technical_capacity"
        )

    def test_sparse_revision_response_preserves_previously_saved_day(self):
        from backend.collectors.entsog.sync import sync

        cfg = config()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            client = Mock()
            client.get.return_value = (
                {"registry": []},
                [
                    dict(
                        operatorKey=p["operator_id"],
                        pointKey=p["point_key"],
                        directionKey=p["direction"],
                    )
                    for p in cfg["points"]
                ],
            )
            first = row(day="2024-01-01")
            second = row(day="2024-01-02")
            client.records.return_value = ({"rows": [first, second]}, [first, second])
            sync(root, client=client, end="2024-01-02")
            client.records.return_value = ({"rows": [second]}, [second])
            sync(root, client=client, end="2024-01-02")
            saved = json.loads((root / "data/clean/entsog/flows.json").read_text())
            self.assertEqual(len(saved["records"]), 2)

    def test_source_values_outside_official_validity_remain_raw_but_not_numeric_series(
        self,
    ):
        cfg = config()
        cfg["points"][0]["valid_from"] = "2024-01-02"
        data = snapshot([row(cfg["points"][0])], cfg)
        point = next(
            o
            for s, o in load(json.dumps(data))
            if s.metadata["entity_id"] == cfg["points"][0]["id"]
            and s.metadata["indicator"] == "Physical Flow"
        )
        self.assertIsNone(point[0].value)
        self.assertIsNone(point[0].original_value)
        self.assertEqual(data["records"][0]["value"], 1_000_000)

    def test_official_plain_text_csv_attachment_and_truncation(self):
        from backend.collectors.entsog.client import Client, EntsogError

        session = Mock()
        response = Mock(status_code=200, content=b"a;b\n1;2\n", url="official-url")
        response.headers = {
            "Content-Type": "text/plain; charset=UTF-8",
            "Content-Disposition": 'attachment; filename="official.csv"',
            "Content-Length": "8",
        }
        session.get.return_value = response
        client = Client(1, session, lambda _: None)
        raw, _ = client.archive_download({"id": "official"}, "official.csv")
        self.assertEqual(raw, b"a;b\n1;2\n")
        response.headers["Content-Length"] = "10"
        with self.assertRaises(EntsogError):
            client.archive_download({"id": "official"}, "official.csv")


def test_synthetic_archive_retains_offset_and_quarantines_ambiguous_evidence():
    cfg = config()
    point = cfg["points"][0]
    point.update(operator_eic="FIXTURE-OP", point_eic="FIXTURE-POINT")
    header = "Operator EIC;Point EIC;Direction;Indicator;Period From;Period To;Value;Unit;RMK note"
    identity = f"FIXTURE-OP;FIXTURE-POINT;{point['direction']};Physical Flow"
    rows = [
        f"{identity};2024-01-01T06:00:00+01:00;2024-01-02T06:00:00+01:00;321;kWh/d;invented",
        f"{identity};2024-01-02T06:00:00;2024-01-03T06:00:00;1,000;kWh/d;ambiguous",
        f"{identity};2024-01-03T06:00:00+01:00;2024-01-03T07:00:00+01:00;5;kWh/d;subday",
    ]
    content = "\n".join([header, *rows]).encode()
    sha = hashlib.sha256(content).hexdigest()
    records, diagnostics = archive_records(
        content, cfg, [], "https://example.test/flow.csv", sha
    )
    assert [(r["day"], r["value"], r["archive_sha256"]) for r in records] == [
        ("2024-01-01", 321, sha)
    ]
    assert records[0]["archive_period_from"] == "2024-01-01T06:00:00+01:00"
    assert diagnostics["ambiguous_timestamp_rows"] == 1
    assert diagnostics["ambiguous_numeric_rows"] == 1
    assert diagnostics["non_daily_rows"] == 1

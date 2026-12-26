"""Regression tests for the fixed research scope and reconciled physical meters."""

import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock
import requests
from backend.collectors.entsog.adapter import config_validate, load, flow_summary
from backend.collectors.entsog.client import Client, BudgetExhausted
from backend.collectors.entsog.quality import daily_quality
from tests.test_entsog import config, row, snapshot


def norway():
    cfg = config()
    first, second = cfg["points"]
    first.update(destination_country="DE", crossing_id="first")
    second.update(
        origin_country="NO", destination_country="NL", utilization_eligible=False
    )
    alias = dict(
        first,
        id="alias",
        operator_id=second["operator_id"],
        point_key="alias",
        crossing_id="first",
        aggregate_eligible=False,
        physical_flow_alias_of="a",
        source_point_direction=second["operator_id"] + "aliasentry",
    )
    retired = dict(
        second,
        id="retired",
        point_key="retired",
        valid_to="2023-12-31",
        source_point_direction=second["operator_id"] + "retiredentry",
    )
    cfg["points"].extend([alias, retired])
    cfg.update(country_aggregates=True, start_date="2020-01-01")
    return cfg


def request_points():
    return [
        dict(
            id=f"point-{i}",
            operator_id="test",
            point_key=f"point-{i}",
            direction="entry",
            source_point_direction=f"testpoint-{i}entry",
        )
        for i in range(8)
    ]


def physical(data, level, entity):
    return next(
        obs
        for s, obs in load(json.dumps(data))
        if s.metadata["level"] == level
        and s.metadata["entity_id"] == entity
        and s.metadata["indicator"] == "Physical Flow"
    )


class ReliabilityTests(unittest.TestCase):
    def test_next_incremental_sync_prioritizes_previously_failed_batches(self):
        from backend.collectors.entsog.sync import sync
        from tests.test_entsog import config
        from backend.markets.energy.models import digest

        cfg = config()
        cfg["batch_size"] = 1
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            failed = f"{digest([cfg['points'][1]['id']])[:12]}:2024-01-01:2024-01-01"
            (root / "state/entsog_sync.json").write_text(
                json.dumps({"errors": [failed + ": timeout"]})
            )
            client = Mock()
            client.get.return_value = {"registry": []}, []
            client.records.return_value = {"rows": []}, []
            sync(root, client=client, end="2024-01-01")
            self.assertEqual(
                client.records.call_args_list[0].args[0][0]["id"],
                cfg["points"][1]["id"],
            )
            health = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertEqual(health["recovered_requests"], [failed])
            self.assertEqual(health["daily_sync"]["queried_points_last_24h"], 2)
            health["retry_requests"] = [failed]
            (root / "state/entsog_sync.json").write_text(json.dumps(health))
            client.records.side_effect = BudgetExhausted()
            sync(root, client=client, end="2024-01-01")
            health = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertEqual(health["retry_requests"], [failed])

    def test_operational_timeouts_split_without_losing_rows_or_raw_provenance(self):
        points = request_points()
        session = Mock()
        calls = []

        def get(url, params, **kwargs):
            requested = params["pointDirection"].split(",")
            calls.append(requested)
            if len(requested) > 6:
                raise requests.Timeout()
            rows = [row(p) for p in points if p["source_point_direction"] in requested]
            return Mock(
                status_code=200,
                json=lambda: dict(
                    meta=dict(count=len(rows), total=len(rows)), operationaldatas=rows
                ),
            )

        session.get.side_effect = get
        client = Client(3, session, lambda _: None)
        payload, rows = client.records(points, "2024-01-01", "2024-01-01")
        self.assertEqual([len(c) for c in calls], [8, 4, 4])
        self.assertEqual(len(rows), 8)
        self.assertEqual(len(payload["split_requests"]), 2)
        self.assertEqual(client.remaining, 0)

    def test_gateway_timeout_uses_same_bounded_split_path(self):
        points = request_points()
        session = Mock()
        empty = dict(meta=dict(count=0, total=0), operationaldatas=[])
        session.get.side_effect = [
            Mock(status_code=502),
            Mock(status_code=200, json=lambda: empty),
            Mock(status_code=200, json=lambda: empty),
        ]
        payload, rows = Client(3, session, lambda _: None).records(
            points, "2024-01-01", "2024-01-01"
        )
        self.assertFalse(rows)
        self.assertEqual(len(payload["split_requests"]), 2)

    def test_alias_disagreement_is_diagnostic_and_does_not_change_canonical_flow(self):
        cfg = norway()
        day = "2024-01-01"
        canonical = next(p for p in cfg["points"] if p["id"] == "a")
        alias = next(p for p in cfg["points"] if p["id"] == "alias")
        data = snapshot(
            [row(canonical, day=day, value=20_000_000), row(alias, day=day, value=0)],
            cfg,
            start=day,
            end=day,
        )
        diagnostic = next(
            r
            for r in daily_quality(data, day)["reconciliation"]
            if r["alias"] == alias["id"]
        )
        self.assertEqual(len(diagnostic["material_disagreements"]), 1)
        self.assertEqual(physical(data, "point", canonical["id"])[0].value, 20)

    def test_missing_capacity_series_does_not_block_a_valid_flow_revision(self):
        from backend.collectors.entsog.sync import sync
        from tests.test_entsog import config

        cfg = config()
        p = cfg["points"][0]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            client = Mock()
            client.get.return_value = {"registry": []}, []
            old = [row(p), row(p, indicator="Firm Technical")]
            client.records.return_value = {"rows": old}, old
            sync(root, client=client, end="2024-01-01")
            revised = row(p, value=2_000_000)
            revised["lastUpdateDateTime"] = "2024-02-02T12:00:00+01:00"
            client.records.return_value = {"rows": [revised]}, [revised]
            sync(root, client=client, end="2024-01-01")
            saved = json.loads((root / "data/clean/entsog/flows.json").read_text())
            records = {r["indicator"]: r for r in saved["records"]}
            self.assertEqual(records["Physical Flow"]["value"], 2_000_000)
            self.assertEqual(records["Firm Technical"]["value"], 1_000_000)
            health = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertFalse(health["errors"])
            self.assertTrue(health["response_warnings"])
            self.assertEqual(health["daily_sync"]["status"], "ok")
            self.assertEqual(
                health["daily_quality"]["counts"]["source_observation_absent"], 1
            )

    def test_alias_cannot_be_enabled_or_replace_missing_canonical_meter(self):
        cfg = norway()
        day = "2024-01-01"
        canonical = "a"
        rows = [
            row(p, day=day)
            for p in cfg["points"]
            if p["id"] != canonical and (not p.get("valid_to") or p["valid_to"] >= day)
        ]
        data = snapshot(rows, cfg, start=day, end=day)
        obs = physical(data, "corridor", "test")[0]
        self.assertIsNone(obs.value)
        self.assertEqual(obs.metadata["reported_subtotal"], 1)
        self.assertIsNone(physical(data, "partner", "NO-DE")[0].value)
        next(p for p in cfg["points"] if p.get("physical_flow_alias_of"))[
            "aggregate_eligible"
        ] = True
        with self.assertRaises(ValueError):
            config_validate(cfg)

    def test_operator_share_capacity_is_not_a_whole_meter_denominator(self):
        cfg = norway()
        day = "2024-01-01"
        p = next(p for p in cfg["points"] if p["id"] == "b")
        data = snapshot(
            [row(p, day=day), row(p, day=day, indicator="Firm Technical")],
            cfg,
            start=day,
            end=day,
        )
        obs = next(
            o
            for s, o in load(json.dumps(data))
            if s.metadata["entity_id"] == p["id"]
            and s.metadata["indicator"] == "Capacity utilization"
        )[0]
        self.assertIsNone(obs.value)
        self.assertEqual(
            obs.metadata["capacity_status"], "operator_share_not_whole_flow_capacity"
        )

    def test_collection_gaps_source_absence_and_retirement_are_distinct(self):
        cfg = norway()
        day = "2024-01-01"
        data = snapshot([], cfg, start=day, end=day)
        data["windows"]["test"]["components"] = ["a"]
        quality = {p["point"]: p for p in daily_quality(data, day)["points"]}
        self.assertEqual(quality["a"]["status"], "source_observation_absent")
        self.assertEqual(quality["b"]["status"], "not_collected")
        self.assertEqual(quality["retired"]["status"], "outside_point_validity")
        self.assertEqual(
            physical(data, "point", "b")[0].metadata["value_status"], "not_collected"
        )

    def test_last_complete_never_uses_a_previous_geographic_scope(self):
        points = [
            dict(date="2020-01-01", value=10, metadata={"coverage_signature": "west"}),
            dict(
                date="2024-01-01",
                value=None,
                metadata={"coverage_signature": "all-receptions"},
            ),
        ]
        summary = flow_summary(points)
        self.assertIsNone(summary["last_complete"])
        self.assertEqual(summary["history"]["periods"][1]["status"], "not_collected")
        self.assertEqual(summary["history"]["periods"][-1]["status"], "partial")
        points.append(
            dict(
                date="2024-01-02",
                value=0,
                metadata={"coverage_signature": "all-receptions"},
            )
        )
        self.assertEqual(
            flow_summary(points)["last_complete"], {"date": "2024-01-02", "value": 0}
        )

    def test_live_and_archive_requests_share_official_rate_limit(self):
        now = [0.0]
        starts = []
        session = Mock()

        def sleep(seconds):
            now[0] += seconds

        def get(*args, **kwargs):
            starts.append(now[0])
            return Mock(
                status_code=200,
                json=lambda: dict(meta=dict(count=0, total=0), operationaldatas=[]),
            )

        session.get.side_effect = get
        client = Client(10, session, sleep, lambda: now[0])
        client.get("operationaldatas", {})
        client.archive_request("archives", {})
        client.get("operationaldatas", {})
        for actual, expected in zip(starts, [10.1, 20.2, 30.3]):
            self.assertAlmostEqual(actual, expected)

    def test_upstream_outage_sets_hold_and_recovery_clears_it(self):
        from backend.collectors.entsog.client import UpstreamUnavailable
        from backend.collectors.entsog.sync import sync
        from backend.common.source_hold import read_hold

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config()
            cfg_path = root / "config/entsog.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(json.dumps(cfg))
            registry = [
                dict(
                    operatorKey=p["operator_id"],
                    pointKey=p["point_key"],
                    directionKey=p["direction"],
                )
                for p in cfg["points"]
            ]

            class FailingClient:
                def get(self, endpoint, params):
                    raise UpstreamUnavailable(
                        "ENTSOG returned HTTP 503 after bounded retries"
                    )

            self.assertEqual(
                sync(root, budget=5, client=FailingClient(), end="2024-01-02"), 1
            )
            hold = read_hold(root, "entsog")
            self.assertIsNotNone(hold)
            self.assertEqual(hold["kind"], "upstream_outage")

            class HealthyClient:
                def get(self, endpoint, params):
                    return {"operatorPointDirections": registry}, registry

                def records(self, points, start, end):
                    return {"operationaldatas": []}, []

            self.assertEqual(
                sync(root, budget=5, client=HealthyClient(), end="2024-01-02"), 0
            )
            self.assertIsNone(read_hold(root, "entsog"))

    def test_interruption_preserves_batches_completed_in_the_current_window(self):
        import signal

        from backend.collectors.entsog.sync import sync

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config()
            cfg["batch_size"] = 1
            cfg_path = root / "config/entsog.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(json.dumps(cfg))
            client = Mock()
            client.get.return_value = {}, []

            def interrupted():
                signal.raise_signal(signal.SIGTERM)
                raise AssertionError("SIGTERM should interrupt the request")

            def records(points, start, end):
                if points[0]["id"] == cfg["points"][1]["id"]:
                    return interrupted()
                return {}, [row(points[0])]

            client.records.side_effect = records
            original_handler = signal.getsignal(signal.SIGTERM)
            self.assertEqual(sync(root, client=client, end="2024-01-01"), 0)
            self.assertEqual(signal.getsignal(signal.SIGTERM), original_handler)
            current = json.loads((root / "data/clean/entsog/flows.json").read_text())
            self.assertEqual(len(current["windows"]), 1)
            self.assertEqual([r["point"] for r in current["records"]], ["a"])
            state = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertIn("ENTSOG sync interrupted by SIGTERM", state["errors"])

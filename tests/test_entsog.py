import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock

from backend.markets.energy.models import digest
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from backend.collectors.entsog.adapter import normalize, load, flow_summary
from backend.collectors.entsog.client import (
    Client,
    EntsogError,
    BudgetExhausted,
    ArchivedData,
    retry_delay,
)
from backend.collectors.entsog.sync import sync, windows
from backend.collectors.entsog.validate import validate


def config():
    points = []
    for side, origin, destination in [("a", "NO", "BE"), ("b", "DZ", "IT")]:
        operator_id, point_key = f"op-{side}", f"point-{side}"
        points.append(
            dict(
                id=side,
                name=f"Demo point {side}",
                operator_id=operator_id,
                point_key=point_key,
                direction="entry",
                source_point_direction=operator_id + point_key + "entry",
                pipeline_id=side,
                pipeline=f"Demo pipeline {side}",
                origin_country=origin,
                destination_country=destination,
            )
        )
    return dict(
        version=2,
        country_aggregates=False,
        start_date="2024-01-01",
        indicators=["Physical Flow", "Nomination", "Firm Technical"],
        operators=[dict(id=p["operator_id"], name=p["operator_id"]) for p in points],
        pipelines=[dict(id=p["pipeline_id"], name=p["pipeline"]) for p in points],
        points=points,
        corridors=[
            dict(
                id="test",
                name="Test corridor",
                components=["a", "b"],
                kind="import",
                coverage_note="Test only",
            )
        ],
    )


def row(
    point=None, day="2024-01-01", indicator="Physical Flow", value=1_000_000, **extra
):
    p = point or config()["points"][0]
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    return dict(
        id=f"{p['id']}/{indicator}/{day}",
        operatorKey=p["operator_id"],
        pointKey=p["point_key"],
        directionKey=p["direction"],
        periodType="day",
        periodFrom=f"{day}T06:00:00+01:00",
        periodTo=f"{end}T06:00:00+01:00",
        indicator=indicator,
        unit="kWh/d",
        value=value,
        lastUpdateDateTime="2024-02-01T12:00:00+01:00",
        **extra,
    )


def snapshot(rows, cfg=None, start="2024-01-01", end="2024-01-01"):
    cfg = cfg or config()
    return dict(
        config=cfg,
        records=normalize(rows, cfg["points"], start, end),
        windows={"test": dict(start=start, end=end)},
    )


def series(data, indicator="Physical Flow", level="corridor"):
    return [
        (s, o)
        for s, o in load(json.dumps(data))
        if s.metadata["indicator"] == indicator and s.metadata["level"] == level
    ]


class EntsogTests(unittest.TestCase):
    def test_zero_missing_and_nonfinite_are_distinct(self):
        cfg = config()
        a, b = cfg["points"]
        data = snapshot([row(a, value=0), row(b, value=0)])
        self.assertEqual(series(data)[0][1][0].value, 0)
        data = snapshot([row(a, value=0)])
        self.assertIsNone(series(data)[0][1][0].value)
        data = snapshot([row(a, value=42, isNA="1"), row(b, value=0)])
        self.assertIsNone(series(data)[0][1][0].value)
        for v in (float("nan"), float("inf"), -1, True):
            with self.assertRaises(ValueError):
                snapshot([row(value=v)])

    def test_revisions_and_conflicts(self):
        old = row(value=1)
        new = row(value=2)
        new["lastUpdateDateTime"] = "2024-02-02T12:00:00+01:00"
        records = snapshot([new, old])["records"]
        self.assertEqual(records[0]["value"], 2)
        new["lastUpdateDateTime"] = old["lastUpdateDateTime"]
        conflict = snapshot([old, new])["records"][0]
        self.assertIsNone(conflict["value"])
        self.assertEqual(conflict["value_status"], "conflicting_source_records")
        self.assertEqual(len(conflict["conflicting_records"]), 2)
        new["lastUpdateDateTime"] = "2024-02-02T12:00:00+01:00"
        new["periodFrom"] = "2024-01-01T08:00:00+01:00"
        new["periodTo"] = "2024-01-02T08:00:00+01:00"
        self.assertEqual(snapshot([old, new])["records"][0]["value"], 2)
        wrong = row()
        wrong["pointKey"] = "UNCONFIGURED"
        with self.assertRaises(ValueError):
            snapshot([wrong])

    def test_capacity_requires_same_interval_and_all_components(self):
        cfg = config()
        rows = [row(p, value=1_000_000) for p in cfg["points"]]
        rows += [
            row(p, indicator="Firm Technical", value=2_000_000) for p in cfg["points"]
        ]
        self.assertEqual(
            series(snapshot(rows), "Capacity utilization")[0][1][0].value, 50
        )
        rows[-1]["periodFrom"] = "2024-01-01T08:00:00+01:00"
        rows[-1]["periodTo"] = "2024-01-02T08:00:00+01:00"
        self.assertIsNone(series(snapshot(rows), "Capacity utilization")[0][1][0].value)
        rows[-1] = row(cfg["points"][1], indicator="Firm Technical", value=0)
        self.assertIsNone(series(snapshot(rows), "Capacity utilization")[0][1][0].value)

    def test_dst_and_rate_units(self):
        r = row(day="2024-03-31")
        r["periodFrom"] = "2024-03-31T05:00:00+01:00"
        r["periodTo"] = "2024-04-01T05:00:00+02:00"
        r["unit"] = "kWh/h"
        data = snapshot([r], start="2024-03-31", end="2024-03-31")
        self.assertEqual(series(data, level="point")[0][1][0].value, 24)
        r["unit"] = "m3"
        with self.assertRaises(ValueError):
            snapshot([r], start="2024-03-31", end="2024-03-31")

    def test_statistics_require_calendar_coverage(self):
        points = [
            dict(
                date=(date(2024, 1, 1) + timedelta(days=i)).isoformat(), value=float(i)
            )
            for i in range(30)
        ]
        result = flow_summary(points)
        self.assertEqual(result["average_7d"], 26)
        self.assertEqual(result["average_30d"], 14.5)
        points.pop(3)
        self.assertIsNone(flow_summary(points)["average_30d"])
        points[-1]["value"] = None
        self.assertIsNone(flow_summary(points)["current"])
        self.assertIsNone(flow_summary(points)["average_7d"])
        self.assertIsNone(flow_summary([dict(date="2024-02-29", value=2)])["yoy_pct"])
        self.assertEqual(
            flow_summary(
                [dict(date="2023-01-01", value=2), dict(date="2024-01-01", value=3)]
            )["yoy_pct"],
            50,
        )
        self.assertIsNone(
            flow_summary(
                [dict(date="2023-01-01", value=0), dict(date="2024-01-01", value=3)]
            )["yoy_pct"]
        )

    def test_partial_day_capacity_is_skipped_but_partial_flow_fails(self):
        partial = dict(
            periodFrom="2024-01-01T07:00:00+01:00", periodTo="2024-01-02T03:00:00+01:00"
        )
        full = row(day="2024-01-01")
        capacity = row(day="2024-01-01", indicator="Firm Technical")
        capacity.update(partial)
        records = normalize(
            [full, capacity], config()["points"], "2024-01-01", "2024-01-01"
        )
        self.assertEqual(
            [(r["indicator"], r["value"]) for r in records],
            [("Physical Flow", 1_000_000)],
        )
        flow = row(day="2024-01-01")
        flow.update(partial)
        with self.assertRaises(ValueError):
            normalize([flow], config()["points"], "2024-01-01", "2024-01-01")

    def test_monthly_windows_no_holes_or_overlaps(self):
        ranges = list(windows("2020-01-01", "2020-03-05"))
        self.assertEqual(
            ranges,
            [
                ("2020-03-01", "2020-03-05"),
                ("2020-02-01", "2020-02-29"),
                ("2020-01-01", "2020-01-31"),
            ],
        )

    def test_http_retry_budget_and_truncation(self):
        self.assertEqual(retry_delay("Fri, 31 Dec 9999 23:59:59 GMT", 0), 60)
        self.assertEqual(retry_delay("invalid", 1), 4)
        session, sleep = Mock(), Mock()
        payload = dict(meta=dict(count=1, total=1), operationaldatas=[row()])
        session.get.side_effect = [
            Mock(status_code=429, headers={"Retry-After": "4"}),
            Mock(status_code=200, json=lambda: payload),
        ]
        client = Client(2, session, sleep)
        _, records = client.records(config()["points"], "2024-01-01", "2024-01-01")
        self.assertEqual(len(records), 1)
        sleep.assert_any_call(4)
        self.assertEqual(session.get.call_args.kwargs["params"]["limit"], -1)
        with self.assertRaises(BudgetExhausted):
            client.records(config()["points"], "2024-01-01", "2024-01-01")
        payload["meta"]["total"] = 2
        session.get.side_effect = None
        session.get.return_value = Mock(status_code=200, json=lambda: payload)
        with self.assertRaises(EntsogError):
            Client(1, session, sleep).get("operationaldatas", {})

    def test_official_archive_boundary_stops_backfill_without_empty_checkpoint(self):
        session = Mock()
        session.get.return_value = Mock(
            status_code=404,
            json=lambda: {
                "message": "Data on the TP is archived on a rolling basis. Please check the TP Archives in the Help Section"
            },
        )
        with self.assertRaises(ArchivedData):
            Client(1, session, lambda _: None).records(
                config()["points"], "2020-12-01", "2020-12-31"
            )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = config()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            registry = [
                {
                    "operatorKey": p["operator_id"],
                    "pointKey": p["point_key"],
                    "directionKey": p["direction"],
                }
                for p in cfg["points"]
            ]
            client = Mock()
            client.get.return_value = ({"registry": registry}, registry)
            client.records.side_effect = [
                ({"rows": []}, []),
                ArchivedData("TP Archives"),
            ]
            self.assertEqual(sync(root, client=client, end="2024-04-30"), 0)
            state = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertEqual(state["status"], "partial")
            self.assertEqual(state["archive_boundary"]["start"], "2024-03-01")
            saved = json.loads((root / "data/clean/entsog/flows.json").read_text())
            self.assertEqual(len(saved["windows"]), 1)
            self.assertEqual(client.records.call_count, 2)

    def test_incremental_skips_covered_old_months_and_revisits_recent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = config()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            registry = [
                {
                    "operatorKey": p["operator_id"],
                    "pointKey": p["point_key"],
                    "directionKey": p["direction"],
                }
                for p in cfg["points"]
            ]
            client = Mock()
            client.get.return_value = ({"registry": registry}, registry)
            client.records.return_value = ({"rows": []}, [])
            self.assertEqual(sync(root, client=client, end="2024-04-30"), 0)
            self.assertEqual(client.records.call_count, 4)
            # Older runs checkpointed smaller batches. Their union still covers
            # the full month when the HTTP batching strategy changes.
            path = root / "data/clean/entsog/flows.json"
            saved = json.loads(path.read_bytes())
            saved["windows"] = {
                f"{i}:{key}": dict(w, components=[p["id"]])
                for key, w in saved["windows"].items()
                for i, p in enumerate(cfg["points"])
            }
            saved["integrity_sha256"] = digest(
                {k: v for k, v in saved.items() if k != "integrity_sha256"}
            )
            path.write_text(json.dumps(saved))
            client.records.reset_mock()
            self.assertEqual(sync(root, client=client, end="2024-04-30"), 0)
            self.assertEqual(
                [c.args[1] for c in client.records.call_args_list],
                ["2024-04-01", "2024-03-01"],
            )
            state = json.loads((root / "state/entsog_sync.json").read_text())
            last_success = state["last_success"]
            client.records.side_effect = BudgetExhausted()
            sync(root, client=client, end="2024-04-30")
            state = json.loads((root / "state/entsog_sync.json").read_text())
            self.assertEqual(state["last_success"], last_success)
            validate(root)

    def test_checkpoint_resume_publish_and_failed_replacement(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = config()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            registry = [
                {
                    "operatorKey": p["operator_id"],
                    "pointKey": p["point_key"],
                    "directionKey": p["direction"],
                }
                for p in cfg["points"]
            ]
            client = Mock()
            client.get.return_value = ({"registry": registry}, registry)
            rows = [row(p, day="2024-03-01") for p in cfg["points"]]
            client.records.side_effect = [({"rows": rows}, rows), BudgetExhausted()]
            self.assertEqual(sync(root, client=client, end="2024-03-01"), 0)
            self.assertEqual(
                json.loads((root / "state/entsog_sync.json").read_text())["status"],
                "partial",
            )
            validate(root)
            path = root / "data/clean/entsog/flows.json"
            before = path.read_bytes()
            # Preserve committed March values on a malformed / unexpectedly empty retry.
            client.records.side_effect = [({}, []), BudgetExhausted()]
            sync(root, client=client, end="2024-03-01")
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(client.get.call_count > 1)
            store = Store(root)
            try:
                self.assertTrue(store.ingest("ENTSOG", "flows", load, path))
                catalog = publish(store)
                self.assertEqual(len(catalog["series"]), 12)
                corridor = next(
                    s
                    for s in catalog["series"]
                    if s["metadata"]["level"] == "corridor"
                    and s["metadata"]["indicator"] == "Physical Flow"
                )
                self.assertEqual(corridor["pipeline_summary"]["current"], 2)
                self.assertEqual(catalog["source_health"]["ENTSOG"]["status"], "error")
                self.assertTrue(store.ingest("ENTSOG", "flows", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    12,
                )
            finally:
                store.close()
            broken = json.loads(before)
            broken["records"][0]["value"] = 99
            path.write_text(json.dumps(broken))
            with self.assertRaises(ValueError):
                validate(root)

    def test_incremental_refresh_preserves_newer_stored_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = config()
            (root / "config/entsog.json").write_text(json.dumps(cfg))
            registry = [
                {
                    "operatorKey": p["operator_id"],
                    "pointKey": p["point_key"],
                    "directionKey": p["direction"],
                }
                for p in cfg["points"]
            ]
            client = Mock()
            client.get.return_value = ({"registry": registry}, registry)
            current = row(value=2)
            current["lastUpdateDateTime"] = "2024-02-02T12:00:00+01:00"
            client.records.return_value = ({"rows": [current]}, [current])
            sync(root, client=client, end="2024-01-01")
            path = root / "data/clean/entsog/flows.json"
            expected = json.loads(path.read_bytes())["records"]
            stale = row(value=1)
            client.records.return_value = ({"rows": [stale]}, [stale])
            sync(root, client=client, end="2024-01-01")
            self.assertEqual(json.loads(path.read_bytes())["records"], expected)
            # A newer explicit null is a real withdrawal, not a stale response.
            withdrawn = row(value=None)
            withdrawn["lastUpdateDateTime"] = "2024-02-03T12:00:00+01:00"
            client.records.return_value = ({"rows": [withdrawn]}, [withdrawn])
            sync(root, client=client, end="2024-01-01")
            self.assertIsNone(json.loads(path.read_bytes())["records"][0]["value"])


if __name__ == "__main__":
    unittest.main()

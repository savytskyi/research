import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from backend.collectors.gie.adapter import entities, entity, load
from backend.collectors.gie.client import Client, GieError
from backend.collectors.gie.sync import refresh, sync, BudgetExhausted
from backend.collectors.gie.validate import validate
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from backend.common.common import atomic_write_json
from tests import energy_published as published


def target(platform="agsi"):
    return entity(platform, "aggregate", "eu", "EU aggregate", {"type": "eu"})


def row(day="2024-01-01", **kw):
    return dict(
        gasDayStart=day,
        gasInStorage="20",
        full="50",
        workingGasVolume="40",
        injection="0",
        withdrawal="12",
        status="C",
        **kw,
    )


class GieTests(unittest.TestCase):
    def test_authenticated_response_collection_to_published_lng(self):
        from tests.gie_e2e_fixture import build

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = build(root)
            lng = [s for s in catalog["series"] if s["source"] == "GIE ALSI"]
            self.assertEqual(len(lng), 8)
            expected = {
                "inventory": 12,
                "dtmi": 48,
                "inventoryGwh": 120,
                "dtmiGwh": 480,
                "inventoryUtilization": 100 * 12 / 48,
            }
            for series in lng:
                field = series["metadata"]["gie_field"]
                history = published.history(root, series)
                if field in expected:
                    self.assertEqual(history["points"][0]["value"], expected[field])
                self.assertEqual(
                    history["points"][0]["source_updated_at"], "2026-10-09 16:00:00"
                )
                self.assertLess(series["gie_status"]["requested_history_pct"], 1)

    def test_standalone_exit_and_safe_diagnostics(self):
        from backend.collectors.gie.sync import main
        from backend.collectors.gie.diagnostics import diagnostic

        with patch("backend.collectors.gie.sync.sync", return_value=1) as collect:
            self.assertEqual(main(["--budget", "1"]), 1)
            self.assertEqual(collect.call_args.kwargs["budget"], 1)
        error = GieError(
            "HTTP 403 x-key=secret; Authorization: Bearer sensitive; token=also-secret",
            category="authentication",
            http_status=403,
        )
        result = diagnostic(
            error, "alsi", target("alsi"), ["2024-01-01", "2024-01-02"], "secret"
        )
        self.assertNotIn("sensitive", result["reason"])
        self.assertNotIn("also-secret", result["reason"])
        self.assertEqual(result["window"], ["2024-01-01", "2024-01-02"])
        self.assertEqual(result["dataset"], target("alsi")["id"])

    def test_interrupted_full_resumes_next_window(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target("alsi")
            ent["operational_start"] = "2024-01-01"
            client = Mock()
            saved = []
            client.records.side_effect = [
                [
                    {
                        "gasDayStart": "2024-01-01",
                        "inventory": {"lng": "10"},
                        "dtmi": {"lng": "20"},
                    }
                ],
                KeyboardInterrupt(),
            ]
            with self.assertRaises(KeyboardInterrupt):
                refresh(
                    root,
                    client,
                    ent,
                    {},
                    "2025-01-01",
                    full=True,
                    full_epoch="pass-1",
                    save=saved.append,
                )
            self.assertEqual(saved[-1]["full_next"], "2024-10-27")
            client.records.side_effect = [
                [
                    {
                        "gasDayStart": "2025-01-01",
                        "inventory": {"lng": "11"},
                        "dtmi": {"lng": "20"},
                    }
                ]
            ]
            second = refresh(
                root,
                client,
                ent,
                saved[-1],
                "2025-01-01",
                full=True,
                full_epoch="pass-1",
            )
            self.assertEqual(client.records.call_args.args[-2], "2024-10-27")
            self.assertEqual(second["full_next"], "2025-01-02")
            snapshot = json.loads(
                (root / "data/clean/gie" / f"{ent['id']}.json").read_text()
            )
            self.assertEqual(len(snapshot["records"]), 2)

    def test_backfill_does_not_mark_recent_refresh_done(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            client = Mock()
            client.records.return_value = [row()]
            previous = refresh(
                root,
                client,
                ent,
                {},
                "2024-01-01",
                window=["2024-01-01", "2024-01-01"],
                work_kind="backfill",
            )
            self.assertNotIn("last_recent_sync", previous)
            self.assertIn("last_backfill_sync", previous)
            client.records.return_value = [row("2024-01-02")]
            recent = refresh(
                root,
                client,
                ent,
                previous,
                "2024-01-02",
                window=["2024-01-02", "2024-01-02"],
                work_kind="recent",
            )
            self.assertEqual(recent["last_recent_sync"], recent["last_sync"])
            self.assertEqual(
                recent["last_backfill_sync"], previous["last_backfill_sync"]
            )

    def test_dimension_safe_energy_scaling_and_legacy_lng(self):
        from backend.markets.energy.units import convert

        self.assertAlmostEqual(convert(120, "GWh", "TWh").value, 0.12)
        with self.assertRaises(ValueError):
            convert(12, "1000 m3 LNG", "GWh")
        batches = {
            s.metadata["gie_field"]: o[0]
            for s, o in load(
                json.dumps(
                    {
                        "entity": target("alsi"),
                        "records": [
                            {
                                "gasDayStart": "2024-01-01",
                                "inventory": "10",
                                "dtmi": "20",
                                "updatedAt": "2024-01-02T17:20:00+02:00",
                            }
                        ],
                    }
                )
            )
        }
        self.assertEqual(batches["inventory"].value, 10)
        self.assertIsNone(batches["inventoryGwh"].value)
        self.assertEqual(batches["inventoryUtilization"].value, 50)
        self.assertEqual(
            batches["inventory"].source_updated_at, "2024-01-02T17:20:00+02:00"
        )

    def test_orchestrator_validates_commits_after_collection_failure(self):
        from backend.markets.energy.registry import run_sources

        runner = Mock(side_effect=[1, 0])
        self.assertEqual(run_sources(runner, {"GIE"}), [("GIE", "gie/sync.py", 1)])
        self.assertEqual(
            [call.args[0] for call in runner.call_args_list],
            ["gie/sync.py", "gie/validate.py"],
        )

    def test_units_null_zero_and_identity(self):
        batches = dict(
            (s.metadata["gie_field"], (s, o))
            for s, o in load(json.dumps({"entity": target(), "records": [row()]}))
        )
        self.assertEqual(batches["injection"][1][0].value, 0)
        self.assertIsNone(batches["injectionCapacity"][1][0].value)
        self.assertEqual(batches["gasInStorage"][0].unit, "TWh")
        self.assertEqual(batches["withdrawal"][0].unit, "GWh/d")
        no_data = row()
        no_data["status"] = "N"
        self.assertTrue(
            all(
                o[0].value is None
                for _, o in load(json.dumps({"entity": target(), "records": [no_data]}))
            )
        )

    def test_lng_ratios_no_inferred_inflow(self):
        batches = dict(
            (s.metadata["gie_field"], o)
            for s, o in load(
                json.dumps(
                    {
                        "entity": target("alsi"),
                        "records": [
                            {
                                "gasDayStart": "2024-01-01",
                                "inventory": {"lng": "10", "gwh": "67"},
                                "dtmi": {"lng": "20", "gwh": "134"},
                                "sendOut": "0",
                                "dtrs": "0",
                            }
                        ],
                    }
                )
            )
        )
        self.assertEqual(batches["inventoryUtilization"][0].value, 50)
        self.assertIsNone(batches["sendoutUtilization"][0].value)
        self.assertNotIn("inflow", batches)

    def test_nested_missing_and_timestamp(self):
        for platform in ("agsi", "alsi"):
            record = dict(
                row(),
                updatedAt="2026-10-08 17:20:47",
                inventory={"lng": "10", "gwh": "67"},
                dtmi={"lng": "20", "gwh": "134"},
            )
            batches = {
                s.metadata["gie_field"]: (s, o[0])
                for s, o in load(
                    json.dumps({"entity": target(platform), "records": [record]})
                )
            }
            first = next(iter(batches.values()))[1]
            self.assertEqual(first.source_updated_at, record["updatedAt"])
            self.assertEqual(
                first.metadata["source_updated_at_timezone"], "unspecified"
            )
            if platform == "alsi":
                self.assertEqual(batches["inventory"][1].value, 10)
                self.assertEqual(batches["inventoryGwh"][1].value, 67)
                self.assertEqual(batches["inventoryGwh"][0].unit, "GWh")
                self.assertEqual(batches["inventoryUtilization"][1].value, 50)
        for value in (None, {}, {"lng": None, "gwh": "bad"}, [], {"unknown": "12"}):
            batches = {
                s.metadata["gie_field"]: o[0]
                for s, o in load(
                    json.dumps(
                        {
                            "entity": target("alsi"),
                            "records": [
                                dict(
                                    gasDayStart="2024-01-01", inventory=value, dtmi=None
                                )
                            ],
                        }
                    )
                )
            }
            self.assertIsNone(batches["inventory"].value)
            self.assertIsNone(batches["inventoryUtilization"].value)

    def test_small_budgets_fairness_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = Mock()
            client.key = "secret-token"
            client.get.return_value = [
                {"country": "BE", "name": "Operator", "facilities": []}
            ]
            client.records.side_effect = lambda name, params, start, end: [
                dict(
                    row(end),
                    inventory={"lng": "10", "gwh": "67"},
                    dtmi={"lng": "20", "gwh": "134"},
                )
            ]
            self.assertEqual(sync(root, budget=1, client=client), 0)
            first = json.loads((root / "state/gie_sync.json").read_text())
            self.assertEqual(first["progress"]["agsi"]["collected_datasets"], 1)
            self.assertEqual(sync(root, budget=1, client=client), 0)
            second = json.loads((root / "state/gie_sync.json").read_text())
            self.assertEqual(second["progress"]["alsi"]["collected_datasets"], 1)
            self.assertEqual(sync(root, budget=2, client=client, full=True), 0)
            committed = json.loads((root / "state/gie_sync.json").read_text())
            for name in ("agsi", "alsi"):
                item = committed["files"][target(name)["id"]]
                self.assertIn("full_next", item)
            previous_calls = client.records.call_count
            self.assertEqual(sync(root, budget=2, client=client, full=True), 0)
            self.assertEqual(client.records.call_count, previous_calls + 2)
            # Failed windows survive and retry the identical range.
            client.records.side_effect = GieError(
                "temporary failure", category="network"
            )
            self.assertEqual(sync(root, budget=2, client=client), 1)
            failed = json.loads((root / "state/gie_sync.json").read_text())
            windows = {
                (i["entity"]["platform"], tuple(i["failed_window"]["window"]))
                for i in failed["files"].values()
                if i.get("failed_window")
            }
            client.records.side_effect = lambda name, params, start, end: [
                dict(row(end), inventory={"lng": "10"}, dtmi={"lng": "20"})
            ]
            calls = client.records.call_count
            self.assertEqual(sync(root, budget=2, client=client), 0)
            retried = {
                (c.args[0], tuple(c.args[-2:]))
                for c in client.records.call_args_list[calls:]
            }
            self.assertEqual(retried, windows)

    def test_listing_operator_shares_and_starred_countries(self):
        listing = [
            dict(
                name=op,
                country="GB*",
                facilities=[
                    dict(
                        name="Storage", country="GB*", company=op, eic="FAC", type="ASF"
                    )
                ],
            )
            for op in ["A", "B"]
        ]
        found = entities("agsi", listing)
        facilities = [x for x in found if x["level"] == "facility"]
        self.assertEqual(len({x["id"] for x in facilities}), 2)
        self.assertEqual(facilities[0]["country"], "GB")
        self.assertEqual(facilities[0]["params"]["country"], "GB*")

    def test_pagination_auth_and_rate_limit(self):
        session = Mock()
        response = lambda data: Mock(status_code=200, json=lambda: data)
        session.get.side_effect = [
            Mock(status_code=429, headers={"Retry-After": "60"}),
            response({"last_page": 2, "data": [row("2024-01-02")]}),
            response({"last_page": 2, "data": [row()]}),
        ]
        sleep = Mock()
        result = Client("test-only-placeholder", session, sleep).records(
            "agsi", {"type": "eu"}, "2024-01-01", "2024-01-02"
        )
        self.assertEqual(len(result), 2)
        sleep.assert_any_call(60)
        kwargs = session.get.call_args.kwargs
        self.assertIn("x-key", kwargs["headers"])
        self.assertNotIn("x-key", kwargs["params"])
        self.assertFalse(kwargs["allow_redirects"])

    def test_repeated_or_missing_page_rejected(self):
        client = Client("test-only-placeholder", sleep=lambda _: None)
        client.get = Mock(return_value={"last_page": 2, "data": [row()]})
        with self.assertRaises(GieError):
            client.records("agsi", {}, "2024-01-01", "2024-01-02")
        client.get = Mock(return_value={"data": []})
        with self.assertRaises(GieError):
            client.records("agsi", {}, "2024-01-01", "2024-01-02")

    def test_checkpoint_resume_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            ent["operational_start"] = "2024-01-01"
            saved = []
            client = Mock()
            client.records.side_effect = [[row()], BudgetExhausted()]
            with self.assertRaises(BudgetExhausted):
                refresh(root, client, ent, {}, "2025-02-01", save=saved.append)
            self.assertEqual(saved[-1]["covered_through"], "2024-10-26")
            path = root / "data/clean/gie" / f"{ent['id']}.json"
            before = path.read_bytes()
            client.records.side_effect = GieError("incomplete page")
            with self.assertRaises(GieError):
                refresh(root, client, ent, saved[-1], "2025-02-01")
            self.assertEqual(path.read_bytes(), before)
            client.records.side_effect = [[row("2025-01-01")]]
            item = refresh(root, client, ent, saved[-1], "2025-02-01")
            self.assertEqual(client.records.call_args.args[-2], "2024-10-12")
            self.assertEqual(item["covered_through"], "2025-02-01")
            self.assertEqual(len(json.loads(path.read_bytes())["records"]), 2)

    def test_partial_window_does_not_replace_stored_days(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            ent["operational_start"] = "2024-01-01"
            days = [f"2024-01-{day:02d}" for day in range(1, 15)]
            client = Mock()
            client.records.return_value = [row(day) for day in days]
            first = refresh(root, client, ent, {}, days[-1])
            client.records.return_value = [row(days[-1])]
            with self.assertRaisesRegex(GieError, "13 of 14 stored days"):
                refresh(root, client, ent, first, days[-1])
            path = root / "data/clean/gie" / f"{ent['id']}.json"
            self.assertEqual(len(json.loads(path.read_bytes())["records"]), 14)

    def test_crash_between_snapshot_and_checkpoint_is_recoverable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            ent["operational_start"] = "2024-01-01"
            client = Mock()
            client.records.return_value = [row()]
            with self.assertRaises(OSError):
                refresh(
                    root,
                    client,
                    ent,
                    {},
                    "2024-12-31",
                    save=Mock(side_effect=OSError("interrupted state write")),
                )
            # No state checkpoint exists, but the committed, archived snapshot
            # contains enough validated evidence to resume its coverage window.
            client.records.return_value = [row("2025-01-01")]
            saved = []
            item = refresh(root, client, ent, {}, "2025-01-01", save=saved.append)
            self.assertEqual(client.records.call_args.args[-2], "2024-10-12")
            self.assertEqual(item["covered_through"], "2025-01-01")
            self.assertEqual(saved[-1]["sha256"], item["sha256"])

    def test_wrong_dataset_and_empty_page(self):
        client = Client("test-only-placeholder", sleep=lambda _: None)
        client.get = Mock(
            return_value={"last_page": 1, "data": [dict(row(), code="DE")]}
        )
        with self.assertRaises(GieError):
            client.records("agsi", {"type": "eu"}, "2024-01-01", "2024-01-02")
        client.get = Mock(return_value={"last_page": 0, "data": []})
        self.assertEqual(
            client.records("agsi", {"country": "DE"}, "2024-01-01", "2024-01-02"), []
        )

    def test_missing_key_health_and_sanitized_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict("os.environ", {}, clear=True):
                self.assertEqual(sync(root), 0)
            state = json.loads((root / "state/gie_sync.json").read_text())
            self.assertEqual(state["status"], "not_configured")
            client = Mock()
            client.get.side_effect = GieError(
                "GIE HTTP 401; x-key=secret-token",
                category="authentication",
                http_status=401,
            )
            self.assertEqual(sync(root, client=client), 1)
            state = json.loads((root / "state/gie_sync.json").read_text())
            self.assertEqual(state["status"], "error")
            self.assertNotIn("secret-token", json.dumps(state))
            self.assertEqual(state["errors"][0]["http_status"], 401)
            self.assertEqual(state["errors"][0]["category"], "authentication")
            self.assertIn("2 failures", state["detail"])

    def test_energy_stage_reports_errors_and_publishes_completed_files(self):
        from backend.markets.energy.sync import sync as energy_sync
        from backend.markets.energy.registry import SOURCE_PIPELINES
        from backend.markets.energy.adapters import Dataset

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            ent["operational_start"] = "2024-01-01"
            client = Mock()
            client.records.return_value = [row()]
            item = refresh(root, client, ent, {}, "2024-01-01")
            atomic_write_json(
                {
                    "status": "error",
                    "detail": "ALSI unavailable",
                    "files": {ent["id"]: item},
                },
                root / "state/gie_sync.json",
            )
            dataset = Dataset(
                "GIE AGSI", ent["id"], f"data/clean/gie/{ent['id']}.json", load
            )
            with (
                patch("backend.markets.energy.sync.run_sources", return_value=[]),
                patch(
                    "backend.markets.energy.sync.SOURCE_PIPELINES",
                    tuple(
                        pipeline
                        for pipeline in SOURCE_PIPELINES
                        if pipeline.source == "GIE"
                    ),
                ),
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
            ):
                failures = energy_sync(root)
            self.assertIn(("GIE", "gie/sync.py", 1), failures)
            catalog = published.catalog(root)
            self.assertEqual(len(catalog["series"]), 8)
            self.assertEqual(catalog["source_health"]["GIE"]["status"], "error")

    def test_revision_delete_gap_and_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target()
            ent["operational_start"] = "2024-01-01"
            client = Mock()
            client.records.return_value = [row(), row("2024-01-02"), row("2024-01-03")]
            first = refresh(root, client, ent, {}, "2024-01-03")
            client.records.return_value = [
                dict(row(), gasInStorage="21"),
                row("2024-01-03"),
            ]
            second = refresh(root, client, ent, first, "2024-01-03")
            path = root / "data/clean/gie" / f"{ent['id']}.json"
            self.assertEqual(len(json.loads(path.read_bytes())["records"]), 2)
            atomic_write_json(
                {"status": "ok", "files": {ent["id"]: second}},
                root / "state/gie_sync.json",
            )
            validate(root)
            store = Store(root)
            try:
                self.assertTrue(
                    store.ingest(
                        "GIE AGSI",
                        ent["id"],
                        load,
                        path,
                        upstream_success_at=second["last_sync"],
                    )
                )
                catalog = publish(store)
                self.assertEqual(len(catalog["series"]), 8)
                storage = next(
                    s
                    for s in catalog["series"]
                    if s["metadata"]["gie_field"] == "gasInStorage"
                )
                history = published.history(root, storage)
                self.assertEqual([x["value"] for x in history["points"]], [21, 20])
                self.assertIn("missing_periods", storage["warning_counts"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

"""Size failures, request accounting and atomic Census resumption."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from backend.common.quota import Quota, Limit, QuotaExhausted
from backend.collectors.petroleum_trade.census_fetch import (
    fetch,
    PartitionPending,
    RunBudgetReached,
)
from tests.test_petroleum_trade import MAPPING, census_body
from backend.collectors.petroleum_trade.sync import tasks, sync, commit
from datetime import datetime, timezone


class CensusFetchTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/petroleum_trade.json").write_text(json.dumps(MAPPING))
        self.task = next(
            t
            for t in tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc))
            if t["source"] == "Census"
            and t["heading"] == "2710"
            and t["scope"] == "national"
        )
        self.quota = Quota(self.root, "census", (Limit("requests", "day", 120, 120),))
        self.calls = []

    def response(self, prefix):
        code = prefix.ljust(10, "0")
        body = census_body(I_COMMODITY=code)
        return Mock(
            status_code=200, json=lambda: body, content=json.dumps(body).encode()
        )

    def transport(self, url, **options):
        self.calls.append(options["params"]["I_COMMODITY"])
        return self.response(options["params"]["I_COMMODITY"].rstrip("*"))

    def fetch(self, transport=None, reserve=None, **options):
        return fetch(
            self.root,
            self.task,
            MAPPING,
            transport or self.transport,
            "secret",
            reserve or self.quota.acquire,
            self.quota,
            **options,
        )

    def test_timeout_splits_then_resumes_without_refetching_completed_shards(self):
        with self.assertRaises(PartitionPending):
            self.fetch(transport=Mock(side_effect=requests.ReadTimeout("secret")))
        self.assertEqual(self.quota.used_today()[1], 1)
        with self.assertRaises(PartitionPending):
            self.fetch()
        completed = list(self.calls)
        with self.assertRaises(PartitionPending):
            self.fetch()
        response, path = self.fetch()
        self.assertEqual(sum(len(b) - 1 for b in response.json()["census_shards"]), 10)
        self.assertEqual(len(set(self.calls)), 10)
        self.assertEqual(self.calls[:4], completed)
        self.assertEqual(self.quota.used_today()[1], 11)
        self.assertTrue(path.exists())  # removed only after caller's manifest commit
        self.assertFalse(
            (self.root / "data/clean/petroleum_trade/manifest.json").exists()
        )

    def test_retry_cannot_exceed_run_budget(self):
        spent = 0

        def reserve():
            nonlocal spent
            if spent == 1:
                raise RunBudgetReached()
            self.quota.acquire()
            spent += 1

        transport = Mock(
            return_value=Mock(status_code=429, headers={"Retry-After": "0"})
        )
        with self.assertRaises(RunBudgetReached):
            self.fetch(transport=transport, reserve=reserve)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(self.quota.used_today()[1], 1)

    def test_retries_and_shards_share_provider_cap(self):
        self.quota.seed("requests", "2026-10-31", 119)
        # Use actual UTC day rather than a frozen system date.
        day, _ = self.quota.used_today()
        self.quota.seed("requests", day, 119)
        transport = Mock(
            return_value=Mock(status_code=429, headers={"Retry-After": "0"})
        )
        with self.assertRaises(QuotaExhausted):
            self.fetch(transport=transport)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(self.quota.used_today()[1], 120)

    def test_malformed_partial_json_and_wrong_prefix_never_advance(self):
        for response in (
            Mock(status_code=200, json=Mock(side_effect=ValueError("truncated"))),
            self.response("2709"),
        ):
            with self.assertRaises(ValueError):
                self.fetch(transport=Mock(return_value=response))
            state = json.loads(
                next((self.root / "state/census_parts").glob("*.json")).read_text()
            )
            self.assertEqual(state["pending"], ["2710"])
            self.assertEqual(state["parts"], [])

    def test_204_children_are_coverage_and_corruption_is_not_published(self):
        with self.assertRaises(PartitionPending):
            self.fetch(split=True, transport=Mock(return_value=Mock(status_code=204)))
        with self.assertRaises(PartitionPending):
            self.fetch(transport=Mock(return_value=Mock(status_code=204)))
        response, _ = self.fetch(transport=Mock(return_value=Mock(status_code=204)))
        self.assertEqual(response.status_code, 204)

    def test_checksums_verified_before_reassembly(self):
        with self.assertRaises(PartitionPending):
            self.fetch(split=True, max_calls=1)
        state = json.loads(
            next((self.root / "state/census_parts").glob("*.json")).read_text()
        )
        (self.root / state["parts"][0]["file"]).write_text("[]")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.fetch(max_calls=20)

    def test_timeout_yields_to_small_history_and_preserves_existing_manifest(self):
        small = next(
            t
            for t in tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc))
            if t["source"] == "Census"
            and t["heading"] == "2709"
            and t["scope"] == "national"
        )

        def transport(url, **options):
            if options["params"]["I_COMMODITY"].startswith("2710"):
                raise requests.ReadTimeout()
            body = census_body()
            return Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )

        with (
            patch.dict("os.environ", {"CENSUS_API_KEY": "secret"}),
            patch(
                "backend.collectors.petroleum_trade.sync.tasks",
                return_value=iter([self.task, small]),
            ),
        ):
            sync(
                self.root,
                budget=2,
                transport=transport,
                now=datetime(2024, 2, 1, tzinfo=timezone.utc),
                sources=("Census",),
                national=False,
                publish=False,
            )
        manifest = json.loads(
            (self.root / "data/clean/petroleum_trade/manifest.json").read_text()
        )
        self.assertIn(small["id"], manifest["partitions"])
        self.assertNotIn(self.task["id"], manifest["partitions"])

    def test_year_month_response_preserves_units_countries_and_record_count(self):
        body = census_body(I_COMMODITY="2710121000")
        idx = body[0].index("time")
        body[0][idx : idx + 1] = ["YEAR", "MONTH"]
        body[1][idx : idx + 1] = ["2024", "01"]
        transport = Mock(
            return_value=Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )
        )
        response, _ = self.fetch(transport=transport)
        from backend.collectors.petroleum_trade.census_fetch import normalize

        rows = normalize(response.json(), MAPPING, self.task)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["code"], row["partner"], row["partner_basis"]),
            ("2710121000", "1220", "country of origin"),
        )
        self.assertEqual(
            row["measures"], {"GEN_VAL_MO": 100, "GEN_QY1_MO": 0, "GEN_QY2_MO": 10}
        )
        self.assertEqual(row["units"], {"GEN_QY1_MO": "BBL", "GEN_QY2_MO": "KG"})
        params = transport.call_args.kwargs["params"]
        self.assertNotIn("time", params)
        self.assertEqual((params["YEAR"], params["MONTH"]), ("2024", "01"))

    def test_wrong_year_month_does_not_advance(self):
        body = census_body(I_COMMODITY="2710121000")
        idx = body[0].index("time")
        body[0][idx : idx + 1] = ["YEAR", "MONTH"]
        body[1][idx : idx + 1] = ["2025", "01"]
        with self.assertRaises(ValueError):
            self.fetch(
                transport=Mock(return_value=Mock(status_code=200, json=lambda: body))
            )
        state = json.loads(
            next((self.root / "state/census_parts").glob("*.json")).read_text()
        )
        self.assertFalse(state["parts"])

    def test_row_cap_subdivides_instead_of_publishing_truncation(self):
        body = census_body(I_COMMODITY="2710121000")
        body = [body[0]] + [body[1]] * 49999
        with self.assertRaises(PartitionPending):
            self.fetch(
                transport=Mock(return_value=Mock(status_code=200, json=lambda: body))
            )
        state = json.loads(
            next((self.root / "state/census_parts").glob("*.json")).read_text()
        )
        self.assertEqual(len(state["pending"]), 10)
        self.assertFalse(state["parts"])

    def test_partial_refresh_retains_old_partition_until_atomic_commit(self):
        from backend.collectors.petroleum_trade.census_fetch import normalize

        old_body = census_body(I_COMMODITY="2710121000")
        manifest = {"schema_version": 1, "partitions": {}}
        commit(
            self.root,
            manifest,
            self.task,
            json.dumps(old_body).encode(),
            normalize(old_body, MAPPING, self.task),
        )
        old_entry = dict(manifest["partitions"][self.task["id"]])

        def transport(url, **options):
            if options["params"]["I_COMMODITY"] != "27101*":
                return Mock(status_code=204)
            body = census_body(I_COMMODITY="2710121000", GEN_VAL_MO="200")
            return Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )

        with self.assertRaises(PartitionPending):
            self.fetch(split=True, transport=transport)
        self.assertEqual(
            json.loads(
                (self.root / "data/clean/petroleum_trade/manifest.json").read_text()
            )["partitions"][self.task["id"]],
            old_entry,
        )
        response, path = self.fetch(transport=transport, max_calls=20)
        rows = normalize(response.json(), MAPPING, self.task)
        self.assertEqual(len(rows), 1)
        commit(self.root, manifest, self.task, response.content, rows)
        path.unlink()
        self.assertTrue((self.root / old_entry["file"]).exists())
        self.assertNotEqual(
            manifest["partitions"][self.task["id"]]["sha256"], old_entry["sha256"]
        )
        self.assertEqual(rows[0]["measures"]["GEN_VAL_MO"], 200)
        # A normalization replay accepts the assembled raw payload without more API requests.
        from backend.collectors.petroleum_trade.sync import renormalize

        manifest["partitions"][self.task["id"]]["normalization_version"] = 0
        renormalize(self.root, manifest, MAPPING)
        self.assertEqual(manifest["partitions"][self.task["id"]]["records"], 1)

    def test_cross_shard_duplicates_are_rejected(self):
        from backend.collectors.petroleum_trade.census_fetch import normalize

        body = census_body(I_COMMODITY="2710121000")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            normalize({"census_shards": [body, body]}, MAPPING, self.task)

    def test_repeated_oversized_partition_does_not_block_smaller_months(self):
        selected = [
            t
            for t in tasks(MAPPING, datetime(2024, 2, 1, tzinfo=timezone.utc))
            if t["source"] == "Census"
        ]
        small = [
            t
            for t in selected
            if t["heading"] == "2709"
            and t["scope"] == "national"
            and t["flow"] == "imports"
        ][:3]

        def transport(url, **options):
            params = options["params"]
            if params["I_COMMODITY"].startswith("2710"):
                raise requests.ReadTimeout()
            body = census_body(time=params["YEAR"] + "-" + params["MONTH"])
            return Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )

        for _ in range(3):
            with (
                patch.dict("os.environ", {"CENSUS_API_KEY": "secret"}),
                patch(
                    "backend.collectors.petroleum_trade.sync.tasks",
                    return_value=iter([self.task, *small]),
                ),
            ):
                sync(
                    self.root,
                    budget=2,
                    transport=transport,
                    now=datetime(2024, 2, 1, tzinfo=timezone.utc),
                    sources=("Census",),
                    national=False,
                    publish=False,
                )
        manifest = json.loads(
            (self.root / "data/clean/petroleum_trade/manifest.json").read_text()
        )
        self.assertTrue(all(t["id"] in manifest["partitions"] for t in small))
        self.assertNotIn(self.task["id"], manifest["partitions"])

import copy
import json
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from backend.collectors.monitoring import portwatch as pw
from backend.common.common import ROOT

from tests.synthetic_portwatch import daily_layer, daily_row, port_attributes


class PortWatchTests(unittest.TestCase):
    def setUp(self):
        access = patch(
            "backend.collectors.monitoring.provider_state.portwatch_access",
            return_value=None,
        )
        access.start()
        self.addCleanup(access.stop)
        self.config = json.loads((ROOT / "config/portwatch.json").read_text())
        self.port = self.config["ports"][0]
        self.a = daily_row(self.port, "2026-09-20")
        self.meta = daily_layer(pw.METRICS)
        self.receipt = dict(
            source_url="https://example.test/query",
            retrieved_at="2026-10-01T00:00:00+00:00",
            raw_path="data/raw/portwatch/payloads/sample.json",
            raw_sha256="x",
        )

    def test_null_zero_revisions_and_first_capture(self):
        rows = pw.normalize(self.a, self.receipt, self.port, "", {})
        self.assertEqual(len(rows), 21)
        previous = {r["record_id"]: r for r in rows}
        later = {**self.receipt, "retrieved_at": "2026-10-02T00:00:00+00:00"}
        self.assertEqual(pw.normalize(self.a, later, self.port, "", previous), [])
        changed = {**self.a, "export_tanker": None}
        row = pw.normalize(changed, later, self.port, "", previous)[0]
        self.assertEqual(row["value"], "")
        self.assertEqual(row["quality_flag"], "missing")
        self.assertEqual(row["revision_status"], "revised")
        self.assertEqual(
            row["supersedes_revision_id"], previous[row["record_id"]]["revision_id"]
        )
        self.assertEqual(row["available_at"], later["retrieved_at"])

    def test_invalid_values_dates_and_schema(self):
        for field, value in [
            ("date", "2027-01-01"),
            ("portcalls", 0.5),
            ("export", -1),
            ("import", float("nan")),
            ("portname", "Wrong port"),
            ("day", 2),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                pw.validate_attributes(
                    {**self.a, field: value}, self.port, date(2026, 10, 1)
                )
        meta = copy.deepcopy(self.meta)
        meta["fields"] = [f for f in meta["fields"] if f["name"] != "export_tanker"]
        with self.assertRaises(ValueError):
            pw.validate_metadata(meta)

    def test_incremental_new_port_and_explicit_full(self):
        manifest = {"coverage": {"port570": {"last_date": "2026-09-25"}}}
        self.assertEqual(pw.window_start("port570", manifest, 90), "2026-06-28")
        self.assertIsNone(pw.window_start("port526", manifest, 90))
        self.assertIsNone(pw.window_start("port570", manifest, 90, True))

    def test_features_calendar_gaps_prior_only_zero_denominators(self):
        rows = []
        for pid in ["port570", "port1091"]:
            for i in range(101):
                rows.append(
                    dict(
                        port_id=pid,
                        date=(date(2025, 1, 1) + timedelta(days=i)).isoformat(),
                        source_field="portcalls_tanker",
                        value="10" if pid == "port570" else "0",
                    )
                )
        config = {**self.config, "comparisons": [self.config["comparisons"][0]]}
        features, comparisons = pw.build_features(
            rows, config, self.receipt["retrieved_at"]
        )
        f = features[features.port_id == "port570"].iloc[-1]
        self.assertEqual(f.average_7d, 10)
        self.assertEqual(f.change_vs_prior_30d, 0)
        self.assertTrue(pd.isna(f.zscore_365d))
        self.assertEqual(f.percentile_365d, 50)
        self.assertTrue(comparisons.ratio.isna().all())
        rows = [
            r
            for r in rows
            if not (r["port_id"] == "port570" and r["date"] == "2025-04-10")
        ]
        features, comparisons = pw.build_features(
            rows, config, self.receipt["retrieved_at"]
        )
        f = features[features.port_id == "port570"].iloc[-1]
        self.assertTrue(pd.isna(f.average_7d))
        self.assertTrue(
            pd.isna(comparisons.set_index("date").loc["2025-04-10", "difference"])
        )

    def test_pagination_and_count_mismatch(self):
        client = pw.Client(Path("/tmp"))
        with patch.object(
            client,
            "request",
            side_effect=[
                ({"count": 2}, {}),
                ({"features": [{"attributes": {"ObjectId": 1}}]}, {}),
                ({"features": [{"attributes": {"ObjectId": 2}}]}, {}),
            ],
        ):
            self.assertEqual(
                len(
                    client.pages(
                        "url", {"maxRecordCount": 1, "objectIdField": "ObjectId"}, "1=1"
                    )
                ),
                2,
            )
        with patch.object(
            client, "request", side_effect=[({"count": 2}, {}), ({"features": []}, {})]
        ):
            with self.assertRaises(ValueError):
                client.pages("url", self.meta, "1=1")

    def test_atomic_failure_and_revision_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / self.receipt["raw_path"]
            raw.parent.mkdir(parents=True)
            raw.write_text(json.dumps({"features": [{"attributes": self.a}]}))
            receipt = {**self.receipt, "raw_sha256": pw.digest(raw.read_bytes())}
            rows = pw.normalize(self.a, receipt, self.port, "", {})
            pw.validate_ledger(root, rows)
            with self.assertRaises(ValueError):
                pw.validate_ledger(root, rows + rows)
            rows[0]["unit"] = "barrels"
            with self.assertRaises(ValueError):
                pw.validate_ledger(root, rows)
            pointer = root / "data/clean/portwatch/current.json"
            pointer.parent.mkdir(parents=True)
            original = b'{"invalid":true}'
            pointer.write_bytes(original)
            client = pw.Client(root)
            with self.assertRaises(Exception):
                pw.sync(root, self.config, client)
            self.assertEqual(pointer.read_bytes(), original)
            self.assertEqual(
                json.loads((root / "state/portwatch_health.json").read_text())[
                    "poll_status"
                ],
                "failed",
            )

    def test_fixture_sync_transaction_incremental_and_failure(self):
        class FixtureClient:
            def __init__(self, root, owner):
                self.receipts = []
                self.queries = []
                self.owner = owner
                self.fail = False
                self.duplicate = False
                self.changed = False
                self.root = root

            def layer(self, item):
                return (
                    "daily" if item == self.owner.config["daily_item_id"] else "ports",
                    self.owner.meta,
                )

            def pages(self, url, metadata, where):
                self.queries.append((url, where))
                if url == "ports":
                    return [(port_attributes(self.owner.port), {})]
                if self.fail:
                    raise ValueError("simulated download failure")
                attrs = copy.deepcopy(self.owner.a)
                if self.changed:
                    attrs.update(portcalls=2, portcalls_tanker=2)
                payload = json.dumps({"features": [{"attributes": attrs}]}).encode()
                sha = pw.digest(payload)
                relative = "data/raw/portwatch/payloads/" + sha + ".json"
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                receipt = {
                    **self.owner.receipt,
                    "raw_path": relative,
                    "raw_sha256": sha,
                }
                rows = [(attrs, receipt)]
                return rows + rows if self.duplicate else rows

            def request(self, url):
                return self.owner.meta, {}

        config = {**self.config, "ports": [self.port], "comparisons": []}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = FixtureClient(root, self)
            with patch.object(pw, "utc_now", return_value="2026-10-01T00:00:00+00:00"):
                first = pw.sync(root, config, client)
                self.assertEqual(len(pw.read_generation(root)[1]), 21)
                pw.validate_committed(root, config)
                client.queries.clear()
                pw.sync(root, config, client)
                self.assertEqual(len(pw.read_generation(root)[1]), 21)
                self.assertIn("date >= DATE", client.queries[1][1])
                client.changed = True
                pw.sync(root, config, client)
                self.assertEqual(len(pw.read_generation(root)[1]), 23)
                pointer = root / "data/clean/portwatch/current.json"
                before = pointer.read_bytes()
                client.duplicate = True
                with self.assertRaises(ValueError):
                    pw.sync(root, config, client)
                self.assertEqual(pointer.read_bytes(), before)
                client.duplicate = False
                client.fail = True
                with self.assertRaises(ValueError):
                    pw.sync(root, config, client)
                self.assertEqual(pointer.read_bytes(), before)
            with patch.object(pw, "utc_now", return_value="2026-11-01T00:00:00+00:00"):
                with self.assertRaisesRegex(ValueError, "Stale"):
                    pw.validate_committed(root, config)


if __name__ == "__main__":
    unittest.main()

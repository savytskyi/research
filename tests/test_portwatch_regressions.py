"""Regression cases from the PortWatch implementation review; no network access."""

import copy
import json
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from backend.collectors.monitoring import portwatch as pw
from backend.collectors.monitoring.portwatch_validation import (
    expected_features,
    same_frame,
)
from backend.common.common import ROOT

from tests.synthetic_portwatch import daily_layer, daily_row, port_attributes

NOW = "2026-10-01T00:00:00+00:00"


class CachedClient:
    def __init__(self, root, config):
        self.root, self.config, self.receipts, self.queries = root, config, [], []
        self.meta = daily_layer(pw.METRICS)
        self.rows = [
            daily_row(config["ports"][0], f"2026-09-{20 + i}", i) for i in range(6)
        ]
        self.captured = NOW

    def layer(self, item):
        return ("daily" if item == self.config["daily_item_id"] else "ports", self.meta)

    def request(self, url):
        return self.meta, {}

    def pages(self, url, metadata, where):
        self.queries.append((url, where))
        if url == "ports":
            return [(port_attributes(self.config["ports"][0]), {})]
        content = json.dumps(
            {"features": [{"attributes": a} for a in self.rows]}
        ).encode()
        sha = pw.digest(content)
        relative = "data/raw/portwatch/payloads/" + sha + ".json"
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        receipt = dict(
            raw_path=relative,
            raw_sha256=sha,
            source_url="https://example.test/query",
            retrieved_at=self.captured,
        )
        self.receipts.append(receipt)
        return [(a, receipt) for a in self.rows]


class PortWatchRegressionTests(unittest.TestCase):
    def setUp(self):
        access = patch(
            "backend.collectors.monitoring.provider_state.portwatch_access",
            return_value=None,
        )
        access.start()
        self.addCleanup(access.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = json.loads((ROOT / "config/portwatch.json").read_text())
        self.config.update(ports=self.config["ports"][:1], comparisons=[])
        self.client = CachedClient(self.root, self.config)
        clock = patch.object(pw, "utc_now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.pointer = self.root / "data/clean/portwatch/current.json"
        self.first = pw.sync(self.root, self.config, self.client)
        self.original = self.pointer.read_bytes()

    def revise_source(self):
        self.client.rows[-1]["portcalls"] += 1
        self.client.rows[-1]["portcalls_tanker"] += 1
        self.client.captured = "2026-10-01T00:00:01+00:00"

    def sync_changed(self):
        # The new capture must precede computation.
        with patch.object(pw, "utc_now", return_value="2026-10-01T00:00:02+00:00"):
            return pw.sync(self.root, self.config, self.client)

    def test_cli_log_failure_does_not_turn_success_into_failure(self):
        from backend.collectors.monitoring import collect_portwatch

        with (
            patch.object(
                collect_portwatch, "sync_from_global", return_value=self.first
            ),
            patch.object(collect_portwatch, "portwatch_access", return_value=None),
            patch.object(collect_portwatch, "ROOT", self.root),
            patch.object(collect_portwatch, "load_json", return_value=self.config),
            patch.object(
                collect_portwatch,
                "append_run_log",
                side_effect=OSError("log unavailable"),
            ),
            patch("builtins.print"),
        ):
            self.assertEqual(collect_portwatch.main([]), 0)

    def test_no_change_keeps_pointer_features_and_disk_generation(self):
        versions = self.root / "data/clean/portwatch/versions"
        before = {str(p): p.stat().st_size for p in versions.rglob("*") if p.is_file()}
        with patch.object(
            pw, "build_features", side_effect=AssertionError("must not rebuild")
        ):
            result = pw.sync(self.root, self.config, self.client)
        self.assertEqual(result, self.first)
        self.assertEqual(self.pointer.read_bytes(), self.original)
        self.assertEqual(
            before,
            {str(p): p.stat().st_size for p in versions.rglob("*") if p.is_file()},
        )
        self.assertTrue(
            all(f["path"].endswith(".csv.gz") for f in result["files"].values())
        )
        self.assertEqual(
            pw.validate_committed(self.root, self.config)[0]["status"], "PASS"
        )

    def test_health_failure_cannot_publish(self):
        self.revise_source()
        with patch.object(pw, "health", side_effect=OSError("health unavailable")):
            with self.assertRaisesRegex(OSError, "health unavailable"):
                self.sync_changed()
        self.assertEqual(self.pointer.read_bytes(), self.original)
        self.assertEqual(
            len(list((self.root / "data/clean/portwatch/versions").iterdir())), 1
        )

    def test_poll_write_failure_cannot_publish(self):
        self.revise_source()
        original_writer = pw.atomic_write_json

        def writer(body, path):
            if "/polls/" in str(path):
                raise OSError("poll unavailable")
            return original_writer(body, path)

        with patch.object(pw, "atomic_write_json", side_effect=writer):
            with self.assertRaisesRegex(OSError, "poll unavailable"):
                self.sync_changed()
        self.assertEqual(self.pointer.read_bytes(), self.original)

    def test_pointer_failure_retains_previous_data_and_success_time(self):
        old_health = json.loads((self.root / "state/portwatch_health.json").read_text())
        self.revise_source()
        original_writer = pw.atomic_write_json

        def writer(body, path):
            if path == self.pointer:
                raise OSError("pointer unavailable")
            return original_writer(body, path)

        with patch.object(pw, "atomic_write_json", side_effect=writer):
            with self.assertRaisesRegex(OSError, "pointer unavailable"):
                self.sync_changed()
        self.assertEqual(self.pointer.read_bytes(), self.original)
        health = json.loads((self.root / "state/portwatch_health.json").read_text())
        self.assertEqual(health["poll_status"], "failed")
        self.assertEqual(health["last_success_at"], old_health["last_success_at"])

    def test_stale_sync_fails_before_feature_build_or_publication(self):
        with (
            patch.object(pw, "utc_now", return_value="2026-11-01T00:00:00+00:00"),
            patch.object(
                pw,
                "build_features",
                side_effect=AssertionError("must not build stale features"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "Stale"):
                pw.sync(self.root, self.config, self.client)
        self.assertEqual(self.pointer.read_bytes(), self.original)

    def test_mapping_change_reconciles_all_dates_and_preserves_old_vintages(self):
        self.config["ports"][0]["region_id"] = "corrected_red_sea"
        self.config["revision_days"] = 1
        self.client.queries.clear()
        result = pw.sync(self.root, self.config, self.client)
        _, ledger = pw.read_generation(self.root)
        self.assertEqual(len(ledger), 2 * 21 * len(self.client.rows))
        self.assertNotIn("date >=", self.client.queries[-1][1])
        daily = pd.read_csv(self.root / result["files"]["port_activity_daily"]["path"])
        self.assertEqual(set(daily.region_id), {"corrected_red_sea"})
        self.assertEqual(ledger[0]["region_id"], "saudi_red_sea")
        pw.validate_committed(self.root, self.config)

    def test_ledger_value_must_match_archived_observation(self):
        _, ledger = pw.read_generation(self.root)
        ledger[0]["value"] = "999999"
        with self.assertRaisesRegex(ValueError, "raw source"):
            pw.validate_ledger(self.root, ledger)

    def replace_table(self, manifest, name, mutate):
        entry = manifest["files"][name]
        path = self.root / entry["path"]
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        frame = mutate(frame)
        frame.to_csv(path, index=False, compression="gzip")
        entry["sha256"] = pw.digest(path.read_bytes())
        pw.atomic_write_json(manifest, self.pointer)

    def test_rehashed_corrupt_outputs_still_fail_semantic_validation(self):
        mutations = {
            "port_activity_daily": lambda f: f.assign(value="999999"),
            "port_activity_features_daily": lambda f: f.assign(value_1d="999999"),
            "port_coverage": lambda f: f.assign(missing_days="900"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                manifest = copy.deepcopy(self.first)
                entry = manifest["files"][name]
                path = self.root / entry["path"]
                saved = path.read_bytes()
                try:
                    self.replace_table(manifest, name, mutate)
                    with self.assertRaises(ValueError):
                        pw.validate_committed(self.root, self.config)
                finally:
                    path.write_bytes(saved)
                    self.pointer.write_bytes(self.original)

    def test_builder_bug_rejected_before_publication(self):
        self.revise_source()
        real = pw.build_features

        def faulty(*args):
            features, comparisons = real(*args)
            features["value_1d"] = 999999
            return features, comparisons

        with patch.object(pw, "build_features", side_effect=faulty):
            with self.assertRaisesRegex(ValueError, "Features"):
                self.sync_changed()
        self.assertEqual(self.pointer.read_bytes(), self.original)

    def test_independent_formula_checks_with_varying_and_missing_values(self):
        rng = np.random.default_rng(17)
        rows = []
        for pid in ("port570", "port1091"):
            for i, value in enumerate(rng.integers(0, 100, 430)):
                rows.append(
                    dict(
                        port_id=pid,
                        source_field="portcalls_tanker",
                        date=(date(2024, 1, 1) + timedelta(days=i)).isoformat(),
                        value="" if i in (5, 99, 219) else str(value),
                    )
                )
        config = {
            "comparisons": [
                {"name": "test", "left": ["port570"], "right": ["port1091"]}
            ]
        }
        features, comparisons = pw.build_features(rows, config, NOW)
        expected = expected_features(rows, NOW)
        same_frame(
            features,
            expected,
            "Features",
            ["port_id", "source_field", "date"],
            list(expected.select_dtypes(include="number").columns),
        )
        from backend.collectors.monitoring.portwatch_validation import (
            expected_comparisons,
        )

        same_frame(
            comparisons,
            expected_comparisons(rows, config, NOW),
            "Comparisons",
            ["comparison", "source_field", "date"],
            ["left_value", "right_value", "difference", "ratio"],
        )
        comparisons.loc[0, "ratio"] = 999999
        with self.assertRaisesRegex(ValueError, "ratio"):
            same_frame(
                comparisons,
                expected_comparisons(rows, config, NOW),
                "Comparisons",
                ["comparison", "source_field", "date"],
                ["left_value", "right_value", "difference", "ratio"],
            )


if __name__ == "__main__":
    unittest.main()

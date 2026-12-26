"""Saudi PortWatch ledger derived from the committed global PortWatch generation (no second fetch)."""

import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.collectors.monitoring import portwatch as pw
from backend.collectors.monitoring import portwatch_global as g
from backend.common.common import ROOT
from tests.test_portwatch_global import END, FakeArcGIS, synthetic_config

DAILY = "83b1bbc7b3354c5fb1f40673bb8f852e"


def saudi_config():
    return {
        "daily_item_id": DAILY,
        "ports_item_id": "acc668d199d1472abaaf2467133d4ca4",
        "revision_days": 90,
        "freshness_days": 14,
        "ports": [
            {
                "port_id": "port1091",
                "port_name": "Ras Tanura",
                "iso3": "SAU",
                "region_id": "saudi_gulf",
            },
            {
                "port_id": "port526",
                "port_name": "Juaymah",
                "iso3": "SAU",
                "region_id": "saudi_gulf",
            },
        ],
        "comparisons": [
            {
                "name": "ras_tanura_vs_juaymah",
                "left": ["port1091"],
                "right": ["port526"],
            }
        ],
    }


# CPU-bound (~35-95 s alone at load average 90): beyond the default 120 s under a loaded parallel run.
@pytest.mark.timeout(300)
class DerivedPortWatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/portwatch_usage.json").write_text(
            json.dumps(
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "permission_reference": "OFFLINE TEST ONLY",
                    "decided_on": "2026-10-10",
                }
            )
        )
        shutil.copy(ROOT / "config/countries.json", self.root / "config/countries.json")
        # Exercise the 90-day baseline without the global tests’ full history fixture.
        self.api = FakeArcGIS(days=100)
        self.config = saudi_config()
        self.pointer = self.root / "data/clean/portwatch/current.json"
        # Derivation must never construct the network client.
        no_client = patch.object(
            pw, "Client", side_effect=AssertionError("derived mode must not fetch")
        )
        no_client.start()
        self.addCleanup(no_client.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def sync_global(self):
        with patch("builtins.print"):
            return g.sync(
                self.root,
                synthetic_config(),
                client=g.GlobalClient(self.root, fetch=self.api),
            )

    def derive(self, config=None):
        with patch("builtins.print"):
            return pw.sync_from_global(self.root, config or self.config)

    def ledger(self):
        return pw.read_generation(self.root)[1]

    def test_derives_validated_generation_citing_global_payloads(self):
        self.sync_global()
        path = self.root / "config/portwatch_usage.json"
        grant = json.loads(path.read_text())
        grant["basis"] = "history_only"
        path.write_text(json.dumps(grant))
        calls = len(self.api.calls)
        manifest = self.derive()
        self.assertEqual(len(self.api.calls), calls)
        self.assertEqual(manifest["derived_from"]["source"], "portwatch_global")
        ledger = self.ledger()
        self.assertTrue(ledger)
        self.assertTrue(
            all(r["raw_path"].startswith("data/raw/portwatch_global/") for r in ledger)
        )
        self.assertEqual({r["port_id"] for r in ledger}, {"port1091", "port526"})
        self.assertTrue(
            all(
                c["last_date"] == END.isoformat() for c in manifest["coverage"].values()
            )
        )
        pw.validate_committed(self.root, self.config)
        global_rows = g.read_ledger(self.root, g.read_manifest(self.root), "ports")
        source = global_rows[
            (global_rows["entity_id"] == "port526")
            & (global_rows["date"] == END.isoformat())
        ].iloc[-1]
        derived = next(
            r
            for r in ledger
            if r["record_id"] == f"portwatch:port526:{END.isoformat()}:export_tanker"
        )
        self.assertEqual(float(derived["value"]), source["export_tanker"])
        self.assertEqual(derived["available_at"], source["available_at"])
        health = json.loads((self.root / "state/portwatch_health.json").read_text())
        self.assertEqual(health["poll_status"], "ok")
        self.assertIn("derived from portwatch_global", health["detail"])

    def test_rerun_without_new_global_revisions_keeps_generation(self):
        self.sync_global()
        self.derive()
        before = self.pointer.read_bytes()
        with patch.object(
            pw, "build_features", side_effect=AssertionError("must not rebuild")
        ):
            self.derive()
        self.assertEqual(self.pointer.read_bytes(), before)

    def test_global_revision_extends_existing_revision_chain(self):
        self.sync_global()
        self.derive()
        before = self.ledger()
        target = next(
            r
            for r in self.api.rows[DAILY]
            if r["portid"] == "port526" and r["date"] == END.isoformat()
        )
        target["export_tanker"] += 1000
        target["export"] += 1000
        self.api.edit(DAILY)
        self.sync_global()
        self.derive()
        added = self.ledger()[len(before) :]
        self.assertEqual(
            {r["source_field"] for r in added}, {"export_tanker", "export"}
        )
        prior = {r["record_id"]: r for r in before}
        for r in added:
            self.assertEqual(r["revision_status"], "revised")
            self.assertEqual(
                r["supersedes_revision_id"], prior[r["record_id"]]["revision_id"]
            )
        pw.validate_committed(self.root, self.config)

    def test_global_withdrawal_is_refused_and_keeps_published_generation(self):
        self.sync_global()
        self.derive()
        before = self.pointer.read_bytes()
        dropped = (END - timedelta(days=3)).isoformat()
        self.api.rows[DAILY] = [
            r
            for r in self.api.rows[DAILY]
            if not (r["portid"] == "port1091" and r["date"] == dropped)
        ]
        self.api.edit(DAILY)
        self.sync_global()
        with self.assertRaisesRegex(ValueError, "disappeared"):
            self.derive()
        self.assertEqual(self.pointer.read_bytes(), before)
        self.assertEqual(
            json.loads((self.root / "state/portwatch_health.json").read_text())[
                "poll_status"
            ],
            "failed",
        )

    def test_restored_day_after_global_withdrawal_recovers(self):
        self.sync_global()
        self.derive()
        dropped = (END - timedelta(days=3)).isoformat()
        rows = self.api.rows[DAILY]
        self.api.rows[DAILY] = [
            r for r in rows if not (r["portid"] == "port1091" and r["date"] == dropped)
        ]
        self.api.edit(DAILY)
        self.sync_global()
        self.api.rows[DAILY] = rows  # PortWatch republishes the day
        self.api.edit(DAILY)
        self.sync_global()
        self.derive()
        pw.validate_committed(self.root, self.config)

    def test_port_missing_from_global_configuration_fails_clearly(self):
        self.sync_global()
        config = saudi_config()
        config["ports"].append(
            {
                "port_id": "port570",
                "port_name": "Yanbu (King Fahd Port)",
                "iso3": "SAU",
                "region_id": "saudi_red_sea",
            }
        )
        with self.assertRaisesRegex(ValueError, "does not cover port570"):
            self.derive(config)


if __name__ == "__main__":
    unittest.main()

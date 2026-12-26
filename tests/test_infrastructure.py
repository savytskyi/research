import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from backend.collectors.monitoring.infrastructure import (
    signal,
    decide,
    official_status,
    vintage,
    evaluate,
)

CONFIG = json.loads(
    (Path(__file__).parents[1] / "config/infrastructure_rules.json").read_text()
)
CUTOFF = datetime(2026, 9, 30, 23, 59, tzinfo=timezone.utc)


def series(current=10, prior=10, unit="calls"):
    rows = []
    for ago in range(1, 71):
        day = (CUTOFF - timedelta(days=ago)).date().isoformat()
        rows.append(
            dict(
                record_id=str(ago),
                revision_id="r" + str(ago),
                observation_date=day,
                available_at=day + "T23:59:00Z",
                value=current if ago <= 7 else prior if ago <= 14 else 10,
                unit=unit,
            )
        )
    return rows


def official(status="unknown"):
    return dict(status=status, fresh=True)


class InfrastructureTests(unittest.TestCase):
    def physical(self, value=10, prior=10):
        return signal(series(value, prior), CUTOFF, CONFIG)

    def test_eight_documented_scenarios(self):
        normal, zero, reduced = self.physical(), self.physical(0), self.physical(4)
        renewed = self.physical(10, 0)
        missing = signal([], CUTOFF, CONFIG)
        stale = signal(series(), CUTOFF + timedelta(days=30), CONFIG)
        cases = [
            (
                "shutdown_no_activity",
                official("shutdown"),
                zero,
                zero,
                "likely_offline",
            ),
            (
                "shutdown_renewed_tankers",
                official("shutdown"),
                normal,
                renewed,
                "conflicting_evidence",
            ),
            (
                "no_update_strong_restart",
                official(),
                renewed,
                normal,
                "testing_or_restarting",
            ),
            (
                "portwatch_gfw_conflict",
                official(),
                zero,
                normal,
                "conflicting_evidence",
            ),
            ("stale_gfw", official(), normal, stale, "unknown"),
            ("missing_satellite", official(), normal, normal, "likely_operating"),
            ("all_missing", official(), missing, missing, "unknown"),
            (
                "reduced_baseline",
                official(),
                reduced,
                reduced,
                "likely_operating_reduced",
            ),
        ]
        for name, o, p, t, want in cases:
            with self.subTest(name=name):
                self.assertEqual(decide(o, p, t)[0], want)

    def test_availability_before_revision_selection(self):
        rows = series()
        revised = dict(
            rows[0], revision_id="future", value=0, available_at="2026-10-05T00:00:00Z"
        )
        self.assertEqual(vintage(rows + [revised], CUTOFF), rows)
        missing = dict(
            rows[0], revision_id="missing", value="", available_at=CUTOFF.isoformat()
        )
        self.assertEqual(vintage(rows + [missing], CUTOFF)[0]["value"], "")

    def test_baseline_and_units(self):
        self.assertEqual(
            signal(series()[:10], CUTOFF, CONFIG)["state"], "insufficient_history"
        )
        rows = series()
        rows[0]["unit"] = "tons"
        with self.assertRaisesRegex(ValueError, "Mixed units"):
            signal(rows, CUTOFF, CONFIG)
        self.assertEqual(
            signal([dict(r, value=0) for r in series()], CUTOFF, CONFIG)["state"],
            "insufficient_history",
        )

    def test_future_observation_and_missing_not_zero(self):
        future = dict(series()[0], observation_date="2026-10-01")
        self.assertEqual(signal([future], CUTOFF, CONFIG)["state"], "missing")
        self.assertEqual(
            signal([dict(r, value="") for r in series()], CUTOFF, CONFIG)["state"],
            "missing",
        )

    def test_official_exact_patterns_abstain(self):
        row = dict(
            revision_id="claim",
            publication_date="2026-09-29",
            available_at="2026-09-29T12:00:00Z",
        )
        for text, want in [
            ("The East-West Pipeline is shut down.", "shutdown"),
            ("Petroline is operational.", "operational"),
            ("Petroline is operating at reduced capacity.", "partial/reduced"),
            ("Petroline is not shut down.", "unknown"),
            ("Petroline will be shut down.", "unknown"),
        ]:
            self.assertEqual(
                official_status([dict(row, claim_text=text)], CUTOFF, CONFIG)["status"],
                want,
            )

    def test_empty_full_evaluation_reproducible(self):
        inputs = dict(official=[], ports=[], vessels=[], satellites=[])
        r = evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)
        self.assertEqual(r, evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF))
        self.assertEqual(
            (r["inferred_status"], r["confidence"], r["evidence_count"]),
            ("unknown", "low", 0),
        )
        self.assertEqual(r["satellite_signal"]["state"], "missing")

    def test_source_adapters_and_satellite_no_vote(self):
        ports = [
            dict(r, port_id="port570", metric="portcalls", vessel_category="tanker")
            for r in series()
        ]
        vessels = []
        for r in series():
            # Ten confirmed tanker visits per observed day.
            for i in range(10):
                vessels.append(
                    dict(
                        record_id=r["record_id"] + ":" + str(i),
                        revision_id=r["revision_id"] + ":" + str(i),
                        zone_id="yanbu_crude_terminal",
                        zone_sha256=CONFIG["assets"][0]["gfw_zone_sha256"],
                        product="port_visits",
                        vessel_type="tanker",
                        vessel_id=str(i),
                        vessel_subtype="",
                        confidence="4",
                        observation_date=r["observation_date"],
                        observation_end_at=r["observation_date"] + "T20:00:00Z",
                        available_at=r["available_at"],
                        retrieved_at=r["available_at"],
                        dataset="test",
                    )
                )
        inputs = dict(official=[], ports=ports, vessels=vessels, satellites=[])
        result = evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)
        self.assertEqual(result["inferred_status"], "likely_operating")
        self.assertEqual(result["confidence"], "medium")
        self.assertEqual(result["satellite_signal"]["state"], "missing")
        future = dict(
            vessels[0], revision_id="future", available_at="2027-01-01T00:00:00Z"
        )
        inputs["vessels"].append(future)
        self.assertEqual(evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF), result)

    def test_corrected_satellite_footprint_excluded_after_vintage_selection(self):
        asset = CONFIG["assets"][0]
        row = dict(
            record_id="scene-roi",
            revision_id="original",
            roi_id=asset["roi_ids"][0],
            acquisition_at="2026-09-29T12:00:00Z",
            available_at="2026-09-29T13:00:00Z",
            processing_status="metadata_recorded",
        )
        correction = dict(
            row,
            revision_id="correction",
            available_at="2026-09-30T13:00:00Z",
            processing_status="outside_roi",
        )
        inputs = dict(official=[], ports=[], vessels=[], satellites=[row, correction])
        before = evaluate(inputs, asset, CONFIG, CUTOFF - timedelta(days=1))
        after = evaluate(inputs, asset, CONFIG, CUTOFF)
        self.assertEqual(before["satellite_signal"]["state"], "metadata_only")
        self.assertEqual(after["satellite_signal"]["state"], "missing")
        self.assertNotIn("original", after["evidence_revision_ids_json"])
        self.assertEqual(before["satellite_signal"]["evidence"], ["original"])

    def test_daily_retention_and_schema(self):
        import tempfile
        from backend.collectors.monitoring.infrastructure import write_outputs
        from backend.storage.path_io import read_dataset_csv
        from backend.collectors.monitoring.schemas import SCHEMAS

        inputs = dict(official=[], ports=[], vessels=[], satellites=[])
        first = evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)
        second = evaluate(
            inputs, CONFIG["assets"][0], CONFIG, CUTOFF + timedelta(days=1)
        )
        self.assertEqual(set(first), set(SCHEMAS["infrastructure_status_daily"]))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_outputs(root, [first])
            write_outputs(root, [second])
            write_outputs(root, [first])
            rows = read_dataset_csv(
                root / "data/derived/infrastructure_status_daily.csv"
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual(
                len(
                    list(
                        (root / "data/derived/infrastructure_status_versions").glob(
                            "*.json"
                        )
                    )
                ),
                2,
            )

    def test_official_future_publication_and_withdrawal(self):
        article = dict(
            record_id="article",
            revision_id="article-v1",
            available_at="2026-09-29T12:00:00Z",
        )
        claim = dict(
            record_id="claim",
            revision_id="claim-v1",
            publication_revision_id="article-v1",
            asset_id=CONFIG["assets"][0]["id"],
            claim_text="Petroline is shut down.",
            publication_date="2026-09-29",
            published_at="2026-09-29T12:00:00Z",
            available_at="2026-09-29T12:00:00Z",
        )
        inputs = dict(
            official=[dict(articles=[article], claims=[claim])],
            ports=[],
            vessels=[],
            satellites=[],
        )
        self.assertEqual(
            evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)["official_status"],
            "shutdown",
        )
        inputs["official"][0]["articles"].append(
            dict(article, revision_id="article-v2", available_at=CUTOFF.isoformat())
        )
        self.assertEqual(
            evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)["official_status"],
            "unknown",
        )
        inputs["official"][0]["articles"] = [article]
        claim["published_at"] = "2026-09-30T23:59:59Z"
        self.assertEqual(
            evaluate(inputs, CONFIG["assets"][0], CONFIG, CUTOFF)["official_status"],
            "unknown",
        )


if __name__ == "__main__":
    unittest.main()

"""Regression checks for the v1 audit; no network or production output writes."""

import copy
import multiprocessing
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from backend.storage.path_io import read_data_bytes, read_dataset_csv
from backend.collectors.monitoring.infrastructure import (
    evaluate,
    signal,
    decide,
    official_status,
    load_inputs,
    write_outputs,
    validate_config,
)
from tests.test_infrastructure import CONFIG, CUTOFF, series, official

ASSET = CONFIG["assets"][0]


def inputs(
    port_value=10, tanker_value=10, prior=10, claim_text=None, claim_date="2026-09-29"
):
    ports = (
        [
            dict(
                r,
                port_id=ASSET["port_id"],
                metric="portcalls",
                vessel_category="tanker",
            )
            for r in series(port_value, prior)
        ]
        if port_value is not None
        else []
    )
    vessels = []
    for r in series():
        count = tanker_value if int(r["record_id"]) <= 7 else 10
        for i in range(count or 0):
            vessels.append(
                dict(
                    record_id=r["record_id"] + ":" + str(i),
                    revision_id=r["revision_id"] + ":" + str(i),
                    zone_id=ASSET["zone_id"],
                    zone_sha256=ASSET["gfw_zone_sha256"],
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
    if tanker_value is None:
        vessels = []
    snapshots = []
    if claim_text:
        at = claim_date + "T12:00:00Z"
        article = dict(record_id="article", revision_id="article:1", available_at=at)
        claim = dict(
            record_id="claim",
            revision_id="claim:1",
            publication_revision_id="article:1",
            asset_id=ASSET["id"],
            claim_text=claim_text,
            publication_date=claim_date,
            available_at=at,
        )
        snapshots = [dict(articles=[article], claims=[claim])]
    return dict(ports=ports, vessels=vessels, official=snapshots, satellites=[])


def evaluate_case(data):
    return evaluate(data, ASSET, CONFIG, CUTOFF)


def concurrent_writer(root, result, barrier):
    barrier.wait(timeout=10)
    write_outputs(Path(root), [result])


class InfrastructureRegressionTests(unittest.TestCase):
    def test_source_adapter_scenarios(self):
        cases = [
            (
                "shutdown_inactivity",
                inputs(0, None, claim_text="Petroline is shut down."),
                "likely_offline",
            ),
            (
                "shutdown_renewed",
                inputs(10, 10, prior=0, claim_text="Petroline is shut down."),
                "conflicting_evidence",
            ),
            ("restart", inputs(10, 10, prior=0), "testing_or_restarting"),
            ("physical_conflict", inputs(0, 10), "conflicting_evidence"),
            ("satellite_missing", inputs(), "likely_operating"),
            ("all_missing", inputs(None, None), "unknown"),
            ("reduced", inputs(4, 4), "likely_operating_reduced"),
        ]
        for name, data, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(evaluate_case(data)["inferred_status"], expected)
        data = inputs()
        for r in data["vessels"]:
            day = (
                (CUTOFF.fromisoformat(r["observation_date"]) - timedelta(days=30))
                .date()
                .isoformat()
            )
            r.update(
                observation_date=day,
                observation_end_at=day + "T20:00:00Z",
                available_at=day + "T23:59:00Z",
                retrieved_at=day + "T23:59:00Z",
            )
        result = evaluate_case(data)
        self.assertEqual(result["tanker_signal"]["state"], "stale")
        self.assertEqual(result["inferred_status"], "unknown")

    def test_only_fresh_days_enter_current_window(self):
        rows = series(0)
        for r in rows:
            day = (
                (CUTOFF.fromisoformat(r["observation_date"]) - timedelta(days=13))
                .date()
                .isoformat()
            )
            r.update(observation_date=day, available_at=day + "T23:59:00Z")
        result = signal(rows, CUTOFF, CONFIG)
        self.assertEqual(result["state"], "insufficient_history")
        self.assertEqual(result["current_days"], 1)
        self.assertEqual(result["current_evidence"], ["r1"])
        self.assertNotIn("r2", result["evidence"])

    def test_nonoverlapping_windows_cannot_disagree(self):
        normal = signal(series(), CUTOFF, CONFIG)
        old = signal(series(0), CUTOFF, CONFIG)
        old.update(
            window_start="2026-09-09",
            window_end="2026-09-15",
            current_dates=["2026-09-" + str(d) for d in range(9, 16)],
        )
        self.assertEqual(
            decide(official(), normal, old),
            ("unknown", "physical_windows_not_comparable"),
        )

    def test_alignment_uses_same_window_and_enough_common_days(self):
        data = inputs()
        # GFW latest observation is two days earlier than PortWatch.
        data["vessels"] = [
            r for r in data["vessels"] if r["observation_date"] <= "2026-09-27"
        ]
        result = evaluate_case(data)
        self.assertEqual(result["port_signal"]["window_end"], "2026-09-27")
        self.assertEqual(
            result["port_signal"]["window_end"], result["tanker_signal"]["window_end"]
        )
        self.assertEqual(result["inferred_status"], "likely_operating")
        normal = signal(series(), CUTOFF, CONFIG)
        other = dict(normal, current_dates=normal["current_dates"][:2])
        self.assertEqual(
            decide(official(), normal, other)[1], "physical_windows_not_comparable"
        )

    def test_missing_gfw_days_never_become_zero(self):
        data = inputs(0, 0)
        result = evaluate_case(data)
        self.assertNotEqual(result["tanker_signal"]["state"], "inactive")
        self.assertNotEqual(result["inferred_status"], "likely_offline")
        self.assertFalse(result["tanker_signal"].get("renewed", False))

    def coverage(self, queried_at, end_offset=3):
        return [
            dict(
                zone_id=ASSET["zone_id"],
                zone_sha256=ASSET["gfw_zone_sha256"],
                product="port_visits",
                start=(CUTOFF - timedelta(days=80)).date().isoformat(),
                end=(CUTOFF + timedelta(days=end_offset)).date().isoformat(),
                queried_at=queried_at,
            )
        ]

    def test_queried_days_without_arrivals_are_observed_zeros(self):
        data = dict(
            inputs(10, 0), vessel_coverage=self.coverage("2026-09-30T12:00:00Z")
        )
        result = evaluate_case(data)
        self.assertEqual(result["tanker_signal"]["state"], "inactive")
        self.assertEqual(result["tanker_signal"]["current_mean"], 0)
        self.assertIn("observed zero", result["tanker_signal"]["coverage_policy"])

    def test_halt_on_both_proxies_is_likely_offline(self):
        data = dict(inputs(0, 0), vessel_coverage=self.coverage("2026-09-30T12:00:00Z"))
        self.assertEqual(evaluate_case(data)["inferred_status"], "likely_offline")

    def test_ais_only_inactivity_is_unconfirmed_low_confidence(self):
        # PortWatch and GFW are both AIS: their joint silence (suspected Yanbu AIS gap) is never a confirmed shutdown.
        result = evaluate_case(
            dict(inputs(0, 0), vessel_coverage=self.coverage("2026-09-30T12:00:00Z"))
        )
        self.assertEqual(
            (result["inferred_status"], result["confidence"]), ("likely_offline", "low")
        )
        self.assertIn("ais_only_unconfirmed", result["rules_triggered"])
        self.assertIn("AIS coverage gap is not ruled out", result["confidence_reason"])
        # A fresh official shutdown is independent evidence: not tagged AIS-only.
        official = evaluate_case(
            dict(
                inputs(0, 0, claim_text="Petroline is shut down."),
                vessel_coverage=self.coverage("2026-09-30T12:00:00Z"),
            )
        )
        self.assertEqual(official["inferred_status"], "likely_offline")
        self.assertNotIn("ais_only_unconfirmed", official["rules_triggered"])

    def test_query_made_after_cutoff_cannot_supply_zeros(self):
        data = dict(
            inputs(10, 0), vessel_coverage=self.coverage("2026-10-01T00:00:00Z")
        )
        result = evaluate_case(data)
        self.assertNotEqual(result["tanker_signal"]["state"], "inactive")
        self.assertIn("no inferred zeros", result["tanker_signal"]["coverage_policy"])

    def test_unsettled_days_at_query_end_stay_unknown(self):
        # Query ended at the cutoff: the last arrival_settle_days are not observed.
        data = dict(
            inputs(10, 10),
            vessel_coverage=self.coverage("2026-09-30T12:00:00Z", end_offset=0),
        )
        dates = evaluate_case(data)["tanker_signal"]["current_dates"]
        settle = CONFIG["arrival_settle_days"]
        self.assertLess(
            max(dates), (CUTOFF - timedelta(days=settle)).date().isoformat()
        )

    def test_legacy_gfw_manifest_seeds_coverage_at_its_computed_time(self):
        from backend.collectors.monitoring.gfw import coverage_log
        from backend.collectors.monitoring.official_store import digest

        zone = {"id": "z", "geometry": "g"}
        manifest = dict(
            computed_at="2026-09-01T00:00:00Z",
            zones=[zone],
            watermarks={
                "s": dict(
                    zone_id="z",
                    product="port_visits",
                    start="2026-07-01",
                    end="2026-08-28",
                )
            },
        )
        self.assertEqual(
            coverage_log(manifest),
            [
                dict(
                    zone_id="z",
                    zone_sha256=digest(zone),
                    product="port_visits",
                    start="2026-07-01",
                    end="2026-08-28",
                    queried_at="2026-09-01T00:00:00Z",
                )
            ],
        )
        self.assertEqual(coverage_log(dict(manifest, coverage_log=[])), [])

    def test_later_nonstatus_mention_preserves_assertion(self):
        data = inputs(claim_text="Petroline is shut down.", claim_date="2026-09-28")
        snapshot = data["official"][0]
        snapshot["articles"].append(
            dict(
                record_id="new",
                revision_id="new:1",
                available_at="2026-09-29T12:00:00Z",
            )
        )
        snapshot["claims"].append(
            dict(
                snapshot["claims"][0],
                revision_id="new-claim",
                publication_revision_id="new:1",
                publication_date="2026-09-29",
                available_at="2026-09-29T12:00:00Z",
                claim_text="Petroline has substantial capacity.",
            )
        )
        result = evaluate_case(data)
        self.assertEqual(result["official_status"], "shutdown")
        self.assertEqual(result["official_status_date"], "2026-09-28")
        self.assertEqual(
            result["official_signal"]["unrecognized_evidence"], ["new-claim"]
        )
        self.assertNotIn("new-claim", result["conflicting_evidence"])

    def test_missing_availability_is_explicit_exclusion(self):
        data = inputs(claim_text="Petroline is shut down.")
        data["official"][0]["claims"][0].pop("available_at")
        result = evaluate_case(data)
        self.assertEqual(result["official_status"], "unknown")
        self.assertEqual(
            result["official_signal"]["excluded_evidence"],
            [dict(revision_id="claim:1", reason="missing_availability")],
        )

    def test_evidence_roles_follow_winning_rule(self):
        result = evaluate_case(inputs(0, None, claim_text="Petroline is shut down."))
        self.assertIn("claim:1", result["supporting_evidence"])
        result = evaluate_case(
            inputs(0, 10, claim_text="Petroline is shut down.", claim_date="2026-08-01")
        )
        self.assertNotIn("claim:1", result["conflicting_evidence"])
        self.assertIn("claim:1", result["evidence_revision_ids_json"])
        data = inputs(claim_text="Petroline is shut down.")
        c = data["official"][0]["claims"][0]
        data["official"][0]["claims"].append(
            dict(c, revision_id="claim:2", claim_text="Petroline is operational.")
        )
        result = evaluate_case(data)
        self.assertEqual(result["conflicting_evidence"], ["claim:1", "claim:2"])
        self.assertEqual(
            result["confidence"], "low"
        )  # Unused physical inputs cannot increase confidence.

    def test_past_tense_and_undated_claims_do_not_establish_status(self):
        result = evaluate_case(inputs(claim_text="Petroline was shut down."))
        self.assertEqual(result["official_status"], "unknown")
        data = inputs(claim_text="Petroline is shut down.")
        data["official"][0]["claims"][0].pop("publication_date")
        self.assertEqual(evaluate_case(data)["official_status"], "unknown")

    def test_publication_timestamps_are_ordered_in_utc(self):
        common = dict(available_at="2026-09-29T20:00:00Z")
        rows = [
            dict(
                common,
                revision_id="a",
                published_at="2026-09-29T11:00:00+03:00",
                claim_text="Petroline is shut down.",
            ),
            dict(
                common,
                revision_id="b",
                published_at="2026-09-29T09:00:00Z",
                claim_text="Petroline is operational.",
            ),
        ]
        self.assertEqual(official_status(rows, CUTOFF, CONFIG)["status"], "operational")
        rows[0].pop("published_at")
        rows[0]["publication_date"] = "2026-09-29"
        self.assertTrue(official_status(rows, CUTOFF, CONFIG)["contradictory"])

    def test_new_asset_subject_is_configurable(self):
        config = copy.deepcopy(CONFIG)
        asset = config["assets"][0]
        asset.update(
            id="another_asset",
            name="Another asset",
            official_subject_pattern=r"(?:the\s+)?Example Pipeline",
        )
        data = inputs(claim_text="The Example Pipeline is operational.")
        data["official"][0]["claims"][0]["asset_id"] = asset["id"]
        self.assertEqual(
            evaluate(data, asset, config, CUTOFF)["official_status"], "operational"
        )

    def test_current_manifest_geometry_cannot_change_historical_result(self):
        data = inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch(
                    "backend.collectors.monitoring.infrastructure.read_snapshot",
                    return_value=dict(articles=[], claims=[]),
                ),
                patch(
                    "backend.collectors.monitoring.infrastructure.read_ports",
                    return_value=(None, data["ports"]),
                ),
            ):
                results = []
                for zones in ([], [dict(id="new_future_zone")]):
                    with patch(
                        "backend.collectors.monitoring.infrastructure.read_vessels",
                        return_value=({"zones": zones}, data["vessels"]),
                    ):
                        results.append(evaluate_case(load_inputs(root)))
                self.assertEqual(results[0], results[1])
                self.assertEqual(results[0]["inferred_status"], "likely_operating")
        data["vessels"] += [
            dict(
                r,
                record_id="other:" + r["record_id"],
                revision_id="other:" + r["revision_id"],
                zone_sha256="0" * 64,
            )
            for r in data["vessels"]
        ]
        self.assertEqual(evaluate_case(data), results[0])

    def test_invalid_config_is_rejected(self):
        for changes in [
            dict(version="v1"),
            dict(window_days=0),
            dict(normal_ratio=float("nan")),
            dict(minimum_current_days=8),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_config(dict(CONFIG, **changes))

    def test_snapshot_failure_preserves_previous_csv(self):
        first = evaluate_case(inputs(None, None))
        second = evaluate(inputs(None, None), ASSET, CONFIG, CUTOFF + timedelta(days=1))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_outputs(root, [first])
            path = root / "data/derived/infrastructure_status_daily.csv"
            previous = read_data_bytes(path)
            with patch(
                "backend.collectors.monitoring.infrastructure.atomic_write_json",
                side_effect=OSError("disk failure"),
            ):
                with self.assertRaises(OSError):
                    write_outputs(root, [second])
            self.assertEqual(read_data_bytes(path), previous)
            write_outputs(root, [second])
            for row in read_dataset_csv(path).to_dict("records"):
                self.assertTrue(
                    (
                        root
                        / "data/derived/infrastructure_status_versions"
                        / (row["revision_id"] + ".json")
                    ).exists()
                )

    def test_concurrent_writers_preserve_both_days(self):
        ctx = multiprocessing.get_context("spawn")
        first = evaluate_case(inputs(None, None))
        second = evaluate(inputs(None, None), ASSET, CONFIG, CUTOFF + timedelta(days=1))
        with tempfile.TemporaryDirectory() as directory:
            barrier = ctx.Barrier(2)
            processes = [
                ctx.Process(target=concurrent_writer, args=(directory, r, barrier))
                for r in (first, second)
            ]
            for p in processes:
                p.start()
            for p in processes:
                p.join(timeout=20)
                if p.is_alive():
                    p.terminate()
                    p.join()
                    self.fail("Concurrent writer hung")
                self.assertEqual(p.exitcode, 0)
            self.assertEqual(
                len(
                    read_dataset_csv(
                        Path(directory) / "data/derived/infrastructure_status_daily.csv"
                    )
                ),
                2,
            )


if __name__ == "__main__":
    unittest.main()

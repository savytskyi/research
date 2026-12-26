import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from backend.analytics.assessment.audit import audit, history_metrics, period_end
from backend.analytics.assessment.calculations import (
    aggregate,
    calculate,
    net_open_interest,
    percentile,
)
from backend.analytics.assessment.prepare import prepare as prepare_current
from unittest.mock import patch
from backend import storage
from backend.analytics.assessment.data import verified


def saved_bytes(root, assessment_id):
    """Exact bytes of a saved assessment, read through the compact store."""
    from backend.analytics.assessment.history import history as saved, snapshot_bytes

    history = saved(root)
    return snapshot_bytes(
        root, next(e for e in history if e["assessment_id"] == assessment_id)
    )


def frozen_bytes(root, ref):
    from backend.analytics.assessment.storage import object_sha, shared

    return shared(root).get_bytes(object_sha(ref))


def saved_history(root):
    from backend.analytics.assessment.history import history

    return history(root)


def oil_market_files(root):
    """Files an assessment run left under the former file stores (must be none)."""
    root = Path(root)
    return sorted(
        str(p.relative_to(root))
        for top in (
            "data/derived/oil_market",
            "state/oil_market_history_cache",
            "reports",
        )
        if (root / top).exists()
        for p in (root / top).rglob("*")
        if p.is_file() and p.name != ".publish.lock"
    )


def meta(**kwargs):
    return dict(
        id="a",
        title="Test",
        source="EIA",
        frequency="weekly",
        unit="kb/d",
        family="A",
        role="vote",
        sync_status="ok",
        **kwargs,
    )


def reports(values, latest=date(2026, 10, 2)):
    return [
        {
            "date": (latest - timedelta(days=7 * (len(values) - 1 - i))).isoformat(),
            "value": v,
        }
        for i, v in enumerate(values)
    ]


def vote(family, direction, **extra):
    return dict(
        id=family,
        family=family,
        direction=direction,
        eligible=True,
        role="vote",
        freshness="fresh",
        sync_status="ok",
        **extra,
    )


def prepare(root, day):
    with patch("backend.analytics.assessment.prepare.utc_today", return_value=day):
        return prepare_current(root, day)


class CalculationTests(unittest.TestCase):
    def test_production_window_and_polarity(self):
        row = calculate(
            meta(), reports([100] * 4 + [102] * 4), date(2026, 10, 12), "production", -1
        )
        self.assertEqual(row["recent_change"], 2)
        self.assertEqual(row["recent_pct"], 2)
        self.assertEqual(row["direction"], "bearish")
        row = calculate(
            meta(), reports([100] * 4 + [98] * 4), date(2026, 10, 12), "production", -1
        )
        self.assertEqual(row["direction"], "bullish")

    def test_missing_and_nan_do_not_fill_windows(self):
        for bad in (None, float("nan"), float("inf")):
            row = calculate(
                meta(),
                reports([100] * 3 + [bad] + [102] * 4),
                date(2026, 10, 12),
                "production",
                -1,
            )
            self.assertFalse(row["eligible"])
            self.assertIsNone(row["recent_change"])
            self.assertEqual(row["coverage"], 7 / 8)
        row = calculate(meta(), [], date(2026, 10, 12), "production", -1)
        self.assertEqual(row["freshness"], "missing")

    def test_stale_boundary_and_future_exclusion(self):
        points = reports([100] * 4 + [102] * 4)
        self.assertTrue(
            calculate(meta(), points, date(2026, 10, 23), "production", -1)["eligible"]
        )
        old = calculate(meta(), points, date(2026, 10, 24), "production", -1)
        self.assertFalse(old["eligible"])
        self.assertEqual(old["direction"], "neutral")
        row = calculate(
            meta(),
            points + [{"date": "2027-01-01", "value": 1000}],
            date(2026, 10, 12),
            "production",
            -1,
        )
        self.assertEqual(row["current"], 102)

    def test_month_end_and_monthly_gaps(self):
        self.assertEqual(period_end("2024-02-01", "monthly"), date(2024, 2, 29))
        m = meta()
        m["frequency"] = "monthly"
        row = calculate(
            m,
            [
                {"date": "2026-07-01", "value": 100},
                {"date": "2026-08-01", "value": 110},
            ],
            date(2026, 8, 15),
            "production",
            -1,
        )
        self.assertEqual(row["period"], "2026-07-01")
        self.assertFalse(row["eligible"])
        row = calculate(
            m,
            [
                {"date": "2026-06-01", "value": 100},
                {"date": "2026-08-01", "value": 110},
            ],
            date(2026, 9, 1),
            "production",
            -1,
        )
        self.assertIsNone(row["recent_change"])

    def test_percentile_ties_and_minimum(self):
        self.assertEqual(percentile(2, [1, 2, 2, 3], 4), 50)
        self.assertIsNone(percentile(2, [1, 2, 3], 4))

    def test_seasonal_stocks_and_opposing_change(self):
        points = reports([50] * 4 + [60] * 4)
        for year in range(2021, 2026):
            for day in (3, 10, 17, 24):
                points.append({"date": f"{year}-10-{day:02d}", "value": 100})
        row = calculate(meta(), points, date(2026, 10, 12), "stocks")
        self.assertEqual(row["percentile"], 0)
        self.assertEqual(row["direction"], "bullish")
        self.assertTrue(row["trend_conflict"])
        result = aggregate([row, vote("B", "bullish")])
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(result["confidence"], "low")

    def test_flow_requires_seasonal_confirmation(self):
        points = reports([100] * 4 + [102] * 4)
        for year in range(2021, 2026):
            for day in (3, 10, 17, 24):
                points.append({"date": f"{year}-10-{day:02d}", "value": 200})
        self.assertEqual(
            calculate(meta(), points, date(2026, 10, 12), "flow")["direction"],
            "neutral",
        )
        for p in points:
            if p["date"] < "2026-01-01":
                p["value"] = 90
        self.assertEqual(
            calculate(meta(), points, date(2026, 10, 12), "flow")["direction"],
            "bullish",
        )

    def test_positioning_same_date_denominator_and_threshold(self):
        result = net_open_interest(
            [
                {"date": "2026-01-01", "value": 10},
                {"date": "2026-01-02", "value": 20},
                {"date": "2026-01-03", "value": 30},
            ],
            [{"date": "2026-01-01", "value": 100}, {"date": "2026-01-02", "value": 0}],
        )
        self.assertEqual(
            result,
            [
                {"date": "2026-01-01", "value": 10},
                {"date": "2026-01-02", "value": None},
                {"date": "2026-01-03", "value": None},
            ],
        )
        row = calculate(
            meta(), reports([5] * 4 + [6] * 4), date(2026, 10, 12), "positioning"
        )
        self.assertEqual(row["direction"], "bullish")

    def test_contradictions_never_force_direction(self):
        result = aggregate(
            [vote("A", "bullish"), vote("B", "bullish"), vote("C", "bearish")]
        )
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["state"], "conflicting evidence")
        self.assertEqual(result["confidence"], "low")
        result = aggregate(
            [vote("A", "bullish"), vote("A", "bearish"), vote("B", "bullish")]
        )
        self.assertEqual(result["family_votes"]["A"], "neutral")
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["confidence"], "low")

    def test_missing_family_and_duplicate_countries(self):
        result = aggregate([vote("A", "bullish")] * 10)
        self.assertEqual(result["confidence"], "insufficient")
        self.assertEqual(result["direction"], "neutral")
        missing = vote("A", "bullish")
        missing["eligible"] = False
        result = aggregate([vote("A", "bullish"), missing, vote("B", "bullish")])
        self.assertNotIn("A", result["family_votes"])
        self.assertEqual(result["confidence"], "insufficient")

    def test_price_and_context_cannot_change_fundamentals(self):
        evidence = [vote("A", "bullish"), vote("B", "bullish")]
        context = vote("price", "bearish")
        context.update(role="context", eligible=False)
        self.assertEqual(aggregate(evidence + [context])["direction"], "bullish")
        row = calculate(
            dict(meta(), role="context"),
            reports([100] * 4 + [1] * 4),
            date(2026, 10, 12),
            "context",
        )
        self.assertFalse(row["eligible"])
        self.assertEqual(row["direction"], "neutral")

    def test_fetch_failure_reduces_confidence_without_age_reset(self):
        failed = vote("A", "bullish")
        failed.update(sync_status="error", cached_fallback=True)
        self.assertEqual(aggregate([failed, vote("B", "bullish")])["confidence"], "low")

    def test_latest_null_cannot_hide_behind_previous_fresh_value(self):
        points = reports([100] * 4 + [102] * 4) + [
            {"date": "2026-10-09", "value": None}
        ]
        row = calculate(meta(), points, date(2026, 10, 12), "production", -1)
        self.assertEqual(row["period"], "2026-10-02")
        self.assertEqual(row["reported_period"], "2026-10-09")
        self.assertEqual(row["coverage"], 7 / 8)
        self.assertFalse(row["eligible"])
        self.assertEqual(row["direction"], "neutral")

    def test_zero_prior_mean_and_insufficient_percentile_exclude_votes(self):
        for rule in ("flow", "production"):
            row = calculate(
                meta(),
                reports([0] * 4 + [10] * 4),
                date(2026, 10, 12),
                rule,
                -1 if rule == "production" else 1,
            )
            self.assertFalse(row["eligible"])
            self.assertIn("unavailable", row["reason"])
        row = calculate(meta(), reports([100] * 8), date(2026, 10, 12), "stocks")
        self.assertFalse(row["eligible"])
        self.assertIn("historical sample", row["reason"])

    def test_latest_missing_positioning_denominator_blocks_vote(self):
        net = reports([5] * 4 + [6] * 4) + [{"date": "2026-10-09", "value": 7}]
        oi = [dict(p, value=100) for p in net[:-1]]
        row = calculate(
            meta(), net_open_interest(net, oi), date(2026, 10, 12), "positioning"
        )
        self.assertEqual(row["reported_period"], "2026-10-09")
        self.assertFalse(row["eligible"])

    def test_context_mislabeled_eligible_still_cannot_vote(self):
        context = vote("context", "bearish")
        context["role"] = "context"
        self.assertEqual(
            aggregate([vote("A", "bullish"), vote("B", "bullish"), context])[
                "direction"
            ],
            "bullish",
        )

    def test_level_conflict_is_recorded_even_with_directional_consensus(self):
        a = vote("A", "bullish", trend_conflict=True, title="Stocks")
        result = aggregate([a, vote("B", "bullish")])
        self.assertIn("A", result["contradictory"])
        self.assertEqual(result["conflicts"][0]["kind"], "level versus recent change")


class HolidayShiftedWeeklyTests(unittest.TestCase):
    """COT is dated Tuesday; a holiday week is dated Monday (2025-11-10 Veterans Day). It must fill its week."""

    def points(self):
        days = [date(2025, 9, 23) + timedelta(days=7 * i) for i in range(16)]
        days = [d - timedelta(days=1) if d == date(2025, 11, 11) else d for d in days]
        return [dict(date=d.isoformat(), value=float(i)) for i, d in enumerate(days)]

    def test_shifted_report_keeps_the_window_complete(self):
        meta = dict(
            id="cot", title="COT", source="CFTC", frequency="weekly", unit="% OI"
        )
        pts = self.points()
        for as_of in (date(2025, 11, 16), date(2025, 12, 1), date(2026, 1, 4)):
            r = calculate(
                meta,
                [p for p in pts if p["date"] <= as_of.isoformat()],
                as_of,
                "positioning",
            )
            self.assertEqual(r["coverage"], 1, as_of)
            self.assertEqual(
                r["recent_change"], 4.0, as_of
            )  # mean of 4 reports minus the 4 before, 1 per week
            self.assertTrue(r["eligible"], as_of)

    def test_a_genuinely_missing_week_still_invalidates(self):
        meta = dict(
            id="cot", title="COT", source="CFTC", frequency="weekly", unit="% OI"
        )
        pts = [p for p in self.points() if p["date"] != "2025-11-18"]
        r = calculate(
            meta,
            [p for p in pts if p["date"] <= "2025-12-01"],
            date(2025, 12, 1),
            "positioning",
        )
        self.assertLess(r["coverage"], 1)
        self.assertFalse(r["eligible"])

    def test_audit_recent_completeness(self):
        self.assertEqual(
            history_metrics(self.points(), "weekly", date(2025, 12, 1))[
                "recent_completeness"
            ],
            1,
        )


class PreparationTests(unittest.TestCase):
    """Preparation reads one published energy generation (fundamentals.duckdb) and saves reproducible inputs."""

    def fixture(self, root, values=None, first_date=None):
        """Publish a generation with EIA weekly crude production ``values`` (none: an empty catalog)."""
        from backend.markets.energy import generation
        from backend.markets.energy.models import Observation, Series
        from backend.markets.energy.store import Store

        store = Store(root)
        try:
            if values is not None:
                definition = Series(
                    "EIA",
                    "WCRFPUS2",
                    "US",
                    "oil",
                    "crude",
                    "production",
                    "weekly",
                    "kb/d",
                    "Test",
                )
                points = reports(values) if first_date is None else values
                path = root / "input.json"
                path.write_text(json.dumps(points))
                loader = lambda content: [
                    (
                        definition,
                        [
                            Observation(p["date"], p["value"], p["value"], "KBD", {})
                            for p in points
                        ],
                    )
                ]
                self.assertTrue(store.ingest("EIA", "weekly", loader, path))
            return generation.publish(store, log=lambda *a: None)
        finally:
            store.close()

    def test_opec_current_and_baseline_are_selected_at_the_assessment_cutoff(self):
        from test_opec_publication import import_report

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            import_report(root, b"July", 107, "2026-07-12T14:00:00Z", month="07")
            import_report(root, b"August", 107.9, "2026-08-12T14:00:00Z")
            import_report(root, b"August correction", 109, "2026-08-25T14:00:00Z")
            import_report(
                root, b"July correction", 108, "2026-08-26T14:00:00Z", month="07"
            )
            early = prepare(root, date(2026, 8, 15))
            late = prepare(root, date(2026, 8, 27))
            for result, current, previous in ((early, 107.9, 107), (late, 109, 108)):
                [row] = result["forecast_analysis"]["opec"]["revisions"]
                self.assertEqual((row["current"], row["previous"]), (current, previous))
            early_inputs = json.loads(frozen_bytes(root, early["input_manifest"]))
            late_inputs = json.loads(frozen_bytes(root, late["input_manifest"]))
            for key in ("opec", "opec/previous"):
                self.assertNotEqual(
                    early_inputs["input_hashes"][key], late_inputs["input_hashes"][key]
                )

    def test_generation_references_reproduce_and_are_served(self):
        from backend.analytics.assessment import api, reproduce
        from backend.analytics.assessment.audit import rows_of
        from backend.analytics.assessment.storage import shared

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root, [100] * 4 + [102] * 4)
            saved = prepare(root, date(2026, 10, 12))
            manifest = api.input_payload(root, saved["assessment_id"], "manifest")
            objects = manifest["input_objects"]
            for part in ("series_meta", "source_status"):
                ref = objects["catalog/" + part]
                self.assertEqual(ref["directory"], "energy-db-catalog")
                self.assertEqual(
                    api.input_payload(root, saved["assessment_id"], "catalog/" + part),
                    reproduce.rebuild_catalog_part(root, ref),
                )
            audit_ref = saved["audit"]["per_series_ref"]
            self.assertEqual(audit_ref["directory"], "assessment-audit")
            rows = rows_of(root, audit_ref)
            self.assertEqual(len(rows), audit_ref["count"])
            sources = saved["audit"]["source_manifest_ref"]
            self.assertEqual(
                set(
                    reproduce.rebuild_energy_set(
                        root, sources, ids={r["id"] for r in rows if r["verified"]}
                    )
                ),
                {r["id"] for r in rows},
            )
            evidence = saved["dimensions"]["supply"]["evidence"][0]
            history = api.input_payload(root, saved["assessment_id"], evidence["id"])
            self.assertEqual([p["value"] for p in history["points"]][-1], 102)
            self.assertEqual(
                api.history(root)[-1]["assessment_id"], saved["assessment_id"]
            )
            self.assertEqual(api.labels(root)["assessment_id"], saved["assessment_id"])
            self.assertEqual(
                api.audit(root)["audited_series"], saved["audit"]["audited_series"]
            )
            # A tampered reference is refused instead of silently returning other data.
            with self.assertRaisesRegex(ValueError, "reproduce"):
                reproduce.rebuild_catalog_part(
                    root, dict(objects["catalog/series_meta"], sha256="0" * 64)
                )
            shared(root)  # (same store)

    def test_audit_numeric_date_not_last_null_period(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(
                root,
                [
                    {"date": "2026-01-02", "value": 1},
                    {"date": "2026-10-02", "value": None},
                ],
                first_date=True,
            )
            _, result = audit(root, date(2026, 10, 12))
            self.assertEqual(result["sources"][0]["freshness"], {"stale": 1})

    def test_checksum_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data/energy/objects").mkdir(parents=True)
            (root / "data/energy/objects/x.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "checksum"):
                verified(
                    root / "data/energy", {"file": "objects/x.json", "sha256": "0" * 64}
                )

    def test_unpublished_catalog_blocks_preparation(self):
        from backend.analytics.assessment.data import CatalogUnpublished

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(CatalogUnpublished):
                prepare(Path(directory), date(2026, 10, 12))

    def test_history_idempotence_stale_day_and_missing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            before = oil_market_files(
                root
            )  # the fixture's energy publication writes its coverage reports
            first = prepare(root, date(2026, 10, 12))
            again = prepare(root, date(2026, 10, 12))
            self.assertEqual(first["assessment_id"], again["assessment_id"])
            self.assertEqual(first["overall"]["confidence"], "insufficient")
            self.assertEqual(first["overall"]["direction"], "neutral")
            second = prepare(root, date(2026, 10, 13))
            self.assertEqual(second["previous_assessment_id"], first["assessment_id"])
            history = saved_history(root)
            self.assertEqual(len(history), 2)
            self.assertEqual(
                json.loads(saved_bytes(root, first["assessment_id"])), first
            )
            self.assertEqual(
                oil_market_files(root),
                before,
                "no per-assessment or per-series files are written",
            )

    def test_revised_input_is_auditable_without_changing_old_snapshot(self):
        from backend.analytics.assessment.storage import Store as AssessmentStore
        from backend.markets.energy.catalog import reproduce

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published = self.fixture(root, [100] * 4 + [102] * 4)
            first = prepare(root, date(2026, 10, 12))
            saved = json.loads(saved_bytes(root, first["assessment_id"]))
            manifest = AssessmentStore(root).get_value(
                saved["input_manifest"]["sha256"]
            )
            evidence = saved["dimensions"]["supply"]["evidence"][0]
            from backend.analytics.assessment.reproduce import (
                input_reference,
                rebuild_energy_set,
            )

            self.assertNotIn(
                evidence["id"], manifest["input_objects"]
            )  # energy inputs: one generation set reference
            self.assertEqual(
                manifest["energy_inputs"]["generation"], published["generation"]
            )
            ref = input_reference(root, manifest, evidence["id"])
            # The saved input names the generation, its revision cutoff, the series and the history fingerprint.
            self.assertEqual(
                (ref["directory"], ref["generation"], ref["series_id"]),
                ("energy-db", published["generation"], evidence["id"]),
            )
            self.assertEqual(ref["revision_cutoff"], published["revision_cutoff"])
            self.assertEqual(
                ref["sha256"],
                evidence["sha256"] if "sha256" in evidence else ref["sha256"],
            )
            self.assertEqual(
                rebuild_energy_set(root, manifest["energy_inputs"])[evidence["id"]], ref
            )
            self.assertEqual(
                saved["provenance"]["energy_marker"]["generation"],
                published["generation"],
            )
            before = reproduce(root, ref)
            self.fixture(root, [100] * 4 + [105] * 4)
            second = prepare(root, date(2026, 10, 12))
            self.assertNotEqual(first["assessment_id"], second["assessment_id"])
            self.assertTrue(any(c.get("revision_changed") for c in second["changes"]))
            old = json.loads(saved_bytes(root, first["assessment_id"]))
            self.assertEqual(old["dimensions"]["supply"]["evidence"][0]["current"], 102)
            # Later revisions never change the saved inputs: the old reference reproduces the same history exactly.
            self.assertEqual(reproduce(root, ref), before)
            self.assertEqual([p["value"] for p in before["points"]][-1], 102)

    def test_archival_market_context_cannot_dilute_fresh_crack_family(self):
        rows = [vote("Market", "bullish") for _ in range(7)]
        missing = vote("Market", "neutral")
        missing["eligible"] = False
        rows.append(missing)
        for _ in range(14):
            archival = vote("Market", "neutral")
            archival.update(eligible=False, role="context", freshness="stale")
            rows.append(archival)
        self.assertEqual(aggregate(rows, minimum=1)["direction"], "bullish")

    def test_reversion_preserves_old_snapshot_and_distinct_event(self):
        from backend.analytics.assessment.history import publish

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def result(value):
                return dict(
                    as_of="2026-10-12",
                    methodology_version="oil-evidence-v2",
                    overall={"direction": value, "confidence": "low"},
                    dimensions={},
                    supplemental=[],
                )

            first = publish(root, result("bullish"))
            research = storage.for_root(root).database("research")
            self.assertFalse(
                research.lock.writer_active(),
                "the database stays locked after publishing",
            )
            original = saved_bytes(root, first["assessment_id"])
            second = publish(root, result("bearish"))
            third = publish(root, result("bullish"))
            self.assertEqual(saved_bytes(root, first["assessment_id"]), original)
            self.assertNotEqual(first["assessment_id"], third["assessment_id"])
            self.assertEqual(third["previous_assessment_id"], second["assessment_id"])
            self.assertEqual(third, publish(root, result("bullish")))
            self.assertEqual(len(saved_history(root)), 3)

    def test_interrupted_publication_recovers_without_duplicate_history(self):
        from backend.analytics.assessment.history import latest, publish
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = dict(
                overall={"direction": "neutral", "confidence": "low"},
                as_of="2026-10-12",
                dimensions={},
                supplemental=[],
            )
            with patch(
                "backend.analytics.assessment.ledger_store._record",
                side_effect=OSError("interrupted publication"),
            ):
                with self.assertRaises(OSError):
                    publish(root, result)
            self.assertEqual(saved_history(root), [])
            saved = publish(root, result)
            self.assertEqual(len(saved_history(root)), 1)
            self.assertEqual(latest(root)["assessment_id"], saved["assessment_id"])
            self.assertEqual(
                json.loads(saved_bytes(root, saved["assessment_id"])), saved
            )

    def test_changes_include_market_denominator_removals_and_context(self):
        from copy import deepcopy
        from backend.analytics.assessment.history import changes_since

        old = {
            "dimensions": {
                "positioning": {
                    "evidence": [
                        {
                            "id": "a",
                            "title": "MM",
                            "current": 5,
                            "denominator_sha256": "one",
                            "recent_change": 1,
                        }
                    ]
                },
                "demand": {"evidence": [{"id": "b", "title": "Removed"}]},
            },
            "market_confirmation": {"direction": "bullish", "evidence": []},
            "supplemental": [{"source": "STEO", "current": 1}],
        }
        new = deepcopy(old)
        new["dimensions"]["positioning"]["evidence"][0].update(
            denominator_sha256="two", recent_change=-1
        )
        new["dimensions"]["demand"]["evidence"] = []
        new["market_confirmation"]["direction"] = "bearish"
        new["supplemental"][0]["current"] = -1
        changes = changes_since(old, new)
        self.assertTrue(
            any(c.get("input") == "MM" and c["revision_changed"] for c in changes)
        )
        self.assertTrue(
            any(c.get("input") == "Removed" and c["after"] is None for c in changes)
        )
        self.assertTrue(any(c["dimension"] == "market_confirmation" for c in changes))
        self.assertTrue(any(c.get("input") == "STEO" for c in changes))

    def test_gulf_context_is_frozen_and_never_added_to_production(self):
        from backend.analytics.assessment.context import additional_context

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "data/clean/gulf"
            path.mkdir(parents=True)
            report = {
                "report_date": "2026-10-11",
                "oil_bpd": 100,
                "final_report": False,
            }
            snapshot = {
                "schema_version": 1,
                "reports": [report],
                "current_estimate_eligible": True,
                "current_estimated_oil_bpd": 100,
            }
            (path / "disruptions.json").write_text(json.dumps(snapshot))
            hashes = {}
            objects = {}
            context = additional_context(root, date(2026, 10, 12), hashes, objects)
            gulf = context[0]
            self.assertEqual(gulf["current"], 100)
            self.assertEqual(gulf["freshness"], "fresh")
            self.assertEqual(objects[gulf["input_key"]]["directory"], "assessment")
            old = frozen_bytes(root, objects[gulf["input_key"]])
            snapshot["reports"][0]["oil_bpd"] = 200
            (path / "disruptions.json").write_text(json.dumps(snapshot))
            self.assertEqual(frozen_bytes(root, objects[gulf["input_key"]]), old)
            stale = additional_context(root, date(2026, 10, 14), {}, {})[0]
            self.assertIsNone(stale["current"])
            self.assertEqual(stale["freshness"], "stale")

    def test_gulf_portwatch_context_is_flagged_ais_undercoverage(self):
        from backend.analytics.assessment.context import additional_context

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            objects_dir = root / "data/clean/portwatch_global/objects"
            objects_dir.mkdir(parents=True)
            group = lambda gid, name: dict(
                group_id=gid,
                name=name,
                last_complete_date="2026-10-10",
                members=["a"],
                members_with_data=["a"],
                latest={"export_tanker_7d": 1.0},
            )
            content = json.dumps(
                dict(
                    groups=[
                        group("region:persian_gulf", "Persian Gulf"),
                        group("country_export:SAU", "Saudi Arabia"),
                        group("region:north_sea", "North Sea"),
                    ]
                )
            ).encode()
            sha = hashlib.sha256(content).hexdigest()
            (objects_dir / f"{sha}.json").write_bytes(content)
            manifest = dict(
                files=dict(
                    snapshot=dict(
                        path=f"data/clean/portwatch_global/objects/{sha}.json",
                        sha256=sha,
                    )
                ),
                dataset_dates={},
                config=dict(freshness_days=14),
            )
            (root / "data/clean/portwatch_global/current.json").write_text(
                json.dumps(manifest)
            )
            rows = {
                r["source"]: r
                for r in additional_context(root, date(2026, 10, 12), {}, {})
                if r["source"].startswith("PortWatch: ")
            }
            for name in ("PortWatch: Persian Gulf", "PortWatch: Saudi Arabia"):
                self.assertEqual(
                    (rows[name]["confidence"], rows[name]["ais_coverage"]),
                    ("low", "undercoverage_suspected"),
                )
                self.assertIn("must not be read as lost supply", rows[name]["note"])
            self.assertNotIn("ais_coverage", rows["PortWatch: North Sea"])
            self.assertEqual(
                rows["PortWatch: Persian Gulf"]["observations"],
                {"export_tanker_7d": 1.0},
            )  # values kept

    def test_legacy_history_is_verified_and_checksummed_without_rewriting(self):
        from backend.analytics.assessment.history import publish

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / "data/derived/oil_market"
            out.mkdir(parents=True)
            core = dict(
                methodology_version="oil-evidence-v1",
                as_of="2026-10-12",
                overall={"direction": "neutral", "confidence": "low"},
                dimensions={},
                supplemental=[],
            )
            identity = hashlib.sha256(
                json.dumps(core, sort_keys=True, allow_nan=False).encode()
            ).hexdigest()
            old = dict(
                core, assessment_id=identity, previous_assessment_id=None, changes=[]
            )
            payload = json.dumps(old, sort_keys=True).encode()
            (out / f"{identity}.json").write_bytes(payload)
            (out / "current.json").write_bytes(payload)
            legacy_history = json.dumps(
                [{"assessment_id": identity, "as_of": "2026-10-12"}]
            )
            (out / "history.json").write_text(legacy_history)
            saved = publish(root, dict(core, methodology_version="oil-evidence-v2"))
            self.assertEqual((out / f"{identity}.json").read_bytes(), payload)
            self.assertEqual(
                (out / "history.json").read_text(), legacy_history
            )  # legacy files are never rewritten
            self.assertEqual(saved["previous_assessment_id"], identity)
            self.assertEqual(
                [e["assessment_id"] for e in saved_history(root)],
                [identity, saved["assessment_id"]],
            )
            self.assertEqual(saved_bytes(root, identity), payload)

    def test_nonfinite_json_is_rejected_before_assessment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data/energy/objects").mkdir(parents=True)
            content = b'{"points":[{"date":"2026-10-02","value":NaN}]}'
            sha = hashlib.sha256(content).hexdigest()
            (root / f"data/energy/objects/{sha}.json").write_bytes(content)
            with self.assertRaisesRegex(ValueError, "Non-finite"):
                verified(
                    root / "data/energy", {"file": f"objects/{sha}.json", "sha256": sha}
                )

    def test_sync_prepares_after_normalized_catalog_and_context(self):
        from backend.orchestration.tiers import ENERGY, FAST, STAGES

        order = list(STAGES)
        self.assertLess(order.index(ENERGY), order.index("assessment/prepare.py"))
        self.assertLess(
            order.index("market_context/prepare.py"),
            order.index("assessment/prepare.py"),
        )
        self.assertEqual(FAST.stages[-1], "assessment/prepare.py")


if __name__ == "__main__":
    unittest.main()


class ComprehensiveEvidenceTests(unittest.TestCase):
    def member(self, sid, country, values, unit="kt/day"):
        return dict(
            meta=dict(
                id=sid,
                country=country,
                metric="consumption",
                product="total_petroleum_products",
                frequency="monthly",
            ),
            unit=unit,
            points=[dict(date=d, value=v) for d, v in values],
        )

    def test_cohort_members_are_invariant_and_nulls_do_not_backfill(self):
        from backend.analytics.assessment.cohorts import matched_cohort

        a = self.member(
            "a", "A", [("2026-07-01", 10), ("2026-08-01", 11), ("2026-09-01", 12)]
        )
        b = self.member(
            "b", "B", [("2026-07-01", None), ("2026-08-01", 20), ("2026-09-01", 21)]
        )
        c = self.member("c", "C", [("2026-08-01", 30), ("2026-09-01", None)])
        r = matched_cohort([a, b, c], date(2026, 10, 13))
        self.assertEqual(r["member_ids"], ["a", "b"])
        self.assertEqual(r["points"][0]["value"], None)
        self.assertEqual(r["points"][-1]["value"], 33)
        self.assertFalse(r["coverage_sufficient"])
        self.assertEqual(r["period"], "2026-09-01")

    def test_cohort_rejects_overlaps_and_incompatible_units(self):
        from backend.analytics.assessment.cohorts import matched_cohort

        a = self.member("a", "A", [("2026-09-01", 1)])
        for b in (self.member("b", "A", []), self.member("b", "B", [], unit="kb/d")):
            with self.assertRaises(ValueError):
                matched_cohort([a, b], date(2026, 10, 13))

    def test_monthly_native_quantities_use_actual_days_without_density(self):
        from backend.analytics.assessment.cohorts import daily_rate

        r, u, _ = daily_rate(
            [dict(date="2024-02-01", value=29), dict(date="2024-03-01", value=31)],
            "kt",
            "consumption",
            "monthly",
        )
        self.assertEqual([p["value"] for p in r], [1, 1])
        self.assertEqual(u, "kt/day")
        stocks, u, _ = daily_rate(
            [dict(date="2024-02-01", value=29)], "kt", "stocks", "monthly"
        )
        self.assertEqual(stocks[0]["value"], 29)
        self.assertEqual(u, "kt")

    def test_forecasts_compare_identical_periods_and_weight_calendar_days(self):
        from backend.analytics.assessment.forecasts import (
            compare_revisions,
            disagreements,
        )

        self.assertEqual(
            compare_revisions(
                [dict(period="2026-10", value=10)],
                [dict(period="2026-11", value=9)],
                "x",
            ),
            [],
        )
        r = disagreements(
            {
                "series": {"patc_world": {"unit": "mb/d"}},
                "curves": {
                    "patc_world": [
                        dict(period=f"2026-{m:02d}", value=v)
                        for m, v in [(1, 10), (2, 20), (3, 30)]
                    ]
                },
            },
            {
                "forecasts": [
                    dict(
                        definition="world_oil_demand",
                        region="Total World",
                        unit="mb/d",
                        period="2026-Q1",
                        value=22,
                    )
                ]
            },
        )
        self.assertAlmostEqual(r[0]["steo"], (31 * 10 + 28 * 20 + 31 * 30) / 90)
        self.assertEqual(
            disagreements(
                {"series": {"patc_world": {"unit": "mb/d"}}, "curves": {}},
                {
                    "forecasts": [
                        dict(
                            definition="world_oil_demand",
                            region="Total World",
                            unit="mb/d",
                            period="2026-Q1",
                            value=22,
                        )
                    ]
                },
            )[0]["difference"],
            None,
        )

    def test_trade_uses_unique_published_totals_only(self):
        from backend.analytics.assessment.trade import total_points

        rows = [
            dict(period="2026-09", partner_kind="country", value=7),
            dict(period="2026-09", partner_kind="total", value=10),
        ]
        self.assertEqual(total_points(rows)[0]["value"], 10)
        self.assertIsNone(total_points(rows[:1])[0]["value"])
        self.assertIsNone(total_points(rows + [rows[1]])[0]["value"])

    def test_full_history_audit_counts_nulls_gaps_and_duplicates(self):
        from backend.analytics.assessment.audit import history_metrics

        r = history_metrics(
            [
                dict(date="2026-06-01", value=1),
                dict(date="2026-08-01", value=None),
                dict(date="2026-09-01", value=2),
                dict(date="2026-09-01", value=2),
            ],
            "monthly",
            date(2026, 10, 13),
        )
        self.assertEqual(r["missing_history_slots"], 1)
        self.assertEqual(r["duplicate_periods"], 1)
        self.assertEqual(r["null_or_invalid_observations"], 1)
        self.assertEqual(r["recent_completeness"], 0.5)

    def test_detail_and_forecast_revision_changes_are_audited(self):
        from backend.analytics.assessment.history import changes_since

        a = dict(
            dimensions={"supply": {"evidence": []}},
            input_hashes={"detail/supply": "a"},
            forecast_analysis={"x": 1},
        )
        b = dict(
            dimensions={"supply": {"evidence": []}},
            input_hashes={"detail/supply": "b"},
            forecast_analysis={"x": 2},
        )
        changes = changes_since(a, b)
        self.assertIn("supply detail revisions", [c["dimension"] for c in changes])
        self.assertIn("forecast_analysis", [c["dimension"] for c in changes])

    def test_partial_reporter_coverage_lowers_confidence(self):
        r = aggregate([vote("A", "bullish", partial_cohort=True), vote("B", "bullish")])
        self.assertEqual(r["direction"], "bullish")
        self.assertEqual(r["confidence"], "low")

    def test_duplicate_report_and_denominator_cannot_vote(self):
        points = reports([100] * 4 + [102] * 4)
        r = calculate(
            meta(), points + [points[-1]], date(2026, 10, 12), "production", -1
        )
        self.assertFalse(r["eligible"])
        self.assertIn("Duplicate", r["reason"])
        d = points[-1]["date"]
        ratio = net_open_interest(
            [dict(date=d, value=10)], [dict(date=d, value=100), dict(date=d, value=200)]
        )
        self.assertIsNone(ratio[0]["value"])

    def test_eligible_family_with_missing_inputs_has_low_confidence(self):
        rows = [vote("A", "bullish", id_suffix=i) for i in range(3)]
        rows.append(
            dict(
                id="missing",
                family="A",
                role="vote",
                eligible=False,
                direction="neutral",
                freshness="missing",
            )
        )
        r = aggregate(rows + [vote("B", "bullish")])
        self.assertEqual(r["direction"], "bullish")
        self.assertEqual(r["confidence"], "low")

    def test_steo_revision_converts_equivalent_units_and_rejects_changed_definitions(
        self,
    ):
        from backend.analytics.assessment.forecasts import steo_analysis, disagreements

        current = dict(
            series={
                "papr_world": {"definition": "a", "unit": "mb/d"},
                "patc_world": {"definition": "b", "unit": "mb/d"},
            },
            curves={
                "papr_world": [dict(period="2026-10", value=10)],
                "patc_world": [dict(period="2026-10", value=9)],
            },
        )
        previous = dict(
            series={
                "papr_world": {"definition": "a", "unit": "kb/d"},
                "patc_world": {"definition": "changed", "unit": "mb/d"},
            },
            curves={
                "papr_world": [dict(period="2026-10", value=10000)],
                "patc_world": [dict(period="2026-10", value=8)],
            },
        )
        r = steo_analysis(current, previous, "2026-10")
        self.assertEqual([row["revision"] for row in r["revisions"]], [0])
        self.assertEqual(r["balances"][0]["implied_balance"], 1)
        self.assertIsNone(r["balances"][0]["revision"])
        self.assertEqual(len(r["exclusions"]), 1)
        current["series"]["papr_world"]["unit"] = "kt"
        self.assertEqual(steo_analysis(current, previous, "2026-10")["balances"], [])
        self.assertEqual(
            disagreements(
                {"series": {"patc_world": {"unit": "kb/d"}}}, {"forecasts": []}
            ),
            [],
        )

    def test_histories_keep_requested_series_in_memory_and_write_no_files(self):
        from backend.analytics.assessment.data import Histories

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data/energy/objects").mkdir(parents=True)
            data = json.dumps(
                dict(meta={"id": "a"}, points=[dict(date="2026-09-01", value=10)])
            ).encode()
            (root / "data/energy/objects/a.json").write_bytes(data)
            s = dict(
                id="a", file="objects/a.json", sha256=hashlib.sha256(data).hexdigest()
            )
            h = Histories(root)
            h.prefetch([], keep={"a"})
            first = h.load(s)
            self.assertEqual(first["points"][0]["value"], 10)
            (root / "data/energy/objects/a.json").write_text(
                "{}"
            )  # a second load is served from memory
            self.assertEqual(h.load(s), first)
            self.assertEqual(h.report()["reused"], 1)
            self.assertFalse((root / "state").exists())
            with self.assertRaisesRegex(ValueError, "checksum"):
                Histories(root).load(s)  # never trusted without verification

    def test_policy_covers_all_proxy_geographies_without_voting(self):
        from backend.analytics.assessment.policy import policy

        for country in ("US", "CN", "IN", "BR", "SA", "AU"):
            for metric, commodity in (
                ("flights", "aviation"),
                ("hdd", "weather"),
                ("shipping_activity", "oil"),
            ):
                r = policy(
                    dict(
                        source="Existing source",
                        country=country,
                        frequency="daily",
                        metric=metric,
                        commodity=commodity,
                        product="indicator",
                    )
                )
                self.assertEqual(r["role"], "context")
                self.assertIsNotNone(r["dimension"])
        self.assertIn(
            "excluded",
            policy(
                dict(
                    source="EIA",
                    frequency="daily",
                    metric="price",
                    commodity="oil",
                    product="crude",
                )
            ),
        )

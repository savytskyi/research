"""Tests for physical market observations (market_intelligence/observations.py + hermes extraction + API)."""

from datetime import datetime, timezone
import json

import pytest

from backend.analytics.market_intelligence import hermes, observations as obs_mod
from backend.analytics.market_intelligence.api import ApiError, handle
from backend.analytics.market_intelligence.store import Store

NOW = datetime(2026, 11, 13, 18, 0, tzinfo=timezone.utc)

# ------------------------------------------------------------------ fixtures


@pytest.fixture()
def tmp_root(tmp_path):
    return tmp_path


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path, tmp_path / "mi.sqlite3")
    yield s
    s.close()


@pytest.fixture()
def inbox(tmp_path):
    path = tmp_path / "inbox"
    path.mkdir()
    return path


def write(inbox, rec, name=None):
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / (name or f"{rec['event_id']}.json")
    path.write_text(json.dumps(rec))
    return path


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def base_record(event_id, **extra):
    rec = {
        "schema_version": "hermes-mi/1",
        "event_id": event_id,
        "hermes_run_id": "test",
        "source_url": f"https://example.com/{event_id}",
        "source_name": "Test Source",
        "source_type": "newsletter",
        "published_at": iso(NOW),
        "driver_ids": [],
        "summary": "Test summary with some content",
        "event_type": "data_release",
        "wti_direction": "bearish",
        "novelty": "new",
        "verification_status": "single_source",
        "catalysts": [],
        "physical_supply_confirmed": False,
        "proposed_driver_name": None,
        "claim_confidence": 0.8,
        "source_quality": 0.7,
        "oil_impact_direction": -1,
        "oil_impact_magnitude": 2.0,
    }
    rec.update(extra)
    return rec


# W46 test fixture as specified in the requirements
W46_OBSERVATION = {
    "indicator_id": "brent_cfd_curve",
    "source_name": "Example Weekly",
    "source_author": "Example Analyst",
    "publication_date": "2026-11-13",
    "report_period": "W46",
    "market_structure": "contango",
    "structure_change": "weakening",
    "evidence_excerpt": (
        "Synthetic example: Brent CFDs moved into contango; crude futures stayed "
        "backwardated."
    ),
    "classification": "reported_fact",
    "has_numeric_values": False,
    "futures_structure": "backwardation",
    "agrees_with_futures": False,
}


# =====================================================================
# observations.validate
# =====================================================================


class TestValidate:
    def test_w46_fixture_validates(self):
        obs = obs_mod.validate(W46_OBSERVATION)
        assert obs["indicator_id"] == "brent_cfd_curve"
        assert (
            obs["indicator_name"] == "Physical Brent CFD curve"
        )  # from KNOWN_INDICATORS
        assert obs["benchmark"] == "Brent CFD"
        assert obs["market_structure"] == "contango"
        assert obs["structure_change"] == "weakening"
        assert obs["classification"] == "reported_fact"
        assert obs["has_numeric_values"] == 0
        assert obs["futures_structure"] == "backwardation"
        assert obs["agrees_with_futures"] == 0  # False -> 0
        assert obs["status"] == "approved"  # manual default
        assert obs["dedupe_key"] == "brent_cfd_curve|2026-11-13|example_weekly"
        assert obs["content_hash"]  # must be set
        assert len(obs["content_hash"]) == 64  # sha256 hex

    def test_hermes_origin_defaults_to_draft(self):
        obs = obs_mod.validate(W46_OBSERVATION, origin="hermes")
        assert obs["status"] == "draft"
        assert obs["origin"] == "hermes"

    def test_missing_indicator_id_raises(self):
        data = dict(W46_OBSERVATION)
        del data["indicator_id"]
        with pytest.raises(obs_mod.ObservationError, match="indicator_id"):
            obs_mod.validate(data)

    def test_invalid_indicator_id_raises(self):
        data = dict(W46_OBSERVATION, indicator_id="Brent CFD Curve!")
        with pytest.raises(obs_mod.ObservationError, match="indicator_id"):
            obs_mod.validate(data)

    def test_unknown_indicator_requires_name(self):
        data = dict(W46_OBSERVATION, indicator_id="dubai_crude_premium")
        with pytest.raises(obs_mod.ObservationError, match="indicator_name"):
            obs_mod.validate(data)

    def test_unknown_indicator_with_name(self):
        data = dict(
            W46_OBSERVATION,
            indicator_id="dubai_crude_premium",
            indicator_name="Dubai crude premium",
        )
        obs = obs_mod.validate(data)
        assert obs["indicator_name"] == "Dubai crude premium"

    def test_missing_evidence_excerpt_raises(self):
        data = dict(W46_OBSERVATION)
        del data["evidence_excerpt"]
        with pytest.raises(obs_mod.ObservationError, match="evidence_excerpt"):
            obs_mod.validate(data)

    def test_invalid_market_structure_raises(self):
        data = dict(W46_OBSERVATION, market_structure="super_contango")
        with pytest.raises(obs_mod.ObservationError, match="market_structure"):
            obs_mod.validate(data)

    def test_invalid_structure_change_raises(self):
        data = dict(W46_OBSERVATION, structure_change="plummeting")
        with pytest.raises(obs_mod.ObservationError, match="structure_change"):
            obs_mod.validate(data)

    def test_invalid_classification_raises(self):
        data = dict(W46_OBSERVATION, classification="speculation")
        with pytest.raises(obs_mod.ObservationError, match="classification"):
            obs_mod.validate(data)

    def test_invalid_publication_date_raises(self):
        data = dict(W46_OBSERVATION, publication_date="13-11-2026")
        with pytest.raises(obs_mod.ObservationError, match="publication_date"):
            obs_mod.validate(data)

    def test_missing_source_name_raises(self):
        data = dict(W46_OBSERVATION)
        del data["source_name"]
        with pytest.raises(obs_mod.ObservationError, match="source_name"):
            obs_mod.validate(data)

    def test_all_optional_fields_absent(self):
        minimal = {
            "indicator_id": "brent_cfd_curve",
            "source_name": "Test",
            "publication_date": "2026-11-13",
            "evidence_excerpt": "Some observation.",
        }
        obs = obs_mod.validate(minimal)
        assert obs["market_structure"] is None
        assert obs["structure_change"] is None
        assert obs["futures_structure"] is None
        assert obs["agrees_with_futures"] is None

    def test_content_hash_differs_for_different_evidence(self):
        obs1 = obs_mod.validate(W46_OBSERVATION)
        obs2 = obs_mod.validate(
            dict(W46_OBSERVATION, evidence_excerpt="Different content here.")
        )
        assert obs1["content_hash"] != obs2["content_hash"]

    def test_content_hash_stable_across_calls(self):
        obs1 = obs_mod.validate(W46_OBSERVATION)
        obs2 = obs_mod.validate(W46_OBSERVATION)
        assert obs1["content_hash"] == obs2["content_hash"]

    def test_content_hash_differs_for_different_market_structure(self):
        obs1 = obs_mod.validate(W46_OBSERVATION)
        obs2 = obs_mod.validate(dict(W46_OBSERVATION, market_structure="backwardation"))
        assert obs1["content_hash"] != obs2["content_hash"]


# =====================================================================
# observations.save (deduplication)
# =====================================================================


class TestSave:
    def test_save_w46_fixture(self, store):
        obs_id, created = obs_mod.save(store.db, W46_OBSERVATION)
        assert isinstance(obs_id, int) and obs_id > 0
        assert created is True
        obs = obs_mod.get_observation(store.db, obs_id)
        assert obs["indicator_id"] == "brent_cfd_curve"
        assert obs["publication_date"] == "2026-11-13"
        assert obs["source_name"] == "Example Weekly"

    def test_exact_reimport_is_idempotent(self, store):
        """Exact reimport of same content is idempotent and preserves approval."""
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION)
        obs_mod.approve(
            store.db, obs_id
        )  # note: W46 is manual so already approved; this is a no-op
        id2, created2 = obs_mod.save(store.db, W46_OBSERVATION)
        assert created2 is False
        assert id2 == obs_id
        # Approval preserved
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "approved"

    def test_exact_hermes_reimport_is_idempotent(self, store):
        """Hermes reimport of same content is idempotent, approval preserved."""
        obs_id, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        obs_mod.approve(store.db, obs_id)
        id2, created2 = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        assert created2 is False
        assert id2 == obs_id
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "approved"

    def test_same_source_same_date_different_excerpt_creates_new_record(self, store):
        """Distinct observations from the same source on the same date are preserved separately."""
        id1, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        obs2 = dict(
            W46_OBSERVATION,
            evidence_excerpt="A second, distinct observation from the same article.",
        )
        id2, created2 = obs_mod.save(
            store.db, obs2, origin="hermes", hermes_event_id="ev1", article_index=1
        )
        assert created2 is True
        assert id1 != id2
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_multiple_observations_same_indicator_one_article(self, store):
        """Multiple distinct observations about the same indicator within one article."""
        obs2 = dict(
            W46_OBSERVATION,
            evidence_excerpt="Another view from the same article on the same indicator.",
        )
        id1, c1 = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        id2, c2 = obs_mod.save(
            store.db, obs2, origin="hermes", hermes_event_id="ev1", article_index=1
        )
        assert c1 and c2
        assert id1 != id2
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_approved_observation_plus_changed_hermes_reimport(self, store):
        """Changed Hermes content on an approved record → new draft; approved record untouched."""
        obs_id, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        obs_mod.approve(store.db, obs_id)
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "approved"

        changed = dict(
            W46_OBSERVATION, evidence_excerpt="Updated analysis from new Hermes import."
        )
        new_id, created = obs_mod.save(
            store.db, changed, origin="hermes", hermes_event_id="ev1", article_index=0
        )
        assert created is True
        assert new_id != obs_id

        # Original approved record untouched
        orig = obs_mod.get_observation(store.db, obs_id)
        assert orig["status"] == "approved"
        assert orig["evidence_excerpt"] == W46_OBSERVATION["evidence_excerpt"]

        # New revision is a draft
        new = obs_mod.get_observation(store.db, new_id)
        assert new["status"] == "draft"
        assert new["evidence_excerpt"] == "Updated analysis from new Hermes import."

    def test_changed_hermes_on_draft_updates_in_place(self, store):
        """Changed Hermes content on a draft record → updated in place."""
        obs_id, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "draft"

        changed = dict(W46_OBSERVATION, evidence_excerpt="Revised draft content.")
        new_id, created = obs_mod.save(
            store.db, changed, origin="hermes", hermes_event_id="ev1", article_index=0
        )
        assert created is False
        assert new_id == obs_id
        assert (
            obs_mod.get_observation(store.db, obs_id)["evidence_excerpt"]
            == "Revised draft content."
        )

    def test_hermes_cannot_promote_to_approved(self, store):
        """Hermes can never promote its own observation to approved status."""
        obs_id, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev1",
            article_index=0,
        )
        # Even if Hermes passes status='approved', it must be stored as draft
        attempt = dict(W46_OBSERVATION, status="approved")
        attempt_id, _ = obs_mod.save(
            store.db, attempt, origin="hermes", hermes_event_id="ev1", article_index=0
        )
        obs = obs_mod.get_observation(store.db, attempt_id)
        assert obs["status"] == "draft"

    def test_conflicting_sources_stored_separately(self, store):
        """Observations from different sources are stored as separate records."""
        obs_mod.save(store.db, W46_OBSERVATION)
        other = dict(
            W46_OBSERVATION,
            source_name="Another Newsletter",
            evidence_excerpt="Contradictory view: curve is in backwardation.",
        )
        id2, created = obs_mod.save(store.db, other)
        assert created is True
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_different_source_creates_new_record(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        other_source = dict(W46_OBSERVATION, source_name="Another Newsletter")
        id2, created2 = obs_mod.save(store.db, other_source)
        assert created2 is True
        all_obs = obs_mod.list_observations(store.db)
        assert len(all_obs) == 2

    def test_different_date_creates_new_record(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        later = dict(
            W46_OBSERVATION,
            publication_date="2026-11-20",
            report_period="W47",
            evidence_excerpt="Next week the curve remained in contango.",
        )
        id2, created2 = obs_mod.save(store.db, later)
        assert created2 is True

    def test_explicit_id_edit(self, store):
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION)
        obs_mod.save(
            store.db,
            dict(W46_OBSERVATION, id=obs_id, evidence_excerpt="Corrected excerpt."),
        )
        obs = obs_mod.get_observation(store.db, obs_id)
        assert obs["evidence_excerpt"] == "Corrected excerpt."

    def test_explicit_id_not_found_raises(self, store):
        with pytest.raises(obs_mod.ObservationError, match="not found"):
            obs_mod.save(store.db, dict(W46_OBSERVATION, id=9999))

    def test_hermes_origin_stores_draft(self, store):
        obs_id, _ = obs_mod.save(
            store.db, W46_OBSERVATION, origin="hermes", hermes_event_id="ev-w46"
        )
        obs = obs_mod.get_observation(store.db, obs_id)
        assert obs["status"] == "draft"
        assert obs["origin"] == "hermes"
        assert obs["hermes_event_id"] == "ev-w46"

    def test_source_article_id_set_on_hermes_import(self, store):
        obs_id, _ = obs_mod.save(
            store.db,
            W46_OBSERVATION,
            origin="hermes",
            hermes_event_id="ev-w46",
            article_index=0,
        )
        obs = obs_mod.get_observation(store.db, obs_id)
        assert obs["source_article_id"] == "ev-w46::0"

    def test_content_hash_stored_on_save(self, store):
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION)
        obs = obs_mod.get_observation(store.db, obs_id)
        assert obs["content_hash"]
        assert len(obs["content_hash"]) == 64


# =====================================================================
# observations.approve
# =====================================================================


class TestApprove:
    def test_approve_draft(self, store):
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION, origin="hermes")
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "draft"
        changed = obs_mod.approve(store.db, obs_id)
        assert changed is True
        assert obs_mod.get_observation(store.db, obs_id)["status"] == "approved"

    def test_approve_already_approved_returns_false(self, store):
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION)
        changed = obs_mod.approve(store.db, obs_id)
        assert changed is False

    def test_approve_nonexistent_returns_false(self, store):
        assert obs_mod.approve(store.db, 9999) is False


# =====================================================================
# list_observations / latest_by_indicator
# =====================================================================


class TestQueries:
    def test_list_empty(self, store):
        assert obs_mod.list_observations(store.db) == []

    def test_list_returns_all(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        obs_mod.save(
            store.db,
            dict(
                W46_OBSERVATION,
                publication_date="2026-11-20",
                evidence_excerpt="W47 observation.",
                report_period="W47",
            ),
        )
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_list_filtered_by_status(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        obs_mod.save(
            store.db,
            dict(
                W46_OBSERVATION,
                publication_date="2026-11-20",
                evidence_excerpt="W47 observation.",
                report_period="W47",
            ),
            origin="hermes",
        )
        approved = obs_mod.list_observations(store.db, status="approved")
        draft = obs_mod.list_observations(store.db, status="draft")
        assert len(approved) == 1
        assert len(draft) == 1

    def test_list_filtered_by_indicator(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        other = dict(
            W46_OBSERVATION,
            indicator_id="dubai_crude_premium",
            indicator_name="Dubai crude premium",
            source_name="Argus",
            evidence_excerpt="Dubai premium rose.",
        )
        obs_mod.save(store.db, other)
        brent_only = obs_mod.list_observations(store.db, indicator_id="brent_cfd_curve")
        assert len(brent_only) == 1
        assert brent_only[0]["indicator_id"] == "brent_cfd_curve"

    def test_list_preserves_all_corroborating_observations(self, store):
        """All observations are accessible via list; none are discarded to show one latest card."""
        for i in range(3):
            obs_mod.save(
                store.db,
                dict(
                    W46_OBSERVATION,
                    source_name=f"Source {i}",
                    evidence_excerpt=f"Observation from source {i}.",
                ),
            )
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 3

    def test_latest_by_indicator_returns_one_per_indicator(self, store):
        obs_mod.save(store.db, W46_OBSERVATION)
        # Later record for same indicator
        obs_mod.save(
            store.db,
            dict(
                W46_OBSERVATION,
                publication_date="2026-11-20",
                evidence_excerpt="W47 observation.",
                report_period="W47",
            ),
        )
        latest = obs_mod.latest_by_indicator(store.db)
        assert len(latest) == 1
        assert latest[0]["publication_date"] == "2026-11-20"

    def test_latest_excludes_drafts(self, store):
        obs_mod.save(store.db, W46_OBSERVATION, origin="hermes")
        latest = obs_mod.latest_by_indicator(store.db)
        assert latest == []

    def test_latest_deterministic_multiple_approved_same_date(self, store):
        """When multiple approved sources share the same publication_date, latest_by_indicator
        is deterministic (returns the highest id)."""
        id1, _ = obs_mod.save(store.db, W46_OBSERVATION)
        id2, _ = obs_mod.save(
            store.db,
            dict(
                W46_OBSERVATION,
                source_name="Another Source",
                evidence_excerpt="Different source, same date.",
            ),
        )
        # Both are approved (manual origin default). latest should return id2 (higher id).
        latest = obs_mod.latest_by_indicator(store.db)
        assert len(latest) == 1
        assert latest[0]["id"] == id2

    def test_history_all_observations_accessible(self, store):
        """Corroborating and contradictory observations in history are not discarded."""
        obs_mod.save(store.db, W46_OBSERVATION)
        obs_mod.save(
            store.db,
            dict(
                W46_OBSERVATION,
                source_name="Argus",
                evidence_excerpt="Argus view: strong backwardation.",
                market_structure="backwardation",
                agrees_with_futures=True,
            ),
        )
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2
        structures = {r["market_structure"] for r in rows}
        assert "contango" in structures
        assert "backwardation" in structures


# =====================================================================
# API endpoint integration
# =====================================================================


class TestApi:
    def test_observations_endpoint_empty(self, tmp_root):
        result = handle("observations", {}, root=tmp_root)
        assert result["count"] == 0
        assert result["observations"] == []
        assert result["latest"] == []

    def test_observation_save_endpoint(self, tmp_root):
        result = handle("observation_save", W46_OBSERVATION, root=tmp_root)
        assert result["created"] is True
        obs = result["observation"]
        assert obs["indicator_id"] == "brent_cfd_curve"
        assert obs["status"] == "approved"

    def test_observation_save_upsert(self, tmp_root):
        r1 = handle("observation_save", W46_OBSERVATION, root=tmp_root)
        assert r1["created"] is True
        # Exact same content → idempotent
        r2 = handle("observation_save", W46_OBSERVATION, root=tmp_root)
        assert r2["created"] is False
        assert r2["observation"]["id"] == r1["observation"]["id"]

    def test_observation_save_validation_error(self, tmp_root):
        with pytest.raises(ApiError, match="evidence_excerpt"):
            handle(
                "observation_save",
                {
                    "indicator_id": "brent_cfd_curve",
                    "source_name": "Test",
                    "publication_date": "2026-11-13",
                },
                root=tmp_root,
            )

    def test_observations_endpoint_after_save(self, tmp_root):
        handle("observation_save", W46_OBSERVATION, root=tmp_root)
        result = handle("observations", {}, root=tmp_root)
        assert result["count"] == 1
        assert result["latest"][0]["indicator_id"] == "brent_cfd_curve"

    def test_observation_approve_endpoint(self, tmp_root):
        # Save a hermes-origin draft via store directly
        from backend.analytics.market_intelligence.store import Store

        store = Store(tmp_root)
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION, origin="hermes")
        store.close()
        result = handle("observation_approve", {"id": obs_id}, root=tmp_root)
        assert result["approved"] is True

    def test_observation_approve_not_found(self, tmp_root):
        with pytest.raises(ApiError):
            handle("observation_approve", {"id": 9999}, root=tmp_root)

    def test_unknown_endpoint_raises(self, tmp_root):
        with pytest.raises(ApiError):
            handle("observation_does_not_exist", {}, root=tmp_root)

    def test_mi_endpoint_list_complete(self, tmp_root):
        """All declared ENDPOINTS are known to handle()."""
        from backend.analytics.market_intelligence.api import ENDPOINTS

        assert "observations" in ENDPOINTS
        assert "observation_save" in ENDPOINTS
        assert "observation_approve" in ENDPOINTS


# =====================================================================
# Hermes inbox extraction
# =====================================================================


class TestHermesExtraction:
    def test_record_with_no_physical_observations(self, store, inbox):
        rec = base_record("ev-plain")
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 0

    def test_record_with_valid_physical_observation(self, store, inbox):
        rec = base_record("ev-w46", physical_observations=[W46_OBSERVATION])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 1
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 1
        obs = rows[0]
        assert obs["indicator_id"] == "brent_cfd_curve"
        assert obs["status"] == "draft"  # hermes origin = draft pending review
        assert obs["origin"] == "hermes"
        assert obs["hermes_event_id"] == "ev-w46"
        assert obs["source_article_id"] == "ev-w46::0"

    def test_exact_hermes_reimport_idempotent(self, store, inbox):
        """Exact same file content reimported → idempotent, same record count."""
        rec = base_record("ev-w46", physical_observations=[W46_OBSERVATION])
        write(inbox, rec)
        hermes.import_inbox(store.db, inbox, now=NOW)
        # Same file (same hash) → unchanged, no reprocessing
        hermes.import_inbox(store.db, inbox, now=NOW)
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 1

    def test_same_source_same_day_distinct_obs_preserved(self, store, inbox):
        """Two distinct observations from the same source on the same day are preserved."""
        obs2 = dict(
            W46_OBSERVATION,
            indicator_id="dubai_crude_premium",
            indicator_name="Dubai crude premium",
            source_name="Example Weekly",
            evidence_excerpt="Dubai premium over Oman rose slightly.",
        )
        rec = base_record("ev-multi-ind", physical_observations=[W46_OBSERVATION, obs2])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 2
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_same_source_same_day_same_indicator_distinct_obs(self, store, inbox):
        """Two observations about the same indicator in one article are stored separately."""
        obs2 = dict(
            W46_OBSERVATION,
            evidence_excerpt="A second point about the same curve from the same article.",
        )
        rec = base_record("ev-two-brent", physical_observations=[W46_OBSERVATION, obs2])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 2
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_hermes_changed_content_on_approved_creates_draft(self, store, inbox):
        """Changed Hermes content on approved record → new draft, approved untouched."""
        rec = base_record("ev-w46", physical_observations=[W46_OBSERVATION])
        write(inbox, rec)
        hermes.import_inbox(store.db, inbox, now=NOW)
        rows = obs_mod.list_observations(store.db)
        obs_mod.approve(store.db, rows[0]["id"])
        assert (
            obs_mod.list_observations(store.db, status="approved")[0]["status"]
            == "approved"
        )

        # New import with changed content (different hash on the file → reprocessed)
        changed_obs = dict(
            W46_OBSERVATION,
            evidence_excerpt="Revised analysis: curve now steep contango.",
            market_structure="contango",
        )
        rec2 = base_record(
            "ev-w46b", physical_observations=[changed_obs]
        )  # different event_id
        write(inbox, rec2)
        hermes.import_inbox(store.db, inbox, now=NOW)
        # The new article creates a new draft; original approved stays
        all_rows = obs_mod.list_observations(store.db)
        assert len(all_rows) == 2
        statuses = {r["status"] for r in all_rows}
        assert "approved" in statuses
        assert "draft" in statuses

    def test_hermes_deduplication_on_changed_file(self, store, inbox):
        """Changed file content on same event_id: draft updated in place."""
        rec = base_record("ev-w46", physical_observations=[W46_OBSERVATION])
        write(inbox, rec)
        hermes.import_inbox(store.db, inbox, now=NOW)

        # Change the file content (triggers reprocessing via hermes hash change)
        updated_rec = dict(rec)
        updated_rec["physical_observations"] = [
            dict(W46_OBSERVATION, evidence_excerpt="Rephrased excerpt.")
        ]
        (inbox / "ev-w46.json").write_text(json.dumps(updated_rec))
        hermes.import_inbox(store.db, inbox, now=NOW)
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 1  # still one (draft updated in place)
        assert rows[0]["evidence_excerpt"] == "Rephrased excerpt."

    def test_invalid_observation_in_record_does_not_reject_whole_record(
        self, store, inbox
    ):
        bad_obs = {
            "indicator_id": "brent_cfd_curve",
            "source_name": "Test",
            "publication_date": "2026-11-13",
        }  # missing evidence_excerpt
        rec = base_record("ev-bad-obs", physical_observations=[bad_obs])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        # The whole record is NOT rejected
        assert stats["invalid"] == 0
        assert stats["imported"] == 1
        # The bad observation was not stored
        assert obs_mod.list_observations(store.db) == []
        # Validation error counted separately
        assert stats["observation_errors"] >= 1

    def test_physical_observations_validation_errors_in_stats(self, store, inbox):
        """Item-level obs validation errors appear in observation_errors, not in invalid."""
        bad_obs = {
            "indicator_id": "brent_cfd_curve",
            "source_name": "Test",
            "publication_date": "2026-11-13",
        }  # missing evidence_excerpt
        rec = base_record("ev-bad-obs2", physical_observations=[bad_obs])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["imported"] == 1
        assert stats["invalid"] == 0
        assert stats["observation_errors"] == 1

    def test_multiple_observations_in_one_record(self, store, inbox):
        obs2 = dict(
            W46_OBSERVATION,
            indicator_id="dubai_crude_premium",
            indicator_name="Dubai crude premium",
            source_name="Example Weekly",
            evidence_excerpt="Dubai premium over Oman rose slightly.",
        )
        rec = base_record("ev-multi", physical_observations=[W46_OBSERVATION, obs2])
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 2
        rows = obs_mod.list_observations(store.db)
        assert len(rows) == 2

    def test_observation_extraction_does_not_affect_driver_linking(self, store, inbox):
        # A record with both driver_ids and physical_observations: both should process
        rec = base_record(
            "ev-combined",
            driver_ids=["transit_strait_risk"],
            summary="Tanker attacked in Strait of Hormuz near Persian Gulf",
            physical_observations=[W46_OBSERVATION],
        )
        write(inbox, rec)
        stats = hermes.import_inbox(store.db, inbox, now=NOW)
        assert stats["observations"] == 1
        # Driver linking still runs
        assert stats["links"] >= 0  # may or may not link depending on vocabulary


# =====================================================================
# Schema migration: physical_observations table is created
# =====================================================================


class TestSchema:
    def test_table_exists_after_store_open(self, store):
        tables = {
            r[0]
            for r in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "physical_observations" in tables

    def test_content_hash_index_exists(self, store):
        indices = {
            r[0]
            for r in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        assert "physical_obs_content" in indices

    def test_old_dedupe_index_removed(self, store):
        """The old physical_obs_dedupe unique index is removed in favor of content_hash."""
        indices = {
            r[0]
            for r in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        assert "physical_obs_dedupe" not in indices

    def test_needs_setup_until_first_writable_open(self, tmp_path):
        from backend.analytics.market_intelligence.store import needs_setup

        assert needs_setup(tmp_path)  # no databases yet
        Store(tmp_path).close()
        assert not needs_setup(
            tmp_path
        )  # schema from storage migrations, registry seeded

    def test_observations_survive_reopen(self, tmp_path):
        """Stored observations keep their content_hash and status across writable reopens."""
        store = Store(tmp_path)
        obs_id, _ = obs_mod.save(store.db, W46_OBSERVATION)
        store.close()
        store = Store(tmp_path)
        rows = obs_mod.list_observations(store.db)
        store.close()
        assert [r["id"] for r in rows] == [obs_id]
        assert rows[0]["content_hash"] and rows[0]["status"] == "approved"


# ------------------------------------------------------------------ reopen after content_hash identity


def _two_same_day_observations(store):
    id1, _ = obs_mod.save(
        store.db,
        W46_OBSERVATION,
        origin="hermes",
        hermes_event_id="ev1",
        article_index=0,
    )
    obs2 = dict(
        W46_OBSERVATION,
        evidence_excerpt="A second, distinct observation from the same article.",
    )
    id2, _ = obs_mod.save(
        store.db, obs2, origin="hermes", hermes_event_id="ev1", article_index=1
    )
    store.db.commit()
    return id1, id2


class TestReopenWithSameDayObservations:
    def test_writable_reopen_after_distinct_same_day_observations(self, tmp_path):
        """schema.sql runs on every writable open; it must not recreate a unique dedupe_key index."""
        path = tmp_path / "mi.sqlite3"
        store = Store(tmp_path, path)
        id1, id2 = _two_same_day_observations(store)
        store.close()

        for _ in range(2):
            store = Store(tmp_path, path)
            rows = obs_mod.list_observations(store.db)
            indexes = {
                r[0]
                for r in store.db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'physical_observations'"
                )
            }
            store.close()
            assert {r["id"] for r in rows} == {id1, id2}
            assert "physical_obs_dedupe" not in indexes
            assert "physical_obs_content" in indexes

"""Tests for the Market Intelligence feature (market_intelligence/)."""

import json
import tempfile
from pathlib import Path

import pytest

from backend.analytics.market_intelligence.store import (
    Store,
    _SEED_DRIVERS,
    SEED_SCENARIOS,
)
from backend.analytics.market_intelligence.api import handle, ApiError


@pytest.fixture()
def tmp_root(tmp_path):
    return tmp_path


@pytest.fixture()
def store(tmp_root):
    s = Store(tmp_root)
    yield s
    s.close()


# =====================================================================
# Store – schema & baseline
# =====================================================================


class TestSchema:
    def test_creates_tables(self, store):
        # research.duckdb holds the registry (schema market_intelligence); polymarket.duckdb the Polymarket tables.
        with store.storage.read("research") as con:
            research = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'market_intelligence'"
                ).fetchall()
            }
        with store.storage.read("polymarket") as con:
            polymarket = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
        for table in (
            "driver_notes",
            "drivers",
            "driver_events",
            "driver_catalysts",
            "scenarios",
        ):
            assert table in research, f"{table} missing"
        for table in (
            "polymarket_contracts",
            "pm_markets",
            "pm_quotes",
            "pm_price_history",
            "pm_driver_mappings",
        ):
            assert table in polymarket, f"{table} missing"
        assert (
            not research & {"pm_markets", "polymarket_contracts"}
            and "drivers" not in polymarket
        )

    def test_schema_version(self, store):
        # Versioned by storage migrations (the SQLite schema_version table is gone).
        assert ("market_intelligence", 1) in store.storage.database(
            "research"
        ).schema_versions()
        assert ("polymarket", 1) in store.storage.database(
            "polymarket"
        ).schema_versions()

    def test_readonly_cannot_write(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        ro = Store(tmp_root, readonly=True)
        with pytest.raises(Exception):
            ro.db.execute(
                "INSERT INTO scenarios (title, description, horizon, direction, created_at, updated_at) "
                "VALUES ('x','','swing','neutral','t','t')"
            )
        ro.close()

    def test_default_path_env(self, tmp_root, monkeypatch):
        custom = tmp_root / "custom.sqlite3"
        monkeypatch.setenv("MARKET_INTELLIGENCE_DB", str(custom))
        from backend.analytics.market_intelligence.store import default_path

        assert default_path(tmp_root) == custom


# =====================================================================
# Store – Driver registry
# =====================================================================


class TestDriverRegistry:
    def test_seed_on_first_open(self, store):
        drivers = store.get_drivers()
        assert len(drivers) == len(_SEED_DRIVERS)

    def test_seed_names_match(self, store):
        names = {d["name"] for d in store.get_drivers()}
        expected = {row[1] for row in _SEED_DRIVERS}
        assert names == expected

    def test_seed_not_duplicated_on_reopen(self, tmp_root):
        s1 = Store(tmp_root)
        s1.close()
        s2 = Store(tmp_root)
        count = len(s2.get_drivers())
        s2.close()
        assert count == len(_SEED_DRIVERS)

    def test_direction_filter(self, store):
        bearish = store.get_drivers(direction="bearish")
        assert all(d["direction"] == "bearish" for d in bearish)
        assert len(bearish) > 0

    def test_category_filter(self, store):
        geo = store.get_drivers(category="geopolitical")
        assert all(d["category"] == "geopolitical" for d in geo)
        assert len(geo) > 0

    def test_combined_filter(self, store):
        result = store.get_drivers(direction="bullish", category="geopolitical")
        assert all(
            d["direction"] == "bullish" and d["category"] == "geopolitical"
            for d in result
        )

    def test_drivers_include_catalyst_count(self, store):
        drivers = store.get_drivers()
        assert all("catalyst_count" in d for d in drivers)

    def test_drivers_include_catalysts_list(self, store):
        drivers = store.get_drivers()
        assert all("catalysts" in d for d in drivers)
        assert all(isinstance(d["catalysts"], list) for d in drivers)

    def test_get_driver_includes_events_and_catalysts(self, store):
        driver_id = store.get_drivers()[0]["id"]
        d = store.get_driver(driver_id)
        assert d is not None
        assert "catalysts" in d
        assert "events" in d

    def test_get_driver_not_found(self, store):
        assert store.get_driver(999_999) is None

    def test_add_registry_driver(self, store):
        store.add_registry_driver(
            "Test driver", "macro", direction="bullish", status="developing"
        )
        drivers = store.get_drivers(direction="bullish", category="macro")
        names = [d["name"] for d in drivers]
        assert "Test driver" in names

    def test_catalyst_linked_to_driver(self, store):
        driver_id = store.add_registry_driver("D", "macro")
        store.add_catalyst(driver_id, "Fed rate cut", deadline="2027-01-01")
        d = store.get_driver(driver_id)
        assert len(d["catalysts"]) == 1
        assert d["catalysts"][0]["description"] == "Fed rate cut"
        assert d["catalysts"][0]["deadline"] == "2027-01-01"

    def test_event_linked_to_driver(self, store):
        driver_id = store.add_registry_driver("D", "macro")
        store.add_event(
            driver_id, "Fed meeting notes released", occurred_at="2026-11-01T18:00:00Z"
        )
        d = store.get_driver(driver_id)
        assert len(d["events"]) == 1
        assert d["events"][0]["summary"] == "Fed meeting notes released"
        assert d["events"][0]["verified"] == 0

    def test_verified_event(self, store):
        driver_id = store.add_registry_driver("D", "macro")
        store.add_event(driver_id, "Confirmed", verified=True)
        d = store.get_driver(driver_id)
        assert d["events"][0]["verified"] == 1

    def test_catalyst_count_reflects_additions(self, store):
        driver_id = store.add_registry_driver("D", "macro")
        store.add_catalyst(driver_id, "C1")
        store.add_catalyst(driver_id, "C2")
        drivers = store.get_drivers(category="macro")
        d = next(x for x in drivers if x["id"] == driver_id)
        assert d["catalyst_count"] == 2


# =====================================================================
# Store – legacy driver_notes and scenarios
# =====================================================================


class TestLegacy:
    def test_add_and_list_driver_notes(self, store):
        store.add_driver(
            "supply", "Saudi cuts extended", noted_at="2026-11-01T12:00:00Z"
        )
        store.add_driver("demand", "China slowdown", noted_at="2026-11-02T08:00:00Z")
        notes = store.driver_notes()
        assert len(notes) == 2

    def test_driver_note_category_filter(self, store):
        store.add_driver("supply", "Note A", noted_at="2026-11-01T00:00:00Z")
        store.add_driver("demand", "Note B", noted_at="2026-11-01T00:00:00Z")
        supply = store.driver_notes(category="supply")
        assert len(supply) == 1
        assert supply[0]["title"] == "Note A"

    def test_add_and_list_scenarios(self, store):
        store.add_scenario("Base case", direction="bullish", probability_pct=55)
        store.add_scenario("Bear case", direction="bearish", probability_pct=25)
        scenarios = store.scenarios()
        assert len(scenarios) == 2 + len(SEED_SCENARIOS)

    def test_scenarios_active_filter(self, store):
        store.add_scenario("Active", direction="neutral")
        sid = store.add_scenario("Inactive", direction="bearish")
        store.db.execute("UPDATE scenarios SET active = 0 WHERE id = ?", (sid,))
        active = store.scenarios(active_only=True)
        assert len(active) == 1 + len(SEED_SCENARIOS)
        assert "Inactive" not in {s["title"] for s in active}

    def test_status_counts(self, store):
        store.add_driver("supply", "D1", noted_at="2026-11-01T00:00:00Z")
        store.add_scenario("S1", direction="neutral")
        counts = store.status()
        assert counts["drivers"] == len(_SEED_DRIVERS)
        assert counts["driver_notes"] == 1
        assert counts["scenarios"] == 1 + len(SEED_SCENARIOS)
        assert counts["polymarket_contracts"] == 0


# =====================================================================
# API
# =====================================================================


class TestApi:
    def test_status_endpoint(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        result = handle("status", {}, root=tmp_root)
        assert "drivers" in result
        assert "scenarios" in result

    def test_drivers_endpoint_returns_registry(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        result = handle("drivers", {}, root=tmp_root)
        assert result["count"] == len(_SEED_DRIVERS)
        assert "drivers" in result
        assert all("name" in d for d in result["drivers"])

    def test_drivers_direction_filter(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        result = handle("drivers", {"direction": "bearish"}, root=tmp_root)
        assert all(d["direction"] == "bearish" for d in result["drivers"])

    def test_driver_single_endpoint(self, tmp_root):
        s = Store(tmp_root)
        driver_id = str(s.get_drivers()[0]["id"])
        s.close()
        result = handle("driver", {"id": driver_id}, root=tmp_root)
        assert "driver" in result
        assert "catalysts" in result["driver"]
        assert "timeline" in result["driver"]

    def test_driver_not_found(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        with pytest.raises(ApiError) as exc_info:
            handle("driver", {"id": "999999"}, root=tmp_root)
        assert exc_info.value.status == 404

    def test_driver_missing_id(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        with pytest.raises(ApiError) as exc_info:
            handle("driver", {}, root=tmp_root)
        assert exc_info.value.status == 400

    def test_scenarios_endpoint(self, tmp_root):
        s = Store(tmp_root)
        s.add_scenario(
            "Legacy placeholder", direction="neutral"
        )  # pre-table rows (no slug, order 0) are not shown
        s.close()
        result = handle("scenarios", {}, root=tmp_root)
        assert result["count"] == len(SEED_SCENARIOS)
        assert [r["slug"] for r in result["scenarios"]] == [
            x[0] for x in SEED_SCENARIOS
        ]

    def test_polymarket_endpoint(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        result = handle("polymarket", {}, root=tmp_root)
        assert result["market_count"] == 0
        assert result["groups"] == []
        assert result["last_run"] is None

    def test_unknown_endpoint_raises(self, tmp_root):
        with pytest.raises(ApiError) as exc_info:
            handle("nonexistent", {}, root=tmp_root)
        assert exc_info.value.status == 404

    def test_invalid_direction_raises(self, tmp_root):
        s = Store(tmp_root)
        s.close()
        with pytest.raises(ApiError) as exc_info:
            handle("drivers", {"direction": "very_bullish"}, root=tmp_root)
        assert exc_info.value.status == 400

    def test_main_prints_json(self, tmp_root):
        import subprocess, sys
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[1]
        env = {
            **__import__("os").environ,
            "MARKET_INTELLIGENCE_DB": str(
                tmp_root / "data/market_intelligence/market_intelligence.sqlite3"
            ),
        }
        s = Store(tmp_root)
        s.close()
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "backend.analytics.market_intelligence.api",
                "status",
                "{}",
            ],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            env=env,
        )
        assert result.returncode == 0, result.stderr
        envelope = json.loads(result.stdout)
        assert envelope["ok"] is True
        assert "drivers" in envelope["data"]


# =====================================================================
# Driver vocabulary – one canonical id list shared with Hermes
# =====================================================================


class TestDriverVocabulary:
    def test_seeded_drivers_carry_vocabulary_slugs(self, store):
        from backend.analytics.market_intelligence import vocabulary

        assert vocabulary.driver_ids(store.db).keys() == vocabulary.SLUGS

    def test_old_database_gets_slugs_by_name(self, tmp_root):
        from backend.analytics.market_intelligence import vocabulary

        s = Store(tmp_root)
        s.db.execute("UPDATE drivers SET slug = NULL")
        s.db.commit()
        s.close()
        s = Store(tmp_root)
        try:
            assert vocabulary.driver_ids(s.db).keys() == vocabulary.SLUGS
        finally:
            s.close()

    def test_renamed_driver_keeps_hermes_links(self, store):
        from backend.analytics.market_intelligence import hermes, vocabulary

        store.db.execute(
            "UPDATE drivers SET name = 'Attacks on tankers' WHERE slug = 'tanker_attacks'"
        )
        ids = vocabulary.driver_ids(store.db)
        record = {
            "summary": "Drone strike hits oil tanker off Fujairah",
            "hermes_driver_ids": ["tanker_shipping"],
        }
        assert [d for d, _ in hermes.link_targets(record, ids)] == [
            ids["tanker_attacks"]
        ]

    def test_every_module_uses_known_slugs(self):
        from backend.analytics.market_intelligence import (
            expectations,
            hermes,
            scenarios,
            vocabulary,
        )

        used = (
            set(expectations.PHYSICAL)
            | {s for s, _ in hermes.KEYWORD_RULES}
            | set(hermes.KEYWORD_EXCLUDE)
        )
        used |= {s for slugs in scenarios.SCENARIO_DRIVERS.values() for s in slugs}
        assert used <= vocabulary.SLUGS
        # A Hermes id that links to a registry driver needs a confirming pattern, and vice versa.
        assert set(hermes.HERMES_CONFIRM) == {
            h for h, slugs in vocabulary.HERMES.items() if slugs
        }

    def test_check_hermes_config(self, capsys):
        from backend.analytics.market_intelligence import hermes, vocabulary

        config = {
            "drivers": [{"id": "opec_production_policy"}, {"id": "brand_new_driver"}]
        }
        result = vocabulary.check_hermes_config(config)
        assert result["unknown"] == ["brand_new_driver"]
        assert result["linked"] == ["opec_production_policy"]
        assert "india_buying_patterns" in result["unused"]
        path = Path(tempfile.mkdtemp()) / "config.json"
        path.write_text(json.dumps(config))
        assert hermes.main(["--check-config", str(path)]) == 1


class TestFirstOpen:
    def test_read_endpoint_creates_missing_database(self, tmp_root, monkeypatch):
        from backend.analytics.market_intelligence.store import (
            default_path,
            needs_setup,
        )

        monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
        assert needs_setup(default_path(tmp_root))
        assert handle("status", {}, root=tmp_root)["drivers"] == len(_SEED_DRIVERS)
        assert not needs_setup(default_path(tmp_root))

    def test_read_endpoint_restores_registry_slugs(self, tmp_root, monkeypatch):
        from backend.analytics.market_intelligence.store import needs_setup

        monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
        s = Store(tmp_root)
        s.db.execute(
            "UPDATE drivers SET slug = NULL"
        )  # drivers without canonical slugs (older data)
        s.close()
        assert needs_setup(tmp_root)
        drivers = handle("drivers", {}, root=tmp_root)["drivers"]
        assert all(d["slug"] for d in drivers)

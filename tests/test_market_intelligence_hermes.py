"""Hermes inbox importer, Polymarket catalyst links and the Drivers read model (no network, temp databases)."""

from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

import backend.storage as storage

from backend.analytics.market_intelligence import drivers_view, hermes
from backend.analytics.market_intelligence.api import ApiError, handle
from backend.analytics.market_intelligence.catalysts import link_polymarket_catalysts
from backend.analytics.market_intelligence.prices import WtiBars, trade_date
from backend.analytics.market_intelligence.store import Store

NOW = datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def record(
    event_id,
    summary,
    published=NOW - timedelta(hours=6),
    driver_ids=("transit_strait_risk",),
    **extra,
):
    base = {
        "schema_version": "hermes-mi/1",
        "event_id": event_id,
        "hermes_run_id": "news-v2-test",
        "written_at": iso(NOW),
        "source_url": f"https://example.com/{event_id}",
        "source_name": f"src-{event_id}",
        "source_type": "rss",
        "published_at": iso(published),
        "summary": summary,
        "driver_ids": list(driver_ids),
        "event_type": "actual_event",
        "wti_direction": "bullish",
        "novelty": "new",
        "verification_status": "single_source",
        "catalysts": [],
        "catalyst_probability_direction": "unknown",
        "physical_supply_confirmed": False,
        "proposed_driver_name": None,
        "claim_confidence": 0.7,
        "source_quality": 0.6,
        "oil_impact_direction": 1,
        "oil_impact_magnitude": 3.0,
    }
    base.update(extra)
    return base


def write(inbox, rec, name=None):
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / (name or f"{rec['event_id']}.json")
    path.write_text(json.dumps(rec, indent=2) if not isinstance(rec, str) else rec)
    return path


def snapshot(inbox):
    return {
        p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(inbox.iterdir())
    }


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


def run(store, inbox):
    return hermes.import_inbox(store.db, inbox, now=NOW)


def developments(store, name):
    return store.db.execute(
        """SELECT e.* FROM driver_events e JOIN drivers d ON d.id = e.driver_id
                               WHERE d.name = ? ORDER BY e.occurred_at""",
        (name,),
    ).fetchall()


HORMUZ_A = "UKMTO reports explosion at tanker waterline in Strait of Hormuz; vessel Marlin Luanda damaged, crew safe"
HORMUZ_B = "Tanker Marlin Luanda hit by explosion at waterline in the Strait of Hormuz, UKMTO says crew are safe"
HORMUZ_C = "Iran navy seizes Greek-flagged VLCC Aegean Star near Strait of Hormuz after boarding by helicopter"


# ------------------------------------------------------------------ idempotency and duplicates
class TestImport:
    def test_import_links_and_is_idempotent(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        first = run(store, inbox)
        assert first["imported"] == 1 and first["links"] >= 1 and first["invalid"] == 0
        counts = [
            store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "hermes_records",
                "driver_events",
                "driver_event_reports",
                "mi_review_queue",
                "driver_catalysts",
            )
        ]
        again = run(store, inbox)
        assert (
            again["imported"] == 0 and again["unchanged"] == 1 and again["links"] == 0
        )
        assert counts == [
            store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "hermes_records",
                "driver_events",
                "driver_event_reports",
                "mi_review_queue",
                "driver_catalysts",
            )
        ]
        names = {
            r["name"]
            for r in store.db.execute("""SELECT DISTINCT d.name FROM driver_event_reports l
                                                       JOIN drivers d ON d.id = l.driver_id""")
        }
        assert {"Hormuz normalization", "Tanker attacks"} <= names

    def test_last_success_ignores_unfinished_run(self, store, inbox):
        assert drivers_view.last_import(store.db)["last_success_at"] is None
        write(inbox, record("ev-a", HORMUZ_A))
        run(store, inbox)
        done = drivers_view.last_import(store.db)["last_success_at"]
        assert done is not None
        store.db.execute(
            "INSERT INTO hermes_runs (started_at, inbox) VALUES ('2099-01-01T00:00:00Z', 'x')"
        )  # crashed run
        status = drivers_view.last_import(store.db)
        assert (
            status["last_success_at"] == done
            and status["last_run_at"] == "2099-01-01T00:00:00Z"
        )

    def test_duplicate_reports_share_one_development(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        write(inbox, record("ev-b", HORMUZ_B, published=NOW - timedelta(hours=3)))
        write(inbox, record("ev-c", HORMUZ_C, published=NOW - timedelta(hours=2)))
        stats = run(store, inbox)
        assert stats["duplicates"] >= 1
        devs = developments(store, "Hormuz normalization")
        assert len(devs) == 2  # Marlin Luanda (2 reports) and the VLCC seizure
        marlin = next(d for d in devs if "Marlin" in d["summary"])
        assert marlin["report_count"] == 2
        assert marlin["verification"] == "corroborated"  # two independent sources
        assert marlin["summary"] == HORMUZ_A  # earliest report names the development
        assert marlin["last_reported_at"] > marlin["occurred_at"]

    def test_duplicate_arriving_in_a_later_run_joins_existing_development(
        self, store, inbox
    ):
        write(inbox, record("ev-a", HORMUZ_A))
        run(store, inbox)
        write(inbox, record("ev-b", HORMUZ_B, published=NOW - timedelta(hours=3)))
        stats = run(store, inbox)
        assert (
            stats["imported"] == 1
            and stats["developments"] == 0
            and stats["duplicates"] >= 1
        )
        assert len(developments(store, "Hormuz normalization")) == 1

    def test_same_story_outside_window_is_a_new_development(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A, published=NOW - timedelta(days=5)))
        write(inbox, record("ev-b", HORMUZ_B))
        run(store, inbox)
        assert len(developments(store, "Hormuz normalization")) == 2

    def test_same_source_url_is_a_duplicate(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A, source_url="https://example.com/same"))
        write(
            inbox,
            record(
                "ev-b",
                "Hormuz: follow-up on the incident",
                source_url="https://example.com/same",
                published=NOW - timedelta(hours=1),
            ),
        )
        run(store, inbox)
        assert [
            d["report_count"] for d in developments(store, "Hormuz normalization")
        ] == [2]

    def test_changed_file_updates_record_without_new_development(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        run(store, inbox)
        write(
            inbox,
            record("ev-a", HORMUZ_A + " (updated)", verification_status="corroborated"),
        )
        stats = run(store, inbox)
        assert stats["updated"] == 1 and stats["developments"] == 0
        rec = store.db.execute(
            "SELECT revisions, verification_status FROM hermes_records WHERE event_id = 'ev-a'"
        ).fetchone()
        assert tuple(rec) == (1, "corroborated")
        dev = developments(store, "Hormuz normalization")[0]
        assert (
            dev["summary"].endswith("(updated)")
            and dev["verification"] == "corroborated"
        )

    def test_inbox_is_never_modified(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        write(inbox, "{not json", name="broken.json")
        (inbox / ".gitkeep").write_text("")
        before = snapshot(inbox)
        run(store, inbox)
        run(store, inbox)
        assert snapshot(inbox) == before

    def test_missing_inbox_is_empty_run(self, store, tmp_path):
        stats = hermes.import_inbox(store.db, tmp_path / "nope", now=NOW)
        assert stats["files"] == 0 and stats["imported"] == 0

    def test_dry_run_writes_nothing(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        stats = hermes.import_inbox(store.db, inbox, now=NOW, dry_run=True)
        assert stats["imported"] == 1
        assert (
            store.db.execute("SELECT COUNT(*) FROM hermes_records").fetchone()[0] == 0
        )


# ------------------------------------------------------------------ validation
class TestInvalidRecords:
    @pytest.mark.parametrize(
        "change, message",
        [
            ({"schema_version": "hermes-mi/2"}, "schema_version"),
            ({"event_id": "other-id"}, "does not match"),
            ({"published_at": "yesterday"}, "published_at"),
            ({"published_at": "2026-11-12T10:00:00"}, "time zone"),
            ({"published_at": iso(NOW + timedelta(days=3))}, "out of range"),
            ({"summary": "  "}, "summary"),
            ({"driver_ids": "transit_strait_risk"}, "driver_ids"),
            ({"wti_direction": "up"}, "wti_direction"),
            ({"novelty": None}, "novelty"),
            ({"verification_status": "maybe"}, "verification_status"),
            ({"event_type": "rumour"}, "event_type"),
            ({"claim_confidence": 7}, "claim_confidence"),
            ({"oil_impact_direction": 2}, "oil_impact_direction"),
            ({"physical_supply_confirmed": "yes"}, "physical_supply_confirmed"),
            ({"source_url": "javascript:alert(1)"}, "source_url"),
            ({"catalysts": [{"deadline": "2026-12-01"}]}, "catalyst"),
        ],
    )
    def test_rejected_with_reason(self, store, inbox, change, message):
        rec = record("ev-x", HORMUZ_A)
        rec.update(change)
        write(inbox, rec, name="ev-x.json")
        stats = run(store, inbox)
        assert stats["invalid"] == 1 and stats["imported"] == 0
        errors = json.loads(
            store.db.execute("SELECT errors FROM hermes_rejects").fetchone()[0]
        )
        assert any(message in e for e in errors), errors
        assert (
            store.db.execute("SELECT COUNT(*) FROM driver_event_reports").fetchone()[0]
            == 0
        )

    def test_missing_fields_and_non_objects(self, store, inbox):
        rec = record("ev-x", HORMUZ_A)
        for key in ("summary", "published_at", "driver_ids", "wti_direction"):
            rec.pop(key)
        write(inbox, rec)
        write(inbox, "[1, 2]", name="ev-list.json")
        write(inbox, '{"event_id": ', name="ev-trunc.json")
        write(inbox, "x" * (hermes.MAX_FILE_BYTES + 1), name="ev-big.json")
        stats = run(store, inbox)
        assert stats["invalid"] == 4 and stats["imported"] == 0
        assert (
            store.db.execute("SELECT COUNT(*) FROM hermes_rejects").fetchone()[0] == 4
        )

    def test_rejects_recorded_once_and_temp_files_ignored(self, store, inbox):
        write(inbox, "{bad", name="ev-bad.json")
        write(inbox, json.dumps(record("ev-t", HORMUZ_A)), name="tmpabc.tmp")
        run(store, inbox)
        stats = run(store, inbox)
        assert stats["files"] == 1
        assert (
            store.db.execute("SELECT COUNT(*) FROM hermes_rejects").fetchone()[0] == 1
        )

    def test_invalid_new_version_keeps_valid_record(self, store, inbox):
        write(inbox, record("ev-a", HORMUZ_A))
        run(store, inbox)
        write(inbox, record("ev-a", HORMUZ_A, wti_direction="sideways"))
        stats = run(store, inbox)
        assert stats["invalid"] == 1
        assert (
            store.db.execute(
                "SELECT wti_direction FROM hermes_records WHERE event_id = 'ev-a'"
            ).fetchone()[0]
            == "bullish"
        )

    def test_one_bad_file_does_not_block_others(self, store, inbox):
        write(inbox, "{bad", name="ev-bad.json")
        write(inbox, record("ev-a", HORMUZ_A))
        stats = run(store, inbox)
        assert stats["invalid"] == 1 and stats["imported"] == 1


# ------------------------------------------------------------------ linking and review queue
class TestLinking:
    def test_hermes_id_needs_confirming_text(self, store, inbox):
        # Hermes tags this us_crude_production because "us" appears; it is a Russian refinery fire.
        write(
            inbox,
            record(
                "ev-a",
                "Fires reported at Samara oil refinery after a drone attack, us officials say",
                driver_ids=("us_crude_production",),
            ),
        )
        write(
            inbox,
            record(
                "ev-b",
                "U.S. crude production hit a record 13.9 million bpd in the Permian, EIA said",
                driver_ids=("us_crude_production",),
            ),
        )
        run(store, inbox)
        assert [d["summary"][:4] for d in developments(store, "US production")] == [
            "U.S."
        ]
        assert (
            len(developments(store, "Oil infrastructure damage")) == 1
        )  # keyword rule picks up the refinery

    def test_us_iran_rules_read_details_and_actor_aliases(self, store, inbox):
        # Real shape (Hermes event-17326fcc): the 180-character summary names neither the ceasefire nor Washington;
        # the full text in details does.
        write(
            inbox,
            record(
                "ev-a",
                "Egypt warns of renewed US-Iran escalation Egyptian Foreign Minister said he was "
                '"extremely worried"',
                driver_ids=("iran_sanctions",),
                details="Renewed escalation in the war between the United States and Iran would be more "
                "dangerous. A temporary agreement reached in June did not secure a lasting "
                "ceasefire. Iran has proposed that Washington lift its blockade of Iranian ports "
                "in exchange for Tehran reopening the waterway.",
            ),
        )
        write(
            inbox,
            record(
                "ev-b",
                "Tehran says Washington accepted a ceasefire extension",
                driver_ids=(),
            ),
        )
        write(
            inbox,
            record(
                "ev-c", "Iran says tankers struck in Hormuz amid fears of new US attack"
            ),
        )
        run(store, inbox)
        assert len(developments(store, "US–Iran ceasefire")) == 2
        assert (
            len(developments(store, "US–Iran military escalation")) == 2
        )  # ev-a and ev-c

    def test_us_iran_rules_need_both_actors_in_context(self, store, inbox):
        for i, text in enumerate(
            [
                # "us" as a pronoun is not the United States.
                "Iranian media told us the airstrikes on the refinery in Yemen continued",
                # A bare war reference next to an unrelated U.S. mention is not a US–Iran escalation.
                "Saudi output is back near pre-war levels after the Iran war; U.S. fuel prices hit records",
                # A Russia/Ukraine ceasefire is not a US–Iran ceasefire.
                "Ukraine strikes Russian oil terminal after Trump energy ceasefire collapsed",
            ]
        ):
            write(inbox, record(f"ev-{i}", text, driver_ids=()))
        run(store, inbox)
        for name in (
            "US–Iran ceasefire",
            "US–Iran military escalation",
            "US–Iran peace agreement",
        ):
            assert developments(store, name) == []

    def test_details_do_not_widen_bare_term_rules(self, store, inbox):
        # A passing Hormuz mention in the body does not make a Yanbu pipeline strike a Hormuz development.
        write(
            inbox,
            record(
                "ev-a",
                "Explosion reported at Saudi pumping station No. 11 on the East-West pipeline",
                driver_ids=("geopolitical_supply_risk", "transit_strait_risk"),
                details="The pipeline carries crude to Yanbu to bypass the Strait of Hormuz.",
            ),
        )
        run(store, inbox)
        assert developments(store, "Hormuz normalization") == []
        assert len(developments(store, "Oil infrastructure damage")) == 1

    def test_labour_strike_is_not_infrastructure_damage(self, store, inbox):
        write(
            inbox,
            record(
                "ev-a",
                "Apache workers back strike action that could disrupt the Forties oil pipeline",
                driver_ids=("geopolitical_supply_risk",),
            ),
        )
        run(store, inbox)
        assert developments(store, "Oil infrastructure damage") == []

    def test_unmatched_and_proposed_go_to_review(self, store, inbox):
        write(
            inbox,
            record(
                "ev-a",
                "Murphy Oil signs four production sharing contracts offshore Cameroon",
                driver_ids=(),
                proposed_driver_name="murphy_oil_signs_four_production",
            ),
        )
        write(
            inbox,
            record(
                "ev-b",
                "Russian Urals discount to Brent narrows as India buys more",
                driver_ids=("russia_ukraine_conflict", "india_buying_patterns"),
            ),
        )
        run(store, inbox)
        queue = drivers_view.review_queue(store.db)
        keys = {g["item_key"]: g for g in queue["groups"]}
        assert set(keys) == {
            "(no Hermes driver)",
            "russia_ukraine_conflict,india_buying_patterns",
        }
        assert keys["(no Hermes driver)"]["proposed_drivers"] == [
            "murphy_oil_signs_four_production"
        ]
        assert (
            store.db.execute(
                "SELECT link_status FROM hermes_records WHERE event_id = 'ev-a'"
            ).fetchone()[0]
            == "review"
        )
        assert drivers_view.review_open_count(store.db) == 2
        assert (
            drivers_view.decide_review(
                store.db, "unmatched_event", "(no Hermes driver)", "dismiss"
            )
            == 1
        )
        assert drivers_view.review_open_count(store.db) == 1
        run(store, inbox)  # re-import does not reopen or duplicate
        assert drivers_view.review_open_count(store.db) == 1

    def test_linked_record_with_proposal_is_not_queued(self, store, inbox):
        write(
            inbox,
            record(
                "ev-a",
                "Drone strike on Aramco Shaybah oil field sparks fire",
                driver_ids=(),
                proposed_driver_name="drone_strike_aramco_shaybah_field",
            ),
        )
        run(store, inbox)
        assert drivers_view.review_open_count(store.db) == 0
        assert len(developments(store, "Oil infrastructure damage")) == 1

    def test_hermes_catalysts_deduplicated_but_deadlines_distinct(self, store, inbox):
        cat = {
            "description": "OPEC+ meeting decides January quotas",
            "deadline": "2026-11-30",
        }
        text = "OPEC+ delegates say Saudi Arabia wants to keep output quotas unchanged at the November 30 meeting"
        write(
            inbox,
            record(
                "ev-a", text, driver_ids=("opec_production_policy",), catalysts=[cat]
            ),
        )
        write(
            inbox,
            record(
                "ev-b",
                text + " (Example News)",
                driver_ids=("opec_production_policy",),
                catalysts=[
                    "OPEC+ meeting decides January quotas",
                    dict(cat),
                    dict(cat, deadline="2026-12-07"),
                ],
                published=NOW - timedelta(hours=2),
            ),
        )
        run(store, inbox)
        rows = store.db.execute(
            "SELECT description, deadline, probability_pct FROM driver_catalysts WHERE origin = 'hermes' ORDER BY deadline"
        ).fetchall()
        assert [r["deadline"] for r in rows] == [None, "2026-11-30", "2026-12-07"]
        assert all(r["probability_pct"] is None for r in rows)
        assert len(developments(store, "OPEC+ supply")) == 1


# ------------------------------------------------------------------ Polymarket catalysts
def add_market(
    db,
    mid,
    question,
    deadline,
    closed=0,
    group="hormuz normal",
    resolved=None,
    prices='["0.4","0.6"]',
):
    now = iso(NOW)
    db.execute(
        "INSERT OR IGNORE INTO pm_events (id, slug, title, url, first_seen, last_seen) VALUES (?,?,?,?,?,?)",
        ("e1", "e1", "Hormuz", "https://polymarket.com/event/e1", now, now),
    )
    db.execute(
        """INSERT INTO pm_markets (id, event_id, slug, question, rules, outcomes, token_ids, outcome_prices, deadline,
                  closed, resolved_outcome, last_trade, url, category, relevance, group_key, quality, first_seen, last_seen, raw)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            mid,
            "e1",
            f"m{mid}",
            question,
            f"Resolves Yes if {question}",
            '["Yes","No"]',
            json.dumps([f"t{mid}", f"n{mid}"]),
            prices,
            deadline,
            closed,
            resolved,
            0.4,
            f"https://polymarket.com/m{mid}",
            "hormuz_shipping",
            3,
            group,
            "good",
            now,
            now,
            "{}",
        ),
    )


def add_mapping(db, mid, driver="Hormuz normalization", status="approved"):
    driver_id = db.execute(
        "SELECT id FROM drivers WHERE name = ?", (driver,)
    ).fetchone()[0]
    db.execute(
        "INSERT INTO pm_driver_mappings (market_id, driver_id, source, status, created_at) VALUES (?,?,?,?,?)",
        (mid, driver_id, "rules", status, iso(NOW)),
    )
    return driver_id


class TestPolymarketCatalysts:
    def test_only_approved_future_markets_become_catalysts(self, store):
        db = store.db
        add_market(
            db, "1", "Hormuz traffic normal by November 30?", "2026-11-30T12:00:00Z"
        )
        add_market(
            db, "2", "Hormuz traffic normal by December 31?", "2026-12-31T12:00:00Z"
        )
        add_market(
            db,
            "3",
            "Hormuz traffic normal by November 8?",
            "2026-11-08T12:00:00Z",
            closed=1,
            resolved="No",
        )
        add_market(
            db, "4", "Hormuz traffic normal by January 31?", "2027-01-31T12:00:00Z"
        )
        driver_id = add_mapping(db, "1")
        add_mapping(db, "2")
        add_mapping(db, "3")
        add_mapping(db, "4", status="suggested")
        stats = link_polymarket_catalysts(db, NOW)
        assert stats["created"] == 2 and stats["skipped_closed"] == 1
        rows = db.execute(
            "SELECT market_id, deadline, probability_pct FROM driver_catalysts WHERE driver_id = ? AND origin = 'polymarket' ORDER BY deadline",
            (driver_id,),
        ).fetchall()
        assert [r["market_id"] for r in rows] == [
            "1",
            "2",
        ]  # same group, different deadlines: kept apart
        assert all(r["probability_pct"] is None for r in rows)
        assert link_polymarket_catalysts(db, NOW)["created"] == 0  # idempotent

    def test_rejected_mapping_deactivates_and_reapproval_restores(self, store):
        db = store.db
        add_market(
            db, "1", "Hormuz traffic normal by November 30?", "2026-11-30T12:00:00Z"
        )
        add_mapping(db, "1")
        link_polymarket_catalysts(db, NOW)
        db.execute("UPDATE pm_driver_mappings SET status = 'rejected'")
        assert link_polymarket_catalysts(db, NOW)["deactivated"] == 1
        db.execute("UPDATE pm_driver_mappings SET status = 'approved'")
        assert link_polymarket_catalysts(db, NOW)["reactivated"] == 1

    def test_driver_list_shows_probability_and_history_changes(self, store, tmp_path):
        db = store.db
        add_market(
            db, "1", "Hormuz traffic normal by November 30?", "2026-11-30T12:00:00Z"
        )
        add_market(
            db, "2", "Hormuz traffic normal by December 31?", "2026-12-31T12:00:00Z"
        )
        add_mapping(db, "1")
        add_mapping(db, "2")
        now_t = int(NOW.timestamp())
        db.executemany(
            "INSERT INTO pm_price_history (token_id, t, p, captured_at) VALUES (?,?,?,?)",
            [
                ("t1", now_t - 8 * 86400, 0.20, iso(NOW)),
                ("t1", now_t - 86400 - 60, 0.30, iso(NOW)),
                ("t1", now_t - 60, 0.42, iso(NOW)),
            ],
        )
        db.execute(
            "INSERT INTO pm_quotes (token_id, observed_at, market_id, bid, ask, mid, spread) VALUES ('t1', ?, '1', 0.41, 0.43, 0.42, 0.02)",
            (iso(NOW),),
        )
        link_polymarket_catalysts(db, NOW)
        db.commit()
        hormuz = next(
            d
            for d in drivers_view.driver_list(db, tmp_path, now=NOW)["drivers"]
            if d["name"] == "Hormuz normalization"
        )
        m1, m2 = hormuz["markets"]
        assert (
            m1["probability"] == pytest.approx(0.42)
            and m1["probability_basis"] == "midpoint"
        )
        assert m1["change_1d"] == pytest.approx(0.12) and m1[
            "change_7d"
        ] == pytest.approx(0.22)
        assert (
            m2["change_1d"] is None and m2["change_7d"] is None
        )  # no stored history: no change invented
        assert m1["deadline"] != m2["deadline"] and m1["rules"] != m2["rules"]

    def test_no_market_means_no_probability(self, store, tmp_path):
        result = drivers_view.driver_list(store.db, tmp_path, now=NOW)
        for d in result["drivers"]:
            assert d["markets"] == [] and all(
                c["market"] is None for c in d["catalysts"]
            )
            assert all(c["probability_pct"] is None for c in d["catalysts"])

    def test_mapping_approval_through_api_creates_catalyst(self, tmp_path):
        s = Store(tmp_path)
        add_market(
            s.db, "1", "Hormuz traffic normal by November 30?", "2099-11-30T12:00:00Z"
        )
        add_mapping(s.db, "1", status="suggested")
        s.db.commit()
        mapping_id = s.db.execute("SELECT id FROM pm_driver_mappings").fetchone()[0]
        s.close()
        result = handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "approve"},
            root=tmp_path,
        )
        assert result["catalysts"]["created"] == 1

    def test_a_recovered_negative_mapping_id_can_be_reviewed(self, tmp_path):
        # Mappings recovered from archived generations carry negative ids (maintenance/history_recovery).
        s = Store(tmp_path)
        add_market(
            s.db, "1", "Hormuz traffic normal by November 30?", "2099-11-30T12:00:00Z"
        )
        add_mapping(s.db, "1", status="suggested")
        s.db.execute("UPDATE pm_driver_mappings SET id = -3")
        s.db.commit()
        s.close()
        result = handle(
            "polymarket_mapping", {"id": -3, "decision": "approve"}, root=tmp_path
        )
        assert result["mapping"]["id"] == -3


# ------------------------------------------------------------------ WTI moves (read-only price data)
def price_db(root, bars):
    """CL daily bars in the root's ibkr.duckdb (fixture rows via SQL)."""
    con_ids = {}
    with storage.for_root(root).write("ibkr") as db:
        for day, sym, month, exp, close in bars:
            db.execute(
                "INSERT INTO futures_daily_bars (con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at) "
                "VALUES (?, ?, 'TRADES', 0, 'CL', ?, ?, ?, ?, ?, 'x', 'x')",
                [
                    con_ids.setdefault(sym, len(con_ids) + 1),
                    day,
                    sym,
                    sym,
                    month,
                    exp,
                    close,
                ],
            )


BARS = [
    ("2026-11-05", "CLZ6", "2026-12", "2026-11-20", 80.0),
    ("2026-11-06", "CLZ6", "2026-12", "2026-11-20", 81.0),
    ("2026-11-09", "CLZ6", "2026-12", "2026-11-20", 82.0),
    ("2026-11-10", "CLZ6", "2026-12", "2026-11-20", 83.0),
    ("2026-11-11", "CLZ6", "2026-12", "2026-11-20", 84.0),
    ("2026-11-06", "CLX6", "2026-11", "2026-11-06", 79.0),
    ("2026-11-05", "CLX6", "2026-11", "2026-11-06", 78.0),
]


class TestWtiMoves:
    def test_trade_date_rolls_at_6pm_new_york(self):
        assert trade_date("2026-11-10T22:00:00Z") == "2026-11-10"  # 17:00 ET
        assert (
            trade_date("2026-11-10T23:30:00Z") == "2026-11-11"
        )  # 18:30 ET -> next session

    def test_moves_use_one_contract_and_next_session(self, tmp_path):
        price_db(tmp_path, BARS)
        bars = WtiBars.load(tmp_path)
        move = bars.move("2026-11-07T12:00:00Z")  # Saturday -> Monday session
        assert (
            move["contract"] == "CLZ6"
            and move["base_date"] == "2026-11-06"
            and move["session"] == "2026-11-07"
        )
        assert move["1d"] == {
            "date": "2026-11-09",
            "close": 82.0,
            "change": 1.0,
            "pct": 1.23,
        }
        assert move["3d"]["date"] == "2026-11-11"
        # On CLX6's last trade day the next contract is used, so the window never spans a roll.
        assert bars.move("2026-11-06T15:00:00Z")["contract"] == "CLZ6"

    def test_missing_data(self, tmp_path):
        assert (
            WtiBars.load(tmp_path / "absent") is None
        )  # no ibkr.duckdb in that root (and none is created)
        assert not (tmp_path / "absent").exists()
        price_db(tmp_path, BARS)
        bars = WtiBars.load(tmp_path)
        assert bars.move("2026-11-01T12:00:00Z") is None  # nothing before the event
        pending = bars.move("2026-11-12T15:00:00Z")  # event session not settled yet
        assert (
            pending["base_date"] == "2026-11-11"
            and pending["1d"] is None
            and pending["3d"] is None
        )

    def test_driver_detail_timeline_with_and_without_prices(
        self, store, inbox, tmp_path, monkeypatch
    ):
        write(
            inbox,
            record(
                "ev-a",
                HORMUZ_A,
                published=datetime(2026, 11, 9, 15, tzinfo=timezone.utc),
            ),
        )
        write(
            inbox,
            record(
                "ev-b",
                HORMUZ_B,
                published=datetime(2026, 11, 9, 18, tzinfo=timezone.utc),
            ),
        )
        write(
            inbox,
            record(
                "ev-c",
                HORMUZ_C,
                published=datetime(2026, 11, 5, 15, tzinfo=timezone.utc),
            ),
        )
        run(store, inbox)
        driver_id = store.db.execute(
            "SELECT id FROM drivers WHERE name = 'Hormuz normalization'"
        ).fetchone()[0]
        # MI_PRICE_DB (legacy backend.markets.options.sqlite3 path) selects the root whose ibkr.duckdb holds the bars.
        monkeypatch.setenv(
            "MI_PRICE_DB", str(tmp_path / "absent" / "data/options/options.sqlite3")
        )
        detail = drivers_view.driver_detail(store.db, tmp_path, driver_id)
        assert [t["summary"] for t in detail["timeline"]] == [
            HORMUZ_C,
            HORMUZ_A,
        ]  # chronological
        assert (
            all(t["wti"] is None for t in detail["timeline"])
            and detail["prices_through"] is None
        )
        price_db(tmp_path, BARS)
        monkeypatch.setenv(
            "MI_PRICE_DB", str(tmp_path / "data/options/options.sqlite3")
        )
        detail = drivers_view.driver_detail(store.db, tmp_path, driver_id)
        marlin = detail["timeline"][1]
        assert marlin["important"] and len(marlin["reports"]) == 2
        assert marlin["wti"]["1d"]["change"] == 1.0  # 11-06 close 81 -> 11-09 close 82
        assert (
            detail["timeline"][0]["important"] is False
            and detail["timeline"][0]["wti"] is None
        )


# ------------------------------------------------------------------ API
class TestApi:
    def test_review_endpoints(self, tmp_path):
        s = Store(tmp_path)
        inbox = tmp_path / "inbox"
        write(
            inbox,
            record(
                "ev-a", "Angola plans to cut fuel subsidies next year", driver_ids=()
            ),
        )
        hermes.import_inbox(s.db, inbox, now=NOW)
        s.close()
        queue = handle("review", {}, root=tmp_path)
        assert queue["groups"][0]["item_key"] == "(no Hermes driver)"
        assert handle("status", {}, root=tmp_path)["review_open"] == 1
        with pytest.raises(ApiError):
            handle(
                "review_decision",
                {"kind": "other", "key": "x", "decision": "dismiss"},
                root=tmp_path,
            )
        with pytest.raises(ApiError) as e:
            handle(
                "review_decision",
                {"kind": "unmatched_event", "key": "nope", "decision": "dismiss"},
                root=tmp_path,
            )
        assert e.value.status == 404
        assert (
            handle(
                "review_decision",
                {
                    "kind": "unmatched_event",
                    "key": "(no Hermes driver)",
                    "decision": "dismiss",
                },
                root=tmp_path,
            )["changed"]
            == 1
        )
        assert handle("review", {}, root=tmp_path)["groups"] == []

    def test_drivers_endpoint_before_any_import(self, tmp_path, monkeypatch):
        monkeypatch.setenv(
            "MI_PRICE_DB", str(tmp_path / "absent" / "data/options/options.sqlite3")
        )
        Store(tmp_path).close()
        result = handle("drivers", {}, root=tmp_path)
        assert (
            result["count"] == 14
            and result["hermes"]["records"] == 0
            and result["review_open"] == 0
        )
        assert all(
            d["latest"] is None and d["markets"] == [] for d in result["drivers"]
        )

    def test_store_from_legacy_path_has_every_column(self, tmp_path):
        # A legacy SQLite path only selects the root; the DuckDB schema (storage migrations) already has every column
        # the SQLite store added with ALTER TABLE, and the legacy file is never created or read.
        path = tmp_path / "data" / "market_intelligence" / "market_intelligence.sqlite3"
        s = Store(tmp_path / "elsewhere", path)
        assert s.root == tmp_path
        assert drivers_view.ready(s.db)
        cols = {r[1] for r in s.db.execute("PRAGMA table_info(driver_catalysts)")}
        assert {"origin", "dedupe_key", "market_id"} <= cols
        s.close()
        Store(tmp_path, path).close()  # second open is a no-op
        assert not path.exists()

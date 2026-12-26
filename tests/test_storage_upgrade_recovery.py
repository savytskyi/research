"""Upgrade copies of databases built from the released schemas."""

from datetime import date
import os
from pathlib import Path
from datetime import timedelta
import shutil
import signal
import subprocess
import sys

import pytest

import backend.storage as storage
from backend.analytics.assessment import history as assessments
from backend.analytics.trading_signals.research_store import ResearchStore
from backend.markets.energy import generation
from backend.markets.energy.catalog import Catalog, reproduce
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.pricing import bar_editions
from backend.markets.energy.pit import as_of, timestamp
from backend.markets.macro_market import publisher_vintages
from backend.storage import backup, migrations

pytestmark = pytest.mark.integration
NAMES = ("fundamentals", "ibkr", "research")
DAY = "2025-01-03"
PUBLISHED = "2025-01-03T22:00:00Z"


@pytest.fixture
def legacy(tmp_path):
    schema = tmp_path / "schema"
    shutil.copytree(
        migrations.SCHEMA_DIR,
        schema,
        ignore=shutil.ignore_patterns(
            "0003_publisher_vintages.sql",
            "0004_revision_availability.sql",
            "0005_snapshot_acquisition.sql",
            "0002_daily_bar_editions.sql",
            "0003_ambiguous_legacy_receipts.sql",
            "0004_contract_editions.sql",
            "0005_identity_observation.sql",
            "0002_historical_availability.sql",
            "0003_opec_edition_availability.sql",
        ),
    )
    publication_step = schema / "fundamentals/energy/0002_publication.sql"
    pre_publication = tmp_path / publication_step.name
    publication_step.rename(pre_publication)
    root = tmp_path / "previous"
    app = storage.for_root(root)
    app.schema_dir = schema
    with app.write("fundamentals") as con:
        # Seed the old revision ledger using the current writer, then remove
        # both input clocks to reproduce the released schema.
        con.execute("ALTER TABLE sync_runs ADD COLUMN input_validated_at VARCHAR")
        con.execute("ALTER TABLE sync_runs ADD COLUMN input_acquired_at VARCHAR")
        con.execute("""
            INSERT INTO series (id, source, source_series_id, commodity, product,
                                metric, frequency, unit, scope, definition)
            VALUES ('fred:test', 'FRED', 'TEST', 'macro', 'rates',
                    'yield', 'daily', 'percent', 'us', 'Legacy ALFRED series')
        """)
        con.execute("""
            INSERT INTO historical_vintages
                (series_id, period, value, original_value, unit, availability_date,
                 valid_through_date, retrieved_at, source_dataset, availability_quality,
                 raw_sha256, raw_path, content_hash)
            VALUES ('fred:test', '2025-01-02', 4.1, '4.1', 'percent', '2025-01-03',
                    '9999-12-31', '2025-02-01T00:00:00Z', 'ALFRED', 'verified',
                    'hash', 'raw.bin', 'v1')
        """)
    store = Store(root)
    path = root / "input.txt"
    path.write_text("original")
    definition = Series(
        "Test", "a", "US", "oil", "crude", "production", "monthly", "kb/d", "Example"
    )

    def ingest(value):
        return lambda _: [
            (definition, [Observation("2025-01", value, value, "KBD", {})])
        ]

    assert store.ingest("Test", "ds", ingest(1.0), path)
    app.release()
    fundamentals = app.database("fundamentals")
    historical = backup.duckdb_summary(fundamentals.path)["tables"]
    pre_publication.rename(publication_step)
    fundamentals.migrate()
    app.release()
    published_schema = backup.duckdb_summary(fundamentals.path)["tables"]
    for table in (
        '"main"."observations"',
        '"main"."observation_revisions"',
        '"main"."historical_vintages"',
    ):
        assert published_schema[table] == historical[table]
    first = generation.publish(store, log=lambda _: None)["generation"]
    with Catalog(root).at(first) as view:
        item = view.items("d.source = ?", ["Test"])[0]
        ref = view.reference(item)
        history, _ = view.history(item["id"])
    path.write_text("revision")
    assert store.ingest("Test", "ds", ingest(2.0), path)
    generation.publish(store, log=lambda _: None)
    store.close()
    with app.write("fundamentals") as con:
        con.execute("ALTER TABLE sync_runs DROP COLUMN input_acquired_at")
        con.execute("ALTER TABLE sync_runs DROP COLUMN input_validated_at")
    with app.write("ibkr") as con:
        con.execute("""
            INSERT INTO futures_contracts
                (con_id, symbol, local_symbol, exchange, currency, contract_month,
                 last_trade_date, multiplier, trading_class, first_seen_at, last_seen_at)
            VALUES (7, 'CL', 'CLG5', 'NYMEX', 'USD', '202502', '20250121', 1000, 'CL',
                    '2024-12-01T22:00:00Z', '2025-01-08T22:00:00Z');
            INSERT INTO futures_history_runs (id, started_at, finished_at, status)
            VALUES (1, '2025-01-06T17:00:00Z', '2025-01-06T18:01:00Z', 'ok'),
                   (2, '2025-01-06T17:00:00Z', '2025-01-06T19:00:00Z', 'ok');
            INSERT INTO futures_history_requests
                (id, run_id, requested_at, con_id, product, local_symbol, duration,
                 what_to_show, use_rth, status)
            VALUES (1, 1, '2025-01-06T18:00:00Z', 7, 'CL', 'CLG5', '5 D', 'TRADES', 0, 'ok'),
                   (2, 2, '2025-01-06T18:00:00Z', 7, 'CL', 'CLG5', '5 D', 'TRADES', 0, 'ok');
            INSERT INTO futures_daily_bars
                (con_id, session_date, what_to_show, use_rth, product, local_symbol,
                 contract_id, delivery_month, expiration_date, "close", first_fetched_at,
                 fetched_at, revisions, request_id)
            VALUES (7, '2025-01-02', 'TRADES', 0, 'CL', 'CLG5', 'CLG5', '2025-02', '2025-01-21',
                    100, '2025-01-06T18:00:00Z', '2025-01-06T18:00:00Z', 0, 2),
                   (7, '2025-01-03', 'TRADES', 0, 'CL', 'CLG5', 'CLG5', '2025-02', '2025-01-21',
                    102, '2025-01-03T18:00:00Z', '2025-01-06T18:00:00Z', 1, 2);
        """)
    report = {"closed_trades": [{"price": 102, "session": DAY}]}
    research = ResearchStore(root)
    run = research.start({}, "rules", "v2", DAY, DAY, {}, PUBLISHED)
    research.finish(run, PUBLISHED, {}, {"outcomes": report})
    assert research.artifact(run, "outcomes") == report
    research.close()
    assessment = assessments.publish(
        root,
        {
            "as_of": DAY,
            "overall": {"direction": "bullish", "confidence": "low"},
            "audit": {"catalog_published_at": "2025-01-03T20:00:00Z"},
            "provenance": {"energy_marker": {"generation": first}},
        },
    )
    with app.write("research") as con:
        con.execute(
            "UPDATE assessment_store.assessments SET published_at = ? WHERE assessment_id = ?",
            [PUBLISHED, assessment["assessment_id"]],
        )
    entry = assessments.latest(root)
    snapshot = assessments.snapshot_bytes(root, entry)
    app.release()
    return app, ref, history, run, report, entry, snapshot


def test_released_databases_upgrade_restore_and_resume_after_a_killed_migration(
    legacy, tmp_path
):
    old, ref, history, run, report, entry, snapshot = legacy
    dest = tmp_path / "backups"
    original = backup.create(old, dest, databases=NAMES)
    working = tmp_path / "working"
    assert backup.restore(old, original, working / "data/db")["ok"]
    before = {n: backup.duckdb_summary(working / f"data/db/{n}.duckdb") for n in NAMES}

    # Stop in the real migration between writing the edition table and recording
    # the step. The parent uses a fresh process view of the surviving WAL.
    script = """
from datetime import date
import os
import signal
import sys
from backend.storage import engine
remaining = int(sys.argv[2])
utc_now = engine.utc_now
def interrupt():
    global remaining
    remaining -= 1
    if remaining == 0:
        os.kill(os.getpid(), signal.SIGKILL)
    return utc_now()
engine.utc_now = interrupt
engine.for_root(sys.argv[1]).database("ibkr").migrate()
"""

    def kill_before_recording(step):
        stopped = subprocess.run(
            [sys.executable, "-c", script, str(working), str(step)],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        )
        assert stopped.returncode == -signal.SIGKILL, stopped.stderr

    ibkr_path = working / "data/db/ibkr.duckdb"
    kill_before_recording(1)
    assert backup.duckdb_summary(ibkr_path) == before["ibkr"]

    kill_before_recording(2)
    partial = storage.for_root(working)
    assert partial.database("ibkr").pending_steps() == [
        ("futures", 3),
        ("futures", 4),
        ("futures", 5),
    ]
    with partial.read("ibkr") as con:
        assert con.execute(
            "SELECT count(*) FROM futures_daily_bar_editions WHERE first_seen_at = '2025-01-06T18:01:00Z'"
        ).fetchone() == (2,)
    partial.release()

    st = storage.for_root(working, overrides={"production": True})
    result = backup.protected_migrate(st, NAMES, dest)
    assert result["migrated"] == {
        "fundamentals": ["energy/3", "energy/4", "energy/5"],
        "ibkr": ["futures/3", "futures/4", "futures/5"],
        "research": ["assessment_store/2", "assessment_store/3"],
    }
    assert backup.verify(result["backup"])["ok"]
    with st.read("fundamentals") as con:
        assert con.execute(
            "SELECT value, available_at, edition FROM historical_vintages"
        ).fetchall() == [(4.1, None, None)]
        assert con.execute("""
            SELECT r.value, u.input_acquired_at, r.input_validated_at,
                   CAST(r.available_at AS TIMESTAMPTZ) - CAST(u.finished_at AS TIMESTAMPTZ)
            FROM observation_revision_availability r
            JOIN sync_runs u ON u.id = r.run_id
            ORDER BY r.id
        """).fetchall() == [
            (1.0, None, None, timedelta(seconds=1)),
            (2.0, None, None, timedelta(seconds=1)),
        ]
    with st.read("ibkr") as con:
        assert con.execute(
            "SELECT con_id, available_at, last_trade_date FROM futures_contract_editions"
        ).fetchall() == [(7, timestamp("2025-01-08T22:00:00Z"), "20250121")]
        bars = bar_editions.read(con, "CL")
        for day, close in (("2025-01-02", 100), ("2025-01-03", 102)):
            editions = bars[(7, day)]
            assert (
                bar_editions.known(editions, timestamp("2025-01-06T18:30:00Z")) is None
            )
            assert (
                bar_editions.known(editions, timestamp("2025-01-06T19:00:00Z"))[-1]
                == close
            )
    with old.read("ibkr") as previous, st.read("ibkr") as upgraded:
        assert previous.execute("SELECT * FROM futures_contracts").fetchall() == (
            upgraded.execute(
                "SELECT * EXCLUDE (metadata_observed_at) FROM futures_contracts"
            ).fetchall()
        )
        assert upgraded.execute(
            "SELECT metadata_observed_at FROM futures_contracts"
        ).fetchall() == [(timestamp("2025-01-08T22:00:00Z"),)]
    st.release()
    after = {n: backup.duckdb_summary(st.database(n).path) for n in NAMES}
    for n in NAMES:
        for table, detail in before[n]["tables"].items():
            if table not in (
                '"main"."_schema_migrations"',
                '"main"."historical_vintages"',
                '"main"."sync_runs"',
                '"main"."futures_contracts"',
            ):
                assert after[n]["tables"][table] == detail, (n, table)
    assert backup.protected_migrate(st, NAMES, dest) == {"migrated": {}, "backup": None}
    st.release()
    assert {n: backup.duckdb_summary(st.database(n).path) for n in NAMES} == after

    observation = "2024-12-01"
    release = "2025-01-10T13:30:00Z"
    edition = publisher_vintages.Edition(
        "December release",
        date(2025, 1, 10),
        (
            publisher_vintages.Reading(
                "UNRATE", observation, "4.1", "Percent", "SA", True
            ),
        ),
        "timestamp",
        release,
    )
    assert (
        publisher_vintages.retain(
            working, "BLS-empsit", "https://www.bls.gov/example", b"release", [edition]
        )
        == 1
    )
    storage.for_root(working).release()
    saved = backup.create(st, dest, databases=NAMES)
    recovered = tmp_path / "recovered"
    assert backup.restore(st, saved, recovered / "data/db")["ok"]
    # The documented offline filesystem backup also preserves raw evidence.
    shutil.copytree(working / "data/raw", recovered / "data/raw")
    assert reproduce(recovered, ref) == history
    assert assessments.latest(recovered) == entry
    assert assessments.snapshot_bytes(recovered, entry) == snapshot
    with storage.for_root(recovered).read("research") as con:
        assert con.execute(
            "SELECT availability FROM assessment_ledger.historical_availability"
        ).fetchall() == [("point_in_time",)]
    recovered_store = Store(recovered)
    [reading] = as_of(
        recovered_store, publisher_vintages.series_id("UNRATE"), [observation], release
    )
    assert reading["value"] == 4.1
    assert (
        publisher_vintages.receipt(recovered, reading)["raw_sha256"]
        == reading["raw_sha256"]
    )
    recovered_store.close()
    research = ResearchStore(recovered, readonly=True)
    assert research.artifact(run, "outcomes") == report
    research.close()


def test_options_migration_wal_replays_after_writer_crash(tmp_path):
    root = tmp_path / "app"
    script = '''
import os
import signal
import sys
from backend.storage import for_root

app = for_root(sys.argv[1])
app.database("options").migrate()
with app.write("options") as con:
    con.execute("""
        INSERT INTO option_daily_volatility
          (underlying_kind, underlying_id, provider, kind, method, reference,
           tenor_days, session_date, available_at, "close")
        VALUES ('future', 'CL', 'fixture', 'realized', 'sample', '',
                0, '2025-01-03', '2025-01-03T22:00:00Z', 0.25)
    """)
os.kill(os.getpid(), signal.SIGKILL)
'''
    stopped = subprocess.run(
        [sys.executable, "-c", script, str(root)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert stopped.returncode == -signal.SIGKILL, stopped.stderr

    app = storage.for_root(root)
    db = app.database("options")
    wal_bytes = db.wal_bytes()
    assert 0 < wal_bytes < app.settings.handover_checkpoint_bytes
    try:
        # The constraint needs a bundled function before a cold connection can
        # run any SQL. Read-only replay leaves the crash WAL available to backup.
        with app.read("options") as con:
            assert con.execute(
                """SELECT "close", current_setting('autoinstall_known_extensions')
                   FROM option_daily_volatility"""
            ).fetchall() == [(0.25, False)]
        with app.analytics(["options"]) as con:
            assert con.execute(
                'SELECT "close" FROM options.main.option_daily_volatility'
            ).fetchall() == [(0.25,)]
        assert db.wal_bytes() == wal_bytes

        app.release()
        summary = backup.duckdb_summary(db.path)
        saved = backup.create(app, tmp_path / "backups", databases=["options"])
        assert backup.duckdb_summary(saved / db.path.name) == summary
        assert db.wal_bytes() == wal_bytes

        with app.write("options") as con:
            assert con.execute(
                'SELECT "close" FROM option_daily_volatility'
            ).fetchall() == [(0.25,)]
            con.execute('UPDATE option_daily_volatility SET "close" = 0.5')
        app.release()
        with app.read("options") as con:
            assert con.execute(
                'SELECT "close" FROM option_daily_volatility'
            ).fetchall() == [(0.5,)]
    finally:
        app.release()

"""A catalog snapshot can acquire new bytes after its sync run starts."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest

from backend.analytics.inventory_intel import api
from backend.analytics.trading_signals.reconstruct import _inventory_one
from backend.markets.energy import generation, pit, store
from backend.markets.energy.catalog import Catalog
from backend.markets.energy.models import Dataset
from backend.markets.energy.sync import _record_unchanged_snapshot
from scripts.maintenance.check_energy_heads import check
from tests.test_inventory_intel import Repo

pytestmark = pytest.mark.integration
WEEK = "2026-10-16"
CUTOFF = "2026-10-22T15:00:00Z"


@pytest.fixture
def repo():
    instance = Repo()
    try:
        yield instance
    finally:
        instance.close()


def inventory(repo, at):
    payload = api.handle(
        "overview", dict(as_of=at, provenance="strict"), root=repo.root
    )
    assert payload["provenance"] == "strict"
    _, replay = _inventory_one((repo.root, WEEK, at, "strict"))
    crude = next(m for m in payload["metrics"] if m["id"] == "crude")
    change = next(
        m["value"] for m in replay["metrics"] if m["id"] == "inv.crude.change"
    )
    assert change == crude["change"]
    return crude["latest"]["value"], change


def test_energy_cutoff(repo, monkeypatch):
    clock = "2026-10-22T14:00:00Z"
    monkeypatch.setattr(store, "utc_now", lambda: clock)
    entered, proceed = Event(), Event()
    read = store.read_data_bytes

    def pause(path):
        entered.set()
        assert proceed.wait(10)
        return read(path)

    initial = {"2026-10-09": 410000, WEEK: 400000}
    repo.ingest("WCESTUS1", "commercial", initial)
    assert inventory(repo, CUTOFF) == (400000, -10000)

    acquired_at = "2026-10-22T15:00:00.000001Z"
    validated_at = "2026-10-22T15:00:00.000002Z"
    prepare = repo.store._prepare

    def validate(source, batches):
        nonlocal clock
        plan = prepare(source, batches)
        clock = validated_at
        return plan

    clock = "2026-10-22T14:59:59Z"
    monkeypatch.setattr(store, "read_data_bytes", pause)
    monkeypatch.setattr(repo.store, "_prepare", validate)
    with ThreadPoolExecutor(1) as pool:
        run = pool.submit(repo.ingest, "WCESTUS1", "commercial", initial)
        try:
            assert entered.wait(10)
            clock = acquired_at
            path = repo.root / "data/clean/WCESTUS1-2.json"
            assert json.loads(path.read_bytes()) == initial
            correction = {**initial, WEEK: 430000}
            path.write_text(json.dumps(correction))
        finally:
            proceed.set()
        run.result()

    assert inventory(repo, CUTOFF) == (400000, -10000)
    assert inventory(repo, acquired_at) == (400000, -10000)
    assert inventory(repo, validated_at) == (430000, 20000)
    sid = repo.store.db.execute("SELECT id FROM series").fetchone()[0]

    def first_seen(at):
        return pit.as_of(repo.store, sid, [WEEK], at, allow_first_seen=True)[0]

    assert first_seen(CUTOFF)["value"] == 400000
    revised = first_seen(validated_at)
    assert (revised["value"], revised["available_at"]) == (430000, validated_at)
    receipt = repo.store.db.execute(
        """SELECT s.started_at, s.input_validated_at, a.captured_at, a.archive_path
           FROM sync_runs s JOIN raw_inputs a ON a.sha256=s.input_sha256
           WHERE s.id=?""",
        [revised["run_id"]],
    ).fetchone()
    assert tuple(receipt)[:3] == ("2026-10-22T14:59:59Z", validated_at, acquired_at)
    assert (
        store.read_raw_archive(repo.root, receipt["archive_path"]) == path.read_bytes()
    )

    before_withdrawal = validated_at
    monkeypatch.setattr(repo.store, "_prepare", prepare)
    clock = "2026-10-22T15:01:00Z"
    repo.ingest("WCESTUS1", "commercial", {"2026-10-09": 410000})
    assert first_seen(before_withdrawal)["value"] == 430000
    with pytest.raises(pit.HistoricalAvailabilityError):
        first_seen(clock)
    assert inventory(repo, before_withdrawal) == (430000, 20000)
    assert inventory(repo, clock) == (410000, None)


@pytest.mark.parametrize("matched", [True, False])
def test_legacy_revision_requires_a_successful_run_for_its_digest(
    repo, monkeypatch, matched
):
    clock = "2026-10-22T14:00:00Z"
    monkeypatch.setattr(store, "utc_now", lambda: clock)
    initial = {"2026-10-09": 410000, WEEK: 400000}
    repo.ingest("WCESTUS1", "commercial", initial)
    clock = "2026-10-22T14:59:59Z"
    repo.ingest("WCESTUS1", "commercial", {**initial, WEEK: 430000})
    repo.store.db.execute(
        """UPDATE sync_runs SET input_validated_at=NULL, finished_at='2026-10-22T15:00:01Z',
           input_sha256=CASE WHEN ? THEN input_sha256 ELSE 'another-digest' END
           WHERE id=(SELECT MAX(id) FROM sync_runs)""",
        [matched],
    )
    assert inventory(repo, CUTOFF) == (400000, -10000)
    assert inventory(repo, "2026-10-22T15:00:01.999999Z") == (400000, -10000)
    assert inventory(repo, "2026-10-22T15:00:02Z") == (
        (430000, 20000) if matched else (400000, -10000)
    )


@pytest.mark.parametrize("overlap", [False, True])
def test_inventory_acquisition_order(repo, monkeypatch, overlap):
    draw_at = "2026-10-22T14:00:00Z"
    build_at = "2026-10-22T14:10:00Z"
    draw = {"2026-10-09": 410000, WEEK: 400000}
    build = {**draw, WEEK: 430000}
    paused, release = Event(), Event()
    prepare = repo.store._prepare
    clock = draw_at
    monkeypatch.setattr(store, "utc_now", lambda: clock)

    def pause_first(source, batches):
        plan = prepare(source, batches)
        if overlap and not paused.is_set():
            paused.set()
            assert release.wait(10)
        return plan

    monkeypatch.setattr(repo.store, "_prepare", pause_first)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(repo.ingest, "WCESTUS1", "commercial", draw)
        try:
            if overlap:
                assert paused.wait(10)
            else:
                pending.result()
                assert inventory(repo, draw_at) == (400000, -10000)
            # Both acquisitions read the same path, replaced after the first read.
            repo.n = 0
            clock = build_at
            repo.ingest("WCESTUS1", "commercial", build)
            clock = "2026-10-22T14:20:00Z"
        finally:
            release.set()
        pending.result()

    assert json.loads((repo.root / "data/clean/WCESTUS1-1.json").read_bytes()) == build
    generation.publish(repo.store, log=lambda *args: None)
    with Catalog(repo.root).at() as view:
        (item,) = view.items()
        assert item["sync_status"] == "ok"
        assert item["summary"]["latest_value"] == 430000
    assert inventory(repo, build_at) == (430000, 20000)
    assert inventory(repo, CUTOFF) == (430000, 20000)

    sid = repo.store.db.execute("SELECT id FROM series").fetchone()[0]
    if overlap:
        with pytest.raises(pit.HistoricalAvailabilityError):
            pit.as_of(repo.store, sid, [WEEK], draw_at, allow_first_seen=True)
    else:
        assert inventory(repo, draw_at) == (400000, -10000)
    receipts = repo.store.db.execute(
        """SELECT r.status, r.input_acquired_at, r.input_validated_at, r.finished_at, a.archive_path
           FROM sync_runs r JOIN raw_inputs a ON a.sha256=r.input_sha256
           ORDER BY r.input_acquired_at"""
    ).fetchall()
    assert [r["input_acquired_at"] for r in receipts] == [draw_at, build_at]
    assert [r["status"] for r in receipts] == ["superseded" if overlap else "ok", "ok"]
    assert receipts[0]["input_validated_at"] == (clock if overlap else draw_at)
    assert (receipts[0]["finished_at"] > receipts[1]["finished_at"]) is overlap
    assert [
        json.loads(store.read_raw_archive(repo.root, r["archive_path"]))
        for r in receipts
    ] == [draw, build]


def test_identical_reacquisition_supersedes_a_pending_correction(repo, monkeypatch):
    rest = {"2026-10-09": 410000}
    draw, build = {**rest, WEEK: 400000}, {**rest, WEEK: 430000}
    clock = "2026-10-22T14:00:00Z"
    monkeypatch.setattr(store, "utc_now", lambda: clock)

    def ingest(values):
        repo.ingest("WCESTUS1", "commercial", values)

    ingest(draw)
    prepare = repo.store._prepare
    paused, release = Event(), Event()

    def pause_correction(source, batches):
        plan = prepare(source, batches)
        if not paused.is_set():
            paused.set()
            assert release.wait(10)
        return plan

    monkeypatch.setattr(repo.store, "_prepare", pause_correction)
    with ThreadPoolExecutor(1) as pool:
        clock = "2026-10-22T14:10:00Z"
        pending = pool.submit(ingest, build)
        try:
            assert paused.wait(10)
            clock = "2026-10-22T14:20:00Z"
            ingest(draw)
            clock = "2026-10-22T14:30:00Z"
        finally:
            release.set()
        pending.result()
    assert inventory(repo, clock) == (400000, -10000)

    withdrawal_at = clock = "2026-10-22T14:40:00Z"
    ingest(rest)
    assert inventory(repo, clock) == (410000, None)
    clock = "2026-10-22T14:50:00Z"
    ingest(draw)
    assert inventory(repo, withdrawal_at) == (410000, None)
    assert inventory(repo, clock) == (400000, -10000)
    assert repo.store.db.execute(
        """SELECT r.status, r.inserted, r.revised, r.input_acquired_at, a.captured_at
           FROM sync_runs r JOIN raw_inputs a ON a.sha256=r.input_sha256
           WHERE r.input_acquired_at >= '2026-10-22T14:20:00Z' ORDER BY r.input_acquired_at"""
    ).fetchall() == [
        ("ok", 0, 0, "2026-10-22T14:20:00Z", "2026-10-22T14:00:00Z"),
        ("ok", 0, 1, withdrawal_at, withdrawal_at),
        ("ok", 1, 0, clock, "2026-10-22T14:00:00Z"),
    ]


@pytest.mark.parametrize(
    ("legacy", "reused", "expected"),
    [(False, True, 1), (True, False, 1), (True, True, 0)],
)
def test_read_only_head_check(repo, monkeypatch, legacy, reused, expected):
    rest = {"2026-10-09": 410000}
    build_at = clock = "2026-10-22T14:10:00Z"
    monkeypatch.setattr(store, "utc_now", lambda: clock)
    repo.ingest("WCESTUS1", "commercial", {**rest, WEEK: 430000})
    clock = "2026-10-22T14:20:00Z"
    repo.ingest("WCESTUS1", "commercial", {**rest, WEEK: 400000})

    # Represent a pre-fix overwrite: the later commit came from an earlier read.
    draw_at = "2026-10-22T14:00:00Z"
    db = repo.store.db
    with db.write() as con:
        stale_run, stale_hash = con.execute(
            """UPDATE sync_runs SET started_at=?, input_acquired_at=?
               WHERE finished_at=? RETURNING id, input_sha256""",
            [draw_at, draw_at, clock],
        ).fetchone()
        con.execute(
            "UPDATE raw_inputs SET captured_at=? WHERE sha256=?", [draw_at, stale_hash]
        )
        if reused:
            con.execute(
                """INSERT INTO sync_runs(source,dataset,started_at,status,input_sha256)
                   VALUES ('EIA','wcestus1',?,'superseded',?)""",
                [clock, stale_hash],
            )
        if legacy:
            con.execute("ALTER TABLE sync_runs DROP COLUMN input_acquired_at")

    database = db.storage.database(db.name)
    database.release()
    result = check(database.path)
    assert result["count"] == expected
    if expected:
        (sample,) = result["samples"]
        assert sample["period"] == WEEK
        assert sample["head_run_id"] == stale_run
        assert sample["head_acquired_at"] == store.timestamp(draw_at)
        assert sample["newer_acquired_at"] == store.timestamp(build_at)


def test_unchanged_shortcut_requires_the_current_acquisition(repo, monkeypatch):
    clock = "2026-10-22T13:50:00Z"
    monkeypatch.setattr(store, "utc_now", lambda: clock)
    entered, proceed = Event(), Event()
    read = store.read_data_bytes

    def pause_first(path):
        if not entered.is_set():
            entered.set()
            assert proceed.wait(10)
        return read(path)

    monkeypatch.setattr(store, "read_data_bytes", pause_first)
    draw = {"2026-10-09": 410000, WEEK: 400000}
    build = {**draw, WEEK: 430000}
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(repo.ingest, "WCESTUS1", "commercial", build)
        try:
            assert entered.wait(10)
            clock = "2026-10-22T14:00:00Z"
            repo.ingest("WCESTUS1", "commercial", draw)
            clock = "2026-10-22T14:10:00Z"
        finally:
            proceed.set()
        pending.result()

    generation.publish(repo.store, log=lambda *args: None)
    with Catalog(repo.root).at() as view:
        (run,) = view.runs()
        assert run["input_acquired_at"] == clock
        assert run["last_success_at"] == clock
        assert run["last_success_run_id"] == run["id"]
    # The draw has the highest run ID. It differs from the accepted build.
    dataset = Dataset("EIA", "wcestus1", "data/clean/WCESTUS1-2.json", None)
    assert inventory(repo, clock) == (430000, 20000)
    assert not _record_unchanged_snapshot(repo.store, repo.root, dataset, False, None)
    clock = "2026-10-22T14:20:00Z"
    repo.ingest("WCESTUS1", "commercial", draw)
    assert inventory(repo, clock) == (400000, -10000)
    assert _record_unchanged_snapshot(repo.store, repo.root, dataset, False, None)


@pytest.mark.parametrize("unit,scale", [("kb", 1), ("mb", 0.001)])
def test_strict_inventory_replay_between_weekly_releases(
    repo, monkeypatch, unit, scale
):
    from backend.analytics.trading_signals import reconstruct

    monkeypatch.setattr(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor)
    for hour, amount in [(13, 400000), (14, 430000), (15, 400000)]:
        at = f"2026-10-22T{hour}:00:00Z"
        monkeypatch.setattr(store, "utc_now", lambda: at)
        repo.ingest(
            "WCESTUS1",
            "commercial",
            {"2026-10-09": 410000 * scale, WEEK: amount * scale},
            unit=unit,
        )

    def replay():
        rows = reconstruct.inventory_history(
            repo.root, "2026-10-21", "2026-10-23", 1, provenance="strict"
        )
        return [
            next(m["value"] for m in r["metrics"] if m["id"] == "inv.crude.change")
            for _, r in rows
        ]

    assert replay() == [-10000, 20000, -10000]
    assert replay() == [-10000, 20000, -10000]


def test_subsecond_receipts_remain_distinct_on_warm_and_narrow_replay(
    repo, monkeypatch
):
    from backend.analytics.trading_signals import reconstruct

    monkeypatch.setattr(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor)
    for fraction, level in [(1, 400000), (2, 430000)]:
        at = f"2026-10-22T13:00:00.{fraction:06d}Z"
        monkeypatch.setattr(store, "utc_now", lambda: at)
        repo.ingest("WCESTUS1", "commercial", {"2026-10-09": 410000, WEEK: level})
    for start, expected in [
        ("2026-10-21", [-10000, 20000]),
        ("2026-10-22", [20000]),
        ("2026-10-21", [-10000, 20000]),
    ]:
        history = reconstruct.inventory_history(
            repo.root, start, "2026-10-23", 1, provenance="strict"
        )
        assert [
            next(m["value"] for m in r["metrics"] if m["id"] == "inv.crude.change")
            for _, r in history
        ] == expected


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_first_issue_never_promotes_a_correction(repo, reverse):
    from backend.analytics.asof import wpsr_archive

    db = repo.store.db
    repo.ingest("WCESTUS1", "commercial", {WEEK: 410000})
    sid = db.execute(
        "SELECT id FROM series WHERE source_series_id='WCESTUS1'"
    ).fetchone()[0]
    rows = []
    for day, value in [
        ("2026-10-21", 400000),
        ("2026-10-21", 420000),
        ("2026-10-22", 430000),
    ]:
        rows.append(
            (
                sid,
                WEEK,
                value,
                str(value),
                "kb",
                day,
                day,
                wpsr_archive.QUALITY,
                "EIA/WPSR/psw02.2",
                "2026-12-01T00:00:00Z",
                "fixture",
                "a" * 64,
                str(value),
                day,
            )
        )
    assert wpsr_archive._insert_vintages(db, rows[::-1] if reverse else rows) == 3
    assert not wpsr_archive.levels(db)

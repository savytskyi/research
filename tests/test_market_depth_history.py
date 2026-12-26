from datetime import date
import json
import os

import duckdb
import pytest

from backend.markets.market_depth import history
from backend.markets.market_depth.depth_archive import DepthArchive


def test_native_contract_discovery_preserves_delivery_code_and_exchange():
    contract = DepthArchive.contract(
        "CBOT", "MYROOTZ6", "FUTURES@EXT", date(2026, 10, 19)
    )
    assert (contract.id, contract.root, contract.delivery_code) == (
        "CBOT:MYROOTZ6",
        "MYROOT",
        "Z6",
    )
    index = DepthArchive.contract("INDEX", "ABCZ6", "INDEX", date(2026, 10, 19))
    assert (index.root, index.delivery_code) == ("ABCZ6", None)


@pytest.mark.parametrize(
    "args",
    [
        (0, 0),
        (0, history.MAX_WINDOW_NS + 1),
        (0, 400, 600),
        (0, 600, 0),
        (0, 600, 600, 10, None),
        (0, 600, 600, 0, 512),
    ],
)
def test_chart_window_rejects_unbounded_or_invalid_dimensions(args):
    with pytest.raises(ValueError):
        history.Window(*args)


def test_chart_window_accepts_single_tick_and_preserves_exact_time():
    start = 1_792_386_626_906_513_365
    window = history.Window(start, start + 900 * history.SECOND, 600, -2, -2)
    assert window.start_ns == start
    assert window.low_tick == window.high_tick == -2


def test_calendar_capture_refuses_raw_generation_from_a_newer_publication():
    reader = object.__new__(DepthArchive)
    reader.recordings = {
        "capture.depth": {"artifact": "parquet/new-generation", "rows": 10}
    }
    reader.publication = {
        "sources": {"capture.depth": {"spans": [[0, 10]], "withheld": []}}
    }
    reader.build = {
        "raw_parquet": ["parquet/published-generation"],
        "canonical_spans": {"capture.depth": [[0, 10]]},
    }
    capture = dict(
        source="capture.depth",
        alias="ESZ6.CME@BMD",
        first_event_ns=10,
        last_event_ns=1000,
    )
    raw, _, _ = reader.capture(capture, {"session_start_ns": 0, "session_end_ns": 2000})
    assert raw is None
    assert capture["fingerprint"] is None
    assert "matching raw generation" in capture["replay_unavailable"]


@pytest.mark.integration
def test_prepared_artifacts_keep_the_existing_replay_identity():
    from backend.markets.market_depth.compatibility import REPLAY_RECIPE

    reader = object.__new__(DepthArchive)
    assert reader.heatmap_recipe == REPLAY_RECIPE


def test_outage_lookup_keeps_half_open_gap_boundaries():
    from types import SimpleNamespace
    from backend.markets.market_depth.replay_checkpoints import indexed_replay

    class ProducerReplay:
        outages = [(10, 20), (30, 40)]

    replay = indexed_replay(SimpleNamespace(Replay=ProducerReplay))
    assert replay.first_outage(0, 10) is None
    assert replay.first_outage(0, 11) == 10
    assert replay.first_outage(12, 19) == 12
    assert replay.first_outage(20, 30) is None
    assert replay.first_outage(20, 31) == 30
    assert replay.first_outage(40, 50) is None


@pytest.mark.integration
def test_mirror_sync_checks_files_without_registering_events(tmp_path, monkeypatch):
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq

    from backend.markets.market_depth import depth_import, sync

    mirror = tmp_path / "mirror"
    mirror.mkdir()
    raw = mirror / "raw.parquet"
    pq.write_table(
        pa.table({"sequence": [0]}).replace_schema_metadata(
            {"depth.schema_version": "1"}
        ),
        raw,
    )
    (mirror / depth_import.CATALOG).write_text(
        json.dumps(
            {
                "contract": depth_import.CONTRACT,
                "version": 1,
                "publication": {
                    "id": 42,
                    "liquidity": "liquidity/run-42",
                    "liquidity_identity": "[]",
                    "sources": {"day.depth": {"spans": [[0, 1]], "withheld": []}},
                },
                "recordings": [
                    {
                        "source": "day.depth",
                        "artifact": raw.name,
                        "rows": 1,
                        "schema_version": "1",
                    }
                ],
            }
        )
    )
    state = tmp_path / "state"
    state.mkdir()
    (state / "market_depth_viewer.json").write_text(
        json.dumps({"mirror": True, "data_root": str(mirror)})
    )
    monkeypatch.setattr(sync, "append_run_log", lambda *args, **kwargs: None)

    def unexpected_registration(*args, **kwargs):
        pytest.fail("A mirror must not import native DuckDB events")

    monkeypatch.setattr(depth_import, "register", unexpected_registration)
    monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
    assert sync.main([], root=tmp_path) == 0
    status = json.loads((tmp_path / depth_import.SUMMARY).read_text())
    assert status["counts"]["publication"] == 42
    assert status["counts"]["verified_recordings"] == 1
    assert depth_import.sync(tmp_path).imported == 0

    raw.unlink()
    assert sync.main([], root=tmp_path) == 1
    assert (
        json.loads((tmp_path / depth_import.SUMMARY).read_text())["status"] == "partial"
    )


def test_heatmap_reuses_prepared_tiles_and_preserves_a_weekend_gap(tmp_path):
    import base64

    import numpy as np

    from backend.markets.market_depth.heatmap import Tile, viewport, write_tile

    second = history.SECOND
    starts = [0, 3 * 86400 * second]
    tiles = [
        Tile(str(i), date(2026, 10, 16 + i * 3), start, start + 10 * second, 0.25)
        for i, start in enumerate(starts)
    ]
    for tile in tiles:
        write_tile(
            tile.path(tmp_path),
            tile.start,
            400,
            np.array([[10.0, 0.0], [0.0, 0.0]], dtype=np.float32),
            np.zeros((2, 2), dtype=np.float32),
            np.array([5.0, 0.0]),
            np.zeros(2),
            np.array([[0, 400.0, 1, 13.0]]),
            np.array([[second, 400.0]]),
            [(tile.start, tile.start + 5 * second)],
            [(tile.start, tile.start + 5 * second)],
        )
    bounds = (0, tiles[-1].end)
    full = viewport(tmp_path, tiles, bounds)
    exact = viewport(tmp_path, tiles, bounds, 0, 10 * second)
    assert full["bin_seconds"] > exact["bin_seconds"] == 5
    assert full["progress"] == {"ready": 2, "preparing": 0, "unavailable": 0}
    assert full["depth"] == [[0, 5 * second], [starts[1], starts[1] + 5 * second]]
    assert len(full["trades"]) == 2
    assert exact["trades"] == [[0, 0, 1, 13.0]]
    assert exact["last"] == [[1.0, 400.0], None]
    assert exact["ceiling"] == 2.0
    assert list(base64.b64decode(exact["pixels"])) == [255, 0, 0, 0, 0, 0, 0, 0]
    numeric = viewport(tmp_path, tiles, bounds, 0, 10 * second, numeric=True)
    assert numeric["last"] == [[1.0, 100.0], None]
    assert numeric["trade_points"] == [[2.5, 100.0, 1, 13.0]]
    from gzip import decompress

    values = np.frombuffer(
        decompress(base64.b64decode(numeric["quantities"])), dtype="<f4"
    )
    assert values.tolist() == [0, 0, 2, 0, 0, 0, 0, 0]


def test_heatmap_empty_view_reports_preparation_without_replay(tmp_path):
    from backend.markets.market_depth.heatmap import Tile, viewport

    second = history.SECOND
    tile = Tile("missing", date(2026, 10, 16), 0, 30 * second, 0.25)
    result = viewport(tmp_path, [tile], (0, 60 * second))
    assert result["progress"] == {"ready": 0, "preparing": 1, "unavailable": 0}
    assert "pixels" not in result


def test_configured_mirror_activates_when_published(tmp_path, monkeypatch):
    from backend.markets.market_depth.depth_import import CATALOG, host_config

    monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
    (tmp_path / "state").mkdir()
    local, mirror = tmp_path / "local", tmp_path / "mirror"
    mirror.mkdir()
    (tmp_path / "state/market_depth_viewer.json").write_text(
        json.dumps(
            dict(
                data_root=str(local),
                mirror_root=str(mirror),
            )
        )
    )
    before = host_config(
        tmp_path,
    )
    assert before.data_root == local and before.check_only
    (mirror / CATALOG).write_text("{}")
    published = host_config(tmp_path)
    assert published.data_root == mirror and published.check_only


@pytest.mark.parametrize("legacy", [False, True])
def test_mirror_is_found_in_the_archive_folder_of_another_computer(
    tmp_path, monkeypatch, legacy
):
    import backend.storage as storage
    from backend.markets.market_depth.depth_import import (
        CATALOG,
        MIRROR,
        NotConfigured,
        host_config,
    )

    monkeypatch.delenv("SR_DEPTH_ARCHIVE_ROOT", raising=False)
    (tmp_path / "state").mkdir()
    folder = "producer-mirror" if legacy else MIRROR
    mirror = storage.for_root(tmp_path).settings.archive_root / folder
    with pytest.raises(NotConfigured):
        host_config(tmp_path)
    mirror.mkdir(parents=True)
    (mirror / CATALOG).write_text("{}")
    assert host_config(tmp_path).data_root == mirror
    old = {"data_root": "/unplugged/local", "mirror_root": "/unplugged/mirror"}
    (tmp_path / "state/market_depth_viewer.json").write_text(json.dumps(old))
    assert host_config(tmp_path).data_root == mirror


def test_native_bar_limits_apply_before_reading_storage():
    from backend.markets.market_depth.api import bars

    second = history.SECOND
    with pytest.raises(ValueError, match="seven days"):
        bars(None, alias="TEST", start_ns=0, end_ns=7 * 86400 * second + 1)
    with pytest.raises(ValueError, match="10,000 bars"):
        bars(
            None, alias="TEST", start_ns=-1, end_ns=10_000 * second, interval_seconds=1
        )


def test_archive_replay_event_codes_and_fractional_trade_profile():
    from backend.markets.market_depth.session_replay import Grid, Replay

    replay = Replay(
        Grid(0, 1000, 1), dict(alias="TEST", pips=0.25, size_multiplier=4), None, 1000
    )

    def send(sequence, tag, *, price=None, quantity=None, mode=None):
        replay.event(
            sequence,
            sequence,
            tag,
            "TEST",
            0.25,
            4,
            True,
            price,
            quantity,
            None,
            True,
            False,
            None,
            None,
            None,
            None,
            None,
            mode,
        )

    send(1, 0)
    send(2, 6, mode=2)
    assert replay.lifecycle == 1
    send(3, 1, price=101.75, quantity=3)
    send(4, 14)
    assert replay.lifecycle is None
    send(5, 1, price=102, quantity=100)
    send(6, 0)
    send(7, 1, price=102.25, quantity=5)
    assert replay.lifecycle == 6
    assert replay.profile == {101.75: 3, 102.25: 5}
    assert (replay.open, replay.close) == (101.75, 102.25)
    assert replay.counts["market_mode_events"] == replay.counts["removals"] == 1


def test_selection_recommends_only_tradeable_contracts_and_accounts_for_rollover():
    from datetime import datetime, timezone

    from backend.markets.market_depth.coverage import SESSION_RULE
    from backend.markets.market_depth.selection import selection_catalog

    now = datetime(2026, 12, 17, 15, tzinfo=timezone.utc)
    expiry_week = date(2026, 12, 16)
    contracts = [
        (DepthArchive.contract("CME", symbol, "FUT", latest), SESSION_RULE, latest)
        for symbol, latest in [
            ("ESU6", date(2026, 9, 17)),
            ("ESZ6", expiry_week),
            ("ESH7", expiry_week),
            ("ESM7", expiry_week),
            ("ESU7", expiry_week),
        ]
    ]
    volumes = {"CME:ESZ6": (100, 100), "CME:ESH7": (90, 160), "CME:ESM7": (2, 200)}
    terms, recommended = selection_catalog(contracts, volumes, now)
    assert recommended["CME:ES"] == "CME:ESH7"
    assert terms[0]["expired"]
    assert not terms[1]["expired"]
    _, recommended = selection_catalog(contracts, {}, now)
    assert recommended["CME:ES"] == "CME:ESZ6"

    after_expiry = datetime(2026, 12, 18, 14, 31, tzinfo=timezone.utc)
    terms, recommended = selection_catalog(contracts[:2], volumes, after_expiry)
    assert not recommended
    assert {row["id"] for row in terms if row["expired"]} == {"CME:ESU6", "CME:ESZ6"}


def test_sparse_futures_window_and_overnight_session_date():
    from datetime import datetime, timezone

    from backend.markets.market_depth.coverage import SESSION_RULE
    from backend.markets.market_depth.selection import (
        closed_dates,
        selection_catalog,
        trading_day,
    )

    now = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)
    assert trading_day(now, SESSION_RULE) == date(2026, 12, 21)
    assert trading_day(now, "utc_day") == date(2026, 12, 21)
    sunday = datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc)
    assert trading_day(sunday, SESSION_RULE) == date(2026, 12, 21)
    assert trading_day(sunday, "utc_day") == date(2026, 12, 20)
    latest = date(2026, 12, 10)
    cl = DepthArchive.contract("NYMEX", "CLF7", "FUTURES", latest)
    rows, automatic = selection_catalog([(cl, SESSION_RULE, latest)], {}, now)
    assert automatic == {"NYMEX:CL": cl.id}
    assert (rows[0]["from_date"], rows[0]["through"]) == (date(2026, 12, 4), latest)
    assert rows[0]["expires_at"] == "2026-12-21T19:30:00+00:00"
    _, automatic = selection_catalog(
        [(cl, SESSION_RULE, latest)],
        {},
        datetime(2026, 12, 21, 20, tzinfo=timezone.utc),
    )
    assert not automatic
    assert closed_dates(date(2026, 12, 24), date(2026, 12, 27), SESSION_RULE) == [
        date(2026, 12, 25),
        date(2026, 12, 26),
        date(2026, 12, 27),
    ]


@pytest.mark.integration
def test_side_aware_tile_retains_original_ticks_and_legacy_view(tmp_path):
    from base64 import b64decode
    from gzip import decompress

    import numpy as np

    from backend.markets.market_depth.heatmap import (
        LEVEL_RECORD,
        Tile,
        viewport,
        write_tile,
    )

    second = history.SECOND
    tiles = [
        Tile(key, date(2026, 10, 16), 0, 10 * second, 0.01) for key in ("old", "new")
    ]
    original = np.array(
        [[[10, 0], [20, 15], [0, 25]], [[0, 0], [0, 0], [0, 0]]], dtype=np.float32
    )
    for tile, complete in zip(tiles, (original.sum(axis=2), original)):
        write_tile(
            tile.path(tmp_path),
            0,
            8115,
            complete,
            np.zeros_like(complete),
            np.array([5.0, 0.0]),
            np.zeros(2),
            np.empty((0, 4)),
            np.empty((0, 2)),
            [],
            [(0, 5 * second)],
        )
    old, new = (
        viewport(tmp_path, [tile], (0, 10 * second), numeric=True) for tile in tiles
    )
    assert old["quantities"] == new["quantities"]
    assert old["liquidity_status"] == "legacy"
    records = np.frombuffer(
        decompress(b64decode(new["liquidity"]["levels"])), dtype=LEVEL_RECORD
    )
    assert new["liquidity"]["tick_size"] == 0.01
    assert records["key"].tolist() == [0, 0, 1, 1]
    assert records["price"] == pytest.approx([81.15, 81.16, 81.16, 81.17])
    assert records["quantity"].tolist() == [2.0, 4.0, 3.0, 5.0]


@pytest.mark.integration
def test_preparation_checkpoint_resumes_exact_replay(tmp_path, monkeypatch):

    import numpy as np
    import pyarrow.parquet as pq

    from backend.markets.market_depth import replay_checkpoints as checkpoints
    from backend.markets.market_depth import session_replay as visual
    from backend.markets.market_depth.archive_heatmap import IgnoreTrace
    from backend.markets.market_depth.preparation_checkpoint import (
        PreparationCheckpoint,
    )

    second = 1_000_000_000
    definition = dict(alias="TEST", pips=0.25, size_multiplier=4)
    events = pq.ParquetFile(_write_replay_checkpoint_fixture(tmp_path, visual, second))
    monkeypatch.setattr(visual, "BATCH_ROWS", 2)

    def fresh():
        grid = visual.Grid(0, 100 * second, 20)
        grid.maximum = lambda *_: None
        replay = visual.Replay(grid, definition, None, 25 * second)
        replay.bid = replay.ask = replay.cvd = replay.spread = replay.crossed = (
            replay.state
        ) = IgnoreTrace()
        return replay

    expected = fresh()
    checkpoints.replay_recording(visual, events, expected, None)
    work = tmp_path / "resume.npz"
    initial = fresh()
    writer = PreparationCheckpoint(work, heat=True)
    clock = iter((0, 0, 0, 10, 10))
    with monkeypatch.context() as patch:
        patch.setattr(checkpoints, "perf_counter", lambda: next(clock))
        with pytest.raises(TimeoutError):
            checkpoints.replay_recording(
                visual, events, initial, None, deadline=5, resume=writer
            )
    assert work.is_file()
    resumed = fresh()
    reader = PreparationCheckpoint(work, heat=True)
    checkpoints.replay_recording(visual, events, resumed, None, resume=reader)
    assert resumed.counts == expected.counts
    assert resumed.market_intervals == expected.market_intervals
    assert resumed.bubbles == expected.bubbles
    assert resumed.last.times == expected.last.times
    assert resumed.last.values == expected.last.values
    assert resumed.depth_intervals == expected.depth_intervals
    for field in ("heat", "partial_heat"):
        actual, baseline = getattr(resumed, field), getattr(expected, field)
        assert actual.keys() == baseline.keys()
        for key, values in baseline.items():
            np.testing.assert_array_equal(actual[key], values)


def test_preparation_resumes_after_pausing_on_partial_depth(tmp_path, monkeypatch):
    """A replay paused before the book is verified continues the levels it already observed."""
    import numpy as np
    import pyarrow as pa
    import pyarrow.parquet as pq

    from backend.markets.market_depth import replay_checkpoints as checkpoints
    from backend.markets.market_depth import session_replay as visual
    from backend.markets.market_depth.archive_heatmap import IgnoreTrace
    from backend.markets.market_depth.preparation_checkpoint import (
        PreparationCheckpoint,
    )

    second = 1_000_000_000
    source = _write_replay_checkpoint_fixture(tmp_path, visual, second)
    rows = pq.read_table(source).to_pylist()
    # Only one side is ever quoted, so the book stays partial throughout.
    template = next(row for row in rows if row["tag"] == 2)
    updates = [
        dict(
            template, timestamp_ns=second * n, is_bid=True, price_ticks=400, quantity=n
        )
        for n in range(1, 40)
    ]
    rows = [dict(row, sequence=index) for index, row in enumerate([rows[0], *updates])]
    path = tmp_path / "partial.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    events = pq.ParquetFile(path)
    monkeypatch.setattr(visual, "BATCH_ROWS", 4)

    def fresh():
        grid = visual.Grid(0, 40 * second, 20)
        grid.maximum = lambda *_: None
        definition = dict(alias="TEST", pips=0.25, size_multiplier=4)
        replay = visual.Replay(grid, definition, None, 25 * second)
        replay.bid = replay.ask = replay.cvd = replay.spread = replay.crossed = (
            replay.state
        ) = IgnoreTrace()
        return replay

    expected = fresh()
    checkpoints.replay_recording(visual, events, expected, None)
    progress = PreparationCheckpoint(tmp_path / "resume.npz", heat=True)
    paused = fresh()
    clock = iter((0, 0, 0, 0, 10, 10))
    with monkeypatch.context() as patch:
        patch.setattr(checkpoints, "perf_counter", lambda: next(clock))
        with pytest.raises(TimeoutError):
            checkpoints.replay_recording(
                visual, events, paused, None, deadline=5, resume=progress
            )
    assert paused.partial_heat and not paused.heat
    resumed = fresh()
    checkpoints.replay_recording(visual, events, resumed, None, resume=progress)
    assert resumed.partial_heat.keys() == expected.partial_heat.keys()
    for key, values in expected.partial_heat.items():
        np.testing.assert_array_equal(resumed.partial_heat[key], values)


def _write_replay_checkpoint_fixture(tmp_path, visual, second):
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = []
    for index, (t, tag, side, price) in enumerate(
        [
            (0, 0, None, None),
            (1, 2, True, 400),
            (1, 2, False, 402),
            (20, 1, None, 401),
            (31, 2, True, 400),
            (40, 1, None, 401),
            (100, 1, None, 401),
        ]
    ):
        vals = [
            index,
            t * second,
            tag,
            "TEST",
            0.25,
            4.0,
            side,
            price,
            index + 1,
            None,
            True,
            False,
            None,
            None,
            None,
            None,
            None,
            None,
        ]
        rows.append(dict(zip(visual.COLUMNS, vals, strict=True)))
    path = tmp_path / "capture.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path, row_group_size=6)
    return path


@pytest.mark.integration
def test_scheduled_catalog_reuses_metadata_after_restart(tmp_path):
    from types import SimpleNamespace
    import duckdb

    from backend.markets.market_depth import preparation

    with duckdb.connect() as source:
        for index, table in enumerate(preparation.PLANNING_TABLES):
            source.execute(f"CREATE TABLE {table} AS SELECT {index} AS value")
        from contextlib import nullcontext

        reader = SimpleNamespace(
            root=tmp_path / "archive",
            revision="published",
            _build_fingerprint="build",
            catalog=lambda: nullcontext(source),
        )
        assert preparation._warm_planning_catalog(reader, tmp_path)

    reader.catalog = lambda: pytest.fail(
        "A warm plan must avoid opening the raw catalog"
    )
    assert preparation._warm_planning_catalog(reader, tmp_path)
    with preparation._planning_catalog(reader, tmp_path) as db:
        for index, table in enumerate(preparation.PLANNING_TABLES):
            assert db.execute(f"SELECT value FROM {table}").fetchall() == [(index,)]


def test_quote_samples_use_the_book_before_the_cutoff_and_preserve_missing_periods():
    from backend.markets.market_depth.archive_quotes import SampledTrace, STEP

    trace = SampledTrace(0, 5 * STEP)
    trace.set(STEP // 2, 100)
    trace.set(2 * STEP, 101)
    trace.set(3 * STEP + 1, None)
    trace.advance(5 * STEP)
    assert [value for _, value in trace.samples] == [None, 100, 100, 101, None]


@pytest.mark.integration
def test_quote_preparation_resumes_the_verified_ladder_and_censors_stale_periods(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import pyarrow.parquet as pq

    from backend.markets.market_depth import replay_checkpoints as checkpoints
    from backend.markets.market_depth import session_replay as visual
    from backend.markets.market_depth.archive_quotes import QuoteReplay, STEP
    from backend.markets.market_depth.preparation_checkpoint import (
        PreparationCheckpoint,
    )

    second = 1_000_000_000
    definition = dict(alias="TEST", pips=0.25, size_multiplier=4)
    events = pq.ParquetFile(_write_replay_checkpoint_fixture(tmp_path, visual, second))
    monkeypatch.setattr(visual, "BATCH_ROWS", 2)
    adapter = SimpleNamespace(Replay=QuoteReplay)

    def fresh():
        return checkpoints.indexed_replay(
            adapter,
            visual.Grid(0, 100 * second, 20),
            definition,
            None,
            25 * second,
        )

    expected = fresh()
    checkpoints.replay_recording(visual, events, expected, None)
    work = tmp_path / "quote-resume.npz"
    checkpoint = PreparationCheckpoint(
        work,
        capture_extra=QuoteReplay.checkpoint_quotes,
        restore_extra=QuoteReplay.restore_quotes,
    )
    clock = iter((0, 0, 0, 10, 10))
    with monkeypatch.context() as patch:
        patch.setattr(checkpoints, "perf_counter", lambda: next(clock))
        with pytest.raises(TimeoutError):
            checkpoints.replay_recording(
                visual,
                events,
                fresh(),
                None,
                deadline=5,
                resume=checkpoint,
            )
    resumed = fresh()
    checkpoints.replay_recording(visual, events, resumed, None, resume=checkpoint)
    assert resumed.checkpoint_quotes() == expected.checkpoint_quotes()
    assert dict(resumed.bid.samples)[3 * STEP // 1_000_000] is None
    assert resumed.profile["timestamp_ms"] == 2 * STEP // 1_000_000
    assert resumed.profile["bids"][0]["price"] == 100


def handoff_replay(withheld, *, start=0, extra=()):
    from backend.markets.market_depth import session_replay as visual
    from backend.markets.market_depth.coverage import AliasCoverage, withheld_rows

    second = history.SECOND
    rows = withheld_rows([dict(reason="alternative_capture", **w) for w in withheld])
    replay = visual.Replay(
        visual.Grid(start * second, 60 * second, 60 - start),
        dict(alias="CLZ6", pips=0.01, size_multiplier=1.0),
        None,
        60 * second,
        AliasCoverage([*rows, *extra]),
    )
    replay.event(0, 0, 0, "CLZ6", 0.01, 1.0, *[None] * 11)
    sequence = 1

    def send(at, tag, *, order=None, bid=None, price=None, size=None):
        nonlocal sequence
        replay.event(
            sequence, int(at * second), tag, "CLZ6", None, None, bid, price, size,
            order, True, False, None, None, None, None, None,
        )  # fmt: skip
        sequence += 1

    for number, (bid, price) in enumerate([(True, 99.0), (False, 101.0)]):
        send(1, 11, order=str(number), bid=bid, price=price, size=5)
        send(1, 2, bid=bid, price=price, size=5)
    for at in range(2, 58):
        # The best bid's size changes every second, so a stale book would differ.
        send(at, 12, order="0", bid=True, price=99.0, size=at)
        send(at, 2, bid=True, price=99.0, size=at)
        send(at + 0.5, 1, price=101.0, size=1)
    replay.finish(60 * second)
    return replay


def test_replay_emits_nothing_while_another_capture_supplies_the_session():
    second = history.SECOND
    replay = handoff_replay([dict(start_ns=20 * second, end_ns=40 * second)])
    assert [(a // second, b // second) for a, b in replay.market_intervals] == [
        (1, 20),
        (40, 60),
    ]
    volume = replay.volume.sum(axis=0)
    assert volume[2:20].sum() == 18 and volume[40:58].sum() == 18
    assert volume[20:40].sum() == 0
    # The capture's own book stayed current, but is trusted only after both books agree.
    assert replay.continuity.state == "reconciled_full"
    assert replay.continuity.interruptions == 1
    heat = replay.heat[True, 99.0]
    assert heat[45] == 45 * second
    assert heat[20:40].sum() == 0


def test_replay_that_starts_at_a_handoff_does_not_trust_the_book_early():
    second = history.SECOND
    replay = handoff_replay([dict(start_ns=0, end_ns=30 * second)], start=30)
    assert replay.market_intervals[0][0] == 30 * second
    # The next distinct event is the first point where the two books can be compared.
    assert replay.depth_intervals[0][0] == 30.5 * second
    assert replay.partial_intervals[0] == (30 * second, 30.5 * second)


def test_replay_without_handoffs_is_unchanged():
    replay = handoff_replay([])
    assert replay.continuity.state == "opening"
    assert replay.market_intervals == [(history.SECOND, 60 * history.SECOND)]


def test_capture_turns_follow_handoffs_and_return_to_an_interrupted_capture():
    from backend.markets.market_depth.archive_heatmap import capture_turns

    day = date(2026, 11, 11)
    turns = capture_turns(
        [
            (day, "night", "CL", 0, 10),
            (day, "night", "CL", 12, 20),
            (day, "day", "CL", 21, 30),
            (day, "backup", "CL", 31, 40),
            (day, "day", "CL", 41, 50),
        ]
    )
    assert turns[day, "night", "CL"] == [(0, 20)]
    assert turns[day, "day", "CL"] == [(21, 30), (41, 50)]
    assert turns[day, "backup", "CL"] == [(31, 40)]


@pytest.mark.parametrize(
    "reason, blocked",
    [
        ("alternative_capture", False),
        ("verified_duplicate", False),
        ("overlap_quarantine", True),
    ],
)
def test_only_unresolved_overlaps_block_a_replay(reason, blocked):
    reader = object.__new__(DepthArchive)
    reader.recordings = {"a": {"artifact": "parquet/a", "rows": 10}}
    window = dict(alias="CLZ6", start_ns=0, end_ns=5, reason=reason)
    reader.publication = {"sources": {"a": {"spans": [[0, 10]], "withheld": [window]}}}
    reader.build = {"raw_parquet": ["parquet/a"], "canonical_spans": {"a": [[0, 10]]}}
    row = dict(
        source="a", alias="CLZ6", first_event_ns=6, last_event_ns=9,
        tick_sizes=1, size_multipliers=1,
    )  # fmt: skip
    session = {"session_start_ns": 0, "session_end_ns": 20}
    reader.capture(row, session, require_local=False)
    assert bool(row["replay_unavailable"]) is blocked


def test_latest_week_ends_on_the_latest_recorded_date():
    from datetime import datetime, timezone

    from backend.markets.market_depth.coverage import SESSION_RULE
    from backend.markets.market_depth.selection import selection_catalog

    latest = date(2026, 12, 18)
    now = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    contracts = [
        (
            DepthArchive.contract("NYMEX", symbol, "FUTURES", latest),
            SESSION_RULE,
            latest,
        )
        for symbol in ("CLF7", "NGF7")
    ]
    crude, gas = selection_catalog(contracts, {}, now)[0]
    assert (crude["from_date"], crude["through"]) == (date(2026, 12, 12), latest)
    assert crude["last_trading_date"] == date(2026, 12, 21)
    assert gas["last_trading_date"] == date(2027, 1, 31)


def test_small_catalog_tables_are_read_from_one_local_copy(tmp_path):
    run = tmp_path / "archive" / "run-1"
    day = run / "recording_segments" / "exchange=NYMEX" / "session_date=2026-11-11"
    large = run / "liquidity_daily" / "exchange=NYMEX" / "session_date=2026-11-11"
    day.mkdir(parents=True)
    large.mkdir(parents=True)
    with duckdb.connect() as db:
        db.execute(f"COPY (SELECT 'CLZ6' AS symbol) TO '{day}/a.parquet'")
        db.execute(f"COPY (SELECT 7 AS price_ticks) TO '{large}/a.parquet'")
    with duckdb.connect(str(run / "liquidity.duckdb")) as db:
        db.execute("SET file_search_path = ?", [str(run)])
        for name in ("recording_segments", "liquidity_daily"):
            db.execute(
                f"CREATE VIEW {name} AS SELECT * FROM read_parquet("
                f"'{name}/**/*.parquet', hive_partitioning = true)"
            )
    reader = object.__new__(DepthArchive)
    reader.run, reader._build_fingerprint = run, "build"
    query = "SELECT symbol, exchange, session_date FROM recording_segments"

    with reader.catalog() as db:
        original = db.execute(query).fetchall()
    assert not list(tmp_path.glob("state*"))

    reader.state = tmp_path / "state"
    abandoned = reader.state / "market_depth_catalog" / ".partial-old"
    abandoned.mkdir(parents=True)
    os.utime(abandoned, (0, 0))
    with reader.catalog() as db:
        assert db.execute(query).fetchall() == original
    (day / "a.parquet").unlink()
    with reader.catalog() as db:
        assert db.execute(query).fetchall() == original
        assert db.execute("SELECT price_ticks FROM liquidity_daily").fetchall() == [
            (7,)
        ]
    copies = list((reader.state / "market_depth_catalog").iterdir())
    assert len(copies) == 1

    # Another build never reads this copy, and an unwritable state falls back to the archive.
    reader._build_fingerprint = "rebuilt"
    reader.state = run / "liquidity.duckdb"
    with reader.catalog() as db:
        assert db.execute("SELECT price_ticks FROM liquidity_daily").fetchall() == [
            (7,)
        ]


def test_helpers_imported_by_installed_plugin_releases_keep_their_names():
    from backend.markets.market_depth import preparation, preparation_records

    for old, new in (
        ("_read", "read_record"),
        ("_read_error", "read_failure"),
        ("_retry_later", "retry_later"),
        ("_write_failure", "write_failure"),
    ):
        assert getattr(preparation, old) is getattr(preparation_records, new)
    for name in ("_planning_catalog", "_resume_path", "root_priority", "worker"):
        assert callable(getattr(preparation, name))

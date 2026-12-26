import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import backend.storage as storage
from backend.markets.crypto import history
from backend.markets.crypto.model import INSTRUMENTS, MINUTE, bar
from backend.markets.crypto.http import Throttled
from backend.orchestration.tiers import FAST, focus, lane_tier


def test_history_and_current_collections_have_disjoint_lanes():
    live = "crypto/sync_binance.py"
    archive = "crypto/sync_history.py"
    assert (
        lane_tier(focus(FAST, [live]), "crypto_current").run_name
        == "fast_crypto_current"
    )
    assert (
        lane_tier(focus(FAST, [archive]), "crypto_history").run_name
        == "fast_crypto_history"
    )
    with pytest.raises(ValueError):
        lane_tier(focus(FAST, [live, archive]), "crypto_current")


@pytest.mark.integration
def test_history_summary_only_opens_routed_exchanges(tmp_path):
    (tmp_path / "state").mkdir()
    history.summary(tmp_path, storage.for_root(tmp_path), [], {}, {})
    summary = json.loads((tmp_path / "state" / "crypto_history.json").read_text())
    assert set(summary["counts"]) == {
        "binance_missing_archive_days",
        "kraken_missing_archive_days",
        "hyperliquid_missing_archive_days",
    }
    assert set(summary["deferred"]) == {"binance", "kraken", "hyperliquid"}


def test_archive_quarters_and_retry_after():
    now = history.midnight("2027-07-12")
    assert [edition for edition, _ in history.editions(now)] == [
        "Full",
        "2026Q4",
        "2027Q1",
        "2027Q2",
    ]
    assert Throttled("too many", "1800").delay == 1800
    assert Throttled("too many").delay == 900


def test_malformed_publisher_metadata_is_a_stream_failure(tmp_path):
    from unittest.mock import MagicMock

    from backend.markets.crypto import publisher_archive

    session = MagicMock()
    response = session.get.return_value.__enter__.return_value
    response.text = "   "
    with pytest.raises(ValueError, match="checksum"):
        with publisher_archive.binance_metrics(
            session, "BTCUSDT", "2026-01-01", tmp_path
        ):
            pytest.fail("empty checksum accepted")
    response.status_code = 206
    response.headers = {"ETag": "test"}
    with pytest.raises(ValueError, match="range"):
        publisher_archive.RangeZip(session, ["https://example.test/part"], tmp_path)


@pytest.mark.integration
def test_an_empty_answer_does_not_complete_a_backfill(tmp_path):
    i = next(i for i in INSTRUMENTS if i.id == "binance:spot:BTCUSDT")
    stream = history.Stream(i, "bars")
    db = storage.for_root(tmp_path).database_for("binance")
    client = SimpleNamespace(pages=lambda *_: iter([[]]))
    with patch.dict(history.CLIENTS, {"binance": lambda _: client}):
        with pytest.raises(ValueError, match="No bars"):
            history.backfill_slice(
                db, stream, None, tmp_path, history.midnight("2026-12-10")
            )
    assert history.cursor(db, history.HISTORY, stream.scope) is None


@pytest.mark.integration
def test_rest_backfill_reopens_and_keeps_cursor_on_transport_failure(tmp_path):
    i = next(i for i in INSTRUMENTS if i.id == "binance:spot:BTCUSDT")
    stream = history.Stream(i, "bars")
    today = history.midnight("2026-12-10")
    db = storage.for_root(tmp_path).database_for("binance")

    class Client:
        def __init__(self):
            self.fail = False

        def pages(self, instrument, feed, start, end):
            yield [bar(end - MINUTE, 100, 101, 99, 100, 1)]
            if self.fail:
                raise TimeoutError("publisher")

    client = Client()
    with patch.dict(history.CLIENTS, {"binance": lambda _: client}):
        assert history.backfill_slice(db, stream, None, tmp_path, today)
        previous = history.cursor(db, history.HISTORY, stream.scope)
        assert previous.cursor == today - 7 * history.DAY
        db.release()
        client.fail = True
        with pytest.raises(TimeoutError):
            history.backfill_slice(db, stream, None, tmp_path, today)
        assert (
            history.cursor(db, history.HISTORY, stream.scope).cursor == previous.cursor
        )
        client.fail = False
        assert history.backfill_slice(db, stream, None, tmp_path, today)
        assert (
            history.cursor(db, history.HISTORY, stream.scope).cursor
            == today - 14 * history.DAY
        )
        with db.read() as con:
            assert con.execute("SELECT count(*) FROM crypto_latest").fetchone()[0] == 2


@pytest.mark.integration
def test_kraken_archive_checkpoint_is_atomic_and_resume_does_not_duplicate(
    tmp_path, monkeypatch
):
    instrument = next(i for i in INSTRUMENTS if i.id == "kraken:spot:XXBTZUSD")
    db = storage.for_root(tmp_path).database_for("kraken")
    source = tmp_path / "test-XBTUSD_1.csv"
    epoch = int(datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp())
    source.write_text("".join(f"{epoch + n * 60},1,2,1,2,0.3,1\n" for n in range(5)))
    monkeypatch.setattr(history, "BATCH_SIZE", 2)
    monkeypatch.setattr(history, "kraken_member", lambda *_: source)
    assert not history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    progress = history.cursor(db, history.ARCHIVE, instrument.id + "/Full")
    assert progress.rows_committed == 2 and progress.cursor["offset"]
    db.release()
    original = source.read_bytes()
    source.write_bytes(original.replace(b"0.3", b"0.4"))
    os.utime(source, (100, 100))
    with pytest.raises(ValueError, match="changed after"):
        history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    assert history.cursor(db, history.ARCHIVE, instrument.id + "/Full") == progress

    # A remounted archive can report a different mtime for unchanged bytes.
    source.write_bytes(original)
    os.utime(source, (200, 200))
    assert not history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    assert not history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    assert history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    assert history.kraken_archive_batch(db, instrument, "Full", None, tmp_path)
    with db.read() as con:
        assert (
            con.execute("SELECT count(*) FROM crypto_observations").fetchone()[0] == 5
        )
        assert (
            con.execute("SELECT source_rows FROM crypto_archive_imports").fetchone()[0]
            == 5
        )


@pytest.mark.integration
def test_completed_binance_metrics_history_retries_recorded_archive_gap(
    tmp_path, monkeypatch
):
    from contextlib import nullcontext
    from backend.storage.ingest import set_checkpoint

    item = next(i for i in INSTRUMENTS if i.id == "binance:perp:BTCUSDT")
    stream = history.Stream(item, "metrics")
    db = storage.for_root(tmp_path).database_for("binance")
    now = history.midnight("2026-12-10")
    label = "2026-10-12"
    scope = f"{stream.scope}/{label}"
    with db.write(priority="bulk") as con:
        set_checkpoint(
            con, history.HISTORY, stream.bounds(now)[0], stream.scope, complete=True
        )
        set_checkpoint(con, history.PUBLISHER_GAP, {"day": label}, scope)

    checked = []

    def metrics(session, symbol, day, cache):
        checked.append(day)
        return nullcontext(
            None if len(checked) == 1 else (tmp_path / "fixture.csv", "fixture")
        )

    monkeypatch.setattr(history, "binance_metrics", metrics)
    monkeypatch.setattr(history, "import_file", lambda *_args, **_kwargs: 1)
    assert history.backfill_slice(db, stream, None, tmp_path, now)
    assert not history.backfill_slice(db, stream, None, tmp_path, now)
    assert history.backfill_slice(db, stream, None, tmp_path, now + history.DAY)
    assert checked == [label, label]
    assert history.cursor(db, history.PUBLISHER_GAP, scope) is None
    assert history.cursor(db, history.HISTORY, stream.scope).complete

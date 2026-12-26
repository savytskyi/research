"""Incremental customs processing gives the report of a full read, for new, revised and withdrawn slices."""

import hashlib
import json

import pytest

from backend.analytics.russian_seaborne import customs, prepare
from backend.analytics.russian_seaborne.evidence import database
from backend.analytics.russian_seaborne.prepare import customs_report
from backend.analytics.russian_seaborne.sync import status_summary
from backend.common.paths import ROOT
from backend.storage.locks import LockTimeout

NOW = "2026-12-24T10:00:00+00:00"


class Trade:
    def __init__(self, root):
        self.root = root
        self.folder = root / "data/derived/petroleum_trade"
        (self.folder / "slices").mkdir(parents=True)
        self.entries = {}
        self.db = database(root)
        for i in range(6):
            self.put(f"s{i}", 10.0 + i, origin="RU" if i % 2 else None)

    def put(self, sid, value, origin="RU"):
        rows = [
            dict(
                source="A",
                reporter="TR",
                product="crude",
                flow="imports",
                origin_country=origin,
                partner="RU",
                period="2026-09",
                value=value,
            )
        ]
        content = json.dumps({"rows": rows}).encode()
        sha = hashlib.sha256(content).hexdigest()
        file = f"slices/{sid}-{sha[:20]}.json"
        (self.folder / file).write_bytes(content)
        self.entries[sid] = dict(
            id=sid,
            source="A",
            reporter="TR",
            product="crude",
            flow="imports",
            unit="tonnes",
            measure="w",
            district="national",
            partners=["RU"],
            file=file,
            sha256=sha,
        )
        (self.folder / "index.json").write_text(
            json.dumps({"slices": list(self.entries.values()), "published_at": NOW})
        )

    def run(self, **options):
        report = customs_report(self.root, self.db, NOW, **options)
        processing = report.pop("processing")
        full = customs_report(self.root)
        full.pop("processing")
        assert report == full
        return processing


@pytest.fixture
def trade(tmp_path):
    return Trade(tmp_path)


def test_unchanged_slices_are_not_read_again(trade, monkeypatch):
    assert trade.run()["customs_slices_read"] == 6
    monkeypatch.setattr(
        customs, "russian_rows", lambda *_: pytest.fail("read an unchanged slice")
    )
    report = customs_report(trade.root, trade.db, NOW)
    assert report["processing"]["customs_slices_reused"] == 6
    assert len(report["series"]) == 3


def test_new_revised_and_withdrawn_slices(trade):
    trade.run()
    trade.put("s1", 99.0)
    trade.put("s9", 5.0)
    del trade.entries["s3"]
    trade.put("s5", 15.0)  # same content
    counts = trade.run()
    assert counts["customs_slices_read"] == 2
    assert counts["customs_revisions_superseded"] == 2
    history = trade.db.rows(
        "SELECT superseded_at, selected, row_count FROM customs_slices WHERE slice_id = 's1' ORDER BY superseded_at"
    )
    assert [r["superseded_at"] for r in history] == [NOW, None]
    assert history[0]["selected"] is None and history[0]["row_count"] == 1


def test_a_revision_that_returns_is_processed_again(trade):
    trade.run()
    trade.put("s1", 99.0)
    trade.run()
    trade.put("s1", 11.0)
    assert trade.run()["customs_slices_read"] == 1


def test_an_interrupted_run_continues(trade, monkeypatch):
    monkeypatch.setattr(customs, "BATCH", 2)
    original, read = customs.russian_rows, []

    def failing(folder, entry):
        if len(read) == 4:
            raise OSError("drive disconnected")
        read.append(entry["id"])
        return original(folder, entry)

    monkeypatch.setattr(customs, "russian_rows", failing)
    with pytest.raises(OSError):
        customs_report(trade.root, trade.db, NOW)
    monkeypatch.setattr(customs, "russian_rows", original)
    assert trade.run()["customs_slices_read"] == 2


def test_rebuild_and_a_new_method_read_everything(trade, monkeypatch):
    trade.run()
    assert trade.run(rebuild=True)["customs_slices_read"] == 6
    monkeypatch.setattr(customs, "METHOD", "next")
    assert trade.run()["customs_slices_read"] == 6
    assert trade.run()["customs_slices_read"] == 0


def test_a_damaged_new_slice_is_rejected(trade):
    trade.put("s1", 99.0)
    (trade.folder / trade.entries["s1"]["file"]).write_text('{"rows": []}')
    with pytest.raises(ValueError, match="checksum"):
        customs_report(trade.root, trade.db, NOW)


def test_a_busy_database_stops_the_run_instead_of_publishing_without_customs(
    trade, monkeypatch
):
    config = json.loads((ROOT / "config/russian_seaborne.json").read_text())

    def busy(*args, **kwargs):
        raise LockTimeout("timed out")

    monkeypatch.setattr(customs, "current_rows", busy)
    with pytest.raises(LockTimeout):
        prepare.build(trade.root, config, trade.db, NOW, feed={})

    def broken(*args, **kwargs):
        raise ValueError("Customs slice checksum mismatch")

    monkeypatch.setattr(customs, "current_rows", broken)
    result = prepare.build(trade.root, config, trade.db, NOW, feed={})
    assert result["statuses"]["customs"] == "failed"


def test_status_page_summary_names_problems_and_waiting_sources():
    result = dict(
        computed_at=NOW,
        statuses=dict(customs="failed", gfw="unavailable", portwatch="available"),
        ais=dict(raw_count=7, regions=[dict(latest_observation=None)]),
        customs=dict(status="failed", detail="OSError"),
        feed=dict(poll_status="ok", last_success_at=NOW),
    )
    summary = status_summary(
        result, dict(kystverket=dict(status="credentials_required")), True
    )
    assert summary["status"] == "partial"
    assert summary["errors"] == [dict(item="customs", error="OSError")]
    assert "kystverket: credentials required" in summary["live"]["detail"]
    assert "portwatch" not in summary["live"]["detail"]

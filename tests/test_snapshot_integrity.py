"""Damaged futures quote snapshots: found, recorded, never deleted, and never in the way of new prices."""

import json
from pathlib import Path

import pytest

from backend.common import common
from backend.markets.pricing import contracts, snapshot_integrity
from tests.test_contract_prices import snapshot


def captured(root, day, price):
    s = snapshot(day, kind="live", prices=(price, 81, 82, 83, 84, 85))
    assert contracts.retain(root, "test", s, intraday=True)
    return s, contracts.snapshot_path(root, "test", s)


def lose_blocks(path):
    """What a drive that disconnects leaves behind: the right name and size, some blocks never written."""
    content = bytearray(Path(path).read_bytes())
    content[: len(content) // 2] = b"\0" * (len(content) // 2)
    content[2] = 0x86
    Path(path).write_bytes(bytes(content))
    return bytes(content)


def test_damage_is_recorded_once_and_kept(tmp_path):
    _, bad = captured(tmp_path, "2026-10-08", 80)
    _, good = captured(tmp_path, "2026-10-09", 81)
    content = lose_blocks(bad)
    for _ in range(2):
        rows = list(contracts.readable_envelopes(tmp_path, [bad, good]))
        assert [path for path, _ in rows] == [good]
    register = snapshot_integrity.load(tmp_path)
    assert register["counts"]["damaged_files"] == 1
    assert register["files"][0]["trading_date"] == "2026-10-08"
    assert register["files"][0]["zero_bytes"] == content.count(0)
    assert register["errors"][0]["item"] == "2026-10-08 quotes"
    assert bad.read_bytes() == content


def test_nightly_check_covers_every_day_and_reports_new_damage_once(tmp_path):
    _, old = captured(tmp_path, "2026-10-01", 80)
    captured(tmp_path, "2026-10-09", 81)
    lose_blocks(old)
    assert [row["path"] for row in snapshot_integrity.verify(tmp_path)] == [
        old.relative_to(tmp_path).as_posix()
    ]
    assert snapshot_integrity.verify(tmp_path) == []
    assert snapshot_integrity.load(tmp_path)["counts"] == dict(
        verified_files=1, damaged_files=1
    )


def test_missing_storage_is_not_reported_as_an_intact_archive(tmp_path):
    with pytest.raises(FileNotFoundError):
        snapshot_integrity.verify(tmp_path)


def test_retaining_the_same_content_again_restores_it_beside_the_damaged_bytes(
    tmp_path,
):
    s, path = captured(tmp_path, "2026-10-08", 80)
    content = lose_blocks(path)
    assert contracts.retain(tmp_path, "test", s, intraday=True)
    assert contracts.read_envelope(path)["snapshot"] == s
    [kept] = path.parent.glob("*.damaged-*")
    assert kept.read_bytes() == content
    register = snapshot_integrity.load(tmp_path)
    assert register["status"] == "ok"
    assert register["files"][0]["state"] == "recovered"
    assert not contracts.retain(tmp_path, "test", s, intraday=True)


@pytest.mark.parametrize(
    "write",
    [
        lambda path: common.atomic_write_bytes(path, b"{}"),
        lambda path: common.atomic_write_json({}, path),
    ],
)
def test_content_reaches_the_drive_before_the_name(tmp_path, monkeypatch, write):
    events = []
    fsync, replace = common.os.fsync, common.os.replace
    monkeypatch.setattr(
        common.os, "fsync", lambda fd: (events.append("fsync"), fsync(fd))
    )
    monkeypatch.setattr(
        common.os, "replace", lambda *a: (events.append("replace"), replace(*a))
    )
    write(tmp_path / "x.json")
    assert events == ["fsync", "replace"]
    assert json.loads((tmp_path / "x.json").read_text()) == {}

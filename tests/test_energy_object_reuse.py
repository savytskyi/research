"""Content-addressed energy objects: reused by size without re-reading the store (2026-12-07: re-hashing all 110k
objects read ~4.4 GB back from the external HDD per publication), with rotating checksum verification and repair, and
a full on-demand verifier."""

import hashlib
import io
from pathlib import Path
from unittest import mock

from backend.markets.energy import prepared
from backend.markets.energy.prepared import write_object
from scripts.maintenance.verify_energy_objects import verify


def _not_today(sha):
    return False


def test_new_object_is_written_and_existing_one_is_not_read(tmp_path):
    payload = b'{"points": [1, 2, 3]}'
    prepared.object_stats.clear()
    stored = write_object(tmp_path, payload)
    path = tmp_path / "data/energy" / stored["file"]
    assert (
        stored["sha256"] == hashlib.sha256(payload).hexdigest()
        and path.read_bytes() == payload
    )
    before = path.stat().st_mtime_ns
    with (
        mock.patch.object(prepared, "_verify_today", _not_today),
        mock.patch.object(
            Path, "read_bytes", side_effect=AssertionError("existing object re-read")
        ),
    ):
        assert write_object(tmp_path, payload) == stored
    assert path.stat().st_mtime_ns == before
    assert prepared.object_stats == {"written": 1, "reused": 1}


def test_damaged_object_of_another_size_is_rewritten(tmp_path):
    payload = b'{"points": [4, 5, 6]}'
    stored = write_object(tmp_path, payload)
    path = tmp_path / "data/energy" / stored["file"]
    path.write_bytes(payload[:5])  # truncated by an outside fault
    with mock.patch.object(prepared, "_verify_today", _not_today):
        write_object(tmp_path, payload)
    assert path.read_bytes() == payload


def test_same_size_damage_is_repaired_when_its_bucket_is_verified(tmp_path):
    payload = b'{"points": [7, 8, 9]}'
    stored = write_object(tmp_path, payload)
    path = tmp_path / "data/energy" / stored["file"]
    path.write_bytes(payload.replace(b"7", b"0"))  # same size, wrong content
    prepared.object_stats.clear()
    with mock.patch.object(prepared, "_verify_today", lambda sha: True):
        write_object(tmp_path, payload)
    assert path.read_bytes() == payload
    assert prepared.object_stats == {"verified": 1, "repaired_checksum": 1}
    assert "repaired_checksum 1" in prepared.object_summary()


def test_every_object_falls_in_exactly_one_bucket_over_a_cycle():
    sha = hashlib.sha256(b"x").hexdigest()
    days = [
        d for d in range(prepared.VERIFY_BUCKETS) if prepared._verify_today(sha, day=d)
    ]
    assert len(days) == 1


def test_full_verifier_reports_and_optionally_removes_damaged_objects(tmp_path):
    good = write_object(tmp_path, b'{"a": 1}')
    bad = write_object(tmp_path, b'{"b": 2}')
    bad_path = tmp_path / "data/energy" / bad["file"]
    bad_path.write_bytes(b'{"b": 3}')
    result = verify(tmp_path, out=io.StringIO())
    assert (
        result["checked"] == 2
        and result["damaged"] == [Path(bad["file"]).name]
        and bad_path.exists()
    )
    result = verify(tmp_path, remove=True, out=io.StringIO())
    assert result["removed"] == [Path(bad["file"]).name] and not bad_path.exists()
    assert (tmp_path / "data/energy" / good["file"]).exists()

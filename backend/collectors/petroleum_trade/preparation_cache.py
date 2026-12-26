"""Reuse completed petroleum preparation for unchanged Comtrade reporter inputs."""

import hashlib
import json
import os
from pathlib import Path

from backend.common.common import atomic_write_bytes

OUTPUT = "data/derived/petroleum_trade"


def preparation_version():
    """Invalidate checkpoints when code or classifications used to build the rows change."""
    paths = (
        "backend/collectors/petroleum_trade/prepare.py",
        "backend/collectors/petroleum_trade/normalize.py",
        "backend/collectors/comtrade/adapter.py",
        "backend/collectors/comtrade/mapping.py",
        "backend/markets/energy/countries.py",
        "backend/markets/energy/models.py",
        "backend/markets/energy/time.py",
        "backend/markets/energy/units.py",
        "config/countries.json",
    )
    checkout = Path(__file__).resolve().parents[3]
    digest = hashlib.sha256(b"petroleum preparation checkpoint v1\0")
    for path in paths:
        digest.update(hashlib.sha256((checkout / path).read_bytes()).digest())
    return digest.hexdigest()


def identity(stat):
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def renumbered(stamp, current):
    """True when only the inode differs. exFAT numbers a new file provisionally and again once it has been flushed, so
    the number says nothing about the content; a rewritten file has other timestamps."""
    return stamp[:1] + stamp[2:] == current[:1] + current[2:]


def track_read(path, inputs, root):
    with path.open("rb") as handle:
        before = identity(os.fstat(handle.fileno()))
        content = handle.read()
        after = identity(os.fstat(handle.fileno()))
    if before != after:
        raise ValueError(f"Trade input changed during preparation: {path.name}")
    inputs[str(path.relative_to(root))] = before
    return content


class ReporterCache:
    def __init__(self, root, path, version):
        self.root = root
        self.version = version
        self.path = root / "state/petroleum_trade_preparation" / path.name

    def load(self):
        try:
            digest, _, content = self.path.read_bytes().partition(b"\n")
            if digest != hashlib.sha256(content).hexdigest().encode():
                return None
            result = json.loads(content)
            if result["version"] != self.version:
                return None
            outputs = {f"{OUTPUT}/{e['file']}": e["sha256"] for e in result["entries"]}
            refreshed = {}
            for name, stamp in result["files"].items():
                path = self.root / name
                current = identity(path.stat())
                if current == stamp:
                    continue
                if renumbered(stamp, current):
                    refreshed[name] = current
                    continue
                # exFAT can finalize timestamps after an atomic rename. Recheck
                # the published bytes before reusing a group with shifted stamps.
                if name not in outputs:
                    return None
                with path.open("rb") as handle:
                    before = identity(os.fstat(handle.fileno()))
                    actual = hashlib.file_digest(handle, "sha256").hexdigest()
                    after = identity(os.fstat(handle.fileno()))
                if before != after or actual != outputs[name]:
                    return None
                refreshed[name] = after
            if refreshed:
                result["files"].update(refreshed)
                self._write(result)
            return result
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, inputs, entries, partition, references, coverage):
        try:
            outputs = [f"{OUTPUT}/{entry['file']}" for entry in entries]
            files = {
                **inputs,
                **{name: identity((self.root / name).stat()) for name in outputs},
            }
        except OSError as exc:
            print(f"PETROLEUM PREPARE checkpoint unavailable: {exc}", flush=True)
            return
        self._write(
            dict(
                version=self.version,
                files=files,
                entries=entries,
                partition=partition,
                references=references,
                coverage=coverage,
            )
        )

    def _write(self, result):
        content = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
        try:
            atomic_write_bytes(
                self.path,
                hashlib.sha256(content).hexdigest().encode() + b"\n" + content,
            )
        except OSError as exc:
            print(f"PETROLEUM PREPARE checkpoint unavailable: {exc}", flush=True)

"""Import every application module in a fresh, guarded Python interpreter."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def probe(runtime_root):
    import argparse
    import csv
    import importlib
    import sqlite3
    import tempfile
    import threading
    from unittest.mock import patch

    import dotenv
    import duckdb
    import requests

    from backend.common import testguard

    testguard.install()
    tempfile.gettempdir()
    violations = []
    module = ""

    def refuse(event):
        violations.append(f"{module}: {event}")
        raise AssertionError(violations[-1])

    runtime_paths = (
        runtime_root,
        *(ROOT / name for name in ("data", "state", "reports", "logs")),
    )

    def audit(event, args):
        if event == "open":
            path, _, flags = args
            if flags & (
                os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
            ):
                refuse(f"file write: {path}")
            if isinstance(path, (str, bytes)):
                path = Path(os.fsdecode(path))
                if (
                    any(path.is_relative_to(root) for root in runtime_paths)
                    or path.name == ".env"
                    or path.name.startswith(".env.")
                    or path.suffix in {".sqlite", ".sqlite3", ".duckdb"}
                ):
                    refuse(f"runtime file read: {path}")
        elif event in {
            "os.mkdir",
            "os.remove",
            "os.rename",
            "os.rmdir",
            "os.link",
            "os.symlink",
            "os.chmod",
            "os.utime",
            "os.chdir",
            "os.system",
            "os.exec",
            "os.fork",
            "os.posix_spawn",
            "os.kill",
            "subprocess.Popen",
            "socket.connect",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.sendto",
            "sqlite3.connect",
        }:
            refuse(event)

    # Disable bytecode writes and install the probe after test guard setup.
    sys.dont_write_bytecode = True
    paths = sorted(
        path
        for directory in ("backend", "deploy", "scripts")
        for path in (ROOT / directory).rglob("*.py")
    )
    sys.addaudithook(audit)

    def blocked(name):
        def call(*args, **kwargs):
            refuse(name)

        return call

    with (
        patch.object(duckdb, "connect", blocked("DuckDB connection")),
        patch.object(duckdb, "sql", blocked("DuckDB query")),
        patch.object(duckdb, "execute", blocked("DuckDB query")),
        patch.object(duckdb, "query", blocked("DuckDB query")),
        patch.object(sqlite3, "connect", blocked("SQLite connection")),
        patch.object(dotenv, "load_dotenv", blocked("dotenv loading")),
        patch.object(dotenv, "dotenv_values", blocked("dotenv reading")),
        patch.object(dotenv.main, "load_dotenv", blocked("dotenv loading")),
        patch.object(dotenv.main, "dotenv_values", blocked("dotenv reading")),
        patch.object(requests.Session, "request", blocked("HTTP request")),
        patch.object(threading.Thread, "start", blocked("thread start")),
        patch.object(argparse.ArgumentParser, "parse_args", blocked("CLI parsing")),
    ):
        for path in paths:
            parts = path.relative_to(ROOT).with_suffix("").parts
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            state = (
                dict(os.environ),
                sys.excepthook,
                sys.path[:],
                csv.field_size_limit(),
            )
            try:
                importlib.import_module(module)
            except (Exception, SystemExit) as exc:
                violations.append(f"{module}: {type(exc).__name__}: {exc}")
            if state != (
                dict(os.environ),
                sys.excepthook,
                sys.path[:],
                csv.field_size_limit(),
            ):
                violations.append(f"{module}: changed process settings")

    if violations:
        raise AssertionError("\n".join(violations))


@pytest.mark.integration
def test_application_imports_do_no_runtime_work(tmp_path):
    result = subprocess.run(
        [sys.executable, "-B", __file__, str(tmp_path)],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "SR_RUNTIME_ROOT": str(tmp_path),
            "SR_SYNC_FAILED_STEPS": "invalid outside a scheduler invocation",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == result.stderr == ""


def test_validation_failure_reports_partial_checks_without_changing_exception_hook(
    monkeypatch,
):
    from backend.analytics.pipeline import validate

    writes = []
    hook = sys.excepthook

    def crash(checks):
        checks.append({"dataset": "jodi/test", "status": "PASS"})
        raise ValueError("invalid input")

    monkeypatch.setattr(validate, "_validate", crash)
    monkeypatch.setattr(
        validate, "atomic_write_csv", lambda frame, path: writes.append((frame, path))
    )
    for _ in range(2):
        with pytest.raises(ValueError, match="invalid input"):
            validate.main()

    for frame, path in writes:
        assert path == validate.REPORT_PATH
        assert list(frame["dataset"]) == ["jodi/test", "validation"]
        assert list(frame["status"]) == ["PASS", "FAIL"]
        assert frame.iloc[-1]["detail"] == "crashed: ValueError: invalid input"
    assert len(writes) == 2
    assert sys.excepthook is hook


if __name__ == "__main__":
    probe(Path(sys.argv[1]))

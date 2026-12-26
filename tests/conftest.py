"""Test session setup: the production guard, isolated storage, test categories and shared fixtures (docs/testing.md).

Storage environment variables apply only to the production root (the checkout). Pointing them at a session-private
temporary directory means any code under test that reaches the checkout's storage (e.g. lib.common.append_run_log
without a patched root) writes there, never into <checkout>/data/db or a production database.
"""

import atexit
import os
import shutil
import sys
import tempfile

# Test-mode safety guard (lib/testguard.py), on before any application module is imported and inherited by every
# child process: no network beyond loopback (no publisher, API or IBKR), no production database opened for writing,
# no file written under a production directory, no production job or interpreter started.
os.environ["SR_TEST_MODE"] = "1"
os.environ.pop("SR_RUNTIME_ROOT", None)
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from backend.common import testguard  # noqa: E402

testguard.install()
# Child Pythons (subprocess, runpy'd sync scripts) install the same guard through lib/obs_boot/sitecustomize.py.
os.environ["PYTHONPATH"] = os.pathsep.join(
    p
    for p in (
        os.path.join(_REPO, "backend/common/obs_boot"),
        _REPO,
        os.environ.get("PYTHONPATH", ""),
    )
    if p
)

_SESSION = tempfile.mkdtemp(prefix="storage-tests-")
atexit.register(shutil.rmtree, _SESSION, ignore_errors=True)
for _name in [k for k in os.environ if k.startswith(("SR_STORAGE_", "OIL_STORAGE_"))]:
    os.environ.pop(_name)
os.environ["SR_STORAGE_DIR"] = os.path.join(_SESSION, "db")
# A configured database directory must exist with its marker (python -m backend.storage init); never created implicitly.
os.makedirs(os.environ["SR_STORAGE_DIR"])
open(os.path.join(os.environ["SR_STORAGE_DIR"], ".oil-storage"), "w").close()
os.environ["SR_STORAGE_LOCK_DIR"] = os.path.join(_SESSION, "locks")
# Structured logs of code under test go to the session directory, never the checkout's logs/.
os.environ["SR_LOG_DIR"] = os.path.join(_SESSION, "logs")
os.environ["SR_STORAGE_TEMP_DIR"] = os.path.join(_SESSION, "tmp")
# Every temporary file of this test process (and its children, through TMPDIR) goes below the session directory, so
# fixed names in the temporary directory (e.g. a sync status file, whose directory also holds the tier locks) are never
# shared between pytest-xdist workers or with other processes on the host.
os.environ["TMPDIR"] = _SESSION
tempfile.tempdir = _SESSION

import pytest  # noqa: E402

sys.path.insert(
    0, os.path.dirname(os.path.abspath(__file__))
)  # pytest's default import mode does this too
from categories import CATEGORIES, FLAKY, category_of  # noqa: E402  (tests/categories.py)


@pytest.fixture
def sync_runtime_root():
    """Runtime root inside the current worker's temporary directory."""
    from pathlib import Path

    with tempfile.TemporaryDirectory(prefix="sync-runtime-") as directory:
        yield Path(directory)


@pytest.fixture
def production_layout(tmp_path, monkeypatch):
    """Resolve production paths from a synthetic checkout's Git metadata."""
    import json

    checkout = tmp_path / "checkout"
    production = tmp_path / "production"
    volume = tmp_path / "archive"
    metadata = checkout / ".git"
    metadata.mkdir(parents=True)
    production.mkdir()
    volume.mkdir()
    (production / "data").symlink_to(volume, target_is_directory=True)
    (metadata / "storage-layout.json").write_text(
        json.dumps({"root": str(production), "storage_dir": str(volume / "db")}),
        encoding="utf-8",
    )
    with monkeypatch.context() as patch:
        patch.setattr(testguard, "_CODE_ROOT", checkout)
        testguard.production_paths.cache_clear()
        try:
            yield production, volume
        finally:
            testguard.production_paths.cache_clear()


def pytest_configure(config):
    """A run naming test files or node ids (a focused run) without its own -m runs every offline test in them; the
    unit-only default of pytest.ini applies to the whole-suite run."""
    args = [str(a) for a in config.invocation_params.args]
    explicit_marker = any(
        a == "-m" or a.startswith("-m") and not a.startswith("--") for a in args
    )
    named_tests = any(
        not a.startswith("-") and a.split("::")[0].endswith(".py") for a in args
    )
    if named_tests and not explicit_marker:
        config.option.markexpr = "not live"


def pytest_collection_modifyitems(config, items):
    """Give every test exactly one category marker (unit unless tests/categories.py or a marker says otherwise) and
    skip live tests unless SR_TEST_LIVE=1."""
    live_enabled = testguard.live()
    for item in items:
        explicit = [name for name in CATEGORIES if item.get_closest_marker(name)]
        category = explicit[0] if explicit else category_of(item.nodeid)
        if not explicit:
            item.add_marker(getattr(pytest.mark, category))
        if category == "live" and not live_enabled:
            item.add_marker(
                pytest.mark.skip(
                    reason=f"live test: set {testguard.LIVE_ENV}=1 to run (docs/testing.md)"
                )
            )


WORKERS_ENV = "SR_TEST_WORKERS"
DEFAULT_WORKERS = 4
WORKER_MEMORY_GB = 1.0  # peak per worker in the integration suite was ~0.75 GB
MEMORY_RESERVE_GB = 2.0  # left for production


def available_memory_gb():
    """Free + inactive + speculative + purgeable memory (macOS vm_stat), or None when it cannot be read."""
    import re
    import subprocess

    try:
        out = subprocess.run(
            ["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    page = re.search(r"page size of (\d+) bytes", out)
    pages = {
        name: int(value)
        for name, value in re.findall(r"^Pages (\w+):\s+(\d+)\.", out, re.M)
    }
    if not page or "free" not in pages:
        return None
    usable = sum(
        pages.get(name, 0) for name in ("free", "inactive", "speculative", "purgeable")
    )
    return usable * int(page.group(1)) / 1e9


def recommended_workers(environ=os.environ, memory_gb=None):
    """(workers, reason) for `pytest -n auto`: SR_TEST_WORKERS when set, else DEFAULT_WORKERS reduced so that every
    worker has WORKER_MEMORY_GB of currently available memory after MEMORY_RESERVE_GB for production (at least 1)."""
    if environ.get(WORKERS_ENV, "").strip():
        try:
            return max(
                1, int(environ[WORKERS_ENV])
            ), f"{WORKERS_ENV}={environ[WORKERS_ENV]}"
        except ValueError:
            import warnings

            warnings.warn(
                f"{WORKERS_ENV}={environ[WORKERS_ENV]!r} is not an integer; ignored"
            )
    memory_gb = available_memory_gb() if memory_gb is None else memory_gb
    if memory_gb is None:
        return DEFAULT_WORKERS, "default (available memory unknown)"
    fit = int((memory_gb - MEMORY_RESERVE_GB) // WORKER_MEMORY_GB)
    workers = max(1, min(DEFAULT_WORKERS, fit))
    return workers, f"{memory_gb:.1f} GB available" + (
        "" if workers == DEFAULT_WORKERS else ", reduced from default"
    )


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    """`pytest -n auto` uses recommended_workers(), never one worker per CPU core."""
    workers, reason = recommended_workers()
    config._workers = (workers, reason)
    return workers


def pytest_report_header(config):
    lines = [
        f"research tests: guard on (lib/testguard.py), storage in {_SESSION}, "
        f"live {'ENABLED' if testguard.live() else 'off'}"
    ]
    if getattr(config, "_workers", None):
        lines.append("research tests: -n auto = %d workers (%s)" % config._workers)
    return lines


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Counts by category for the tests that ran (passed, failed or skipped)."""
    counts = {}
    for outcome in (
        "passed",
        "failed",
        "error",
        "skipped",
        "xfailed",
        "xpassed",
        "rerun",
    ):
        for report in terminalreporter.stats.get(outcome, ()):
            if getattr(report, "when", "call") not in ("call", "setup") or not hasattr(
                report, "keywords"
            ):
                continue
            if report.when == "setup" and outcome not in ("skipped", "error"):
                continue
            category = next(
                (name for name in CATEGORIES if name in report.keywords), "unit"
            )
            counts.setdefault(category, {}).setdefault(outcome, 0)
            counts[category][outcome] += 1
    flaky = [
        (report.nodeid, outcome)
        for outcome in ("passed", "failed", "error")
        for report in terminalreporter.stats.get(outcome, ())
        if getattr(report, "when", "") == "call"
        and report.nodeid.split("tests/", 1)[-1] in FLAKY
    ]
    if flaky:
        terminalreporter.section("known flaky tests (tests/categories.py FLAKY)")
        for nodeid, outcome in flaky:
            terminalreporter.write_line(
                f"{outcome:7} {nodeid}: {FLAKY[nodeid.split('tests/', 1)[-1]]}"
            )
    if counts:
        terminalreporter.section("tests by category")
        for category in CATEGORIES:
            if category in counts:
                parts = ", ".join(
                    f"{n} {o}" for o, n in sorted(counts[category].items())
                )
                terminalreporter.write_line(f"{category:12} {parts}")


# ---------------------------------------------------------------------------------------------------------------------
# Shared fixtures. Mock external boundaries (providers, notifications, IBKR, the clock), not internal functions.


@pytest.fixture
def memory_duckdb():
    """A fresh in-memory DuckDB connection, for logic where persistence is irrelevant."""
    import duckdb

    connection = duckdb.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def synthetic_ism_calendar(tmp_path):
    """Two invented years, with holiday shifts and four invented first releases."""
    import json

    path = tmp_path / "config/ism_calendar.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schedule": {
                    "2026": [[5] + [2] * 11, [7] + [4] * 5 + [6] + [4] * 5],
                    "2027": [[5] + [2] * 11, [7] + [4] * 11],
                },
                "releases": [
                    [
                        "manufacturing",
                        "2026-01-05",
                        41.2,
                        "synthetic-manufacturing-january",
                    ],
                    ["services", "2026-01-07", 63.4, "synthetic-services-january"],
                    [
                        "manufacturing",
                        "2026-02-02",
                        43.1,
                        "synthetic-manufacturing-february",
                    ],
                    ["services", "2026-02-04", 61.3, "synthetic-services-february"],
                ],
            }
        )
    )
    return path


@pytest.fixture
def fake_credentials(monkeypatch):
    """Fake provider credentials in the environment (lib/testguard.py has removed the real ones)."""
    values = {
        "EIA_API_KEY": "test-eia",
        "GFW_API_TOKEN": "test-gfw",
        "COMTRADE_API_KEY": "test-comtrade",
        "TELEGRAM_BOT_TOKEN": "test-telegram",
        "TELEGRAM_HOME_ALL_CHAT_ID": "0",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


@pytest.fixture
def notifications(monkeypatch):
    """Captures alerts instead of sending them: a list of (detail, kwargs) for each options sync failure alert."""
    sent = []
    from backend.markets.options import sync_notifications

    monkeypatch.setattr(
        sync_notifications,
        "notify_failure",
        lambda root, detail, **kwargs: sent.append((detail, kwargs)),
    )
    return sent


@pytest.fixture
def no_sleep(monkeypatch):
    """time.sleep returns at once and records the requested delays: retry/backoff logic without real waiting."""
    import threading
    import time

    delays, real, owner = [], time.sleep, threading.get_ident()

    def sleep(seconds):
        # Only the test's own thread: background threads (e.g. storage's idle read-lease release) keep really sleeping
        # and their delays are not mixed into the test's.
        if threading.get_ident() == owner:
            delays.append(seconds)
        else:
            real(seconds)

    monkeypatch.setattr(time, "sleep", sleep)
    return delays

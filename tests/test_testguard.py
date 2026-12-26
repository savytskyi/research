"""The test-mode guard (lib/testguard.py) is active in this session and refuses every route to production."""

import os
import socket
import subprocess
import sys

import pytest

from backend.common import testguard
from backend.common.common import atomic_write_json
from backend.common.testguard import TestModeViolation


def test_guard_is_on_for_the_whole_session():
    assert os.environ["SR_TEST_MODE"] == "1" and testguard.active()


def test_publishers_and_ibkr_are_unreachable():
    with pytest.raises(TestModeViolation):
        socket.create_connection(("api.eia.gov", 443), timeout=1)
    with pytest.raises(TestModeViolation):
        socket.socket().connect(("93.184.215.14", 80))
    with pytest.raises(TestModeViolation):
        socket.socket().connect(("127.0.0.1", 7496))  # TWS, even on loopback


def test_loopback_servers_still_work():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.create_connection(server.getsockname(), timeout=2)
    client.close()
    server.close()


def test_child_processes_are_guarded_too():
    code = "import socket\ntry:\n socket.create_connection(('api.stlouisfed.org', 443), timeout=1)\nexcept Exception as e:\n print(type(e).__name__, isinstance(e, ConnectionRefusedError), 'test mode' in str(e))"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert out.stdout.strip() == "NetworkRefused True True", (
        out.stdout,
        out.stderr[-1000:],
    )


def test_production_storage_and_files_are_refused(production_layout):
    import backend.storage as storage

    production, volume = production_layout
    resolved, protected = testguard.production_paths()
    assert resolved == production.resolve()
    assert volume.resolve() in protected
    with pytest.raises(TestModeViolation):
        storage.for_root(production)
    with pytest.raises(TestModeViolation):
        atomic_write_json({}, production / "state" / "testguard-must-not-exist.json")
    assert not (production / "state" / "testguard-must-not-exist.json").exists()
    for base in protected:
        with pytest.raises(TestModeViolation):
            testguard.check_write_path(base / "x.duckdb", "open for writing")


def test_production_jobs_and_interpreter_are_refused(production_layout):
    from backend.orchestration import step_execution

    production, _ = production_layout
    with pytest.raises(TestModeViolation):
        step_execution.execute(
            [
                str(production / ".venv" / "bin" / "python"),
                str(production / "scripts/sync_fast.py"),
            ],
            5,
            dict(os.environ),
        )
    with pytest.raises(TestModeViolation):
        testguard.check_command(
            [sys.executable, str(production / "scripts/sync_all.py")]
        )


def test_child_test_process_cannot_replace_its_interpreter(tmp_path):
    out = subprocess.run(
        [sys.executable, "-c", 'import os; os.execv("/usr/bin/true", ["true"])'],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode != 0
    assert "refusing to replace the test interpreter" in out.stderr


def test_refusal_looks_like_an_unreachable_host_to_network_code():
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", 7497), timeout=1)


# --- the process-wide guard (install()): file access, databases, processes, DNS, credentials -----------------------


@pytest.fixture
def fake_production(monkeypatch, tmp_path):
    """A production layout (checkout + external volume) protected exactly as the real one is."""
    root, volume = (tmp_path / "prod").resolve(), (tmp_path / "volume").resolve()
    (volume / "db").mkdir(parents=True)
    (volume / "data").mkdir()
    root.mkdir()
    (root / "data").symlink_to(volume / "data")
    (root / "state").mkdir()
    (root / ".venv").mkdir()
    (root / ".env").write_text("TELEGRAM_BOT_TOKEN=real\n")
    (root / "scripts").mkdir()
    (root / "scripts/sync_all.py").write_text("")
    monkeypatch.setattr(
        testguard,
        "_NO_ACCESS",
        testguard._prefixes([volume, root / "state", root / ".env", root / "data"]),
    )
    monkeypatch.setattr(testguard, "_NO_WRITE", testguard._prefixes([root]))
    monkeypatch.setattr(testguard, "_EXEMPT", testguard._prefixes([root / ".venv"]))
    monkeypatch.setattr(testguard, "production_paths", lambda: (root, (volume,)))
    return root, volume


def test_dns_lookups_are_refused():
    with pytest.raises(TestModeViolation, match="DNS lookup of api.telegram.org"):
        socket.getaddrinfo("api.telegram.org", 443)


def test_http_clients_fail_with_the_guard_reason():
    import requests

    with pytest.raises(
        requests.ConnectionError, match="test mode"
    ):  # NetworkRefused is a ConnectionRefusedError
        requests.get("https://api.eia.gov/v2/", timeout=1)


def test_production_data_cannot_be_read_or_written(fake_production):
    root, volume = fake_production
    for path in (
        root / "data" / "x.csv",
        volume / "data" / "x.csv",
        volume / "db" / "fundamentals.duckdb",
        root / "state" / "sync_status.json",
        root / ".env",
    ):
        with pytest.raises(TestModeViolation, match="production data"):
            open(path, "w")
    with pytest.raises(TestModeViolation, match="reads of production data"):
        (root / ".env").read_text()


def test_nothing_in_the_production_checkout_can_be_written(fake_production):
    root, _ = fake_production
    with pytest.raises(TestModeViolation):
        open(root / "scripts/sync_all.py", "a")
    with pytest.raises(TestModeViolation):
        os.remove(root / "scripts/sync_all.py")
    with pytest.raises(TestModeViolation):
        os.rename(root / "scripts/sync_all.py", root / "moved.py")
    assert (root / "scripts/sync_all.py").read_text() == ""  # reading code is fine
    (root / ".venv" / "cache.pyc").write_bytes(b"")  # the shared virtualenv is exempt


def test_databases_on_production_paths_are_refused(fake_production):
    import duckdb
    import sqlite3

    _, volume = fake_production
    with pytest.raises(TestModeViolation):
        duckdb.connect(str(volume / "db" / "options.duckdb"))
    with pytest.raises(TestModeViolation):
        sqlite3.connect(volume / "db" / "system.sqlite")
    duckdb.connect(":memory:").close()


def test_real_dotenv_files_are_not_loaded(fake_production, monkeypatch, tmp_path):
    from dotenv import dotenv_values, load_dotenv

    root, _ = fake_production
    own = tmp_path / "own" / ".env"
    own.parent.mkdir()
    own.write_text("FAKE_SETTING=1\n")
    monkeypatch.setattr(
        testguard, "_TEMP", testguard._prefixes([own.parent])
    )  # the fake production is not "temporary"
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert dotenv_values(root / ".env") == {}
    assert (
        load_dotenv(root / ".env") is False and "TELEGRAM_BOT_TOKEN" not in os.environ
    )
    assert dotenv_values(own) == {
        "FAKE_SETTING": "1"
    }  # a test's own temporary .env works


def test_credentials_are_removed_and_the_scheduler_disabled():
    assert not [k for k in os.environ if k.startswith(("TELEGRAM_", "IBKR_"))]
    assert os.environ["SR_SCHEDULER"] == "0"


@pytest.mark.parametrize(
    "command",
    [
        ["launchctl", "kickstart", "gui/501/x"],
        ["hermes", "gateway", "stop"],
        [sys.executable, "sync_scheduler.py"],
    ],
)
def test_production_service_commands_are_refused(command):
    with pytest.raises(TestModeViolation):
        subprocess.run(command)


def test_commands_inside_the_production_checkout_are_refused(fake_production):
    root, _ = fake_production
    with pytest.raises(TestModeViolation, match="in production"):
        subprocess.run([sys.executable, str(root / "scripts/sync_all.py")])
    with pytest.raises(TestModeViolation, match="production checkout"):
        subprocess.run([sys.executable, "-c", "pass"], cwd=root)


def test_interpreter_replacement_is_refused():
    with pytest.raises(TestModeViolation, match="replace the test interpreter"):
        os.execv(sys.executable, [sys.executable, "-c", "pass"])


def test_child_processes_get_the_whole_guard():
    code = 'import os\ntry:\n    os.execv("/bin/echo", ["echo"])\nexcept Exception as e:\n    print(type(e).__name__)\n'
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert out.stdout.strip() == "TestModeViolation", out.stderr[-1000:]


def test_live_mode_allows_network_and_reads_but_never_writes(
    fake_production, monkeypatch
):
    root, _ = fake_production
    monkeypatch.setenv(testguard.LIVE_ENV, "1")
    testguard._check_host("api.eia.gov")
    assert (root / ".env").read_text().startswith("TELEGRAM")
    with pytest.raises(TestModeViolation):
        open(root / "state" / "x", "w")


def test_shared_boundary_fixtures(
    memory_duckdb, fake_credentials, notifications, no_sleep
):
    import time
    from backend.markets.options import sync_notifications

    assert memory_duckdb.execute("select 42").fetchone() == (42,)
    assert os.environ["TELEGRAM_BOT_TOKEN"] == fake_credentials["TELEGRAM_BOT_TOKEN"]
    sync_notifications.notify_failure(
        "/nonexistent", "gateway down", trigger="scheduled"
    )
    assert notifications == [("gateway down", {"trigger": "scheduled"})]
    time.sleep(30)
    assert no_sleep == [30]


def test_worker_count_follows_override_and_available_memory():
    import conftest

    assert (
        conftest.recommended_workers({"SR_TEST_WORKERS": "2"}, memory_gb=50.0)[0] == 2
    )
    assert (
        conftest.recommended_workers({}, memory_gb=50.0)[0] == conftest.DEFAULT_WORKERS
    )
    with pytest.warns(UserWarning, match="not an integer"):
        assert (
            conftest.recommended_workers({"SR_TEST_WORKERS": "abc"}, memory_gb=50.0)[0]
            == conftest.DEFAULT_WORKERS
        )
    assert (
        conftest.recommended_workers({}, memory_gb=4.5)[0] == 2
    )  # 2 GB kept for production, 1 GB per worker
    assert conftest.recommended_workers({}, memory_gb=1.0)[0] == 1
    measured = conftest.available_memory_gb()
    assert measured is None or measured > 0


def test_only_literal_loopback_addresses_count_as_loopback():
    for host in (
        "127.0.0.1",
        "127.1.2.3",
        "::1",
        "0:0:0:0:0:0:0:1",
        "::ffff:127.0.0.1",
        "localhost",
        "app.localhost",
    ):
        assert testguard.is_loopback(host), host
    for host in (
        "127.0.0.1.example.com",
        "localhost.example.com",
        "10.0.0.1",
        "api.eia.gov",
        "::ffff:10.0.0.1",
    ):
        assert not testguard.is_loopback(host), host
    assert not testguard._allowed(("127.0.0.1.example.com", 443))
    with pytest.raises(TestModeViolation):
        testguard._check_host("127.0.0.1.example.com")

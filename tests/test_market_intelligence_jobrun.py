import fcntl
import sys

from backend.analytics.market_intelligence import jobrun


def test_runs_command_and_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(jobrun, "ROOT", tmp_path)
    monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
    assert jobrun.main(["t1", "30", "--", sys.executable, "-c", 'print("hello")']) == 0
    log = (tmp_path / "logs/market_intelligence/t1.log").read_text()
    assert "hello" in log and "finish: ok" in log


def test_held_lock_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(jobrun, "ROOT", tmp_path)
    monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
    lock_path = tmp_path / "data/market_intelligence/run/t2.lock"
    lock_path.parent.mkdir(parents=True)
    with open(lock_path, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert (
            jobrun.main(["t2", "30", "--", sys.executable, "-c", 'print("ran")']) == 75
        )
    log = (tmp_path / "logs/market_intelligence/t2.log").read_text()
    assert "skipped" in log and "ran" not in log


def test_timeout_kills_command(tmp_path, monkeypatch):
    monkeypatch.setattr(jobrun, "ROOT", tmp_path)
    monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
    assert (
        jobrun.main(
            ["t3", "1", "--", sys.executable, "-c", "import time; time.sleep(30)"]
        )
        == 124
    )
    assert "timed out" in (tmp_path / "logs/market_intelligence/t3.log").read_text()


def test_failure_exit_code_passes_through(tmp_path, monkeypatch):
    monkeypatch.setattr(jobrun, "ROOT", tmp_path)
    monkeypatch.delenv("MARKET_INTELLIGENCE_DB", raising=False)
    assert (
        jobrun.main(["t4", "30", "--", sys.executable, "-c", "raise SystemExit(3)"])
        == 3
    )
    assert (
        "failed (exit 3)" in (tmp_path / "logs/market_intelligence/t4.log").read_text()
    )

"""A waiting publication gets the slot although the assessment is inside a long read."""

import subprocess
import sys
import threading
import time

import pytest

from backend.analytics.assessment.handover import FREE_TURNS, PROGRESS_FILES, Handover
from backend.common.heavy_slot import TURN_ENV, YIELDED
from backend.common.paths import ROOT


@pytest.fixture(autouse=True)
def late_turn(monkeypatch):
    monkeypatch.setenv(TURN_ENV, str(FREE_TURNS + 1))


def watched(root, waiting=lambda: True, **options):
    left = threading.Event()
    options = {"grace": 0.05, "after": 0, **options}
    return Handover(root, poll=0.01, leave=left.set, waiting=waiting, **options), left


def save(root, name=PROGRESS_FILES[1]):
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"saved")


def test_a_busy_run_leaves_once_it_has_saved_results(tmp_path):
    point, left = watched(tmp_path)
    assert not left.wait(0.2)  # nothing new to continue from: it keeps the slot
    save(tmp_path)
    assert left.wait(5)
    point.finish()


def test_the_first_turns_also_leave_without_new_results(tmp_path, monkeypatch):
    monkeypatch.setenv(TURN_ENV, str(FREE_TURNS))
    point, left = watched(tmp_path)
    assert left.wait(5)
    point.finish()


def test_results_of_an_earlier_run_are_not_progress(tmp_path):
    save(tmp_path)
    point, left = watched(tmp_path)
    assert not left.wait(0.2)
    point.finish()


def test_it_stays_when_nobody_waits_or_it_is_new_or_finishing(tmp_path):
    points = [
        watched(tmp_path, waiting=lambda: False),
        watched(tmp_path, after=60),
        watched(tmp_path, grace=60),
    ]
    finishing = watched(tmp_path)
    finishing[0].finish()
    save(tmp_path)
    time.sleep(0.2)
    assert not any(left.is_set() for _, left in [*points, finishing])
    for point, _ in points:
        point.finish()


def test_the_process_ends_as_yielded_inside_a_blocking_call(tmp_path):
    code = f"""
import sys, time
from pathlib import Path
from backend.analytics.assessment.handover import Handover
Handover({str(tmp_path)!r}, grace=0.05, poll=0.01, after=0, waiting=lambda: True)
file = Path({str(tmp_path)!r}) / {PROGRESS_FILES[2]!r}
file.parent.mkdir(parents=True)
file.write_bytes(b"saved")
time.sleep(60)
"""
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == YIELDED, done.stderr
    assert "yielded" in done.stdout


def test_a_published_run_is_reported_and_ends_at_once():
    program = """
import atexit
from backend.analytics.assessment.prepare import report

class Slow:
    def __del__(self):
        print("memory was freed")

kept = Slow()
atexit.register(print, "exit handler ran")
report(dict(assessment_id="a1", as_of="2026-12-24", overall={}, dimensions={}))
"""
    done = subprocess.run(
        [sys.executable, "-c", program], cwd=ROOT, capture_output=True, text=True
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert '"assessment_id": "a1"' in done.stdout
    assert done.stdout.endswith("exit handler ran\n")

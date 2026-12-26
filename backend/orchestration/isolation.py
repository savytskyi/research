"""Fail-closed test isolation for the synchronization entry points.

A test once ran ``sync_all.py`` through ``runpy.run_path(..., run_name='__main__')``. runpy sets ``sys.argv[0]`` to
the script, so the launcher took it for a direct command-line run; from a separate development virtualenv it replaced
pytest with the repository's Python (``os.execv``), the test's mocks vanished and a real synchronization ran.

Under a test these checks refuse, before any interpreter replacement, lock, status write or job start:

- replacing the interpreter at all (``refuse_interpreter_replacement``);
- a run whose job launcher (``step_execution.run_job_process`` / ``runner.execute``) is the real one: collectors would run and contact
  their publishers;
- a run whose options phase would reach IBKR (``runner.ibkr_reachable``) or, after a skipped snapshot, write the
  checkout's options history and send an alert (``runner.record_snapshot_skip``);
- a run whose status/locks, databases or structured logs are not in a temporary directory outside the checkout;
- a run that would write the checkout's provider health (``write_health_report``, ``report_noncollection``) while
  ``runner.ROOT`` is the checkout.

Outside tests every check returns immediately. This module imports only the standard library at import time: the
launcher calls it from whatever interpreter started ``sync_all.py``, before switching to the repository's.
"""

import os
import tempfile
import types
from pathlib import Path
from backend.common.paths import CHECKOUT
from backend.common.testguard import ENV, under_test

TEST_ENV = ENV


class TestIsolationError(RuntimeError):
    """A test reached a synchronization entry point without the isolation it requires."""

    __test__ = False  # not a pytest test class


def refuse_interpreter_replacement(script, target):
    """Called immediately before the launcher's os.execv."""
    if under_test():
        raise TestIsolationError(
            f"{script}: refusing to replace the test interpreter with {target}. A test must call main(argv) "
            "with mocked dependencies; running the script as __main__ would start a real synchronization."
        )


def _is_function_from(value, module):
    """True for the genuine function; a Mock, a patched-in callable or a wrapper defined elsewhere is not."""
    return (
        isinstance(value, types.FunctionType)
        and getattr(value, "__module__", None) == module
    )


def _resolved(path):
    return Path(path).expanduser().resolve()


def _inside(path, parent):
    try:
        _resolved(path).relative_to(_resolved(parent))
        return True
    except ValueError:
        return False


def _temporary_path_problem(label, value, root):
    if not value:
        return f"{label} is not set (it would default into the checkout)"
    temp = tempfile.gettempdir()
    # A runner.ROOT that a test pointed at a temporary directory is not protected; the real checkout always is.
    protected = {CHECKOUT} | ({_resolved(root)} if not _inside(root, temp) else set())
    for checkout in protected:
        if _inside(value, checkout):
            return f"{label}={value} is inside the checkout {checkout}"
    if not _inside(value, temp):
        return f"{label}={value} is not in the temporary directory {temp}"
    return None


def ensure_run_isolated(
    tier,
    *,
    root,
    execute,
    run_job_process,
    subprocess_run_mocked,
    ibkr_reachable,
    record_snapshot_skip,
    skip_options=False,
    browser=False,
):
    """Called by the runner before a tier takes its locks or starts a job, and by its command line before Chrome."""
    if not under_test():
        return
    problems = []
    if (
        _is_function_from(execute, "backend.orchestration.step_execution")
        and _is_function_from(run_job_process, "backend.common.process_group")
        and not subprocess_run_mocked
    ):
        problems.append(
            "the job launcher is real (mock backend.orchestration.step_execution.run_job_process or runner.execute): "
            "collectors would run and contact their publishers"
        )
    if tier.options and not skip_options:
        if _is_function_from(ibkr_reachable, "backend.orchestration.ibkr_preflight"):
            problems.append(
                "backend.orchestration.runner.ibkr_reachable is real: the options phase would connect to IBKR"
            )
        if _is_function_from(
            record_snapshot_skip, "backend.orchestration.ibkr_preflight"
        ):
            problems.append(
                "backend.orchestration.runner.record_snapshot_skip is real: a skipped options snapshot would "
                "write the checkout's options history and send a Telegram alert"
            )
    root = Path(root)
    for label in ("SR_SYNC_STATUS_PATH", "SR_STORAGE_DIR", "SR_LOG_DIR"):
        problem = _temporary_path_problem(label, os.environ.get(label), root)
        if problem:
            problems.append(problem)
    if _inside(root, CHECKOUT) or not _inside(root, tempfile.gettempdir()):
        from backend.markets.energy import health_report
        from backend.collectors.monitoring import registry

        if _is_function_from(
            health_report.write_health_report, "backend.markets.energy.health_report"
        ):
            problems.append(
                f"energy.health_report.write_health_report is real and runner.ROOT is {root}: "
                "it would overwrite the checkout's provider health"
            )
        if _is_function_from(
            registry.report_noncollection,
            "backend.collectors.monitoring.provider_state",
        ):
            problems.append(
                f"fast.registry.report_noncollection is real and runner.ROOT is {root}: "
                "it would write the checkout's provider states"
            )
    if browser:
        problems.append(
            "the run would open Chrome for Mysteel/OPEC verification (pass --no-browser)"
        )
    if problems:
        raise TestIsolationError(
            f"Refusing to run sync tier {tier.name} under a test:\n- "
            + "\n- ".join(problems)
        )

"""Run sync_all's command line in-process, under the calling test's mocks.

Never run sync_all.py with runpy as __main__: runpy sets argv[0] to the script, and from another virtualenv its
launcher replaced pytest with the repository's Python, dropping every mock (orchestration/isolation.py refuses that).
"""

import types
from contextlib import ExitStack
from unittest.mock import patch


def run_sync_all(argv=()):
    """sync_all.main(argv) with the IBKR preflight and snapshot-skip record mocked unless the test mocked them;
    a nonzero code raises SystemExit, as the script does."""
    import scripts.sync_all as sync_all
    from backend.orchestration import runner

    with ExitStack() as stack:
        if isinstance(runner.ibkr_reachable, types.FunctionType):
            stack.enter_context(
                patch.object(
                    runner, "ibkr_reachable", return_value=(False, "IBKR closed (test)")
                )
            )
        if isinstance(runner.record_snapshot_skip, types.FunctionType):
            stack.enter_context(patch.object(runner, "record_snapshot_skip"))
        code = sync_all.main(list(argv))
    if code:
        raise SystemExit(code)

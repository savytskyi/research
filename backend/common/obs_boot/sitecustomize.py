"""Loaded automatically by Python in every sync step process (the runner puts this directory on PYTHONPATH).

Installs the HTTP instrumentation of lib/obs_http.py. It must never break a collector: any failure is ignored. A
sitecustomize that already exists elsewhere on the path (e.g. in the virtualenv) is chained, not replaced."""

import os
import sys


def bootstrap():
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        from backend.common import obs_http

        obs_http.install()
    except Exception:
        pass
    # Test mode (SR_TEST_MODE=1, inherited from the test session): this process gets the network guard too. Unlike the
    # instrumentation above, a failure here must not be ignored.
    if os.environ.get("SR_TEST_MODE") == "1":
        from backend.common import testguard

        testguard.install()

    # chain to another sitecustomize further down the path, if any
    try:
        import importlib.util

        _rest = [p for p in sys.path if os.path.abspath(p or ".") != here]
        _spec = importlib.machinery.PathFinder.find_spec("sitecustomize", _rest)
        if (
            _spec is not None
            and _spec.origin
            and os.path.dirname(os.path.abspath(_spec.origin)) != here
        ):
            _mod = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
    except Exception:
        pass


if __name__ == "sitecustomize":
    bootstrap()

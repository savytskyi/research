"""Synthetic options history for the options API tests (tests/test_options_api.py and
frontend/tests/optionsAnalytics.test.ts). Import with the tests directory on sys.path."""

import json

from test_options_analytics import FUT, Fixture, obs

STRIKES = (90.0, 95.0, 100.0)


def chain(oi, volume, iv, gamma):
    return {(k, r): obs(oi, volume, iv, gamma) for k in STRIKES for r in "CP"}


# Current snapshot (2026-10-12). 100P has no OI and no gamma: combined values there are NULL.
CURRENT = {
    (90.0, "C"): obs(10.0, 1.0, 0.50, 0.01),
    (90.0, "P"): obs(300.0, 50.0, 0.52, 0.02),
    (95.0, "C"): obs(200.0, 20.0, 0.45, 0.06),
    (95.0, "P"): obs(100.0, 30.0, 0.46, 0.06),
    (100.0, "C"): obs(400.0, 80.0, 0.48, 0.03),
    (100.0, "P"): obs(None, 5.0, 0.49, None),
}


def build(path=":memory:"):
    """Runs: 1M base (09-10), 1W base (10-05), previous (10-09), current (10-12), then a failed run."""
    fx = Fixture(path)
    fx.runs = dict(
        month=fx.run("2026-09-10", rows=chain(50.0, 5.0, 0.35, 0.04)),
        week=fx.run("2026-10-05", rows=chain(80.0, 8.0, 0.38, 0.045)),
        previous=fx.run("2026-10-09", rows=chain(90.0, 9.0, 0.39, 0.05)),
        current=fx.run("2026-10-12", rows=CURRENT, price=95.0),
        failed=fx.run(
            "2026-10-12", "21:00:00", status="failed", rows=chain(999.0, 9.0, 0.9, 0.1)
        ),
    )
    with fx.db:
        fx.db.execute(
            "UPDATE option_snapshot_runs SET selected_futures = ?",
            (json.dumps([{"con_id": FUT}]),),
        )
    return fx


if __name__ == "__main__":
    import sys

    build(sys.argv[1]).db.close()

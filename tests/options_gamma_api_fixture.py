"""Synthetic multi-future gamma history for the gamma API tests (tests/test_options_gamma_api.py and
frontend/tests/optionsAnalytics.test.ts). Import with the tests directory on sys.path.

Futures (test_options_gamma): CLX6 (last trade 2026-10-20), CLZ6, CLF7. mult 1000, move 1 %, so at
F = 100 a row's gross exposure is |Γ|·OI·100,000 USD. Runs:

  10-12  chain + CLX6 95 C/P   CLX6 front, CLZ6 2nd, CLF7 3rd
  10-19  same, CLZ6 90P OI 300 -> 1700 (put wall 100 -> 90)
  10-21  chain                  CLX6 expired: CLZ6 front, CLF7 2nd (the roll)

chain(): CLZ6 LO 20261117 at 90/100/110 (110P has no gamma), CLZ6 LO1 20261106 at 100 (100P OI 0),
CLF7 LO 20261216 at 80 (80P has no OI). Every run tracks all three futures.
"""

import json

from test_options_gamma import F7, X6, Z6, chain
from test_options_gamma_history import IVFixture, bump


def build(path=":memory:"):
    fx = IVFixture(path)
    x = fx.x_lo
    day1 = dict(chain(fx))
    day1[(x, 95.0, "C")] = (0.02, 100.0, 0.5, 95.0)
    day1[(x, 95.0, "P")] = (0.02, 300.0, -0.5, 95.0)
    day2 = bump(day1, (fx.z_lo, 90.0, "P"), oi=1700.0)
    fx.runs = dict(
        first=fx.run("2026-10-12", day1, futures_oi={Z6: 200_000.0}),
        second=fx.run("2026-10-19", day2),
        current=fx.run("2026-10-21", chain(fx)),
    )
    track(fx, (X6, Z6, F7))
    return fx


def track(fx, con_ids):
    with fx.db:
        fx.db.execute(
            "UPDATE option_snapshot_runs SET selected_futures = ?",
            (json.dumps([{"con_id": c} for c in con_ids]),),
        )


if __name__ == "__main__":
    import sys

    build(sys.argv[1]).db.close()

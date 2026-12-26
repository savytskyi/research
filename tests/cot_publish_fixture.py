"""Collect and publish synthetic CFTC archives for the combined COT API regression."""

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.collectors.cftc import _sync as cot_sync
from test_cot_combined import cot_row, zipped


def publish(root, attempt):
    oi, managed_long = {
        "initial": (1400, 300),
        "invalid": (900, 400),
        "retry": (1500, 350),
        "transition": (1500, 350),
    }[attempt]
    archives = {
        cot_sync.CFTC_BASELINE_URL: zipped([cot_row("2016-12-27", flag="FutOnly")]),
        cot_sync.CFTC_URL.format(year=2026): zipped(
            [cot_row("2026-11-03", flag="FutOnly")]
        ),
        cot_sync.CFTC_COMBINED_BASELINE_URL: zipped([cot_row("2016-12-27", oi=1300)]),
        cot_sync.CFTC_COMBINED_URL.format(year=2026): zipped(
            [cot_row("2026-11-03", oi=oi, mm_long=managed_long)]
            + (
                [
                    cot_row(d, oi=oi, mm_long=v)
                    for d, v in [
                        ("2026-12-08", 300),
                        ("2026-12-14", 311),
                        ("2026-12-16", 315),
                    ]
                ]
                if attempt == "transition"
                else []
            )
        ),
    }

    def get(url, *, timeout):
        return SimpleNamespace(content=archives[url])

    with (
        patch.object(cot_sync, "DATA", root / "data"),
        patch.object(cot_sync, "STATE", root / "state"),
        patch.object(
            cot_sync, "CONFIG", Path(__file__).resolve().parents[1] / "config"
        ),
        patch.object(cot_sync, "CFTC_START_YEAR", 2026),
        patch.object(
            cot_sync, "datetime", SimpleNamespace(now=lambda: datetime(2026, 11, 6))
        ),
        patch.object(
            cot_sync,
            "utc_now",
            return_value={
                "initial": "2026-11-06T21:00:00Z",
                "invalid": "2026-11-09T21:00:00Z",
                "retry": "2026-11-10T21:00:00Z",
                "transition": "2026-12-19T22:00:00Z",
            }[attempt],
        ),
        patch.object(cot_sync, "get", side_effect=get),
        patch.object(cot_sync, "settings", return_value={"request_timeout_seconds": 5}),
        patch.object(cot_sync, "append_run_log"),
    ):
        if attempt == "initial":
            cot_sync.sync_cftc()
            cot_sync.extract_market("cl_nymex")
        cot_sync.sync_cftc_combined()
        cot_sync.extract_combined_market("cl_nymex_fo")


if __name__ == "__main__":
    publish(Path(sys.argv[1]), sys.argv[2])

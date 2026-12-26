"""Pure options calculations can run without the storage stack."""

import subprocess
import sys

import pytest


@pytest.mark.integration
def test_black76_import_without_storage():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
sys.modules["duckdb"] = None
sys.modules["pyarrow"] = None
from backend.markets.options.analytics.black76 import delta, gamma
assert 0 < delta(70, 70, 0.5, 0.3, "C") < 1
assert gamma(70, 70, 0.5, 0.3) > 0
assert "backend.markets.options.analytics.service" not in sys.modules
""",
        ],
        check=True,
    )

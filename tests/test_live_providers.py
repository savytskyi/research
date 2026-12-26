"""Opt-in upstream contract checks. Offline tests mock these boundaries."""

import pytest
import requests

from backend.collectors.steo.collector import ARCHIVE, discover


@pytest.mark.live
def test_eia_steo_archive_exposes_dated_workbooks():
    response = requests.get(ARCHIVE, timeout=(5, 15))
    response.raise_for_status()
    releases = discover(response.text)
    assert releases
    assert releases[-1]["url"].lower().endswith(("_base.xls", "_base.xlsx"))

"""JODI annual files are replaced only by complete ones."""

import pytest

from backend.collectors.jodi import _sync

HEADER = "REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE\n"


def annual(year, countries):
    rows = [f"{c},{year}-01,CRUDEOIL,INDPROD,KBD,1\n" for c in countries]
    return (HEADER + "".join(rows)).encode()


class Response:
    headers = {}

    def __init__(self, content):
        self.content = content


@pytest.fixture
def publisher(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    files = {
        year: annual(year, ["US", "SA", "DE", "JP"])
        for year in (_sync.datetime.now().year - 1, _sync.datetime.now().year)
    }
    monkeypatch.setattr(_sync, "DATA", tmp_path / "data")
    monkeypatch.setattr(_sync, "STATE", tmp_path / "state")
    monkeypatch.setattr(
        _sync,
        "get",
        lambda url, **_: Response(next(v for y, v in files.items() if str(y) in url)),
    )
    monkeypatch.setattr(
        _sync,
        "settings",
        lambda: dict(
            jodi_start_year=min(files), jodi_revision_years=2, request_timeout_seconds=5
        ),
    )
    monkeypatch.setattr(_sync, "append_run_log", lambda *_: None)
    monkeypatch.setattr(_sync, "print_summary", lambda *_: None)
    return files


@pytest.mark.integration
@pytest.mark.parametrize("countries", [[], ["US"]])
def test_a_truncated_file_keeps_the_stored_year(publisher, tmp_path, countries):
    _sync.sync_jodi("primary")
    year = min(publisher)
    stored = tmp_path / f"data/raw/jodi/primary/primary_{year}.csv"
    before = stored.read_bytes()
    publisher[year] = annual(year, countries)
    with pytest.raises(RuntimeError, match="replacement refused"):
        _sync.sync_jodi("primary")
    assert stored.read_bytes() == before


@pytest.mark.integration
def test_a_revision_replaces_the_stored_year(publisher, tmp_path):
    _sync.sync_jodi("primary")
    year = min(publisher)
    publisher[year] = annual(year, ["US", "SA", "DE"])
    _sync.sync_jodi("primary")
    stored = tmp_path / f"data/raw/jodi/primary/primary_{year}.csv"
    assert stored.read_bytes() == publisher[year]

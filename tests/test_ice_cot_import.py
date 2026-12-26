"""Import of ICE yearly files that the operator downloaded."""

import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from backend.collectors.cftc import _sync as cot_sync
from backend.collectors.cftc.recovery import read_year
from backend.common import data_providers
from backend.recovery import api
from backend.recovery.process import run
from backend.recovery.store import Store
from backend.storage.path_io import read_dataset_csv
from test_ice_cot_source import WEEKS, ice_csv as csv_for

REPO = Path(__file__).resolve().parents[1]
OFFICIAL = "https://www.ice.com/report/122"


def ice_csv(days):
    """Fixture rows of the known weeks under any report date."""
    known = sorted(WEEKS)[: len(days)]
    content = csv_for(known)
    for old, new in reversed(list(zip(known, days))):
        year, month, day = old.split("-")
        y, m, d = new.split("-")
        content = content.replace(
            f"{month}/{day}/{year}".encode(), f"{m}/{d}/{y}".encode()
        ).replace(f"{year[2:]}{month}{day}".encode(), f"{y[2:]}{m}{d}".encode())
    return content


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (ice_csv(["2025-12-30", "2026-01-06"]), "exactly one report year"),
        (ice_csv(["2026-11-10"]), "outside the supported range"),
        (ice_csv(["2026-11-03"]).replace(b"ICE Brent", b"ICE Dubai"), "no ICE Brent"),
    ],
)
def test_unsuitable_files_are_rejected(content, message):
    with pytest.raises(ValueError, match=message):
        read_year(content, "2026-11-05")


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    for name in ("recovery.json", "data_sources.json"):
        shutil.copyfile(REPO / "config" / name, tmp_path / "config" / name)
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(api, "spawn_processor", lambda *_: None)
    monkeypatch.setattr(cot_sync, "DATA", tmp_path / "data")
    monkeypatch.setattr(cot_sync, "STATE", tmp_path / "state")
    monkeypatch.setattr(cot_sync, "append_run_log", lambda *_, **__: None)
    monkeypatch.setattr(cot_sync, "get", lambda *_, **__: pytest.fail("no request"))
    return tmp_path


def upload(root, content):
    staged = root / "data/recovery/incoming/ice-file.part"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(content)
    registered = api.handle(
        root,
        "register-upload",
        {
            "direct": True,
            "source": "ice_cot",
            "report": "yearly",
            "incoming": staged.name,
            "filename": "COTHist.csv",
        },
    )
    assert registered["ok"], registered
    upload_id = registered["data"]["upload"]["id"]
    code = run(root, upload_id)
    with Store(root) as store:
        return code, store.upload(upload_id)


def dates(root, name):
    frame = read_dataset_csv(root / "data/clean/cftc" / f"{name}.csv")
    return list(frame.observation_date)


@pytest.mark.integration
def test_import_works_with_collection_off_and_never_drops_history(root):
    assert "ice_cot" in data_providers.disabled_sources(root)
    code, first = upload(root, ice_csv(["2025-12-23", "2025-12-30"]))
    assert code == 0, first
    code, second = upload(root, ice_csv(["2026-11-03", "2026-11-10"]))
    assert code == 0, second
    history = ["2025-12-23", "2025-12-30", "2026-11-03", "2026-11-10"]
    assert dates(root, "brent_ice") == history
    assert dates(root, "brent_ice_fo") == history
    files = json.loads((root / "state/ice_cot_manifest.json").read_text())["files"]
    assert files["2026"]["url"] == OFFICIAL

    # An older file for the same year leaves the stored copy in place.
    code, older = upload(root, ice_csv(["2026-11-03"]))
    assert code == 0, older
    assert "stored copy kept" in older["result"]["message"]
    # A file that lost a stored week is refused.
    code, _ = upload(root, ice_csv(["2026-11-10"]))
    assert code != 0
    assert dates(root, "brent_ice") == history

    manual = api.handle(root, "manual", {})["data"]["sources"]
    row = next(item for item in manual if item["source"] == "ice_cot")
    assert (row["latest"], row["status"]) == ("2026-11-10", "up_to_date")


@pytest.mark.integration
def test_collection_replaces_an_imported_copy_of_the_same_week(root, monkeypatch):
    monkeypatch.setattr(cot_sync, "ICE_START_YEAR", cot_sync.datetime.now().year)
    year = cot_sync.ICE_START_YEAR
    code, _ = upload(root, ice_csv(["2026-11-03"]))
    assert code == 0
    fetched = ice_csv(["2026-11-03"]) + b"\n"
    monkeypatch.setattr(
        cot_sync, "get", lambda url, **_: SimpleNamespace(content=fetched)
    )
    cot_sync.sync_ice_cot()
    files = json.loads((root / "state/ice_cot_manifest.json").read_text())["files"]
    assert files[str(year)]["url"] == cot_sync.ICE_URLS[0].format(year=year)

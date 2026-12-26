import json
from datetime import date, datetime
from pathlib import Path

import pytest

from backend.analytics.events.catalysts import schedule
from backend.collectors.opec.recovery import MomrAdapter
from backend.common.release_schedule import release_status
from backend.recovery import manual
from backend.recovery.registry import RecoveryError
from backend.orchestration.source_status import load_sources


ROOT = Path(__file__).resolve().parents[1]


def at(value):
    return datetime.fromisoformat(value + "+00:00")


def test_rigs_use_publisher_holiday_override(monkeypatch, tmp_path):
    source = next(row for row in load_sources(ROOT) if row["id"] == "baker_hughes")
    last = date(2026, 12, 18)
    monkeypatch.setattr(schedule, "latest_observation", lambda *_: (last, {last: {}}))
    before = manual.rigs(tmp_path, source, at("2026-12-23T17:59"))
    after = manual.rigs(tmp_path, source, at("2026-12-23T18:01"))
    assert before["next_publication"] == {"at": "2026-12-23T18:00:00Z"}
    assert before["status"] == "up_to_date"
    assert not before["attention"]
    assert after["status"] == "update_due"
    assert after["missing"] == ["2026-12-23"]

    holiday_week = date(2026, 12, 23)
    monkeypatch.setattr(
        schedule, "latest_observation", lambda *_: (holiday_week, {holiday_week: {}})
    )
    later = manual.rigs(tmp_path, source, at("2026-12-28T15:00"))
    assert not later["attention"]
    assert later["next_publication"] == {"at": "2026-12-30T18:00:00Z"}


def test_chart_freshness_uses_the_same_early_rig_release():
    release = release_status(
        "baker_hughes",
        "2026-12-23",
        at("2026-12-29T12:00"),
        ROOT / "config/data_sources.json",
    )
    assert release["next_observation"] == "2026-12-30"
    assert release["expected_at"] == "2026-12-30T18:00:00+00:00"


def test_momr_reminders_use_confirmed_calendar_and_grace(monkeypatch, tmp_path):
    config = json.loads((ROOT / "config/catalysts.json").read_text())
    index = {
        "latest": "2026-11",
        "vintages": [{"vintage": "2026-11", "released": "2026-11-11"}],
    }
    monkeypatch.setattr(schedule, "load_index", lambda *_: index)
    before = manual.momr(tmp_path, at("2026-12-14T12:00"), config)
    due = manual.momr(tmp_path, at("2026-12-15T12:00"), config)
    overdue = manual.momr(tmp_path, at("2026-12-18T12:00"), config)
    assert before["status"] == "up_to_date"
    assert before["next_publication"] == {"date": "2026-12-14"}
    assert not before["attention"]
    assert due["status"] == "update_due"
    assert overdue["status"] == "overdue"
    assert overdue["missing"] == ["2026-12"]


def test_momr_only_prompts_for_ambiguous_cover_months(monkeypatch):
    class Page(dict):
        def extract_text(self, **_):
            return "OPEC Monthly Oil Market Report\n14 December 2026\n11 November 2026"

    monkeypatch.setattr(
        "pypdf.PdfReader",
        lambda *_: type("PDF", (), {"pages": [Page({"/Contents": True})]})(),
    )
    with pytest.raises(RecoveryError, match="possible publication months") as error:
        MomrAdapter.identity(b"fixture")
    assert error.value.reason == "ambiguous_period"
    assert MomrAdapter.identity(b"fixture", "2026-12") == ("2026-12-14", "2026-12")


def test_ism_reminder_uses_maintained_year(tmp_path, synthetic_ism_calendar):
    current = manual.ism(tmp_path, at("2026-12-12T12:00"))
    assert current["maintained_year"] == 2027
    assert current["review_year"] == 2028
    assert not current["attention"]
    assert manual.ism(tmp_path, at("2027-11-01T12:00"))["status"] == "update_due"
    assert manual.ism(tmp_path, at("2028-01-03T12:00"))["status"] == "overdue"

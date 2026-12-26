"""Exercise the scheduler and tier runner with fixture-backed publisher responses."""

from datetime import datetime, timezone
from functools import partial
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.orchestration.run_status import DEFER_HEALTH_ENV
from backend.analytics.quantlab.data import macro_changes
from backend.common.common import ROOT
from backend.markets.energy.catalog import Catalog
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy import sync as energy_sync
from backend.markets.macro_market import sync_publisher_vintages as collector
from backend.markets.macro_market import calendar_sources, vintages
from backend.markets.macro_market.sync_calendar import CALENDAR
from backend.orchestration import runner, tiers
from backend.common.job_module import job_module
from backend.orchestration.scheduler import Scheduler
from tests.test_publisher_vintages import claims_pdf

H15 = collector.BOARD + "h15/"
CLAIMS = collector.DOL + "/ui/data.pdf"
BLS_INDEX = "https://www.bls.gov/bls/news-release/empsit.htm"
BLS_RELEASE = "https://www.bls.gov/news.release/archives/empsit_03132026.htm"
ARCHIVE_JOB = "macro_market/sync_publisher_vintages.py"
CALENDAR_JOB = "macro_market/sync_calendar.py"
BLS = b"""<pre>Transmission of material in this release is embargoed until
8:30 a.m. (ET) Friday, March 13, 2026
THE EMPLOYMENT SITUATION -- JANUARY 2026
Total nonfarm payroll employment declined by 25,000 in January, and the unemployment rate
changed little at 4.1 percent, the U.S. Bureau of Labor Statistics reported today.</pre>"""


def h15(day, first, last, real):
    return f"""<p>Release Date: January {day}, 2026</p>
    <table><thead><tr><th>Instrument</th><th>2026 Jan {first}</th>
      <th>2026 Jan {last}</th></tr></thead>
    <tbody><tr><th>Nominal</th></tr>
      <tr><th>10-year</th><td>4.0</td><td>4.1</td></tr>
      <tr><th>Inflation indexed</th></tr>
      <tr><th>10-year</th><td>1.8</td><td>{real}</td></tr></tbody></table>""".encode()


@pytest.fixture
def workflow(sync_runtime_root, monkeypatch):
    tmp_path = sync_runtime_root
    (tmp_path / "config").mkdir()
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setenv("SR_SYNC_STATUS_PATH", str(tmp_path / "state/sync_status.json"))
    monkeypatch.setenv("SR_MEMORY_HEAVY_STEPS", "0")
    monkeypatch.setenv(DEFER_HEALTH_ENV, "1")
    feed = {
        H15: h15(9, 7, 8, 1.9),
        CLAIMS: claims_pdf("185,000"),
        BLS_INDEX: f'<a href="{BLS_RELEASE}">Original release</a>'.encode(),
        BLS_RELEASE: BLS,
    }
    requests, commands = [], []

    def request(url, **kwargs):
        requests.append(url)
        if url not in feed:
            raise OSError("Fixture publisher unavailable")
        return SimpleNamespace(url=url, content=feed[url])

    def form_request(method, url, **kwargs):
        return request(url)

    monkeypatch.setattr(
        collector,
        "sync",
        partial(collector.sync, request=request, form_request=form_request),
    )

    def execute(command, timeout, env):
        module, *args = command[2:]
        commands.append((module, args))
        if module == job_module(ARCHIVE_JOB):
            return collector.main(["--root", str(tmp_path), *args]), False, []
        if module == job_module(tiers.ENERGY):
            # Exercise the normal publication from committed fixtures before the slow archive stage.
            energy_sync.rebuild_presentation(tmp_path)
        if module == job_module(CALENDAR_JOB):
            return 1, False, ["Calendar schedule feed unavailable"]
        return 0, False, []

    monkeypatch.setattr(runner, "execute", execute)
    return SimpleNamespace(
        root=tmp_path, feed=feed, requests=requests, commands=commands
    )


def scheduler_for(workflow, *source_ids):
    config = json.loads((ROOT / "config/data_sources.json").read_text())
    config["sources"] = [s for s in config["sources"] if s["id"] in source_ids]
    (workflow.root / "config/data_sources.json").write_text(json.dumps(config))
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def launch(command, _log):
        module = command[2]
        code = 0
        if module.startswith("scripts.sync_"):
            tier = tiers.TIERS[module.removeprefix("scripts.sync_")]
            code = runner.cli(tier, argv=command[3:])
        return SimpleNamespace(pid=800001, poll=lambda: code)

    return Scheduler(
        workflow.root, clock=lambda: now, launcher=launch, maintenance=False
    )


def seed_rate(root):
    series = Series(
        "Federal Reserve Board",
        "DFII10",
        "US",
        "economy",
        "economy",
        "rate",
        "daily",
        "%",
        "Real yield",
    )
    path = root / "yield.csv"
    path.write_text("fixture")
    assert Store(root).ingest(
        series.source,
        "real_yield",
        lambda _: [(series, [Observation("2026-01-08", 2.5, 2.5, "%", {})])],
        path,
    )
    return series.id


@pytest.mark.e2e
def test_scheduled_h15_publishes_and_manual_poll_keeps_unchanged_generation(workflow):
    root = workflow.root
    sid = seed_rate(root)
    scheduler = scheduler_for(workflow, "publisher_rates", "macro_calendar")
    assert [s["id"] for s in scheduler.tick()["daily"]] == [
        "publisher_rates",
        "macro_calendar",
    ]
    scheduler.reap(scheduler.clock())
    assert scheduler.state["sources"]["publisher_rates"]["last_result"] == "ok"
    assert scheduler.state["sources"]["macro_calendar"]["last_result"] == "failed"
    assert workflow.commands == [
        (job_module(ARCHIVE_JOB), ["--recent-only"]),
        (job_module(CALENDAR_JOB), []),
    ]
    assert workflow.requests == [H15, CLAIMS]

    catalog = Catalog(root)
    first = catalog.latest()
    assert first is not None
    with catalog.at(first) as view:
        item = view.item(sid)
        assert item["publisher_vintage_records"] == 2
        history, _ = view.history(sid)
        assert history["points"][-1]["value"] == 2.5
        from backend.orchestration.energy_serve import Worker

        points = Worker(root).op_macro_vintages(
            dict(id=sid, generation=first, mode="asof", day="2026-01-15")
        )["archive"]["points"]
        assert points[-1]["value"] == 1.9
    [(day, change)] = macro_changes(root, "real")
    assert day == points[-1]["available"]
    assert change == pytest.approx(0.1)
    assert (root / CALENDAR / "current.json").is_file()

    scheduler.requests_dir.mkdir(exist_ok=True)
    path = scheduler.requests_dir / "publisher_rates.json"
    path.write_text("{}")
    scheduler.tick()
    scheduler.reap(scheduler.clock())
    assert scheduler.state["runs"][-1]["requested"] == ["publisher_rates"]
    assert catalog.latest() == first

    from backend.markets.macro_market.publisher_vintages import retain
    from backend.markets.macro_market.publisher_editions import board_rates
    from backend.markets.energy.generation import publish

    workflow.feed[H15] = h15(12, 8, 9, 2.0)
    retain(
        root,
        "Board-H15",
        H15,
        workflow.feed[H15],
        [board_rates(workflow.feed[H15], "h15")],
    )
    unrelated = publish(Store(root), sources={"EIA"})["generation"]
    with catalog.at(unrelated) as view:
        assert (
            vintages.read(view, view.item(sid), "asof", "2026-01-15")["points"]
            == points
        )
    assert macro_changes(root, "real") == [(day, change)]

    path.write_text("{}")
    scheduler.tick()
    scheduler.reap(scheduler.clock())
    assert catalog.latest() > unrelated
    with catalog.at(first) as view:
        assert (
            vintages.read(view, view.item(sid), "asof", "2026-01-15")["points"]
            == points
        )
    with catalog.at() as view:
        assert (
            vintages.read(view, view.item(sid), "asof", "2026-01-15")["points"][-1][
                "value"
            ]
            == 2.0
        )


@pytest.mark.parametrize(
    "full_tier",
    [
        pytest.param(False, marks=pytest.mark.integration),
        pytest.param(True, marks=pytest.mark.e2e),
    ],
)
def test_slow_archive_publishes_successes_despite_other_publisher_failures(
    workflow, full_tier
):
    root = workflow.root
    schedule = calendar_sources.row(
        "us-fed",
        "2026-03-18",
        "Federal Reserve Board",
        "https://www.federalreserve.gov/",
    )
    calendar = root / CALENDAR / "current.json"
    calendar.parent.mkdir(parents=True)
    state = calendar.parent / "sources.json"
    feeds = json.dumps({"feeds": {"fed": [schedule]}})
    state.write_text(feeds)
    if full_tier:
        assert runner.cli(tiers.SLOW, argv=[]) == 1
        modules = [module for module, _ in workflow.commands]
        assert modules.index(job_module(tiers.ENERGY)) < modules.index(
            job_module(ARCHIVE_JOB)
        )
    else:
        scheduler = scheduler_for(workflow, "publisher_vintages")
        assert [s["id"] for s in scheduler.tick()["slow"]] == ["publisher_vintages"]
        scheduler.reap(scheduler.clock())
        assert (
            scheduler.state["sources"]["publisher_vintages"]["last_result"] == "failed"
        )

    catalog = Catalog(root)
    assert catalog.latest() == (2 if full_tier else 1)
    with catalog.at() as view:
        assert view.info["vintage_cutoff"] > 0
    report = json.loads((root / "reports/publisher_vintages.json").read_text())
    assert "BLS-empsit" in report["checked"]
    assert "BLS-cpi" in report["errors"]
    releases = json.loads(calendar.read_text())["releases"]
    assert schedule in releases
    assert state.read_text() == feeds
    [unemployment] = [row for row in releases if row["event"] == "us-unemployment"]
    assert unemployment["actual"] == 4.1
    assert unemployment["released_at"] == "2026-03-13T12:30:00+00:00"

    generation, published = catalog.latest(), calendar.read_bytes()
    assert collector.main(["--root", str(root), "--dataset", "BLS-empsit"]) == 0
    assert catalog.latest() == generation
    assert calendar.read_bytes() == published


@pytest.mark.integration
def test_manual_archive_retries_failed_publication_without_new_rows(
    workflow, monkeypatch
):
    root = workflow.root
    args = ["--root", str(root), "--dataset", "BLS-empsit"]
    with monkeypatch.context() as failure:
        failure.setattr(
            energy_sync, "publish", Mock(side_effect=RuntimeError("Publication failed"))
        )
        assert collector.main(args) == 1
    catalog = Catalog(root)
    assert catalog.latest() is None
    calendar = root / CALENDAR / "current.json"
    published = calendar.read_bytes()
    assert collector.main(args) == 0
    assert catalog.latest() is not None
    assert calendar.read_bytes() == published

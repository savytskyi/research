from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from threading import Event

import pytest

from backend.analytics.assessment import dashboard_publish as publish
from backend.analytics.assessment import response_publication as base
from backend.common.file_lock import state_lock
from backend.markets.energy.store import Store
from backend.storage import for_root
from tests.synthetic_documents import steo_publication

I, S, M = publish.DASHBOARDS


@pytest.fixture
def stages(tmp_path, monkeypatch):
    deadline = (datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()
    calls = []
    stamps = dict.fromkeys(publish.DASHBOARDS, 0)
    monkeypatch.setattr(
        publish,
        "scoped_inputs",
        lambda root, name, cfg, files, previous: (
            dict(files=[None, None, []], database=stamps[name]),
            True,
        ),
    )
    for module in (publish.inventory, publish.supply, publish.market):
        monkeypatch.setattr(module, "load_config", lambda *args: {})
        monkeypatch.setattr(module, "project_signals", lambda overview, *args: overview)

    def fake(name):
        def compute(root, cfg, now, views, memo, dependencies):
            calls.append((name, views))
            return (
                {
                    view: dict(stamp=stamps[name], dependencies=dependencies)
                    for view in views
                }
                | dict(deadline=deadline),
                deadline,
            )

        return compute

    monkeypatch.setattr(publish, "_inventory", fake(I))
    monkeypatch.setattr(publish, "_supply", fake(S))
    monkeypatch.setattr(publish, "_market", fake(M))
    monkeypatch.setenv("SR_SYNC_STATUS_PATH", str(tmp_path / "state/status.json"))
    return calls, stamps


def test_fresh_stages_and_changed_dependency(tmp_path, stages):
    calls, stamps = stages

    def refresh():
        for name in (I, S, M):
            publish.refresh_dashboard(tmp_path, name)

    refresh()
    assert calls == [(name, publish.VIEWS) for name in (I, S, M)]
    calls.clear()
    refresh()
    assert not calls
    stamps[S] += 1
    refresh()
    assert calls == [(S, publish.VIEWS), (M, publish.VIEWS)]


def test_supply_stage_revalidates_edition_files_without_an_index_change(
    tmp_path, stages
):
    calls, _ = stages
    index = tmp_path / publish.STEO_INDEX
    index.parent.mkdir(parents=True)
    edition = index.parent / "2025-01.json"
    index.write_text(
        json.dumps(
            dict(
                vintages=[
                    dict(
                        vintage="2025-01",
                        file=edition.name,
                        released="2025-01-08",
                        publication=steo_publication("2025-01-08"),
                    )
                ]
            )
        )
    )
    publish.refresh_dashboard(tmp_path, S)
    edition.write_text("{}")
    publish.refresh_dashboard(tmp_path, S)
    publish.refresh_dashboard(tmp_path, S)
    assert calls == [(S, publish.VIEWS)] * 2


def test_fallback_only_fills_requested_views(tmp_path, stages):
    calls, _ = stages
    bundle, _ = publish.refresh_dashboard(tmp_path, S, "signals")
    assert set(bundle) == {"signals", "deadline"}
    assert calls == [(S, ("signals",))]
    bundle, _ = publish.refresh_dashboard(tmp_path, M, "signals")
    assert set(bundle) == {"signals", "deadline"}
    assert calls[1:] == [(I, ("overview",)), (M, ("signals",))]
    bundle, _ = publish.refresh_dashboard(tmp_path, S, "overview")
    assert set(bundle) == {"overview", "signals", "deadline"}
    assert calls[-1] == (S, ("overview",))
    calls.clear()
    fresh, _ = publish.refresh_dashboard(tmp_path, I, "signals")
    assert set(fresh) == {"overview", "signals", "deadline"}
    assert calls == []


def test_blocked_dependency_does_not_block_independent_stage(tmp_path, stages):
    calls, _ = stages
    lock_name = f"dashboard_publish_{I}"
    with state_lock(lock_name, root=tmp_path) as acquired:
        assert acquired
        assert publish.refresh_dashboard(tmp_path, M) == (None, None)
        result, inode = publish.refresh_dashboard(tmp_path, M, "overview")
    assert inode is None
    assert "busy" in result["overview"]["dependencies"][0][1]
    assert calls == [(S, ("signals",)), (M, ("overview",))]
    assert not base.publication_path(tmp_path, M).exists()
    publish.refresh_dashboard(tmp_path, I)
    publish.refresh_dashboard(tmp_path, S)
    result, inode = publish.refresh_dashboard(tmp_path, M)
    assert inode is not None
    assert all(item[1] is None for item in result["overview"]["dependencies"])


@pytest.mark.integration
def test_same_stage_shares_work_and_other_stage_finishes_first(
    tmp_path, stages, monkeypatch
):
    calls, _ = stages
    started, release = Event(), Event()
    compute = publish._inventory

    def blocked(*args):
        started.set()
        release.wait()
        return compute(*args)

    monkeypatch.setattr(publish, "_inventory", blocked)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(publish.refresh_dashboard, tmp_path, I, "overview")
        try:
            assert started.wait(60)
            identical = pool.submit(publish.refresh_dashboard, tmp_path, I, "overview")
            independent = pool.submit(publish.refresh_dashboard, tmp_path, S, "signals")
            assert independent.result(timeout=60)[0]["signals"]["stamp"] == 0
            assert not identical.done()
        finally:
            release.set()
        assert identical.result() == first.result()
    assert calls == [(S, ("signals",)), (I, ("overview",))]


@pytest.mark.parametrize("interrupt_at", ["manifest", "response"])
def test_interrupted_write_keeps_previous_complete_publication(
    tmp_path, stages, monkeypatch, interrupt_at
):
    calls, stamps = stages
    first, inode = publish.refresh_dashboard(tmp_path, S)
    path = base.publication_path(tmp_path, S)
    manifest = path.with_suffix(".inputs.json")
    original = base.atomic_write_bytes
    stamps[S] += 1

    def interrupted(target, content, *, before_replace=None):
        if target == manifest and interrupt_at == "manifest":
            raise InterruptedError("writer stopped before manifest rename")
        if target == path and interrupt_at == "response":
            before_replace = stop_after(before_replace)
        original(target, content, before_replace=before_replace)

    def stop_after(callback):
        def stop(staged):
            callback(staged)
            raise InterruptedError("writer stopped before response rename")

        return stop

    with monkeypatch.context() as controller:
        controller.setattr(base, "atomic_write_bytes", interrupted)
        with pytest.raises(InterruptedError):
            publish.refresh_dashboard(tmp_path, S)
    assert publish.read_bundle(
        tmp_path, S, publish.VIEWS, datetime.now(timezone.utc)
    ) == (first, inode)
    recovered, new_inode = publish.refresh_dashboard(tmp_path, S)
    assert new_inode != inode
    assert recovered["signals"]["stamp"] == 1
    assert calls == [(S, publish.VIEWS)] * 3


@pytest.mark.integration
def test_scoped_database_probe_ignores_unrelated_writes(tmp_path):
    from backend.analytics.assessment.dashboard_inputs import scoped_inputs

    cfg = dict(
        metrics=[dict(source="EIA", source_series_id="WEEKLY", group="crude")],
        flows=[],
        crude_balance=dict(total_stocks_series_id="TOTAL"),
    )
    Store(tmp_path).close()
    db = for_root(tmp_path).database("fundamentals")
    initial, _ = scoped_inputs(
        tmp_path, I, cfg, (tmp_path / "inventory.json", None), {}
    )
    with db.write() as con:
        con.execute(
            "INSERT INTO sync_runs (source,dataset,started_at,status) VALUES ('Other','demo','today','ok')"
        )
    unrelated, probed = scoped_inputs(
        tmp_path, I, cfg, (tmp_path / "inventory.json", None), {"probe": initial}
    )
    assert probed and initial["database"] == unrelated["database"]
    with db.write() as con:
        con.execute("""INSERT INTO series (id,source,source_series_id,commodity,product,metric,frequency,unit,scope,definition)
                       VALUES ('selected','EIA','WEEKLY','oil','crude','stocks','weekly','bbl','US','{}')""")
        con.execute("INSERT INTO dataset_series VALUES ('EIA','wpsr','selected')")
        con.execute("INSERT INTO observations VALUES ('selected','2026-12-04',1)")
    relevant, probed = scoped_inputs(
        tmp_path, I, cfg, (tmp_path / "inventory.json", None), {"probe": unrelated}
    )
    assert probed and relevant["database"] != unrelated["database"]
    with db.write() as con:
        con.execute("UPDATE observations SET revision_id=2 WHERE series_id='selected'")
    revised, probed = scoped_inputs(
        tmp_path, I, cfg, (tmp_path / "inventory.json", None), {"probe": relevant}
    )
    assert probed and revised["database"] != relevant["database"]


def test_inventory_clock_expires_at_wpsr_transition():
    now = datetime(2026, 12, 16, 15, 29, tzinfo=timezone.utc)
    overview = dict(
        metrics=[
            dict(
                latest=dict(period="2026-12-04"),
                freshness=dict(next_release="2026-12-16T15:30:00Z"),
            )
        ],
        flows=[],
    )
    assert (
        publish._inventory_deadline(overview, now)
        == (now + timedelta(minutes=1)).timestamp()
    )

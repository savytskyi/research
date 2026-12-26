from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.analytics.assessment import (
    fundamentals_publish as publish,
    gas_fundamentals,
)


def test_publication_reuses_unchanged_sections_and_rebuilds_at_the_clock_cutoff(
    monkeypatch, tmp_path
):
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    calls = []
    expensive_calls = []
    stamp = [1]
    monkeypatch.setattr(publish, "_inputs", lambda *args: (stamp.copy(), {}))

    def expensive():
        expensive_calls.append(1)
        return []

    def load(root, now, *, memo, catalog_generation):
        calls.append(now)
        return {"as_of": now.isoformat(), "indicators": memo("history", [1], expensive)}

    monkeypatch.setattr(gas_fundamentals, "load", load)
    path = tmp_path / publish.BASE / f"gas-v{publish.VERSIONS['gas']}.json"
    assert publish.refresh(tmp_path, "gas", now)
    assert not publish.refresh(tmp_path, "gas", now + timedelta(minutes=1))
    stamp[0] += 1
    assert publish.refresh(tmp_path, "gas", now + timedelta(minutes=2))
    assert publish.refresh(tmp_path, "gas", now + timedelta(days=1))
    assert len(calls) == 3
    assert len(expensive_calls) == 1

    def fail(*args, **kwargs):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(gas_fundamentals, "load", fail)
    previous = path.read_bytes()
    stamp[0] += 1
    with pytest.raises(RuntimeError, match="storage unavailable"):
        publish.refresh(tmp_path, "gas", now + timedelta(days=1, minutes=1))
    assert path.read_bytes() == previous
    assert json.loads(previous)["as_of"] == (now + timedelta(days=1)).isoformat()


@pytest.mark.integration
def test_score_fingerprints_follow_consumed_data_across_shared_databases(tmp_path):
    import pandas as pd

    from backend.storage.path_io import atomic_write_csv
    from backend.storage import for_root

    st = for_root(tmp_path)
    fundamentals = st.database("fundamentals")
    with fundamentals.write() as con:
        con.execute("""INSERT INTO energy_publications
            (generation,status,scope,started_at,published_at,revision_cutoff,vintage_cutoff,sync_run_cutoff,ruleset)
            VALUES (1,'published','full','2026-12-01','2026-12-01',0,0,0,'test')""")
        con.execute("""INSERT INTO energy_series_derived
            (series_id,generation,source,source_series_id,frequency,unit,public,has_data,history_sha256)
            VALUES ('oil-id',1,'EIA','WCESTUS1','weekly','kb',true,true,'original'),
                   ('gas-id',1,'EIA','EIA930.US48.NG.H','hourly','MWh',true,true,'original')""")

    def inputs(previous=None):
        return {
            market: publish._inputs(
                tmp_path, st, market, {"probe": previous[market][1]} if previous else {}
            )
            for market in ("oil", "gas")
        }

    try:
        initial = inputs()
        with fundamentals.write() as con:
            con.execute(
                "INSERT INTO sync_runs (source,dataset,started_at,status) VALUES ('Other','demo','today','ok')"
            )
        unrelated = inputs(initial)
        assert [unrelated[m][0] for m in unrelated] == [initial[m][0] for m in initial]
        assert unrelated["oil"][1] != initial["oil"][1]

        with fundamentals.write() as con:
            con.execute(
                "UPDATE energy_series_derived SET history_sha256='revised' WHERE series_id='oil-id'"
            )
        revised = inputs(unrelated)
        assert revised["oil"][0] != unrelated["oil"][0]
        assert revised["gas"][0] == unrelated["gas"][0]

        weekly = tmp_path / "data/clean/eia/us_working_gas_storage_weekly.csv"
        atomic_write_csv(
            pd.DataFrame({"period": ["2026-12-04"], "value": [3000], "units": ["BCF"]}),
            weekly,
        )
        gas_revision = inputs(revised)
        assert gas_revision["gas"][0] == revised["gas"][0]
        assert gas_revision["oil"][0] == revised["oil"][0]
        # The same revision may be read through a write lease or a freshly
        # reopened read-only connection with a different session time zone.
        with fundamentals.write() as con:
            con.execute(
                "INSERT INTO sync_runs (source,dataset,started_at,status) VALUES ('Other','demo','later','ok')"
            )
        st.release()
        reopened = inputs(gas_revision)
        assert reopened["gas"][0] == gas_revision["gas"][0]
    finally:
        st.release()


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_weekly_gas_score_follows_published_history_and_coverage(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from backend.collectors.eia import _sync
    from backend.storage import system
    from backend.markets.energy import gas_storage, sync
    from backend.storage import for_root

    now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    prior, latest = "2026-11-27", "2026-12-04"
    national, east = gas_storage.NATIONAL, "us_working_gas_storage_east_weekly"
    definitions = gas_storage.definitions(tmp_path)
    configured = {name: definitions[name] for name in (national, east)}
    config = tmp_path / "config/eia_series.json"
    config.parent.mkdir()
    config.write_text(json.dumps(configured))
    monkeypatch.setattr(system, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(_sync, "DATA", tmp_path / "data")
    monkeypatch.setenv("EIA_API_KEY", "fixture")
    storage = for_root(tmp_path)
    path = publish.publication_path(tmp_path, "gas")

    def collect(name, values):
        cfg = configured[name]
        rows = [
            {
                "period": day,
                "series": cfg["series_id"],
                "series-description": cfg["description"],
                "units": "BCF",
                "value": value,
            }
            for day, value in values.items()
        ]
        monkeypatch.setattr(
            _sync,
            "_fetch_all_pages",
            lambda url, *_: (SimpleNamespace(url=url), {"response": {"data": rows}}),
        )
        _sync.sync_eia(name, config_path=config)

    def publish_gas(**kwargs):
        return sync.publish_weekly_gas_storage(tmp_path, configured, **kwargs)[
            "generation"
        ]

    def refresh(at=now):
        try:
            return publish.refresh(tmp_path, "gas", at)
        finally:
            storage.release()

    def check(generation, national_day, east_day, incomplete=()):
        score = json.loads(path.read_bytes())
        readings = {
            item["key"]: item["current"]["date"]
            for item in score["indicators"]
            if item["current"]
        }
        assert score["energy_generation"] == generation
        assert readings["storage"] == national_day
        assert readings["east"] == east_day
        assert score["incomplete_storage"] == list(incomplete)

    collect(national, {prior: 3834})
    collect(east, {prior: 915})
    original = publish_gas()
    yesterday = now - timedelta(days=1)
    assert refresh(yesterday)
    check(original, prior, prior)

    collect(national, {latest: 3811})
    collect(east, {latest: 904})
    assert not refresh(yesterday)
    # Force scoring between collection and publication via the clock deadline.
    assert refresh()
    check(original, prior, prior)

    def fail_publication(*args, **kwargs):
        raise RuntimeError("interrupted before Energy publication")

    with monkeypatch.context() as patch:
        patch.setattr(sync, "publish", fail_publication)
        with pytest.raises(RuntimeError, match="interrupted before Energy publication"):
            publish_gas(failed={east: "upstream timeout"})
    assert not refresh()
    check(original, prior, prior)

    partial = publish_gas(failed={east: "upstream timeout"})
    assert refresh()
    check(partial, latest, prior, [configured[east]["description"]])

    recovered = publish_gas()
    assert refresh()
    check(recovered, latest, latest)

    # A later outage and recovery change coverage while histories are retained.
    outage = publish_gas(failed={east: "upstream timeout"})
    assert refresh()
    check(outage, latest, latest, [configured[east]["description"]])
    recovered = publish_gas()
    assert refresh()
    check(recovered, latest, latest)
    old_inode = path.stat().st_ino

    with storage.database("fundamentals").write() as con:
        con.execute(
            "INSERT INTO sync_runs (source,dataset,started_at,status) VALUES ('Other','demo','today','ok')"
        )
    next_generation = publish_gas()
    assert next_generation > recovered
    assert not refresh()
    assert path.stat().st_ino == old_inode
    check(recovered, latest, latest)
    assert (
        publish.read_manifest(path)["probe"]["energy.catalog"]["generation"]
        == next_generation
    )

    # Commit a relevant publication exactly between the score probe and the
    # calculation. An expired deadline forces a build using the probed view.
    original_inputs = publish._inputs

    def advance_after_probe(*args):
        nonlocal advanced
        inputs = original_inputs(*args)
        collect(national, {latest: 3800})
        advanced = publish_gas()
        return inputs

    advanced = None
    tomorrow = now + timedelta(days=1)
    with monkeypatch.context() as patch:
        patch.setattr(publish, "_inputs", advance_after_probe)
        assert refresh(tomorrow)
    check(next_generation, latest, latest)
    assert refresh(tomorrow)
    check(advanced, latest, latest)
    score = json.loads(path.read_bytes())
    assert score["indicators"][0]["current"]["value"] == 3800
    assert not refresh(tomorrow)

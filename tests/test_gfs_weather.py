from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest

from backend.analytics.quantlab import api, weather
from backend.collectors.weather import gfs_features as features
from backend.collectors.weather import gfs_source as source

INIT = datetime(2026, 12, 12, tzinfo=timezone.utc)


def test_select_only_exact_forecast_message():
    inventory = "\n".join(
        [
            "1:0:d=2026121200:TMP:surface:6 hour fcst:",
            "2:50:d=2026121200:TMP:2 m above ground:6 hour fcst:",
            "3:120:d=2026121200:SPFH:2 m above ground:6 hour fcst:",
        ]
    )
    assert source.temperature_range(inventory, INIT, 6, 130) == (50, 119)
    with pytest.raises(ValueError, match="unique"):
        source.temperature_range(inventory, INIT, 12, 130)
    with pytest.raises(ValueError, match="bounds"):
        source.temperature_range(inventory, INIT, 6, 119)


def test_range_response_never_reads_full_grib(monkeypatch):
    key = source.object_prefix(INIT) + "006"
    content = b"1:2:d=2026121200:TMP:2 m above ground:6 hour fcst:\n2:10:next"
    published = "2026-12-12T05:10:00+00:00"

    class Response:
        def __init__(self, matching):
            self.headers = {"ETag": '"idx"' if matching else '"obj"'}
            self.status_code = 200
            self.raw = SimpleNamespace(
                read=lambda n: (
                    content if matching else pytest.fail("Read a full object")
                )
            )

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def raise_for_status(self):
            pass

    def request(url, *, headers, **options):
        assert options["stream"]
        if url.endswith(".idx"):
            assert headers == {"If-Match": '"idx"'}
            return Response(True)
        assert headers == {"If-Match": '"obj"', "Range": "bytes=2-9"}
        return Response(False)

    monkeypatch.setattr(source, "session", lambda: SimpleNamespace(get=request))
    with pytest.raises(ValueError, match="byte range"):
        source.download(
            INIT,
            6,
            {
                key: {"etag": '"obj"', "size": 20, "published_at": published},
                key + ".idx": {
                    "etag": '"idx"',
                    "size": len(content),
                    "published_at": published,
                },
            },
        )


def test_weight_at_site_before_aggregating_and_require_complete_days():
    normals = {
        f"12-{day:02d}": dict(temperature=50, hdd=15, cdd=0) for day in range(1, 32)
    }
    sites = [
        dict(
            state="NY",
            region="northeast",
            timezone="America/New_York",
            hdd_bcf=9,
            cdd_bcf=1,
            normals=normals,
        ),
        dict(
            state="CA",
            region="west",
            timezone="America/Los_Angeles",
            hdd_bcf=1,
            cdd_bcf=9,
            normals=normals,
        ),
    ]
    rows = features.build_daily(INIT, [[40, 80] for _ in source.LEADS], sites)["us"]
    assert rows[0]["date"] == "2026-12-13"
    assert rows[0]["valid_from"] == "2026-12-13T05:00:00+00:00"
    assert rows[0]["valid_through"] == "2026-12-14T08:00:00+00:00"
    assert rows[0]["values"] == dict(temperature=44, hdd=22.5, cdd=13.5)
    first, second = features.horizons(rows, rows[:-2])
    assert first["values"] == dict(temperature=44, hdd=157.5, cdd=94.5)
    assert first["anomaly"] == dict(temperature=-6, hdd=52.5, cdd=94.5)
    assert first["revision"] == dict(temperature=0, hdd=0, cdd=0)
    assert second["revision"] is None
    assert features.horizons(rows, rows[1:])[0]["revision"] is None


@pytest.mark.integration
def test_quantlab_weather_uses_available_date_and_exact_previous_cycle(
    tmp_path, monkeypatch
):
    directory = tmp_path / features.DIRECTORY
    directory.mkdir(parents=True)

    def write(initialized, published, value, quality="nodd_cycle_objects"):
        identifier = features.cycle_id(initialized)
        metrics = dict(temperature=65 - value, hdd=value, cdd=0)
        rows = [
            dict(
                date=(INIT.date() + timedelta(days=day)).isoformat(),
                values=metrics,
                normal=metrics,
            )
            for day in range(1, 15)
        ]
        edition = dict(
            id=identifier,
            initialized_at=initialized.isoformat(),
            available_at=published,
            retrieved_at="2026-12-15T15:00:00+00:00",
            availability_quality=quality,
            weights_known_at="2026-06-27T00:00:00+00:00",
            normal_known_at="2021-06-01T00:00:00+00:00",
            methodology=dict(version=1),
            evidence_sha256=identifier,
            regions={"west": rows},
        )
        (directory / f"{identifier}.json").write_text(json.dumps(edition))

    old, new, stale = (
        INIT + timedelta(hours=12),
        INIT + timedelta(hours=18),
        INIT + timedelta(hours=24),
    )
    write(old, "2026-12-12T17:10:00+00:00", 3)
    write(new, "2026-12-13T00:10:00+00:00", 5)
    write(stale, "2026-12-15T05:00:00+00:00", 100, "archive_copy_only")
    capture = {}
    assert weather.indicators(
        tmp_path, "gfs_7d_hdd_revision", "west", source_inputs=capture
    ) == [("2026-12-12", 14)]
    saved = capture["NOAA/NODD GFS/west/gfs_7d_hdd_revision"]["2026-12-12"]
    assert saved["prior_sha256"] == features.cycle_id(old)
    assert saved["valid_start"] == "2026-12-13"
    assert saved["retrieved_at"] != saved["available_at"]
    prices = api.data.series(
        ["2026-12-11", "2026-12-14", "2026-12-15"], [2, 3, 5], [None, 0.1, 0.2]
    )
    monkeypatch.setattr(api.data, "observations", lambda *_args, **_kwargs: prices)
    inputs = {}
    api.request(
        tmp_path,
        {
            "study": "conditional",
            "market": "NG",
            "indicator": "gfs_7d_hdd_revision",
            "forecast_region": "west",
            "start": "2026-12-11",
            "end": "2026-12-13",
        },
        capture=inputs,
    )
    assert inputs["signals"] == [("2026-12-12", 14)]


def test_cycle_coverage_distinguishes_retention_gaps_and_reporting_grace():
    now = INIT + timedelta(hours=5)
    coverage = features.cycle_coverage(["2026121118", "2026121106"], now)
    assert coverage["gaps"] == [dict(first="2026121112", last="2026121112", count=1)]
    assert [row["status"] for row in coverage["recent"][:4]] == [
        "awaiting",
        "stored",
        "missing",
        "stored",
    ]
    assert features.cycle_coverage([], INIT)["recent"][0]["status"] == "scheduled"


def test_internal_date_gap_blocks_window_and_partial_prior_is_visible():
    dates = [str(INIT.date() + timedelta(days=day)) for day in range(16)]
    metrics = dict(temperature=41, hdd=24, cdd=0)
    rows = [dict(date=day, values=metrics, normal=metrics) for day in dates]
    assert features.horizons(rows[:2] + rows[3:]) == []
    view = features.region_view(rows, rows[1:])
    assert view["daily"][0]["prior"] is None
    assert view["daily"][1]["prior"] == metrics
    assert view["completeness"] == [
        dict(days=7, complete_days=7, matched_days=6),
        dict(days=14, complete_days=14, matched_days=13),
    ]
    assert all(window["revision"] is None for window in view["horizons"])


def test_partial_manifest_reports_missing_object_and_index(monkeypatch):
    prefix = source.object_prefix(INIT)
    objects = {
        f"{prefix}{lead:03d}{suffix}": {}
        for lead in source.LEADS
        for suffix in ("", ".idx")
    }
    del objects[f"{prefix}012"]
    del objects[f"{prefix}018.idx"]
    monkeypatch.setattr(source, "manifest", lambda _: objects)
    with pytest.raises(source.IncompleteCycle) as exc:
        source.fetch_cycle(INIT, [])
    assert exc.value.complete_leads == 62
    assert exc.value.missing_objects == ["f012"]
    assert exc.value.missing_indices == ["f018"]


@pytest.mark.integration
def test_live_collector_reports_partial_cycles_through_source_registry(
    tmp_path, monkeypatch
):
    from backend.collectors.weather import gfs_sync
    from backend.orchestration import freshness, source_status

    prefix = source.object_prefix(INIT)
    monkeypatch.setattr(gfs_sync, "require", lambda *_: None)
    monkeypatch.setattr(gfs_sync, "baseline", lambda _: ({}, []))
    monkeypatch.setattr(source, "manifest", lambda _: {f"{prefix}006": {}})
    now = INIT + timedelta(hours=12)
    assert gfs_sync.run(tmp_path, [INIT], now=now) == 1
    from shutil import copyfile
    from backend.common.paths import CHECKOUT

    (tmp_path / "config").mkdir()
    copyfile(
        CHECKOUT / "config/data_sources.json", tmp_path / "config/data_sources.json"
    )
    registry = next(
        row for row in source_status.load_sources(tmp_path) if row["id"] == "noaa_gfs"
    )
    data = source_status.data_summary(registry, {})
    summary = source_status.source_summary(tmp_path, registry, data)
    assert data["records"] == 0
    assert summary["status"] == "error"
    check = next(
        row
        for row in summary["forecast_cycles"]
        if row["id"] == features.cycle_id(INIT)
    )
    assert check["status"] == "missing"
    assert check["complete_leads"] == 0
    assert "f006" not in check["missing_objects"]
    assert "f006" in check["missing_indices"]

    directory = tmp_path / features.DIRECTORY
    directory.mkdir(parents=True)
    latest = dict(
        initialized_at=INIT.isoformat(),
        available_at=(INIT + timedelta(hours=5)).isoformat(),
        retrieved_at=(INIT + timedelta(hours=6)).isoformat(),
        availability_quality="nodd_cycle_objects",
        stations={"us": [{"station": "TEST"}]},
        regions={"us": [{"date": "2026-12-27"}]},
    )
    (directory / "2026121200.json").write_text(json.dumps(latest))
    assert gfs_sync.run(tmp_path, [INIT], now=now) == 0
    probe, _ = source_status.probe(tmp_path, registry, {})
    _, collected = source_status.collector_success(tmp_path, registry)
    assert probe == latest["initialized_at"]
    assert collected == datetime.fromisoformat(latest["retrieved_at"])
    report = freshness.build(
        tmp_path,
        registry,
        now,
        latest=probe,
        providers={},
        catalog={},
        previous=None,
        collected_at=collected,
    )
    assert report["data_through"] == "2026-12-27"
    assert report["last_updated"] == latest["retrieved_at"]
    assert report["publication"]["available_at"] == latest["available_at"]

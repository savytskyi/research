from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json

import pytest

from backend.common.common import atomic_write_json, read_json
from backend.common.paths import CHECKOUT
from backend.markets.equities.catalog import load_catalog
from backend.markets.options import research_web
from backend.markets.options.research_web import chain_catalog, request
from backend.markets.options.volatility.observations import (
    VolatilityObservation,
    VolatilitySeries,
)
from backend.markets.options.volatility.research import (
    history_points,
    primary,
    summary_for,
    window_start,
)
from backend.markets.options.volatility.universe import (
    OVERRIDES,
    Target,
    universe,
    update_watchlist,
)
from backend.markets.options.volatility.sessions import Sessions

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


@pytest.mark.integration
def test_retired_index_is_searchable_with_history_after_its_lookback_ages(tmp_path):
    from backend.markets.options.volatility.history import VolatilityHistory
    from backend.storage import for_root

    (tmp_path / "config").symlink_to(CHECKOUT / "config", target_is_directory=True)
    key = "index:cboe-vxief"
    local = dict(
        instruments=[
            dict(
                kind="index",
                id="cboe-vxief",
                symbol="VXIEF",
                calendar="XNYS",
                sources=["ibkr_index"],
                enabled=False,
            ),
        ],
        watchlist=dict(include=[key]),
    )
    atomic_write_json(local, tmp_path / OVERRIDES)
    catalog = load_catalog(tmp_path / "config/equities.json")
    cutoff = datetime(2026, 12, 4, 22, tzinfo=UTC)
    now = datetime(2027, 3, 5, 22, tzinfo=UTC)
    assert key in universe(tmp_path, catalog, now=cutoff)
    assert key not in universe(tmp_path, catalog, now=now)
    target = universe(tmp_path, catalog, selection="available")[key]
    series = VolatilitySeries(
        target.underlying, "ibkr", "volatility_index", "cboe_published_index", "ref", 30
    )
    VolatilityHistory(for_root(tmp_path)).append(
        [VolatilityObservation(series, cutoff.date(), cutoff, 0.1)]
    )
    collection = request(tmp_path, "collection", {}, now)
    assert key not in {
        row["key"] for row in collection["rows"] + collection["candidates"]
    }
    monitor = request(tmp_path, "monitor", {"query": "VXIEF", "lookback": "1M"}, now)
    assert monitor["rows"][0]["collection_status"] == "retired"
    chart = request(tmp_path, "instrument", {"instrument": key, "lookback": "1M"}, now)
    assert chart["instrument"]["collection_status"] == "retired"
    assert chart["series"][0]["points"][-1][:2] == (cutoff.date(), 0.1)


def test_serve_answers_each_request_and_survives_failures(monkeypatch, capsys):
    def respond(command, params):
        if command == "broken":
            raise RuntimeError("unreadable archive")
        return dict(ok=True, data=[command, params, date(2026, 12, 24)])

    calls = [
        dict(id=1, op="broken", args={}),
        dict(id=2, op="monitor", args={"lookback": "1Y"}),
    ]
    monkeypatch.setattr(research_web, "respond", respond)
    monkeypatch.setattr(research_web.signal, "signal", lambda *_: None)
    monkeypatch.setattr("sys.stdin", [json.dumps(call) for call in calls])
    research_web.serve()
    failed, answered = map(json.loads, capsys.readouterr().out.splitlines())
    assert (failed["id"], failed["ok"]) == (1, False)
    assert "unreadable archive" in failed["error"]
    assert answered == dict(
        id=2,
        ok=True,
        result=dict(ok=True, data=["monitor", {"lookback": "1Y"}, "2026-12-24"]),
    )


@pytest.mark.integration
def test_collection_watchlist_updates_scheduler_universe(tmp_path):
    (tmp_path / "config").symlink_to(CHECKOUT / "config", target_is_directory=True)
    catalog = load_catalog(tmp_path / "config/equities.json")
    key = "stock:301"
    state = tmp_path / OVERRIDES
    atomic_write_json({"exclude": ["future:GC"]}, state)
    base = universe(tmp_path, catalog)
    assert key in base and "future:GC" not in base
    update_watchlist(tmp_path, catalog, "remove", key)
    assert key not in universe(tmp_path, catalog)
    update_watchlist(tmp_path, catalog, "add", key)
    local = read_json(state)
    local["exclude"].append(key)
    atomic_write_json(local, state)
    assert key in universe(tmp_path, catalog)
    update_watchlist(tmp_path, catalog, "remove", key)
    local = read_json(state)
    local["exclude"].remove(key)
    atomic_write_json(local, state)
    assert key not in universe(tmp_path, catalog)
    update_watchlist(tmp_path, catalog, "add", "future:GC")
    assert "future:GC" in universe(tmp_path, catalog)
    update_watchlist(tmp_path, catalog, "restore", None)
    assert universe(tmp_path, catalog) == base
    assert read_json(state) == {"exclude": ["future:GC"]}
    with pytest.raises(ValueError, match="configured collection policy"):
        update_watchlist(tmp_path, catalog, "add", "future:unknown")


@pytest.mark.integration
def test_discover_adds_a_verified_us_listing_to_collection(tmp_path, monkeypatch):
    from backend.markets.equities import discover

    (tmp_path / "config").symlink_to(CHECKOUT / "config", target_is_directory=True)

    class Feed:
        gateway = property(lambda self: self)

        def request(self, key):
            assert key == ("equity_listing", "FAKE")

        def stock(self, spec):
            assert spec["symbol"] == "FAKE"
            return dict(
                con_id=9876543210,
                symbol="FAKE",
                primary_exchange="ARCA",
                currency="USD",
                stock_type="ETF",
                long_name="Fixture ETF",
            )

        def close(self):
            pass

    monkeypatch.setattr(
        discover, "configured_feeds", lambda *args, **kwargs: {"ibkr": Feed()}
    )
    assert request(
        tmp_path, "update-collection", {"action": "discover", "instrument": "fake"}, NOW
    )["ok"]
    catalog = load_catalog(tmp_path / "config/equities.json")
    target = universe(tmp_path, catalog)["etf:ibkr-9876543210"]
    assert target.item.references["ibkr"].value == "9876543210"
    assert target.sources == ("ibkr_daily",)


def test_monitor_chooses_one_series_without_filling_gaps_across_sources():
    catalog = load_catalog()
    item = catalog["303"]
    target = Target(item.option_underlying, Sessions("XNYS"), ("ibkr_daily",), item)
    day = target.sessions.latest(NOW)
    prior = target.sessions.dates(day - timedelta(days=10), day)[-2]
    broker = VolatilitySeries(target.underlying, "ibkr", "implied", "vendor", "123")
    fixed = VolatilitySeries(target.underlying, "ibkr", "implied", "fixed", "123", 30)
    broker_history = [
        VolatilityObservation(broker, prior, NOW, 0.19),
        VolatilityObservation(broker, day, NOW, 0.2),
    ]
    fixed_history = [VolatilityObservation(fixed, day, NOW, 0.22)]
    summaries = [
        summary_for(broker, broker_history, target, NOW, "1M", None),
        summary_for(fixed, fixed_history, target, NOW, "1M", None),
    ]
    assert summaries[0]["change"] == pytest.approx(0.01)
    assert summaries[1]["change"] is None
    assert primary(summaries, broker)["series"] == fixed
    assert summaries[1]["rank"] is None
    points = history_points(broker_history, target, prior, day, "1M", NOW)
    assert points[-1] == (day, 0.2, None, None)


def test_historical_rank_uses_the_edition_available_on_each_chart_day():
    item = load_catalog()["303"]
    target = Target(item.option_underlying, Sessions("XNYS"), ("ibkr_daily",), item)
    day = target.sessions.latest(NOW)
    series = VolatilitySeries(target.underlying, "feed", "implied", "fixed", "123", 30)
    dates = target.sessions.dates(window_start(day, 1), day)
    rows = [
        VolatilityObservation(series, session, target.sessions.bounds(session)[1], 0.2)
        for session in dates[:-1]
    ]
    original = VolatilityObservation(series, day, target.sessions.bounds(day)[1], 0.3)
    corrected = replace(original, available_at=NOW, close=0.1)
    assert history_points(
        [*rows, original, corrected], target, day, day, "1M", NOW
    ) == [
        (day, 0.1, 100, pytest.approx((len(dates) - 0.5) * 100 / len(dates))),
    ]


def test_chain_route_accepts_only_reviewed_instrument_provider_pairs():
    catalog = load_catalog()
    instruments = chain_catalog(CHECKOUT, catalog)
    assert any(
        item["symbol"] == "SPX" and "ibkr" in item["providers"] for item in instruments
    )
    with pytest.raises(ValueError, match="reviewed instrument and provider"):
        request(
            CHECKOUT,
            "expirations",
            {"instrument": "301", "provider": "unconfigured"},
            NOW,
        )


@pytest.mark.parametrize("calendar", ["XNYS", "cme_energy", "24/7"])
def test_shared_session_grid_matches_individual_sessions(calendar):
    sessions = Sessions(calendar)
    start, end = date(2025, 12, 19), date(2026, 1, 19)
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    expected = [day for day in days if sessions.bounds(day)]
    selected = sessions.dates(start, end)
    assert selected == expected
    selected.clear()
    assert sessions.dates(start, end) == expected
    assert sessions.dates(end, start) == []


@pytest.mark.integration
def test_scan_discovery_does_not_enroll_a_listing_in_daily_collection(
    tmp_path, monkeypatch
):
    from backend.markets.equities import discover
    from backend.markets.pricing.ibkr_history import AmbiguousStockListing

    config = tmp_path / "config"
    config.mkdir()
    for path in (CHECKOUT / "config").iterdir():
        if path.name != "historical_volatility.json":
            (config / path.name).symlink_to(path)
    defaults = read_json(CHECKOUT / "config/historical_volatility.json")
    defaults["equity_symbols"].append("FAKE")
    atomic_write_json(defaults, config / "historical_volatility.json")

    class Feed:
        gateway = property(lambda self: self)

        def request(self, key):
            pass

        def stock(self, spec):
            assert spec["symbol"] == "FAKE"
            candidate = dict(
                con_id=9876543210,
                symbol="FAKE",
                primary_exchange="ARCA",
                currency="USD",
                stock_type="ETF",
                long_name="Fixture ETF",
            )
            if "con_id" not in spec:
                raise AmbiguousStockListing(
                    "FAKE",
                    [
                        candidate,
                        dict(candidate, con_id=9876543211, primary_exchange="NYSE"),
                    ],
                )
            assert spec["primary_exchange"] == "ARCA"
            assert spec["con_id"] == candidate["con_id"]
            return candidate

        def close(self):
            pass

    monkeypatch.setattr(
        discover, "configured_feeds", lambda *args, **kwargs: {"ibkr": Feed()}
    )
    candidates = request(
        tmp_path, "discover-instrument", {"scope": "scan", "symbol": "FAKE"}, NOW
    )["choices"]
    assert [row["venue"] for row in candidates] == ["ARCX", "XNYS"]
    assert not (tmp_path / "state/equity_listings.json").exists()
    result = request(
        tmp_path,
        "discover-instrument",
        {"scope": "scan", "symbol": "ARCX:FAKE", "conId": candidates[0]["conId"]},
        NOW,
    )
    key = "etf:ibkr-9876543210"
    assert result["instruments"][0]["key"] == key
    assert not (tmp_path / OVERRIDES).exists()
    catalog = load_catalog(config / "equities.json")
    baseline = universe(tmp_path, catalog)
    assert key not in baseline
    assert key in universe(tmp_path, catalog, selection="available")
    keys = [key, "stock:301"]
    for action in ("add", "remove"):
        request(
            tmp_path, "update-collection", {"action": action, "instruments": keys}, NOW
        )
        active = universe(tmp_path, catalog)
        assert all((row in active) == (action == "add") for row in keys)
    request(tmp_path, "update-collection", {"action": "restore"}, NOW)
    assert universe(tmp_path, catalog) == baseline


def test_saxo_sim_index_catalog_keeps_am_and_pm_separate(monkeypatch):
    from backend.markets.options import research_web
    from backend.markets.options.research_chain import collection_config, saxo_bindings

    monkeypatch.setattr(research_web, "environment", lambda root: {})
    settings = collection_config(CHECKOUT)
    expected = {
        ("spx-index", "SPX-AM"),
        ("spx-index", "SPX-PM"),
        ("ndx-index", "NDX-AM"),
        ("ndx-index", "NDX-PM"),
        ("rut-index", "RUT-AM"),
        ("rut-index", "RUT-PM"),
    }
    assert {
        (row["underlying_id"], row["terms"]["series"])
        for row in saxo_bindings(settings, "sim")
    } == expected
    assert not saxo_bindings(settings, "live")
    assert {
        row["id"]
        for row in chain_catalog(CHECKOUT, load_catalog())
        if row["kind"] == "index" and "saxo" in row["providers"]
    } == {identifier for identifier, _ in expected}

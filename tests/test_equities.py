from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.markets.equities.api import response
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.providers import (
    Bar,
    Fmp,
    Ibkr,
    Unavailable,
    Window,
    Yahoo,
    midnight,
)
from backend.markets.equities.store import EquityStore
from backend.markets.equities.sessions import regular_hours
from backend.markets.equities.sync import candidates, synchronize
from backend.storage import for_root

UTC = timezone.utc
DAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 9, 15, 0, 30, tzinfo=UTC)
AAPL = load_catalog()["301"]


def sample(at, close=100, volume=None, adjusted_close=None):
    return Bar(at, 100, 103, 99, close, volume, adjusted_close)


def test_provider_selection_filters_disabled_feeds_and_missing_basis():
    feeds = {"yahoo": Yahoo(), "fmp": Fmp("test-key"), "ibkr": Ibkr(Mock())}
    assert [s.provider for _, _, s in candidates(AAPL, "1d", feeds)] == [
        "ibkr",
        "fmp",
        "yahoo",
    ]
    assert [s.provider for _, _, s in candidates(AAPL, "1m", feeds)] == ["ibkr", "fmp"]
    assert [s.provider for _, _, s in candidates(AAPL, "1d", feeds, "unadjusted")] == [
        "fmp"
    ]
    assert [
        s.provider for _, _, s in candidates(load_catalog()["cboe-vix"], "1d", feeds)
    ] == ["ibkr", "fmp", "yahoo"]


def test_ibkr_binds_conid_and_reuses_history_and_pacing():
    gateway = Mock()
    gateway.contracts = {}
    gateway.historical_bars.return_value = (
        [
            {
                "start": str(DAY),
                "open": 100,
                "high": 103,
                "low": 99,
                "close": 101,
                "volume": 0,
            }
        ],
        [],
    )
    pacer = Mock()
    ibkr = Ibkr(gateway, pacer)
    result = ibkr.fetch(
        AAPL,
        AAPL.references["ibkr"],
        next(ibkr.series(AAPL, "1d")),
        Window(DAY, NOW.date()),
        NOW,
    )
    assert result == [sample(midnight(DAY), close=101, volume=0)]
    assert gateway.contracts[265598].exchange == "SMART"
    assert gateway.historical_bars.call_args.args[2:] == ("1 D", "1 day", "TRADES")
    assert gateway.historical_bars.call_args.kwargs["use_rth"] is True
    pacer.wait.assert_called_once()


def test_fmp_point_in_time_bases_and_minute_exchange_timezone(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_FMP_ENABLED", "true")
    http = Mock()
    http.return_value.status_code = 200
    fmp = Fmp("test-key", http)
    fmp.pacer = Mock()
    split, raw = fmp.series(AAPL, "1d")
    window = Window(DAY, NOW.date())
    ref = AAPL.references["fmp"]
    http.return_value.json.return_value = [
        dict(
            symbol="AAPL",
            date=str(DAY),
            adjOpen=100,
            adjHigh=103,
            adjLow=99,
            adjClose=102,
            volume=0,
        ),
    ]
    assert fmp.fetch(AAPL, ref, raw, window, NOW) == [
        sample(midnight(DAY), close=102, volume=0)
    ]
    assert http.call_args.args[0].endswith("/non-split-adjusted")
    assert http.call_args.kwargs["params"]["to"] == str(DAY)
    http.return_value.json.return_value = [
        dict(
            symbol="AAPL",
            date=str(DAY),
            open=100,
            high=103,
            low=99,
            close=101,
            volume=None,
            adjClose=97,
        ),
    ]
    assert fmp.fetch(AAPL, ref, split, window, NOW) == [
        sample(midnight(DAY), close=101, adjusted_close=97)
    ]
    minute = next(fmp.series(AAPL, "1m"))
    summer = date(2026, 7, 1)
    http.return_value.json.return_value[0]["date"] = "2026-07-01 09:30:00"
    bars = fmp.fetch(AAPL, ref, minute, Window(summer, summer + timedelta(days=1)), NOW)
    assert bars[0].start_at.astimezone(UTC).hour == 13
    assert bars[0].adjusted_close is None


def test_yahoo_checks_identity_and_uses_exchange_session_date(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_YAHOO_ENABLED", "true")
    monkeypatch.setenv("EQUITIES_YAHOO_PERMISSION_REF", "test grant")
    http = Mock()
    http.return_value.status_code = 200
    yahoo = Yahoo(http)
    yahoo.pacer = Mock()
    feed = next(yahoo.series(AAPL, "1d"))
    ref = AAPL.references["yahoo"]
    local = ZoneInfo(AAPL.timezone)
    meta = dict(
        symbol="AAPL",
        exchangeName="NMS",
        currency="USD",
        instrumentType="EQUITY",
        exchangeTimezoneName=AAPL.timezone,
        dataGranularity="1d",
    )
    quoted = dict(open=[100], high=[103], low=[99], close=[101], volume=[None])
    result = dict(
        meta=meta,
        timestamp=[int(midnight(DAY, local).timestamp())],
        indicators=dict(quote=[quoted], adjclose=[dict(adjclose=[96])]),
    )
    http.return_value.json.return_value = dict(chart=dict(result=[result], error=None))
    assert yahoo.fetch(AAPL, ref, feed, Window(DAY, NOW.date()), NOW) == [
        sample(midnight(DAY), close=101, adjusted_close=96)
    ]
    meta["currency"] = "CAD"
    with pytest.raises(Unavailable, match="identity"):
        yahoo.fetch(AAPL, ref, feed, Window(DAY, NOW.date()), NOW)


def test_incremental_open_minutes_and_failed_window_are_retried():
    fmp = Fmp("test-key")
    fmp.fetch = Mock(
        side_effect=[
            [sample(datetime(2026, 12, 8, 15, tzinfo=UTC))],
            [
                sample(NOW.replace(minute=0, second=0)),
                sample(NOW.replace(minute=59, hour=14, second=0)),
            ],
        ]
    )
    store = Mock()
    store.last_session.return_value = DAY + timedelta(days=2)
    result = synchronize(store, AAPL, "1m", {"fmp": fmp}, clock=lambda: NOW)
    assert result["status"] == "ok"
    assert store.append.call_args.args[3] == [
        sample(datetime(2026, 12, 9, 14, 59, tzinfo=UTC))
    ]
    fmp.fetch = Mock(side_effect=Unavailable("rate limited"))
    result = synchronize(store, AAPL, "1m", {"fmp": fmp}, clock=lambda: NOW)
    assert result["status"] == "unavailable"
    assert result["resume_from"] == str(DAY)
    fmp.fetch.assert_called_once()


@pytest.mark.integration
def test_revisions_fallback_and_api_keep_provenance(tmp_path):
    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    store.register([AAPL])
    ibkr, fmp = Ibkr(Mock()), Fmp("test-key")
    ibkr.fetch = Mock(side_effect=Unavailable("not entitled"))
    fmp.fetch = Mock(return_value=[sample(midnight(DAY), adjusted_close=96)])
    feeds = dict(ibkr=ibkr, fmp=fmp)

    def sync(offset, basis=None):
        return synchronize(
            store,
            AAPL,
            "1d",
            feeds,
            start=DAY,
            basis=basis,
            clock=lambda: NOW + timedelta(minutes=offset),
        )["windows"][0]

    assert sync(0)["attempts"] == [
        {"provider": "ibkr", "status": "unavailable", "reason": "not entitled"}
    ]
    assert sync(1)["revisions_written"] == 0
    fmp.fetch.return_value = [sample(midnight(DAY), close=102, adjusted_close=97)]
    assert sync(2)["revisions_written"] == 1
    assert sync(3, "unadjusted")["revisions_written"] == 1
    # Recovery of the preferred provider adds an independent series.
    ibkr.fetch = Mock(return_value=[sample(midnight(DAY), close=101, volume=0)])
    assert sync(4)["provider"] == "ibkr"

    status, summary = response(tmp_path, "instrument", {"id": AAPL.id})
    assert status == 200 and summary["selected"]["provider"] == "ibkr"
    assert [(b["date"], b["close"], b["volume"]) for b in summary["bars"]] == [
        (str(DAY), 101, 0)
    ]
    selected = next(
        s
        for s in summary["series"]
        if s["provider"] == "fmp" and s["basis"] == "split_adjusted"
    )
    _, summary = response(
        tmp_path, "instrument", {"id": AAPL.id, "series": selected["key"]}
    )
    assert summary["bars"][0]["adjusted_close"] == 97
    assert store.read_rows(
        "SELECT close FROM equity_bar_observations WHERE provider = 'fmp' AND basis = 'split_adjusted'"
        " ORDER BY observed_at",
        [],
    ) == [(100,), (102,)]

    collision = replace(AAPL, id="other")
    with pytest.raises(ValueError, match="different binding"):
        store.register([collision])
    assert store.read_rows("SELECT id FROM equity_instruments", []) == [(AAPL.id,)]


@pytest.mark.integration
def test_catalog_writes_discovered_listings_without_storing_collection_policy(tmp_path):
    import json

    from backend.markets.equities.catalog import LOCAL_LISTINGS

    config = tmp_path / "config/equities.json"
    config.parent.mkdir()
    config.write_text('{"instruments": []}')
    local = tmp_path / LOCAL_LISTINGS
    local.parent.mkdir()
    local.write_text(
        json.dumps(
            [
                dict(
                    id="ibkr-123",
                    symbol="TEST",
                    name="Test Corp",
                    kind="stock",
                    venue="XNYS",
                    currency="USD",
                    timezone="America/New_York",
                    references={"ibkr": {"value": "123", "exchange": "SMART"}},
                    collection_opt_in=True,
                )
            ]
        )
    )
    catalog = load_catalog(config)
    item = catalog["ibkr-123"]
    assert item.collection_opt_in
    original = local.read_bytes()
    store = EquityStore(for_root(tmp_path))
    store.register(catalog.values())
    store.register(catalog.values())
    assert store.read_rows("SELECT id, symbol FROM equity_instruments", []) == [
        (item.id, "TEST")
    ]
    assert store.read_rows(
        "SELECT provider, reference, instrument_id FROM equity_provider_refs ORDER BY provider",
        [],
    ) == [("fmp", "TEST", item.id), ("ibkr", "123", item.id)]
    assert local.read_bytes() == original
    assert load_catalog(config)[item.id].collection_opt_in


@pytest.mark.integration
def test_catalog_refresh_preserves_price_history_and_user_settings(tmp_path):
    from backend.markets.equities.collection import put_settings

    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    policy = dict(
        instrument_id=AAPL.id,
        intervals=["1d"],
        enabled=True,
        priority=10,
        stream_quotes=False,
        stream_minutes=False,
    )
    put_settings(store, policy)
    feed = Ibkr(Mock(), Mock())
    feed.fetch = Mock(return_value=[sample(midnight(DAY), close=101)])
    sync_args = dict(start=DAY, clock=lambda: NOW)
    assert synchronize(store, AAPL, "1d", {"ibkr": feed}, **sync_args)["status"] == "ok"

    bindings = store.read_rows(
        "SELECT * FROM equity_provider_refs ORDER BY provider", []
    )
    history = store.read_rows("SELECT * FROM equity_bar_observations", [])
    settings = store.read_rows("SELECT * FROM equity_collection_settings", [])
    assert history and settings

    renamed = replace(AAPL, name="Apple refreshed", collection_opt_in=True)
    store.register([renamed])
    assert store.read_rows("SELECT id, name FROM equity_instruments", []) == [
        (AAPL.id, renamed.name)
    ]
    assert (
        synchronize(store, renamed, "1d", {"ibkr": feed}, **sync_args)["status"] == "ok"
    )
    assert (
        store.read_rows("SELECT * FROM equity_provider_refs ORDER BY provider", [])
        == bindings
    )
    assert store.read_rows("SELECT * FROM equity_bar_observations", []) == history
    assert store.read_rows("SELECT * FROM equity_collection_settings", []) == settings


def test_catalog_search_finds_etfs_indices_and_identifiers(tmp_path):
    status, summary = response(tmp_path, "instruments", {"q": "qqq", "kind": "etf"})
    assert status == 200 and [row["symbol"] for row in summary["instruments"]] == [
        "QQQ",
        "TQQQ",
    ]
    assert (
        response(tmp_path, "instruments", {"q": "^vix"})[1]["instruments"][0]["kind"]
        == "index"
    )
    assert (
        response(tmp_path, "instruments", {"q": "265598"})[1]["instruments"][0]["id"]
        == AAPL.id
    )
    assert response(tmp_path, "instrument", {"id": "missing"})[0] == 404
    first = response(tmp_path, "instruments", {})[1]
    second = response(tmp_path, "instruments", {"page": "2"})[1]
    assert len(first["instruments"]) == first["page_size"] == 25
    assert first["total"] == second["total"] > 25
    assert {row["id"] for row in first["instruments"]}.isdisjoint(
        row["id"] for row in second["instruments"]
    )


def test_us_listing_session_hours_follow_dst_and_early_close():
    assert regular_hours(AAPL, date(2026, 12, 8))[0].hour == 14
    assert regular_hours(AAPL, date(2026, 7, 1))[0].hour == 13
    assert regular_hours(AAPL, date(2026, 11, 26)) == ()
    opened, closed = regular_hours(AAPL, date(2026, 11, 27))
    assert closed - opened == timedelta(minutes=210)
    assert regular_hours(load_catalog()["cboe-vix"], DAY) is None


def test_http_429_starts_a_cooldown_without_repeating_the_request():
    http = Mock()
    http.return_value.status_code = 429
    http.return_value.headers = {"Retry-After": "1800"}
    feed = Fmp("dummy", http)
    for _ in range(2):
        with pytest.raises(Unavailable, match="HTTP 429"):
            feed.json("https://unused.invalid", {})
    http.assert_called_once()
    assert feed.retry_after > datetime.now(UTC).timestamp() + 1700


@pytest.mark.integration
def test_backfill_checkpoints_and_raw_provider_revisions(tmp_path):
    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    feed = Fmp("test-key")
    original = replace(
        sample(midnight(DAY)), raw={"date": str(DAY), "close": 100, "vwap": 99}
    )
    feed.fetch = Mock(return_value=[original])

    def backfill(*, resume=False, clock=NOW):
        return synchronize(
            store,
            AAPL,
            "1d",
            {"fmp": feed},
            start=DAY,
            through=DAY,
            basis="unadjusted",
            resume=resume,
            clock=lambda: clock,
        )

    assert backfill()["windows"][0]["revisions_written"] == 1
    assert backfill(resume=True)["windows"][0]["checkpoint"]
    feed.fetch.assert_called_once()
    feed.fetch.return_value = [replace(original, raw={**original.raw, "vwap": 100})]
    assert (
        backfill(clock=NOW + timedelta(minutes=1))["windows"][0]["revisions_written"]
        == 1
    )
    assert store.read_rows(
        "SELECT raw->>'vwap' FROM equity_bar_observations ORDER BY observed_at", []
    ) == [("99",), ("100",)]
    _, historical = response(tmp_path, "instrument", {"id": AAPL.id})
    assert historical["selected"] is None
    assert historical["timeliness"] == "historical_unverified_latency"
    _, explicit = response(
        tmp_path,
        "instrument",
        {"id": AAPL.id, "series": historical["series"][0]["key"]},
    )
    assert len(explicit["bars"]) == 1


@pytest.mark.integration
def test_managed_backfill_resumes_after_disconnect_and_repairs_only_missing_session(
    tmp_path, monkeypatch
):
    from backend.markets.equities.collection import jobs, repair_one, work_backfill

    api_clock = Mock(wraps=datetime)
    api_clock.now.return_value = NOW
    monkeypatch.setattr("backend.markets.equities.api.datetime", api_clock)
    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    settings = {
        "id": AAPL.id,
        "action": "settings",
        "enabled": True,
        "intervals": ["1m"],
        "priority": 10,
        "stream_quotes": True,
        "stream_minutes": True,
    }
    assert response(tmp_path, "manage", settings)[0] == 200
    request = {
        "id": AAPL.id,
        "action": "backfill",
        "interval": "1m",
        "from": "2026-12-07",
        "through": "2026-12-08",
    }
    assert response(tmp_path, "manage", request)[0] == 202

    def all_minutes(day):
        opening, closing = regular_hours(AAPL, day)
        return [
            sample(opening + timedelta(minutes=i))
            for i in range((closing - opening).seconds // 60)
        ]

    recent = all_minutes(DAY)
    older = all_minutes(DAY - timedelta(days=1))
    feed = Ibkr(Mock())
    feed.fetch = Mock(side_effect=[recent[:-1], Unavailable("disconnected")])
    cursor = lambda: jobs(store, AAPL.id)[0]
    assert (
        work_backfill(store, AAPL, cursor(), feed, budget=2, clock=lambda: NOW)[0] == 2
    )
    assert cursor()["cursor_date"] == DAY
    assert cursor()["status"] == "waiting"
    assert response(tmp_path, "manage", request)[0] == 202
    assert cursor()["cursor_date"] == DAY

    feed.fetch = Mock(return_value=older)
    work_backfill(store, AAPL, cursor(), feed, budget=2, clock=lambda: NOW)
    assert cursor()["status"] == "scanned"
    assert feed.fetch.call_args.args[3].start == DAY - timedelta(days=1)
    _, detail = response(tmp_path, "instrument", {"id": AAPL.id, "interval": "1m"})
    assert detail["selected"]["bar_count"] == 779
    assert detail["gaps"][0]["missing"] == 1

    # IBKR only has to return the missing minute; the other 389 were already archived.
    feed.fetch = Mock(return_value=recent[-1:])
    repair_one(store, AAPL, "1m", feed, NOW + timedelta(days=2))
    assert feed.fetch.call_args.args[3].start == DAY
    _, detail = response(tmp_path, "instrument", {"id": AAPL.id, "interval": "1m"})
    assert detail["selected"]["bar_count"] == 780
    assert detail["gaps"] == []
    settings.update(
        enabled=False, intervals=[], stream_minutes=False, stream_quotes=False
    )
    assert response(tmp_path, "manage", settings)[0] == 200
    assert response(tmp_path, "manage", request)[0] == 409


@pytest.mark.integration
def test_stream_and_history_share_keys_and_history_reconciles_stream(tmp_path):
    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    ref = AAPL.references["ibkr"]
    series = next(Ibkr(Mock()).series(AAPL, "1m"))
    value = sample(regular_hours(AAPL, DAY)[0])
    assert store.append(AAPL, ref, series, [value], NOW, origin="stream") == 1
    assert store.append(AAPL, ref, series, [value], NOW, origin="stream") == 0
    assert store.append(AAPL, ref, series, [replace(value, close=101)], NOW) == 1
    assert (
        store.append(
            AAPL,
            ref,
            series,
            [replace(value, close=102)],
            NOW + timedelta(minutes=1),
            origin="stream",
        )
        == 0
    )
    _, overview = response(tmp_path, "instrument", {"id": AAPL.id, "interval": "1m"})
    assert overview["selected"]["bar_count"] == 1
    assert [(row["close"], row["origin"]) for row in overview["bars"]] == [
        (101, "historical")
    ]


@pytest.mark.integration
def test_broker_yields_to_options_and_persists_pacing_across_invocations(
    tmp_path, monkeypatch
):
    from backend.markets.equities.broker import BrokerBudget

    monkeypatch.setattr(
        "backend.markets.equities.broker.options_lane_busy",
        lambda root: "options snapshot",
    )
    with pytest.raises(Unavailable, match="options snapshot"):
        BrokerBudget(tmp_path, tmp_path, clock=lambda: 600)(("test",))
    monkeypatch.setattr(
        "backend.markets.equities.broker.options_lane_busy", lambda root: None
    )
    BrokerBudget(tmp_path, tmp_path, clock=lambda: 600)(("test",))
    with pytest.raises(Unavailable, match="identical request"):
        BrokerBudget(tmp_path, tmp_path, clock=lambda: 605)(("test",))
    BrokerBudget(tmp_path, tmp_path, clock=lambda: 616)(("test",))


@pytest.mark.integration
def test_stream_reconnect_uses_broker_feed_type_and_retains_closed_minutes(
    tmp_path, monkeypatch
):
    from collections import defaultdict
    from types import SimpleNamespace
    from ib_async import BarData, BarDataList
    from backend.markets.equities.collection import put_settings
    from backend.markets.equities.stream import stream_cycle

    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    policy = dict(
        instrument_id=AAPL.id,
        enabled=True,
        intervals=["1m"],
        priority=10,
        stream_quotes=True,
        stream_minutes=True,
    )
    put_settings(store, policy)
    monkeypatch.setattr(
        "backend.markets.equities.stream.broker_busy", lambda root: None
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr("backend.markets.equities.stream.datetime", Clock)
    feed = Ibkr(Mock(), pacer=Mock())
    gateway = feed.gateway
    gateway.contracts = {}
    gateway.errors = defaultdict(list)
    gateway.drain_session_errors.return_value = []
    ib = gateway.ib
    opened = regular_hours(AAPL, NOW.date())[0]

    for feed_type in (3, 1):
        bars = BarDataList(
            [
                BarData(date=opened, open=100, high=103, low=99, close=101, volume=10),
                BarData(
                    date=opened + timedelta(minutes=1),
                    open=101,
                    high=103,
                    low=99,
                    close=101,
                ),
            ]
        )
        ticker = SimpleNamespace(
            marketDataType=1, time=None, bid=100, ask=102, last=101
        )
        ib.reqMktData.return_value = ticker
        ib.reqHistoricalDataAsync.return_value = bars
        ib.run.return_value = bars
        gateway.is_connected.side_effect = [True, False]

        def deliver(_):
            assert ticker.marketDataType == 0
            ticker.marketDataType = feed_type
            ticker.time = NOW + timedelta(seconds=feed_type)
            bars.append(
                BarData(
                    date=opened + timedelta(minutes=2),
                    open=101,
                    high=103,
                    low=99,
                    close=101,
                )
            )
            bars.updateEvent.emit(bars, True)

        ib.sleep.side_effect = deliver
        stream_cycle(tmp_path, store, feed, [(AAPL, policy)], 10)

    assert gateway.ensure_connected.call_count == 2
    assert gateway.close.call_count == 2
    assert store.read_rows(
        "SELECT feed FROM equity_quote_observations ORDER BY feed", []
    ) == [("delayed",), ("realtime",)]
    assert store.series(AAPL.id)[0]["bar_count"] == 2


@pytest.mark.integration
def test_scheduled_refresh_and_queue_use_only_selected_intervals(tmp_path):
    from backend.markets.equities.collection import jobs, put_settings, queue
    from backend.markets.equities.sessions import session_dates
    from backend.markets.equities.sync import scheduled_run

    (tmp_path / "config").mkdir()
    (tmp_path / "config/equities.json").write_text('{"scheduled": {}}')
    store = EquityStore(for_root(tmp_path))
    catalog = load_catalog()
    store.register([AAPL])
    put_settings(
        store,
        dict(
            instrument_id=AAPL.id,
            intervals=["1d"],
            enabled=True,
            priority=10,
            stream_quotes=False,
            stream_minutes=False,
        ),
    )
    yesterday = DAY - timedelta(days=1)
    queue(store, AAPL, "1d", yesterday, DAY, NOW)
    queue(store, AAPL, "1m", yesterday, DAY, NOW)
    feed = Ibkr(Mock(), Mock())
    feed.fetch = Mock(
        side_effect=lambda item, ref, series, window, now: [
            sample(midnight(day))
            for day in session_dates(window)
            if regular_hours(item, day)
        ]
    )
    outcome = scheduled_run(tmp_path, store, catalog, {"ibkr": feed}, 1, NOW)
    assert [
        (row["instrument_id"], row["interval"], row["status"]) for row in outcome
    ] == [(AAPL.id, "1d", "ok")]
    assert [
        (call.args[0].id, call.args[2].interval) for call in feed.fetch.call_args_list
    ] == [(AAPL.id, "1d")] * 2
    assert {job["interval"]: job["status"] for job in jobs(store)} == {
        "1d": "scanned",
        "1m": "queued",
    }


def test_market_returns_do_not_span_missing_stock_sessions():
    from backend.markets.equities.market import price_metrics

    metrics = price_metrics(
        AAPL,
        [
            dict(
                date="2026-12-03",
                close=100,
                high=101,
                low=99,
                volume=5,
                provider="ibkr",
            ),
            dict(
                date="2026-12-07",
                close=101,
                high=102,
                low=100,
                volume=None,
                provider="ibkr",
            ),
        ],
    )
    assert metrics["price"] == 101
    assert metrics["volume"] is None
    assert metrics["returns"] == {}
    assert "high_distance" not in metrics


@pytest.mark.integration
def test_market_compares_aligned_stocks_using_independent_price_series(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "backend.markets.equities.market.latest_daily_session", lambda now: DAY
    )
    catalog = load_catalog()
    stock, other, spy = (catalog[key] for key in ("301", "302", "ibkr-756733"))
    store = EquityStore(for_root(tmp_path))
    store.register([stock, other, spy])
    ibkr, fmp = Ibkr(Mock()), Fmp("test-key")

    def append(item, feed, first, last=None):
        series = next(feed.series(item, "1d"))
        rows = [sample(midnight(DAY - timedelta(days=1)), close=first, volume=10)]
        if last is not None:
            rows.append(sample(midnight(DAY), close=last, volume=20))
        store.append(item, item.references[series.provider], series, rows, NOW)

    append(stock, ibkr, 100, 103)
    append(stock, fmp, 102, 101)
    append(other, ibkr, 102)
    append(spy, ibkr, 101, 100)
    status, market = response(tmp_path, "market", {})
    assert status == 200
    assert market["breadth"]["date"] == str(DAY)
    assert market["breadth"]["priced"] == market["breadth"]["comparable"] == 1
    assert market["breadth"]["new_highs"] is None
    assert market["movers"] == dict(gainers=[stock.id], losers=[], active=[stock.id])
    stocks = {row["id"]: row for row in market["instruments"]}
    assert stocks[stock.id]["provider"] == "ibkr"
    assert stocks[stock.id]["returns"]["1D"] == pytest.approx(3)
    assert "1D" not in stocks[other.id]["returns"]
    assert stocks[other.id]["fundamentals"] == {}

    following_session = DAY + timedelta(days=1)
    monkeypatch.setattr(
        "backend.markets.equities.market.latest_daily_session",
        lambda now: following_session,
    )
    _, fallback = response(tmp_path, "market", {})
    assert fallback["breadth"]["expected"] == str(following_session)
    assert fallback["breadth"]["date"] == str(DAY)
    assert fallback["breadth"]["comparable"] == 1
    assert fallback["movers"] == market["movers"]


def test_default_collection_only_includes_configured_daily_benchmarks():
    from backend.markets.equities.catalog import ROOT
    from backend.markets.equities.collection import default_policies, default_settings

    policies = default_policies(ROOT)
    assert {load_catalog()[key].kind for key in policies} == {"etf", "index"}
    assert all(intervals == ["1d"] for intervals in policies.values())
    assert default_settings(ROOT, "301")["enabled"] is False
    assert default_settings(ROOT, "us-abbv")["enabled"] is False


def test_on_demand_limits_fetch_to_missing_requested_sessions():
    from backend.markets.equities.on_demand import missing_windows

    window = Window(date(2026, 12, 4), date(2026, 12, 9))
    assert missing_windows(AAPL, "1d", window, [{"date": "2026-12-07"}], NOW) == [
        Window(date(2026, 12, 8), date(2026, 12, 9)),
        Window(date(2026, 12, 4), date(2026, 12, 5)),
    ]


def test_volatility_counts_exchange_gaps_and_keeps_iv_distinct_from_realized():
    from backend.markets.equities.volatility import analytics, exchange_days

    days = list(exchange_days(date(2026, 9, 1), date(2026, 12, 8)))[-40:]
    iv = [(day, 0.15, 0.30, 0.10, 0.15 + i / 1000) for i, day in enumerate(days)]
    prices = [
        {"date": str(day), "close": 100 + i + (-1) ** i} for i, day in enumerate(days)
    ]
    summary, points = analytics(iv, prices, 5, 6)
    assert summary["iv"] == pytest.approx(18.9)
    assert summary["iv_percentile"] == summary["iv_rank"] == 100
    assert summary["change_5d"] == pytest.approx(0.5)
    assert summary["rv30_count"] == 30
    assert summary["iv_rv"] == pytest.approx(summary["iv"] / summary["rv30"])
    assert summary["vrp"] == pytest.approx(summary["iv"] - summary["rv30"])
    assert len(points) == summary["observations"] == 40
    assert points[0]["iv_rank"] is None
    gap, _ = analytics(iv[:-3] + iv[-2:], prices[:-3] + prices[-2:], 5, 6, full=False)
    assert gap["percentile_count"] == 4 and gap["iv_percentile"] is None
    assert gap["rank_count"] == 5 and gap["iv_rank"] is None
    assert gap["rv20_count"] == 18 and gap["rv20"] is None


@pytest.mark.integration
def test_volatility_collector_resumes_prices_without_repeating_iv(tmp_path):
    from backend.markets.equities.volatility import (
        IV_DATA,
        collect_one,
        history,
        publish,
    )

    store = EquityStore(for_root(tmp_path))
    gateway = Mock()
    gateway.contracts = {}
    gateway.historical_bars.side_effect = [
        ([dict(start=str(DAY), open=0.15, high=0.21, low=0.12, close=0.19)], []),
        ([], [{"code": 162, "message": "no data"}]),
        ([dict(start=str(DAY), open=100, high=103, low=95, close=102)], []),
    ]
    feed = Ibkr(gateway, Mock())
    outcome = collect_one(tmp_path, store, AAPL, feed, NOW)
    assert outcome["iv"]["status"] == "ok" and outcome["price"]["status"] == "empty"
    outcome = collect_one(tmp_path, store, AAPL, feed, NOW)
    assert outcome["price"]["status"] == "ok"
    requests = [call.args[2:] for call in gateway.historical_bars.call_args_list]
    assert requests == [
        ("5 Y", "1 day", IV_DATA),
        ("5 Y", "1 day", "TRADES"),
        ("5 Y", "1 day", "TRADES"),
    ]
    with store.db.read() as con:
        assert history(con, {AAPL.id: AAPL})[AAPL.id] == [(DAY, 0.15, 0.21, 0.12, 0.19)]
    code, body = response(tmp_path, "volatility", {"ids": AAPL.id, "rank": "20"})
    assert code == 200 and body["instruments"][0]["volatility"]["observations"] == 1
    assert body["history"][AAPL.id][0]["iv"] == pytest.approx(19)
    assert publish(tmp_path, store, {AAPL.id: AAPL})
    with patch.object(
        store.db, "read", side_effect=AssertionError("projection should serve")
    ):
        code, projected = response(
            tmp_path, "volatility", {"ids": AAPL.id, "rank": "20"}
        )
    assert code == 200 and projected["history"] == body["history"]

    # A configured-chart publication may omit listings with stored IV.
    assert publish(tmp_path, store, {AAPL.id: AAPL}, configured_only=True)
    code, from_store = response(tmp_path, "volatility", {"ids": AAPL.id, "rank": "20"})
    assert code == 200 and from_store["history"] == body["history"]


@pytest.mark.integration
def test_backfill_worker_stops_when_its_range_is_replaced(tmp_path, monkeypatch):
    from backend.markets.equities.collection import jobs, queue, work_backfill

    store = EquityStore(for_root(tmp_path))
    store.register([AAPL])
    queue(store, AAPL, "1m", DAY - timedelta(days=1), DAY + timedelta(days=1), NOW)
    current = jobs(store, AAPL.id)[0]
    feed = Ibkr(Mock())
    opening, _ = regular_hours(AAPL, DAY)

    def replace_job(*args):
        queue(
            store, AAPL, "1m", DAY, DAY + timedelta(days=2), NOW + timedelta(seconds=1)
        )
        return [sample(opening)]

    feed.fetch = Mock(side_effect=replace_job)
    used, results = work_backfill(
        store, AAPL, current, feed, budget=2, clock=lambda: NOW
    )
    assert (used, len(results)) == (1, 1)
    feed.fetch.assert_called_once()
    replacement = jobs(store, AAPL.id)[0]
    assert replacement["status"] == "queued"
    assert replacement["cursor_date"] == DAY + timedelta(days=2)


def test_capacity_deferral_reports_only_the_current_local_rejections():
    from backend.markets.equities.sync import capacity_deferrals

    window = {
        "status": "unavailable",
        "attempts": [{"deferred": True, "reason": "budget exhausted"}],
    }
    results = [{"status": "unavailable", "windows": [window]}]
    assert capacity_deferrals(results) == ["budget exhausted"]
    window["attempts"].append({"reason": "gateway connectivity lost"})
    assert capacity_deferrals(results) == []

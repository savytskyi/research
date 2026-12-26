from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from pathlib import Path
import sqlite3
from math import log, sqrt

import pytest

from backend.markets.equities.providers import Unavailable
from backend.markets.equities.store import EquityStore
from backend.markets.options.domain import Underlying
from backend.markets.options.volatility.collection import collect_daily, due, run
from backend.markets.options.volatility.history import VolatilityHistory
from backend.markets.options.volatility import import_legacy
from backend.markets.options.volatility.observations import (
    VolatilityObservation,
    VolatilitySeries,
)
from backend.markets.options.volatility.providers import (
    deribit_index,
    interpolated,
    live_option_iv,
)
from backend.markets.options.volatility.service import (
    summarize,
    term_structure,
    window_start,
)
from backend.markets.options.volatility.sessions import Sessions
from backend.markets.options.volatility.universe import Target
from backend.storage import for_root

DAY = timedelta(days=1)
NOW = datetime(2026, 11, 28, 1, tzinfo=UTC)
STOCK = Underlying("stock", "aapl")
CRYPTO = Underlying("crypto", "BTC")
IV = VolatilitySeries(STOCK, "ibkr", "implied", "vendor_iv", "123", 30)


def obs(series, day, value, now=NOW):
    return VolatilityObservation(series, day, now, value)


def test_full_coverage_rank_midpoint_percentile_and_flat_days():
    sessions = Sessions("24/7", "UTC")
    end = sessions.latest(NOW)
    days = sessions.dates(window_start(end, 1), end)
    rows = [obs(IV, d, 0.2) for d in days[:-1]] + [obs(IV, end, 0.3)]
    result = summarize(IV, rows, sessions, NOW, "1M")
    assert result["full_coverage"]
    assert result["rank"] == pytest.approx(100)
    assert result["percentile"] == pytest.approx(100 * (len(days) - 0.5) / len(days))
    assert (result["low"], result["high"]) == (0.2, 0.3)
    flat = summarize(IV, [obs(IV, d, 0.2) for d in days], sessions, NOW, "1M")
    assert flat["status"] == "flat_history"
    assert flat["rank"] is None
    assert flat["percentile"] == 50


def test_partial_history_staleness_and_incompatible_sources():
    sessions = Sessions("XNYS")
    end = sessions.latest(NOW)
    rows = [obs(IV, end - 2 * DAY, 0.17), obs(IV, end, 0.23)]
    partial = summarize(IV, rows, sessions, NOW, "5Y")
    assert partial["status"] == "partial_history"
    assert partial["rank"] is None
    assert partial["shorter_ranking"]["observations"] == 2
    assert partial["shorter_ranking"]["lookback"] is None
    assert partial["shorter_ranking"]["rank"] == pytest.approx(100)
    assert partial["expected_observations"] > 1200
    assert partial["observations"] == 2
    assert partial["first"] == end - 2 * DAY
    future = replace(rows[-1], available_at=NOW + DAY)
    stale = summarize(IV, [rows[0], future], sessions, NOW, "5Y")
    assert stale["status"] == "stale"
    with pytest.raises(ValueError, match="Incompatible"):
        summarize(
            IV,
            [replace(rows[0], series=replace(IV, provider="cboe"))],
            sessions,
            NOW,
            "1M",
        )


def test_rv_nonpositive_missing_and_zero():
    sessions = Sessions("24/7", "UTC")
    end = sessions.latest(NOW)
    rows = [obs(IV, end, 0.20)]
    closes = {end - 2 * DAY: 100, end - DAY: 110, end: 100}
    varied = summarize(IV, rows, sessions, NOW, "1M", closes=closes, rv_returns=2)
    assert varied["realized"]["value"] == pytest.approx(sqrt(2 * 365) * log(1.1))
    assert varied["iv_minus_rv"] == pytest.approx(0.20 - varied["realized"]["value"])
    assert varied["iv_rv_ratio"] == pytest.approx(0.20 / varied["realized"]["value"])
    for value, expected in [
        (None, "gap"),
        (0.0, "non_positive_price"),
        (100, "ok"),
    ]:
        result = summarize(
            IV,
            rows,
            sessions,
            NOW,
            "1M",
            closes={end - 2 * DAY: 100, end - DAY: value, end: 100},
            rv_returns=2,
        )
        assert result["realized"]["status"] == expected
        assert result["iv_rv_ratio"] is None
    assert result["iv_minus_rv"] == 0.20


def test_sessions_holiday_half_day_dst_and_continuous():
    equity = Sessions("XNYS")
    assert equity.bounds(date(2026, 11, 26)) is None
    assert equity.bounds(date(2026, 11, 27))[1].hour == 18
    assert equity.latest(datetime(2026, 11, 27, 18, 29, tzinfo=UTC)) == date(
        2026, 11, 25
    )
    assert equity.latest(datetime(2026, 11, 27, 18, 30, tzinfo=UTC)) == date(
        2026, 11, 27
    )
    assert equity.bounds(date(2026, 6, 1))[1].hour == 20
    continuous = Sessions("24/7", "UTC")
    assert continuous.latest(datetime(2026, 12, 13, 1, tzinfo=UTC)) == date(
        2026, 12, 12
    )
    futures = Sessions("XNYS", capture_start=time(14), capture_end=time(15))
    assert futures.capture_bounds(date(2026, 11, 27))[0].hour == 17


def test_interpolated_future_tenors_use_bracketing_and_distinguish_methods():
    target = Target(
        Underlying("future", "CL"), Sessions("24/7", "UTC"), ("ibkr_future",)
    )
    day = target.sessions.latest(NOW)
    rows = interpolated(
        target,
        [(15, 0.30), (52, 0.40)],
        day=day,
        observed=NOW,
        collected=NOW,
        available=NOW,
        method="black76",
        reference="CL",
        provenance={"run": 1},
    )
    assert [row.series.tenor_days for row in rows] == [30, 45]
    assert rows[0].close == pytest.approx(
        ((0.3**2 * 15 + (0.4**2 * 52 - 0.3**2 * 15) * 15 / 37) / 30) ** 0.5
    )
    distinct = replace(rows[1], series=replace(rows[1].series, method="ibkr"))
    delayed = replace(rows[1], observed_at=NOW - timedelta(hours=1))
    groups = term_structure([*rows, distinct, delayed], session=day, as_of=NOW)
    assert sorted(map(len, groups)) == [1, 2]


def test_bid_ask_iv_requires_live_two_sided_near_money_quotes():
    quote = dict(
        bid=10,
        ask=12,
        marketDataType=1,
        bidGreeks={"impliedVol": 0.25},
        askGreeks={"impliedVol": 0.27},
    )
    assert live_option_iv(quote) == pytest.approx(0.26)
    assert live_option_iv(dict(quote, marketDataType=3)) is None
    assert live_option_iv(dict(quote, ask=20)) is None
    assert live_option_iv(dict(quote, bidGreeks={})) is None


def test_provider_fallback_preserves_partial_primary_and_ignores_wrong_identity():
    class Sink:
        def append(self, rows, *, skip_unchanged):
            self.rows = rows
            return len(rows)

    sink = Sink()
    sessions = Sessions("24/7", "UTC")
    end = sessions.latest(NOW)
    target = Target(STOCK, sessions, ("ibkr", "unavailable", "fallback"))
    alternate = replace(IV, provider="other", method="different")
    wrong = replace(IV, underlying=CRYPTO)
    requested = []

    def fail(*args):
        raise Unavailable("feed offline")

    def fallback(target, start, end, now):
        requested.append((start, end))
        return [obs(alternate, end, 0.27), obs(wrong, end, 0.9)]

    result = collect_daily(
        sink,
        target,
        {
            "ibkr": lambda *_: [obs(IV, end - DAY, 0.22)],
            "unavailable": fail,
            "fallback": fallback,
        },
        end - DAY,
        end,
        NOW,
    )
    assert result["source"] == "fallback"
    assert result["attempts"]["unavailable"] == "feed offline"
    assert not result["missing"]
    assert requested == [(end, end)]
    assert [r.series for r in sink.rows] == [IV, alternate]


def test_deribit_uses_only_completed_daily_candles_and_pages():
    class Client:
        pages = 0

        def get(self, name, **arg):
            self.pages += 1
            start = arg["start_timestamp"]
            day_ms = 86_400_000
            result = [30, 32, 29, 31]
            if self.pages == 1:
                return dict(
                    data=[[start + day_ms, *result], [start + day_ms * 2, *result]],
                    continuation=start + day_ms - 1,
                )
            return dict(data=[[start, *result]])

    client = Client()
    target = Target(CRYPTO, Sessions("24/7", "UTC"), ("deribit",))
    end = target.sessions.latest(NOW)
    rows = deribit_index(client, target, end - DAY, end, NOW)
    assert len(rows) == client.pages == 2
    assert all(r.close == 0.31 and r.high == 0.32 for r in rows)


def test_broker_deferral_is_due_before_provider_retry():
    target = Target(STOCK, Sessions("XNYS"), ("ibkr_daily",))
    day = target.sessions.latest(NOW)
    prior = dict(
        checked_at=NOW.isoformat(),
        attempted_session=str(day),
        missing=[str(day)],
        deferred=True,
    )
    then = NOW + timedelta(minutes=15)
    assert due(target, prior, day, then)
    assert not due(target, {**prior, "deferred": False}, day, then)


@pytest.mark.integration
def test_collection_retries_idempotently_and_tracks_health(tmp_path):
    storage = for_root(tmp_path)
    history = VolatilityHistory(storage)
    target = Target(CRYPTO, Sessions("24/7", "UTC"), ("fake",))
    series = replace(IV, underlying=CRYPTO)

    attempts = []

    def fetch(target, start, end, now):
        attempts.append((start, end))
        if len(attempts) == 1:
            raise Unavailable("outage")
        return [
            obs(series, day, 0.23, now)
            for day in target.sessions.dates(start, end)
            if len(attempts) > 2 or day != end - DAY
        ]

    def tick(now):
        return run(
            tmp_path,
            history,
            EquityStore(storage),
            {target.key: target},
            {},
            {"fake": fetch},
            now,
        )

    first = tick(NOW)
    assert first["status"] == "unavailable"
    assert first["instruments"][target.key]["status"] == "unavailable"
    assert tick(NOW + timedelta(minutes=15))["status"] == "unavailable"
    assert tick(NOW + timedelta(hours=1))["status"] == "ok"
    assert tick(NOW + timedelta(hours=2))["instruments"][target.key]["written"] == 1
    tick(NOW + timedelta(hours=3))
    day = target.sessions.latest(NOW)
    assert (
        len(
            history.volatility_history(
                series, start=day, end=day, as_of=NOW + timedelta(hours=2)
            )
        )
        == 1
    )
    assert len(attempts) == 3
    assert attempts[-1] == (day - DAY, day - DAY)


@pytest.mark.integration
def test_collection_reports_native_backfill_when_no_broker_work_runs(tmp_path):
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.providers import bar
    from backend.markets.equities.volatility import write_iv

    storage = for_root(tmp_path)
    equity = EquityStore(storage)
    item = load_catalog()["301"]
    target = Target(item.option_underlying, Sessions("XNYS"), ("ibkr_daily",), item)
    day = target.sessions.latest(NOW)
    sessions = target.sessions.dates(day - 10 * DAY, day)
    write_iv(
        equity,
        item,
        [
            bar(datetime.combine(d, datetime.min.time(), UTC), (0.25,) * 4, None)
            for d in sessions
        ],
        NOW,
    )
    summary = run(
        tmp_path,
        VolatilityHistory(storage),
        equity,
        {target.key: target},
        {},
        {},
        NOW,
        seconds=0,
    )
    assert summary["status"] == "ok"
    assert summary["instruments"][target.key]["through"] == day
    assert summary["instruments"][target.key]["missing"] == []


@pytest.mark.integration
def test_scanner_cboe_boris_import_and_replay(tmp_path):
    scanner = tmp_path / "scanner.csv"
    scanner.write_text(
        "date,timestamp,symbol,secType,exchange,conId,actual_local_symbol,expiry,"
        "asset_class,IV30,IV45,IV60,IV_source,IBKR_HV30,status\n"
        "2026-11-25,2026-11-25T18:00:00+00:00,CL,FUT,NYMEX,10,CLF7,20261225,"
        "energy,35,33,30,FOP_50DELTA_VARIANCE_INTERPOLATED,25,OK\n"
        "2026-11-25,2026-11-25T18:00:00+00:00,SPY,STK,SMART,20,SPY,,"
        "etf,,,,,20,NO_IV_DATA\n"
    )
    cache = tmp_path / "VIX.csv"
    cache.write_text("date,iv\n2026-11-25,22\n")
    boris = tmp_path / "volatility.db"
    with sqlite3.connect(boris) as con:
        con.execute(
            "CREATE TABLE volatility (id, symbol, expiration, strike, put_iv, call_iv, iv, created_at)"
        )
        con.execute(
            "INSERT INTO volatility VALUES (1, 'AAPL', '20261218', 120, .25, .26, .255, '2026-11-25 16:00:00')"
        )
    history = VolatilityHistory(for_root(tmp_path / "project"))

    def migrate(at, dry_run=False):
        return import_legacy.run(
            history,
            [
                partial(import_legacy.scanner, scanner, {}, at, {"SPY"}),
                partial(import_legacy.cboe, cboe_dir, at),
                partial(import_legacy.boris, boris, {"AAPL": STOCK}, at),
            ],
            dry_run=dry_run,
        )

    # Keep unrelated input files out of the Cboe directory.
    cboe_dir = tmp_path / "iv"
    cboe_dir.mkdir()
    cache.rename(cboe_dir / cache.name)
    assert migrate(NOW, dry_run=True)["observations"] == 7
    assert not history.db.path.exists()
    assert migrate(NOW)["inserted"] == 7
    assert migrate(NOW + DAY)["inserted"] == 0
    assert len(history.series(Underlying("future", "CL"))) == 4
    [series] = history.series(STOCK)
    day = date(2026, 11, 25)
    assert not history.volatility_history(series, start=day, end=day, as_of=NOW - DAY)
    [point] = history.volatility_history(series, start=day, end=day, as_of=NOW)
    assert point.observed_at is None and point.collected_at == NOW
    assert point.close == 0.255 and "created_at_original" in point.provenance


@pytest.mark.integration
def test_boris_fixed_tenor_uses_verified_brackets_and_record_mappings(tmp_path):
    path = tmp_path / "boris.db"
    with sqlite3.connect(path) as con:
        con.execute(
            "CREATE TABLE volatility (id, symbol, expiration, strike, put_iv, call_iv, iv, created_at)"
        )
        con.executemany(
            "INSERT INTO volatility VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "ABC", "20261224", 100, 0.2, 0.2, 0.2, "2026-11-25 16:00:00"),
                (2, "ABC", "20261228", 100, 0.3, 0.3, 0.3, "2026-11-25 16:00:02"),
                (3, "ABC", "20261228", 100, 0.8, 0.8, 0.8, "2026-11-25 18:00:00"),
            ],
        )
    history = VolatilityHistory(for_root(tmp_path / "project"))
    reader = partial(
        import_legacy.boris,
        path,
        {"ABC:1": STOCK, "ABC:2": STOCK},
        NOW,
        constant_30d=True,
    )
    stats = import_legacy.run(history, [reader])
    assert stats["unmapped_boris_rows"] == 1
    assert stats["inserted"] == 3
    assert stats["boris_30d_observations"] == 1
    series = next(row for row in history.series(STOCK) if row.tenor_days == 30)
    day = date(2026, 11, 25)
    assert not history.volatility_history(series, start=day, end=day, as_of=NOW - DAY)
    [point] = history.volatility_history(series, start=day, end=day, as_of=NOW)
    assert 0.2 < point.close < 0.3
    assert '"record_id": 1' in point.provenance and '"record_id": 2' in point.provenance


def test_scheduler_source_registered_with_same_job_and_lane():
    from backend.common.job_module import job_module
    from backend.orchestration.schedule import interval_next
    from backend.orchestration.tiers import LANES, LANE_STAGES
    import json

    catalog = Path(__file__).resolve().parents[1] / "config/data_sources.json"
    sources = json.loads(catalog.read_text())["sources"]
    config = next(
        source for source in sources if source["id"] == "historical_volatility"
    )
    assert LANES[config["lane"]] == "fast"
    assert LANE_STAGES[config["lane"]] == tuple(config["stages"])
    assert (
        job_module(config["stages"][0])
        == "backend.markets.options.volatility.scheduled"
    )

    opening = datetime(2026, 12, 16, 5, tzinfo=UTC)
    first = interval_next(config["schedule"], opening)
    second = interval_next(config["schedule"], first)
    assert first == opening + timedelta(minutes=2)
    assert second - first == timedelta(minutes=12)


@pytest.mark.integration
def test_collection_flags_each_target_and_keeps_progress_after_interruption(tmp_path):
    import json

    storage = for_root(tmp_path)
    history = VolatilityHistory(storage)
    crypto = Target(CRYPTO, Sessions("24/7", "UTC"), ("ok",))
    broken = Target(Underlying("crypto", "ETH"), Sessions("24/7", "UTC"), ("eth",))
    future = Target(
        Underlying("future", "CL"),
        Sessions("XNYS", capture_start=time(14), capture_end=time(15)),
        ("ibkr_future",),
    )
    series = replace(IV, underlying=CRYPTO)

    def ok(target, start, end, now):
        return [obs(series, day, 0.2, now) for day in target.sessions.dates(start, end)]

    def boom(target, start, end, now):
        raise RuntimeError("step killed")

    def eth(target, start, end, now):
        eth_series = replace(series, underlying=target.underlying)
        return [obs(eth_series, d, 0.2, now) for d in target.sessions.dates(start, end)]

    targets = {t.key: t for t in (crypto, broken, future)}
    summary = run(
        tmp_path,
        history,
        EquityStore(storage),
        targets,
        {},
        {"ok": ok, "eth": eth},
        NOW,
    )
    # A live-only futures target outside its window must not mark other targets.
    assert summary["instruments"][future.key]["capture_closed"]
    assert "capture_closed" not in summary["instruments"][crypto.key]

    targets = {t.key: t for t in (crypto, broken)}
    later = NOW + DAY
    with pytest.raises(RuntimeError):
        run(
            tmp_path,
            history,
            EquityStore(storage),
            targets,
            {},
            {"ok": ok, "eth": boom},
            later,
        )
    saved = json.loads((tmp_path / "state/historical_volatility.json").read_text())
    assert saved["instruments"][crypto.key]["checked_at"] == later.isoformat()
    assert saved["checked_at"] == summary["checked_at"]


def test_futures_capture_waits_for_market_data_lines_once_per_run(monkeypatch):
    from contextlib import contextmanager

    from backend.markets.equities.broker import BrokerDeferred
    from backend.markets.options.market_data_lock import Hold
    from backend.markets.options.volatility import futures_daily

    waits = []

    @contextmanager
    def held(root, job, wait_seconds=0.0):
        waits.append(wait_seconds)
        yield Hold(False, wait_seconds, {"job": "futures curves", "pid": 1})

    class Feed:
        def request(self, key):
            raise AssertionError("budget reserved before the lines were held")

    monkeypatch.setattr(futures_daily, "hold", held)
    target = Target(
        Underlying("future", "CL"),
        Sessions("24/7", "UTC", capture_start=time(0), capture_end=time(23, 59)),
        ("ibkr_future",),
        spec={"symbol": "CL", "multiplier": 1000},
    )
    day = target.sessions.latest(NOW)
    now = datetime.combine(day, time(12), UTC)
    feed = Feed()
    for _ in range(2):
        with pytest.raises(BrokerDeferred, match="futures curves"):
            futures_daily.futures_snapshot(Path("."), feed, target, day, now)
    assert waits == [futures_daily.LINES_WAIT_SECONDS, 0]


@pytest.mark.integration
def test_collection_stops_cleanly_when_storage_is_saturated(tmp_path):
    from backend.storage.locks import LockTimeout

    storage = for_root(tmp_path)
    target = Target(CRYPTO, Sessions("24/7", "UTC"), ("busy",))

    def busy(target, start, end, now):
        raise LockTimeout("timed out waiting for a free light connection slot")

    summary = run(
        tmp_path,
        VolatilityHistory(storage),
        EquityStore(storage),
        {target.key: target},
        {},
        {"busy": busy},
        NOW,
    )
    assert summary["storage_busy"] and summary["stale"] == [target.key]
    assert "checked_at" not in summary["instruments"][target.key]


def test_broker_budget_ignores_lines_held_by_the_same_process(tmp_path):
    import json
    import os

    from backend.markets.equities.broker import broker_busy
    from backend.markets.options.market_data_lock import LOCK

    path = tmp_path / LOCK
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"job": "equity options", "pid": os.getpid()}))
    assert broker_busy(tmp_path) is None
    path.write_text(json.dumps({"job": "futures curves", "pid": os.getppid()}))
    assert "futures curves" in broker_busy(tmp_path)


def test_scheduled_futures_have_verified_option_expiry_cutoffs():
    from backend.markets.options.expiration import futures_expiration

    for product, series, expiry, cutoff in (
        ("LE", "LE", "20270205", "14:00"),
        ("MGC", "OMG", "20261228", "13:30"),
        ("ZN", "OZN", "20270122", "17:00"),
        ("ES", "EW3", "20270115", "16:00"),
        ("NQ", "QN3", "20270115", "16:00"),
    ):
        result = futures_expiration(product, series, expiry)
        assert result is not None
        assert result.last_trade.strftime("%H:%M") == cutoff
        assert futures_expiration(product, "unknown", expiry) is None


def test_supplemental_index_futures_request_only_two_nearby_qualifications(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from backend.markets.options.volatility import futures_daily

    chain = SimpleNamespace(
        exchange="CME",
        tradingClass="EW3",
        multiplier="50",
        expirations={"20261218", "20270108", "20270115", "20270205"},
        strikes={99, 100, 101, 105},
    )
    underlying = SimpleNamespace(con_id=1)
    gateway = SimpleNamespace(contracts={1: underlying}, _request=lambda *_: [chain])
    requests = []

    def qualify(_gateway, _underlying, templates, *, security_type):
        assert security_type == "FOP"
        requests.extend(templates)
        return [], 0

    monkeypatch.setattr(futures_daily, "qualify_listed_options", qualify)
    futures_daily.supplemental_options(
        gateway,
        dict(symbol="ES", exchange="CME", currency="USD", multiplier=50),
        underlying,
        100,
        datetime(2026, 12, 15, 17, tzinfo=UTC),
        {"EW3"},
    )
    assert len(requests) == 12
    assert {row.lastTradeDateOrContractMonth for row in requests} == {
        "20270108",
        "20270115",
    }
    assert {row.right for row in requests} == {"C", "P"}


def test_futures_native_iv_keeps_an_explicit_fallback_delivery():
    import json
    from types import SimpleNamespace

    from backend.markets.options.volatility.futures_daily import native_futures_iv

    target = SimpleNamespace(
        underlying=Underlying("future", "MGC"), spec={"symbol": "MGC"}
    )
    futures = [
        SimpleNamespace(con_id=1, local_symbol="MGCZ6"),
        SimpleNamespace(con_id=2, local_symbol="MGCG7"),
        SimpleNamespace(con_id=3, local_symbol="MGCJ7"),
    ]
    seen = datetime(2026, 12, 15, 17, tzinfo=UTC)
    rows = {
        1: SimpleNamespace(
            raw={"marketDataType": 3, "impliedVolatility": 0.21}, captured_at=seen
        ),
        2: SimpleNamespace(
            raw={"marketDataType": 1, "impliedVolatility": 0.26}, captured_at=seen
        ),
        3: SimpleNamespace(
            raw={"marketDataType": 1, "impliedVolatility": 0.31}, captured_at=seen
        ),
    }
    value = native_futures_iv(target, futures, rows, seen.date())
    assert value.close == 0.26
    assert value.series.reference == "MGC:nearest_quoted_min7d"
    assert json.loads(value.provenance) == {
        "con_id": 2,
        "contract": "MGCG7",
        "front_con_id": 1,
    }
    rows[1].raw["marketDataType"] = 1
    assert (
        native_futures_iv(target, futures, rows, seen.date()).series.reference
        == "MGC:front_min7d"
    )


def test_scheduled_collection_preserves_broker_retry_order_through_closure(
    tmp_path, monkeypatch
):
    from backend.common.common import atomic_write_json
    from backend.markets.options.volatility import collection

    start = datetime(2026, 12, 16, 4, 55, tzinfo=UTC)
    atomic_write_json(
        dict(
            timezone="Europe/Ljubljana",
            start="06:00",
            end="20:00",
            weekdays=list(range(5)),
        ),
        tmp_path / "config/ibkr_availability.local.json",
    )
    sessions = Sessions("XNYS")
    expected = sessions.latest(start)
    repair = Target(Underlying("index", "repair"), sessions, ("ibkr_index",))
    stale = Target(Underlying("index", "stale"), sessions, ("ibkr_index",))
    mixed = Target(
        Underlying("index", "mixed"), sessions, ("ibkr_index", "yahoo_index")
    )
    targets = {target.key: target for target in (repair, stale, mixed)}
    prior = dict(
        attempted_session=str(expected),
        checked_at=(start - timedelta(hours=2)).isoformat(),
        missing=[str(expected - DAY)],
    )
    atomic_write_json(
        dict(
            instruments={
                repair.key: {**prior, "through": str(expected), "source": "ibkr_index"},
                stale.key: {
                    **prior,
                    "checked_at": (start - timedelta(hours=1)).isoformat(),
                },
                mixed.key: {**prior, "attempts": {"ibkr_index": "earlier timeout"}},
            }
        ),
        tmp_path / collection.STATE,
    )
    attempted = []

    def fetch(source):
        def read(target, *args):
            attempted.append((target.key, source))
            return []

        return read

    class History:
        def scheduled_coverage(self, *args, **kwargs):
            return {}

        def append(self, rows, **kwargs):
            return len(rows)

    monkeypatch.setattr(collection, "reconcile_coverage", lambda *args: None)
    adapters = {source: fetch(source) for source in ("ibkr_index", "yahoo_index")}
    closed = run(tmp_path, History(), None, targets, {}, adapters, start)
    assert closed["broker_expected_offline"]
    assert (
        closed["instruments"][stale.key]["checked_at"]
        == (start - timedelta(hours=1)).isoformat()
    )
    assert attempted == [(mixed.key, "yahoo_index")]
    assert closed["instruments"][mixed.key]["attempts"] == {
        "ibkr_index": "earlier timeout",
        "yahoo_index": "0 sessions",
    }

    attempted.clear()
    opened = run(
        tmp_path, History(), None, targets, {}, adapters, start + timedelta(minutes=15)
    )
    assert not opened["broker_expected_offline"]
    assert attempted == [
        (stale.key, "ibkr_index"),
        (mixed.key, "ibkr_index"),
        (mixed.key, "yahoo_index"),
    ]


@pytest.mark.integration
def test_scheduled_native_iv_spends_one_request_per_listing_after_contention(tmp_path):
    from backend.markets.equities.broker import BrokerDeferred
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.providers import bar
    from backend.markets.equities.volatility import IV_DATA

    storage = for_root(tmp_path)
    catalog = load_catalog()
    equity = EquityStore(storage)
    history = VolatilityHistory(storage)
    sessions = Sessions("XNYS")
    targets = {}
    for key in ("301", "303"):
        item = catalog[key]
        target = Target(item.option_underlying, sessions, ("ibkr_daily",), item)
        targets[target.key] = target
    day = sessions.latest(NOW)
    requests = []

    class Feed:
        blocked = False
        busy = True

        def history(self, item, ref, window, now, *, what, duration):
            assert what == IV_DATA and duration is None
            assert window.end == day + DAY
            assert window.start == sessions.dates(day - 10 * DAY, day)[0]
            requests.append(item.id)
            if self.busy:
                raise BrokerDeferred("higher priority job")
            at = datetime.combine(day, time(), UTC)
            return [bar(at, (0.25,) * 4, None)]

    feed = Feed()
    deferred = run(tmp_path, history, equity, targets, {"ibkr": feed}, {}, NOW)
    assert len(requests) == 1
    assert len(deferred["stale"]) == 2
    assert deferred["collection"]["deferrals"]["higher priority job"] == 1

    feed.busy = False
    current = run(
        tmp_path,
        history,
        equity,
        targets,
        {"ibkr": feed},
        {},
        NOW + timedelta(minutes=15),
    )
    assert requests == ["303", "303", "301"]
    assert current["stale"] == []
    assert set(current["collection"]["newly_current"]) == targets.keys()
    later = run(
        tmp_path, history, equity, targets, {"ibkr": feed}, {}, NOW + timedelta(hours=2)
    )
    assert later["stale"] == []
    assert len(requests) == 3


def test_cl_archive_requires_paired_live_quotes_and_a_strict_bracket():
    from contextlib import contextmanager
    from backend.markets.options.volatility.providers import archived_cl_quotes

    now = datetime(2026, 12, 16, 8, tzinfo=UTC)
    captured = datetime(2026, 12, 15, 18, 46, tzinfo=UTC)
    day = captured.date()
    target = Target(
        Underlying("future", "CL"),
        Sessions("cme_energy", capture_start=time(13, 30), capture_end=time(14, 20)),
        ("options_archive",),
        spec={"exchange": "NYMEX", "multiplier": 1000},
    )
    rows = []

    class Database:
        @contextmanager
        def read(self):
            yield self

        def execute(self, query, params):
            assert params == [[day], now, "NYMEX", 1000]
            return self

        def fetchall(self):
            return rows

    def add(expiry, series, right, observed=captured, bid_iv=0.25, ask_iv=0.27):
        rows.append(
            (
                1,
                day,
                captured,
                expiry,
                series,
                1,
                100,
                observed,
                123,
                100,
                right,
                2,
                1,
                1.05,
                bid_iv,
                ask_iv,
            )
        )

    for side in ("C", "P"):
        add("20270114", "LO", side)
        add("20270108", "LO2", side, bid_iv=0.5, ask_iv=0.4)
    assert archived_cl_quotes(Database(), target, [day], now) == []
    add("20270108", "LO2", "C")
    assert archived_cl_quotes(Database(), target, [day], now) == []
    add("20270108", "LO2", "P")
    result = archived_cl_quotes(Database(), target, [day], now)
    assert len(result) == 1
    assert result[0].series.tenor_days == 30
    assert result[0].close == pytest.approx(0.26)
    assert result[0].available_at == now and result[0].observed_at == captured


def test_chart_timeout_leaves_coverage_and_pending_refresh_intact(
    tmp_path, monkeypatch
):
    from backend.common.common import atomic_write_json, read_json
    from backend.markets.options.volatility import scheduled

    path = tmp_path / scheduled.collection.STATE
    report = {
        "chart_refresh_pending": True,
        "storage_busy": False,
        "collection": {"current_before": 222},
    }
    atomic_write_json(report, path)
    calls = []

    def too_slow(command, *, timeout):
        calls.append(command)
        assert 0 < timeout <= scheduled.STAGE_WORK_SECONDS
        raise scheduled.subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(scheduled.subprocess, "run", too_slow)
    scheduled.refresh_charts(tmp_path, report, scheduled.monotonic() + 10)
    assert len(calls) == 1
    assert read_json(path, None) == report
    assert report["chart_refresh_pending"]


@pytest.mark.integration
def test_ceased_index_remains_visible_without_requesting_unpublished_sessions(tmp_path):
    now = datetime(2026, 12, 16, 8, tzinfo=UTC)
    cessation = {"effective_session": "2026-12-07", "notice": "publisher-reference"}
    target = Target(
        Underlying("index", "vxief"),
        Sessions("XNYS"),
        ("ibkr_index",),
        spec={"publisher_cessation": cessation},
    )
    storage = for_root(tmp_path)
    history = VolatilityHistory(storage)
    series = VolatilitySeries(
        target.underlying, "ibkr", "volatility_index", "cboe_published_index", "ref", 30
    )
    last = date(2026, 12, 4)
    history.append([obs(series, last, 0.1, datetime.combine(last, time(22), UTC))])
    report = run(
        tmp_path, history, EquityStore(storage), {target.key: target}, {}, {}, now
    )
    row = report["instruments"][target.key]
    assert report["stale"] == [] and report["collection"]["attempted"] == 0
    assert report["status"] == "ok" and report["data_through"] is None
    assert row["through"] == last
    assert row["status"] == "retired"
    assert row["expected"] is None and row["next_due_at"] is None
    assert row["missing"] == []
    assert row["publication_ceased"] == cessation
    assert due(target, {}, last, datetime(2026, 12, 4, 22, tzinfo=UTC))


@pytest.mark.integration
def test_archived_quotes_require_timely_pair_and_frozen_terms(tmp_path):
    from backend.markets.options.store import OptionsStore
    from backend.markets.options.volatility.providers import archived_cl_quotes
    from tests.test_options_portfolio import fut, opt

    store = OptionsStore(root=tmp_path)
    at = datetime(2026, 12, 15, 18, 46, tzinfo=UTC)
    stamp = at.isoformat()
    start = (at - timedelta(minutes=15)).isoformat()
    target = Target(
        Underlying("future", "CL"),
        Sessions("cme_energy", capture_start=time(13, 30), capture_end=time(14, 20)),
        ("options_archive",),
        spec={"exchange": "NYMEX", "multiplier": 1000},
    )
    store.upsert_futures([fut(1, "CL", "CLG7", "202702", "20270120", 1000)], start)
    run = store.start_run("CL", "NYMEX", start, "2026-12-15", {}, "live", 1)
    quote = store.insert_underlying_quote(
        run, 1, stamp, dict(market_data_type=1, bid=99, ask=101), {}
    )
    groups = {}
    for i, (expiry, series) in enumerate([("20270114", "LO"), ("20270108", "LO2")]):
        pair = [
            opt(10 + 2 * i + j, 1, "CL", series, expiry, 100, side, 1000)
            for j, side in enumerate("CP")
        ]
        groups[pair[0].expiry_key] = pair
    ids, _ = store.upsert_option_contracts(groups, {}, start)
    store.save_observations(
        [
            dict(
                run_id=run,
                option_contract_id=cid,
                underlying_con_id=1,
                underlying_quote_id=quote,
                captured_at=stamp,
                last_tick_at=stamp,
                trading_date="2026-12-15",
                market_data_type=1,
                bid=1,
                ask=1.05,
                bid_iv=0.25,
                ask_iv=0.27,
                status="partial",
                attempts=1,
                raw="{}",
            )
            for cid in ids.values()
        ]
    )
    store.update_run(run, status="ok", finished_at=stamp)

    def history(cutoff):
        return archived_cl_quotes(store, target, [at.date()], cutoff)

    assert history(at - timedelta(microseconds=1)) == []
    assert history(at)[0].close == pytest.approx(0.26)
    with store.write() as db:
        db.execute("UPDATE option_contracts SET multiplier=100, exchange='OTHER'")
    assert history(at)[0].close == pytest.approx(0.26)
    with store.write() as db:
        db.execute(
            "UPDATE option_observations SET last_tick_at=? WHERE option_contract_id=?",
            [start, ids[10]],
        )
    assert history(at) == []
    store.close()

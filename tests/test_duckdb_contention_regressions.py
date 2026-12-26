"""Focused regressions for DuckDB contention, WAL replay/checkpointing, and slot admission."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend import storage
from backend.common.paths import CHECKOUT
from backend.analytics.assessment import gas_fundamentals
from backend.analytics.events.reactions.bars import BarCache, iso
from backend.analytics.events.reactions.store import compute_all
from backend.analytics.events.store import EventStore
from backend.analytics.market_signals import config as ms_config
from backend.analytics.market_signals.engine import Engine
from backend.analytics.market_signals.store import SignalStore
from backend.markets.crypto import live as crypto_live
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.options.models import FutureContract
from backend.orchestration import runner
from backend.orchestration.tiers import TIERS, focus, lane_tier


@pytest.mark.integration
def test_heavy_write_opens_with_heavy_memory_and_checkpoints_large_db_on_slot_exit(
    tmp_path, monkeypatch
):
    st = storage.for_root(
        tmp_path / "app",
        overrides={
            "memory_budget": 1024 * 2**20,
            "heavy_slots": 1,
            "light_slots": 2,
            "handover_checkpoint_bytes": 64 * 10**6,
            "checkpoint_bytes": 64 * 10**6,
        },
    )
    db = st.database("fundamentals")
    st.migrate_all()
    st.release()
    opened_limits = []
    real_open = db._open_duckdb

    def spy_open(read_only, path, *, heavy=False):
        con = real_open(read_only, path, heavy=heavy)
        if not read_only:
            opened_limits.append(
                (
                    heavy,
                    con.execute("SELECT current_setting('memory_limit')").fetchone()[0],
                )
            )
        return con

    monkeypatch.setattr(db, "_open_duckdb", spy_open)
    # Pretend the database file is larger than light_memory (like 8.3 GB fundamentals.duckdb).
    monkeypatch.setattr(db, "_db_bytes", lambda: st.settings.light_memory * 2)

    with st.write("fundamentals", heavy=True) as con:
        con.execute("CREATE TABLE t (k BIGINT, v VARCHAR)")
        con.execute("INSERT INTO t VALUES (1, 'a'), (2, 'b')")

    assert opened_limits and opened_limits[0][0] is True
    assert "512" in opened_limits[0][1]
    # Exiting the heavy slot must fold the WAL so subsequent light readers see 0 WAL bytes.
    assert db.wal_bytes() == 0
    with st.read("fundamentals") as con:
        assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 2


@pytest.mark.integration
def test_slow_wal_replay_checkpoints_small_db_on_lease_close(tmp_path, monkeypatch):
    st = storage.for_root(
        tmp_path / "app",
        overrides={
            "handover_checkpoint_bytes": 8 * 10**6,
            "checkpoint_bytes": 64 * 10**6,
            "slow_ms": 2000.0,
        },
    )
    db = st.database("hyperliquid")
    with st.write("hyperliquid") as con:
        con.execute("CREATE TABLE ticks (k BIGINT, v VARCHAR)")
        con.execute("INSERT INTO ticks VALUES (1, 'init')")
    st.release()
    assert db.wal_bytes() > 0  # fast small write keeps WAL

    # Simulate a slow WAL replay on next open (>= slow_ms / 2).
    with st.write("hyperliquid") as con:
        con.execute("INSERT INTO ticks VALUES (2, 'next')")
    assert db._lease is not None
    db._lease.open_ms = 1500.0
    st.release()

    assert db.wal_bytes() == 0
    with st.read("hyperliquid") as con:
        assert con.execute("SELECT count(*) FROM ticks").fetchone()[0] == 2


@pytest.mark.integration
def test_compute_all_batches_reads_and_skips_unchanged_writes(tmp_path, monkeypatch):
    cfg = {
        "bars_db": "data/event_reactions/bars.sqlite3",
        "bars": {
            "intraday_size": "1 min",
            "daily_size": "1 day",
            "what_to_show": "TRADES",
            "history_limit_days": 720,
            "settle_delay_minutes": 30,
        },
        "products": {
            "CL": {
                "symbol": "CL",
                "exchange": "NYMEX",
                "currency": "USD",
                "trading_class": "CL",
                "front_offset_months": [1, 2],
                "last_trade_time": "14:30",
            },
            "HO": {
                "symbol": "HO",
                "exchange": "NYMEX",
                "currency": "USD",
                "trading_class": "HO",
                "last_trade_time": "14:30",
            },
            "RB": {
                "symbol": "RB",
                "exchange": "NYMEX",
                "currency": "USD",
                "trading_class": "RB",
                "last_trade_time": "14:30",
            },
        },
        "reaction": {
            "anchor": ["released_at", "scheduled_at"],
            "max_pre_staleness_minutes": 5,
            "max_post_staleness_minutes": 5,
            "settlement_time": "14:30",
            "timing_window_minutes": 2,
            "timing_min_volume_ratio": 1.5,
        },
        "events": {"eia_wpsr": {"enabled": True}},
    }
    store = EventStore(tmp_path / "data/events/events.sqlite3")
    cache = BarCache(tmp_path / "data/event_reactions/bars.sqlite3")
    now = datetime(2026, 6, 10, 16, 0, tzinfo=timezone.utc)
    try:
        with store.db:
            for idx in range(4):
                rel = datetime(2026, 5, 6 + idx * 7, 14, 30, tzinfo=timezone.utc)
                ref = (rel - timedelta(days=5)).date().isoformat()
                store.db.execute(
                    "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"eia_wpsr:{ref}",
                        "eia_wpsr",
                        f"WPSR {ref}",
                        ref,
                        iso(rel),
                        "rule",
                        iso(rel),
                        "schedule_confirmed",
                        iso(rel),
                        "EIA",
                        "released",
                        iso(now),
                        iso(now),
                    ),
                )
        cache.upsert_contracts(
            "CL",
            [
                FutureContract(
                    con_id=101,
                    symbol="CL",
                    local_symbol="CLN6",
                    exchange="NYMEX",
                    currency="USD",
                    contract_month="202607",
                    last_trade_date="20260622",
                    multiplier=1000.0,
                    trading_class="CL",
                    real_expiration_date="20260622",
                    last_trade_time="14:30",
                    time_zone="America/New_York",
                ),
                FutureContract(
                    con_id=102,
                    symbol="CL",
                    local_symbol="CLQ6",
                    exchange="NYMEX",
                    currency="USD",
                    contract_month="202608",
                    last_trade_date="20260720",
                    multiplier=1000.0,
                    trading_class="CL",
                    real_expiration_date="20260720",
                    last_trade_time="14:30",
                    time_zone="America/New_York",
                ),
            ],
            now,
        )

        db = storage.for_root(tmp_path).database("fundamentals")
        writes = []
        real_write = db.write

        def spy_write(*args, **kwargs):
            writes.append(1)
            return real_write(*args, **kwargs)

        monkeypatch.setattr(db, "write", spy_write)

        # First run: all 4 events * 5 instruments written in a single batched transaction.
        counts1 = compute_all(store.db, cache, cfg, now)
        assert sum(counts1.values()) == 20
        assert len(writes) == 1

        # Second run with unchanged inputs: zero write transactions.
        writes.clear()
        counts2 = compute_all(store.db, cache, cfg, now)
        assert counts2 == counts1
        assert len(writes) == 0

        # Add front contracts so legs resolve and reactions change from no_contracts -> no_bars in 1 batched write.
        cache.upsert_contracts(
            "CL",
            [
                FutureContract(
                    con_id=100,
                    symbol="CL",
                    local_symbol="CLM6",
                    exchange="NYMEX",
                    currency="USD",
                    contract_month="202606",
                    last_trade_date="20260520",
                    multiplier=1000.0,
                    trading_class="CL",
                    real_expiration_date="20260520",
                    last_trade_time="14:30",
                    time_zone="America/New_York",
                )
            ],
            now,
        )
        for prod, cid in (("HO", 200), ("RB", 300)):
            cache.upsert_contracts(
                prod,
                [
                    FutureContract(
                        con_id=cid,
                        symbol=prod,
                        local_symbol=f"{prod}M6",
                        exchange="NYMEX",
                        currency="USD",
                        contract_month="202606",
                        last_trade_date="20260529",
                        multiplier=42000.0,
                        trading_class=prod,
                        real_expiration_date="20260529",
                        last_trade_time="14:30",
                        time_zone="America/New_York",
                    ),
                    FutureContract(
                        con_id=cid + 1,
                        symbol=prod,
                        local_symbol=f"{prod}N6",
                        exchange="NYMEX",
                        currency="USD",
                        contract_month="202607",
                        last_trade_date="20260630",
                        multiplier=42000.0,
                        trading_class=prod,
                        real_expiration_date="20260630",
                        last_trade_time="14:30",
                        time_zone="America/New_York",
                    ),
                ],
                now,
            )
        writes.clear()
        counts3 = compute_all(store.db, cache, cfg, now)
        assert counts3 != counts1
        assert counts3.get("no_bars", 0) >= 5
        assert len(writes) == 1
    finally:
        cache.close()
        store.close()


@pytest.mark.unit
def test_focused_non_catalog_lanes_skip_sync_report_watermark(tmp_path, monkeypatch):
    event_reactions = lane_tier(
        focus(TIERS["fast"], stages=("events/sync.py --reactions-only",)),
        "event_reactions",
    )
    crypto_current = lane_tier(
        focus(TIERS["fast"], jobs=("crypto/sync_binance.py",)),
        "crypto_current",
    )
    weather = lane_tier(
        focus(TIERS["fast"], stages=("weather/gfs_sync.py",)),
        "weather_forecast",
    )
    gas_weekly = focus(TIERS["fast"], jobs=("eia/gas_weekly.py",))
    daily_energy = focus(TIERS["daily"], stages=("energy/sync.py",))

    assert not runner.tier_writes_energy_catalog(event_reactions)
    assert not runner.tier_writes_energy_catalog(crypto_current)
    assert not runner.tier_writes_energy_catalog(weather)
    assert runner.tier_writes_energy_catalog(gas_weekly)
    assert runner.tier_writes_energy_catalog(daily_energy)

    called = []
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setenv("SR_SYNC_STATUS_PATH", str(tmp_path / "state/sync_status.json"))
    monkeypatch.setattr(runner, "ensure_run_isolated", lambda *a, **kw: None)
    monkeypatch.setattr(
        runner.sync_report, "watermark", lambda *a, **kw: called.append("watermark")
    )
    monkeypatch.setattr(
        runner.sync_report, "report", lambda *a, **kw: called.append("report") or []
    )
    monkeypatch.setattr(runner.TierRun, "run_stages", lambda self: None)

    code = runner.run_tier(event_reactions)
    assert code == 0
    assert called == []


@pytest.mark.integration
def test_gas_fundamentals_releases_heavy_slot_before_ibkr_and_positioning_reads(
    tmp_path, monkeypatch
):
    st = storage.for_root(tmp_path / "app")
    # Ensure fundamentals DB exists so catalog_snapshot acquires the heavy slot.
    with st.write("fundamentals") as con:
        con.execute("SELECT 1")
    st.release()

    observed_heavy_slots = {}

    def spy_curve(root, today):
        observed_heavy_slots["curve"] = st.heavy_slots.in_use()
        return {"key": "curve", "history": [], "current": None}

    def spy_positioning(root, today):
        observed_heavy_slots["positioning"] = st.heavy_slots.in_use()
        return {"key": "positioning", "history": [], "current": None}

    monkeypatch.setattr(gas_fundamentals, "curve", spy_curve)
    monkeypatch.setattr(gas_fundamentals, "positioning", spy_positioning)
    monkeypatch.setattr(gas_fundamentals.gas_weather, "readings", lambda *a, **kw: [])
    monkeypatch.setattr(gas_fundamentals, "forecasts", lambda *a, **kw: [])
    monkeypatch.setattr(
        gas_fundamentals.wngsr_archive, "national_releases", lambda *a, **kw: {}
    )
    monkeypatch.setattr(
        gas_fundamentals.gas_monthly, "definitions", lambda *a, **kw: {}
    )

    gas_fundamentals.load(
        tmp_path / "app",
        datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc),
        catalog_generation=None,
    )
    assert observed_heavy_slots == {"curve": 0, "positioning": 0}


@pytest.mark.integration
def test_market_signals_releases_heavy_slot_before_evaluation(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True, exist_ok=True)
    # Copy real market_signals config from repo.
    repo_cfg = (CHECKOUT / "config" / "market_signals.json").read_text(encoding="utf-8")
    (root / "config" / "market_signals.json").write_text(repo_cfg, encoding="utf-8")

    st = storage.for_root(root)
    energy = Store(root)
    series = Series(
        source="EIA",
        source_series_id="WCESTUS1",
        country="US",
        commodity="oil",
        product="crude",
        metric="stocks",
        frequency="weekly",
        unit="kb",
        title="US Crude Stocks",
        region="US",
        scope="national",
    )
    raw_input = root / "us_crude_stocks.csv"
    raw_input.write_text("period,value\n2026-10-02,420000\n", encoding="utf-8")

    def loader(_content):
        yield (
            series,
            [
                Observation(
                    period=period,
                    value=val,
                    original_value=val,
                    original_unit="kb",
                    conversion={},
                )
                for period, val in (
                    ("2026-10-02", 420000.0),
                    ("2026-10-09", 421500.0),
                    ("2026-10-16", 423000.0),
                )
            ],
        )

    assert energy.ingest("EIA", "us_crude_stocks", loader, raw_input)
    st.release()

    heavy_during_eval = []
    real_eval = Engine._evaluate

    def spy_eval(self, *args, **kwargs):
        heavy_during_eval.append(st.heavy_slots.in_use())
        return real_eval(self, *args, **kwargs)

    monkeypatch.setattr(Engine, "_evaluate", spy_eval)

    cfg = ms_config.load(root)
    store = SignalStore(root)
    summary = Engine(
        root, cfg, store, now=datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    ).run("full")
    assert summary["series_evaluated"] == 1
    assert heavy_during_eval == [0]
    with st.read("research") as con:
        latest = con.execute(
            "SELECT period, is_latest FROM market_signals.signals ORDER BY period"
        ).fetchall()
    assert latest and latest[-1][1] == 1
    assert sum(row[1] for row in latest) == 1


@pytest.mark.unit
def test_persist_feed_skips_steady_state_watermarks_and_batches_tail_writes(
    monkeypatch,
):
    items = [
        SimpleNamespace(
            id=f"hyperliquid:perp:{sym}", exchange="hyperliquid", market="perp"
        )
        for sym in ("BTC", "ETH", "SOL")
    ]
    state = SimpleNamespace(items=items, flush=lambda db, ex: None)
    st = SimpleNamespace(database_for=lambda ex: SimpleNamespace(name=ex))

    watermark_calls = []
    append_batches = []
    now_values = iter(
        [
            10_000_000,  # due check #1
            10_000_000,  # end #1
            10_070_000,  # due check #2 (+70s)
            10_070_000,  # end #2
        ]
    )

    class FakeClient:
        def __init__(self, session):
            pass

        def pages(self, item, feed, start, end):
            yield [SimpleNamespace(time_ms=end)]

    sleeps = []

    def stop_after_two(_):
        sleeps.append(1)
        if len(sleeps) >= 2:
            raise StopIteration

    monkeypatch.setattr(crypto_live, "CLIENTS", {"hyperliquid": FakeClient})
    monkeypatch.setattr(crypto_live, "now_ms", lambda: next(now_values))
    monkeypatch.setattr(
        crypto_live,
        "watermarks",
        lambda db: (
            watermark_calls.append(db.name)
            or {(it.id, "bars"): 10_000_000 - 5 * crypto_live.MINUTE for it in items}
        ),
    )
    monkeypatch.setattr(
        crypto_live,
        "append",
        lambda db, rows, **kw: append_batches.append((db.name, len(rows), kw)),
    )
    monkeypatch.setattr(crypto_live, "retention", lambda item, feed: crypto_live.DAY)
    monkeypatch.setattr(crypto_live, "sleep", stop_after_two)

    with pytest.raises(StopIteration):
        crypto_live.persist_feed(st, "hyperliquid", state)

    # watermarks(db) runs only once at startup, not on the second minute tick.
    assert watermark_calls == ["hyperliquid"]
    # All 3 instruments' tail bars are committed in a single batched write per minute.
    assert len(append_batches) == 2
    assert all(count == 3 for _, count, _ in append_batches)

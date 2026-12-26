from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from shutil import copytree, ignore_patterns

import pytest

from backend.markets.equities.catalog import Instrument, Reference
from backend.markets.equities.store import EquityStore
from backend.markets.equities.volatility_history import (
    EquityVolatilityHistory,
    equity_iv_series,
)
from backend.markets.options.domain import Underlying
from backend.markets.options.providers import VolatilityProvider
from backend.markets.options.volatility.history import VolatilityHistory
from backend.markets.options.volatility.observations import (
    VolatilityObservation,
    VolatilitySeries,
)
from backend.storage import for_root
from backend.storage.migrations import SCHEMA_DIR

DAY = date(2026, 12, 14)
COLLECTED = datetime(2026, 12, 14, 22, tzinfo=UTC)
SERIES = VolatilitySeries(
    Underlying("future", "nymex-cl-202701"),
    "feed",
    "implied",
    "atm_total_variance",
    "cl-202701",
    30,
)


def test_volatility_is_an_annualized_decimal_with_explicit_availability():
    obs = VolatilityObservation(SERIES, DAY, COLLECTED, 1.25, 1.1, 1.4, 1.05)
    assert obs.close == 1.25
    with pytest.raises(ValueError, match="time zone"):
        replace(obs, available_at=COLLECTED.replace(tzinfo=None))
    with pytest.raises(ValueError, match="inconsistent"):
        replace(obs, high=1.2)
    with pytest.raises(ValueError, match="finite"):
        replace(obs, close=float("nan"))
    with pytest.raises(ValueError, match="positive"):
        replace(SERIES, tenor_days=0)


@pytest.mark.integration
def test_history_is_append_only_and_reads_editions_as_of(tmp_path):
    history = VolatilityHistory(for_root(tmp_path))
    earlier = COLLECTED - timedelta(seconds=1)
    later = COLLECTED + timedelta(days=2)
    next_day = DAY + timedelta(days=1)
    first = VolatilityObservation(SERIES, DAY, COLLECTED, 0.21, 0.20, 0.23, 0.18)
    revision = replace(first, close=0.22, available_at=later)
    second = VolatilityObservation(
        SERIES, next_day, COLLECTED + timedelta(days=1), 0.23
    )
    other_series = [
        replace(SERIES, provider="other"),
        replace(SERIES, kind="volatility_index"),
        replace(SERIES, method="at_the_money"),
        replace(SERIES, reference="continuous"),
        replace(SERIES, tenor_days=None),
        replace(SERIES, underlying=Underlying("future", "nymex-cl-202702")),
    ]

    reader: VolatilityProvider = history

    def read(as_of, series=SERIES):
        return reader.volatility_history(series, start=DAY, end=next_day, as_of=as_of)

    assert history.append([]) == 0
    assert read(later) == []
    assert history.append(
        [revision, second, first, *(replace(first, series=s) for s in other_series)]
    ) == 3 + len(other_series)
    assert history.append([replace(first, close=0.20)]) == 0
    same_edition = replace(
        first, available_at=COLLECTED.astimezone(timezone(timedelta(hours=-5)))
    )
    assert history.append([same_edition]) == 0
    assert read(earlier) == []
    assert read(COLLECTED) == [first]
    assert read(later) == [revision, second]
    assert history.volatility_history(
        SERIES, start=DAY, end=next_day, as_of=later, editions=True
    ) == [first, revision, second]
    for series in other_series:
        assert read(later, series) == [replace(first, series=series)]
    assert reader.volatility_history(
        SERIES, start=next_day, end=next_day, as_of=later
    ) == [second]


@pytest.mark.integration
def test_conflicting_new_editions_roll_back_the_batch(tmp_path):
    history = VolatilityHistory(for_root(tmp_path))
    first = VolatilityObservation(SERIES, DAY, COLLECTED, 0.21)
    with pytest.raises(ValueError, match="repeated with different values"):
        history.append([first, replace(first, close=0.22)])
    assert history.volatility_history(SERIES, start=DAY, end=DAY, as_of=COLLECTED) == []


@pytest.mark.integration
def test_history_migration_preserves_existing_option_captures(tmp_path):
    root = tmp_path / "checkout"
    previous_schema = tmp_path / "previous_schema"
    copytree(SCHEMA_DIR / "_core", previous_schema / "_core")
    copytree(
        SCHEMA_DIR / "options",
        previous_schema / "options",
        ignore=ignore_patterns("volatility_history"),
    )
    old = for_root(root, schema_dir=previous_schema)
    with old.write("options") as con:
        con.execute(
            """INSERT INTO option_snapshot_runs (symbol, exchange, started_at, trading_date, status)
               VALUES ('CL', 'NYMEX', '2026-12-14T20:00:00Z', '2026-12-14', 'ok')"""
        )
    old.release()

    updated = for_root(root, overrides={"production": True})
    updated.database("options").migrate()
    history = VolatilityHistory(updated)
    first = VolatilityObservation(SERIES, DAY, COLLECTED, 0.21)
    assert history.append([first]) == 1
    with updated.read("options") as con:
        assert con.execute(
            "SELECT symbol, started_at, status FROM option_snapshot_runs"
        ).fetchall() == [("CL", "2026-12-14T20:00:00Z", "ok")]


@pytest.mark.integration
def test_existing_equity_iv_is_exposed_without_copying_or_guessing_a_tenor(tmp_path):
    storage = for_root(tmp_path)
    store = EquityStore(storage)
    item = Instrument(
        "spy",
        "SPY",
        "SPDR S&P 500 ETF",
        "etf",
        "ARCX",
        "USD",
        "America/New_York",
        {"ibkr": Reference("100", "SMART")},
    )
    series = equity_iv_series(item)
    assert series.underlying == Underlying("etf", "spy")
    assert series.tenor_days is None
    with store.db.write() as con:
        con.execute(
            "INSERT INTO equity_implied_volatility VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [item.id, "100", DAY, 0.2, 0.24, 0.18, 0.21, COLLECTED],
        )
        con.execute(
            "INSERT INTO equity_implied_volatility VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [item.id, "99", DAY, 0.3, 0.34, 0.28, 0.31, COLLECTED],
        )

    reader: VolatilityProvider = EquityVolatilityHistory(store, {item.id: item})
    assert reader.volatility_history(series, start=DAY, end=DAY, as_of=COLLECTED) == [
        VolatilityObservation(series, DAY, COLLECTED, 0.21, 0.2, 0.24, 0.18)
    ]
    assert (
        reader.volatility_history(
            series, start=DAY, end=DAY, as_of=COLLECTED - timedelta(seconds=1)
        )
        == []
    )
    assert (
        reader.volatility_history(
            replace(series, reference="99"), start=DAY, end=DAY, as_of=COLLECTED
        )
        == []
    )
    assert not storage.database("options").path.exists()


@pytest.mark.integration
def test_monitor_read_equals_individual_series_reads(tmp_path):
    history = VolatilityHistory(for_root(tmp_path))
    days = [DAY + timedelta(days=offset) for offset in range(4)]
    crude, spy = SERIES.underlying, Underlying("etf", "spy")
    monitored = [
        SERIES,
        replace(SERIES, provider="other"),
        replace(SERIES, kind="volatility_index", tenor_days=None),
        replace(SERIES, underlying=spy, reference="100"),
    ]
    later = COLLECTED + timedelta(days=9)
    history.append(
        VolatilityObservation(series, day, available, 0.2 + index / 100)
        for index, series in enumerate([*monitored, replace(SERIES, tenor_days=60)])
        for day in days
        for available in (COLLECTED + timedelta(days=3), later)
    )
    missing = Underlying("stock", "none")
    windows = {crude: (days[1], days[2]), spy: (days[3], days[3]), missing: (DAY, DAY)}

    for as_of in (COLLECTED, later - timedelta(seconds=1), later):
        result = history.monitor_histories(windows, as_of=as_of)
        assert list(result) == list(windows) and result[missing] == {}
        for underlying in (crude, spy):
            expected = [s for s in history.series(underlying) if s in monitored]
            assert list(result[underlying]) == expected
            start, end = windows[underlying]
            for series in expected:
                assert result[underlying][series] == history.volatility_history(
                    series, start=start, end=end, as_of=as_of
                )
    assert len(result[crude][SERIES]) == 2 and len(result[spy][monitored[3]]) == 1

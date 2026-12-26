"""Signal inputs read from temporary databases and archives, with their recorded evidence."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
import json
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import Mock

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.analytics.quantlab.signals import __main__ as cli
from backend.analytics.quantlab.signals import engine, fundamental, sources, workspace
from backend.analytics.quantlab.signals.history import History
from backend.analytics.quantlab.signals.model import NEVER, Request, Unavailable
from backend.analytics.quantlab.signals.registry import public_registry
from backend.analytics.quantlab.signals.timeline import (
    DAY,
    HOUR,
    MINUTE,
    SECOND,
    iso,
    nanoseconds,
)
from backend.markets.crypto.flow_decode import trade
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import INSTRUMENTS
from backend.markets.crypto.order_book import level
from backend.markets.energy.db import Database
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.providers import Bar, Ibkr, midnight
from backend.markets.equities.sessions import regular_hours, session_dates
from backend.markets.equities.store import EquityStore
from backend.markets.equities.sync import synchronize
from backend.markets.options.models import FutureContract
from backend.markets.options.store import OptionsStore
import backend.storage as storage

MS = 1_000_000
START = nanoseconds("2026-03-02T00:00:00Z")
FAR = START + 400 * DAY
CONTRACTS = {
    1: ("NGF5", "202501", "20241227"),
    20: ("NGG5", "202502", "20250129"),
    30: ("NGH5", "202503", "20250226"),
    40: ("NGJ5", "202504", "20250327"),
}
DAYS = ["2025-01-16", "2025-01-17", "2025-01-21", "2025-01-22", "2025-01-23", "2025-01-24"]  # fmt: skip


def history(root, availability="reconstructed", as_of=FAR, **options):
    return History(root, availability=availability, as_of=as_of, **options)


# Futures


@pytest.fixture
def futures(tmp_path):
    """February closes at 100, 101, ... and March trades 10 below it. The roll is on 22 January."""
    (tmp_path / "config").mkdir()
    copyfile("config/contract_prices.json", tmp_path / "config/contract_prices.json")
    base = FutureContract(
        20, "NG", "NGG5", "NYMEX", "USD", "202502", "20250129", 10000, "NG"
    )
    store = OptionsStore(root=tmp_path)
    store.upsert_futures(
        [
            replace(base, con_id=key, local_symbol=symbol, contract_month=month, last_trade_date=last)
            for key, (symbol, month, last) in CONTRACTS.items()
        ],
        "2024-12-01T22:00:00Z",
    )  # fmt: skip
    rows = []
    for i, day in enumerate(DAYS):
        for contract, price in ((20, 100.0 + i), (30, 90.0 + i)):
            rows.append((contract, day, price - 0.5, price + 1, price - 1, price, day))
    with storage.for_root(tmp_path).database("ibkr").write() as con:
        con.executemany(
            """INSERT INTO futures_daily_bar_editions (con_id, session_date, what_to_show,
                use_rth, product, revision, "open", high, low, "close", volume, first_seen_at)
            VALUES (?, ?, 'TRADES', 0, 'NG', 0, ?, ?, ?, ?, 5, ? || 'T23:30:00Z')""",
            rows,
        )
        con.executemany(
            """INSERT INTO futures_daily_bars (con_id, session_date, what_to_show, use_rth,
                product, local_symbol, contract_id, delivery_month, expiration_date,
                "open", high, low, "close", volume, first_fetched_at, fetched_at)
            VALUES (?, ?, 'TRADES', 0, 'NG', '', '', '', '', ?, ?, ?, ?, 5, ?, ?)""",
            [(*row[:6], row[6], row[6]) for row in rows],
        )
    yield tmp_path
    store.close()


@pytest.mark.parametrize("availability", ["strict", "reconstructed"])
def test_a_roll_joins_contracts_at_one_close(futures, availability):
    bars = history(futures, availability).bars("NG", "1d", 0, FAR)
    names = [name.split()[1] for name in bars.contract]
    assert "2025-02" in names and "2025-03" in names
    assert (bars.segment == bars.segment[0]).all()
    roll = names.index("2025-03")
    # Raw quotes fall by nine at the roll. The continuous series still rises by one.
    assert bars.close[roll] - bars.close[roll - 1] == -9
    assert np.diff(bars.adjusted("close")).tolist() == [1.0] * (len(bars) - 1)
    assert (bars.offset[:roll] == 0).all()  # a roll never rewrites the past
    # Only the roll bar carries the outgoing contract's own open.
    assert np.flatnonzero(~np.isnan(bars.roll_open)).tolist() == [roll]
    assert bars.roll_open[roll] - bars.open[roll] == 10
    late = {"strict": "23:30:00Z", "reconstructed": "22:00:00Z"}[availability]
    assert iso(bars.available[0]).endswith(late)
    assert iso(bars.end[0]) == "2025-01-16T22:00:00Z"


def test_a_return_over_a_roll_excludes_the_contract_difference(futures):
    result = engine.study(
        public_registry(), history(futures),
        dict(
            {"from": "2025-01-16"}, instrument="NG", timeframe="1d", horizons=["sessions:4"],
            conditions=[{"signal": "technical.momentum", "params": {"period": 2}, "op": ">", "value": 0}],
            outcomes=[{"outcome": "forward.return", "params": {"unit": "price"}}],
        ),
    )  # fmt: skip
    values = result.measures["sessions:4", 0]
    assert values.value[0] == 3.5  # opens half a point below the first of four closes
    assert result.anchors.entry_price[0] == 100.5


def test_a_missing_settlement_is_a_gap_not_a_carried_price(futures):
    with storage.for_root(futures).database("ibkr").write() as con:
        con.execute("DELETE FROM futures_daily_bars WHERE session_date='2025-01-21'")
    bars = history(futures).bars("NG", "1d", 0, FAR)
    assert len(bars) == 5 and len(set(bars.segment)) == 2


def test_the_cutoff_hides_later_sessions(futures):
    cutoff = nanoseconds("2025-01-21T23:00:00Z")
    strict = history(futures, "strict", cutoff).bars("NG", "1d", 0, FAR)
    assert iso(strict.end[-1])[:10] == "2025-01-17"
    assert len(history(futures, as_of=cutoff).bars("NG", "1d", 0, FAR)) == 3


def test_intraday_receipts_come_from_the_run_that_fetched_the_bar(futures):
    first = START + 15 * HOUR
    rows = [
        (20, iso(first + i * 15 * MINUTE), 10.0 + i, iso(first + 5 * HOUR + (i > 3) * HOUR))
        for i in range(6)
    ]  # fmt: skip
    with storage.for_root(futures).database("ibkr").write() as con:
        con.executemany(
            """INSERT INTO futures_intraday_bars VALUES ($1, $2, '15 mins', 'TRADES', 'NG',
                'NGG5', 'x', '2025-02', '2025-01-29', $3, $3, $3, $3, 1, $3, 1, $4)""",
            rows,
        )
        con.execute(
            "INSERT INTO futures_intraday_runs (started_at, finished_at, status) VALUES (?, ?, 'ok')",
            [iso(first + 5 * HOUR - MINUTE), iso(first + 5 * HOUR + 2 * MINUTE)],
        )
    strict = history(futures, "strict").bars("NG", "15m", 0, FAR)
    # The later request has no finished run, so nothing proves when it arrived.
    assert strict.close.tolist() == [10, 11, 12, 13]
    assert set(strict.available) == {first + 5 * HOUR + 2 * MINUTE}
    hourly = history(futures).bars("NG", "1h", 0, FAR)
    assert hourly.close.tolist() == [13]  # the second hour is still forming


# Crypto


def candles(root, rows):
    with storage.for_root(root).database("binance").write() as con:
        con.executemany(
            """INSERT INTO crypto_observations (instrument, feed, time_ms, received_ns, source,
                "open", high, low, "close", volume)
            VALUES ('binance:spot:BTCUSDT', 'bars', $1, $2, 'test', $3, $3, $3, $3, 1)""",
            rows,
        )


def test_candles_exclude_forming_receipts_and_keep_the_first_edition(tmp_path):
    rows = []
    for i in range(5):
        begin = START + i * MINUTE
        rows.append((begin // MS, begin + 20 * SECOND, 1.0))  # still forming
        rows.append((begin // MS, begin + MINUTE + SECOND, 100.0 + i))
    rows.append((START // MS, START + DAY, 555.0))  # a later correction
    candles(tmp_path, rows)
    strict = history(tmp_path, "strict").bars("BTC", "5m", START, FAR)
    assert strict.open.tolist() == [100] and strict.close.tolist() == [104]
    assert strict.available.tolist() == [START + 5 * MINUTE + SECOND]
    revised = history(tmp_path).bars("BTC", "5m", START, FAR)
    assert revised.open.tolist() == [555]
    early = history(tmp_path, as_of=START + 5 * MINUTE).bars("BTC", "1m", START, FAR)
    assert len(early) == 4


def test_a_missing_minute_removes_only_its_bucket(tmp_path):
    rows = [
        (at // MS, at + MINUTE + SECOND, 100.0)
        for at in (START + i * MINUTE for i in range(15) if i != 7)
    ]
    candles(tmp_path, rows)
    bars = history(tmp_path).bars("BTC", "5m", START, FAR)
    assert ((bars.start - START) // MINUTE).tolist() == [0, 10]
    assert bars.segment.tolist() == [0, 1]
    assert bars.missing(START, START + 15 * MINUTE) == MINUTE


def test_trades_and_books_keep_venue_receipts_and_gaps(tmp_path):
    item = INSTRUMENTS[0]
    begin = START // MS
    store = FlowStorage(tmp_path)
    prints = [trade(str(i), begin + i * 1000, side, 100, 2) for i, side in enumerate(("buy", "sell"))]  # fmt: skip
    prints[0]["received_ms"], prints[1]["received_ms"] = begin + 40, None
    store.append(item, "trades", prints + prints[:1])
    books = [
        dict(time_ms=begin + offset, available_ms=begin + offset + 30,
             bids=[level(99, 2)], asks=[level(101, 3)])
        for offset in (0, 5000, 60_000)
    ]  # fmt: skip
    store.append(item, "books", books)
    source = history(tmp_path)
    rows = source.trades(item.id, START, START + HOUR)
    assert rows["side"].tolist() == [1, -1] and rows["quantity"].tolist() == [2, 2]
    assert rows["available"].tolist() == [START + 40 * MS, NEVER]
    found = source.books(item.id, START, START + HOUR)
    # Nothing is carried across the missing 55 seconds.
    assert [(row["time"] - START) // SECOND for row in found] == [0, 5, 60]
    assert found[0]["available"] - found[0]["time"] == 30 * MS
    assert found[0]["bids"] == [[99.0, 2.0]] and found[0]["asks"] == [[101.0, 3.0]]
    with pytest.raises(Unavailable, match="shorter window"):
        source.books(item.id, START, START + DAY)


def test_stale_and_undated_books_reach_only_a_raw_reader(tmp_path):
    """Validated, stale, unknown age, invalid feed state and missing stay five different answers."""
    begin, store = START // MS, FlowStorage(tmp_path)
    ages = {0: 50, 5000: 10_001, 10_000: None, 15_000: 40}
    kraken = next(
        item
        for item in INSTRUMENTS
        if item.exchange == "kraken" and item.market == "perp"
    )
    binance = next(item for item in INSTRUMENTS if item.exchange == "binance")
    for item in (kraken, binance):
        store.append(item, "books", [
            dict(time_ms=begin + offset, available_ms=begin + offset, bids=[level(99, 2)], asks=[level(101, 3)],
                 event_ms=None if age is None else begin + offset - age, status="transport_reset" if offset == 15_000 else "sample")
            for offset, age in ages.items()
        ])  # fmt: skip
    source = history(tmp_path)
    seconds = lambda rows: [(row["time"] - START) // SECOND for row in rows]  # noqa: E731
    assert seconds(source.books(kraken.id, START, START + HOUR)) == [0]
    # The other venues were on time before their exchange time was stored.
    assert seconds(source.books(binance.id, START, START + HOUR)) == [0, 10]
    raw = source.books(kraken.id, START, START + HOUR, raw=True)
    assert [row["state"] for row in raw] == ["sample", "exchange_clock", "no_exchange_time", "transport_reset"]  # fmt: skip
    with pytest.raises(
        Unavailable, match="1 stale.*1 unknown age|1 unknown age.*1 stale"
    ):
        source.books(kraken.id, START + 5 * SECOND, START + 15 * SECOND)
    assert source.books(kraken.id, START + 20 * SECOND, START + 30 * SECOND) == []
    from backend.markets.crypto.flow_api import (
        analytical_connection,
        fetch_instrument_books,
    )

    with analytical_connection() as con:
        rows = fetch_instrument_books(
            con, store, kraken.id, begin, begin + 30_000, 5000
        )
    assert [row[0] - begin for row in rows] == [0]


# Depth Archive


@pytest.fixture
def depth(tmp_path, monkeypatch):
    """Two deliveries recorded in one evening, with a feed gap and a withheld range."""
    opening = nanoseconds("2026-09-15T14:00:00Z")
    gaps = [("near", "ESU6", opening + 10 * MINUTE, opening + 13 * MINUTE, "feed_gap")]
    monkeypatch.setattr(sources.depth_coverage, "MISSING", {"feed_gap"})
    recordings, published = {}, {}
    for source, alias, symbol, price in (("near", "ESU6", "ESU6", 400), ("far", "ESZ6", "ESZ6", 500)):  # fmt: skip
        count = 30 * 6
        stamps = opening + np.arange(count) * 10 * SECOND
        columns = dict(
            sequence=np.arange(count + 1),
            timestamp_ns=np.append(opening, stamps),
            alias=[alias] * (count + 1),
            tag=[0] + [1] * count,
            pips=[0.25] + [None] * count,
            size_multiplier=[1.0] + [None] * count,
            price_ticks=[None] + [float(price)] * count,
            quantity=[None] + [1.0] * count,
            is_otc=[None] + [False] * count,
        )
        pq.write_table(pa.table(columns), tmp_path / f"{source}.parquet")
        recordings[source] = dict(
            source=source, status="complete", output_sha256=source,
            coverage=dict(instruments=[dict(
                alias=alias, symbol=symbol, exchange="CME", instrument_type="FUT",
                min_timestamp_ns=opening, max_timestamp_ns=opening + 30 * MINUTE,
            )]),
        )  # fmt: skip
        published[source] = dict(spans=[[0, count + 1]], withheld=[])

    @contextmanager
    def catalog():
        with duckdb.connect() as con:
            con.execute("CREATE TABLE coverage_gaps (source VARCHAR, alias VARCHAR, start_ns BIGINT, end_ns BIGINT, reason VARCHAR, exchange VARCHAR)")  # fmt: skip
            con.executemany("INSERT INTO coverage_gaps VALUES (?, ?, ?, ?, ?, 'CME')", gaps)  # fmt: skip
            yield con

    archive = SimpleNamespace(
        recordings=recordings,
        publication=dict(sources=published, published_at="2026-09-20T00:00:00Z"),
        revision="r1",
        raw_path=lambda recording: tmp_path / f"{recording['source']}.parquet",
        catalog=catalog,
        contract=sources.DepthArchive.contract,
    )
    monkeypatch.setattr(sources, "DepthArchive", lambda _config, state=None: archive)
    monkeypatch.setattr(sources, "host_config", lambda _root: None)
    return tmp_path, opening, archive


def test_recorded_trades_become_bars_only_where_the_feed_was_observed(depth):
    root, opening, _ = depth
    source = history(root, as_of=opening + 60 * DAY, cache=root / "cache")
    bars = source.bars("ES", "1m", opening, opening + DAY)
    minutes = ((bars.start - opening) // MINUTE).tolist()
    assert minutes == [i for i in range(30) if i not in (10, 11, 12)]
    assert set(bars.contract) == {"ES 2026-09"}  # the nearest unexpired delivery
    assert set(bars.close) == {100.0} and set(bars.volume) == {6.0}
    assert len(set(bars.segment)) == 2
    # A quarter hour that contains the gap does not exist.
    grouped = source.bars("ES", "15m", opening, opening + DAY)
    assert ((grouped.start - opening) // MINUTE).tolist() == [15]
    files = sorted((root / "cache").iterdir())
    for name in ("near", "far"):
        (root / f"{name}.parquet").unlink()
    again = history(root, as_of=opening + 60 * DAY, cache=root / "cache")
    assert len(again.bars("ES", "1m", opening, opening + DAY)) == len(bars)
    assert sorted((root / "cache").iterdir()) == files


def test_strict_depth_history_starts_at_its_publication(depth):
    root, opening, _ = depth
    bars = history(root, "strict", opening + 60 * DAY).bars("ES", "1m", opening, opening + DAY)  # fmt: skip
    assert {iso(at) for at in bars.available} == {"2026-09-20T00:00:00Z"}
    assert engine.path_coverage(bars)["timely"] == 0
    with pytest.raises(Unavailable, match="after the research cutoff"):
        history(root, as_of=opening + DAY).bars("ES", "1m", opening, opening + DAY)


# Publications


# US equities


def test_equity_sessions_end_at_the_exchange_close(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    copyfile("config/equities.json", tmp_path / "config/equities.json")
    store = EquityStore(storage.for_root(tmp_path))
    item = load_catalog()["ibkr-756733"]
    store.register([item])

    def fetch(item, ref, series, window, now):
        days = [d for d in session_dates(window) if regular_hours(item, d)]
        return [
            Bar(midnight(d), p, p, p, p, 100, raw={"close": p})
            for d in days
            for p in [100.0 + d.toordinal() - date(2025, 11, 3).toordinal()]
        ]

    feed = Ibkr(Mock())
    feed.fetch = fetch
    synchronize(
        store,
        item,
        "1d",
        {"ibkr": feed},
        start=date(2025, 11, 3),
        clock=lambda: datetime.fromisoformat("2025-12-31T23:00:00+00:00"),
    )
    listing = f"equity:{item.id}"
    bars = history(tmp_path).bars(listing, "1d", START - 200 * DAY, START)
    # Thanksgiving is closed and the next day closes early.
    ends = [iso(stamp) for stamp in bars.end[16:20].tolist()]
    assert ends == [
        "2025-11-25T21:00:00Z",
        "2025-11-26T21:00:00Z",
        "2025-11-28T18:00:00Z",
        "2025-12-01T21:00:00Z",
    ]
    early = history(tmp_path, as_of=nanoseconds("2025-11-26T20:00:00Z"))
    assert iso(early.bars(listing, "1d", START - 200 * DAY, START).end[-1]) == ends[0]
    with pytest.raises(Unavailable, match="Choose reconstructed"):
        history(tmp_path, "strict").bars(listing, "1d", START - 200 * DAY, START)

    assert workspace.instruments(tmp_path) == []
    monkeypatch.setattr(workspace, "MIN_DAILY_BARS", 20)
    [found] = workspace.instruments(tmp_path)
    assert (found["id"], found["symbol"], found["asset_class"]) == (
        listing,
        "SPY",
        "ETFs",
    )
    assert (found["timeframes"], found["first"]) == (["1d", "1w"], "2025-11-03")


def ask(**params):
    return Request("futures:CL", None, params, START, FAR)


def test_reports_are_usable_only_after_the_publication_day(tmp_path, monkeypatch):
    rows = [("2026-03-06", "2026-03-11", 420.0), ("2026-03-13", "2026-03-18", 415.0), ("2026-03-27", "2026-04-01", 430.0)]  # fmt: skip
    monkeypatch.setattr(fundamental, "Database", lambda *_: SimpleNamespace(exists=lambda: True))  # fmt: skip
    monkeypatch.setattr(fundamental, "levels_by_code", lambda _db, codes: {codes[0]: rows})  # fmt: skip
    source = history(tmp_path)
    change = fundamental.inventory_change(source, ask(product="crude"))
    # A week without its predecessor has no change, rather than a two-week one.
    assert np.isnan(change.value[[0, 2]]).all() and change.value[1] == -5
    assert iso(change.available[1]) == "2026-03-19T04:00:00Z"
    assert iso(change.event_time[1]) == "2026-03-13T00:00:00Z"
    recent = fundamental.recent_inventory(source, ask(product="crude", direction="draw", minimum=3.0, hours=24))  # fmt: skip
    on = recent.available[recent.value == 1]
    assert [iso(at) for at in on] == ["2026-03-19T04:00:00Z"]
    early = history(tmp_path, as_of=nanoseconds("2026-03-18T20:00:00Z"))
    assert len(fundamental.inventory_change(early, ask(product="crude")).value) == 1


def test_a_surprise_needs_consensus_entered_before_the_release(tmp_path):
    release = "2026-03-11T14:30:00+00:00"
    rows = [
        ("on-time", "2026-03-06", "2026-03-11T12:00:00+00:00", "pre_release"),
        ("late", "2026-03-13", "2026-03-11T15:00:00+00:00", "pre_release"),
        ("backfilled", "2026-03-20", "2026-03-11T12:00:00+00:00", "backfilled"),
    ]
    with Database(tmp_path, "events").write() as con:
        for key, period, entered, quality in rows:
            con.execute(
                """INSERT INTO events (id, event_type, title, reference_period, schedule_basis,
                    released_at, source, status, created_at, updated_at)
                VALUES (?, 'eia_wpsr', '', ?, 'rule', ?, 'EIA', 'released', '', '')""",
                [key, period, release],
            )
            con.execute(
                """INSERT INTO event_metrics (event_id, metric, label, units, basis, expected,
                    expected_entered_at, expected_quality, actual, actual_quality, actual_attached_at)
                VALUES (?, 'crude_inventories', '', 'mbbl', 'change', -2, ?, ?, -5,
                    'first_release', '2026-03-11T14:31:00+00:00')""",
                [key, entered, quality],
            )
    result = fundamental.surprise(history(tmp_path), ask(product="crude"))
    assert result.value.tolist() == [-3]
    assert iso(result.available[0]) == "2026-03-11T14:31:00Z"
    with pytest.raises(Unavailable, match="No pre-release consensus"):
        fundamental.surprise(history(tmp_path), ask(product="gasoline"))


def test_reconstructed_positioning_is_refused_in_strict_research(tmp_path):
    with pytest.raises(Unavailable, match="reconstructed"):
        fundamental.positioning(history(tmp_path, "strict"), ask(measure="net_share"))


# Command


def test_the_command_runs_with_and_without_an_extension(tmp_path, capsys):
    candles(
        tmp_path,
        [((START + i * MINUTE) // MS, START + (i + 1) * MINUTE + SECOND, 100.0 + i % 7) for i in range(300)],
    )  # fmt: skip
    study = {
        "instrument": "BTC", "timeframe": "5m", "from": iso(START), "horizons": ["5m"],
        "availability": "reconstructed", "as_of": iso(START + DAY),
        "conditions": [{"signal": "technical.breakout", "params": {"period": 3}}],
    }  # fmt: skip
    config = tmp_path / "study.json"
    config.write_text(json.dumps(study))
    path = Path("docs/examples/quantlab-extension/signals.py").resolve()
    outputs = []
    for extra in ([], ["--extension", f"org.example.levels={path}"]):
        cli.main(["--root", str(tmp_path), *extra, "run", str(config), "--save"])
        outputs.append(json.loads(capsys.readouterr().out))
    assert all(row["ok"] for row in outputs)
    assert outputs[0]["data"]["result_sha256"] == outputs[1]["data"]["result_sha256"]
    assert (tmp_path / outputs[0]["data"]["saved_as"]).is_file()
    cli.main(["--root", str(tmp_path), "coverage", "BTC", "NG", "--availability", "reconstructed"])  # fmt: skip
    rows = json.loads(capsys.readouterr().out)["data"]["instruments"]
    assert rows["BTC"]["bars"]["1m"]["bars"] == 300
    assert rows["NG"]["bars"]["1d"]["bars"] == 0


def test_a_new_inventory_definition_is_not_a_change(tmp_path, monkeypatch):
    # EIA removed about 31 million barrels of lease stocks in October 2016.
    rows = [("2016-09-23", "2016-09-28", 502.7), ("2016-09-30", "2016-10-05", 499.7), ("2016-10-07", "2016-10-13", 474.0), ("2016-10-14", "2016-10-19", 468.7)]  # fmt: skip
    monkeypatch.setattr(fundamental, "Database", lambda *_: SimpleNamespace(exists=lambda: True))  # fmt: skip
    monkeypatch.setattr(fundamental, "levels_by_code", lambda _db, codes: {codes[0]: rows})  # fmt: skip
    change = lambda product: fundamental.inventory_change(history(tmp_path), ask(product=product)).value  # fmt: skip # noqa: E731
    crude = change("crude")
    assert np.isnan(crude[[0, 2]]).all()
    assert crude[[1, 3]] == pytest.approx([-3.0, -5.3])
    assert change("gasoline")[2] == pytest.approx(-25.7)  # only crude was redefined


def test_a_session_received_after_the_cutoff_breaks_continuity(futures):
    late = "2025-01-21"
    with storage.for_root(futures).database("ibkr").write() as con:
        con.execute(
            "UPDATE futures_daily_bar_editions SET first_seen_at='2025-03-01T00:00:00Z' WHERE session_date=?",
            [late],
        )
    bars = history(futures, "strict", nanoseconds("2025-02-01T00:00:00Z")).bars("NG", "1d", 0, FAR)  # fmt: skip
    days = [iso(at)[:10] for at in bars.end]
    assert late not in days
    after = next(i for i, day in enumerate(days) if day > late)
    assert bars.segment[after] != bars.segment[after - 1]

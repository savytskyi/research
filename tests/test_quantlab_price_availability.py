from datetime import date, timedelta

import pytest

from backend.analytics.quantlab import (
    analog_features,
    analogs,
    api,
    data,
    market_analogs,
    studies,
    validation,
)
from backend.analytics.quantlab.dated_prices import DatedPrices
from backend.markets.energy.pit import timestamp
from backend.markets.pricing import bar_editions


def days(n):
    return [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(n)]


def edition(day, close, clock="18:00:00Z"):
    return timestamp(day + "T" + clock), close, close, close, close


def prices(dates, overrides=None, con_id=1):
    values = {day: 100 + i for i, day in enumerate(dates)}
    revisions = {
        (con_id, day): (overrides or {}).get(day, [edition(day, value)])
        for day, value in values.items()
    }
    return DatedPrices(
        data.level_series(dates, values), [con_id] * len(dates), revisions
    )


@pytest.mark.integration
def test_event_close_revision_reproduces_ten_percent_lookahead(tmp_path, monkeypatch):
    from pathlib import Path
    from shutil import copyfile

    from backend import storage
    from backend.markets.options.duck import Connection
    from backend.markets.pricing.futures_history import HistorySettings, store_bars

    (tmp_path / "config").mkdir()
    copyfile(
        Path("config/contract_prices.json"), tmp_path / "config/contract_prices.json"
    )
    db = storage.for_root(tmp_path).database("ibkr")
    contract = dict(
        con_id=2,
        product="NG",
        local_symbol="NGG5",
        contract_id="2025-02",
        delivery_month="202502",
        expiration_date="2025-01-29",
    )
    with db.write() as con:
        con.execute("""
            INSERT INTO futures_contracts
                (con_id, symbol, local_symbol, exchange, currency, contract_month,
                 last_trade_date, multiplier, trading_class, first_seen_at, last_seen_at)
            VALUES (1, 'NG', 'NGF5', 'NYMEX', 'USD', '202501', '20241227', 10000, 'NG',
                    '2024-12-01', '2024-12-01'),
                   (2, 'NG', 'NGG5', 'NYMEX', 'USD', '202502', '20250129', 10000, 'NG',
                    '2024-12-01', '2024-12-01'),
                   (3, 'NG', 'NGH5', 'NYMEX', 'USD', '202503', '20250226', 10000, 'NG',
                    '2024-12-01', '2024-12-01')
        """)
        for request_id, (session, available, close) in enumerate(
            [
                ("2025-01-06", "2025-01-06", 100),
                ("2025-01-07", "2025-01-07", 100),
                ("2025-01-08", "2025-01-08", 100),
                ("2025-01-08", "2025-01-09", 110),
            ],
            start=1,
        ):
            store_bars(
                Connection(con),
                contract,
                [dict(start=session, close=close)],
                HistorySettings(),
                "2025-01-09",
                request_id,
                f"{available}T22:00:00Z",
            )
        # The second leg has verified evidence independent of the latest-bar table.
        con.execute("""
            INSERT INTO futures_daily_bar_editions
                (con_id, session_date, what_to_show, use_rth, product, revision,
                 "close", first_seen_at)
            VALUES (3, '2025-01-08', 'TRADES', 0, 'NG', 0, 90, '2025-01-08T22:00:00Z')
        """)
    monkeypatch.setattr(
        data, "event_dates", lambda *args: [("2025-01-07", "Publisher")]
    )
    params = dict(study="events", market="NG", start="2025-01-06", end="2025-01-08")
    strict = api.request(tmp_path, params)
    assert strict["rows"][0]["values"]["1"] == 0
    retrospective = api.request(tmp_path, dict(params, provenance="retrospective"))
    assert retrospective["rows"][0]["values"]["1"] == pytest.approx(10)
    later = api.request(tmp_path, dict(params, end="2025-01-09"))
    assert later["rows"][0]["values"]["1"] == pytest.approx(10)

    earlier_curve = analog_features.curve_points(
        tmp_path, "NG", "2025-01-06", "2025-01-08"
    )
    later_curve = analog_features.curve_points(
        tmp_path, "NG", "2025-01-06", "2025-01-09"
    )
    assert [(row["available"], row["value"]) for row in earlier_curve] == [
        ("2025-01-08", 10)
    ]
    assert later_curve[:1] == earlier_curve
    assert (later_curve[-1]["available"], later_curve[-1]["value"]) == (
        "2025-01-09",
        20,
    )


def test_events_and_cross_use_revisions_known_by_study_end(tmp_path, monkeypatch):
    dates = days(12)
    end = dates[8]
    cl = prices(
        dates,
        {
            dates[3]: [
                edition(dates[3], 103),
                edition(end, 123),
                edition(dates[9], 223, "05:00:00Z"),
            ],
            dates[5]: [edition(dates[9], 105)],
        },
    )
    ng = prices(dates, {dates[7]: [edition(dates[9], 107)]}, con_id=2)

    def futures(_root, market, _start, *, dated):
        assert dated
        return {"CL": cl, "NG": ng}[market]

    def retrospective(*args):
        pytest.fail("A strict request used retrospective observations")

    monkeypatch.setattr(data, "futures", futures)
    monkeypatch.setattr(data, "observations", retrospective)
    monkeypatch.setattr(
        data,
        "event_dates",
        lambda *_: [(dates[2], "Publisher"), (dates[4], "Publisher")],
    )
    params = {"start": dates[0], "end": end}
    events = api.request(tmp_path, {**params, "study": "events"})
    assert events["provenance"] == {"mode": "strict", "price_cutoff": end}
    assert events["rows"][0]["values"]["1"] == pytest.approx(100 * (123 / 101 - 1))
    assert events["rows"][1]["values"]["1"] is None
    assert events["coverage"]["observed"] == 8
    later = api.request(tmp_path, {**params, "end": dates[9], "study": "events"})
    assert later["rows"][0]["values"]["1"] == pytest.approx(100 * (223 / 101 - 1))
    assert later["rows"][1]["values"]["1"] == pytest.approx(100 * (105 / 223 - 1))

    cross = api.request(tmp_path, {**params, "study": "cross", "other": "NG"})
    assert cross["provenance"] == events["provenance"]
    assert cross["other_coverage"]["availability_required"]
    assert cross["expected"] == 8
    assert [row["date"] for row in cross["pairs"]] == dates[1:5]
    assert cross["pairs"][2]["x"] == pytest.approx(100 * (123 / 102 - 1))
    assert cross["pairs"][2]["y"] == pytest.approx(100 / 102)


def test_retrospective_is_explicit_for_unversioned_history(tmp_path, monkeypatch):
    dates = days(5)
    latest = data.level_series(dates, dict(zip(dates, range(100, 105))))
    monkeypatch.setattr(data, "observations", lambda *_: latest)
    monkeypatch.setattr(data, "event_dates", lambda *_: [(dates[2], "Publisher")])
    params = {"start": dates[0], "end": dates[-1]}
    with pytest.raises(api.StudyError, match="Choose retrospective pricing"):
        api.request(tmp_path, {**params, "study": "cross", "other": "SPY"})
    for settings in ({"study": "events"}, {"study": "cross", "other": "SPY"}):
        result = api.request(
            tmp_path, {**params, **settings, "provenance": "retrospective"}
        )
        assert result["provenance"] == {"mode": "retrospective"}
        assert "availability_required" not in result["coverage"]
        assert result["coverage"]["observed"] == len(dates)


def test_study_and_analog_outcomes_use_same_cutoff_and_revision(monkeypatch):
    dates = days(12)
    target = dates[7]
    inclusive_boundary = edition(target, 150, "05:00:00Z")
    stored = prices(
        dates,
        {
            dates[2]: [
                inclusive_boundary
            ],  # Exactly midnight on the target date in NY.
            dates[5]: [edition(dates[5], 105), edition(dates[9], 205)],
        },
    )
    releases = [
        dict(date=d, period=d, value=i)
        for i, d in enumerate((dates[0], dates[3], target))
    ]
    features = {
        key: {
            r["period"]: dict(period=r["period"], available=r["date"], value=r["value"])
            for r in releases
        }
        for key in ("inventory", "seasonal")
    }
    monkeypatch.setattr(market_analogs, "MIN_HISTORY", 0)
    # A first feature observation still needs a prior observation for ranking.
    monkeypatch.setattr(market_analogs, "rank_percentile", lambda *_: 50)
    single = analogs.study(
        stored, releases, "gas", dates[0], dates[-1], 1, target_date=target
    )
    multi = market_analogs.study(
        stored,
        dict(releases=releases, inventory=features, market={}),
        "NG",
        list(features),
        dates[0],
        dates[-1],
        1,
        target_date=target,
        limit=10,
    )
    candidates = studies.entries(
        stored, [(r["date"], 0, 0) for r in releases], dates[0], dates[6]
    )
    conditional = studies.conditional(stored, candidates, "above", 0, 1, dates[6])
    assert len(single["rows"]) == len(multi["rows"]) == len(conditional["rows"]) == 1
    assert single["rows"][0]["entry"] == multi["rows"][0]["entry"] == dates[4]
    assert (
        single["rows"][0]["result"]
        == multi["rows"][0]["result"]
        == conditional["rows"][0]["result"]
    )
    assert single["rows"][0]["result"] == pytest.approx(100 / 104)
    assert studies.outcome(stored, 4, 1, dates[-1]) == pytest.approx(10100 / 104)
    assert studies.outcome(stored, 1, 1, dates[6]) is None
    assert (
        bar_editions.known([inclusive_boundary], bar_editions.day_cutoff(dates[6]))
        == inclusive_boundary
    )


def test_momentum_and_ratio_use_each_operand_at_the_signal_date(monkeypatch, tmp_path):
    dates = days(10)
    stored = prices(
        dates,
        {
            dates[1]: [edition(dates[1], 101), edition(dates[8], 400)],
            dates[5]: [edition(dates[7], 105, "05:00:00Z")],
        },
    )
    momentum = dict(data.indicator_values(tmp_path, "momentum", stored, False))
    assert dates[5] not in momentum and dates[6] not in momentum
    assert momentum[dates[7]] == pytest.approx(100 * (107 / 102 - 1))
    gold = prices(dates, {dates[0]: [edition(dates[0], 200), edition(dates[2], 800)]})
    silver = prices(dates, {dates[1]: [edition(dates[2], 10, "05:00:00Z")]})
    monkeypatch.setattr(
        data, "futures", lambda _root, market, **_: {"GC": gold, "SI": silver}[market]
    )
    ratios = dict(data.indicator_values(tmp_path, "ratio", stored, False))
    assert ratios[dates[0]] == 2
    assert dates[1] not in ratios


def test_walk_forward_admits_delayed_training_and_uses_then_known_values(monkeypatch):
    dates = days(14)
    stored = prices(
        dates,
        {
            dates[2]: [edition(dates[7], 102, "05:00:00Z")],
            dates[4]: [edition(dates[4], 104), edition(dates[9], 200, "05:00:00Z")],
        },
    )
    monkeypatch.setattr(validation, "MIN_TRAIN_PER_GROUP", 1)
    candidates = {
        i: (dates[i - 1], 0, score)
        for i, score in [(1, 0), (3, 1), (5, 0), (7, 1), (9, 1), (11, 1)]
    }
    rows = {
        row["signal"]: row
        for row in validation.walk_forward(
            stored, candidates, "above", 1, 1, dates[6], dates[-1]
        )["rows"]
    }
    assert (
        dates[6] not in rows
    )  # The second nonmatching label exits on the decision day.
    assert dates[8] in rows
    assert rows[dates[8]]["train_n"] == 3
    assert rows[dates[8]]["prediction"] == pytest.approx(100 / 103)
    assert rows[dates[10]]["train_n"] == 4
    expected = (100 * (200 / 103 - 1) + 100 / 107) / 2
    assert rows[dates[10]]["prediction"] == pytest.approx(expected)


@pytest.mark.integration
def test_bar_editions_keep_first_seen_across_refetches_and_stale_retries(tmp_path):
    from backend import storage
    from backend.markets.options.duck import Connection
    from backend.markets.pricing.futures_history import HistorySettings, store_bars

    db = storage.for_root(tmp_path).database("ibkr")
    ident = dict(
        con_id=7,
        product="CL",
        local_symbol="CLG5",
        contract_id="2025-02",
        delivery_month="202502",
        expiration_date="2025-01-21",
    )
    session = "2025-01-07"
    with db.write() as con:
        for i, (day, close, expected) in enumerate(
            [
                (8, 100, (1, 0)),
                (9, 100, (0, 0)),
                (10, 102, (0, 1)),
                (13, 102, (0, 0)),
                (11, 101, (0, 0)),
                (12, 102, (0, 0)),
            ]
        ):
            assert (
                store_bars(
                    Connection(con),
                    ident,
                    [dict(start=session, close=close)],
                    HistorySettings(),
                    "2025-01-15",
                    i,
                    f"2025-01-{day:02d}T18:00:00Z",
                )
                == expected
            )
        rows = bar_editions.read(con, "CL")[(7, session)]
        assert [(at, close) for at, *_, close in rows] == [
            (timestamp("2025-01-08T18:00:00Z"), 100),
            (timestamp("2025-01-10T18:00:00Z"), 102),
        ]
        assert con.execute(
            "SELECT first_fetched_at, fetched_at, revisions, request_id FROM futures_daily_bars"
        ).fetchone() == ("2025-01-08T18:00:00Z", "2025-01-13T18:00:00Z", 1, 3)


@pytest.mark.integration
def test_legacy_migration_witnesses_retained_editions_conservatively(memory_duckdb):
    from pathlib import Path

    migrations = Path("backend/storage/schema/ibkr/futures")
    con = memory_duckdb
    con.execute((migrations / "0001_futures.sql").read_text())
    con.execute("""
        INSERT INTO futures_history_runs (id, started_at, finished_at, status)
        VALUES (1, '2025-01-08T17:00:00Z', '2025-01-08T19:00:00Z', 'ok'),
               (2, '2025-01-09T17:00:00Z', '2025-01-09T19:00:00Z', 'ok');
        INSERT INTO futures_history_requests
          (id, run_id, requested_at, con_id, product, local_symbol, duration,
           what_to_show, use_rth, status)
        VALUES (1, 1, '2025-01-08T18:00:00Z', 7, 'CL', 'CLG5', '5 D', 'TRADES', 0, 'ok'),
               (2, 2, '2025-01-09T18:00:00Z', 7, 'CL', 'CLG5', '5 D', 'TRADES', 0, 'ok');
        INSERT INTO futures_daily_bars
          (con_id, session_date, what_to_show, use_rth, product, local_symbol, contract_id,
           delivery_month, expiration_date, "close", first_fetched_at, fetched_at, revisions, request_id)
        VALUES (7, '2025-01-06', 'TRADES', 0, 'CL', 'CLG5', 'CLG5', '2025-02', '2025-01-21',
                100, '2025-01-08T18:00:00Z', '2025-01-09T18:00:00Z', 0, 2),
               (7, '2025-01-07', 'TRADES', 0, 'CL', 'CLG5', 'CLG5', '2025-02', '2025-01-21',
                102, '2025-01-08T18:00:00Z', '2025-01-09T18:00:00Z', 1, 2);
    """)
    assert bar_editions.read(con, "CL") == {}
    con.execute((migrations / "0002_daily_bar_editions.sql").read_text())
    editions = bar_editions.read(con, "CL")
    original, revised = editions[(7, "2025-01-06")], editions[(7, "2025-01-07")]
    assert original[0][0] == timestamp("2025-01-08T19:00:00Z")
    assert original[0][-1] == 100
    assert revised[0][0] == timestamp("2025-01-09T19:00:00Z")
    assert revised[0][-1] == 102
    assert bar_editions.known(revised, timestamp("2025-01-09T18:59:59Z")) is None


def test_rolling_correlation_keeps_earlier_window_when_later_revision_arrives(
    tmp_path, monkeypatch
):
    dates = days(24)
    original = prices(dates)
    revised = prices(
        dates, {dates[10]: [edition(dates[10], 110), edition(dates[22], 400)]}
    )
    ng = prices(dates, con_id=2)
    markets = {"CL": original, "NG": ng}

    def futures(_root, market, _start, *, dated):
        assert dated
        return markets[market]

    monkeypatch.setattr(data, "futures", futures)
    params = dict(study="cross", start=dates[0], end=dates[-1], window="20")
    before = api.run(tmp_path, params, "save")
    markets["CL"] = revised
    after = api.run(tmp_path, params, "study")
    assert before["result"]["rolling"][:2] == after["rolling"][:2]
    assert before["result"]["rolling"][0]["value"] == pytest.approx(1)
    assert after["rolling"][-1]["value"] != pytest.approx(1)
    assert api.run(tmp_path, {"id": before["id"]}, "replay")["replay"]["matches"]


def test_strategy_keeps_execution_editions_while_conditional_revalues_outcomes(
    tmp_path, monkeypatch
):
    dates = days(12)
    original = prices(dates)
    revised = prices(
        dates, {dates[4]: [edition(dates[4], 104), edition(dates[8], 400)]}
    )
    current = original

    def futures(_root, _market, _start, *, dated):
        assert dated
        return current

    monkeypatch.setattr(data, "futures", futures)
    monkeypatch.setattr(
        data, "indicator_values", lambda *args, **kwargs: [(dates[2], 1)]
    )
    params = dict(start=dates[0], end=dates[-1], horizon="1", op="above", threshold="1")
    strategy = dict(params, study="strategy", bps="0")
    conditional = dict(params, study="conditional")
    before = api.run(tmp_path, strategy, "save")
    earlier = api.request(tmp_path, dict(conditional, end=dates[6]))
    current = revised
    after = api.request(tmp_path, strategy)
    assert before["result"] == after
    assert after["rows"][0]["result"] == pytest.approx(100 / 103)
    assert api.request(tmp_path, dict(conditional, end=dates[6])) == earlier
    assert api.request(tmp_path, conditional)["rows"][0]["result"] == pytest.approx(
        100 * (400 / 103 - 1)
    )
    assert api.run(tmp_path, {"id": before["id"]}, "replay")["replay"]["matches"]


def test_strategy_does_not_skip_first_entry_when_its_settlement_arrived_late(
    tmp_path, monkeypatch
):
    dates = days(12)
    stored = prices(dates, {dates[3]: [edition(dates[7], 103)]})
    monkeypatch.setattr(data, "futures", lambda *args, **kwargs: stored)
    monkeypatch.setattr(
        data, "indicator_values", lambda *args, **kwargs: [(dates[2], 1), (dates[7], 1)]
    )
    params = dict(
        study="strategy",
        start=dates[2],
        end=dates[-1],
        horizon="1",
        op="above",
        threshold="1",
        validation_start=dates[6],
    )
    run = api.run(tmp_path, params, "save")
    assert run["result"]["status"] == "missing"
    assert run["result"]["rows"] == []
    assert run["result"]["validation"]["development"]["result"]["status"] == "missing"
    assert len(run["result"]["validation"]["holdout"]["result"]["rows"]) == 1
    assert api.run(tmp_path, {"id": run["id"]}, "replay")["replay"]["matches"]

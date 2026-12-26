"""Regression cases for point-in-time joins, controls and saved CL studies."""

from datetime import date, datetime, timedelta, timezone

import pytest

from backend.analytics.quantlab import (
    api,
    options_data,
    options_study,
    validation,
)
from backend.markets.options.volatility.pipeline import parse_time


@pytest.mark.parametrize(
    "age,multiplier,eligible",
    [(600, 1000, True), (601, 1000, False), (600, 100, False), (601, None, False)],
)
def test_capture_age_and_terms(age, multiplier, eligible):
    at = parse_time("2026-10-15T17:02:55Z")
    row = dict(
        observed_future=16,
        future_con_id=16,
        quoted_future=16,
        market_data_type=1,
        underlying_feed=1,
        underlying_price_source="midpoint",
        multiplier=multiplier,
        future_multiplier=1000,
        future_price=61.1,
        last_tick_at=at - timedelta(seconds=age),
        captured_at=at,
        underlying_captured_at=at,
    )
    assert options_data.live_row(row, at - timedelta(hours=1), at) is eligible


def test_linked_underlying_may_follow_option_but_must_be_synced_and_available():
    start = parse_time("2026-10-15T17:00:00Z")
    finish = parse_time("2026-10-15T17:03:00Z")
    row = dict(
        observed_future=16,
        future_con_id=16,
        quoted_future=16,
        market_data_type=1,
        underlying_feed=1,
        underlying_price_source="midpoint",
        multiplier=1000,
        future_multiplier=1000,
        future_price=61.1,
        last_tick_at="2026-10-15T17:02:54Z",
        captured_at="2026-10-15T17:02:55Z",
        underlying_captured_at="2026-10-15T17:02:59Z",
    )
    assert options_data.live_row(row, start, finish)
    assert not options_data.live_row(
        dict(row, underlying_captured_at="2026-10-15T17:03:01Z"), start, finish
    )
    assert not options_data.live_row(dict(row, quoted_future=17), start, finish)
    assert not options_data.live_row(dict(row, last_tick_at=None), start, finish)


def test_matching_uses_same_side_bracket_and_ignores_a_gap_across_level():
    assert options_study.match_level(62, 60.5, [60, 61, 61.5, 62.5, 63]) == (
        61,
        63,
        0.5,
    )
    assert options_study.match_level(62, 61.4, [61, 63]) is None
    assert options_study.match_level(
        62, 61.4, [61.5, 62.25], match_roundness=False
    ) == (61.5, 62.25, 1 / 3)
    bars = [[60, 61, 59, 60, ""], [64, 65, 63, 63.5, ""]]
    assert not options_study.touch(62, bars)
    assert options_study.touch(63, bars)


def test_changes_use_only_same_contracts_and_adjacent_capture():
    at = "2026-10-15T17:03:00Z"

    def row(i, gex, vanna, charm):
        return dict(
            option_con_id=i,
            strike=70,
            right="C",
            option_expiry="20261117",
            trading_class="LO",
            multiplier=1000,
            future_price=70,
            open_interest=1,
            signed_gex_proxy=gex,
            gamma=0.1,
            gamma_source="model",
            iv=0.2,
            iv_source="model",
            vanna=vanna,
            charm=charm,
        )

    old = {i: row(i, 0, 5, 7) for i in range(10)}
    new = {i: row(i, 2, 8, 11) for i in range(1, 11)}
    changes, coverage = options_data.exposure_change((4, old), 5, new, at)
    assert changes == [18, 27, 36]
    assert coverage == {
        "compared": 9,
        "excluded": {"missing_current": 1, "missing_base": 1},
    }
    assert options_data.exposure_change((4, old), 6, new, at)[0] is None
    new[1]["iv_source"] = "bid_ask_mean"
    changes, coverage = options_data.exposure_change((4, old), 5, new, at)
    assert changes is None
    assert coverage["excluded"]["iv_source_mismatch"] == 1
    new[1]["multiplier"] = 500
    assert (
        options_data.exposure_change((4, old), 5, new, at)[1]["excluded"][
            "spec_mismatch"
        ]
        == 1
    )


def test_chronological_forecast_waits_for_label_vintage(monkeypatch):
    monkeypatch.setattr(options_study, "MIN_TRAIN", 2)
    first = date(2026, 10, 5)
    rows = []
    for i in range(5):
        day = first + timedelta(days=i)
        cutoff = datetime.combine(day, datetime.min.time(), timezone.utc)
        rows.append(
            dict(
                i=i,
                last=str(day),
                entry=str(day),
                session=str(day),
                cutoff=cutoff.isoformat(),
                labels_known=cutoff + timedelta(hours=8)
                if i != 1
                else cutoff + timedelta(days=10),
                changes=[i * 3, i**2, i**3],
                outcome=dict(actual=i / 100, baseline=[0.35, i, 0.003, 0.001]),
            )
        )
    forecasts = options_study.incremental(rows, 1, str(first + timedelta(days=2)))
    assert set(forecasts) == {3, 4}
    assert set(forecasts[3]) == set(options_study.FEATURES)
    assert all(min(pair) >= 0 for pair in forecasts[3].values())


def test_forecast_uses_capture_features_and_then_known_training(monkeypatch):
    monkeypatch.setattr(options_study, "MIN_TRAIN", 1)
    captured = dict(
        horizon=1,
        iv=0.35,
        rv={"momentum": 0.04, "daily": 0.003, "intraday": 0.001},
        spot=100,
        strikes=[],
        flip=None,
        crossings=0,
        changes=[1, 2, 3],
    )
    earlier = dict(
        captured,
        i=0,
        session="2025-01-06",
        entry="2025-01-06",
        last="2025-01-06",
        bars=None,
        bar_editions=[
            [
                ["2025-01-06T22:00:00Z", 100, 103, 99, 102],
                ["2025-01-08T22:00:00Z", 0, 103, 0, 102],
            ]
        ],
    )
    holdout = dict(
        captured,
        i=1,
        session="2025-01-07",
        entry="2025-01-07",
        last="2025-01-07",
        cutoff="2025-01-07T10:00:00Z",
        bars=[[100, 121, 99, 105, "2025-01-07T22:00:00Z"]],
    )
    revised = dict(holdout, bars=[[120, 121, 99, 105, "2025-01-08T22:00:00Z"]])
    original_outcome = options_study.observed(holdout)
    revised_outcome = options_study.observed(revised)
    assert (
        original_outcome["baseline"]
        == revised_outcome["baseline"]
        == [0.35, 0.04, 0.003]
    )
    assert original_outcome["actual"] != revised_outcome["actual"]

    def training(record):
        rows = options_study.outcomes({"records": [earlier, record]})
        assert rows[0]["outcome"] == {}
        return list(options_study.forecast_samples(rows, 1, "2025-01-07"))[0][1]

    assert training(holdout) == training(revised)
    assert training(holdout)[0]["outcome"]["actual"] == pytest.approx(0.0198026273)


def test_inference_uses_disjoint_windows():
    observations = [(i, i % 2, 0.0) for i in range(25)]
    daily = validation.paired_comparison(observations, 1, minimum=20)
    weekly = validation.paired_comparison(observations, 5, minimum=20)
    assert daily["nonoverlap"] == 25 and daily["ci95"] is not None
    assert weekly["nonoverlap"] == 5 and weekly["ci95"] is None


def test_save_keeps_cutoff_and_replays_frozen_options_input(tmp_path, monkeypatch):
    data = dict(coverage={"selected_dates": ["2026-10-13", "2026-10-16"]}, records=[])
    monkeypatch.setattr(options_data, "load", lambda *args: data)
    request = dict(study="cl_options", start="2026-10-12", end="2026-10-20")
    run = api.run(tmp_path, request, "save")
    assert run["parameters"]["validation_start"] == "2026-10-16"
    assert run["result"]["family_size"] == 216
    assert run["result"]["buckets"][0]["holdout"]["n"] == 0

    def unavailable(*args):
        pytest.fail("Replay tried to read live databases")

    monkeypatch.setattr(options_data, "load", unavailable)
    replay = api.run(tmp_path, {"id": run["id"]}, "replay")
    assert replay["replay"]["matches"]
    assert replay["inputs"]["cl_options"] == data


def test_coverage_counts_newly_matured_outcomes_and_rerun_retains_holdout(
    tmp_path, monkeypatch
):
    today = date.today()
    days = options_data.sessions(str(today - timedelta(days=80)), str(today))
    start, split, end = days[0], days[-35], days[-20]

    def inputs(_root, first, last):
        records = []
        for i, day in enumerate(days[:-1]):
            if first <= day <= last:
                entry = days[i + 1]
                records.append(
                    dict(
                        i=i + 1,
                        session=day,
                        entry=entry,
                        last=entry,
                        horizon=1,
                        expiry_family="monthly",
                        spot=70.0,
                        iv=0.25,
                        rv=None,
                        strikes=[],
                        flip=None,
                        crossings=0,
                        expiry="20990101",
                        bars=[[70, 71, 69, 70, f"{entry}T20:00:00Z"]]
                        if entry <= last
                        else None,
                    )
                )
        selected_dates = [r["session"] for r in records]
        if records:
            row = records[-1]
            records.append(
                dict(
                    i=row["i"],
                    session=row["session"],
                    entry=row["entry"],
                    last=row["last"],
                    horizon=1,
                    expiry_family="weekly",
                    expiry=None,
                    bars=row["bars"],
                )
            )
        return dict(
            coverage={"selected_dates": selected_dates},
            records=records,
            exposure_comparison_version=options_data.EXPOSURE_COMPARISON_VERSION,
        )

    monkeypatch.setattr(options_data, "load", inputs)
    prior = api.run(
        tmp_path,
        dict(study="cl_options", start=start, end=end, validation_start=split),
        "save",
    )
    evaluate = options_study.evaluate

    def unexpected_fit(*args):
        pytest.fail("Coverage invoked a study fit")

    monkeypatch.setattr(options_study, "evaluate", unexpected_fit)
    coverage = api.run(tmp_path, {}, "coverage")
    assert coverage["can_rerun"]
    assert coverage["id"] == prior["id"]
    assert coverage["last_study_at"] == prior["created_at"]
    assert coverage["validation_start"] == split
    assert coverage["new_eligible"] == 19
    row = next(
        r
        for r in coverage["rows"]
        if (r["expiry"], r["horizon"], r["regime"], r["metric"])
        == ("monthly", 1, "all", "move_range_coverage")
    )
    assert row["eligible"] == row["independent"] == 34
    assert row["new_eligible"] == row["new_independent"] == 19
    assert row["ready"] and coverage["ready"]
    assert all(r["eligible"] == 0 for r in coverage["rows"] if r["expiry"] == "weekly")

    monkeypatch.setattr(options_study, "evaluate", evaluate)
    updated = api.run(tmp_path, {"id": prior["id"]}, "rerun")
    assert updated["id"] != prior["id"]
    assert updated["parameters"]["end"] == str(today)
    assert updated["parameters"]["validation_start"] == split
    assert api.run(tmp_path, {"id": prior["id"]}, "replay")["replay"]["matches"]


def test_exact_delivery_training_selects_the_edition_before_each_cutoff():
    before = parse_time("2026-10-15T17:00:00Z")
    revision = parse_time("2026-10-16T17:00:00Z")
    original = [60, 61, 59, 60]
    revised = [60, 62, 59, 62]
    row = dict(
        bar_editions=[
            [[before.isoformat(), *original], [revision.isoformat(), *revised]]
        ],
        spot=60,
        horizon=1,
        iv=None,
        rv=None,
        strikes=[],
        flip=None,
    )
    assert options_study.outcome_as_of(row, before) == {}
    assert options_study.outcome_as_of(row, revision)["actual"] == 0
    assert (
        options_study.outcome_as_of(row, revision + timedelta(seconds=1))["actual"] > 0
    )


@pytest.mark.integration
def test_capture_and_coverage_require_completion_by_study_cutoff(
    memory_duckdb, monkeypatch
):
    from backend.markets.options.duck import Connection

    memory_duckdb.execute("""
        CREATE TABLE ibkr_run_sources(run_id INTEGER);
        CREATE TABLE ibkr_ingest_runs(run_id INTEGER, marker VARCHAR);
        CREATE TABLE option_snapshot_runs (
            id INTEGER, symbol VARCHAR, trading_date VARCHAR, started_at VARCHAR,
            finished_at VARCHAR, status VARCHAR, market_data_type INTEGER, config VARCHAR,
            contracts_requested INTEGER, contracts_qualified INTEGER, oi_trading_date VARCHAR,
            selected_futures VARCHAR
        );
        CREATE TABLE option_expiry_snapshots (
            run_id INTEGER, trading_date VARCHAR, symbol VARCHAR, usable INTEGER
        );
        INSERT INTO option_snapshot_runs VALUES
            (1, 'CL', '2026-10-16', '2026-10-16T18:00:00Z', '2026-10-16T19:00:00Z',
             'ok', 1, '{}', 100, 100, '2026-10-15', '[]'),
            (2, 'CL', '2026-10-16', '2026-10-16T18:00:00Z', '2026-10-17T04:00:00Z',
             'ok', 1, '{}', 100, 100, '2026-10-15', '[]');
        INSERT INTO option_expiry_snapshots VALUES
            (1, '2026-10-16', 'CL', 1), (2, '2026-10-16', 'CL', 1);
    """)
    monkeypatch.setattr(options_data, "run_scope", lambda _: {"full_chain": True})
    db = Connection(memory_duckdb)
    days = ["2026-10-16", "2026-10-19"]
    selected, coverage = options_data.capture_runs(db, days, days[0], days[0])
    assert selected[days[0]][0]["id"] == 1
    assert coverage["runs"] == coverage["usable_runs"] == 1
    later, later_coverage = options_data.capture_runs(db, days, days[0], "2026-10-17")
    assert later[days[0]][0]["id"] == 2
    assert later_coverage["runs"] == later_coverage["usable_runs"] == 2
    memory_duckdb.execute("INSERT INTO ibkr_run_sources VALUES (2)")
    earlier, coverage = options_data.capture_runs(db, days, days[0], "2026-10-17")
    assert earlier[days[0]][0]["id"] == 1
    assert coverage["runs"] == coverage["usable_runs"] == 1


def test_signed_exact_delivery_bar_requires_receipt_and_keeps_dollar_level_outcomes():
    cutoff = parse_time("2020-04-20T21:00:00Z")
    received = parse_time("2020-04-20T20:00:00Z")
    editions = [(received, 17.73, 18.0, -40.32, -37.63)]
    assert options_data.select_bar(editions, received) is None
    bar = options_data.select_bar(editions, cutoff)
    assert bar[:4] == [17.73, 18.0, -40.32, -37.63]
    result = options_study.observed(
        dict(bars=[bar], spot=17.73, horizon=1, iv=0.5, rv=None, strikes=[], flip=None)
    )
    assert result["return_status"] == "non_positive_price"
    assert "actual" not in result
    assert "move_range_coverage" not in result["pairs"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "initial_multiplier, metadata_at, expiry_at, eligible, gamma_legs",
    [
        (None, None, None, 0, None),
        (1000, "2026-10-13T18:59:59.999999Z", None, 1, 2),
        (1000, "2026-10-13T19:00:00Z", None, 0, None),
        (1000, "2026-10-13T19:00:00.000001Z", None, 0, None),
        (1000, None, "2026-10-13T19:00:00.000001Z", 1, 1),
    ],
)
def test_options_cutoff(
    tmp_path, request, initial_multiplier, metadata_at, expiry_at, eligible, gamma_legs
):
    """P0 reproduction: a metadata refresh cannot rewrite a closed CLZ6 holdout."""
    from backend import storage
    from backend.markets.options.analytics.snapshots import refresh_catalog
    from tests.test_options_gamma import Z6, Fixture
    from tests.test_options_portfolio import fut

    fx = Fixture(tmp_path)
    request.addfinalizer(fx.store.close)
    day = "2026-10-13"
    at = day + "T19:00:00.000Z"
    ident = dict(
        con_id=Z6,
        local_symbol="CLZ6",
        last_trade_date="20261120",
        contract_month="202612",
    )
    fx.store.upsert_futures(
        [fut(Z6, "CL", "CLZ6", "202612", "20261120", initial_multiplier)],
        metadata_at or day + "T18:00:00Z",
    )
    run = fx.run(day, {})
    fx.store.update_run(
        run,
        market_data_type=1,
        selected_futures=[ident],
        contracts_requested=2,
        contracts_qualified=2,
        oi_trading_date="2026-10-12",
    )
    quote = fx.store.insert_underlying_quote(run, Z6, at, {"market_data_type": 1}, {})
    with fx.store.write() as con:
        # One leg uses its own multiplier. The other needs witnessed expiry terms.
        con.execute(
            """UPDATE option_contracts SET last_seen_at=?,
               multiplier=CASE WHEN "right"='C' THEN 1000 END WHERE expiry_id=?""",
            [at, fx.z_lo],
        )
        con.execute(
            "UPDATE option_expiries SET last_seen_at=? WHERE id=?",
            [expiry_at or at, fx.z_lo],
        )
    fx.store.save_observations(
        [
            dict(
                run_id=run,
                option_contract_id=fx.contracts[(fx.z_lo, 100.0, side)],
                captured_at=at,
                trading_date=day,
                underlying_con_id=Z6,
                underlying_price=100,
                status="partial",
                attempts=1,
                raw="{}",
                open_interest=500,
                model_gamma=0.04,
                model_delta=delta,
                model_iv=0.4,
                last_tick_at=at,
                market_data_type=1,
                bid=4.99,
                ask=5.01,
                underlying_quote_id=quote,
                underlying_price_source="midpoint",
            )
            for side, delta in zip("CP", (0.5, -0.5), strict=True)
        ]
    )
    refresh_catalog(fx.db)
    fx.db.close()
    with storage.for_root(tmp_path).database("ibkr").write() as con:
        con.execute(
            """INSERT INTO futures_daily_bar_editions
                (con_id,session_date,what_to_show,use_rth,product,revision,"open",high,low,"close",first_seen_at)
                VALUES (?, '2026-10-14','TRADES',0,'CL',0,100,111,99,110,'2026-10-14T20:00:00Z')""",
            [Z6],
        )
    params = dict(
        study="cl_options", start="2026-10-12", end="2026-10-14", validation_start=day
    )

    def save():
        result = api.run(tmp_path, params, "save")
        audit = next(
            row
            for row in result["result"]["audits"]
            if row["horizon"] == 1 and row["expiry_family"] == "monthly"
        )
        estimate = result["result"]["buckets"][0]["holdout"]["estimates"][
            "move_range_coverage"
        ]
        assert estimate["n"] == eligible
        assert audit["gamma_legs"] == gamma_legs
        if eligible:
            assert audit["iv"] == pytest.approx(0.40644, abs=1e-5)
            assert audit["straddle"] == (
                pytest.approx(10.0) if gamma_legs == 2 else None
            )
        return result

    prior = save()
    fx.store.upsert_futures(
        [
            fut(
                Z6,
                "CL",
                "CLZ6",
                "202612",
                "20261120",
                1000 if initial_multiplier is None else 100,
            )
        ],
        "2026-10-16T19:00:00Z",
    )
    with fx.store.write() as con:
        con.execute(
            "UPDATE option_contracts SET multiplier=100, details=?, last_seen_at=? WHERE expiry_id=?",
            ['{"priceMagnifier": 100}', "2026-10-16T19:00:00Z", fx.z_lo],
        )
        con.execute(
            "UPDATE option_expiries SET multiplier=100, last_seen_at=? WHERE id=?",
            ["2026-10-16T19:00:00Z", fx.z_lo],
        )
    corrected = fut(Z6, "CL", "CLZ6", "202612", "20261119", 1000)
    fx.store.upsert_futures([corrected], "2026-10-17T19:00:00Z")
    fx.store.upsert_futures(
        [fut(Z6, "CL", "CLZ6", "202612", "20261120", 1000)],
        "2026-10-15T19:00:00Z",
    )
    for name in ("options", "ibkr"):
        with fx.store.read(name) as con:
            assert (
                con.scalar(
                    "SELECT last_trade_date FROM futures_contracts WHERE con_id=?", [Z6]
                )
                == "20261119"
            )
    later = save()
    replay = api.run(tmp_path, {"id": prior["id"]}, "replay")
    assert replay["replay"]["matches"]
    assert prior["result"] == later["result"]
    assert prior["inputs_sha256"] == later["inputs_sha256"]
    if eligible:
        record = next(
            row
            for row in replay["inputs"]["cl_options"]["records"]
            if row["horizon"] == 1 and row["expiry_family"] == "monthly"
        )
        assert record["strikes"] == ([[100.0, 4_000_000.0]] if gamma_legs == 2 else [])
        assert record["future_terms"]["multiplier"] == 1000
        assert record["option_last_trade_at"] == "2026-11-17T14:30:00-05:00"

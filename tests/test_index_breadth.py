from datetime import UTC, date, datetime, timedelta

import pytest

from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.etfs import snapshot
from backend.markets.equities.index_breadth import (
    breadth_point,
    build,
    cohort_history,
    concentration,
    fund_members,
    session_returns,
)
from backend.storage import for_root


def test_snapshot_metrics_require_the_exact_sessions_and_strict_breakouts():
    sessions = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(253)]
    prices = {
        "up": dict(zip(sessions, [100] * 252 + [110], strict=True)),
        "down": dict(zip(sessions, [100] * 252 + [90], strict=True)),
        "flat": dict.fromkeys(sessions, 100),
        "gap": dict.fromkeys([*sessions[:-2], sessions[-1]], 100),
        "short": {sessions[-1]: 100},
    }
    returns = session_returns(prices, sessions[-1], sessions[-2])
    point = breadth_point(prices, sessions, returns)
    assert (point["priced"], point["comparable"], point["range_coverage"]) == (5, 3, 3)
    assert (point["advancing"], point["declining"], point["unchanged"]) == (1, 1, 1)
    assert (point["new_highs"], point["new_lows"], point["net_advances"]) == (1, 1, 0)
    assert point["ma200"] == dict(eligible=3, above=1, percent=100 / 3)
    assert point["equal_return"] == pytest.approx(0)


def test_cohort_history_begins_after_availability_and_resets_at_price_gaps():
    sessions = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(84)]
    values = dict(zip(sessions, range(1, 85), strict=True))
    values[sessions[40]] = 10
    del values[sessions[41]]
    history = cohort_history({"a": values}, 1, sessions, sessions[1])
    points = {point["date"]: point for point in history}

    assert sessions[1] not in points
    assert points[sessions[2]]["ad_line"] == 1
    assert points[sessions[39]]["oscillator"] is None
    assert points[sessions[40]]["ad_line"] == 37
    assert points[sessions[40]]["oscillator"] == pytest.approx(-0.1)
    assert points[sessions[40]]["summation"] == pytest.approx(-0.1)
    assert points[sessions[41]]["ad_line"] is None
    assert points[sessions[42]]["ad_line"] is None
    assert points[sessions[43]]["ad_line"] == 1
    assert points[sessions[81]]["oscillator"] == 0
    assert all(
        point["ad_line"] is None
        for point in cohort_history({"a": values}, 2, sessions, sessions[1])
    )


def test_missing_or_nonfinite_returns_never_count_toward_cohort_coverage():
    sessions = ["2026-01-02", "2026-01-05"]
    prices = {
        "valid": dict.fromkeys(sessions, 10.0),
        "null": dict(zip(sessions, [10.0, None], strict=True)),
        "nan": dict(zip(sessions, [float("nan"), 10.0], strict=True)),
        "infinite_return": dict(zip(sessions, [1e-300, 1e300], strict=True)),
        "zero": dict(zip(sessions, [0.0, 10.0], strict=True)),
    }
    assert session_returns(prices, sessions[1], sessions[0]) == {"valid": 0.0}
    point = cohort_history(prices, len(prices), sessions, "2026-01-02")[0]
    assert point["comparable"] == 1
    assert point["covered_sessions"] == 0
    assert point["ad_line"] is point["oscillator"] is point["summation"] is None
    assert cohort_history({}, 0, sessions, "2026-01-02") == []


def test_weighted_contributions_keep_uncovered_weight_and_signed_leaders():
    positions = [
        dict(id="a", weight=10),
        dict(id="b", weight=20),
        dict(id=None, weight=40),
        dict(id="c", weight=None),
    ]
    metrics = concentration(positions, {"a": 5, "b": -2, "c": 99})
    assert metrics["weight"] == metrics["top5"] == 70
    assert metrics["covered_weight"] == 30
    assert metrics["covered"] == 2
    assert metrics["effective_count"] == pytest.approx(70**2 / (10**2 + 20**2 + 40**2))
    assert metrics["total"] == pytest.approx(0.1)
    assert metrics["weighted_return"] == pytest.approx(1 / 3)
    assert metrics["equal_return"] == 1.5
    assert [row["id"] for row in metrics["leaders"]] == ["a"]
    assert [row["id"] for row in metrics["laggards"]] == ["b"]


def test_fund_membership_uses_security_identity_and_counts_unmapped_rows():
    catalog = load_catalog()
    listings = {item_id: catalog[item_id] for item_id in ("301", "302")}
    cusips = {"301": "037833100", "302": "594918104"}
    row = dict(
        name="Holding",
        ticker=None,
        cusip=None,
        isin=None,
        asset="EC",
        quantity=1,
        weight=2,
    )
    positions = [
        dict(row, isin="US0378331005"),
        dict(row, cusip="037833100"),
        dict(row, cusip="111111111", ticker="MSFT"),
        dict(row, asset="DBT", weight=100),
        dict(row, quantity=-10),
    ]
    members = fund_members(positions, listings, cusips)
    assert [(member["id"], member["weight"]) for member in members] == [
        ("301", 4),
        (None, 2),
    ]


@pytest.mark.integration
def test_archived_filing_cohort_and_price_history_are_read_without_lookahead(
    tmp_path, monkeypatch
):
    catalog = load_catalog()
    monkeypatch.setattr(
        "backend.markets.equities.index_breadth.crosswalk",
        lambda root, catalog: (
            None,
            {"301": catalog["301"]},
            {"301": "037833100"},
            None,
        ),
    )
    db = for_root(tmp_path).database("equities")
    with db.write() as con:
        con.execute("""
            INSERT INTO etf_holdings_snapshots VALUES
                ('DIA', '2026-09-30', 'SEC N-PORT', '2026-11-02', 'eligible'),
                ('DIA', '2026-10-31', 'SEC N-PORT', '2026-12-31', 'future-filing'),
                ('DIA', '2026-11-30', 'Other', '2026-12-02', 'other-source')
        """)
        con.execute("""
            INSERT INTO etf_holdings (symbol, date, source, row_id, name, cusip, asset, weight)
            VALUES ('DIA', '2026-09-30', 'SEC N-PORT', 'p1', 'Apple', '037833100', 'EC', 9)
        """)
    days = ("2026-11-02", "2026-11-03", "2026-12-09", "2026-12-10")
    bars = [{"date": day, "close": 100 + i} for i, day in enumerate(days)]
    monkeypatch.setattr(
        "backend.markets.equities.index_breadth.daily_bars",
        lambda con, ids: {
            "301": bars,
            "ibkr-73128548": [*bars, {"date": "2026-12-11", "close": 104}],
        },
    )
    with db.read() as con:
        legacy, _ = snapshot(con, "DIA")
        result = build(
            tmp_path, catalog, con, "INDU", datetime(2026, 12, 14, tzinfo=UTC)
        )

    assert legacy["accession"] == "other-source"
    assert result["holdings_snapshot"]["accession"] == "eligible"
    assert result["history"][0]["date"] == "2026-11-03"
    assert result["history"][0]["ad_line"] == 1
    assert result["history"][-1]["ad_line"] is None
    assert result["date"] == "2026-12-10" and result["prior"] == "2026-12-09"
    assert result["expected"] == result["benchmark_session"] == "2026-12-11"
    assert result["latest_close_count"] == 0
    assert result["breadth"]["advancing"] == result["breadth"]["comparable"] == 1
    assert result["concentration"]["date"] == result["date"]
    assert result["concentration"]["covered_weight"] == 9
    assert result["historical_membership_verified"] is False

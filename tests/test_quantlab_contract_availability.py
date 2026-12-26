from dataclasses import replace
from math import isnan
from pathlib import Path
from shutil import copyfile

import pytest

from backend import storage
from backend.analytics.quantlab import analog_features, api, data, saved, studies
from backend.analytics.quantlab.dated_prices import DatedPrices
from backend.markets.energy.pit import timestamp
from backend.markets.pricing.contract_editions import ContractHistory
from backend.markets.options.models import FutureContract
from backend.markets.options.store import OptionsStore
from backend.markets.pricing.bar_editions import day_cutoff

JAN_6, JAN_7, JAN_8, JAN_9 = (f"2025-01-0{day}" for day in range(6, 10))
FEB = FutureContract(
    20, "NG", "NGG5", "NYMEX", "USD", "202502", "20250129", 10000, "NG"
)
EVENTS = dict(study="events", market="NG", start=JAN_6, end=JAN_8)


def insert_bars(db, rows):
    with db.write() as con:
        con.executemany(
            """
            INSERT INTO futures_daily_bar_editions
                (con_id, session_date, what_to_show, use_rth, product, revision,
                 "close", first_seen_at)
            VALUES (?, ?, 'TRADES', 0, 'NG', 0, ?, ?)
        """,
            rows,
        )


@pytest.fixture
def market(tmp_path, monkeypatch, request):
    (tmp_path / "config").mkdir()
    copyfile(
        Path("config/contract_prices.json"), tmp_path / "config/contract_prices.json"
    )
    store = OptionsStore(root=tmp_path)
    db = storage.for_root(tmp_path).database("ibkr")
    store.upsert_futures(
        [
            replace(
                FEB,
                con_id=1,
                local_symbol="NGF5",
                contract_month="202501",
                last_trade_date="20241227",
            ),
            *([] if getattr(request, "param", None) == "missing" else [FEB]),
            replace(
                FEB,
                con_id=30,
                local_symbol="NGH5",
                contract_month="202503",
                last_trade_date="20250226",
            ),
            replace(
                FEB,
                con_id=40,
                local_symbol="NGJ5",
                contract_month="202504",
                last_trade_date="20250327",
            ),
        ],
        "2024-12-01T22:00:00Z",
    )
    insert_bars(
        db,
        [
            (20, JAN_6, 100, JAN_6 + "T22:00:00Z"),
            (20, JAN_7, 100, JAN_7 + "T22:00:00Z"),
            (20, JAN_8, 102, JAN_8 + "T22:00:00Z"),
            (30, JAN_8, 90, JAN_8 + "T22:00:00Z"),
        ],
    )
    monkeypatch.setattr(
        data, "event_dates", lambda *args, **kwargs: [(JAN_7, "Publisher")]
    )
    yield tmp_path, store, db
    store.close()


@pytest.mark.integration
def test_late_discovery_cannot_change_strict_study_or_saved_inputs(market):
    root, store, db = market
    before = api.run(root, EVENTS, "save")
    assert before["result"]["rows"][0]["values"]["1"] == pytest.approx(2)
    curve = analog_features.curve_points(root, "NG", JAN_6, JAN_8)
    assert curve[0]["value"] == 12

    # A competing identity sorts ahead of the original February contract.
    # Its first sighting is exactly at the exclusive study boundary.
    store.upsert_futures([replace(FEB, con_id=10)], day_cutoff(JAN_8).isoformat())
    insert_bars(
        db,
        [
            (10, "2024-12-27", 90, JAN_9 + "T22:00:00Z"),
            (10, JAN_7, 101, JAN_9 + "T22:00:00Z"),
            (10, JAN_9, 104, JAN_9 + "T22:00:00Z"),
        ],
    )
    after = api.run(root, EVENTS, "save")
    assert after["result"] == before["result"]
    assert after["inputs_sha256"] == before["inputs_sha256"]
    assert api.run(root, {"id": before["id"]}, "replay")["replay"]["matches"]
    assert api.run(root, {"id": after["id"]}, "replay")["replay"]["matches"]
    assert analog_features.curve_points(root, "NG", JAN_6, JAN_8) == curve

    prices = data.listed_futures(root, "NG", dated=True).through(JAN_9)
    i = prices.index[JAN_7]
    assert prices.contract_at(i, day_cutoff(JAN_8)) == 20
    assert prices.contract_at(i, day_cutoff(JAN_9)) == 10
    assert studies.outcome(prices, i, 1, JAN_8) == pytest.approx(2)
    assert studies.outcome(prices, i, 1, JAN_9) is None
    chronological = prices.as_traded(JAN_9)
    assert chronological.price[i] == 100
    assert chronological.trade_ret[i + 1] == pytest.approx(data.ratio_return(100, 102))
    assert chronological.roll[prices.index[JAN_9]]


@pytest.mark.integration
def test_metadata_editions_keep_historical_roll_and_outgoing_contract_return(market):
    root, store, db = market
    before = data.listed_futures(root, "NG", dated=True).through(JAN_8)
    # Last trade January 15 puts the five-session roll at the January 8 close.
    corrected = replace(FEB, last_trade_date="20250115")
    store.upsert_futures([corrected], JAN_9 + "T16:00:00Z")
    store.upsert_futures([corrected], JAN_9 + "T17:00:00Z")
    historical = data.listed_futures(root, "NG", dated=True).through(JAN_8)
    assert saved.encode_prices(historical) == saved.encode_prices(before)

    after = data.listed_futures(root, "NG", dated=True).through(JAN_9)
    entry, switch = after.index[JAN_7], after.index[JAN_8]
    assert after.held[entry : switch + 1] == [20, 30]
    assert after.prices.roll[switch]
    assert after.mark(switch, day_cutoff(JAN_9)) == 90
    assert studies.outcome(after, entry, 1, JAN_9) == pytest.approx(2)
    assert after.mark(switch, day_cutoff(JAN_8)) == 102
    assert not after.as_traded(JAN_9).roll[switch]
    assert len(after.identities.versions[20]) == 2

    roundtrip = saved.decode_prices(saved.encode_prices(after))
    assert roundtrip.mark(switch, day_cutoff(JAN_8)) == 102
    assert roundtrip.mark(switch, day_cutoff(JAN_9)) == 90
    assert studies.outcome(roundtrip, entry, 1, JAN_9) == pytest.approx(2)


@pytest.mark.integration
@pytest.mark.parametrize(
    "market, disqualified",
    [("missing", False), ("disqualified", True)],
    indirect=["market"],
)
def test_february_gap_and_restoration_respect_cutoffs(market, disqualified):
    root, store, db = market
    if disqualified:
        qualified = api.run(root, EVENTS, "save")
        store.upsert_futures([replace(FEB, multiplier=5000)], JAN_7 + "T15:00:00Z")
        unchanged = api.run(root, EVENTS, "save")
        assert unchanged["result"] == qualified["result"]
        assert unchanged["inputs_sha256"] == qualified["inputs_sha256"]

        # An edition without a verified last-trade date still opens a gap.
        store.upsert_futures([replace(FEB, last_trade_date="")], JAN_7 + "T16:00:00Z")
    insert_bars(
        db,
        [
            (30, JAN_6, 90, JAN_6 + "T22:00:00Z"),
            (30, JAN_7, 91, JAN_7 + "T22:00:00Z"),
            (20, JAN_9, 103, JAN_9 + "T22:00:00Z"),
        ],
    )
    before = api.run(root, EVENTS, "save")
    result = before["result"]
    assert result["coverage"]["expected"] == 3
    assert result["coverage"]["observed"] == 0
    assert result["coverage"]["unverified_contract_sessions"] == 3
    assert result["rows"][0]["values"]["1"] is None

    # A February bar and a March identity with complete observations cannot
    # stand in for the February identity at an earlier cutoff.
    store.upsert_futures([FEB], day_cutoff(JAN_8).isoformat())
    again = api.run(root, EVENTS, "save")
    assert again["inputs_sha256"] == before["inputs_sha256"]
    assert again["result"] == result
    assert api.run(root, {"id": before["id"]}, "replay")["replay"]["matches"]

    restored = api.request(root, dict(EVENTS, end=JAN_9))
    assert restored["rows"][0]["values"]["1"] == pytest.approx(2)
    assert restored["coverage"]["observed"] == 4
    prices = data.listed_futures(root, "NG", dated=True).through(JAN_9)
    i = prices.index[JAN_7]
    assert prices.contract_at(i, day_cutoff(JAN_8)) is None
    assert prices.contract_at(i, day_cutoff(JAN_9)) == FEB.con_id
    chronological = prices.as_traded(JAN_9)
    assert isnan(chronological.price[i])
    if disqualified:
        assert chronological.price[prices.index[JAN_6]] == 100


def roll_prices(market, deliveries, bars, start=JAN_7, end=JAN_9):
    editions = {
        (cid, day): [(timestamp(day + "T22:00:00Z"), close)]
        for cid, day, close in bars
        if start <= day <= end
    }
    identities = {
        cid: [
            (
                timestamp("2024-01-01T00:00:00Z"),
                dict(con_id=cid, delivery_month=month, expiration_date=expiry),
            )
        ]
        for cid, (month, expiry) in enumerate(deliveries, 1)
    }
    return DatedPrices.from_editions(editions, identities, market=market, day=end)


@pytest.mark.parametrize("missing", [None, "incoming", "outgoing"])
def test_monthly_roll_requires_both_closes_and_keeps_outgoing_return(missing):
    deliveries = [
        ("2025-01", "2024-12-27"),
        ("2025-02", "2025-01-15"),
        ("2025-03", "2025-02-26"),
    ]
    bars = [(2, JAN_7, 100), (3, JAN_9, 95)]
    if missing != "incoming":
        bars.append((3, JAN_8, 90))
    if missing != "outgoing":
        bars.append((2, JAN_8, 102))
    prices = roll_prices("NG", deliveries, bars)
    cutoff = day_cutoff(JAN_9)
    coverage = studies.price_coverage(prices, JAN_7, JAN_9)
    assert prices.held == [2, 3, 3]
    assert prices.prices.roll.tolist() == [False, True, False]
    assert "unverified_contract_sessions" not in coverage
    other = data.level_series(prices.sessions, {JAN_7: 200, JAN_8: 203, JAN_9: 210})
    cross = studies.cross_market(prices, other, JAN_7, JAN_9, 2)
    if missing:
        assert coverage["missing_roll_close_sessions"] == 1
        assert prices.returns(0, 1, cutoff) == [None]  # Also used by analog volatility.
        assert prices.window(0, 2, cutoff) is None
        assert isnan(prices.as_traded(JAN_9).trade_ret[1])
        assert all(pair["date"] != JAN_8 for pair in cross["pairs"])
    else:
        legacy = DatedPrices(
            prices.prices,
            prices.held,
            prices.versions,
            ContractHistory(prices.identities.versions),
        )
        expected = [data.ratio_return(100, 102), data.ratio_return(90, 95)]
        assert prices.window(0, 2, cutoff) == expected
        assert prices.window(0, 2, cutoff) == legacy.window(0, 2, cutoff)
        assert prices.as_traded(JAN_9).trade_ret[1:].tolist() == expected
        assert coverage == studies.price_coverage(legacy, JAN_7, JAN_9)
        assert studies.event_study(prices, [(JAN_8, "Publisher")], JAN_7, JAN_9) == (
            studies.event_study(legacy, [(JAN_8, "Publisher")], JAN_7, JAN_9)
        )
        assert cross == studies.cross_market(legacy, other, JAN_7, JAN_9, 2)
        assert "missing_roll_close_sessions" not in coverage


@pytest.mark.parametrize(
    "market, deliveries, accepted",
    [
        ("ZC", ("2024-12", "2025-03", "2025-05"), True),
        ("ZS", ("2024-11", "2025-01", "2025-03"), True),
        ("CL", ("2024-12", "2025-01", "2025-02"), True),
        ("MCL", ("2024-12", "2025-01", "2025-02"), True),
        ("GC", ("2024-12", "2025-01", "2025-02"), True),
        ("SI", ("2024-12", "2025-01", "2025-02"), True),
        ("GC", ("2024-12", "2025-02", "2025-04"), False),
        ("SI", ("2024-12", "2025-01", "2025-03"), False),
        ("ZC", ("2024-12", "2025-03", "2025-07"), False),
        ("NG", ("2024-12", "2025-01", "2025-03"), False),
        ("SR3", ("2024-12", "2025-03", "2025-06"), False),
    ],
)
def test_adjacency_follows_the_root_delivery_schedule(market, deliveries, accepted):
    prices = roll_prices(
        market,
        list(zip(deliveries, ("2024-12-27", "2025-01-15", "2025-03-26"))),
        [(2, JAN_7, 100), (2, JAN_8, 102), (3, JAN_8, 90)],
        end=JAN_8,
    )
    coverage = studies.price_coverage(prices, JAN_7, JAN_8)
    if accepted:
        assert prices.held == [2, 3]
        assert studies.outcome(prices, 0, 1, JAN_8) == pytest.approx(2)
    else:
        assert prices.held[-1] is None
        assert coverage["unverified_contract_sessions"] >= 1
        assert studies.outcome(prices, 0, 1, JAN_8) is None
    assert coverage.get("unsupported_contract_schedule", False) == (market == "SR3")

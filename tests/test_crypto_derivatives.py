from dataclasses import replace
from decimal import Decimal
from io import StringIO

import pytest

import backend.storage as storage
from backend.markets.crypto.archive import hyperliquid_context
from backend.markets.crypto.derivatives import FIVE, flow_series, response, usd_value
from backend.markets.crypto.model import (
    DAY,
    HOUR,
    INSTRUMENTS,
    MINUTE,
    USD_REFERENCES,
    bar,
    context,
    derivative,
    funding,
    interest,
    iso_ms,
    liquidation,
)
from backend.markets.crypto.store import append, append_liquidations
from backend.markets.crypto.streams import updates

BTC = {
    item.exchange: item
    for item in INSTRUMENTS
    if item.market == "perp" and item.base == "BTC"
}


def test_liquidation_feed_sides_and_inverse_face_value():
    packet = {
        "e": "forceOrder",
        "o": {
            "s": "BTCUSD_PERP",
            "X": "FILLED",
            "T": 100,
            "S": "BUY",
            "ap": "88000",
            "z": "4",
        },
    }
    symbol, kind, t, event = next(updates("binance-coin", packet, 101))
    assert (symbol, kind, t, event.side) == ("BTCUSD_PERP", "liquidation", 100, "short")
    inverse = replace(
        BTC["binance"],
        quote="USD",
        family="coin-m",
        specs={"contractSize": 100},
        volume_unit="contracts",
    )
    assert (
        usd_value(inverse, float(event.quantity), 88000, 1, inverse.volume_unit) == 400
    )
    assert usd_value(replace(inverse, specs={}), 4, 88000, 1, "contracts") is None
    trades = {
        "feed": "trade_snapshot",
        "product_id": "PF_XBTUSD",
        "trades": [
            {
                "type": "liquidation",
                "side": "sell",
                "uid": "trade-1",
                "time": 101,
                "price": "88123",
                "qty": ".05",
            },
            {"type": "fill"},
        ],
    }
    rows = list(updates("kraken-trades", trades, 102))
    assert len(rows) == 1
    assert rows[0][3].side == "long"
    assert rows[0][3].quantity == Decimal(".05")


def test_hyperliquid_archive_distinguishes_empty_book_from_zero_premium():
    csv = StringIO(
        "time,coin,funding,open_interest,premium,oracle_px,mark_px,impact_bid_px,impact_ask_px\n"
        "2026-12-01T04:00:00Z,BTC,0,100,0,90001,90000,89999,90001\n"
        "2026-12-01T04:01:00Z,BTC,0,0,0,90002,0,0,0\n"
    )
    first, premium, second, empty = list(hyperliquid_context(csv, "BTC"))
    assert first[1].values == (90000, 90001, None, 100)
    assert premium[1].values == (0, 0, 1)
    assert second[1].values == (None, 90002, None, None)
    assert empty[1].values == (None, 0, 1)


def test_research_reports_unavailable_exchange_without_guessing_values():
    class BusyStorage:
        def database_for(self, exchange):
            raise storage.LockTimeout(exchange)

    result = response(BusyStorage(), (BTC["binance"],), "1d", 40 * DAY, "BTC")
    assert result["unavailable"] == ["USD reference trades", "binance"]
    assert result["markets"][0]["series"] == {}
    assert result["totals"] == {}


@pytest.mark.integration
def test_research_uses_fx_and_one_sided_oi_and_keeps_observed_zero(tmp_path):
    st = storage.for_root(tmp_path)
    now = 40 * DAY + 10 * MINUTE
    bucket = now - 5 * MINUTE
    bn, kr, hl = (BTC[key] for key in ("binance", "kraken", "hyperliquid"))
    fx = USD_REFERENCES[0]
    spot = next(
        item
        for item in INSTRUMENTS
        if item.exchange == "binance" and item.market == "spot" and item.base == "BTC"
    )
    append(
        st.database_for("kraken"),
        [
            (fx, "bars", bar(bucket - MINUTE, ".98", ".98", ".98", ".98", 3)),
            (kr, "mark", derivative(bucket, "100")),
            (kr, "liquidation_total", derivative(bucket, "0")),
        ],
    )
    append(
        st.database_for("binance"),
        [
            (
                bn,
                "metrics",
                derivative(bucket + MINUTE, "10", "1000", "2", "3", "4", "5"),
            ),
            (bn, "bars", bar(bucket + MINUTE, 100, 100, 100, 100, 3)),
            (spot, "bars", bar(bucket + MINUTE, 99, 99, 99, 99, 4)),
            (bn, "funding", funding(bucket - 8 * HOUR, ".001")),
            (bn, "funding", funding(bucket + MINUTE, ".001")),
        ],
    )
    append(
        st.database_for("hyperliquid"),
        [
            (hl, "context", context(bucket + MINUTE, 100, 100, ".0001", "20")),
            (hl, "funding", funding(bucket, ".0001", interval=1)),
        ],
    )
    event = liquidation("seen-on-reconnect", bucket + MINUTE, "sell", 100, 1)
    assert (
        append_liquidations(st.database_for("binance"), [(bn, event), (bn, event)]) == 1
    )
    assert append_liquidations(st.database_for("binance"), [(bn, event)]) == 0
    result = response(st, (bn, kr, hl, spot), "1d", now, "BTC")
    markets = {market["exchange"]: market["series"] for market in result["markets"]}
    assert markets["binance"]["oiUsd"][-1][1] == pytest.approx(980)
    assert markets["hyperliquid"]["oiUsd"][-1][1] == 1000
    assert markets["binance"]["basis"][0][1] == pytest.approx((100 / 99 - 1) * 10_000)
    assert markets["kraken"]["liquidationTotal"] == [[bucket, 0]]
    assert result["totals"]["oiUsd"][-1][1] == pytest.approx(1980)
    assert result["totals"]["oiCoverage"][-1][1] == 2
    assert markets["binance"]["liquidationLong"][-1][1] == pytest.approx(98)
    assert len(result["events"]) == 1
    assert "liquidationShort" not in markets["binance"]
    rankings = response(st, (bn, kr, hl), "1d", now)["rankings"]
    assert rankings[0]["volume"] == pytest.approx(294)
    assert rankings[0]["liquidations"] == pytest.approx(98)


def test_liquidation_total_uses_same_bucket_mark_or_trade_close():
    import duckdb

    item = replace(BTC["kraken"], quote="USD", volume_unit="BTC")
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE crypto_observations (
                instrument VARCHAR, feed VARCHAR, time_ms BIGINT, mark DOUBLE,
                close DOUBLE, volume DOUBLE, liquidation_total DOUBLE, received_ns BIGINT
            )
        """)
        con.executemany(
            "INSERT INTO crypto_observations VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
            [
                (item.id, "liquidation_total", 0, None, None, None, 2),
                (item.id, "mark", MINUTE, 100, None, None, None),
                (item.id, "bars", 2 * MINUTE, None, 101, 1, None),
                (item.id, "liquidation_total", FIVE, None, None, None, 3),
                (item.id, "bars", FIVE + MINUTE, None, 102, 1, None),
                (item.id, "liquidation_total", 2 * FIVE, None, None, None, 4),
            ],
        )
        result, _ = flow_series(con, {item.id: item}, 0, 3 * FIVE, FIVE, {})
    assert result[item.id][0, "liquidationTotal"] == 200
    assert result[item.id][FIVE, "liquidationTotal"] == 306
    assert (2 * FIVE, "liquidationTotal") not in result[item.id]


@pytest.mark.integration
def test_liquidations(tmp_path):
    st = storage.for_root(tmp_path)
    db = st.database_for("kraken")
    kr = BTC["kraken"]
    start = 500 * DAY
    now = start + 30 * MINUTE
    fills = [(kr, liquidation("a", start + 12 * MINUTE, "sell", 80_000, 25))]
    report = [(kr, "liquidation_total", derivative(start, 0))]

    def ranking(window):
        return response(st, (kr,), window, now)["rankings"][0]["liquidations"]

    assert append_liquidations(db, fills) == 1
    assert ranking("7d") == 2_000_000
    assert append(db, report) == 1
    assert append_liquidations(db, fills) == append(db, report) == 0
    for window in ("1d", "7d", "30d", "1y"):
        assert ranking(window) == 2_000_000, window


@pytest.mark.integration
def test_kraken_liquidation_report_coverage_by_listing(tmp_path):
    st = storage.for_root(tmp_path)
    db = st.database_for("kraken")
    start = 400 * DAY
    kr = BTC["kraken"]
    second = replace(kr, symbol="PI_XBTUSD")
    zero_only = replace(kr, base="ETH", symbol="PF_ETHUSD", volume_unit="ETH")
    unavailable = replace(kr, base="SOL", symbol="PF_SOLUSD", volume_unit="SOL")
    zero = (kr, "liquidation_total", derivative(start, 0))
    report_bucket = start + 3 * FIVE
    report_start = report_bucket + MINUTE
    report_end = report_start + FIVE
    report = (kr, "liquidation_total", derivative(report_start, 2))
    inserted = append(
        db,
        [
            zero,
            zero,
            (kr, "mark", derivative(report_bucket, 100)),
            (kr, "liquidation_total", derivative(report_start, 9)),
            (kr, "liquidation_total", derivative(start + 4 * FIVE, 5)),
            (kr, "mark", derivative(start + 5 * FIVE, 100)),
            (kr, "liquidation_total", derivative(start + 5 * FIVE, -1)),
            (zero_only, "liquidation_total", derivative(start, 0)),
            (unavailable, "liquidation_total", derivative(start, 1)),
        ],
    )
    assert inserted == 8
    assert append(db, [report]) == 1
    assert append(db, [zero, report]) == 0

    covered = liquidation("at-start", start, "sell", 100, 1)
    inserted = append_liquidations(
        db,
        [
            (kr, covered),
            (second, covered),
            (kr, liquidation("before-boundary", start + FIVE - 1, "sell", 100, 1)),
            (kr, liquidation("at-boundary", start + FIVE, "buy", 100, 1)),
            (kr, liquidation("before-report", report_start - 1, "sell", 100, 3)),
            (kr, liquidation("reported", report_end - 1, "sell", 100, 1)),
            (kr, liquidation("no-price", report_end, "sell", 100, 1)),
            (kr, liquidation("invalid-report", start + 5 * FIVE, "sell", 100, 1)),
            (kr, covered),
        ],
    )
    assert inserted == 8
    assert append_liquidations(db, [(kr, covered), (second, covered)]) == 0

    now = start + HOUR
    listings = (kr, second, zero_only, unavailable)
    for window in ("1d", "7d", "30d", "1y"):
        rankings = response(st, listings, window, now)["rankings"]
        totals = {
            row["asset"]: (row["liquidations"], row["liquidationCoverage"])
            for row in rankings
        }
        assert totals == {"BTC": (900, 2), "ETH": (0, 1), "SOL": (None, 0)}, window

    history = response(st, listings, "1d", now, "BTC")
    series = history["markets"][0]["series"]
    assert series["liquidationTotal"] == [[start, 0], [report_bucket, 200]]
    assert series["liquidationShort"] == [[start + FIVE, 100]]
    assert series["liquidationLong"] == [
        [report_bucket, 300],
        [start + 4 * FIVE, 100],
        [start + 5 * FIVE, 100],
    ]
    assert len(history["events"]) == 8


@pytest.mark.integration
def test_partial_kraken_liquidation_reports_keep_events_at_window_edges(tmp_path):
    st = storage.for_root(tmp_path)
    db = st.database_for("kraken")
    kr = BTC["kraken"]
    start = 400 * DAY + MINUTE
    end = start + DAY
    append(
        db,
        [
            (kr, "liquidation_total", derivative(start - MINUTE, 0)),
            (kr, "liquidation_total", derivative(end - MINUTE, 0)),
        ],
    )
    append_liquidations(
        db,
        [
            (kr, liquidation("at-window-start", start, "sell", 100, 1)),
            (kr, liquidation("at-report-start", end - MINUTE, "sell", 100, 2)),
            (kr, liquidation("at-window-end", end, "sell", 100, 4)),
        ],
    )
    history = response(st, (kr,), "1d", end, "BTC")
    series = history["markets"][0]["series"]
    assert "liquidationTotal" not in series
    assert series["liquidationLong"] == [[start - MINUTE, 100], [end - MINUTE, 200]]
    assert response(st, (kr,), "1d", end)["rankings"][0]["liquidations"] == 300


@pytest.mark.integration
def test_false_oi_time(tmp_path):
    st = storage.for_root(tmp_path)
    hl, kr = BTC["hyperliquid"], BTC["kraken"]
    end = iso_ms("2026-12-01T05:00:00Z")
    feed = StringIO(
        "time,coin,funding,open_interest,premium,oracle_px,mark_px,impact_bid_px,impact_ask_px\n"
        "2026-12-01T04:01:00Z,BTC,0,2000,0,80000,80000,79999,80001\n"
        "2026-12-01T04:59:00Z,BTC,0,0,0,80000,80000,0,0\n"
    )
    old, price_only = [
        (hl, kind, sample)
        for kind, sample in hyperliquid_context(feed, "BTC")
        if kind == "context"
    ]
    assert price_only[-1].values[-1] is None
    append(
        st.database_for("kraken"),
        [
            (kr, "oi", interest(end - 2 * MINUTE, 100)),
            (kr, "mark", derivative(end - FIVE, 80000)),
            (kr, "funding", funding(end - HOUR, "-0.00001", interval=1)),
        ],
    )
    db = st.database_for("hyperliquid")
    append(db, [old, (hl, "funding", funding(end - HOUR, "0.00001", interval=1))])

    before = response(st, (kr, hl), "30d", end)["rankings"][0]
    append(db, [price_only])
    after = response(st, (kr, hl), "30d", end)["rankings"][0]
    for ranking in (before, after):
        assert ranking["oiUsd"] == 8_000_000
        assert ranking["oiCoverage"] == ranking["fundingCoverage"] == 1
        assert ranking["funding"] == pytest.approx(-8.76)

    history = response(st, (kr, hl), "30d", end, "BTC")
    assert history["markets"][1]["series"]["oiTime"] == [[end - HOUR, old[-1].time_ms]]
    assert history["totals"]["oiUsd"] == [[end - HOUR, 8_000_000]]
    assert history["totals"]["weightedFunding"] == [[end - HOUR, pytest.approx(-8.76)]]
    assert history["totals"]["oiCoverage"] == [[end - HOUR, 1]]
    assert history["totals"]["fundingCoverage"] == [[end - HOUR, 1]]
    assert history["shares"] == {"kraken": [[end - HOUR, 100]]}


@pytest.mark.integration
@pytest.mark.parametrize("offset, covered", [(0, True), (1, False)])
def test_oi_freshness_boundary_and_zero(tmp_path, offset, covered):
    st = storage.for_root(tmp_path)
    hl = BTC["hyperliquid"]
    end = 40 * DAY + HOUR
    t = end - 30 * MINUTE - offset
    append(
        st.database_for("hyperliquid"),
        [
            (hl, "context", context(t - MINUTE, 100, 100, None, 100)),
            (hl, "context", context(t, 100, 100, None, 0)),
            (hl, "context", context(end - 1, 200, 200, None)),
        ],
    )
    ranking = response(st, (hl,), "1d", end)["rankings"][0]
    assert ranking["oiUsd"] == (0 if covered else None)
    assert ranking["oiCoverage"] == int(covered)
    assert ranking["funding"] is None
    assert ranking["fundingCoverage"] == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "price_age, index_offset, expected_oi, has_premium",
    [
        (6 * MINUTE, MINUTE, 1_000, True),
        (6 * MINUTE + 1, MINUTE, 1_100, True),
        (7 * MINUTE + 1, MINUTE, None, True),
        (6 * MINUTE, MINUTE + 1, 1_000, False),
    ],
)
def test_mark_and_index_have_independent_proximity(
    tmp_path, price_age, index_offset, expected_oi, has_premium
):
    st = storage.for_root(tmp_path)
    hl = BTC["hyperliquid"]
    bucket = 40 * DAY
    t_oi = bucket + 40 * MINUTE
    t_mark = t_oi - price_age
    t_index = t_mark + index_offset
    append(
        st.database_for("hyperliquid"),
        [
            (hl, "context", context(t_mark, 100, None, None)),
            (hl, "context", context(t_index, None, 110, None)),
            (hl, "context", context(t_oi, None, None, None, 20)),
            (hl, "context", context(t_oi + MINUTE, None, None, None)),
        ],
    )
    result = response(st, (hl,), "30d", bucket + HOUR, "BTC")
    series = result["markets"][0]["series"]
    assert series["oiTime"] == [[bucket, t_oi]]
    assert bool(series.get("markPremium")) == has_premium
    oi_usd = [[bucket, expected_oi]] if expected_oi is not None else []
    assert series.get("oiUsd", []) == oi_usd
    assert result["totals"].get("oiUsd", []) == oi_usd


@pytest.mark.integration
@pytest.mark.parametrize("offset", [0, 1])
def test_reported_notional_proximity_and_native_fallback(tmp_path, offset):
    st = storage.for_root(tmp_path)
    bn = BTC["binance"]
    ref = USD_REFERENCES[0]
    bucket = 40 * DAY
    t_native = bucket + 29 * MINUTE
    t_quote = t_native + FIVE + offset
    append(
        st.database_for("kraken"),
        [
            (ref, "bars", bar(t_native - MINUTE, ".9", ".9", ".9", ".9", 1)),
            (ref, "bars", bar(t_native + FIVE - MINUTE, ".8", ".8", ".8", ".8", 1)),
        ],
    )
    append(
        st.database_for("binance"),
        [
            (bn, "mark", derivative(t_native - FIVE, 100)),
            (bn, "metrics", derivative(t_native, 10, None, None, None, None, None)),
            (bn, "metrics", derivative(t_quote, None, 10_000, None, None, None, None)),
            (bn, "metrics", derivative(bucket + 55 * MINUTE, None, None, 2, 3, 4, 5)),
        ],
    )
    result = response(st, (bn,), "30d", bucket + HOUR, "BTC")
    series = result["markets"][0]["series"]
    assert series["oiNative"] == [[bucket, 10]]
    assert series["oiQuote"] == [[bucket, 10_000]]
    assert series["oiTime"] == [[bucket, t_native if offset else t_quote]]
    assert series["oiUsd"] == [[bucket, 900 if offset else 8_000]]
    assert series["accountRatio"] == [[bucket, 2]]
    assert result["totals"].get("oiUsd", []) == ([] if offset else [[bucket, 8_000]])


@pytest.mark.integration
def test_weighted_funding_uses_inverse_face_value_and_quote_only_oi(tmp_path):
    st = storage.for_root(tmp_path)
    kr, bn = BTC["kraken"], BTC["binance"]
    inverse = replace(
        kr, symbol="PI_XBTUSD", oi_unit="contracts", specs={"contractSize": 100}
    )
    bucket = 40 * DAY
    t = bucket + 45 * MINUTE
    ref = USD_REFERENCES[0]
    append(
        st.database_for("kraken"),
        [
            (inverse, "oi", interest(t, 100)),
            (inverse, "funding", funding(t, "-0.00001", interval=1)),
            (ref, "bars", bar(t - MINUTE, ".9", ".9", ".9", ".9", 1)),
        ],
    )
    append(
        st.database_for("binance"),
        [
            (bn, "interest_value", derivative(t, 20_000)),
            (bn, "funding", funding(t, "0.00001", interval=1)),
        ],
    )
    result = response(st, (bn, inverse), "30d", bucket + HOUR, "BTC")
    totals = result["totals"]
    assert totals["oiUsd"] == [[bucket, 28_000]]
    assert totals["weightedFunding"] == [[bucket, pytest.approx(8.76 * 8 / 28)]]
    assert totals["oiCoverage"] == totals["fundingCoverage"] == [[bucket, 2]]


@pytest.mark.integration
@pytest.mark.parametrize("offset", [0, 1])
def test_quote_fx_age_uses_reference_candle_close(tmp_path, offset):
    st = storage.for_root(tmp_path)
    bn = BTC["binance"]
    ref = USD_REFERENCES[0]
    bucket = 40 * DAY
    ref_time = bucket - 2 * HOUR + MINUTE
    t = ref_time + 2 * HOUR + offset
    append(
        st.database_for("kraken"),
        [(ref, "bars", bar(ref_time - MINUTE, ".9", ".9", ".9", ".9", 1))],
    )
    append(st.database_for("binance"), [(bn, "interest_value", derivative(t, 100))])
    end = bucket + 15 * MINUTE
    result = response(st, (bn,), "7d", end, "BTC")
    assert result["totals"].get("oiUsd", []) == ([] if offset else [[bucket, 90]])

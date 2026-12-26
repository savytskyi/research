from datetime import date, datetime, timezone

import pytest

from backend.markets.options import api
from backend.markets.options.analytics import (
    dealer_scenarios,
    gamma_profile,
    gamma_store,
    oi_changes,
)
from backend.markets.options.analytics.snapshots import refresh_catalog
from backend.markets.options.discovery import eligible
from backend.markets.options.expiration import (
    ET,
    cutoff_label,
    futures_expiration,
    listed_expiration,
)
from backend.markets.options.models import OptionContract
from backend.markets.options.rates import FixedRate
from test_options_gamma import Fixture, Z6


@pytest.mark.parametrize(
    "product,series,clock",
    [
        ("CL", "LO", "14:30"),
        ("CL", "LO4", "14:30"),
        ("CL", "ML2", "14:30"),
        ("MCL", "MCO", "14:30"),
        ("MCL", "MW4", "14:30"),
        ("NG", "ON", "14:30"),
        ("GC", "OG", "13:30"),
        ("GC", "OG4", "13:30"),
        ("SI", "SO", "13:25"),
        ("HG", "HXE", "13:00"),
        ("ZC", "OZC", "14:20"),
        ("ZW", "OZW", "14:20"),
        ("ZS", "OZS", "14:20"),
        ("ES", "ES", "09:30"),
        ("NQ", "NQ", "09:30"),
        ("RTY", "RTO", "09:30"),
    ],
)
def test_futures_series(product, series, clock):
    timing = futures_expiration(product, series, "20261218")
    assert timing.last_trade.strftime("%H:%M") == clock
    assert cutoff_label([timing.last_trade]) == f"{clock} America/New_York"


@pytest.mark.parametrize(
    "product,series,expiry,utc,clock",
    [
        ("ES", "EW1", "20261002", "2026-10-02T20:00:00+00:00", "16:00"),
        ("ES", "EW1", "20261106", "2026-11-06T21:00:00+00:00", "16:00"),
        ("NQ", "QN1", "20261002", "2026-10-02T20:00:00+00:00", "16:00"),
        ("NQ", "QN1", "20261106", "2026-11-06T21:00:00+00:00", "16:00"),
        ("GC", "G4R", "20261224", "2026-12-24T17:30:00+00:00", "12:30"),
    ],
)
def test_dated_cutoff_matches_utc_instant(product, series, expiry, utc, clock):
    timing = futures_expiration(product, series, expiry)
    instant = timing.last_trade.astimezone(timezone.utc)
    assert instant.isoformat() == utc
    assert cutoff_label([instant]) == f"{clock} America/New_York"


@pytest.mark.parametrize(
    "expiry,before,at,after",
    [
        ("20261027", "17:29", "17:30", "18:15"),
        ("20261124", "18:29", "18:30", "19:15"),
    ],
)
def test_gold_collection_boundary_and_gamma_time(expiry, before, at, after):
    day = date.fromisoformat(expiry)
    contract = OptionContract(
        42, 17, "GC", "GC", "OG", "COMEX", "USD", expiry, 4000, "C", 100
    )
    settings = gamma_profile.ProfileSettings(symbol="GC", option_trading_class="OG")
    for clock, live in ((before, True), (at, False), (after, False)):
        captured = datetime.fromisoformat(f"{day}T{clock}:00+00:00")
        assert eligible(contract, {"symbol": "GC"}, day, captured) == live
        years = gamma_profile.time_to_expiry(
            dict(option_expiry=expiry, trading_class="OG", captured_at=captured),
            settings,
        )
        assert (years > 0) == live
    # Another series or venue cannot inherit Gold's clock.
    assert futures_expiration("GC", "LO", expiry) is None
    assert futures_expiration("GC", "OG", expiry, venue="NYMEX") is None
    assert futures_expiration("GC", "OG", "202611") is None


def test_holiday_and_am_pm_settlement():
    friday = date(2026, 11, 27)
    pm = listed_expiration("XCBO", "SPX-PM", friday)
    assert pm.last_trade == pm.valuation_at == datetime(2026, 11, 27, 13, tzinfo=ET)
    assert cutoff_label([pm.last_trade]) == "13:00 America/New_York"
    assert listed_expiration("XNAS", "NDX-PM", friday).last_trade.hour == 13
    etf = listed_expiration("OPRA", "QQQ", friday, kind="etf")
    assert etf.last_trade.minute == 15
    assert etf.valuation_at.hour == 13 and etf.valuation_at.minute == 0
    assert (
        listed_expiration(
            "OPRA", "MSFT", date(2026, 9, 18), kind="stock"
        ).last_trade.minute
        == 0
    )
    assert (
        listed_expiration("OPRA", "AAPL", friday, kind="stock").last_trade.minute == 15
    )
    # Juneteenth moves the listed AM expiration to Thursday and last trade to Wednesday.
    am = listed_expiration("XCBO", "SPX-AM", date(2026, 6, 18))
    assert am.last_trade == datetime(2026, 6, 17, 17, tzinfo=ET)
    assert am.valuation_at == datetime(2026, 6, 18, 9, 30, tzinfo=ET)
    assert cutoff_label([am.last_trade]) == "17:00 America/New_York"
    assert cutoff_label([am.valuation_at]) == "09:30 America/New_York"
    assert cutoff_label([etf.last_trade, etf.valuation_at]) == (
        "13:00, 13:15 America/New_York"
    )
    assert listed_expiration("XCBO", "SPX-AM", date(2026, 6, 19)) is None
    assert futures_expiration("GC", "OG", "20261126") is None
    assert futures_expiration("GC", "G4R", "20261224").last_trade.hour == 12
    assert futures_expiration("GC", "OG4", friday).last_trade.hour == 13
    assert futures_expiration("ZC", "OZC", friday).last_trade.minute == 5


@pytest.mark.integration
@pytest.mark.parametrize("product,weekly", [("ES", "EW1"), ("NQ", "QN1")])
def test_analytics_metadata_uses_selected_expirations(product, weekly):
    fx = Fixture()
    try:
        week_id = fx.expiry(Z6, weekly, "20261204", [100.0])
        quarter_id = fx.expiry(Z6, product, "20261218", [100.0])
        run = fx.run(
            "2026-12-03",
            {
                (expiry, 100.0, "C"): (0.01, 500, 0.5, 100.0)
                for expiry in (week_id, quarter_id)
            },
            "18:00:00",
        )
        with fx.db:
            fx.db.execute(
                "UPDATE futures_contracts SET symbol=?, local_symbol=?, "
                "last_trade_date='20261218', exchange='CME' WHERE con_id=?",
                (product, f"{product}Z6", Z6),
            )
            fx.db.execute(
                "UPDATE option_snapshot_runs SET symbol=?, exchange='CME' WHERE id=?",
                (product, run),
            )
            fx.db.execute(
                "UPDATE option_expiries SET exchange='CME' WHERE id IN (?, ?)",
                (week_id, quarter_id),
            )
            fx.db.execute(
                "UPDATE option_contracts SET symbol=?, exchange='CME' WHERE expiry_id IN (?, ?)",
                (product, week_id, quarter_id),
            )
        refresh_catalog(fx.db)
        analytics = fx.analytics()
        gamma = api.handle(
            analytics, "gamma-calendar", {"symbol": product, "kind": "weekly"}
        )
        assert gamma["status"] == "ok", gamma
        assert gamma["model"]["option_expiry_cutoff"] == "16:00 America/New_York"
        assert [e["cutoff"] for e in gamma["expiries"]] == ["2026-12-04T21:00:00Z"]

        mixed = "09:30, 16:00 America/New_York"
        profile = api.handle(
            analytics, "gamma-profile", {"symbol": product, "future": f"{product}Z6"}
        )
        assert profile["option_expiry_cutoff"] == mixed
        iv = api.handle(analytics, "iv-term-structure", {"symbol": product})
        assert iv["settings"]["expiry_cutoff"] == mixed
        assert {
            p["trading_class"]: p["expires_at"] for p in iv["latest"]["points"]
        } == {
            weekly: "2026-12-04T16:00:00-05:00",
            product: "2026-12-18T09:30:00-05:00",
        }
        assert iv["latest"]["points"][0]["dte"] == pytest.approx(27 / 24)
    finally:
        fx.db.close()


def test_dealer_sensitivity_uses_valuation_fixing_for_am_settlement():
    am = listed_expiration("XCBO", "SPX-AM", date(2026, 6, 18))
    rows = [
        dict(
            captured_at="2026-06-17T19:00:00Z",
            future_con_id=1,
            future_price=100,
            strike=100,
            right="C",
            open_interest=1,
            multiplier=100,
            iv=0.25,
            option_expiry="20260618",
            trading_class="SPX-AM",
            expiry_id=1,
        )
    ]
    coverage, _, _ = dealer_scenarios.sensitivity_scenarios(
        rows,
        gamma_profile.ProfileSettings(),
        FixedRate(0.04).rate(am.expiration_date, 1),
        100,
        valuation_at=am.valuation_at,
    )
    assert coverage["expiry_cutoff"] == dict(time="09:30", timezone=ET.key)


@pytest.mark.integration
def test_gold_rebuild_keeps_raw_snapshots_and_attributes_expired_oi():
    fx = Fixture()
    observations = {(fx.z_lo, 100.0, "C"): (0.01, 500, 0.5, 4000)}
    day, expiry = "2026-11-17", "20261117"
    before = fx.run(day, observations, "18:29:00")
    after = fx.run(day, observations, "19:00:00")
    # Simulate the legacy catalog first, which considered both captures live.
    refresh_catalog(fx.db)
    assert [
        r["usable"]
        for r in fx.db.execute(
            "SELECT usable FROM option_expiry_snapshots ORDER BY run_id"
        )
    ] == [1, 1]
    with fx.db:
        fx.db.execute(
            "UPDATE futures_contracts SET symbol='GC', exchange='COMEX' WHERE con_id=?",
            (Z6,),
        )
        fx.db.execute("UPDATE option_snapshot_runs SET symbol='GC', exchange='COMEX'")
        fx.db.execute(
            "UPDATE option_expiries SET trading_class='OG', exchange='COMEX' WHERE id=?",
            (fx.z_lo,),
        )
        fx.db.execute(
            "UPDATE option_contracts SET symbol='GC', trading_class='OG', exchange='COMEX' WHERE expiry_id=?",
            (fx.z_lo,),
        )
        fx.db.execute("UPDATE option_catalog_runs SET expiration_policy=0")

    assert refresh_catalog(fx.db) == 2
    assert refresh_catalog(fx.db) == 0
    assert fx.db.execute("SELECT COUNT(*) FROM option_observations").fetchone()[0] == 2
    assert len(gamma_store.snapshot_rows(fx.db, before, "GC")) == 1
    assert gamma_store.snapshot_rows(fx.db, after, "GC") == []
    prior = oi_changes.contract_rows(fx.db, before, Z6)
    result = oi_changes.match(
        {}, prior, dict(trading_date=day, captured_at=f"{day}T19:00:00Z")
    )
    assert result[0]["status"] == "expired"
    assert result[0]["oi_change"] is None
    assert not oi_changes.expired_by(expiry, f"{day}T19:00:00Z", "CL", "LO")
    fx.db.close()

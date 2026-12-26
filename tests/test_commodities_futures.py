"""Commodity futures discovery, ingestion and reads with a fake IBKR gateway."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.markets.options.models import FutureContract
from backend.markets.options.store import OptionsStore
from backend.markets.pricing import futures_history, futures_intraday, ibkr_futures
from backend.markets.pricing.chart_bars_rows import rows


ROOT = Path(__file__).resolve().parents[1]
AS_OF = datetime(2026, 12, 9, 17, tzinfo=timezone.utc)
SPECS = {
    "NG": ("NYMEX", 10000, "USD/MMBtu"),
    "HG": ("COMEX", 25000, "USD/lb"),
    "GC": ("COMEX", 100, "USD/troy oz"),
    "SI": ("COMEX", 5000, "USD/troy oz"),
    "ZC": ("CBOT", 5000, "US¢/bu"),
    "ZW": ("CBOT", 5000, "US¢/bu"),
    "ZS": ("CBOT", 5000, "US¢/bu"),
}


def source_config():
    return ibkr_futures.ibkr_source(ROOT)[0]


@pytest.mark.parametrize("product", SPECS)
def test_new_contract_identity_checks_exchange_currency_class_and_multiplier(product):
    spec = source_config()["products"][product]
    exchange, size, unit = SPECS[product]
    future = FutureContract(
        10,
        product,
        f"{product}F7",
        exchange,
        "USD",
        "202701",
        "20261228",
        size,
        product,
        last_trade_time="12:30",
        time_zone="CST",
    )
    others = [
        replace(future, multiplier=100),
        replace(future, multiplier=None),
        replace(future, last_trade_date="202612", real_expiration_date="20270103"),
        replace(future, contract_month="202613"),
        replace(future, trading_class="TAS"),
        replace(future, exchange="SMART"),
    ]
    if size == 100:
        others[0] = replace(future, multiplier=10)
    assert ibkr_futures.select([*others, future], spec, AS_OF) == [future]
    identity = ibkr_futures.identity(future, product)
    assert (identity["contract_id"], identity["unit"], identity["expires_at"]) == (
        f"{product}F27",
        unit,
        "2026-12-28T18:30:00.000Z",
    )


@pytest.mark.integration
def test_commodity_history_jobs_feed_dated_bars_and_preserve_distinct_contracts(
    tmp_path,
):
    source = source_config()
    source["products"] = {
        key: dict(source["products"][key], enabled=True) for key in ("HG", "GC")
    }
    source["intraday"]["products"] = ["HG", "GC"]
    source["history"]["backfill_expired"] = []
    contracts = {
        product: [
            FutureContract(
                index + i * 10,
                product,
                f"{product}Z6" if i == 0 else f"{product}F7",
                spec["exchange"],
                "USD",
                "202612" if i == 0 else "202701",
                "20261229" if i == 0 else "20270127",
                spec["multiplier"],
                product,
                last_trade_time="12:00",
                time_zone="America/Chicago",
            )
            for i in range(2)
        ]
        for index, (product, spec) in enumerate(source["products"].items(), start=1)
    }

    copper_contract_ids = {contract.con_id for contract in contracts["HG"]}

    class Gateway:
        account_mode = "fixture"

        def __init__(self, *, copper_session="2026-12-08"):
            self.copper_session = copper_session

        def connect(self):
            pass

        def close(self):
            pass

        def listed_futures(self, spec, include_expired=True):
            assert include_expired
            return contracts[spec["symbol"]]

        def historical_bars(self, con_id, end, duration, bar_size, what, **kwargs):
            assert what == "TRADES"
            start = "2026-12-09T15:15:00+00:00"
            if bar_size == "1 day":
                start = (
                    self.copper_session
                    if con_id in copper_contract_ids
                    else "2026-12-08"
                )
            if end:
                start = datetime.strptime(end[:8], "%Y%m%d").date().isoformat()
            return [
                dict(
                    start=start,
                    open=5,
                    high=6,
                    low=4,
                    close=5,
                    volume=8,
                    wap=None,
                    trades=2,
                )
            ], []

    class Pacer:
        def wait(self):
            pass

    store = OptionsStore(root=tmp_path)
    try:
        daily = futures_history.collect(
            Gateway(copper_session="2026-12-07"),
            store,
            source,
            tmp_path,
            clock=lambda: AS_OF,
            pacer=Pacer(),
        )
        intraday = futures_intraday.collect(
            Gateway(), store, source, tmp_path, clock=lambda: AS_OF, pacer=Pacer()
        )
        assert (daily["status"], intraday["status"]) == ("ok", "ok")
        assert (daily["requests"], intraday["requests"]) == (4, 2)
        assert [row["contract_id"] for row in rows(tmp_path, "daily", "HG", 11)] == [
            "HGF27"
        ]
        assert [row["contract_id"] for row in rows(tmp_path, "intraday", "GC", 2)] == [
            "GCZ26"
        ]
        assert rows(tmp_path, "daily", "HG", 2) == []
        assert {
            (row["contract_id"], row["bar_interval"])
            for row in rows(tmp_path, "contracts", "HG")
        } == {("HGZ26", "1d"), ("HGZ26", "15m"), ("HGF27", "1d")}
        assert len(rows(tmp_path, "curve", "HG")) == 2

        # A capped run still spends its budget on the existing oil core and deep curve before enabled metals.
        source["history"].update(max_requests_per_run=2, curve_months={"CL": 2})
        source["products"]["CL"] = dict(source_config()["products"]["CL"], months=1)
        source["products"]["SI"] = dict(
            source_config()["products"]["SI"], enabled=False
        )  # absent from fake broker
        contracts["CL"] = [
            FutureContract(
                30 + i, "CL", local, "NYMEX", "USD", delivery, expiry, 1000, "CL"
            )
            for i, (local, delivery, expiry) in enumerate(
                (("CLF7", "202701", "20261218"), ("CLG7", "202702", "20270120"))
            )
        ]
        result = futures_history.collect(
            Gateway(), store, source, tmp_path, clock=lambda: AS_OF, pacer=Pacer()
        )
        assert result["status"] == "ok"
        assert result["requests"] == result["products"]["CL"]["requested"] == 2
        assert result["products"]["HG"]["commodity_deferred"] == 2
        assert "SI" not in result["products"]

        (tmp_path / futures_history.COMMODITY_STATE).unlink(missing_ok=True)
        early = futures_history.collect(
            Gateway(),
            store,
            source,
            tmp_path,
            clock=lambda: AS_OF + timedelta(minutes=5),
            pacer=Pacer(),
            if_due=True,
        )
        assert early["status"] == "not_due"
        # An idle tick can spend a separate, bounded budget on metals while leaving the oil state unchanged.
        later = AS_OF + timedelta(minutes=15)
        supplemental = futures_history.collect(
            Gateway(),
            store,
            source,
            tmp_path,
            clock=lambda: later,
            pacer=Pacer(),
            if_due=True,
        )
        assert supplemental["commodity_only"] is True
        assert supplemental["requests"] == 2
        assert set(supplemental["products"]) == {"HG", "GC"}
        assert (
            futures_history.read_state(tmp_path)["started_at"] == result["started_at"]
        )
        assert (
            futures_history.read_state(tmp_path, futures_history.COMMODITY_STATE)[
                "started_at"
            ]
            == supplemental["started_at"]
        )
        with store.read("ibkr") as db:
            assert not futures_history.due(
                db, futures_history.HistorySettings.from_source(source), later
            )[0]

        # If options starts during discovery, the deferred products keep the supplemental retry due.
        (tmp_path / futures_history.COMMODITY_STATE).unlink()
        yielded = iter([None, "options snapshot", "options snapshot"])
        deferred = futures_history.collect(
            Gateway(),
            store,
            source,
            tmp_path,
            clock=lambda: later + timedelta(minutes=30),
            pacer=Pacer(),
            if_due=True,
            yield_to=lambda: next(yielded),
        )
        assert deferred["commodity_deferred"] == 2
        assert all(
            item["status"] == "deferred" for item in deferred["products"].values()
        )
        with store.read("ibkr") as db:
            assert futures_history.commodity_due(
                db,
                tmp_path,
                futures_history.HistorySettings.from_source(source),
                later + timedelta(hours=1),
            )

        # The first expired requests seed a roll for each root before asking for deeper months.
        (tmp_path / futures_history.COMMODITY_STATE).unlink()
        source["history"]["backfill_expired"] = ["HG", "GC"]
        for product in ("HG", "GC"):
            near = contracts[product][0]
            contracts[product] += [
                replace(
                    near,
                    con_id=near.con_id + offset,
                    local_symbol=f"{product}{code}6",
                    contract_month=month,
                    last_trade_date=expiry,
                )
                for offset, code, month, expiry in (
                    (40, "X", "202611", "20261127"),
                    (50, "V", "202610", "20261028"),
                )
            ]
        backfill = futures_history.collect(
            Gateway(),
            store,
            source,
            tmp_path,
            clock=lambda: later + timedelta(hours=1),
            pacer=Pacer(),
            if_due=True,
        )
        assert backfill["commodity_only"] is True
        assert [backfill["products"][root]["requested"] for root in ("HG", "GC")] == [
            1,
            1,
        ]
        assert set(row["contract_id"] for row in rows(tmp_path, "daily", "HG")) == {
            "HGX26",
            "HGZ26",
            "HGF27",
        }
        assert set(row["contract_id"] for row in rows(tmp_path, "daily", "GC")) == {
            "GCX26",
            "GCZ26",
            "GCF27",
        }
    finally:
        store.close()


def test_unqualified_products_leave_current_intraday_schedule_unchanged():
    source = source_config()
    for product in SPECS:
        source["products"][product]["enabled"] = False
    assert futures_intraday.IntradaySettings.from_source(source).products == (
        "CL",
        "BZ",
    )
    source["products"]["HG"]["enabled"] = True
    assert futures_intraday.IntradaySettings.from_source(source).products == (
        "CL",
        "BZ",
        "HG",
    )


@pytest.mark.integration
def test_rate_futures_collect_dated_bars_and_preserve_accrual_periods(tmp_path):
    from backend.markets.macro_market.rate_futures import rate_rows

    source = source_config()
    expirations = {
        "ZQ": "20261231",
        "SR3": "20270316",
        "ER3": "20270316",
        "SO3": "20270316",
    }
    source["products"] = {key: source["products"][key] for key in expirations}
    source["history"]["backfill_expired"] = []
    contracts = {}
    for con_id, (key, expiry) in enumerate(expirations.items(), start=1):
        spec = source["products"][key]
        contracts[spec["symbol"]] = FutureContract(
            con_id,
            spec["symbol"],
            f"{key}Z6",
            spec["exchange"],
            spec["currency"],
            "202612",
            expiry,
            spec["multiplier"],
            key,
            last_trade_time="14:00",
            time_zone="CST",
        )

    class Gateway:
        account_mode = "paper"

        def connect(self):
            pass

        def close(self):
            pass

        def listed_futures(self, spec, include_expired=True):
            future = contracts[spec["symbol"]]
            return [replace(future, currency="JPY"), future]

        def historical_bars(self, *args, **kwargs):
            return [
                dict(
                    start=day,
                    open=96,
                    high=97,
                    low=95,
                    close=96.125,
                    volume=volume,
                    wap=96,
                    trades=4,
                )
                for day, volume in [("2026-12-07", 102), ("2026-12-08", 0)]
            ], []

    class Pacer:
        def wait(self):
            pass

    store = OptionsStore(root=tmp_path)
    try:
        result = futures_history.collect(
            Gateway(), store, source, tmp_path, clock=lambda: AS_OF, pacer=Pacer()
        )
    finally:
        store.close()
    assert result["status"] == "ok"
    bars = rate_rows(tmp_path, list(expirations), AS_OF.date())
    assert {bar["product"] for bar in bars} == set(expirations)
    assert len(bars) == 4
    for bar in bars:
        assert bar["session"] == "2026-12-07"
        assert bar["implied"] == 3.875
        if bar["product"] == "ZQ":
            assert (bar["start"], bar["end"]) == ("2026-12-01", "2027-01-01")
        else:
            assert (bar["start"], bar["end"]) == ("2026-12-16", "2027-03-17")


def test_history_futures_excludes_ambiguous_expired_month_but_rejects_active_ambiguity():
    from backend.markets.options.models import GatewayError
    from backend.markets.pricing.ibkr_history import filter_history_futures

    spec = source_config()["products"]["ER3"]
    expired_a = FutureContract(
        754476733, "ER3", "ER3V5", "ICEEU", "EUR", "202510", "20260113", 2500, "ER3"
    )
    expired_b = FutureContract(
        847045909, "ER3", "ER3V5", "ICEEU", "EUR", "202510", "20260120", 2500, "ER3"
    )
    expired_ok = FutureContract(
        741744404, "ER3", "ER3U5", "ICEEU", "EUR", "202509", "20251216", 2500, "ER3"
    )
    active_ok = FutureContract(
        741744424, "ER3", "ER3Z6", "ICEEU", "EUR", "202612", "20270316", 2500, "ER3"
    )
    kept = filter_history_futures(
        [expired_a, expired_b, expired_ok, active_ok], spec, at=AS_OF
    )
    assert [c.con_id for c in kept] == [741744404, 741744424]

    active_dup = replace(active_ok, con_id=999999999, last_trade_date="20270323")
    with pytest.raises(GatewayError, match="multiple matching contracts"):
        filter_history_futures([active_ok, active_dup], spec, at=AS_OF)

    with pytest.raises(GatewayError, match="multiple matching contracts"):
        filter_history_futures([expired_a, expired_b], spec, at=AS_OF)

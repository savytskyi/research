from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.option_chains import (
    DEFAULT,
    normalize,
    save,
    select_expirations,
)
from backend.markets.equities.options_api import expiry_summary, get, manage
from backend.markets.equities.options_scheduled import main as scheduled_options
from backend.markets.options.models import MarketDataResult, OptionContract
from backend.storage import for_root

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 10, 15, tzinfo=UTC)
ITEM = load_catalog()["ibkr-756733"]
EXPIRY = date(2026, 12, 18)
CONTRACT = OptionContract(
    42,
    756733,
    "SPY",
    "SPY 261218C00600000",
    "SPY",
    "SMART",
    "USD",
    "20261218",
    600,
    "C",
    100,
    "",
    "",
    "",
    {},
)


def test_quote_quality_and_missing_fields_are_kept():
    raw = {
        "bid": 1.2,
        "ask": 1.4,
        "last": -1,
        "marketDataType": 3,
        "volume": 0,
        "putOpenInterest": 10,
        "callOpenInterest": 25,
        "modelGreeks": {"impliedVol": 0.19, "delta": 0.3, "gamma": -2, "theta": -0.5},
    }
    quote = MarketDataResult(42, raw, [], NOW, NOW.isoformat())
    row = normalize(CONTRACT, quote, 599, True)
    assert row["status"] == "delayed"
    assert row["iv"] == 0.19 and row["iv_source"] == "model" and row["delta"] == 0.3
    assert row["open_interest"] == 25 and row["volume"] == 0
    assert row["last"] is None and row["gamma"] is None
    assert normalize(CONTRACT, quote, 599, False)["status"] == "stale"
    quote.raw = {"marketDataType": 1}
    assert normalize(CONTRACT, quote, 599, True)["status"] == "unavailable"
    quote.raw = {"marketDataType": 1, "bid": 1}
    assert normalize(CONTRACT, quote, 599, True)["status"] == "real-time"
    quote.last_tick_at = (NOW - timedelta(seconds=90)).isoformat()
    assert normalize(CONTRACT, quote, 599, True)["status"] == "stale"


def test_delta_falls_back_independently_of_iv_source():
    raw = {
        "modelGreeks": {"impliedVol": 0.19, "delta": 50},
        "bidGreeks": {"delta": 0.4},
        "askGreeks": {"delta": 0.6},
    }
    quote = MarketDataResult(42, raw, [], NOW, NOW.isoformat())
    row = normalize(CONTRACT, quote, 599, True)
    assert (row["iv"], row["iv_source"], row["delta"]) == (0.19, "model", 0.5)

    raw["askGreeks"]["delta"] = -1.1
    assert normalize(CONTRACT, quote, 599, True)["delta"] is None


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 11, 8, tzinfo=UTC),
        datetime(2026, 11, 27, 18, tzinfo=UTC),  # close on the day after Thanksgiving
        datetime(2026, 12, 25, 16, tzinfo=UTC),
    ],
)
def test_scheduled_options_skip_closed_sessions(now, capsys):
    scheduled_options(now)
    assert '"status": "not_due"' in capsys.readouterr().out


def test_expiration_sampling_and_analytics():
    today = NOW.date()
    choices = [today + timedelta(days=days) for days in (0, 7, 14, 30, 60, 90, 100)]
    assert select_expirations(choices, today, DEFAULT) == [
        today,  # Same-day coverage is added to the sampled range.
        choices[1],
        choices[3],
        choices[5],
    ]
    assert select_expirations(choices, today, DEFAULT, choices[0]) == [choices[0]]
    rows = [
        dict(
            strike=strike,
            right=right,
            delta=delta,
            iv=iv,
            volume=vol,
            open_interest=None,
        )
        for strike, right, delta, iv, vol in [
            (95, "P", -0.2, 0.30, 2),
            (98, "P", -0.3, 0.28, None),
            (100, "P", -0.5, 0.26, 6),
            (100, "C", 0.5, 0.24, 4),
            (102, "C", 0.3, 0.22, 8),
            (105, "C", 0.2, 0.20, 4),
        ]
    ]
    result = expiry_summary(EXPIRY, rows, 100, today)
    assert result["atm_iv"] == 0.25 and result["atm_strike"] == 100
    assert result["risk_reversal"] == pytest.approx(-0.08)
    assert result["volume"]["ratio"] == 0.5 and result["volume"]["reported"] == 5
    assert result["open_interest"]["ratio"] is None
    assert expiry_summary(EXPIRY, rows[:4], 100, today)["risk_reversal"] is None


@pytest.mark.integration
def test_archived_snapshots_survive_an_unavailable_capture(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "equities.json").write_text((ROOT / "config/equities.json").read_text())
    db = for_root(tmp_path).database_for("equities")
    catalog = {ITEM.id: ITEM}
    policy = dict(DEFAULT, enabled=True, frequency_minutes=60)
    status, _ = manage(
        tmp_path, catalog, ITEM, dict(policy, action="options-settings", id=ITEM.id)
    )
    assert status == 200
    quote = MarketDataResult(
        42, {"bid": 1.2, "marketDataType": 3}, [], NOW, NOW.isoformat()
    )
    result = dict(
        captured_at=NOW,
        underlying_con_id=756733,
        underlying_price=599,
        underlying_status="delayed",
        discovery=dict(expirations=[EXPIRY], strikes=[600]),
        observations=[normalize(CONTRACT, quote, 599, True)],
    )
    with db.write() as con:
        save(con, ITEM, NOW, result, "ok", None)
        later = NOW + timedelta(hours=1)
        unavailable = normalize(
            CONTRACT, MarketDataResult(42, {}, [], later), 599, True
        )
        save(
            con,
            ITEM,
            later,
            dict(result, captured_at=later, observations=[unavailable]),
            "unavailable",
            "No ticks",
        )
    status, chain = get(tmp_path, catalog, dict(id=ITEM.id, compare=later.isoformat()))
    assert status == 200 and chain["settings"] == policy
    assert chain["current"]["rows"][0]["bid"] == 1.2
    assert chain["comparison"]["rows"][0]["status"] == "unavailable"
    assert chain["attempt"]["reason"] == "No ticks"
    assert len(chain["stamps"]) == 2


def test_discovery_qualifies_only_exact_sampled_contracts(caplog):
    import asyncio
    from types import SimpleNamespace

    from ib_async import ContractDetails

    from backend.markets.equities.option_chains import expiry_contracts

    requested = []

    async def details(template):
        requested.append(template)
        if len(requested) > 2:
            return []
        contract = template.__class__.create(
            **dict(
                template.dict(),
                conId=len(requested),
                multiplier=("50" if len(requested) == 1 else "100"),
            )
        )
        return [ContractDetails(contract=contract, underConId=756733)]

    gateway = SimpleNamespace(
        ib=SimpleNamespace(reqContractDetailsAsync=details),
        _request=lambda _, fetch: asyncio.run(fetch()),
        contracts={},
    )
    underlying = SimpleNamespace(symbol="SPY", conId=756733, currency="USD")
    definition = SimpleNamespace(
        exchange="SMART",
        multiplier="100",
        tradingClass="SPY",
        expirations={"20261218"},
        strikes=set(range(550, 651)),
    )
    qualified = expiry_contracts(
        gateway, underlying, [definition], [EXPIRY], 600, DEFAULT, None
    )
    assert [(contract.con_id, contract.multiplier) for contract in qualified] == [
        (2, 100)
    ]
    assert "Rejected equity option conId 1 with multiplier 50" in caplog.text
    assert len(requested) == 18
    assert {contract.right for contract in requested} == {"C", "P"}
    assert all(
        528 <= contract.strike <= 672
        and contract.lastTradeDateOrContractMonth == "20261218"
        for contract in requested
    )

"""Futures identity ordering and the P0 contract size regression from 4792bd3c."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta

import pytest

from backend.analytics.risk_intel import book, scenarios
from backend.markets.options import portfolio, portfolio_api
from backend.markets.options.api_common import ApiError
from backend.markets.options.discovery import select_futures
from backend.markets.options.duck import OneShot
from backend.markets.options.ibkr_wire import event_key
from backend.markets.options.ingest import IngestError, import_batch
from backend.markets.options.store import OptionsStore, dump, upsert_rows
from backend.markets.pricing.contract_editions import ContractHistory, read
from scripts.maintenance.check_futures_identities import check
from tests.test_options_portfolio import CLX, CLZ, OPTIONS, fut

pytestmark = pytest.mark.integration
ORIGINAL = fut(CLX, "CL", "CLX6", "202611", "20261022", 1000.0)
CORRECTION = replace(
    ORIGINAL, last_trade_date="20261020", real_expiration_date="20261020"
)
HEDGE = fut(CLZ, "CL", "CLZ6", "202612", "20261120", 1000.0)
BEFORE, AFTER = "2026-10-11T12:00:00Z", "2026-10-12T12:00:00Z"
CL_SPEC = dict(symbol="CL", exchange="NYMEX", currency="USD", multiplier=1000)
STORES = ("options", "ibkr")


@pytest.fixture
def store(tmp_path):
    store = OptionsStore(root=tmp_path)
    yield store
    store.close()


def current(store, cid=CLX):
    for database in STORES:
        with store.read(database) as db:
            yield db.row("SELECT * FROM futures_contracts WHERE con_id = ?", [cid])


def editions(store):
    with store.read("ibkr") as db:
        return db.rows(
            """SELECT available_at, last_trade_date FROM futures_contract_editions
               WHERE con_id = ? ORDER BY available_at""",
            [CLX],
        )


@pytest.mark.parametrize("order", ["ab", "aba", "ba", "abba"])
def test_metadata_order(store, order):
    """Use the investigation's paired CL position across replay orders."""
    db = OneShot(store)
    store.upsert_futures([HEDGE], "2026-10-10T12:00:00Z")
    for key in order:
        row, at = {"a": (ORIGINAL, BEFORE), "b": (CORRECTION, AFTER)}[key]
        store.upsert_futures([row], at)
    for cid, quantity in [(CLX, 10), (CLZ, -10)]:
        portfolio.add_position(
            db, "FUTURE", quantity, future_con_id=cid, now=datetime.fromisoformat(AFTER)
        )
    output = portfolio.evaluate(db, now=datetime.fromisoformat("2026-10-21T16:00:00Z"))
    assert output["positions"][0]["future_expiry"] == "20261020"
    assert output["totals"]["barrel_delta"] == -10_000
    options, ibkr = current(store)
    assert options == ibkr
    assert options["last_trade_date"] == "20261020"
    assert options["metadata_observed_at"] == datetime.fromisoformat(AFTER)
    assert [row["last_trade_date"] for row in editions(store)] == [
        "20261022",
        "20261020",
    ]
    with store.read("ibkr") as db:
        history = ContractHistory(read(db, "CL", CL_SPEC, require_last_trade=True))
    for cutoff, expected in (
        ("2026-10-11T12:00:00Z", None),
        ("2026-10-12T12:00:00Z", "2026-10-22"),
        ("2026-10-12T12:00:01Z", "2026-10-20"),
    ):
        identities = {
            row["con_id"]: row for row in history.at(datetime.fromisoformat(cutoff))
        }
        assert identities.get(CLX, {}).get("expiration_date") == expected


def test_same_instant_conflict_and_normalized_newer_correction(store):
    store.upsert_futures([CORRECTION], AFTER)
    equivalent = "2026-10-12T08:00:00-04:00"
    expected = list(current(store))
    store.upsert_futures([CORRECTION], equivalent)
    with pytest.raises(
        ValueError, match=f"conflicting futures metadata for conId {CLX}"
    ):
        store.upsert_futures([ORIGINAL], equivalent)
    assert list(current(store)) == expected
    assert len(editions(store)) == 1

    # Later in UTC, although lexically earlier and earlier by the local clock.
    newer = "2026-10-12T07:30:00-05:00"
    store.upsert_futures([ORIGINAL], newer)
    assert all(row["last_trade_date"] == "20261022" for row in current(store))
    assert len(editions(store)) == 2

    # The archived edition also detects a conflict at a superseded instant.
    with pytest.raises(ValueError, match="conflicting futures metadata"):
        store.upsert_futures([ORIGINAL], equivalent)
    assert len(editions(store)) == 2


@pytest.mark.parametrize("unwitnessed", [None, "", "2026-10-13T12:00:00", "unknown"])
def test_undated_metadata_cannot_replace_or_create_an_edition(store, unwitnessed):
    store.upsert_futures([ORIGINAL], unwitnessed)
    assert not editions(store)
    store.upsert_futures([CORRECTION], AFTER)
    store.upsert_futures([ORIGINAL], unwitnessed)
    assert all(row["last_trade_date"] == "20261020" for row in current(store))
    assert len(editions(store)) == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_dated_but_unqualified_terms_do_not_replace_qualified_current(store, reverse):
    unqualified = replace(ORIGINAL, multiplier=None)
    records = [(CORRECTION, BEFORE), (unqualified, AFTER)]
    for future, at in reversed(records) if reverse else records:
        store.upsert_futures([future], at)
    for row in current(store):
        assert (row["last_trade_date"], row["multiplier"]) == ("20261020", 1000)
    assert len(editions(store)) == 2


def upload(store, kind, contract, when):
    data = asdict(contract)
    data.update(first_seen_at=when, last_seen_at=when, details=dump(data["details"]))
    return import_batch(
        store,
        {
            "schema": 1,
            "origin": "test",
            "rows": [dict(kind=kind, key=event_key(kind, data), data=data)],
        },
    )


def test_stale_wire_terms_and_late_receipt(store, monkeypatch):
    from backend.markets.options import ingest

    receipts = iter(["2026-10-13T00:00:00Z", "2026-10-14T00:00:00Z"])
    monkeypatch.setattr(ingest, "utc_now", lambda: next(receipts))
    upload(store, "future", CORRECTION, AFTER)
    upload(store, "future", ORIGINAL, BEFORE)
    assert all(row["last_trade_date"] == "20261020" for row in current(store))
    with store.read("ibkr") as db:
        history = ContractHistory(read(db, "CL", CL_SPEC, require_last_trade=True))
    assert history.at(datetime.fromisoformat("2026-10-12T23:59:59Z")) == []
    assert (
        history.at(datetime.fromisoformat("2026-10-15T00:00:00Z"))[0]["expiration_date"]
        == "2026-10-20"
    )

    option = OPTIONS[1001]
    store.upsert_option_contracts({option.expiry_key: [option]}, {}, AFTER)
    stale = replace(option, multiplier=100)
    store.upsert_option_contracts({option.expiry_key: [stale]}, {}, BEFORE)
    upload(store, "option_contract", stale, BEFORE)
    with store.read() as db:
        assert (
            db.scalar(
                "SELECT multiplier FROM option_contracts WHERE con_id = ?",
                [option.con_id],
            )
            == 1000
        )


def test_comparison_flags_replayed_current_in_both_stores(store):
    store.upsert_futures([ORIGINAL], BEFORE)
    store.upsert_futures([CORRECTION], AFTER)
    paths = [store.database_path(name) for name in STORES]
    store.storage.release()
    assert check(*paths) == []
    for name in STORES:
        with store.write(name) as db:
            db.execute(
                """UPDATE futures_contracts SET last_trade_date = ?, real_expiration_date = ?,
                   metadata_observed_at = NULL WHERE con_id = ?""",
                [ORIGINAL.last_trade_date, ORIGINAL.real_expiration_date, CLX],
            )
    store.storage.release()
    report = check(*paths)
    assert [(row["database"], row["status"]) for row in report] == [
        (name, "matches_older_edition") for name in STORES
    ]
    assert all(row["edition"]["last_trade_date"] == "20261020" for row in report)


def test_stale_retry_reconciles_a_missed_ibkr_copy(store, monkeypatch):
    from backend.storage import LockTimeout

    store.upsert_futures([ORIGINAL], BEFORE)

    def busy(*args, **kwargs):
        raise LockTimeout("test IBKR writer contention")

    with monkeypatch.context() as patch:
        patch.setattr(store, "copy_futures_to_ibkr", busy)
        store.upsert_futures([CORRECTION], AFTER)

    assert [row["last_trade_date"] for row in current(store)] == [
        "20261020",
        "20261022",
    ]
    store.upsert_futures([ORIGINAL], BEFORE)
    options, ibkr = current(store)
    assert options == ibkr
    assert ibkr["last_trade_date"] == "20261020"


def test_date_only_observation_is_ordered_at_end_of_day(store):
    store.upsert_futures([CORRECTION], "2026-10-12")
    store.upsert_futures([ORIGINAL], AFTER)
    assert all(row["last_trade_date"] == "20261020" for row in current(store))
    assert editions(store)[-1]["available_at"] == datetime.fromisoformat(
        "2026-10-12T23:59:59.999999Z"
    )


@pytest.mark.parametrize("order", ["ab", "ba", "aba"])
def test_corrected_identity_drives_intraday_portfolio_and_scenario(store, order):
    older = replace(ORIGINAL, last_trade_time="14:30:00", time_zone="EST")
    corrected = replace(older, last_trade_time="13:30:00")
    editions = {"a": (older, BEFORE), "b": (corrected, AFTER)}
    store.upsert_futures([HEDGE], BEFORE)
    for key in order:
        row, observed_at = editions[key]
        store.upsert_futures([row], observed_at)

    db = OneShot(store)
    added_at = datetime.fromisoformat(AFTER)
    portfolio.add_position(db, "FUTURE", 10, future_con_id=CLX, now=added_at)
    portfolio.add_position(db, "FUTURE", -10, future_con_id=CLZ, now=added_at)
    cutoff = datetime.fromisoformat("2026-10-22T17:30:00Z")
    risk_config = {"portfolio": {}, "pricing": {}}
    for now, expected, active in (
        (cutoff - timedelta(seconds=1), 0, 2),
        (cutoff, -10_000, 1),
    ):
        evaluated = book.evaluate(db, {}, risk_config, "latest", now)
        risk = book.reprice(evaluated, {}, risk_config, now, None)
        scenario = scenarios.run(risk, 2)
        assert evaluated["positions"][0]["expired"] is (active == 1)
        assert evaluated["totals"]["barrel_delta"] == expected
        assert scenario["pnl_usd"] == 2 * expected
        assert scenario["coverage"] == dict(
            active=active, priced=active, excluded=[], complete=True
        )


def legacy_long(db):
    return db.execute(
        "INSERT INTO portfolio_positions(instrument_type, underlying, future_con_id, "
        "quantity, created_at, updated_at) VALUES ('FUTURE', 'CL', ?, 10, ?, ?) RETURNING id",
        (CLX, BEFORE, BEFORE),
    ).fetchone()[0]


@pytest.mark.parametrize(
    ("last_trade_date", "real_expiration_date", "qualified"),
    [
        ("20261022", "", True),
        ("202610", "20261022", True),
        ("", "", False),
        ("202610", "", False),
        ("20260230", "", False),
    ],
)
def test_direct_future_add_matches_picker(
    store, monkeypatch, last_trade_date, real_expiration_date, qualified
):
    from unittest.mock import Mock

    store.upsert_futures(
        [
            replace(
                ORIGINAL,
                last_trade_date=last_trade_date,
                real_expiration_date=real_expiration_date,
            )
        ],
        BEFORE,
    )
    db = OneShot(store)
    now = datetime.fromisoformat("2026-10-22T23:59:59Z")
    monkeypatch.setattr(
        portfolio, "datetime", Mock(wraps=datetime, **{"now.return_value": now})
    )
    raw = dict(instrument_type="FUTURE", quantity="10", future_con_id=str(CLX))
    assert (
        bool(portfolio_api.futures(db, {}, {"product": "CL"})["futures"]) is qualified
    )
    if qualified:
        result = portfolio_api.add(db, {}, raw)
        [position] = result["positions"]
        assert position["future_expires_at"] == "2026-10-23T04:00:00+00:00"
        assert result["totals"]["barrel_delta"] == 10_000
        portfolio.datetime.now.return_value = datetime.fromisoformat(
            position["future_expires_at"]
        )
        assert portfolio_api.futures(db, {}, {"product": "CL"})["futures"] == []
    with pytest.raises(
        ApiError, match="has expired" if qualified else "No verified futures expiry"
    ) as error:
        portfolio_api.add(db, {}, raw)
    assert error.value.status == 400
    assert len(portfolio.positions(db)) == int(qualified)


@pytest.mark.parametrize("dated", [True, False])
def test_expiry_evidence_controls_confirmed_exposure_and_scenario(
    store, monkeypatch, dated
):
    """Regression from the 2e2f6581 P0 expiry.py reproduction."""
    from unittest.mock import Mock

    undated = replace(ORIGINAL, last_trade_date="", real_expiration_date="")
    store.upsert_futures([ORIGINAL if dated else undated, HEDGE], BEFORE)
    db = OneShot(store)
    after_expiry = datetime.fromisoformat("2026-10-25T18:00:00Z")
    monkeypatch.setattr(
        portfolio,
        "datetime",
        Mock(wraps=datetime, **{"now.return_value": datetime.fromisoformat(BEFORE)}),
    )

    def add(cid, qty):
        return portfolio_api.add(
            db,
            {},
            dict(instrument_type="FUTURE", quantity=str(qty), future_con_id=str(cid)),
        )["changed_id"]

    risk_config = {"portfolio": {}, "pricing": {}}

    def evaluate(now=after_expiry):
        evaluated = book.evaluate(db, {}, risk_config, "latest", now)
        risk = book.reprice(evaluated, {}, risk_config, now, None)
        return evaluated, risk, scenarios.run(risk, 2)

    front = add(CLX, 10) if dated else legacy_long(db)
    if not dated:
        evaluated, risk, scenario = evaluate()
        assert evaluated["totals"]["barrel_delta"] is None
        assert risk["totals"]["barrel_delta"] is None
        assert scenario["pnl_usd"] is None
        assert scenario["coverage"]["complete"] is False

    hedge = add(CLZ, -10)
    evaluated, risk, scenario = evaluate()
    [long, short] = evaluated["positions"]
    assert long["id"] == front and long["quantity"] == 10
    assert short["id"] == hedge and short["values"]["price"] is None
    assert long["status"] == ("expired" if dated else "unverified_expiration")
    assert long["expired"] is dated
    assert long["exposure"] == dict.fromkeys(portfolio.EXPOSURES)
    assert (
        evaluated["totals"]["barrel_delta"] == risk["totals"]["barrel_delta"] == -10_000
    )
    assert evaluated["totals"]["missing"]["barrel_delta"] == int(not dated)
    assert risk["positions"][1]["priced"] is True
    assert risk["quality"]["complete"] is dated
    assert scenario["pnl_usd"] == -20_000
    assert scenario["coverage"] == dict(
        active=1 if dated else 2,
        priced=1,
        excluded=[]
        if dated
        else [
            dict(
                id=front, label=long["label"], reason=portfolio.UNVERIFIED_FUTURE_EXPIRY
            )
        ],
        complete=dated,
    )

    if not dated:
        store.upsert_futures([ORIGINAL], AFTER)
        store.upsert_futures([undated], BEFORE)
        active, _, active_scenario = evaluate(datetime.fromisoformat(AFTER))
        assert active["positions"][0]["id"] == front
        assert active["totals"]["barrel_delta"] == 0
        assert active_scenario["pnl_usd"] == 0
        assert active_scenario["coverage"] == dict(
            active=2, priced=2, excluded=[], complete=True
        )
        resolved, _, expired_scenario = evaluate()
        assert resolved["positions"][0]["status"] == "expired"
        assert resolved["totals"]["barrel_delta"] == -10_000
        assert expired_scenario["pnl_usd"] == -20_000
        assert expired_scenario["coverage"] == dict(
            active=1, priced=1, excluded=[], complete=True
        )


def test_terms(store, caplog):
    """First discovery rejects the micro-size CL and a legacy position stays uncovered."""
    now = datetime.fromisoformat("2026-10-13T16:00:00Z")
    micro = fut(902, "MCL", "MCLX6", "202611", "20261022", 100.0)
    wrong = replace(ORIGINAL, multiplier=100.0)
    assert select_futures([wrong], 1, now.date(), "CL") == []
    store.upsert_futures([wrong, micro], BEFORE)
    assert list(current(store)) == [None, None]
    assert "conflicts with the reviewed contract size (1000)" in caplog.text
    with store.read("ibkr") as db:
        assert (
            db.scalar(
                "SELECT multiplier FROM futures_contract_editions WHERE con_id = ?",
                [CLX],
            )
            == 100
        )
        assert read(db, "CL", CL_SPEC) == {}

    # Recreate an installed catalog and position written before size validation.
    with store.write() as db:
        legacy = db.row(
            "SELECT * FROM futures_contracts WHERE con_id = ?", [micro.con_id]
        )
        legacy.update(con_id=CLX, symbol="CL", local_symbol="CLX6", trading_class="CL")
        upsert_rows(db, "futures_contracts", [legacy], ["con_id"], tuple(legacy))
    db = OneShot(store)
    assert portfolio.futures_catalog(db, "CL", now=now) == []
    with pytest.raises(ValueError, match="reviewed contract size"):
        portfolio.add_position(db, "FUTURE", 10, future_con_id=CLX, now=now)
    cl_id = legacy_long(db)
    risk_config = {"portfolio": {}, "pricing": {}}

    def evaluate():
        evaluated = book.evaluate(db, {}, risk_config, "latest", now)
        risk = book.reprice(evaluated, {}, risk_config, now, None)
        return evaluated, scenarios.run(risk, 5)

    evaluated, scenario = evaluate()
    assert evaluated["totals"]["barrel_delta"] is None
    assert scenario["pnl_usd"] is None
    assert scenario["coverage"]["complete"] is False

    portfolio.add_position(db, "FUTURE", -50, future_con_id=micro.con_id, now=now)
    evaluated, scenario = evaluate()
    assert evaluated["positions"][0]["exposure"] == dict.fromkeys(portfolio.EXPOSURES)
    assert evaluated["totals"]["barrel_delta"] == -5_000
    assert evaluated["totals"]["missing"]["barrel_delta"] == 1
    assert evaluated["quality"]["partial"] == 1
    assert scenario["pnl_usd"] == -25_000
    assert scenario["coverage"]["complete"] is False
    assert scenario["coverage"]["excluded"][0]["id"] == cl_id
    assert "reviewed contract size" in scenario["coverage"]["excluded"][0]["reason"]

    # Test the risk guard with an upstream row that incorrectly passed exposure validation.
    row = evaluated["positions"][0]
    row.update(
        multiplier=100,
        multiplier_warning=None,
        warnings=[],
        status="ok",
        exposure=portfolio.exposure(10, 100, 1, 0, 0, 0),
    )
    risk = book.reprice(evaluated, {}, risk_config, now, None)
    assert risk["totals"]["barrel_delta"] == -5_000
    assert risk["positions"][0]["priced"] is False
    assert scenarios.run(risk, 5)["coverage"] == scenario["coverage"]

    paths = [store.database_path(name) for name in STORES]
    store.storage.release()
    [issue] = check(*paths)
    assert (issue["database"], issue["con_id"], issue["expected_multiplier"]) == (
        "options",
        CLX,
        1000,
    )
    assert issue["edition"] is None

    store.upsert_futures([ORIGINAL], AFTER)
    store.upsert_futures([wrong], BEFORE)  # stale replay of the original evidence
    store.upsert_futures([wrong], AFTER)  # conflict at the valid observation instant
    later = "2026-10-13T12:00:00Z"
    store.upsert_futures([wrong], later)
    assert all(row["multiplier"] == 1000 for row in current(store))
    assert [row["con_id"] for row in portfolio.futures_catalog(db, "CL", now=now)] == [
        CLX
    ]
    with store.read("ibkr") as db_history:
        versions = ContractHistory(read(db_history, "CL", CL_SPEC))
        assert versions.at(datetime.fromisoformat(AFTER)) == []
        assert versions.at(now)[0]["con_id"] == CLX

    evaluated, scenario = evaluate()
    assert evaluated["totals"]["barrel_delta"] == 5_000
    assert evaluated["totals"]["missing"]["barrel_delta"] == 0
    assert scenario["pnl_usd"] == 25_000
    assert scenario["coverage"] == dict(active=2, priced=2, excluded=[], complete=True)


def test_other_fixed_and_unreviewed_future_sizes(store):
    ng = fut(903, "NG", "NGX6", "202611", "20261022", 100.0)
    unknown = fut(904, "UNKNOWN", "UNKNOWNX6", "202611", "20261022", 175.0)
    upload(store, "future", ng, BEFORE)
    store.upsert_futures([unknown], BEFORE)
    assert list(current(store, ng.con_id)) == [None, None]
    assert all(row["multiplier"] == 175 for row in current(store, unknown.con_id))
    assert select_futures([unknown], 1, datetime.fromisoformat(AFTER).date()) == [
        unknown
    ]


def test_reviewed_option_size_is_checked_before_publication(store):
    store.upsert_futures([ORIGINAL], BEFORE)
    option = OPTIONS[1001]
    wrong = replace(option, multiplier=100)
    alternate = replace(option, con_id=3001, trading_class="ADJ", multiplier=150)
    ids, rejected = store.upsert_option_contracts(
        {option.expiry_key: [wrong], alternate.expiry_key: [alternate]}, {}, BEFORE
    )
    assert set(ids) == {alternate.con_id}
    assert rejected[0][0] == wrong
    assert "reviewed contract size" in rejected[0][1]
    # The wire importer has its own entry point and uses the same fixed terms.
    data = dict(
        zip(("underlying_con_id", "trading_class", "expiry"), option.expiry_key)
    )
    import_batch(
        store,
        {
            "schema": 1,
            "origin": "test",
            "rows": [
                dict(
                    kind="option_expiry",
                    key=event_key("option_expiry", data),
                    data=data,
                )
            ],
        },
    )
    with pytest.raises(IngestError) as error:
        upload(store, "option_contract", wrong, BEFORE)
    assert "reviewed contract size" in error.value.rejected[0]["error"]
    upload(store, "option_contract", option, AFTER)
    with store.read() as db:
        assert dict(db.execute("SELECT con_id, multiplier FROM option_contracts")) == {
            option.con_id: 1000,
            alternate.con_id: 150,
        }

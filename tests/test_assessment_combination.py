"""How an assessment combines its dimensions and presents context that never votes."""

import json
from datetime import date

import pytest

from backend.analytics.assessment import context, forecast_context, prepare

TODAY = date(2026, 12, 24)


def dimension(direction, confidence="medium", state="directional evidence"):
    return dict(direction=direction, confidence=confidence, state=state, conflicts=[])


def assessed(curve, products):
    return dict(curve=curve, products=products)


@pytest.mark.parametrize(
    ("curve", "products", "overall", "relationship"),
    [
        (dimension("bullish"), dimension("bullish"), "bullish", "agrees"),
        (dimension("bullish"), dimension("bullish"), "bearish", "disagrees"),
        (dimension("bullish"), dimension("bullish"), "neutral", "mixed or neutral"),
        (dimension("bullish"), dimension("bearish"), "bullish", "mixed or neutral"),
        (
            dimension("neutral", "insufficient"),
            dimension("neutral", "insufficient"),
            "bullish",
            "insufficient market confirmation",
        ),
    ],
)
def test_market_confirmation_relationship(curve, products, overall, relationship):
    result = prepare.market_confirmation(assessed(curve, products), dimension(overall))
    assert result["relationship"] == relationship


def test_conflicting_dimension_lowers_the_overall_confidence():
    dimensions = {name: dimension("bullish") for name in prepare.FUNDAMENTAL}
    assert "has_conflicts" not in prepare.fundamental_overall(dimensions)
    dimensions["demand"]["state"] = "conflicting evidence"
    overall = prepare.fundamental_overall(dimensions)
    assert overall["has_conflicts"]
    assert overall["confidence"] == "low"
    assert overall["state"] == "conflicting evidence"


@pytest.mark.parametrize(
    ("period", "freshness", "conflicts"),
    [
        ("2026-12-18", "fresh", 1),
        ("2026-12-23", "fresh", 0),
        ("2026-12-18", "stale", 0),
    ],
)
def test_gulf_shut_in_conflicts_only_with_older_production(
    period, freshness, conflicts
):
    supply = dimension("bearish")
    gulf = dict(
        source="Official Gulf offshore shut-in",
        freshness=freshness,
        current=250_000,
        period="2026-12-23",
        input_key="context/gulf",
    )
    production = dict(source_series_id="WCRFPUS2", period=period)
    prepare.flag_gulf_shut_in(supply, [production], [gulf])
    assert len(supply["conflicts"]) == conflicts
    assert supply["confidence"] == ("low" if conflicts else "medium")


def test_positioning_reports_a_missing_series_without_hiding_the_other(monkeypatch):
    def series(kind):
        return dict(
            id=f"CFTC/{kind}",
            source="CFTC",
            source_series_id=f"cl_nymex/{kind}",
            title=kind,
            frequency="weekly",
            unit="contracts",
            sha256=kind,
            file=f"{kind}.json",
            sync_status="ok",
        )

    catalog = dict(series=[series("managed_money_net"), series("open_interest")])
    points = {"CFTC/managed_money_net": 50, "CFTC/open_interest": 200}
    monkeypatch.setattr(
        prepare,
        "energy_history",
        lambda _, item: dict(
            points=[dict(date="2026-12-15", value=points[item["id"]])]
        ),
    )
    hashes, objects = {}, {}
    results, errors = prepare.positioning(None, catalog, TODAY, hashes, objects)
    assert [r["current"] for r in results] == [25, None]
    assert [e["id"] for e in errors] == ["missing-ICE"]
    assert set(objects) == set(points)


def test_unavailable_forecasts_become_missing_context(tmp_path):
    hashes = {}
    items, details = forecast_context.forecast_context(tmp_path, TODAY, hashes, {})
    assert [(i["source"], i["freshness"]) for i in items] == [
        ("steo", "missing"),
        ("opec", "missing"),
    ]
    assert not details and not hashes


def test_damaged_previous_opec_edition_is_excluded_from_the_comparison(
    tmp_path, monkeypatch
):
    editions = {
        month: dict(
            vintage=month, released="2026-12-10", file=f"{month}.json", sha256=month
        )
        for month in ("2026-11", "2026-12")
    }

    def read(_, edition):
        if edition["vintage"] == "2026-11":
            raise ValueError("checksum mismatch")
        rows = [("Iran", "2026-10"), ("Iraq", "2026-11")]
        return dict(
            production=[dict(basis="secondary", country=c, period=p) for c, p in rows]
        )

    directory = tmp_path / "data/derived/opec"
    directory.mkdir(parents=True)
    (directory / "index.json").write_text(json.dumps({}))
    monkeypatch.setattr(
        forecast_context, "select_reports", lambda *_, **__: (editions, {})
    )
    monkeypatch.setattr(forecast_context, "read_report", read)
    monkeypatch.setattr(
        forecast_context, "opec_analysis", lambda _, previous: dict(previous=previous)
    )
    hashes, details = {}, {}
    item = forecast_context.opec_item(tmp_path, TODAY, hashes, {}, {}, details)
    assert item["freshness"] == "fresh"
    assert [r["country"] for r in item["observations"]] == ["Iraq"]
    assert details["opec"]["previous"] is None
    assert details["opec"]["edition_exclusions"] == {"2026-11": "checksum mismatch"}
    assert set(hashes) == {"opec"}


def test_infrastructure_context_uses_the_latest_state_known_at_the_cutoff(
    tmp_path, monkeypatch
):
    columns = (
        "date,asset_id,asset,as_of_at,latest_observation_at,freshness,inferred_status,"
        "confidence,confidence_reason,supporting_evidence,conflicting_evidence,revision_id"
    )
    rows = [
        "2026-12-23,yanbu,Yanbu,2026-12-23T01,2026-12-22T00,fresh,open,low,why,,,first",
        "2026-12-23,yanbu,Yanbu,2026-12-23T05,2026-12-22T00,fresh,closed,low,why,,,revised",
        "2026-12-25,yanbu,Yanbu,2026-12-25T01,2026-12-25T00,fresh,open,low,why,,,later",
    ]
    content = "\n".join([columns, *rows]).encode()
    monkeypatch.setattr(context, "data_exists", lambda _: True)
    monkeypatch.setattr(context, "read_data_bytes", lambda _: content)
    monkeypatch.setattr(context, "freeze", lambda _root, key, *_: key)
    (item,) = context.infrastructure_context(tmp_path, TODAY, {}, {})
    assert item["revision_id"] == "revised"
    assert (item["freshness"], item["age_days"]) == ("fresh", 2)

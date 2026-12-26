"""Cross-consumer comparisons with hand-calculated cutoff expectations."""

from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import json
from types import SimpleNamespace

import numpy as np
import pytest

from backend.analytics.asof import wngsr_archive
from backend.analytics.assessment import oil_components, response_publication
from backend.analytics.positioning_model import estimators
from backend.analytics.quantlab import api, data, saved
from backend.analytics.quantlab.dated_prices import DatedPrices
from backend.analytics.trading_signals import metrics, reconstruct, verified_prices
from backend.markets.energy.catalog import Catalog
from backend.markets.energy.pit import timestamp
from backend.markets.macro_market import publisher_vintages


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("second, expected", [(101, 1), (102, None), (None, None)])
def test_agreement_at_board_boundary_and_late_correction(
    tmp_path, monkeypatch, reverse, second, expected
):
    view = SimpleNamespace(db=None, vintage_cutoff=lambda _: 10)
    monkeypatch.setattr(Catalog, "at", lambda _: nullcontext(view))
    rows = []
    for issue, day, value in (("a", 7, 101), ("b", 7, second), ("c", 9, 150)):
        for period, reading in (("2025-01-03", 100), ("2025-01-06", value)):
            rows.append(
                dict(
                    available_at=f"2025-01-0{day}T15:00:00Z",
                    source_dataset=issue,
                    edition=issue,
                    edition_hash=issue,
                    period=period,
                    value=reading,
                )
            )
    monkeypatch.setattr(
        publisher_vintages, "records", lambda *a, **k: rows[::-1] if reverse else rows
    )
    monkeypatch.setattr(data, "futures", lambda *a, **k: data.series([], [], []))
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    params = dict(
        study="conditional", indicator="real", start="2025-01-01", end="2025-01-08"
    )
    fresh = api.run(tmp_path, params, "study")
    assert fresh["signal_count"] == int(expected is not None)
    run = api.run(tmp_path, params, "save")
    assert run["result"] == fresh
    rows.clear()
    replay = api.run(tmp_path, dict(id=run["id"]), "replay")
    assert replay["replay"]["matches"]
    assert replay["inputs"]["signals"] == (
        [] if expected is None else [["2025-01-07", expected]]
    )
    assert replay["result"] == fresh


@pytest.mark.parametrize("reverse", [False, True])
def test_timeline_instants_and_independent_metric_cutoffs(reverse):
    events = [
        ("2026-01-01T22:00:00-03:00", 2),
        ("2026-01-02T00:00:00Z", 1),
        ("2026-01-02T02:00:00Z", 3),
        ("2026-01-02T03:00:00+01:00", 4),
    ]
    timeline = reconstruct.Timeline(events[::-1] if reverse else events)
    assert [
        timeline.at(timestamp(f"2026-01-02T0{hour}:00:00Z")) for hour in range(3)
    ] == [1, 2, None]
    cutoff = "2026-01-02T00:00:00Z"
    rows = [
        metrics.metric("inv.crude.level", 450, available_at=stamp)
        for stamp in (
            cutoff,
            None,
            "2026-01-02T00:00:00.000001Z",
            "2026-01-01T21:00:00",
        )
    ]
    assert [
        row["value"] for row in metrics.verified_metrics(rows, timestamp(cutoff))
    ] == [450, None, None, None]
    assert all(row["value"] == 450 for row in rows)


@pytest.mark.parametrize(
    "entry", ["late identity", "late close", "missing", "zero", "corrected"]
)
def test_strict_outcomes_freeze_session_and_replay_without_market(
    tmp_path, monkeypatch, entry
):
    early = timestamp("2025-01-01T00:00:00Z")
    after = timestamp("2025-01-07T00:00:00Z")
    identities = {
        cid: [
            (
                after if cid == 2 and entry == "late identity" else early,
                dict(con_id=cid, delivery_month=month, expiration_date=expiry),
            )
        ]
        for cid, month, expiry in [
            (1, "2025-01", "2024-12-19"),
            (2, "2025-02", "2025-01-21"),
        ]
    }
    bars = {(2, "2025-01-07"): [(after, 110, 110, 110, 110)]}
    if entry != "missing":
        seen = after if entry == "late close" else timestamp("2025-01-06T23:59:59Z")
        close = 0 if entry == "zero" else 100
        bars[2, "2025-01-06"] = [(seen, close, close, close, close)]
        if entry != "late close":
            # An edition arriving one microsecond later cannot reprice the entry.
            bars[2, "2025-01-06"].append(
                (timestamp("2025-01-06T23:59:59.000001Z"), 200, 200, 200, 200)
            )
    prices = DatedPrices.from_editions(bars, identities, market="CL")
    monkeypatch.setattr(data, "futures", lambda *a, **kw: prices)
    inputs = verified_prices.capture(tmp_path, "2025-01-03", "2025-01-07")
    bars.clear()
    for evidence in (inputs, json.loads(json.dumps(inputs))):
        cl = verified_prices.VerifiedCL(evidence, "2025-01-07")
        i = cl.next_session_after("2025-01-03")
        if entry == "corrected":
            assert cl.prices[i] == 100
            assert cl.usd_path(i, 1) == [10]
            assert np.expm1(cl.path(i, 1)[0]) == pytest.approx(0.1)
            assert cl.path(i, 2) is None
        else:
            assert i is None
            assert cl.log_returns[-1] is None


def test_inner_training_purges_delayed_target_then_refits():
    x = np.arange(12, dtype=float)[:, None]
    y = np.arange(12, dtype=float)
    y[7] = -1000
    published = np.arange(12) + 1
    published[7] = 10
    fit = estimators.choose_ridge(
        x, y, [10, 0], 4, published=published, decisions=np.arange(12)
    )
    assert fit.lam == 0
    assert fit.intercept == pytest.approx((66 - 1007) / 12)


@pytest.mark.parametrize("order", [(12, 11, 12), (11, 12, 11)])
def test_response_cache_cannot_travel_back_in_time(tmp_path, order):
    for hour in order:
        now = datetime(2026, 1, 1, hour, tzinfo=timezone.utc)

        def build(_memo):
            return {"hour": hour}, (now + timedelta(hours=1)).timestamp()

        response_publication.refresh_response(tmp_path, "gas", ["same"], now, build)
        path = response_publication.publication_path(tmp_path, "gas")
        assert json.loads(path.read_text()) == {"hour": hour}


def test_missing_positioning_snapshot_does_not_promote_history(monkeypatch):
    prior = oil_components.point("2025-01-01", None, 1, 55)
    monkeypatch.setattr(oil_components, "positioning_history", lambda *_: [prior])
    result = oil_components.positioning_component(
        {}, [], datetime(2025, 1, 10, tzinfo=timezone.utc)
    )
    assert result["current"] is None
    assert result["history"] == [prior]


def test_wngsr_joins_only_fields_available_by_anchor():
    period = "2025-01-03"
    fields = {
        "level": dict(publication_date="2025-01-09", value=3000),
        "average": dict(publication_date="2025-01-10", value=2500),
        "deviation": dict(publication_date="2025-01-11", value=400),
    }
    for day, expected in [(11, 400), (9, None), (10, None), (11, 400)]:
        result = wngsr_archive.through({period: fields}, str(date(2025, 1, day)))
        assert wngsr_archive.seasonal(result[period]) == expected

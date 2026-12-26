"""Scenarios, market context and expectations-vs-reality (temp root with fixture copies of the read-only sources)."""

from datetime import date, datetime, timedelta, timezone
import csv
import gzip
import hashlib
import io
import json

import pytest

import backend.storage as storage
from tests.storage_seed import seed_text

from backend.analytics.market_intelligence import (
    expectations,
    market_context,
    scenarios,
)
from backend.analytics.market_intelligence.api import ApiError, handle
from backend.analytics.market_intelligence.store import SEED_SCENARIOS, Store

TODAY = date.today()
NOW = datetime.now(timezone.utc)


def d(n):
    return (TODAY + timedelta(days=n)).isoformat()


def iso_ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ fixture sources
def sessions(n=70):
    out, day = [], TODAY - timedelta(days=1)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day -= timedelta(days=1)
    return sorted(out)


CONTRACTS = [
    ("CLA", d(-40), "m1"),
    ("CLB", d(10), "m2"),
    ("CLC", d(40), "m3"),
    ("CLD", d(70), "m4"),
]


def build_price_dbs(root):
    """CL daily bars in ibkr.duckdb and CL skew runs in options.duckdb of the temporary root (fixture rows via SQL)."""
    st = storage.for_root(root)
    rows = []
    for i, s in enumerate(sessions()):
        for k, (sym, expiry, month) in enumerate(CONTRACTS):
            if s < expiry:
                rows.append(
                    (
                        k + 1,
                        s,
                        sym,
                        sym,
                        f"2027-0{k + 1}",
                        expiry,
                        100.0 - i * 0.2 - k * 1.0,
                    )
                )
    with st.write("ibkr") as db:
        db.executemany(
            "INSERT INTO futures_daily_bars (con_id, session_date, what_to_show, use_rth, product, local_symbol, "
            "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at) "
            "VALUES (?, ?, 'TRADES', 0, 'CL', ?, ?, ?, ?, ?, 'x', 'x')",
            rows,
        )
    with st.write("options") as db:
        for run, day, status in (
            (1, d(-10), "ok"),
            (2, d(-1), "ok"),
            (3, d(0), "failed"),
        ):
            db.execute(
                "INSERT INTO analytics_runs (id, module, symbol, calculated_at, as_of, trading_date, status, method_version) "
                "VALUES (?, 'volatility', 'CL', 'x', ?, ?, ?, 'v1')",
                [run, day + "T18:00:00Z", day, status],
            )
        for run, rr in ((1, 2.0), (2, -1.5)):
            for con_id, sym in ((2, "CLB"), (3, "CLC")):
                db.execute(
                    "INSERT INTO volatility_skew (analytics_run_id, future_con_id, future_local_symbol, method_version, "
                    "target_delta, risk_reversal, atm_iv, put_iv, call_iv, status, calculated_at) "
                    "VALUES (?, ?, ?, 'v1', 0.25, ?, 40, 41, 39, 'ok', 'x')",
                    [run, con_id, sym, rr],
                )


def write_weekly(path, series, start_value, step):
    day = TODAY - timedelta(days=(TODAY.weekday() - 4) % 7 or 7)  # last Friday
    rows = []
    for i in range(6 * 53):
        rows.append((day - timedelta(weeks=i)).isoformat())
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(
        ["period", "series", "series-description", "value", "units", "first_seen_at"]
    )
    for i, p in enumerate(sorted(rows)):
        w.writerow(
            [p, series, series, start_value + i * step, "MBBL", "2026-01-01T00:00:00Z"]
        )
    seed_text(path, f.getvalue())


def build_clean(clean, tankers_yoy=-97.7, tamper=False):
    eia = clean / "eia"
    write_weekly(eia / "us_commercial_crude_stocks_weekly.csv", "WCESTUS1", 400000, 10)
    write_weekly(eia / "cushing_crude_stocks_weekly.csv", "CUSHING", 25000, 0)
    write_weekly(eia / "us_spr_crude_stocks_weekly.csv", "WCSSTUS1", 600000, -1000)
    write_weekly(eia / "us_crude_production_weekly.csv", "WCRFPUS2", 12000, 5)
    steo = clean / "steo"
    steo.mkdir(parents=True)
    month = d(30)[:7]
    for vintage, value in (("2026-01", 70.0), ("2026-02", 74.5)):
        (steo / f"{vintage}-abc-p2-x.json").write_text(
            json.dumps(
                {
                    "vintage": vintage,
                    "released": f"{vintage}-10",
                    "series": {},
                    "values": {
                        "wtipuus": [
                            {"period": month, "value": value, "status": "forecast"}
                        ]
                    },
                }
            )
        )
    pw = clean / "portwatch_global"
    (pw / "objects").mkdir(parents=True)
    raw = "date,observed,provisional,n_tanker_7d,n_tanker_7d_prior_year,n_tanker_7d_yoy_pct,capacity_tanker_7d_yoy_pct\n"
    raw += f"{d(-3)},True,False,40,41,-2.4,-3\n{d(-2)},True,True,1.0,43.6,{tankers_yoy},-99.8\n{d(-1)},False,True,,,,\n"
    blob = gzip.compress(raw.encode())
    obj = pw / "objects" / "h.csv.gz"
    obj.write_bytes(blob)
    sha = hashlib.sha256(blob).hexdigest() if not tamper else "0" * 64
    (pw / "current.json").write_text(
        json.dumps(
            {
                "attribution": "PortWatch",
                "files": {
                    "series": {
                        "chokepoints": {
                            "chokepoint6": {
                                "path": "data/clean/portwatch_global/objects/h.csv.gz",
                                "sha256": sha,
                            }
                        }
                    }
                },
            }
        )
    )


@pytest.fixture()
def root(tmp_path, monkeypatch):
    for var in ("MARKET_INTELLIGENCE_DB", "MI_PRICE_DB", "MI_CLEAN_DIR"):
        monkeypatch.delenv(var, raising=False)
    build_price_dbs(tmp_path)
    build_clean(tmp_path / "data" / "clean")
    Store(tmp_path).close()
    return tmp_path


def seeded_items(
    root,
    probs=(20, 25, 35, 15, 5),
    ranges=((60, 72), (75, 88), (82, 95), (95, 115), (110, 140)),
):
    view = handle("scenarios", {}, root=root)
    items = []
    for row, p, (lo, hi) in zip(view["scenarios"], probs, ranges):
        items.append(
            {
                k: row[k]
                for k in (
                    "id",
                    "slug",
                    "title",
                    "description",
                    "direction",
                    "exclusive",
                    "active",
                )
            }
            | {"probability_pct": p, "wti_low": lo, "wti_high": hi}
        )
    return items


# ------------------------------------------------------------------ validation and arithmetic
class TestValidation:
    def rows(self, *specs):
        return [
            {
                "title": f"S{i}",
                "probability_pct": p,
                "wti_low": lo,
                "wti_high": hi,
                **extra,
            }
            for i, (p, lo, hi, extra) in enumerate(specs)
        ]

    def test_sum_must_be_100(self):
        with pytest.raises(scenarios.ScenarioError, match="sum to 110%"):
            scenarios.validate(self.rows((60, 70, 80, {}), (50, 80, 90, {})))
        assert (
            len(scenarios.validate(self.rows((60, 70, 80, {}), (40, 80, 90, {})))) == 2
        )

    def test_non_exclusive_and_inactive_rows_are_outside_the_sum(self):
        rows = self.rows(
            (60, 70, 80, {}),
            (40, 80, 90, {}),
            (30, 90, 120, {"exclusive": False}),
            (99, None, None, {"active": False}),
        )
        assert len(scenarios.validate(rows)) == 4

    @pytest.mark.parametrize(
        "spec, message",
        [
            (((50, 80, 70, {}), (50, 80, 90, {})), "low is above"),
            (((50, None, None, {}), (50, 80, 90, {})), "WTI range is required"),
            (((50, 80, None, {}), (50, 80, 90, {})), "both WTI low and high"),
            (((None, 80, 90, {}), (100, 80, 90, {})), "probability is required"),
            (((100, 80, 90, {}),), "At least two"),
        ],
    )
    def test_row_problems(self, spec, message):
        with pytest.raises(scenarios.ScenarioError, match=message):
            scenarios.validate(self.rows(*spec))

    def test_zero_probability_needs_no_range(self):
        assert scenarios.validate(self.rows((0, None, None, {}), (100, 80, 90, {})))

    @pytest.mark.parametrize(
        "bad",
        [
            {"probability_pct": 101},
            {"probability_pct": "x"},
            {"probability_pct": True},
            {"wti_low": 0.5, "wti_high": 10},
            {"title": ""},
            {"direction": "up"},
            {"title": "x" * 121},
        ],
    )
    def test_field_checks(self, bad):
        rows = self.rows((50, 70, 80, {}), (50, 80, 90, {}))
        rows[0].update(bad)
        with pytest.raises(scenarios.ScenarioError):
            scenarios.validate(rows)

    def test_horizon_checks(self):
        assert scenarios.parse_horizon(d(30)) == d(30)
        for bad in (d(0), d(-5), d(3 * 366 + 2), "2026-13-01", "tomorrow", None):
            with pytest.raises(scenarios.ScenarioError):
                scenarios.parse_horizon(bad)


class TestSummary:
    ROWS = [
        {"probability_pct": p, "wti_low": lo, "wti_high": hi}
        for p, lo, hi in (
            (20, 60, 72),
            (25, 75, 88),
            (35, 82, 95),
            (15, 95, 115),
            (5, 110, 140),
        )
    ]

    def test_weighted_price_and_distance_from_futures(self):
        s = scenarios.summarize(self.ROWS, 84.14)
        assert (
            s["weighted_price"] == 86.55
        )  # 0.2*66 + 0.25*81.5 + 0.35*88.5 + 0.15*105 + 0.05*125
        assert (s["weighted_low"], s["weighted_high"]) == (79.2, 93.9)
        assert (s["range_low"], s["range_high"]) == (60, 140)
        assert s["expected_change"] == 2.41
        assert s["weighted_upside"] + s["weighted_downside"] == pytest.approx(
            s["expected_change"], abs=0.02
        )
        assert (s["probability_above"], s["probability_below"]) == (55, 45)
        assert (s["max_upside"], s["max_downside"]) == (55.86, -24.14)

    def test_incomplete_inputs_give_no_summary(self):
        assert scenarios.summarize(self.ROWS[:4], 80) is None  # sums to 95
        rows = [dict(r) for r in self.ROWS]
        rows[0]["wti_low"] = None
        assert scenarios.summarize(rows, 80) is None
        assert "expected_change" not in scenarios.summarize(self.ROWS, None)

    def test_non_exclusive_rows_do_not_move_the_weighted_price(self):
        extra = self.ROWS + [
            {"probability_pct": 40, "wti_low": 200, "wti_high": 300, "exclusive": False}
        ]
        assert scenarios.summarize(extra, 84.14)["weighted_price"] == 86.55


# ------------------------------------------------------------------ market context
class TestMarketContext:
    def test_curve_reference_contract_and_changes(self, root):
        bars = market_context.load_bars(root)
        curve = market_context.wti_curve(bars)
        assert curve["front"]["contract"] == "CLB"  # CLA expired
        assert [c["contract"] for c in curve["contracts"]] == ["CLB", "CLC", "CLD"]
        assert curve["spreads"]["m1_m2"] == 1.0
        assert (
            curve["changes"]["1w"]["contract"] == "CLB"
            and curve["changes"]["1w"]["change"] < 0
        )
        assert market_context.reference_contract(curve, d(20))["contract"] == "CLC"
        assert market_context.reference_contract(curve, d(65))["contract"] == "CLD"
        assert market_context.reference_contract(curve, d(200)) is None

    def test_front_series_rolls_at_expiry(self, root):
        series = market_context.front_series(market_context.load_bars(root), d(-80))
        rolled = [s for s in series if s["roll"]]
        assert [s["contract"] for s in rolled] == ["CLB"]
        assert rolled[0]["date"] >= d(-40)

    def test_skew_uses_latest_ok_run_and_week_earlier(self, root):
        s = market_context.skew(root, ["CLB", "CLX"])
        assert s["trading_date"] == d(-1) and s["compare_date"] == d(-10)
        assert s["contracts"] == [
            {
                "contract": "CLB",
                "risk_reversal": -1.5,
                "atm_iv": 40.0,
                "put_iv": 41.0,
                "call_iv": 39.0,
                "status": "ok",
                "rr_change": -3.5,
            }
        ]

    def test_weekly_inventories_against_five_year_average(self, root):
        inv = market_context.inventories(root)
        crude = inv["commercial_crude"]
        assert (
            crude["change_1w"] == 0.0 and crude["change_4w"] == 0.0
        )  # 10 kb steps round to 0.0 mb
        assert crude["vs_5y"] == pytest.approx(
            1.6, abs=0.1
        )  # rising series: ~3 years of 53 weeks x 10 kb above average
        assert inv["spr"]["vs_5y"] < 0

    def test_steo_revision_between_vintages(self, root):
        s = market_context.steo(root, d(30))
        assert (
            s["vintage"],
            s["previous_vintage"],
            s["value"],
            s["previous_value"],
            s["revision"],
        ) == ("2026-02", "2026-01", 74.5, 70.0, 4.5)

    def test_hormuz_reads_latest_observed_row(self, root):
        h = market_context.hormuz(root)
        assert (
            h["date"] == d(-2)
            and h["state"] == "disrupted"
            and h["provisional"] is True
        )

    def test_hormuz_integrity_and_missing_sources_degrade(self, tmp_path):
        build_clean(tmp_path / "data" / "clean", tamper=True)
        assert "integrity" in market_context.hormuz(tmp_path)["error"]
        ctx = market_context.context(tmp_path / "nowhere", d(30))
        assert (
            ctx["wti"]["error"]
            and ctx["hormuz"]["error"]
            and ctx["steo"]["error"]
            and ctx["reference"] is None
        )
        assert all(v["error"] for v in ctx["inventories"].values())


# ------------------------------------------------------------------ API: scenarios
class TestScenarioApi:
    def test_view_seeds_and_references_contract(self, root):
        v = handle("scenarios", {"horizon": d(20)}, root=root)
        assert [r["slug"] for r in v["scenarios"]] == [s[0] for s in SEED_SCENARIOS]
        assert all(
            r["probability_pct"] is None for r in v["scenarios"]
        )  # nothing invented
        assert v["summary"] is None and not v["horizon_saved"]
        assert v["context"]["reference"]["contract"] == "CLC"

    def test_save_then_view_and_history(self, root):
        items = seeded_items(root)
        saved = handle(
            "scenario_save",
            {"horizon": d(20), "items": items, "note": "base"},
            root=root,
        )
        ref = handle("scenarios", {"horizon": d(20)}, root=root)["context"][
            "reference"
        ]["close"]
        assert saved["summary"]["reference_price"] == ref
        v = handle("scenarios", {"horizon": d(20)}, root=root)
        assert v["horizon_saved"] and v["horizon_note"] == "base"
        assert [r["probability_pct"] for r in v["scenarios"]] == [20, 25, 35, 15, 5]
        assert v["summary"]["weighted_price"] == 86.55
        assert v["revisions"][0]["reference_contract"] == "CLC"
        assert handle("scenarios", {}, root=root)["horizon"] == d(
            20
        )  # nearest saved future horizon is the default
        items[0]["probability_pct"], items[1]["probability_pct"] = 10, 35
        handle("scenario_save", {"horizon": d(20), "items": items}, root=root)
        v = handle("scenarios", {"horizon": d(20)}, root=root)
        assert [r["probability_pct"] for r in v["scenarios"]][:2] == [10, 35] and len(
            v["revisions"]
        ) == 2
        other = handle("scenarios", {"horizon": d(60)}, root=root)
        assert all(
            r["probability_pct"] is None for r in other["scenarios"]
        )  # per horizon

    def test_invalid_save_changes_nothing(self, root):
        items = seeded_items(root)
        items[0]["probability_pct"] = 30
        with pytest.raises(ApiError, match="sum to 110%") as e:
            handle("scenario_save", {"horizon": d(20), "items": items}, root=root)
        assert e.value.status == 400
        assert handle("scenarios", {}, root=root)["horizons"] == []
        with pytest.raises(ApiError, match="future"):
            handle(
                "scenario_save",
                {"horizon": d(-1), "items": seeded_items(root)},
                root=root,
            )
        with pytest.raises(ApiError, match="horizon must be a date"):
            handle("scenarios", {"horizon": "soon"}, root=root)

    def test_add_rename_and_remove_scenarios(self, root):
        items = seeded_items(root, probs=(20, 25, 35, 15, 0))
        items[4]["active"] = False
        items[0]["title"] = "De-escalation"
        items.append(
            {
                "title": "Demand shock",
                "direction": "bearish",
                "probability_pct": 5,
                "wti_low": 50,
                "wti_high": 60,
                "exclusive": True,
            }
        )  # 20 + 25 + 35 + 15 + 5 = 100; the removed row is outside the sum
        handle("scenario_save", {"horizon": d(20), "items": items}, root=root)
        v = handle("scenarios", {"horizon": d(20)}, root=root)
        assert [r["title"] for r in v["scenarios"]][0] == "De-escalation"
        assert "regional_disruption" not in [r["slug"] for r in v["scenarios"]]
        assert (
            v["scenarios"][-1]["title"] == "Demand shock"
            and v["scenarios"][-1]["probability_pct"] == 5
        )
        with pytest.raises(ApiError, match="Scenario not found"):
            handle(
                "scenario_save",
                {"horizon": d(20), "items": [dict(items[0], id=999)] + items[1:]},
                root=root,
            )

    def test_reseed_does_not_restore_a_removed_scenario(self, root):
        items = seeded_items(root, probs=(20, 25, 35, 20, 0))
        items[4]["active"] = False
        handle("scenario_save", {"horizon": d(20), "items": items}, root=root)
        Store(root).close()
        assert len(handle("scenarios", {}, root=root)["scenarios"]) == 4


# ------------------------------------------------------------------ expectations vs reality
def add_market(db, mid, question, deadline, closed=0, resolved=None):
    now = iso_ts(NOW)
    db.execute(
        "INSERT OR IGNORE INTO pm_events (id, slug, title, url, first_seen, last_seen) VALUES (?,?,?,?,?,?)",
        ("e1", "e1", "Hormuz", "https://polymarket.com/event/e1", now, now),
    )
    db.execute(
        """INSERT INTO pm_markets (id, event_id, slug, question, outcomes, token_ids, outcome_prices, deadline, closed,
                  resolved_outcome, last_trade, url, category, relevance, quality, first_seen, last_seen, raw)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            mid,
            "e1",
            f"m{mid}",
            question,
            '["Yes","No"]',
            json.dumps([f"t{mid}", f"n{mid}"]),
            '["1","0"]' if resolved else '["0.4","0.6"]',
            deadline,
            closed,
            resolved,
            0.4,
            f"https://polymarket.com/m{mid}",
            "shipping_chokepoints",
            3,
            "good",
            now,
            now,
            "{}",
        ),
    )


def approve(db, mid, driver):
    driver_id = db.execute(
        "SELECT id FROM drivers WHERE name = ?", (driver,)
    ).fetchone()[0]
    db.execute(
        "INSERT INTO pm_driver_mappings (market_id, driver_id, source, status, created_at) VALUES (?,?, 'rules', 'approved', ?)",
        (mid, driver_id, iso_ts(NOW)),
    )
    return driver_id


def add_development(db, driver_id, summary, when, **extra):
    cols = {
        "driver_id": driver_id,
        "summary": summary,
        "occurred_at": iso_ts(when),
        "created_at": iso_ts(NOW),
        "origin": "hermes",
        "direction": "bullish",
        "event_type": "actual_event",
        "verification": "corroborated",
        "physical": 0,
        "report_count": 1,
    }
    cols.update(extra)
    db.execute(
        f"INSERT INTO driver_events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        list(cols.values()),
    )


@pytest.fixture()
def populated(root):
    s = Store(root)
    db = s.db
    add_market(
        db, "1", "Hormuz traffic normal by year end?", iso_ts(NOW + timedelta(days=50))
    )
    hid = approve(db, "1", "Hormuz normalization")
    start = int((NOW - timedelta(days=40)).timestamp())
    db.executemany(
        "INSERT INTO pm_price_history (token_id, t, p, captured_at) VALUES (?,?,?,?)",
        [("t1", start + i * 86_400, 0.10 + i * 0.01, iso_ts(NOW)) for i in range(41)],
    )  # 0.10 -> 0.50
    add_market(
        db,
        "2",
        "Tanker attacked by date?",
        iso_ts(NOW - timedelta(days=3)),
        closed=1,
        resolved="Yes",
    )
    tid = approve(db, "2", "Tanker attacks")
    add_development(
        db,
        hid,
        "Talks resume on shipping lanes",
        NOW - timedelta(days=5),
        direction="bearish",
    )
    add_development(
        db,
        tid,
        "Tanker struck near Fujairah",
        NOW - timedelta(days=12),
        physical=1,
        report_count=3,
    )
    add_development(
        db,
        tid,
        "Single unconfirmed rumour",
        NOW - timedelta(days=2),
        verification="single_source",
    )
    db.commit()
    s.close()
    return root


class TestExpectations:
    def by_name(self, root):
        return {r["name"]: r for r in handle("expectations", {}, root=root)["drivers"]}

    def test_three_dimensions_and_evidence(self, populated):
        rows = self.by_name(populated)
        hormuz = rows["Hormuz normalization"]
        m = hormuz["expectation"]["markets"][0]
        assert m["change_30d"] == pytest.approx(0.30, abs=0.011)
        assert m["window"]["wti"]["contract"] in ("CLB", "CLC")
        texts = [e["text"] for e in hormuz["evidence"]]
        assert any("substantially up 30 pp in 30 d" in t for t in texts)
        assert any(t.startswith("WTI ") and "over the same 30 d" in t for t in texts)
        # A −98% AIS count is an observation, not proof that physical recovery has failed.
        assert any(
            "physical crude flow recovery: unknown / insufficient evidence" in t
            for t in texts
        )
        assert hormuz["reality"]["physical"]["confirmed"] is None
        assert (
            hormuz["reality"]["latest_event"]["summary"]
            == "Talks resume on shipping lanes"
        )
        assert not any(
            "%" in t and "priced" in t.lower() for t in texts
        )  # no priced-in percentage anywhere

        tanker = rows["Tanker attacks"]
        dims = {e["dimension"] for e in tanker["evidence"]}
        assert dims == {"reality", "pricing"}
        texts = [e["text"] for e in tanker["evidence"]]
        assert any(t.startswith("Market resolved Yes") for t in texts)
        assert any(
            "Tanker struck near Fujairah" in t
            and "physical supply effect confirmed" in t
            and "3 reports" in t
            for t in texts
        )
        assert any(
            "physical crude flow disruption: unknown / insufficient evidence" in t
            for t in texts
        )
        assert tanker["reality"]["physical"]["confirmed"] is None
        assert tanker["pricing"]["event_move"]["contract"]
        assert rows["Chinese demand"]["has_evidence"] is False

    def test_hormuz_near_normal_ais_does_not_confirm_crude_flows(
        self, populated, monkeypatch
    ):
        clean = populated / "data" / "clean2"
        build_clean(clean, tankers_yoy=-5)
        manifest = (
            clean / "portwatch_global" / "current.json"
        )  # manifest paths are repo-relative
        manifest.write_text(manifest.read_text().replace("data/clean/", "data/clean2/"))
        monkeypatch.setenv("MI_CLEAN_DIR", str(clean))
        rows = self.by_name(populated)
        # Near-normal AIS counts show visible shipping activity; crude flow stays unknown without volume/export evidence.
        h = rows["Hormuz normalization"]["reality"]["physical"]
        assert h["confirmed"] is None
        assert (
            "visible tanker activity near normal" in h["text"]
            and "physical crude flow recovery: unknown" in h["text"]
        )
        assert rows["Tanker attacks"]["reality"]["physical"]["confirmed"] is None
        assert market_context.hormuz(populated)["physical_flow"] == "unknown"
        summary = {
            r["name"]: r["summary"]
            for r in handle("drivers", {"gulf": GULF}, root=populated)["drivers"]
        }
        hs = summary["Hormuz normalization"]
        assert (
            hs["reality"]["physical"]["confirmed"] is None
            and "Current crude flows: unknown" in hs["reality"]["physical"]["text"]
        )
        assert hs["status"] != "partially_realized"

    def test_single_unverified_supply_claim_is_not_a_confirmed_supply_loss(
        self, populated
    ):
        s = Store(populated)
        tid = s.db.execute(
            "SELECT id FROM drivers WHERE name = 'Tanker attacks'"
        ).fetchone()[0]
        s.db.execute("DELETE FROM driver_events WHERE driver_id = ?", (tid,))
        add_development(
            s.db,
            tid,
            "Tanker attacked off Oman, cargo lost (one source)",
            NOW - timedelta(days=1),
            verification="single_source",
            physical=1,
            report_count=1,
        )
        s.db.commit()
        s.close()
        rows = self.by_name(populated)
        tanker = rows["Tanker attacks"]
        # Not corroborated: neither "physical" nor important, so it is no confirmed supply loss.
        assert tanker["reality"]["physical_hermes"] is False
        drivers = {
            r["name"]: r for r in handle("drivers", {}, root=populated)["drivers"]
        }
        ev = drivers["Tanker attacks"]["latest"]
        assert (
            ev["physical"] == 0
            and ev["physical_claimed"] == 1
            and ev["important"] is False
        )
        summary = drivers["Tanker attacks"]["summary"]
        assert summary["status"] != "partially_realized"
        assert (
            summary["reality"]["event"]["physical"] is False
            and summary["reality"]["event"]["physical_claimed"] is True
        )
        # Once corroborated, the same claim counts as a confirmed physical supply effect.
        s = Store(populated)
        s.db.execute(
            "UPDATE driver_events SET verification = 'corroborated' WHERE driver_id = ?",
            (tid,),
        )
        s.db.commit()
        s.close()
        drivers = {
            r["name"]: r for r in handle("drivers", {}, root=populated)["drivers"]
        }
        assert drivers["Tanker attacks"]["latest"]["physical"] == 1

    def test_poor_quality_market_is_listed_but_not_headline_or_scenario_reference(
        self, populated
    ):
        s = Store(populated)
        add_market(
            s.db,
            "9",
            "Iran full airspace closure by year end?",
            iso_ts(NOW + timedelta(days=20)),
        )
        s.db.execute("UPDATE pm_markets SET quality = 'poor' WHERE id = '9'")
        approve(s.db, "9", "Hormuz normalization")  # earlier deadline than market 1
        s.db.commit()
        s.close()
        markets = self.by_name(populated)["Hormuz normalization"]["expectation"][
            "markets"
        ]
        assert [m["market_id"] for m in markets] == ["1", "9"]
        refs = {
            r["slug"]: r["markets"]
            for r in handle("scenarios", {}, root=populated)["scenarios"]
        }
        assert [m["market_id"] for m in refs["full_deescalation"]] == ["1"]

    def test_excluded_market_is_not_headline_or_scenario_reference_even_when_good(
        self, populated
    ):
        s = Store(populated)
        add_market(
            s.db,
            "9",
            "Iran full airspace closure by year end?",
            iso_ts(NOW + timedelta(days=20)),
        )
        approve(
            s.db, "9", "Hormuz normalization"
        )  # good quality, earlier deadline than market 1
        s.db.commit()
        refs = {
            r["slug"]: r["markets"]
            for r in handle("scenarios", {}, root=populated)["scenarios"]
        }
        assert "9" in [m["market_id"] for m in refs["full_deescalation"]]
        mapping_id = s.db.execute(
            "SELECT id FROM pm_driver_mappings WHERE market_id = '9'"
        ).fetchone()[0]
        s.close()
        handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "exclude_reference"},
            root=populated,
        )
        markets = self.by_name(populated)["Hormuz normalization"]["expectation"][
            "markets"
        ]
        assert [(m["market_id"], m["headline_ok"]) for m in markets] == [
            ("1", True),
            ("9", False),
        ]
        refs = {
            r["slug"]: r["markets"]
            for r in handle("scenarios", {}, root=populated)["scenarios"]
        }
        assert all("9" not in [m["market_id"] for m in ms] for ms in refs.values())
        evidence = self.by_name(populated)["Hormuz normalization"]["evidence"]
        assert any(
            "airspace" in e["text"]
            and "excluded from scenario reference odds" in e["text"]
            for e in evidence
        )

    def test_only_poor_market_is_never_headline(self, populated):
        s = Store(populated)
        s.db.execute("UPDATE pm_markets SET quality = 'poor'")
        s.db.commit()
        s.close()
        markets = self.by_name(populated)["Hormuz normalization"]["expectation"][
            "markets"
        ]
        assert markets and not any(m["headline_ok"] for m in markets)
        refs = {
            r["slug"]: r["markets"]
            for r in handle("scenarios", {}, root=populated)["scenarios"]
        }
        assert all(ms == [] for ms in refs.values())

    def test_manual_expectation_set_and_clear(self, populated):
        hid = self.by_name(populated)["Hormuz normalization"]["id"]
        handle(
            "driver_expectation",
            {
                "driver_id": hid,
                "probability_pct": 30,
                "horizon_date": d(40),
                "assumption": "Needs insurance",
            },
            root=populated,
        )
        row = self.by_name(populated)["Hormuz normalization"]
        assert row["expectation"]["manual"]["probability_pct"] == 30
        assert any(
            e["text"] == f"Your manual assumption: 30% · by {d(40)} · Needs insurance"
            for e in row["evidence"]
        )
        handle(
            "driver_expectation",
            {"driver_id": hid, "probability_pct": None, "assumption": ""},
            root=populated,
        )
        assert (
            self.by_name(populated)["Hormuz normalization"]["expectation"]["manual"]
            is None
        )
        with pytest.raises(ApiError) as e:
            handle("driver_expectation", {"driver_id": 999}, root=populated)
        assert e.value.status == 404
        with pytest.raises(ApiError):
            handle(
                "driver_expectation",
                {"driver_id": hid, "probability_pct": 140},
                root=populated,
            )


class TestChart:
    def test_default_market_series_and_markers(self, populated):
        r = handle("scenario_chart", {"days": "30"}, root=populated)
        assert r["markets"][0]["id"] == "1" and r["markets"][0]["approved"]
        c = r["chart"]
        assert c["market"]["id"] == "1" and 25 <= len(c["probability"]) <= 31
        assert c["wti"] and all(w["date"] >= c["from"] for w in c["wti"])
        # important developments only (the single-source rumour is excluded), chronological, linked flagged
        assert [m["summary"] for m in c["markers"]] == [
            "Tanker struck near Fujairah",
            "Talks resume on shipping lanes",
        ]
        assert [m["linked"] for m in c["markers"]] == [False, True] and [
            m["n"] for m in c["markers"]
        ] == [1, 2]

    def test_marker_cap_prefers_linked(self, populated):
        s = Store(populated)
        hid = s.db.execute(
            "SELECT id FROM drivers WHERE name = 'Hormuz normalization'"
        ).fetchone()[0]
        oid = s.db.execute(
            "SELECT id FROM drivers WHERE name = 'OPEC+ supply'"
        ).fetchone()[0]
        for i in range(15):
            add_development(
                s.db,
                oid,
                f"OPEC item {i}",
                NOW - timedelta(days=1, hours=i),
                report_count=5,
            )
        add_development(
            s.db,
            hid,
            "Linked late item",
            NOW - timedelta(hours=3),
            verification="single_source",
            report_count=2,
        )
        s.db.commit()
        s.close()
        c = expectations.chart(
            Store(populated, readonly=True).db, populated, "1", days=30, max_markers=3
        )
        assert (
            "Linked late item" in [m["summary"] for m in c["markers"]]
            and len(c["markers"]) == 3
        )
        assert c["markers_total"] == 18

    def test_downsample_and_errors(self, populated):
        pts = [(i, i / 1000) for i in range(1000)]
        out = expectations._downsample(pts, 100)
        assert len(out) <= 101 and out[-1] == pts[-1]
        with pytest.raises(ApiError) as e:
            handle("scenario_chart", {"market": "999"}, root=populated)
        assert e.value.status == 404
        with pytest.raises(ApiError):
            handle("scenario_chart", {"market": "x;drop"}, root=populated)


# ------------------------------------------------------------------ Drivers table summary
GULF = {
    "crossCheck": {
        "status": "ais_gap_suspected",
        "basisMonth": "2026-08",
        "detail": "x",
        "months": [
            {"month": "2026-08", "jodiPct": 67.7, "partnerPct": 74.8, "pwPct": 4.1},
            {"month": "2026-09", "jodiPct": None, "partnerPct": None, "pwPct": 5.2},
        ],
    },
    "flags": [
        {
            "entityId": "saudi_red_sea",
            "kind": "ais_gap_suspected",
            "since": "2026-07-23",
            "inherited": False,
            "detail": "AIS coverage gap suspected since ~2026-07-23",
        },
        {
            "entityId": "gulf_plus_yanbu",
            "kind": "ais_gap_suspected",
            "since": "2026-07-23",
            "inherited": True,
            "detail": "Includes Yanbu",
        },
    ],
}


class TestDriverSummary:
    def by_name(self, root, gulf=GULF):
        params = {"gulf": gulf} if gulf is not None else {}
        return {
            r["name"]: r["summary"]
            for r in handle("drivers", params, root=root)["drivers"]
        }

    def test_expectation_trend_reality_status(self, populated):
        rows = self.by_name(populated)
        h = rows["Hormuz normalization"]
        e = h["expectation"]
        assert e["market_id"] == "1" and e["probability"] == pytest.approx(0.4)
        assert (
            e["change_30d"] == pytest.approx(0.30, abs=0.011)
            and e["change_7d"] is not None
        )
        # The bearish (aligned) development confirms the driver is developing.
        assert h["status"] == "developing"
        assert (
            h["reality"]["event"]["summary"] == "Talks resume on shipping lanes"
            and h["reality"]["event"]["against"] is False
        )
        # Resolved Yes is reality, not expectation.
        t = rows["Tanker attacks"]
        assert (
            t["expectation"] is None
            and t["status"] == "realized"
            and "resolved Yes" in t["status_basis"]
        )
        assert (
            rows["Chinese demand"]["status"] == "unknown"
            and rows["Chinese demand"]["expectation"] is None
        )

    def test_hormuz_reality_uses_gulf_flows_and_stays_unknown(self, populated):
        p = self.by_name(populated)["Hormuz normalization"]["reality"]["physical"]
        assert p["confirmed"] is None
        assert (
            "Saudi crude exports (JODI) 68% of pre-disruption normal in 2026-08"
            in p["text"]
        )
        assert (
            "Current crude flows: unknown" in p["text"]
            and "cannot establish crude flows" in p["text"]
        )
        assert p["warnings"] == [
            "Gulf Flows: AIS coverage gap suspected since ~2026-07-23"
        ]  # inherited flag not repeated
        assert p["short"].endswith("current crude flows unknown")
        missing = self.by_name(populated, gulf={"error": "PortWatch unavailable"})[
            "Hormuz normalization"
        ]["reality"]["physical"]
        assert "Saudi" not in missing["text"] and missing["warnings"] == [
            "Gulf Flows unavailable: PortWatch unavailable"
        ]
        assert (
            self.by_name(populated, gulf=None)["Hormuz normalization"]["reality"][
                "physical"
            ]["confirmed"]
            is None
        )

    def test_hormuz_ais_undercoverage_flag_is_a_warning_not_supply_loss(
        self, populated
    ):
        flag = {
            "entityId": "chokepoint6",
            "kind": "ais_undercoverage_suspected",
            "since": "2026-03-01",
            "inherited": False,
            "detail": "AIS undercoverage suspected: AIS-visible tanker transits are 2.1% of pre-disruption normal",
        }
        gulf = {**GULF, "flags": [flag, *GULF["flags"]]}
        p = self.by_name(populated, gulf=gulf)["Hormuz normalization"]["reality"][
            "physical"
        ]
        assert (
            p["warnings"][0] == f"Gulf Flows: {flag['detail']}"
            and len(p["warnings"]) == 2
        )
        # Low AIS-visible activity never confirms a disruption or quantifies lost supply.
        assert p["confirmed"] is None and "Current crude flows: unknown" in p["text"]
        assert not any(w in p["text"] for w in ("mb/d", "kb/d", "barrels", "lost"))

    def test_poor_or_excluded_market_never_primary(self, populated):
        s = Store(populated)
        mid = s.db.execute(
            "SELECT id FROM pm_driver_mappings WHERE market_id = '1'"
        ).fetchone()[0]
        s.db.execute("UPDATE pm_markets SET quality = 'poor' WHERE id = '1'")
        s.db.commit()
        s.close()
        h = self.by_name(populated)["Hormuz normalization"]
        assert h["expectation"] is None and h["contextual_markets"] == 1
        s = Store(populated)
        s.db.execute("UPDATE pm_markets SET quality = 'good' WHERE id = '1'")
        s.db.commit()
        s.close()
        handle(
            "polymarket_mapping",
            {"id": mid, "decision": "exclude_reference"},
            root=populated,
        )
        h = self.by_name(populated)["Hormuz normalization"]
        assert h["expectation"] is None and h["contextual_markets"] == 1
        assert (
            h["status"] != "expected"
            or "Open Polymarket market" not in h["status_basis"]
        )

    def test_counter_events_do_not_develop_a_driver(self, populated):
        s = Store(populated)
        hid = s.db.execute(
            "SELECT id FROM drivers WHERE slug = 'hormuz_normalization'"
        ).fetchone()[0]
        s.db.execute("DELETE FROM driver_events WHERE driver_id = ?", (hid,))
        add_development(
            s.db,
            hid,
            "Tanker hit by mine",
            NOW - timedelta(days=1),
            direction="bullish",
        )
        s.db.commit()
        s.close()
        h = self.by_name(populated)["Hormuz normalization"]
        assert (
            h["status"] == "expected"
            and "1 recent event(s) ran against it" in h["status_basis"]
        )
        assert h["reality"]["event"]["against"] is True

    def test_physical_drivers_without_polymarket(self, populated):
        rows = self.by_name(populated)
        # Fixture: SPR falls 1 mb/week, production rises, commercial stocks are flat at 0.1 mb resolution.
        assert (
            rows["SPR depletion"]["status"] == "developing"
            and "SPR crude stocks"
            in rows["SPR depletion"]["reality"]["physical"]["short"]
        )
        assert rows["Commercial inventories"]["status"] == "unknown"
        assert (
            "not in the driver's direction"
            in rows["Commercial inventories"]["status_basis"]
        )
        assert rows["US production"]["status"] == "developing"
        assert (
            rows["SPR depletion"]["as_of"]
            == rows["SPR depletion"]["reality"]["physical"]["as_of"]
        )

    def test_priced_in_and_manual_kept_apart(self, populated):
        rows = self.by_name(populated)
        assert all(
            r["priced_in"] == "unknown" and r["manual"] is None for r in rows.values()
        )
        s = Store(populated)
        s.db.execute(
            "UPDATE drivers SET priced_in = 'partially', priced_in_note = 'desk view', status = 'realized' WHERE slug = 'us_production'"
        )
        s.db.commit()
        scenarios.save_driver_expectation(
            s.db,
            s.db.execute(
                "SELECT id FROM drivers WHERE slug = 'us_production'"
            ).fetchone()[0],
            30,
            d(40),
            "Permian flat",
        )
        s.close()
        p = self.by_name(populated)["US production"]
        assert p["priced_in"] == "partially" and p["priced_in_source"] == "manual"
        assert (
            p["manual"]["status"] == "realized"
            and p["manual"]["estimate"]["probability_pct"] == 30
        )
        assert p["status"] == "developing"  # observed status ignores the manual one

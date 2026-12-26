"""Historical signal research: CL roll calendar and roll-adjusted returns, onsets and overlap handling, outcome timing,
point-in-time rules (CFTC delays, same-contract spread changes), feasibility classes, ranking groups, the separate
research store and the research API.

Synthetic fixtures except ``RealData``, which checks the stored EIA ranks and registry when they are present.
"""

import csv
import hashlib
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import io
import json
from datetime import date, datetime, timedelta
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest

from tests.storage_seed import seed_text
from tests.test_supply_demand import Archive, build_curves, months

from backend.markets.pricing import clprices
from backend.analytics.trading_signals import (
    api,
    engine,
    feasibility,
    outcomes,
    reconstruct,
    registry,
    research,
    robustness,
)
from backend.analytics.trading_signals.research_store import (
    RESEARCH_VERSION,
    ResearchStore,
    obsolete_reason,
)
from backend.analytics.trading_signals.store import Store

ROOT = Path(__file__).resolve().parents[1]
CFG = registry.load(ROOT)


def business_days(start, end, holidays=()):
    d, out = date.fromisoformat(start), []
    while d <= date.fromisoformat(end):
        if d.weekday() < 5 and d.isoformat() not in holidays:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def write_ranks(root, prices):
    """prices: {rank: {day: price}} -> data/clean/eia/pricing_wti_m{n}.csv"""
    base = Path(root) / "data/clean/eia"
    for n, series in prices.items():
        handle = io.StringIO()
        w = csv.writer(handle)
        w.writerow(["period", "series", "value"])
        for d, v in sorted(series.items()):
            w.writerow([d, f"RCLC{n}", v])
        seed_text(base / f"pricing_wti_m{n}.csv", handle.getvalue())


class RollCalendar(unittest.TestCase):
    def test_three_sessions_before_a_business_25th(self):
        days = business_days("2026-03-01", "2026-03-31")  # 2026-03-25 is a Wednesday
        self.assertEqual(clprices.last_trade_dates(days), ["2026-03-20"])

    def test_four_sessions_before_a_weekend_or_holiday_25th(self):
        days = business_days("2026-04-01", "2026-04-30")  # 2026-04-25 is a Saturday
        self.assertEqual(clprices.last_trade_dates(days), ["2026-04-21"])
        days = business_days(
            "2008-12-01", "2008-12-31", holidays={"2008-12-25"}
        )  # CLF09 expired 2008-12-19
        self.assertEqual(clprices.last_trade_dates(days), ["2008-12-19"])

    def test_contract_labels(self):
        self.assertEqual(clprices.delivery_label("2020-04-21"), "CLK20")
        self.assertEqual(clprices.delivery_label("2008-12-19"), "CLF09")
        self.assertEqual(clprices._next_label("CLZ24"), "CLF25")


class Continuous(unittest.TestCase):
    """Contract 1 = 100 + t, contract 2 = 200 + t, contract 3 = 300 + t: each contract rises 1 a day. After a roll, the
    new contract 1 is yesterday's contract 2, so a same-contract return never shows the 100-point rank gap."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        days = business_days("2026-01-02", "2026-04-30")
        self.days = days
        expiries = set(clprices.last_trade_dates(days))
        ranks, shift = {1: {}, 2: {}, 3: {}}, 0
        for i, d in enumerate(days):
            for n in (1, 2, 3):
                ranks[n][d] = 100.0 * (n + shift) + i
            if d in expiries:
                shift += 1  # contract n+1 becomes contract n from the next session
        write_ranks(self.tmp.name, ranks)
        self.cl = clprices.ContinuousCL(self.tmp.name, roll_days=3)

    def tearDown(self):
        self.tmp.cleanup()

    def test_returns_follow_one_contract_through_rolls(self):
        for i in range(1, len(self.days)):
            r = self.cl.returns[i]
            self.assertIsNotNone(r)
            self.assertLess(
                abs(r), 0.02, f"{self.days[i]}: {r} (a rank gap leaked into a return)"
            )

    def test_roll_window_holds_contract_two(self):
        e = self.cl.expiries[0]
        i = self.cl.index[e]
        self.assertEqual(
            [self.cl.held[j] for j in range(i - 4, i + 2)], [1, 2, 2, 2, 2, 1]
        )
        self.assertEqual(
            self.cl.contract[i], self.cl.contract[i + 1]
        )  # the held contract continues after expiry

    def test_entry_is_the_session_after_the_evaluation_day(self):
        oc = outcomes.Outcomes(self.cl)
        i = self.cl.next_session_after(self.days[10])
        self.assertEqual(i, 11)
        self.assertIsNone(self.cl.next_session_after(self.days[-1]))
        five = oc.by_h[5][i]
        expected = 1
        for j in range(i + 1, i + 6):
            expected *= 1 + self.cl.returns[j]
        self.assertAlmostEqual(five["ret"], (expected - 1) * 100, places=9)
        self.assertGreaterEqual(five["up"], 0)
        self.assertLessEqual(five["down"], 0)
        self.assertIsNone(
            oc.by_h[40][len(self.days) - 10]
        )  # incomplete forward window: no outcome


class Onsets(unittest.TestCase):
    def test_unknown_gaps_do_not_create_new_onsets(self):
        states = [
            ("d1", "inactive"),
            ("d2", "active"),
            ("d3", "unknown"),
            ("d4", "active"),
            ("d5", "inactive"),
            ("d6", "active"),
        ]
        self.assertEqual(
            outcomes.onsets(states, "confirmed"), [("d2", "active"), ("d6", "active")]
        )

    def test_activation_basis_counts_unconfirmed_holds(self):
        states = [
            ("d1", "inactive"),
            ("d2", "pending_confirmation"),
            ("d3", "active"),
            ("d4", "inactive"),
        ]
        self.assertEqual(
            outcomes.onsets(states, "activated"), [("d2", "pending_confirmation")]
        )
        self.assertEqual(outcomes.onsets(states, "confirmed"), [("d3", "active")])

    def test_independent_onsets_are_a_horizon_apart(self):
        self.assertEqual(outcomes.independent([0, 3, 5, 20, 21, 41], 20), [0, 20, 41])
        self.assertEqual(outcomes.independent([5, 1], 1), [1, 5])

    def test_sample_warnings(self):
        self.assertEqual(
            [outcomes.sample_warning(n) for n in (0, 9, 10, 29, 30)],
            ["none", "too_few", "small", "small", "adequate"],
        )

    def test_wilson_interval(self):
        lo, hi = outcomes.wilson(5, 10)
        self.assertAlmostEqual(lo, 0.2366, places=3)
        self.assertAlmostEqual(hi, 0.7634, places=3)
        self.assertIsNone(outcomes.wilson(0, 0))

    def test_stability_needs_two_eras(self):
        eras = [dict(n=5, excess=1.0), dict(n=2, excess=-3.0), dict(n=4, excess=-0.5)]
        self.assertEqual(outcomes.stability(eras, 0.4)["agreeing"], 1)
        self.assertEqual(outcomes.stability(eras, 0.4)["eras_used"], 2)
        self.assertIsNone(outcomes.stability(eras[:1], 0.4)["score"])


def test_strict_replay_excludes_reconstructed_cot_editions(monkeypatch):
    from backend.analytics.risk_intel import positioning

    reports = [
        dict(date="2019-01-08", release=None, estimated_release_date="2019-01-11"),
        dict(
            date="2019-01-15",
            release=None,
            estimated_release_date="2019-01-18",
            downloaded_at="2019-03-08T22:00:00Z",
            revision_first_seen_at="2019-03-18T18:00:00Z",
        ),
    ]
    for row in reports:
        row.update(net=40.0, long=60.0, short=20.0)
    monkeypatch.setattr(positioning, "load_reports", lambda path: reports)
    history = reconstruct.Timeline(reconstruct.positioning_history(ROOT))
    empty = reconstruct.Timeline([])
    before = reconstruct.snapshot("2019-03-07", empty, empty, history, [], [])
    assert before["metrics"]["pos.mm_net"]["value"] is None

    early = reconstruct.snapshot("2019-03-08", empty, empty, history, [], [])
    assert early["metrics"]["pos.mm_net"]["value"] is None
    rebuilt = reconstruct.snapshot("2019-03-18", empty, empty, history, [], [])
    metric = rebuilt["metrics"]["pos.mm_net"]
    assert metric["value"] == 40
    assert metric["available_at"] is None
    assert metric["vintage"]["release"] is None
    assert metric["vintage"]["estimated_release_date"] == "2019-01-18"
    assert metric["vintage"]["revision_first_seen_at"] == "2019-03-18T18:00:00Z"
    assert rebuilt["providers"]["positioning"]["vintage"][
        "reconstructed_available_at"
    ] == ("2019-03-18T23:59:59Z")

    strict = reconstruct.snapshot(
        "2019-03-18", empty, empty, history, [], [], provenance="strict"
    )
    assert strict["providers"]["positioning"]["status"] == "unavailable"
    for mid, metric in strict["metrics"].items():
        if mid.startswith("pos."):
            assert (
                metric["value"] is metric["available_at"] is metric["vintage"] is None
            )
            assert metric["missing"] == reconstruct.STRICT_EXCLUSION


class PointInTime(unittest.TestCase):
    def test_cftc_shutdown_backlog_waits_for_the_catch_up(self):
        self.assertEqual(
            reconstruct.cftc_available(dict(date="2019-01-08", release="2019-01-11"))[
                0
            ],
            "2019-03-08",
        )
        self.assertEqual(
            reconstruct.cftc_available(dict(date="2019-03-12", release="2019-03-15")),
            ("2019-03-15", None),
        )

    def test_same_contract_weekly_change_across_a_roll(self):
        ranks = {
            1: {"2026-03-13": 70.0},
            2: {"2026-03-13": 69.0},
            3: {"2026-03-13": 68.5},
        }
        row = dict(
            current=dict(date="2026-03-20", value=1.2),
            changes=dict(weekly=dict(baseline_date="2026-03-13", value=0.2)),
            weekly_z=dict(std=0.5, value=0.4),
        )
        reconstruct._same_contracts(row, ranks, ["2026-03-17"])
        same = row["changes"]["weekly_same_contracts"]
        self.assertTrue(same["roll"])
        self.assertAlmostEqual(same["value"], 1.2 - (69.0 - 68.5))
        self.assertAlmostEqual(row["weekly_z"]["value"], (1.2 - 0.5) / 0.5)
        reconstruct._same_contracts(row, ranks, [])
        self.assertAlmostEqual(
            row["changes"]["weekly_same_contracts"]["value"], 1.2 - 1.0
        )

    def test_timeline_returns_only_published_payloads(self):
        t = reconstruct.Timeline(
            [("2026-01-07T15:30:00Z", "a"), ("2026-01-14T15:30:00Z", "b")]
        )
        self.assertIsNone(t.at(engine.parse_instant("2026-01-07T15:29:59Z")))
        self.assertEqual(t.at(reconstruct.eval_instant("2026-01-13")), "a")
        self.assertEqual(t.at(reconstruct.eval_instant("2026-01-14")), "b")

    def test_archival_spreads_are_flagged(self):
        row = dict(
            basis="archival",
            available=True,
            ref="series:wti_m1_m2",
            basis_label="EIA archival futures ranks",
            current=dict(
                date="2020-01-02", value=0.3, observed_at="2020-01-02T19:30:00Z"
            ),
            freshness=dict(status="current"),
            changes=dict(weekly=dict(value=0.1)),
            weekly_z=dict(value=1.2, basis="own history"),
        )
        out = {
            m["id"]: m
            for m in reconstruct.metrics.extract_market_structure(
                dict(spreads=[dict(id="cl1_cl2", rows=[row])]), "archival"
            )
        }
        self.assertEqual(out["ms.cl1_cl2.weekly_z"]["value"], 1.2)
        self.assertIn(
            reconstruct.metrics.ARCHIVAL_FLAG, out["ms.cl1_cl2.weekly_z"]["flags"]
        )
        live = {
            m["id"]: m
            for m in reconstruct.metrics.extract_market_structure(
                dict(spreads=[dict(id="cl1_cl2", rows=[row])])
            )
        }
        self.assertIsNone(
            live["ms.cl1_cl2.weekly_z"]["value"]
        )  # live evaluations never read the archival basis


class Feasibility(unittest.TestCase):
    def test_classes_follow_the_inputs(self):
        st = feasibility.Structure(CFG)
        cls = {s["id"]: st.rule(s["id"]) for s in CFG["signals"]}
        self.assertEqual(
            cls["inv.crude_consensus_draw_surprise"]["cls"], "insufficient"
        )
        self.assertEqual(cls["vol.cl_iv_elevated"]["cls"], "insufficient")
        self.assertEqual(cls["ms.cl1_cl6_strengthening"]["cls"], "insufficient")
        self.assertEqual(cls["sd.balance_tightening_material"]["cls"], "pit")
        self.assertEqual(cls["vol.ovx_elevated_proxy"]["cls"], "pit")
        self.assertEqual(cls["inv.crude_draw_vs_seasonal"]["cls"], "partial")
        self.assertEqual(
            cls["ms.cracks_strengthening_products_tight"]["cls"], "revised"
        )
        # CL1 − CL2: activation from archival ranks; the CL1 − CL6 confirmation has no history -> activation onsets
        self.assertEqual(
            cls["ms.cl1_cl2_backwardation_strengthening"]["cls"], "partial"
        )
        self.assertEqual(
            cls["ms.cl1_cl2_backwardation_strengthening"]["event_basis"], "activated"
        )
        # Any-of with one insufficient branch (CL IV) and one usable branch (OVX): partial, not insufficient
        self.assertEqual(cls["cmp.tight_inventories_elevated_vol"]["cls"], "partial")

    def test_every_catalog_metric_has_a_source(self):
        for mid in reconstruct.metrics.CATALOG:
            self.assertIn(feasibility.source_of(mid), feasibility.SOURCES)


def rule_fixture(sid, n, ci, stability_score, category="pit", classification="bullish"):
    h = dict(
        h=20,
        n_independent=n,
        volatility=dict(rv=dict(excess=0.0, excess_ci=[-1.0, 1.0])),
        tails={
            k: dict(event=dict(rate=0.1), baseline=dict(rate=0.1), ci=[0.0, 0.3])
            for k in ("large", "tail_up", "tail_down", "jump")
        },
    )
    return dict(
        id=sid,
        title=sid,
        classification=classification,
        usage="fundamental_context",
        family="physical_inventory",
        category=category,
        category_reason=None,
        notes=[],
        warning="adequate",
        horizons=[h],
        primary_effect=dict(
            measure="excess return in the rule direction (%)", value=1.0, ci=ci, p=0.01
        ),
        stability=dict(score=stability_score, note="x of y eras."),
    )


class Ranking(unittest.TestCase):
    def test_groups_need_sample_interval_and_stability(self):
        cfg = dict(
            signals=[dict(id=i, horizons=["swing"]) for i in ("a", "b", "c", "d")]
        )
        ranked = research.prioritize(
            [
                rule_fixture("a", 40, [0.2, 1.8], 1.0),
                rule_fixture("b", 40, [0.2, 1.8], 1 / 3),
                rule_fixture("c", 5, [0.2, 1.8], 1.0),
                rule_fixture("d", 40, [-0.5, 2.5], 1.0),
            ],
            cfg,
        )
        groups = {x["id"]: x["group"] for x in ranked["items"]}
        self.assertEqual(
            groups,
            dict(
                a="further_testing",
                b="weak_or_inconsistent",
                c="cannot_evaluate",
                d="weak_or_inconsistent",
            ),
        )
        self.assertEqual(ranked["items"][0]["id"], "a")

    def test_insufficient_rules_score_zero(self):
        cfg = dict(signals=[dict(id="a", horizons=["swing"])])
        item = research.prioritize(
            [rule_fixture("a", 0, None, None, category="insufficient")], cfg
        )["items"][0]
        self.assertEqual((item["score"], item["group"]), (0.0, "cannot_evaluate"))


class SessionCalendar(unittest.TestCase):
    def test_exchange_holidays(self):
        h18, h22, h10 = (
            clprices.exchange_holidays(2018),
            clprices.exchange_holidays(2022),
            clprices.exchange_holidays(2010),
        )
        self.assertTrue(
            {"2018-01-01", "2018-01-15", "2018-03-30", "2018-11-22", "2018-12-25"}
            <= h18
        )
        self.assertIn("2022-06-20", h22)  # Juneteenth, observed on the Monday
        self.assertNotIn(
            "2010-12-31", h10
        )  # New Year on a Saturday is not observed on 31 December
        self.assertIn("2010-12-24", h10)

    def test_repeated_rows_on_holidays_are_not_sessions(self):
        days = business_days("2018-12-01", "2018-12-31", holidays={"2018-12-25"}) + [
            "2018-12-25"
        ]
        ranks = {
            n: {d: 50.0 + n + k for k, d in enumerate(sorted(days))} for n in (1, 2, 3)
        }
        for n in (1, 2, 3):
            ranks[n]["2018-12-25"] = ranks[n][
                "2018-12-24"
            ]  # EIA carries Christmas Eve forward
        clean, stale = clprices.clean_ranks(ranks)
        self.assertEqual(stale, {"2018-12-25": "exchange holiday"})
        sessions = sorted(clean[1])
        self.assertNotIn("2018-12-25", sessions)
        self.assertEqual(
            clprices.last_trade_dates(sorted(ranks[1])), ["2018-12-20"]
        )  # uncorrected: one session late
        self.assertEqual(
            clprices.last_trade_dates(
                sessions, clprices.business_days(sessions, stale)
            ),
            ["2018-12-19"],
        )  # CLF19

    def test_repeated_row_on_a_business_day_still_counts(self):
        days = business_days("1992-04-01", "1992-04-30", holidays={"1992-04-17"})
        stale = {"1992-04-23": "repeated prices on a business day"}
        sessions = [d for d in days if d not in stale]
        self.assertEqual(clprices.last_trade_dates(sessions), ["1992-04-20"])
        self.assertEqual(
            clprices.last_trade_dates(
                sessions, clprices.business_days(sessions, stale)
            ),
            ["1992-04-21"],
        )

    def test_overrides_for_omitted_open_sessions(self):
        days = [
            d
            for d in business_days("2017-11-01", "2017-11-30", holidays={"2017-11-23"})
            if d != "2017-11-24"
        ]
        self.assertEqual(clprices.last_trade_dates(days), ["2017-11-17"])
        self.assertEqual(
            clprices.last_trade_dates(days, overrides=clprices.EXPIRY_OVERRIDES),
            ["2017-11-20"],
        )  # CLZ17

    def test_rule_matches_listed_exchange_expirations(self):
        listed = {
            "CLX26": "2026-10-20",
            "CLZ26": "2026-11-20",
            "CLF27": "2026-12-21",
            "CLG27": "2027-01-20",
            "CLH27": "2027-02-22",
            "CLJ27": "2027-03-22",
            "CLK27": "2027-04-20",
            "CLM27": "2027-05-20",
        }  # IBKR contract data
        holidays = clprices.exchange_holidays(2026) | clprices.exchange_holidays(2027)
        days = business_days("2026-10-01", "2027-05-31", holidays)
        self.assertEqual(
            {clprices.delivery_label(e): e for e in clprices.last_trade_dates(days)},
            listed,
        )


class NegativeFront(unittest.TestCase):
    """An April-2020 shape: contract 1 settles below zero the day before its last trade."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.days = business_days("2020-03-02", "2020-05-29", holidays={"2020-04-10"})
        expiries = clprices.last_trade_dates(self.days)
        self.assertIn("2020-04-21", expiries)
        ranks, shift = {1: {}, 2: {}, 3: {}}, 0
        for i, d in enumerate(self.days):
            for n in (1, 2, 3):
                ranks[n][d] = 20.0 + 3 * (n + shift) + 0.1 * i
            if d == "2020-04-20":
                ranks[1][d] = -37.63
            if d in expiries:
                shift += 1
        write_ranks(self.tmp.name, ranks)
        self.ranks = ranks

    def tearDown(self):
        self.tmp.cleanup()

    def test_rolled_series_never_holds_the_negative_contract(self):
        cl = clprices.ContinuousCL(self.tmp.name)
        i = cl.index["2020-04-20"]
        self.assertEqual((cl.held[i], cl.contract[i]), (2, "CLM20"))
        self.assertTrue(all(r is not None and abs(r) < 0.05 for r in cl.returns[1:]))
        self.assertTrue(all(u is not None and abs(u - 0.1) < 1e-9 for u in cl.usd[1:]))
        audit = cl.audit(since="2020-01-01")
        self.assertEqual(audit["held_nonpositive"], [])
        self.assertEqual(
            audit["nonpositive_settlements"],
            [dict(day="2020-04-20", rank=1, price=-37.63)],
        )
        self.assertGreater(audit["min_sessions_to_last_trade_held"], cl.roll_days)

    def test_holding_through_expiry_has_no_percentage_return_on_a_negative_price(self):
        cl = clprices.ContinuousCL(self.tmp.name, roll_days=0)
        i = cl.index["2020-04-20"]
        self.assertEqual(cl.contract[i - 1], "CLK20")
        self.assertIsNone(cl.returns[i])  # −37.63 / 18.27 − 1 is not a return
        self.assertIsNone(cl.returns[i + 1])
        self.assertAlmostEqual(cl.usd[i], -37.63 - cl.prices[i - 1])
        self.assertAlmostEqual(cl.usd[i + 1], self.ranks[1]["2020-04-21"] + 37.63)
        self.assertAlmostEqual(
            cl.back_adjusted()[i] - cl.back_adjusted()[i - 1], cl.usd[i]
        )
        comparison = cl.compare_window("2020-04-17", "2020-04-21")
        self.assertIsNone(comparison["holding_pct"])
        self.assertAlmostEqual(
            comparison["holding_usd"], comparison["back_adjusted_change"]
        )
        self.assertIsNone(
            oc_path(cl, i - 2, 5)
        )  # every window through the gap is incomplete

    def test_raw_rank1_comparison_shows_the_splice(self):
        cl = clprices.ContinuousCL(self.tmp.name)
        w = cl.compare_window("2020-04-01", "2020-04-30")
        self.assertEqual(w["rank1_min"], -37.63)
        [negative] = [row for row in cl.contract_rows() if row["day"] == "2020-04-20"]
        self.assertIsNone(negative["rank1_pct"])
        self.assertLess(negative["rank1_usd"], -37.63)
        self.assertAlmostEqual(w["holding_usd"], w["back_adjusted_change"], places=9)
        self.assertEqual(w["rank1_nonpositive_days"], ["2020-04-20"])


def oc_path(cl, i, h):
    return cl.path(i, h)


class Dollars(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        days = business_days("2026-01-02", "2026-04-30")
        expiries = set(clprices.last_trade_dates(days))
        ranks, shift = {1: {}, 2: {}, 3: {}}, 0
        for i, d in enumerate(days):
            for n in (1, 2, 3):
                ranks[n][d] = 100.0 * (n + shift) + i
            if d in expiries:
                shift += 1
        write_ranks(self.tmp.name, ranks)
        self.cl = clprices.ContinuousCL(self.tmp.name, roll_days=3)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dollar_outcomes_follow_one_barrel_through_rolls(self):
        oc = outcomes.Outcomes(self.cl)
        five = oc.by_h[5][10]
        self.assertAlmostEqual(five["usd"], 5.0)
        self.assertAlmostEqual(five["usd_up"], 5.0)
        self.assertAlmostEqual(five["usd_down"], 0.0)
        self.assertEqual(five["price"], self.cl.prices[10])

    def test_back_adjusted_differences_are_the_holding_changes(self):
        adjusted = self.cl.back_adjusted()
        for i in range(1, len(adjusted)):
            self.assertAlmostEqual(adjusted[i] - adjusted[i - 1], self.cl.usd[i])
        self.assertEqual(adjusted[-1], self.cl.prices[-1])
        rows = self.cl.contract_rows()
        self.assertTrue(any(r["roll_day"] for r in rows))
        self.assertTrue(all(r["contract"] for r in rows))


class Robustness(unittest.TestCase):
    def test_clusters_chain_overlapping_windows(self):
        self.assertEqual(
            robustness.clusters([0, 3, 5, 20, 21, 41], 20), [[0, 3, 5, 20, 21], [41]]
        )
        self.assertEqual(robustness.clusters([5, 1, 1], 1), [[1], [5]])

    def test_benjamini_hochberg(self):
        q = robustness.bh([0.01, 0.04, 0.03, 0.2, None])
        for got, want in zip(q[:4], [0.04, 0.16 / 3, 0.16 / 3, 0.2]):
            self.assertAlmostEqual(got, want)
        self.assertIsNone(q[4])

    def test_rare_outcomes_are_not_significant_when_absent(self):
        # 0 of 34 events against a 2% baseline: the bootstrap would have no variance; the binomial test does not reject
        self.assertGreater(robustness.binomial_p(0, 34, 0.02), 0.4)
        lo, hi = robustness.wilson(0, 34)
        self.assertLess(lo, 0.02)
        self.assertGreater(hi, 0.02)
        self.assertLess(robustness.binomial_p(10, 20, 0.05), 1e-5)

    def test_weighted_quantiles_and_block_means(self):
        q = robustness.weighted_quantiles([1.0, 2.0, 3.0], [1.0, 1.0, 1.0])
        self.assertAlmostEqual(q["p50"], 2.0)
        import numpy as np

        means = robustness.block_means(
            list(range(100)), 10, 4000, np.random.default_rng(3)
        )
        self.assertAlmostEqual(float(means.mean()), 49.5, delta=1.0)

    def _comparison(self, effect=5.0, outlier=None):
        days = business_days("2005-01-03", "2024-12-31")
        rows = [dict(v=0.0 + (k % 7 - 3) * 0.5) for k in range(len(days))]
        events = list(range(100, len(days) - 50, 200))
        for i in events:
            rows[i] = dict(v=effect + (i % 3 - 1) * 0.5)
        if outlier is not None:
            rows[events[outlier]] = dict(v=effect * 40)
        base = list(range(len(days)))
        return (
            robustness.Comparison(days, rows, events, base, 20, lambda r: r["v"], 1),
            events,
            days,
        )

    def test_comparison_sensitivity(self):
        cmp, events, days = self._comparison()
        full = cmp.result()
        self.assertEqual(full["n_clusters"], len(events))
        self.assertGreater(full["ci"][0], 0)
        self.assertIsNotNone(full["ci_year"])
        ex = cmp.excluding()
        self.assertLess(ex["n_clusters"], full["n_clusters"])
        early = cmp.period("2005-01-01", "2014-12-31")
        self.assertTrue(0 < early["n_clusters"] < full["n_clusters"])

    def test_leave_one_out_removes_the_dominant_event(self):
        cmp, events, days = self._comparison(effect=0.2, outlier=3)
        full = cmp.result()
        loo = cmp.leave_one_out(full)
        self.assertEqual(loo["removed"]["first"], days[events[3]])
        self.assertLess(loo["excess"], full["excess"])

    def test_verdict_requires_fdr_and_sensitivity(self):
        def t(excess, ci, q, ex=1.0, loo_ok=True, periods=(1.0, 1.0)):
            return dict(
                n_clusters=30,
                n_onsets=30,
                excess=excess,
                ci=ci,
                ci_year=ci,
                q=q,
                n_years=15,
                excluding_2008_2020=dict(n_clusters=25, excess=ex, ci=ci),
                leave_one_out=dict(
                    removed=dict(first="2010-01-04"),
                    excess=excess,
                    ci=ci,
                    ci_survives=loo_ok,
                    sign_survives=True,
                ),
                periods=[
                    dict(label=str(k), n_clusters=10, excess=v)
                    for k, v in enumerate(periods)
                ],
            )

        def tests(**kw):
            return {h: dict(rv=dict(t(**kw), h=h)) for h in robustness.HORIZONS}

        self.assertTrue(
            robustness.verdict(tests(excess=2.0, ci=[1.0, 3.0], q=0.05), "risk")[
                "robust"
            ]
        )
        self.assertFalse(
            robustness.verdict(tests(excess=2.0, ci=[1.0, 3.0], q=0.3), "risk")[
                "robust"
            ]
        )
        self.assertFalse(
            robustness.verdict(
                tests(excess=2.0, ci=[1.0, 3.0], q=0.05, ex=-1.0), "risk"
            )["robust"]
        )
        self.assertFalse(
            robustness.verdict(
                tests(excess=2.0, ci=[1.0, 3.0], q=0.05, loo_ok=False), "risk"
            )["robust"]
        )
        self.assertFalse(
            robustness.verdict(
                tests(excess=2.0, ci=[1.0, 3.0], q=0.05, periods=(1.0, -1.0)), "risk"
            )["robust"]
        )

    def test_overlap_flags_duplicate_rules(self):
        days = business_days("2010-01-04", "2012-12-31")
        a = [
            (d, "active" if (k // 30) % 3 == 0 else "inactive")
            for k, d in enumerate(days)
        ]
        b = [(d, "unknown" if k == 5 else s) for k, (d, s) in enumerate(a)]
        c = [
            (d, "active" if (k // 17) % 5 == 0 else "inactive")
            for k, d in enumerate(days)
        ]
        out = robustness.overlaps(dict(a=a, b=b, c=c), outcomes.HOLDING)
        pairs = {(p["a"], p["b"]): p for p in out["pairs"]}
        self.assertIn(("a", "b"), pairs)
        self.assertGreater(pairs[("a", "b")]["phi"], 0.99)


class ValidationRanking(unittest.TestCase):
    def test_groups(self):
        def rule(sid, robust, ci, clusters=30, category="pit"):
            verdict = dict(
                measure="rv",
                robust=robust,
                passed=6 if robust else 3,
                applicable=7,
                checks=[dict(key="fdr", label="fdr", passed=robust, detail="")],
            )
            test = dict(
                n_clusters=clusters,
                n_onsets=clusters,
                excess=1.0,
                ci=ci,
                ci_year=None,
                p=0.01,
                q=0.05,
            )
            return dict(
                id=sid,
                title=sid,
                classification="risk",
                category=category,
                tier=research.TIERS[category],
                primary_effect=dict(ci=None),
                robustness=dict(
                    verdict=verdict,
                    verdict_rv=None,
                    overlaps=[],
                    tests={20: dict(rv=test)},
                ),
            )

        items = research.validation_ranking(
            [
                rule("a", True, [0.5, 1.5]),
                rule("b", False, [0.5, 1.5]),
                rule("c", False, [-1, 2]),
                rule("d", True, [0.5, 1.5], clusters=5),
                rule("e", True, [0.5, 1.5], category="partial"),
            ],
            {},
        )["items"]
        groups = {x["id"]: x["group"] for x in items}
        self.assertEqual(
            groups,
            dict(
                a="further_validation",
                b="fragile",
                c="no_evidence",
                d="cannot_evaluate",
                e="further_validation",
            ),
        )
        self.assertEqual(
            [x["id"] for x in items][:2], ["a", "e"]
        )  # point in time before partial


@pytest.mark.integration
def test_prospective_history_counts_stored_transitions_and_episodes(
    tmp_path, monkeypatch
):
    from tests.test_trading_signals import DRAW, NOW, draw_inputs, snap, subset

    old_cfg = subset(CFG, DRAW)
    current_cfg = deepcopy(old_cfg)
    current_cfg["signals"][0]["thresholds"]["draw_z"] = -1.75
    old_digest, current_digest = map(registry.digest, (old_cfg, current_cfg))
    store = Store(tmp_path)
    pending = dict(trend=0.2, cushing=0.3)
    inputs = [
        (old_cfg, old_digest, draw_inputs(z=-1.6, **pending)),
        (old_cfg, old_digest, draw_inputs(z=-1.6)),
        (old_cfg, old_digest, []),
        (current_cfg, current_digest, draw_inputs()),
        (current_cfg, current_digest, draw_inputs(**pending)),
        (current_cfg, current_digest, draw_inputs()),
        (current_cfg, current_digest, draw_inputs(z=0)),
        (current_cfg, current_digest, draw_inputs()),
    ]
    for hour, (cfg, digest, metrics) in enumerate(inputs):
        now = NOW + timedelta(hours=hour)
        snapshot = dict(snap(*metrics), captured_at=engine.iso(now))
        previous = store.previous_states()
        result = engine.evaluate(cfg, snapshot, previous, now)
        store.record(cfg, digest, snapshot, previous, result)

    seed_text(
        tmp_path / "data/derived/pricing/contract_history.csv",
        "date,product,rank\n"
        + "".join(f"{(NOW + timedelta(days=i)).date()},CL,1\n" for i in range(7))
        + f"{(NOW + timedelta(days=7)).date()},CL,2\n",
    )
    monkeypatch.setattr(research, "PROSPECTIVE_HISTORY_LIMIT", 6)
    report = research.prospective(tmp_path)
    assert report["available"]
    assert report["evaluations"] == 8
    assert not report["history_truncated"]
    events = report["events"]
    history = store.history(DRAW)
    recorded = [
        item
        for item in history
        if item["transition"] in {"candidate", "confirmed", "triggered"}
    ]
    fields = ("evaluation_id", "evaluated_at", "registry_digest", "transition", "state")
    assert [tuple(e[key] for key in fields) for e in events] == [
        tuple(item[key] for key in fields) for item in recorded
    ]
    assert [e["transition"] for e in reversed(events)] == [
        "candidate",
        "confirmed",
        "triggered",
        "candidate",
        "confirmed",
        "triggered",
    ]
    assert [e["episode_start"] for e in reversed(events)] == [
        True,
        False,
        False,
        False,
        False,
        True,
    ]
    expected_onsets = outcomes.onsets(
        [(item["evaluation_id"], item["state"]) for item in reversed(history)],
        "activated",
    )
    assert [
        (e["evaluation_id"], e["state"]) for e in reversed(events) if e["episode_start"]
    ] == expected_onsets
    assert all(e["sessions_after"] == 6 and e["matured"] == [1, 5] for e in events)
    assert report["counts_by_registry"] == {
        old_digest: dict(
            transitions=2, candidate_activations=1, confirmations=1, episodes=1
        ),
        current_digest: dict(
            transitions=4, candidate_activations=1, confirmations=1, episodes=1
        ),
    }

    monkeypatch.setattr(research, "PROSPECTIVE_HISTORY_LIMIT", 5)
    capped = research.prospective(tmp_path)
    assert capped["history_truncated"]
    assert capped["events"] == events[:5]
    assert capped["counts_by_registry"][old_digest] == dict(
        transitions=1, candidate_activations=0, confirmations=1, episodes=0
    )
    assert (
        capped["counts_by_registry"][current_digest]
        == report["counts_by_registry"][current_digest]
    )
    rendered = "\n".join(research._prospective_markdown(capped, current_digest))
    assert "latest 5 entry transitions" in rendered
    assert (
        "| Entry transitions | Candidate activations | Confirmations | Unique episodes |"
        in rendered
    )
    assert (
        f"`{old_digest}` (different from research run registry) | 1 | 0 | 1 | 0 |"
        in rendered
    )
    assert f"`{current_digest}` (research run registry) | 4 | 1 | 1 | 1 |" in rendered


class Storage(unittest.TestCase):
    def test_live_history_refuses_research_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp, Path(tmp) / "h.sqlite3")
            try:
                with self.assertRaises(ValueError):
                    store.record(
                        CFG,
                        "x",
                        dict(
                            mode="research",
                            metrics={},
                            captured_at="2020-01-01T00:00:00Z",
                            providers={},
                        ),
                        {},
                        dict(
                            mode="research",
                            results=[],
                            evaluated_at="2020-01-01T00:00:00Z",
                        ),
                    )
            finally:
                store.close()

    def test_research_store_round_trip_and_reproduce(self):
        from backend.analytics.trading_signals import metrics
        from tests.test_trading_signals import m, snap, NOW

        snapshot = snap(
            m("pos.mm_net_pct3y", 10.0),
            *metrics.missing_all("supply_demand", "no published supply"),
            mode="research",
        )
        # Older snapshots recorded the failure in the vintage alone.
        snapshot["providers"]["supply_demand"] = dict(
            status="ok",
            point_in_time="release vintages",
            vintage=dict(steo="2026-10", error="no published supply"),
        )
        result = engine.evaluate(CFG, snapshot, {}, NOW)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"TRADING_SIGNALS_RESEARCH_DB": str(Path(tmp) / "r.sqlite3")},
            ),
        ):
            store = ResearchStore(ROOT)
            rid = store.start(
                CFG,
                registry.digest(CFG),
                engine.ENGINE_VERSION,
                "2026-10-28",
                "2026-10-28",
                {},
                "2026-10-28T13:00:00Z",
            )
            store.write_day(
                rid, "2026-10-28", snapshot, {}, result, {"pos.mm_net_extreme_short"}
            )
            store.finish(
                rid,
                "2026-10-28T13:01:00Z",
                {},
                dict(
                    report=dict(
                        registry_digest=registry.digest(CFG),
                        rules=[],
                        prospective=dict(
                            available=True, events=[{"transition": "candidate"}]
                        ),
                    ),
                    rules={},
                    audit=dict(rules=[]),
                ),
            )
            store.close()
            out = api.handle(
                "research_event",
                dict(id="pos.mm_net_extreme_short", day="2026-10-28"),
                root=ROOT,
            )
            self.assertTrue(out["reproduce"]["reproducible"])
            self.assertEqual(out["record"]["state"], "active")
            self.assertEqual(
                out["providers"]["supply_demand"],
                dict(
                    snapshot["providers"]["supply_demand"],
                    status="unavailable",
                    error="no published supply",
                ),
            )
            published = api.handle("research", {}, root=ROOT)
            self.assertTrue(published["registry_current"])
            self.assertFalse(published["prospective"]["available"])
            self.assertEqual(published["prospective"]["events"], [])
            self.assertIn("Refresh", published["prospective"]["reason"])
            with self.assertRaises(api.ApiError):
                api.handle(
                    "research_event",
                    dict(id="pos.mm_net_extreme_short", day="2026-10-27"),
                    root=ROOT,
                )

    def test_research_endpoints_report_a_missing_database(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"TRADING_SIGNALS_RESEARCH_DB": str(Path(tmp) / "none.sqlite3")},
            ),
        ):
            with self.assertRaises(api.ApiError) as ctx:
                api.handle("research", {}, root=ROOT)
            self.assertEqual(ctx.exception.status, 503)


def test_study_replays_use_batch_reads_and_propagate_operational_errors(tmp_path):
    from contextlib import nullcontext
    from backend.analytics.inventory_intel import api as inventory
    from backend.analytics.supply_demand import api as supply

    with patch.object(
        reconstruct, "catalog_snapshot", side_effect=lambda *a, **k: nullcontext()
    ) as snapshot:
        with patch.object(
            inventory,
            "handle",
            side_effect=inventory.ApiError("catalog unavailable", 503),
        ):
            with pytest.raises(inventory.ApiError, match="catalog unavailable"):
                reconstruct._inventory_one(
                    (tmp_path, "2026-10-23", "2026-10-29", "strict")
                )
        snapshot.assert_called_once_with(tmp_path, heavy=True)

        with patch.object(
            supply,
            "handle",
            side_effect=supply.NoReportedSupply("no published supply", 503),
        ):
            missing = reconstruct._supply_demand_one(
                (tmp_path, "2026-10", "2026-10-13")
            )
        assert missing["vintage"]["error"] == "no published supply"

        with patch.object(
            supply,
            "handle",
            side_effect=supply.ApiError("edition checksum failed", 503),
        ):
            with pytest.raises(supply.ApiError, match="edition checksum failed"):
                reconstruct._supply_demand_one((tmp_path, "2026-10", "2026-10-13"))


@pytest.mark.parametrize("provenance", ["strict", "reconstructed"])
def test_failed_release_blocks_carry_forward_until_recovery(provenance):
    from backend.analytics.trading_signals import metrics
    from tests.test_trading_signals import subset

    provider = "supply_demand"
    sid = "sd.production_surge_unexpected"
    cfg = subset(CFG, sid)
    days = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15"]
    first, failed, _, recovered = [
        engine.iso(reconstruct.eval_instant(d)) for d in days
    ]
    error = "no published supply"

    def edition(at, rise):
        return dict(
            available_at=at,
            vintage=dict(steo="2026-10"),
            metrics=[
                metrics.metric(mid, value, period="2026-09-01", available_at=at)
                for mid, value in (
                    ("sd.country.largest_rise", rise),
                    ("sd.country.largest_rise_pct", 95),
                    ("sd.supply.mom", rise),
                )
            ],
        )

    supply = reconstruct.Timeline(
        [
            (first, edition(first, 500)),
            (
                failed,
                reconstruct._failed(provider, failed, error, dict(steo="2026-10")),
            ),
            (recovered, edition(recovered, 750)),
        ]
    )
    empty = reconstruct.Timeline([])
    missing = dict.fromkeys(days, [])
    states = []

    def check(day, snapshot, previous, result):
        info = snapshot["providers"][provider]
        assert info == result["providers"][provider]
        assert info["point_in_time"] == "release vintages"
        assert info["vintage"]["steo"] == "2026-10"
        state = result["results"][0]["state"]
        states.append((day, state))
        value = snapshot["metrics"]["sd.supply.mom"]["value"]
        if day in (days[0], days[-1]):
            assert info["status"] == "ok"
            assert "error" not in info
            assert value == (500 if day == days[0] else 750)
            assert state == "active"
        else:
            assert info["status"] == "unavailable"
            assert info["error"] == info["vintage"]["error"] == error
            assert state == "unknown"
            assert all(
                error in row["reason"] for row in result["results"][0]["missing_data"]
            )
            for mid, definition in metrics.CATALOG.items():
                if definition["provider"] == provider:
                    metric = snapshot["metrics"][mid]
                    assert metric["value"] is None
                    assert metric["source_status"] == "unavailable"
                    assert error in metric["missing"]

    reconstruct.run(
        cfg, days, empty, supply, empty, missing, missing, check, provenance=provenance
    )
    assert outcomes.onsets(states, "activated") == [(days[0], "active")]


@pytest.mark.parametrize("provenance", ["strict", "reconstructed"])
@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("signal_research_v3", "Obsolete STEO replay"),
        ("signal_research_v4", "Obsolete STEO balance"),
        ("signal_research_v5", "Obsolete catalog availability"),
        ("signal_research_v6", "Obsolete STEO flow unit"),
        ("signal_research_v7", "Obsolete STEO conflict"),
    ],
)
def test_obsolete_research_requires_rebuild(provenance, version, reason):
    params = dict(provenance=provenance, research_version=version)
    assert reason in obsolete_reason(params)
    assert obsolete_reason(dict(params, research_version=RESEARCH_VERSION)) is None
    with (
        patch.object(
            ResearchStore,
            "latest",
            return_value=dict(
                id=1,
                registry_digest="fixture",
                params=json.dumps(params),
            ),
        ),
        patch.object(ResearchStore, "registry"),
        patch.object(ResearchStore, "artifact"),
    ):
        store = ResearchStore(ROOT)
        with pytest.raises(
            RuntimeError, match="Build a new run from retained evidence"
        ):
            research._reanalyze(ROOT, store, print)


@pytest.mark.integration
def test_steo_replay_is_independent_of_cache_history():
    archive = Archive()
    try:
        index = archive.root / "data/derived/steo/index.json"
        cache = archive.root / reconstruct.CACHE_DIR / "supply_demand.json.gz"
        periods = months("2022-01", "2024-12")
        calls = []

        def edition(shock, available_at):
            archive.release(
                "2025-01",
                "2025-01-08",
                periods[-1],
                build_curves(periods, {periods[-1]: {"papr_us": shock}}),
            )
            entry = archive.index[-1]
            entry["publication"]["available_at"] = available_at
            return entry

        original = edition(0, "2025-01-08T10:00:00-05:00")
        correction = edition(1, "2025-01-17T23:59:59+00:00")
        replacement = edition(2, correction["publication"]["available_at"])

        def publish(corrected):
            index.write_text(json.dumps(dict(editions=[original, corrected])))

        start, short, long = "2025-01-06", "2025-01-10", "2025-01-20"
        worker = reconstruct._supply_demand_one

        def run(end):
            # Real API, archive, extraction, snapshots and signal evaluation.
            history = reconstruct.supply_demand_history(archive.root, start, end, 1)
            timeline = reconstruct.Timeline(history)
            days = reconstruct.weekdays(start, end)
            missing = dict.fromkeys(days, [])
            results = {}
            empty = reconstruct.Timeline([])
            reconstruct.run(
                CFG,
                days,
                empty,
                timeline,
                empty,
                missing,
                missing,
                lambda day, snap, _, result: results.update({day: (snap, result)}),
                provenance="strict",
            )
            return history, results

        def replay(args):
            calls.append(args)
            return worker(args)

        publish(correction)
        entries, digest, _ = reconstruct.steo_replay_index(archive.root)
        stamps = reconstruct.steo_edition_stamps(archive.root, entries)
        config = archive.root / "config/supply_demand.json"
        legacy = reconstruct.Cache(
            archive.root,
            "supply_demand",
            reconstruct._fingerprint(
                "supply_demand",
                digest,
                stamps,
                hashlib.sha256(config.read_bytes()).hexdigest(),
            ),
        )
        entry, instant = reconstruct.steo_releases(entries, start, short)[0]
        key = reconstruct._fingerprint(entry["vintage"], entry["file"], instant)
        legacy.items[key] = dict(vintage={}, metrics=[])
        legacy.save()
        with (
            patch.object(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor),
            patch.object(reconstruct, "_supply_demand_one", replay),
        ):
            cold_short = run(short)
            assert len(calls) == 1
            warm_long = run(long)
            assert len(calls) == 2

            cache.unlink()
            cold_long = run(long)
            assert len(calls) == 4
            assert cold_long == warm_long
            assert run(short) == cold_short
            assert run(long) == cold_long
            assert len(calls) == 4

            history, results = cold_long
            timeline = reconstruct.Timeline(history)
            first, corrected = map(
                datetime.fromisoformat,
                (
                    "2025-01-08T15:00:00+00:00",
                    correction["publication"]["available_at"],
                ),
            )
            tick = timedelta(microseconds=1)
            assert timeline.at(first - tick) is None
            assert timeline.at(first) == timeline.at(corrected - tick)
            assert timeline.at(corrected)["available_at"] == corrected.isoformat()

            def signal(results, day):
                snap, result = results[day]
                return (
                    snap["metrics"]["sd.supply.mom"]["value"],
                    next(
                        r["state"]
                        for r in result["results"]
                        if r["id"] == "sd.production_surge_unexpected"
                    ),
                )

            original_mom, original_state = signal(results, "2025-01-16")
            corrected_mom, corrected_state = signal(results, "2025-01-17")
            assert corrected_mom - original_mom == pytest.approx(1000)
            assert (original_state, corrected_state) == ("inactive", "active")

            stat = index.stat()
            publish(replacement)
            os.utime(index, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            assert index.stat().st_size == stat.st_size
            assert index.stat().st_mtime_ns == stat.st_mtime_ns
            replaced_warm = run(long)
            assert len(calls) == 6
            assert signal(replaced_warm[1], "2025-01-17")[
                0
            ] - corrected_mom == pytest.approx(1000)
            cache.unlink()
        # Exercise the production process pool on a cold cache.
        assert run(long) == replaced_warm
    finally:
        archive.close()


@pytest.mark.integration
def test_steo_replay_recomputes_after_restored_older_edition():
    archive = Archive()
    try:
        periods = months("2022-01", "2024-12")
        archive.release(
            "2023-12",
            "2023-12-12",
            "2023-11",
            build_curves(periods, {"2023-11": {"papr_us": 0.5}}),
        )
        archive.release(
            "2025-01",
            "2025-01-08",
            "2024-12",
            build_curves(periods),
        )
        older = archive.root / "data/derived/steo" / archive.index[0]["file"]
        original = older.read_bytes()
        older.unlink()

        def uncertainty():
            history = reconstruct.supply_demand_history(
                archive.root, "2025-01-10", "2025-01-10", 1
            )
            return next(
                row["value"]
                for row in history[0][1]["metrics"]
                if row["id"] == "sd.balance.uncertainty"
            )

        with patch.object(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor):
            assert uncertainty() is None
            older.write_bytes(original)
            warm = uncertainty()
            (archive.root / reconstruct.CACHE_DIR / "supply_demand.json.gz").unlink()
            cold = uncertainty()
            assert cold == pytest.approx(166.7)
            assert warm == cold
    finally:
        archive.close()


@pytest.mark.integration
def test_research_build_distinguishes_publication_state_from_source_failure(tmp_path):
    from backend.analytics.supply_demand.data import InputError
    from backend.storage import for_root

    shutil.copytree(ROOT / "config", tmp_path / "config")
    steo = tmp_path / "data/derived/steo/index.json"
    storage = for_root(tmp_path)
    for name in {"research", storage.route("energy.catalog"), storage.route("events")}:
        with storage.write(name):
            pass
    days = business_days("2026-10-01", "2026-11-30")
    write_ranks(tmp_path, {rank: dict.fromkeys(days, 100 + rank) for rank in (1, 2, 3)})
    assert api.handle("research", {}, root=tmp_path) == {"status": "unpublished"}

    def publish():
        return research.build(tmp_path, "2026-10-26", "2026-10-30", workers=1)

    with pytest.raises(InputError, match="STEO archive not prepared"):
        publish()
    with pytest.raises(api.ApiError, match="publication failed") as failure:
        api.handle("research", {}, root=tmp_path)
    assert failure.value.status == 503

    steo.parent.mkdir(parents=True, exist_ok=True)
    steo.write_text('{"vintages": []}')
    build_inputs = reconstruct.build_inputs

    def observe_build(*args, **kwargs):
        assert api.handle("research", {}, root=tmp_path)["status"] == "building"
        return build_inputs(*args, **kwargs)

    with patch.object(reconstruct, "build_inputs", side_effect=observe_build):
        run_id, report = publish()
    published = api.handle("research", {}, root=tmp_path)
    assert published["status"] == "published"
    assert published["run_id"] == run_id == report["run_id"]
    assert published["params"]["provenance"] == "strict"
    assert all(rule["category"] == "insufficient" for rule in published["rules"])
    assert (tmp_path / "reports/signal_research_latest.json").is_file()
    assert (tmp_path / "reports/signal_research_latest.md").is_file()

    reports = tmp_path / "reports"
    contracts = reports / "signal_research_cl_contracts.csv"
    assert contracts.is_file()
    with patch.object(research, "write_reports", side_effect=OSError("interrupted")):
        with pytest.raises(OSError, match="interrupted"):
            publish()
    new_id = api.handle("research", {}, root=tmp_path)["run_id"]
    assert new_id != run_id
    assert not list(reports.glob("signal_research_*"))
    run_id = new_id
    with patch(
        "backend.analytics.quantlab.data.futures",
        side_effect=AssertionError("live prices"),
    ):
        research.reanalyze(tmp_path)
    replay = api.handle("research", {}, root=tmp_path)
    assert replay["params"]["outcome_basis"] == "verified_listed_cl_at_utc_evaluation"
    assert replay["prices"] == published["prices"]
    assert contracts.is_file()
    with patch.object(clprices.ContinuousCL, "contract_rows", return_value=[]):
        research.reanalyze(tmp_path)
    assert not contracts.exists()

    steo.unlink()
    with pytest.raises(InputError, match="STEO archive not prepared"):
        publish()
    assert api.handle("research", {}, root=tmp_path)["run_id"] == run_id

    with storage.write("research") as con:
        con.execute("DELETE FROM signal_research.artifacts WHERE name = 'report'")
    with pytest.raises(api.ApiError, match="missing its report artifact") as corrupt:
        api.handle("research", {}, root=tmp_path)
    assert corrupt.value.status == 503


@pytest.mark.integration
@pytest.mark.parametrize("previous", [False, True])
def test_research_reconciles_abandoned_batches_after_process_exit(tmp_path, previous):
    from backend.common.file_lock import exclusive

    shutil.copytree(ROOT / "config", tmp_path / "config")
    cfg = registry.load(tmp_path)
    digest = registry.digest(cfg)
    store = ResearchStore(tmp_path)
    day = "2026-10-26"
    previous_id = None
    if previous:
        with store.publisher():
            previous_id = store.start(
                cfg, digest, engine.ENGINE_VERSION, day, day, {}, day
            )
            store.finish(
                previous_id,
                day,
                {},
                {"report": dict(run_id=previous_id, registry_digest=digest)},
            )
    abandoned = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys
from pathlib import Path
from backend.analytics.trading_signals import registry
from backend.analytics.trading_signals.research_store import (
    RESEARCH_VERSION, ResearchStore, obsolete_reason,
)

root = Path(sys.argv[1])
day = sys.argv[2]
cfg = registry.load(root)
store = ResearchStore(root)
with store.publisher():
    run_id = store.start(cfg, registry.digest(cfg), "test", day, day, {}, day)
    store.write_day(run_id, day, {}, {}, {
        "results": [{"id": "test", "state": "watch", "strength": 1, "transition": "triggered"}],
        "evaluated_at": day, "result_digest": "test",
    }, {"test"})
    store.commit()
    os._exit(47)
""",
            str(tmp_path),
            day,
        ],
        cwd=ROOT,
        timeout=30,
        check=False,
    )
    assert abandoned.returncode == 47
    run = store.runs()[0]
    run_id = run["id"]
    assert run["status"] == "running"
    assert store.states(run_id, "test")
    assert store.snapshot(run_id, day)
    assert store.event(run_id, "test", day)

    # The lock, rather than a PID or wall-clock timeout, decides who can reconcile.
    with exclusive(store.publication_lock):
        store.recover_interrupted()
        assert store.runs()[0]["status"] == "running"
        assert store.states(run_id, "test")

    if previous:
        assert api.handle("research", {}, root=tmp_path)["run_id"] == previous_id
    else:
        with pytest.raises(api.ApiError, match="publication failed") as failure:
            api.handle("research", {}, root=tmp_path)
        assert failure.value.status == 503
    assert store.runs()[0]["status"] == "error"
    assert store.runs()[0]["finished_at"]
    assert not store.states(run_id, "test")
    assert store.snapshot(run_id, day) is None
    assert store.event(run_id, "test", day) is None
    with store.publisher():
        assert (
            store.start(cfg, digest, engine.ENGINE_VERSION, day, day, {}, day) > run_id
        )


if __name__ == "__main__":
    unittest.main()


@pytest.mark.integration
def test_strict_wpsr_carries_latest_eligible_inventory_into_overlapping_ranges(
    tmp_path, monkeypatch
):
    from datetime import time

    from backend.analytics.asof import wpsr_archive
    from backend.markets.energy.db import Database

    # Initialize the fixture catalog so the archive reader opens a real snapshot.
    with Database(tmp_path).write():
        pass
    editions = [
        dict(period="2025-12-19", publication_date="2025-12-29"),
        dict(period="2025-12-26", publication_date="2025-12-31"),
        dict(period="2026-01-02", publication_date="2026-01-08"),
        dict(period="2026-01-09", publication_date="2026-01-14"),
    ]
    monkeypatch.setattr(wpsr_archive, "levels", lambda _db: editions)
    monkeypatch.setattr(engine, "EVAL_TIME", time(5))  # Exactly NY midnight.
    end = "2026-01-10"

    def timeline(start):
        releases = reconstruct.wpsr_releases(tmp_path, start, end, provenance="strict")
        return reconstruct.Timeline([(at, period) for period, at in releases])

    wide, short = timeline("2025-12-29"), timeline("2026-01-01")
    for day, period in [
        ("2026-01-01", "2025-12-26"),
        ("2026-01-08", "2025-12-26"),
        ("2026-01-09", "2026-01-02"),
        (end, "2026-01-02"),
    ]:
        at = reconstruct.eval_instant(day)
        assert wide.at(at) == short.at(at) == period


@pytest.mark.integration
@pytest.mark.parametrize(
    "change", ["edition", "schedule", "config", "consensus", "revision"]
)
def test_wpsr_warm_replay_matches_cold_after_input_change(change):
    from backend.analytics.asof import wpsr_archive
    from tests.test_inventory_intel import Repo

    repo = Repo()
    try:
        period = "2026-10-16"
        repo.ingest(
            "WCESTUS1",
            "commercial_excluding_spr",
            {"2026-10-09": 420000, period: 410000},
        )
        repo.events(period, -2.0)
        db = repo.store.db
        strict = change == "edition"
        provenance = "strict" if strict else "reconstructed"
        cache = repo.root / reconstruct.CACHE_DIR / f"inventory-{provenance}.json.gz"

        def edition(week, day):
            sid = db.execute(
                "SELECT id FROM series WHERE source_series_id='WCESTUS1'"
            ).fetchone()[0]
            row = (
                sid,
                week,
                411000,
                "411000",
                "kb",
                day,
                day,
                wpsr_archive.QUALITY,
                "EIA/WPSR/psw02.2",
                "2026-12-01T00:00:00Z",
                "fixture",
                "a" * 64,
                day,
                day,
            )
            assert wpsr_archive._insert_vintages(db, [row]) == 1

        def replay():
            return reconstruct.inventory_history(
                repo.root, "2026-10-22", "2026-10-23", 1, provenance=provenance
            )[-1]

        if strict:
            edition(period, "2026-10-21")
        with patch.object(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor):
            before = replay()
            with patch.object(
                reconstruct, "_inventory_one", side_effect=AssertionError
            ):
                assert replay() == before
            if strict:
                edition("2026-10-09", "2026-10-14")
            elif change == "config":
                config = repo.root / "config/inventory_intel.json"
                stat = config.stat()
                config.write_text(config.read_text().replace("WCESTUS1", "WCSSTUS1"))
                os.utime(config, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                assert config.stat().st_size == stat.st_size
            else:
                with db.write() as con:
                    if change == "revision":
                        con.execute(
                            "UPDATE observation_revisions SET value=412000 WHERE period=?",
                            [period],
                        )
                    elif change == "schedule":
                        con.execute(
                            "UPDATE events SET scheduled_at='2026-10-22T16:00:00Z'"
                        )
                    else:
                        con.execute(
                            "UPDATE event_metrics SET expected_entered_at='2026-10-21T00:00:00Z'"
                        )
            warm = replay()
            cache.unlink()
            cold = replay()
            assert cold[1]["metrics"] != before[1]["metrics"]
            assert warm == cold
    finally:
        repo.close()

"""Trading signal registry and engine: activation, confirmation, invalidation, expiry, stale and missing data, threshold
boundaries, cadence policy, overlap counting, history storage and reproducibility.

Snapshots here are synthetic fixtures built with trading_signals.metrics.metric; no test reads the dashboard stores.
"""

import copy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
import pytest

from backend.analytics.risk_intel import api as risk_api, positioning
from backend.analytics.trading_signals import api, engine, metrics, registry
from backend.analytics.trading_signals.store import Store

ROOT = Path(__file__).resolve().parents[1]
CFG = registry.load(ROOT)
NOW = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)
WEEK = "2026-10-16"


def m(mid, value, period=WEEK, status="current", stale_after=None, flags=()):
    return metrics.metric(
        mid,
        value,
        period=period,
        available_at=f"{period}T14:30:00Z",
        stale_after=stale_after or metrics.end_of_day(period, 14),
        source_status=status,
        flags=flags,
        missing=None if value is not None else "fixture: not reported",
    )


def mm(mid, value, **kw):
    """A monthly STEO-style metric: period at the month start, stale 45 days after a 2026-10-06 release."""
    return m(mid, value, period="2026-09-01", stale_after="2026-11-20T23:59:59Z", **kw)


def snap(*items, mode="live"):
    return dict(
        schema=1,
        captured_at=engine.iso(NOW),
        as_of=None,
        mode=mode,
        providers={},
        metrics={x["id"]: x for x in items},
    )


def subset(cfg, *ids):
    """The registry restricted to ``ids`` and every component they reference: a rule evaluated on its own."""
    by_id = {s["id"]: s for s in cfg["signals"]}
    keep, todo = set(), list(ids)
    while todo:
        sid = todo.pop()
        if sid in keep:
            continue
        keep.add(sid)
        for section in registry.SECTIONS:
            todo += [
                leaf["signal"]
                for leaf in registry.walk(by_id[sid].get(section))
                if "signal" in leaf
            ]
    out = copy.deepcopy(cfg)
    out["signals"] = [s for s in cfg["signals"] if s["id"] in keep]
    return out


def run(ids, *items, previous=None, now=NOW, cfg=CFG):
    ev = engine.evaluate(subset(cfg, *ids), snap(*items), previous, now)
    return {r["id"]: r for r in ev["results"]}, ev


DRAW = "inv.crude_draw_vs_seasonal"


def draw_inputs(z=-2.0, trend=-1.5, cushing=0.0, change=-5000.0, **kw):
    return [
        m("inv.crude.change", change, **kw),
        m("inv.crude.change_z", z, **kw),
        m("inv.crude.trend_z", trend, **kw),
        m("inv.cushing.change_z", cushing, **kw),
        m("inv.crude.level_pct", 10.0, **kw),
        m("inv.cushing.change_z", cushing, **kw),
    ]


class RegistryTests(unittest.TestCase):
    def test_shipped_registry_is_candidates_only_and_never_an_entry_trigger(self):
        self.assertGreaterEqual(len(CFG["signals"]), 25)
        for s in CFG["signals"]:
            self.assertEqual(s["research_status"], "candidate", s["id"])
            self.assertIs(s["entry_trigger"], False, s["id"])

    def test_each_family_requested_is_covered(self):
        families = {s["family"] for s in CFG["signals"]}
        self.assertEqual(families, set(CFG["families"]))

    def broken(self, mutate):
        cfg = copy.deepcopy(CFG)
        mutate(cfg)
        with self.assertRaises(registry.RegistryError) as caught:
            registry.validate(cfg)
        return str(caught.exception)

    def signal(self, cfg, sid):
        return next(s for s in cfg["signals"] if s["id"] == sid)

    def test_entry_trigger_rejected(self):
        self.assertIn(
            "entry_trigger",
            self.broken(lambda c: self.signal(c, DRAW).update(entry_trigger=True)),
        )

    def test_validated_needs_a_validation_record(self):
        self.assertIn(
            "validation",
            self.broken(
                lambda c: self.signal(c, DRAW).update(research_status="validated")
            ),
        )
        cfg = copy.deepcopy(CFG)
        self.signal(cfg, DRAW).update(
            research_status="validated",
            validation=dict(
                study="EVENT_STUDIES.md#x",
                sample="2010-2025 out of sample",
                validated_on="2026-10-01",
            ),
        )
        registry.validate(cfg)

    def test_monthly_cannot_mix_with_weekly_in_conditions(self):
        def mix(c):
            self.signal(c, DRAW)["confirmation"] = {
                "metric": "sd.balance.change",
                "op": "<=",
                "value": 0,
            }

        self.assertIn("mixes monthly", self.broken(mix))

    def test_monthly_context_evidence_is_allowed(self):
        cfg = copy.deepcopy(CFG)
        self.signal(cfg, DRAW)["evidence"] = {
            "supporting": [
                {
                    "label": "STEO tightening",
                    "when": {"metric": "sd.balance.change", "op": "<=", "value": 0},
                }
            ]
        }
        registry.validate(cfg)

    def test_daily_with_weekly_requires_alignment(self):
        self.assertIn(
            "alignment",
            self.broken(
                lambda c: self.signal(c, "ms.cracks_strengthening_products_tight").pop(
                    "alignment"
                )
            ),
        )

    def test_composite_cadence_is_inherited_from_components(self):
        self.assertIn(
            "alignment",
            self.broken(
                lambda c: self.signal(c, "cmp.tightening_with_backwardation").pop(
                    "alignment"
                )
            ),
        )

    def test_unknown_metric_threshold_and_numeric_op_on_label(self):
        self.assertIn(
            "unknown metric",
            self.broken(
                lambda c: self.signal(c, DRAW)["activation"]["all"][0].update(
                    metric="inv.nope"
                )
            ),
        )
        self.assertIn(
            "not defined",
            self.broken(
                lambda c: self.signal(c, DRAW)["activation"]["all"][1].update(
                    value="$nope"
                )
            ),
        )
        self.assertIn(
            "numeric operator",
            self.broken(
                lambda c: self.signal(c, "cmp.loosening_with_weakening_spreads")[
                    "activation"
                ]["all"][0].update(op=">=")
            ),
        )

    def test_reference_cycle_rejected(self):
        def cycle(c):
            self.signal(c, "pos.mm_net_extreme_long")["confirmation"] = {
                "signal": "cmp.bullish_fundamentals_crowded_long"
            }

        self.assertIn("cycle", self.broken(cycle))


class EvaluationTests(unittest.TestCase):
    def test_activation_with_confirmation_is_active_with_evidence(self):
        r, _ = run([DRAW], *draw_inputs())
        s = r[DRAW]
        self.assertEqual(s["state"], "active")
        self.assertEqual(s["transition"], "triggered")
        self.assertEqual(
            {t["metric"] for t in s["triggered_by"]},
            {"inv.crude.change", "inv.crude.change_z"},
        )
        z = next(t for t in s["triggered_by"] if t["metric"] == "inv.crude.change_z")
        self.assertEqual(
            (z["threshold"], z["threshold_name"], z["value"], z["period"]),
            (-1.5, "draw_z", -2.0, WEEK),
        )
        self.assertAlmostEqual(s["strength"], (-2.0 + 1.5) / (-3.0 + 1.5), places=4)
        self.assertEqual(
            [e["label"] for e in s["supporting"] if e["result"]],
            ["Draw from an already low level (≤ 20th same-season percentile)"],
        )
        obs = {o["metric"]: o for o in s["observations"]}
        self.assertEqual(obs["inv.crude.change_z"]["available_at"], f"{WEEK}T14:30:00Z")

    def test_unconfirmed_activation_awaits_confirmation_and_names_what_is_missing(self):
        r, _ = run([DRAW], *draw_inputs(trend=0.2, cushing=0.3))
        s = r[DRAW]
        self.assertEqual(s["state"], "pending_confirmation")
        self.assertEqual(s["transition"], "candidate")
        self.assertEqual(
            {x["metric"] for x in s["missing_confirmations"]},
            {"inv.crude.trend_z", "inv.cushing.change_z"},
        )
        self.assertTrue(
            all(
                x["requirement"].startswith("1 of 2")
                for x in s["missing_confirmations"]
            )
        )

    def test_threshold_boundaries_are_inclusive_as_written(self):
        self.assertEqual(run([DRAW], *draw_inputs(z=-1.5))[0][DRAW]["state"], "active")
        self.assertEqual(
            run([DRAW], *draw_inputs(z=-1.4999))[0][DRAW]["state"], "inactive"
        )
        self.assertEqual(
            run([DRAW], *draw_inputs(change=0.0))[0][DRAW]["state"], "inactive"
        )  # strict '<' 0
        self.assertEqual(
            run([DRAW], *draw_inputs(trend=-1.0, cushing=1.0))[0][DRAW]["state"],
            "active",
        )  # confirmation at -1.0
        at = run([DRAW], *draw_inputs(z=-1.5))[0][DRAW]
        self.assertEqual(at["strength"], 0.0)
        self.assertEqual(run([DRAW], *draw_inputs(z=-9))[0][DRAW]["strength"], 1.0)

    def test_missing_activation_input_is_unknown_never_inactive(self):
        items = [x for x in draw_inputs() if x["id"] != "inv.crude.change_z"] + [
            m("inv.crude.change_z", None)
        ]
        s = run([DRAW], *items)[0][DRAW]
        self.assertEqual(s["state"], "unknown")
        self.assertEqual(
            [o["metric"] for o in s["missing_data"]], ["inv.crude.change_z"]
        )
        self.assertIn("fixture: not reported", s["reasons"][0])
        absent = run(
            [DRAW], *[x for x in draw_inputs() if x["id"] != "inv.crude.change_z"]
        )[0][DRAW]
        self.assertEqual(absent["state"], "unknown")

    def test_false_input_decides_even_when_another_is_missing(self):
        items = [m("inv.crude.change", 100.0), m("inv.crude.change_z", None)]
        self.assertEqual(run([DRAW], *items)[0][DRAW]["state"], "inactive")

    def test_any_is_true_when_one_branch_holds_and_another_is_missing(self):
        cushing = "inv.cushing_below_seasonal_range"
        s = run(
            [cushing],
            m("inv.cushing.below_range5", True),
            m("inv.cushing.level_pct", None),
            m("inv.cushing.trend_z", -0.5),
        )[0][cushing]
        self.assertEqual(s["state"], "active")

    def test_stale_source_status_makes_the_signal_unknown(self):
        s = run([DRAW], *draw_inputs(status="stale"))[0][DRAW]
        self.assertEqual(s["state"], "unknown")
        self.assertTrue(s["stale_data"])
        self.assertTrue(
            all("source reports stale" in o["reason"] for o in s["stale_data"])
        )

    def test_stale_after_instant_is_checked_against_the_evaluation_time(self):
        items = draw_inputs(stale_after="2026-10-28T00:00:00Z")
        self.assertEqual(
            run([DRAW], *items, now=datetime(2026, 10, 27, 23, tzinfo=timezone.utc))[0][
                DRAW
            ]["state"],
            "active",
        )
        self.assertEqual(
            run(
                [DRAW], *items, now=datetime(2026, 10, 28, 0, 0, 1, tzinfo=timezone.utc)
            )[0][DRAW]["state"],
            "unknown",
        )

    def test_rule_level_max_age(self):
        cfg = copy.deepcopy(CFG)
        next(s for s in cfg["signals"] if s["id"] == DRAW)["freshness"] = {
            "max_age_days": 5
        }
        self.assertEqual(
            run([DRAW], *draw_inputs(), cfg=cfg)[0][DRAW]["state"], "unknown"
        )  # period 12 days old

    def test_invalidation_only_after_the_signal_was_live(self):
        inputs = [
            m("inv.crude.change", 6000.0),
            m("inv.crude.change_z", 1.8),
            m("inv.crude.trend_z", 0.0),
            m("inv.cushing.change_z", 0.0),
        ]
        self.assertEqual(run([DRAW], *inputs)[0][DRAW]["state"], "inactive")
        prev = {
            DRAW: dict(
                state="active",
                active_since="2026-10-22T12:00:00Z",
                activated_at="2026-10-22T12:00:00Z",
            )
        }
        s = run([DRAW], *inputs, previous=prev)[0][DRAW]
        self.assertEqual(
            (s["state"], s["transition"], s["invalidation_checked"]),
            ("invalidated", "invalidated", True),
        )
        # It stays invalidated while the invalidation holds, then lapses to inactive once it no longer does.
        again = run([DRAW], *inputs, previous={DRAW: dict(state="invalidated")})[0][
            DRAW
        ]
        self.assertEqual((again["state"], again["transition"]), ("invalidated", None))
        calm = [
            m("inv.crude.change", 100.0),
            m("inv.crude.change_z", 0.1),
            m("inv.crude.trend_z", 0.0),
            m("inv.cushing.change_z", 0.0),
        ]
        self.assertEqual(
            run([DRAW], *calm, previous={DRAW: dict(state="invalidated")})[0][DRAW][
                "state"
            ],
            "inactive",
        )

    def test_invalidation_overrides_a_still_true_activation(self):
        cfg = copy.deepcopy(CFG)
        sig = next(s for s in cfg["signals"] if s["id"] == DRAW)
        sig["invalidation"] = {"metric": "inv.crude.level_pct", "op": ">=", "value": 5}
        prev = {DRAW: dict(state="active", active_since="2026-10-22T12:00:00Z")}
        self.assertEqual(
            run([DRAW], *draw_inputs(), previous=prev, cfg=cfg)[0][DRAW]["state"],
            "invalidated",
        )

    def test_expiry_after_max_active_days_and_rearm(self):
        prev = {
            DRAW: dict(
                state="active",
                active_since=engine.iso(NOW - timedelta(days=14, seconds=1)),
                activated_at=None,
            )
        }
        s = run([DRAW], *draw_inputs(), previous=prev)[0][DRAW]
        self.assertEqual((s["state"], s["transition"]), ("expired", "expired"))
        within = {
            DRAW: dict(
                state="active", active_since=engine.iso(NOW - timedelta(days=14))
            )
        }
        self.assertEqual(
            run([DRAW], *draw_inputs(), previous=within)[0][DRAW]["state"], "active"
        )
        self.assertEqual(
            run([DRAW], *draw_inputs(), previous={DRAW: dict(state="expired")})[0][
                DRAW
            ]["state"],
            "expired",
        )
        lapsed = run(
            [DRAW], *draw_inputs(z=0.0), previous={DRAW: dict(state="expired")}
        )[0][DRAW]
        self.assertEqual(
            (lapsed["state"], lapsed["transition"]), ("inactive", "lapsed")
        )
        rearmed = run([DRAW], *draw_inputs(), previous={DRAW: dict(state="inactive")})[
            0
        ][DRAW]
        self.assertEqual(
            (rearmed["state"], rearmed["active_since"]), ("active", engine.iso(NOW))
        )

    def test_active_since_carries_forward(self):
        since = "2026-10-22T12:00:00Z"
        s = run(
            [DRAW],
            *draw_inputs(),
            previous={
                DRAW: dict(state="active", active_since=since, activated_at=since)
            },
        )[0][DRAW]
        self.assertEqual(
            (s["active_since"], s["activated_at"], s["transition"]),
            (since, since, None),
        )

    def test_flagged_inputs_and_quality_rules_lower_confidence_not_state(self):
        sd = "sd.balance_loosening_material"
        items = [
            mm("sd.balance.change", 900.0),
            mm("sd.balance.uncertainty", 500.0),
            mm("sd.balance.revision_avg3", 10.0),
            mm("sd.supply.recent_estimate", True),
            mm("sd.balance.avg3", -100.0),
        ]
        s = run([sd], *items)[0][sd]
        self.assertEqual(s["state"], "active")
        self.assertEqual(s["confidence"]["score"], 0.8)
        self.assertEqual(s["confidence"]["label"], "high")
        self.assertEqual(
            run([sd], *items[:1], mm("sd.balance.uncertainty", 900.0), *items[2:])[0][
                sd
            ]["state"],
            "active",
        )
        self.assertEqual(
            run([sd], *items[:1], mm("sd.balance.uncertainty", 900.01), *items[2:])[0][
                sd
            ]["state"],
            "inactive",
        )
        flagged = [
            m("ms.cl1_cl2.value", 1.0, period="2026-10-27"),
            m(
                "ms.cl1_cl2.weekly_z",
                1.2,
                period="2026-10-27",
                flags=["weekly z scaled by reference"],
            ),
            m("ms.cl1_cl6.weekly_change", 0.5, period="2026-10-27"),
        ]
        c = run(["ms.cl1_cl2_backwardation_strengthening"], *flagged)[0][
            "ms.cl1_cl2_backwardation_strengthening"
        ]
        self.assertEqual((c["state"], c["confidence"]["score"]), ("active", 0.85))

    def test_consensus_rule_unknown_without_a_genuine_pre_release_consensus(self):
        rule = "inv.crude_consensus_draw_surprise"
        self.assertEqual(
            run([rule], m("inv.crude.consensus_surprise", None))[0][rule]["state"],
            "unknown",
        )
        self.assertEqual(
            run([rule], m("inv.crude.consensus_surprise", -2.0))[0][rule]["state"],
            "active",
        )
        overview = dict(
            metrics=[],
            surprises=[
                dict(
                    metric="crude",
                    rows=[
                        dict(
                            period=WEEK,
                            released_at="x",
                            actual=-4.0,
                            consensus=dict(
                                value=-1.0, quality="backfilled", surprise=-3.0
                            ),
                            consensus_reason=None,
                        )
                    ],
                )
            ],
            flows=[],
        )
        got = {x["id"]: x for x in metrics.extract_inventory(overview)}[
            "inv.crude.consensus_surprise"
        ]
        self.assertIsNone(got["value"])
        self.assertIn("backfilled", got["missing"])
        overview["surprises"][0]["rows"][0]["consensus"]["quality"] = "pre_release"
        got = {x["id"]: x for x in metrics.extract_inventory(overview)}[
            "inv.crude.consensus_surprise"
        ]
        self.assertEqual(got["value"], -3.0)


class CompositeTests(unittest.TestCase):
    TIGHT = "cmp.tightening_with_backwardation"

    def spreads(self, z=1.5, period="2026-10-22", **kw):
        return [
            m("ms.cl1_cl2.value", 1.2, period=period, **kw),
            m("ms.cl1_cl2.weekly_z", z, period=period, **kw),
            m("ms.cl1_cl6.weekly_change", 0.4, period=period, **kw),
            m("ms.cl1_cl6.value", 5.0, period=period, **kw),
            m("ms.cl1_cl6.weekly_z", None, period=period, **kw),
        ]

    def test_composite_needs_its_component_and_reports_both_timestamps(self):
        r, ev = run(
            [self.TIGHT],
            m("inv.tightness.outcome", "tightening"),
            *self.spreads(),
            now=datetime(2026, 10, 23, tzinfo=timezone.utc),
        )
        s = r[self.TIGHT]
        self.assertEqual(s["state"], "active")
        self.assertEqual(
            (
                s["alignment"]["earliest"]["date"],
                s["alignment"]["latest"]["date"],
                s["alignment"]["gap_days"],
            ),
            (WEEK, "2026-10-22", 6),
        )
        self.assertIn("cl_prompt_spread", s["evidence_groups"])
        self.assertIn("us_crude_stocks", s["evidence_groups"])

    def test_unknown_component_makes_composite_unknown_but_a_false_side_decides(self):
        r, _ = run(
            [self.TIGHT],
            m("inv.tightness.outcome", "tightening"),
            *self.spreads(status="stale"),
        )
        self.assertEqual(r[self.TIGHT]["state"], "unknown")
        r, _ = run(
            [self.TIGHT],
            m("inv.tightness.outcome", "loosening"),
            *self.spreads(status="stale"),
        )
        self.assertEqual(r[self.TIGHT]["state"], "inactive")

    def test_inputs_further_apart_than_the_alignment_window_are_unknown(self):
        r, _ = run(
            [self.TIGHT],
            m("inv.tightness.outcome", "tightening", period="2026-10-09"),
            *self.spreads(period="2026-10-22"),
            now=datetime(2026, 10, 23, tzinfo=timezone.utc),
        )
        s = r[self.TIGHT]
        self.assertEqual(s["state"], "unknown")
        self.assertIn("not contemporaneous", s["reasons"][0])

    def test_correlated_evidence_is_counted_once(self):
        items = [m("inv.tightness.outcome", "tightening"), *self.spreads()]
        items += draw_inputs()
        ids = [self.TIGHT, DRAW, "ms.cl1_cl2_backwardation_strengthening"]
        r, ev = run(ids, *items, now=datetime(2026, 10, 23, tzinfo=timezone.utc))
        self.assertTrue(all(r[i]["state"] == "active" for i in ids))
        bull = ev["summary"]["independent"]["bullish"]
        self.assertEqual(bull["active"], 3)
        self.assertEqual(bull["independent"], 1)
        self.assertEqual([c["id"] for c in bull["counted"]], [self.TIGHT])
        self.assertEqual(
            set(bull["overlapping"]), {DRAW, "ms.cl1_cl2_backwardation_strengthening"}
        )

    def test_uncorrelated_evidence_counts_separately(self):
        sd = "sd.balance_tightening_material"
        items = draw_inputs() + [
            mm("sd.balance.change", -900.0),
            mm("sd.balance.uncertainty", 400.0),
            mm("sd.balance.revision_avg3", -5.0),
            mm("sd.supply.recent_estimate", False),
        ]
        _, ev = run([DRAW, sd], *items)
        self.assertEqual(ev["summary"]["independent"]["bullish"]["independent"], 2)

    def test_cushing_and_us_crude_share_a_cluster(self):
        cushing = "inv.cushing_below_seasonal_range"
        items = draw_inputs() + [
            m("inv.cushing.below_range5", True),
            m("inv.cushing.level_pct", 2.0),
            m("inv.cushing.trend_z", -0.5),
        ]
        _, ev = run([DRAW, cushing], *items)
        bull = ev["summary"]["independent"]["bullish"]
        self.assertEqual((bull["active"], bull["independent"]), (2, 1))


class EveryRuleTests(unittest.TestCase):
    def test_every_rule_evaluates_on_its_own_and_is_unknown_without_data(self):
        for s in CFG["signals"]:
            with self.subTest(s["id"]):
                r, _ = run([s["id"]])
                self.assertEqual(r[s["id"]]["state"], "unknown")
                self.assertTrue(r[s["id"]]["reasons"])

    def test_every_rule_is_unknown_when_all_its_inputs_are_stale(self):
        stale = [
            m(
                mid,
                1.0
                if meta["unit"] not in ("label", "bool")
                else ("x" if meta["unit"] == "label" else True),
                status="stale",
            )
            for mid, meta in metrics.CATALOG.items()
        ]
        r, _ = run([s["id"] for s in CFG["signals"]], *stale)
        self.assertEqual({x["state"] for x in r.values()}, {"unknown"})


class ReproducibilityTests(unittest.TestCase):
    def test_same_inputs_give_the_same_digest_and_order_does_not_matter(self):
        items = draw_inputs()
        a = engine.evaluate(CFG, snap(*items), {}, NOW)
        b = engine.evaluate(copy.deepcopy(CFG), snap(*reversed(items)), {}, NOW)
        self.assertEqual(a["result_digest"], b["result_digest"])
        self.assertEqual(engine.canonical(a["results"]), engine.canonical(b["results"]))
        c = engine.evaluate(CFG, snap(*draw_inputs(z=-2.01)), {}, NOW)
        self.assertNotEqual(a["result_digest"], c["result_digest"])

    def test_store_records_forward_dedupes_and_reproduces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "h.sqlite3"
            digest = registry.digest(CFG)
            s = Store(tmp, path)
            sn = snap(*draw_inputs())
            prev = s.previous_states()
            ev1 = engine.evaluate(CFG, sn, prev, NOW)
            eid1, stored1 = s.record(CFG, digest, sn, prev, ev1)
            prev = s.previous_states()
            self.assertEqual(prev[DRAW]["state"], "active")
            later = NOW + timedelta(hours=1)
            ev2 = engine.evaluate(CFG, sn, prev, later)
            eid2, stored2 = s.record(CFG, digest, sn, prev, ev2)
            ev3 = engine.evaluate(
                CFG, sn, s.previous_states(), later + timedelta(hours=1)
            )
            eid3, stored3 = s.record(CFG, digest, sn, s.previous_states(), ev3)
            self.assertEqual((stored1, stored2, stored3), (True, True, False))
            self.assertEqual(eid2, eid3)
            self.assertEqual(
                s.latest()["last_confirmed_at"], engine.iso(later + timedelta(hours=1))
            )
            trig = s.transitions("2026-01-01", kinds=("triggered",))
            self.assertIn(DRAW, {t["signal_id"] for t in trig})
            with self.assertRaises(ValueError):
                s.record(
                    CFG, digest, dict(sn, mode="replay"), {}, dict(ev1, mode="replay")
                )
            s.close()
            with patch.dict("os.environ", {"TRADING_SIGNALS_DB": str(path)}):
                for eid in (eid1, eid2):
                    out = api.handle("reproduce", {"id": str(eid)}, root=ROOT, now=NOW)
                    self.assertTrue(out["reproducible"], out)
                mon = api.handle("monitor", {}, root=ROOT, now=later)
                self.assertEqual([x["id"] for x in mon["sections"]["active"]], [DRAW])
                self.assertIn(DRAW, [t["signal_id"] for t in mon["recently_triggered"]])
                self.assertFalse(mon["evaluation"]["stale"])
                self.assertTrue(
                    api.handle(
                        "monitor", {}, root=ROOT, now=later + timedelta(hours=30)
                    )["evaluation"]["stale"]
                )
                pulse = api.handle("pulse", {"horizon": "swing"}, root=ROOT, now=later)
                self.assertEqual([x["id"] for x in pulse["active"]], [DRAW])
                self.assertEqual(
                    api.handle("pulse", {"horizon": "long"}, root=ROOT, now=later)[
                        "active"
                    ],
                    [],
                )
                detail = api.handle("signal", {"id": DRAW}, root=ROOT, now=later)
                self.assertEqual(detail["record"]["state"], "active")
                self.assertEqual(len(detail["history"]), 2)

    def test_api_validation(self):
        with self.assertRaises(api.ApiError) as e:
            api.handle("monitor", {"nope": "1"}, root=ROOT)
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(api.ApiError) as e:
            api.handle("nothing", {}, root=ROOT)
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(api.ApiError):
            api.handle("pulse", {"horizon": "decade"}, root=ROOT)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                "os.environ", {"TRADING_SIGNALS_DB": str(Path(tmp) / "none.sqlite3")}
            ),
        ):
            with self.assertRaises(api.ApiError) as e:
                api.handle("monitor", {}, root=ROOT)
            self.assertEqual(e.exception.status, 503)
        reg = api.handle("registry", {}, root=ROOT)
        self.assertEqual(reg["digest"], registry.digest(CFG))
        self.assertEqual(len(reg["metrics"]), len(metrics.CATALOG))


class HistoryStorageTests(unittest.TestCase):
    """The live history in research.duckdb (schema trading_signals)."""

    @staticmethod
    def evaluation(at, strengths):
        results = [
            dict(
                id=sid,
                state="active" if strength is not None else "unknown",
                previous_state=None,
                transition=None,
                classification="candidate",
                strength=strength,
                confidence=None if strength is None else dict(score=strength),
                activated_at=None,
                active_since=None,
                observed_through=None,
                note=sid,
            )
            for sid, strength in strengths
        ]
        return dict(
            mode="live",
            evaluated_at=at,
            engine_version="test",
            result_digest=engine.sha(results),
            results=results,
            summary=dict(counts={}),
        )

    def test_round_trip_keeps_null_and_zero_apart_and_result_order(self):
        snapshot = dict(
            mode="live",
            captured_at="2026-11-01T00:00:00Z",
            metrics={"m": 0.0},
            providers={"p": dict(vintage="v")},
        )
        strengths = [("z.missing", None), ("a.zero", 0.0), ("m.value", 1.5)]
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "root" / "data/trading_signals/history.sqlite3"
            store = Store(tmp, legacy)  # a former SQLite path selects its root
            self.assertEqual(store.root, Path(tmp) / "root")
            ev = self.evaluation("2026-11-01T00:00:00Z", strengths)
            eid, stored = store.record({"cfg": 1}, "digest", snapshot, {}, ev)
            self.assertTrue(stored)
            self.assertFalse(legacy.exists())
            self.assertEqual(
                store.states(eid), ev["results"]
            )  # exact records, in result order
            got = {sid: store.history(sid)[0] for sid, _ in strengths}
            self.assertIsNone(got["z.missing"]["strength"])
            self.assertIsNone(got["z.missing"]["confidence"])
            self.assertEqual(
                (got["a.zero"]["strength"], got["a.zero"]["confidence"]), (0.0, 0.0)
            )
            self.assertEqual(got["m.value"]["strength"], 1.5)
            self.assertEqual(store.snapshot(store.evaluation(eid)), snapshot)
            self.assertEqual(store.registry("digest"), {"cfg": 1})
            # Identical evaluation an hour later: confirmed, not stored again.
            again = dict(ev, evaluated_at="2026-11-01T01:00:00Z")
            self.assertEqual(
                store.record({"cfg": 1}, "digest", snapshot, {}, again), (eid, False)
            )
            self.assertEqual(
                store.latest()["last_confirmed_at"], "2026-11-01T01:00:00Z"
            )
            self.assertEqual(store.span()[2], 1)
            with patch.dict("os.environ", {"TRADING_SIGNALS_DB": str(legacy)}):
                self.assertEqual(Store(ROOT, readonly=True).latest()["id"], eid)


class ExtractionTests(unittest.TestCase):
    def test_positioning_change_z_uses_only_exact_weekly_gaps_and_excludes_the_latest(
        self,
    ):
        start = date(2023, 1, 3)
        rows = [
            dict(date=(start + timedelta(weeks=i)).isoformat(), net=1000.0 * (i % 2))
            for i in range(160)
        ]
        rows.append(
            dict(
                date=(start + timedelta(weeks=160)).isoformat(),
                net=rows[-1]["net"] + 5000,
            )
        )
        ch = metrics.positioning_changes(rows)
        self.assertEqual(ch["w1"], 5000)
        self.assertGreater(ch["w1_z"], 4)
        gap = rows[:-1] + [
            dict(date=(start + timedelta(weeks=161)).isoformat(), net=0.0)
        ]
        self.assertIsNone(metrics.positioning_changes(gap)["w1"])

    def test_risk_reversal_percentile_needs_sixty_observations(self):
        days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(70)]
        vol = dict(
            status="ok",
            trading_date=days[-1],
            timestamp="t",
            stale=False,
            constant_maturity=dict(atm_iv=40.0),
            iv_rank=dict(
                windows=[dict(id="1y", percentile=None, observations=70, required=200)]
            ),
            daily=[dict(date=d, rr=float(i)) for i, d in enumerate(days)],
            ovx=dict(status="unavailable"),
        )
        got = {x["id"]: x for x in metrics.extract_volatility(vol)}
        self.assertEqual(got["vol.cl_rr25"]["value"], 69.0)
        self.assertAlmostEqual(got["vol.cl_rr25_pct"]["value"], (69 + 0.5) / 70 * 100)
        self.assertIsNone(got["vol.cl_atm30_pct1y"]["value"])
        self.assertIn("70 of 200", got["vol.cl_atm30_pct1y"]["missing"])
        vol["daily"] = vol["daily"][-59:]
        self.assertIsNone(
            {x["id"]: x for x in metrics.extract_volatility(vol)}["vol.cl_rr25_pct"][
                "value"
            ]
        )

    def test_replay_never_borrows_current_values_from_non_point_in_time_providers(self):
        with (
            patch(
                "backend.analytics.inventory_intel.api.handle",
                side_effect=RuntimeError("fixture"),
            ),
            patch(
                "backend.analytics.supply_demand.api.handle",
                side_effect=RuntimeError("fixture"),
            ),
        ):
            sn = metrics.capture(
                ROOT, now=NOW, as_of=datetime(2025, 6, 10, tzinfo=timezone.utc)
            )
        self.assertEqual(sn["mode"], "replay")
        for name in ("market_structure", "positioning", "volatility"):
            self.assertIn("no point-in-time view", sn["providers"][name]["error"])
        self.assertTrue(all(x["value"] is None for x in sn["metrics"].values()))
        self.assertEqual(set(sn["metrics"]), set(metrics.CATALOG))

    def test_failing_provider_leaves_its_metrics_missing_only(self):
        fixture = dict(
            release=dict(
                vintage="2026-10", released="2026-10-06", history_end="2026-09"
            ),
            sources=[],
            balance=dict(
                available=True, change=-400.0, avg3=-100.0, uncertainty_avg3=200.0
            ),
            signals=[],
            supply=dict(world=dict(mom=10.0, recent_estimate=True)),
            demand=dict(world={}, blocs=[]),
            contributions=dict(steo=dict(rows=[])),
        )
        with (
            patch(
                "backend.analytics.inventory_intel.api.handle",
                side_effect=RuntimeError("boom"),
            ),
            patch("backend.analytics.supply_demand.api.handle", return_value=fixture),
            patch(
                "backend.analytics.market_structure.api.handle",
                side_effect=RuntimeError("boom"),
            ),
            patch(
                "backend.analytics.risk_intel.positioning.summary_with_reports",
                return_value=(dict(status="unavailable", reason="fixture"), []),
            ),
            patch(
                "backend.analytics.risk_intel.volatility.summary",
                return_value=dict(status="unavailable", reason="fixture", ovx={}),
            ),
        ):
            sn = metrics.capture(ROOT, now=NOW)
        self.assertEqual(sn["providers"]["inventory_intel"]["status"], "unavailable")
        self.assertEqual(sn["metrics"]["sd.balance.change"]["value"], -400.0)
        self.assertEqual(
            sn["metrics"]["sd.balance.change"]["stale_after"], "2026-11-20T23:59:59Z"
        )
        self.assertIsNone(sn["metrics"]["inv.crude.change_z"]["value"])


@pytest.fixture
def capture_cot(monkeypatch, tmp_path):
    cfg = risk_api.load_config(ROOT)
    monkeypatch.setattr(risk_api, "load_config", lambda root: cfg)
    monkeypatch.setattr(positioning, "data_exists", lambda path: True)
    monkeypatch.setattr(positioning, "load_daily", lambda path: [])
    for provider in ("inventory_intel", "supply_demand", "market_structure"):
        monkeypatch.setattr(
            f"backend.analytics.{provider}.api.handle", lambda *args, **kwargs: {}
        )
    monkeypatch.setattr(
        "backend.analytics.risk_intel.volatility.summary",
        lambda *args: dict(status="unavailable"),
    )

    def capture(*editions):
        with patch.object(
            positioning, "read_dataset_csv", side_effect=editions
        ) as read:
            snapshot = metrics.capture(tmp_path, now=NOW)
        return snapshot, read.call_count

    return capture


def cot_edition(long=80, **provenance):
    return pd.DataFrame(
        [
            dict(
                observation_date="2026-10-13",
                managed_money_long=60,
                managed_money_short=20,
            ),
            dict(
                observation_date="2026-10-20",
                managed_money_long=long,
                managed_money_short=20,
                **provenance,
            ),
        ],
        dtype=object,
    ).fillna("")


def test_capture_uses_one_cot_edition(capture_cot):
    first = cot_edition(revision_first_seen_at="2026-10-23T20:01:00Z")
    correction = cot_edition(long=100, revision_first_seen_at="2026-10-27T13:00:00Z")
    snapshot, reads = capture_cot(first, correction)
    net = snapshot["metrics"]["pos.mm_net"]
    change = snapshot["metrics"]["pos.mm_net_change_w1"]
    assert change["value"] == net["value"] - 40
    assert net["value"] == 60
    assert (
        net["vintage"]
        == change["vintage"]
        == snapshot["providers"]["positioning"]["vintage"]
    )
    assert net["vintage"]["revision_first_seen_at"] == "2026-10-23T20:01:00Z"
    assert reads == 1


@pytest.mark.parametrize(
    ("release", "estimated", "downloaded", "revision"),
    [
        ("2026-10-23", "2026-10-23", None, None),
        (None, "2026-10-23", None, None),
        (None, "2026-10-23", "2026-10-26T20:01:00Z", "2026-10-26T20:01:00Z"),
        ("2026-10-26", "2026-10-23", "2026-10-26T20:01:00Z", "2026-10-27T13:00:00Z"),
    ],
    ids=["known-day", "estimate-only", "delayed-capture", "corrected-edition"],
)
def test_capture_keeps_cot_dates_and_receipts_separate(
    capture_cot, release, estimated, downloaded, revision
):
    edition = cot_edition(
        release_date=release,
        estimated_release_date=estimated,
        downloaded_at=downloaded,
        available_date=downloaded[:10] if downloaded else None,
        revision_first_seen_at=revision,
    )
    snapshot, _ = capture_cot(edition, edition)
    metric = snapshot["metrics"]["pos.mm_net"]
    assert metric["value"] == 60
    assert metric["available_at"] is None
    assert (
        metric["vintage"]
        == snapshot["providers"]["positioning"]["vintage"]
        == dict(
            report="2026-10-20",
            release=release,
            estimated_release_date=estimated,
            downloaded_at=downloaded,
            available_date=downloaded[:10] if downloaded else None,
            revision_first_seen_at=revision,
        )
    )


@pytest.mark.integration
def test_stored_cot_provenance_keeps_unknown_publication(capture_cot, tmp_path):
    edition = cot_edition(
        estimated_release_date="2026-10-23",
        downloaded_at="2026-10-26T20:01:00Z",
        available_date="2026-10-26",
        revision_first_seen_at="2026-10-27T13:00:00Z",
    )
    snapshot, _ = capture_cot(edition, edition)
    evaluation = engine.evaluate(CFG, snapshot, {}, NOW)
    store = Store(tmp_path)
    eid, stored = store.record(CFG, engine.sha(CFG), snapshot, {}, evaluation)
    assert stored
    saved = store.snapshot(store.evaluation(eid))
    metric = saved["metrics"]["pos.mm_net"]
    assert metric["available_at"] is None
    assert metric["vintage"]["release"] is None
    assert metric["vintage"]["estimated_release_date"] == "2026-10-23"
    assert metric["vintage"]["downloaded_at"] == "2026-10-26T20:01:00Z"
    assert metric["vintage"]["revision_first_seen_at"] == "2026-10-27T13:00:00Z"
    assert saved["providers"]["positioning"]["vintage"] == metric["vintage"]


if __name__ == "__main__":
    unittest.main()

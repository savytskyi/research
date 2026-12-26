import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from backend.analytics.assessment import market_state as m
from backend.analytics.assessment.calculations import calculate
from backend.analytics.assessment.prepare import prepare as prepare_current
from unittest.mock import patch

AS_OF = date(2026, 10, 14)


def sessions(values, end=date(2026, 10, 13), legs=None, roll_at=None):
    """Business-day points ending at ``end``; ``roll_at`` (index) marks a leg change."""
    days, day = [], end
    while len(days) < len(values):
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    points = []
    for i, (d, v) in enumerate(zip(days, values)):
        leg = (
            (legs or ["CLX26", "CLZ26"])
            if roll_at is None or i < roll_at
            else ["CLZ26", "CLF27"]
        )
        points.append(
            dict(
                date=d.isoformat(),
                value=v,
                legs=leg,
                roll=roll_at is not None and i == roll_at,
            )
        )
    return points


def spreads(cl2, cl3, cl6, n=300, step=0.0):
    return {
        "cl1_cl2": sessions([cl2 + step * (i - n + 1) for i in range(n)]),
        "cl1_cl3": sessions([cl3 + step * (i - n + 1) for i in range(n)]),
        "cl1_cl6": sessions([cl6 + step * (i - n + 1) for i in range(n)]),
    }


def prepare(root, day):
    with patch("backend.analytics.assessment.prepare.utc_today", return_value=day):
        return prepare_current(root, day)


class CurveTests(unittest.TestCase):
    def test_structure_flat_band_boundaries(self):
        # Band = 0.10% of a 100 USD front per month = 0.10 USD/month.
        self.assertEqual(m.curve_structure(0.10, 2, 100)[0], "flat")
        self.assertEqual(m.curve_structure(0.1001, 2, 100)[0], "backwardation")
        self.assertEqual(m.curve_structure(-0.1001, 2, 100)[0], "contango")
        self.assertEqual(
            m.curve_structure(0.5, 6, 100)[0], "flat"
        )  # 0.10/month over five months
        self.assertEqual(
            m.curve_structure(0.2, 2, None)[0], "backwardation"
        )  # fixed USD band without a front price
        self.assertEqual(m.curve_structure(None, 2, 100), (None, None))

    def test_regime_requires_two_spreads_and_never_averages_opposites(self):
        self.assertIsNone(m.curve_regime({"cl1_cl2": "backwardation"}))
        self.assertEqual(
            m.curve_regime({"a": "backwardation", "b": "backwardation", "c": "flat"}),
            "backwardation",
        )
        self.assertEqual(
            m.curve_regime({"a": "backwardation", "b": "contango", "c": "contango"}),
            "mixed",
        )
        self.assertEqual(
            m.curve_regime({"a": "contango", "b": "flat", "c": "flat"}), "flat"
        )
        self.assertEqual(m.curve_regime({"a": "contango", "b": "contango"}), "contango")

    def test_backwardation_percentile_changes_and_steepening(self):
        # Spreads rise 0.1/session: CL1-CL6 5D change = +0.5 → steepening backwardation.
        result = m.curve_dimension(
            spreads(1.0, 2.0, 5.0, step=0.1), sessions([90.0] * 300), None, AS_OF
        )
        self.assertEqual(result["regime"], "backwardation")
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(result["trend"], "toward_backwardation")
        self.assertEqual(result["shape_change"], "steepening")
        row = result["evidence"][0]
        self.assertEqual(row["percentile_sample"], 300)
        self.assertGreater(row["percentile"], 99)
        self.assertAlmostEqual(row["changes"]["1D"]["change"], 0.1)
        self.assertAlmostEqual(row["changes"]["20D"]["change"], 2.0)
        self.assertEqual(result["confidence"], "medium")
        self.assertTrue(
            any("5D" == c.get("window") for c in result["important_changes"])
        )
        self.assertEqual(
            set(result["drivers"]), {"curve/cl1_cl2", "curve/cl1_cl3", "curve/cl1_cl6"}
        )
        self.assertIn("CL1 − CL6", result["basis"])

    def test_contango_flattening_and_short_history_is_missing_not_zero(self):
        result = m.curve_dimension(
            spreads(-1.0, -2.0, -5.0, n=30, step=0.1),
            sessions([90.0] * 30),
            None,
            AS_OF,
        )
        self.assertEqual(result["regime"], "contango")
        self.assertEqual(result["shape_change"], "flattening")
        self.assertIsNone(result["evidence"][0]["percentile"])
        self.assertEqual(result["confidence"], "low")
        self.assertTrue(
            any(
                g["evidence"] == "CL1 − CL2, CL1 − CL3, CL1 − CL6 percentile"
                for g in result["missing_evidence"]
            )
        )

    def test_roll_crossing_is_not_a_like_for_like_change(self):
        data = spreads(1.0, 2.0, 5.0, n=30)
        data["cl1_cl6"] = sessions([5.0] * 27 + [9.0] * 3, roll_at=27)
        data["cl1_cl3"] = sessions([2.0] * 27 + [4.0] * 3, roll_at=27)
        result = m.curve_dimension(data, sessions([90.0] * 30), None, AS_OF)
        change = result["evidence"][2]["changes"]["5D"]
        self.assertTrue(change["crosses_roll"])
        self.assertFalse(change["comparable"])
        self.assertIsNone(result["trend"])
        self.assertFalse(
            any(
                c.get("evidence") == "curve/cl1_cl6"
                for c in result["important_changes"]
            )
        )

    def test_stale_settlements_are_excluded_and_insufficient(self):
        old = {
            k: [
                dict(
                    p,
                    date=(
                        date.fromisoformat(p["date"]) - timedelta(days=30)
                    ).isoformat(),
                )
                for p in v
            ]
            for k, v in spreads(1.0, 2.0, 5.0, n=30).items()
        }
        result = m.curve_dimension(old, [], None, AS_OF)
        self.assertIsNone(result["regime"])
        self.assertEqual(result["confidence"], "insufficient")
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["freshness"]["status"], "stale")
        self.assertTrue(any("Stale" in g["reason"] for g in result["missing_evidence"]))
        self.assertIsNone(m.curve_dimension({}, [], None, AS_OF)["regime"])

    def test_newer_live_curve_is_used_but_never_from_the_future(self):
        data = spreads(1.0, 2.0, 5.0, n=30)
        for v in data.values():
            for p in v:
                p["date"] = (
                    date.fromisoformat(p["date"]) - timedelta(days=1)
                ).isoformat()
        live = dict(
            trading_date="2026-10-13",
            observed_at="2026-10-13T16:00:00Z",
            prices={1: 90.0, 2: 90.5, 3: 91.0, 6: 92.0},
        )
        result = m.curve_dimension(data, [], live, AS_OF)
        self.assertEqual(result["evidence"][0]["basis"], "live")
        self.assertEqual(
            result["regime"], "contango"
        )  # live reversal wins over the older settlement
        self.assertAlmostEqual(result["evidence"][0]["since_settlement"], -1.5)
        future = dict(live, trading_date="2026-10-15")
        self.assertEqual(
            m.curve_dimension(data, [], future, AS_OF)["evidence"][0]["basis"],
            "settlement",
        )

    def test_live_value_is_ranked_not_the_settlement(self):
        data = spreads(
            1.0, 2.0, 5.0, n=300, step=0.01
        )  # settlements ≤ 1.0: a live 3.0 tops the sample
        for v in data.values():
            for p in v:
                p["date"] = (
                    date.fromisoformat(p["date"]) - timedelta(days=1)
                ).isoformat()
        live = dict(
            trading_date="2026-10-13",
            observed_at="2026-10-13T16:00:00Z",
            prices={1: 90.0, 2: 87.0, 3: 86.0, 6: 83.0},
        )
        row = m.curve_dimension(data, [], live, AS_OF)["evidence"][0]
        self.assertEqual(row["basis"], "live")
        self.assertGreater(row["percentile"], 99)


def product_row(id, family, rule, direction_values, role="vote", unit="kb"):
    meta = dict(
        id=id,
        title=id,
        source="EIA",
        frequency="weekly",
        unit=unit,
        family=family,
        role=role,
        sync_status="ok",
    )
    return calculate(meta, direction_values, date(2026, 10, 12), rule)


def weekly(values, latest=date(2026, 10, 2)):
    return [
        dict(
            date=(latest - timedelta(days=7 * (len(values) - 1 - i))).isoformat(),
            value=v,
        )
        for i, v in enumerate(values)
    ]


def seasonal_stocks(current):
    """Five prior years of same-month history around 100, then eight current-year reports."""
    points = []
    for year in range(2021, 2026):
        for day in (1, 8, 15, 22):
            points.append(
                dict(date=date(year, 10, day).isoformat(), value=100.0 + day / 10)
            )
    return points + weekly([current] * 8)


class ProductTests(unittest.TestCase):
    def test_choose_one_crack_per_product(self):
        listed = dict(
            id="l",
            eligible=False,
            current=10.0,
            role="vote",
            direction="neutral",
            reason="Percentile sample too short",
        )
        spot = dict(
            id="s", eligible=True, current=11.0, role="vote", direction="bullish"
        )
        self.assertIs(m.choose_crack(listed, spot), spot)
        self.assertIn(
            "not eligible: Percentile sample too short", listed["reason"]
        )  # own reason preserved
        result = m.products_dimension(
            [dict(listed, family="Gasoline", rule="market", title="RB1 crack")], AS_OF
        )
        self.assertIn(
            dict(
                evidence="RB1 crack",
                reason="Percentile sample too short; the other price basis is used",
            ),
            result["missing_evidence"],
        )
        self.assertFalse(
            any(
                "voting observations excluded" in r
                for r in result["confidence_reasons"]
            )
        )
        self.assertEqual(listed["role"], "context")
        self.assertFalse(listed["eligible"])
        listed = dict(
            id="l", eligible=True, current=10.0, role="vote", direction="bullish"
        )
        spot = dict(
            id="s", eligible=True, current=11.0, role="vote", direction="bullish"
        )
        self.assertIs(m.choose_crack(listed, spot), listed)
        self.assertEqual(spot["direction"], "neutral")
        self.assertIsNone(m.choose_crack(None, None))

    def test_tight_requires_two_product_families(self):
        rows = [
            product_row("gs", "Gasoline", "stocks", seasonal_stocks(50)),
            product_row("ds", "Distillate", "stocks", seasonal_stocks(50)),
        ]
        result = m.products_dimension(rows, AS_OF)
        self.assertEqual(result["regime"], "tight")
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(
            result["by_product"], {"Gasoline": "tight", "Distillate": "tight"}
        )
        self.assertEqual(set(result["drivers"]), {"gs", "ds"})

    def test_correlated_observations_in_one_family_are_one_vote(self):
        rows = [
            product_row("ds", "Distillate", "stocks", seasonal_stocks(50)),
            product_row("ds2", "Distillate", "stocks", seasonal_stocks(40)),
            product_row("gs", "Gasoline", "stocks", seasonal_stocks(100.2)),
        ]
        result = m.products_dimension(rows, AS_OF)
        self.assertEqual(
            result["family_votes"], {"Distillate": "bullish", "Gasoline": "neutral"}
        )
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["regime"], "balanced")
        self.assertEqual(result["by_product"]["Distillate"], "tight")

    def test_opposing_products_are_mixed_and_missing_is_insufficient(self):
        rows = [
            product_row("gs", "Gasoline", "stocks", seasonal_stocks(50)),
            product_row("ds", "Distillate", "stocks", seasonal_stocks(200)),
        ]
        result = m.products_dimension(rows, AS_OF)
        self.assertEqual(result["regime"], "mixed")
        self.assertEqual(result["direction"], "neutral")
        empty = m.products_dimension(
            [
                product_row("gs", "Gasoline", "stocks", []),
                product_row("ds", "Distillate", "stocks", []),
            ],
            AS_OF,
        )
        self.assertIsNone(empty["regime"])
        self.assertEqual(empty["confidence"], "insufficient")
        self.assertEqual(len(empty["missing_evidence"]), 2)
        self.assertEqual(empty["freshness"]["status"], "missing")

    def test_stale_product_input_cannot_vote(self):
        rows = [
            product_row("gs", "Gasoline", "stocks", seasonal_stocks(50)),
            product_row("ds", "Distillate", "stocks", seasonal_stocks(50)),
        ]
        stale = calculate(
            dict(
                id="ds",
                title="ds",
                source="EIA",
                frequency="weekly",
                unit="kb",
                family="Distillate",
                role="vote",
            ),
            seasonal_stocks(50),
            date(2026, 11, 30),
            "stocks",
        )
        self.assertFalse(stale["eligible"])
        result = m.products_dimension([rows[0], stale], AS_OF)
        self.assertIsNone(result["regime"])
        self.assertTrue(
            any(
                g["evidence"] == "ds" and "Stale" in g["reason"]
                for g in result["missing_evidence"]
            )
        )


def options_payload(
    regime="positive_proxy", ratio=0.81, trading_date="2026-10-13", pc=1.05
):
    front = dict(
        status="ok",
        contract="CLX6",
        contract_rank_label="front",
        signed_gex_ratio=ratio,
        gamma_regime=regime,
        gamma_flip_proxy=90.0,
        distance_to_gamma_flip_pct=-3.8,
        distance_to_gamma_flip=-3.5,
        future_price=93.5,
        call_wall=dict(strike=95, distance_pct=1.6, share=0.3),
        put_wall=dict(strike=90, distance_pct=-3.7, share=0.2),
        gross_wall=dict(strike=95, distance_pct=1.6, share=0.25),
        coverage=dict(exposure_coverage=0.99),
    )
    return dict(
        status="ok",
        definitions={},
        focus=dict(future="CLZ6", expiry="20261117", trading_class="LO"),
        contracts=dict(
            status="ok",
            contracts=[front],
            quality=dict(
                snapshot=dict(
                    trading_date=trading_date, captured_at=trading_date + "T15:00:00Z"
                )
            ),
        ),
        flip_history=dict(
            points=[
                dict(
                    trading_date="2026-10-12",
                    contract="CLX6",
                    gamma_regime="near_zero",
                    gamma_flip_proxy=91.0,
                ),
                dict(
                    trading_date=trading_date,
                    contract="CLX6",
                    gamma_regime=regime,
                    gamma_flip_proxy=90.0,
                ),
            ]
        ),
        overview=dict(
            status="ok",
            summary=dict(
                put_call_oi_ratio=pc,
                put_call_volume_ratio=1.3,
                total_oi=1100,
                call_oi=500,
                put_oi=600,
            ),
            comparison=dict(total_oi=1000, call_oi=500, put_oi=500),
            changes=dict(total_oi=100, call_oi=0, put_oi=100),
            snapshots=dict(
                current=dict(
                    snapshot=dict(
                        trading_date=trading_date,
                        captured_at=trading_date + "T15:00:00Z",
                    )
                )
            ),
        ),
        movers=dict(
            rankings=dict(
                oi_increase=dict(
                    label="Largest OI additions",
                    status="ok",
                    rows=[dict(strike=90, right="P", rank_value=100)],
                )
            )
        ),
    )


class OptionsTests(unittest.TestCase):
    def test_regime_is_a_proxy_and_never_dealer_positioning(self):
        result = m.options_dimension(options_payload(), AS_OF)
        self.assertEqual(result["regime"], "positive_proxy")
        self.assertEqual(result["regime_label"], "Positive signed-GEX proxy")
        self.assertEqual(result["direction"], "not_directional")
        self.assertEqual(result["confidence"], "medium")
        text = (
            result["basis"]
            + " "
            + " ".join(c["text"] for c in result["important_changes"])
        ).lower()
        self.assertNotIn("dealer", text)
        self.assertTrue(any("NOT dealer" in item for item in result["limitations"]))
        self.assertTrue(
            any(
                "near_zero to positive_proxy" in c["text"]
                for c in result["important_changes"]
            )
        )
        self.assertTrue(
            any("Put OI rose 20.0%" in c["text"] for c in result["important_changes"])
        )

    def test_flip_at_the_futures_price_is_near_and_unknown_coverage_is_not_low(self):
        payload = options_payload()
        front = payload["contracts"]["contracts"][0]
        front["distance_to_gamma_flip_pct"] = 0.0
        front["coverage"] = {}
        result = m.options_dimension(payload, AS_OF)
        flip = next(r for r in result["evidence"] if r["id"] == "options/gamma_flip")
        self.assertEqual(flip["label"], "near")
        self.assertNotIn("gamma coverage below minimum", result["confidence_reasons"])
        front["coverage"] = dict(exposure_coverage=0.5)
        self.assertIn(
            "gamma coverage below minimum",
            m.options_dimension(payload, AS_OF)["confidence_reasons"],
        )

    def test_put_call_thresholds(self):
        self.assertEqual(m.put_call_label(1.2), "put-heavy")
        self.assertEqual(m.put_call_label(1.19), "balanced")
        self.assertEqual(m.put_call_label(0.8), "call-heavy")
        self.assertEqual(m.put_call_label(0.81), "balanced")
        self.assertIsNone(m.put_call_label(None))

    def test_stale_snapshot_and_unavailable_analytics_are_insufficient(self):
        stale = m.options_dimension(options_payload(trading_date="2026-10-05"), AS_OF)
        self.assertIsNone(stale["regime"])
        self.assertEqual(stale["confidence"], "insufficient")
        self.assertEqual(stale["freshness"]["status"], "stale")
        gone = m.options_dimension(
            dict(status="unavailable", reason="No options database"), AS_OF
        )
        self.assertIsNone(gone["regime"])
        self.assertEqual(
            gone["missing_evidence"][0],
            dict(evidence="Options analytics", reason="No options database"),
        )
        self.assertEqual(gone["freshness"]["status"], "missing")

    def test_missing_comparison_lowers_confidence(self):
        payload = options_payload()
        payload["overview"] = dict(status="no_data", reason="no snapshot")
        result = m.options_dimension(payload, AS_OF)
        self.assertEqual(result["regime"], "positive_proxy")
        self.assertEqual(result["confidence"], "low")
        self.assertTrue(
            any(
                g["evidence"] == "Put/call and OI changes"
                for g in result["missing_evidence"]
            )
        )


def vol_payload(
    percentile=50, status="ok", rr=-3.0, trading_date="2026-10-13", quality="good"
):
    return dict(
        latest=dict(
            timestamp=trading_date + "T12:00:00Z",
            contracts=[
                dict(contract="CLZ6", rank=2, dte=35, atmVolatility=45.0),
                dict(contract="CLJ7", rank=6, dte=155, atmVolatility=37.0),
            ],
        ),
        metrics=dict(
            tradingDate=trading_date,
            overview=dict(
                quality=quality,
                ivRvSpread=6.0,
                rvReference=20,
                realized=dict(rv20=dict(value=39.0, status="ok")),
                skew=dict(status="ok", riskReversal=rr, butterfly=1.0),
            ),
            constantMaturity=dict(atmIv=dict(value=45.0, status="ok")),
            ivRank=dict(
                windows=[
                    dict(
                        id="1y",
                        label="1 year",
                        status=status,
                        percentile=percentile,
                        observations=250,
                        required=200,
                    )
                ]
            ),
            daily=[
                dict(tradingDate="2026-10-12", atmIv30d=40.0, riskReversal=-3.0),
                dict(tradingDate=trading_date, atmIv30d=45.0, riskReversal=rr),
            ],
        ),
    )


class VolatilityTests(unittest.TestCase):
    def test_regime_thresholds(self):
        self.assertEqual(m.vol_regime(20), "suppressed")
        self.assertEqual(m.vol_regime(20.01), "normal")
        self.assertEqual(m.vol_regime(79.99), "normal")
        self.assertEqual(m.vol_regime(80), "elevated")
        self.assertEqual(m.vol_regime(94.99), "elevated")
        self.assertEqual(m.vol_regime(95), "extreme")
        self.assertIsNone(m.vol_regime(None))

    def test_skew_is_separate_directional_evidence(self):
        self.assertEqual(m.skew_label(-2), "put skew")
        self.assertEqual(m.skew_label(-1.99), "balanced")
        self.assertEqual(m.skew_label(2), "call skew")
        result = m.volatility_dimension(vol_payload(percentile=85, rr=3.0), [], AS_OF)
        self.assertEqual(result["regime"], "elevated")
        self.assertEqual(result["direction"], "not_directional")
        self.assertEqual(result["skew"]["label"], "call skew")
        skew = next(
            r for r in result["evidence"] if r["id"] == "volatility/risk_reversal"
        )
        self.assertEqual(skew["role"], "directional_skew")
        self.assertNotIn(skew["id"], result["drivers"])
        self.assertEqual(result["confidence"], "medium")
        self.assertTrue(
            any("rose 5.0 vol points" in c["text"] for c in result["important_changes"])
        )
        self.assertTrue(
            any(
                "put skew to call skew" in c["text"]
                for c in result["important_changes"]
            )
        )
        term = next(
            r for r in result["evidence"] if r["id"] == "volatility/term_structure"
        )
        self.assertEqual(term["label"], "front above deferred")

    def test_ovx_fallback_is_labelled_and_low_confidence(self):
        ovx = sessions([20.0 + (i % 50) for i in range(300)], end=date(2026, 10, 12))
        result = m.volatility_dimension(
            vol_payload(status="insufficient_history", percentile=None), ovx, AS_OF
        )
        self.assertIsNotNone(result["regime"])
        self.assertIn("OVX benchmark fallback", result["basis"])
        self.assertEqual(result["confidence"], "low")
        self.assertEqual(result["drivers"], ["volatility/ovx"])
        self.assertIsNone(
            result["freshness"]["latest_timestamp"]
        )  # no CL timestamp paired with the OVX date

    def test_missing_and_stale_volatility(self):
        result = m.volatility_dimension(None, [], AS_OF)
        self.assertIsNone(result["regime"])
        self.assertEqual(result["confidence"], "insufficient")
        self.assertTrue(
            any(
                g["evidence"] == "CL options volatility"
                for g in result["missing_evidence"]
            )
        )
        stale = m.volatility_dimension(
            vol_payload(percentile=90, trading_date="2026-10-01"), [], AS_OF
        )
        self.assertIsNone(stale["regime"])
        self.assertTrue(
            any(
                g["evidence"] == "CL IV percentile" and g["reason"].startswith("Stale")
                for g in stale["missing_evidence"]
            )
        )
        future = m.volatility_dimension(
            vol_payload(percentile=90, trading_date="2026-10-20"), [], AS_OF
        )
        self.assertIsNone(future["regime"])
        self.assertFalse(
            any(r["id"] == "volatility/term_structure" for r in future["evidence"])
        )  # no future quotes

    def test_stale_cl_percentile_falls_back_to_ovx(self):
        ovx = sessions([20.0 + (i % 50) for i in range(300)], end=date(2026, 10, 12))
        result = m.volatility_dimension(
            vol_payload(percentile=90, trading_date="2026-10-01"), ovx, AS_OF
        )
        self.assertEqual(result["drivers"], ["volatility/ovx"])
        self.assertEqual(result["confidence"], "low")


def daily(values, end=date(2026, 10, 13)):
    return [dict(date=p["date"], value=p["value"]) for p in sessions(values, end=end)]


class MacroTests(unittest.TestCase):
    def test_signal_thresholds(self):
        self.assertEqual(m.macro_signal("vix", 30, None, None, 80), "risk_off")
        self.assertEqual(m.macro_signal("vix", 30, None, None, 79.9), "neutral")
        self.assertEqual(m.macro_signal("vix", 12, None, None, 20), "risk_on")
        self.assertIsNone(m.macro_signal("vix", 12, None, None, None))
        self.assertEqual(m.macro_signal("hy_spread", 4, 0.5, None, 50), "risk_off")
        self.assertEqual(m.macro_signal("hy_spread", 4, 0.49, None, 50), "neutral")
        self.assertEqual(m.macro_signal("spx", 1, None, -5, None), "risk_off")
        self.assertEqual(m.macro_signal("spx", 1, None, 3, None), "risk_on")
        self.assertEqual(m.macro_signal("spx", 1, None, 2.99, None), "neutral")
        self.assertEqual(m.macro_signal("usd", 1, None, 2, None), "tightening")
        self.assertEqual(m.macro_signal("usd", 1, None, -2, None), "easing")
        self.assertEqual(
            m.macro_signal("real_yield", 1, 0.25, None, None), "tightening"
        )
        self.assertEqual(m.macro_signal("real_yield", 1, 0.2, None, None), "stable")

    def test_risk_off_needs_two_agreeing_indicators(self):
        series = dict(
            vix=daily([15.0] * 299 + [40.0]),
            hy_spread=daily([3.0] * 279 + [3.6] * 21),
            spx=daily([100.0] * 300),
            usd=daily([100.0] * 300),
            real_yield=daily([2.0] * 300),
        )
        result = m.macro_dimension(series, AS_OF)
        self.assertEqual(result["regime"], "risk_off")
        self.assertEqual(result["direction"], "not_directional")
        self.assertEqual(result["financial_conditions"], "stable")
        self.assertEqual(set(result["drivers"]), {"macro/VIXCLS", "macro/BAMLH0A0HYM2"})
        series["spx"] = daily([100.0] * 280 + [110.0] * 20)
        mixed = m.macro_dimension(series, AS_OF)
        self.assertEqual(mixed["regime"], "mixed")
        self.assertIn("risk indicators disagree", mixed["confidence_reasons"])

    def test_missing_and_stale_macro_evidence(self):
        result = m.macro_dimension(dict(vix=daily([15.0] * 300)), AS_OF)
        self.assertIsNone(result["regime"])
        self.assertEqual(result["confidence"], "insufficient")
        reasons = sorted(g["reason"] for g in result["missing_evidence"])
        self.assertEqual(
            reasons,
            [
                "BAMLH0A0HYM2 requires an entitled source. FRED collection has ended.",
                "Federal Reserve Board DFII10: no observation on or before the assessment date",
                "Federal Reserve Board DTWEXBGS: no observation on or before the assessment date",
                "SP500 requires an entitled source. FRED collection has ended.",
            ],
        )
        stale = m.macro_dimension(
            dict(
                vix=daily([15.0] * 300, end=date(2026, 10, 1)),
                spx=daily([100.0] * 300, end=date(2026, 10, 1)),
                usd=daily([100.0] * 300, end=date(2026, 10, 1)),
            ),
            AS_OF,
        )
        self.assertIsNone(stale["regime"])
        self.assertTrue(
            any(
                g["evidence"] == "VIX" and "Stale" in g["reason"]
                for g in stale["missing_evidence"]
            )
        )
        usd = next(r for r in stale["evidence"] if r["id"] == "macro/DTWEXBGS")
        self.assertEqual(
            usd["freshness"], "fresh"
        )  # weekly-released dollar index: 14-day limit

    def test_short_history_has_no_percentile(self):
        result = m.macro_dimension(
            dict(vix=daily([15.0] * 100), hy_spread=daily([3.0] * 100)), AS_OF
        )
        self.assertIsNone(result["evidence"][2]["percentile"])
        self.assertIsNone(result["regime"])


class IntegrationTests(unittest.TestCase):
    def fixture(self, root):
        # An empty published energy generation (fundamentals.duckdb).
        from backend.markets.energy import generation
        from backend.markets.energy.store import Store

        store = Store(root)
        try:
            generation.publish(store, log=lambda *a: None)
        finally:
            store.close()

    def test_empty_inputs_report_every_dimension_as_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            result = prepare(root, date(2026, 10, 12))
            self.assertEqual(result["methodology_version"], "oil-evidence-v6")
            for name in m.NAMES:
                dimension = result["dimensions"][name]
                self.assertEqual(dimension["kind"], "market_state")
                self.assertEqual(dimension["confidence"], "insufficient")
                self.assertIsNone(dimension["regime"])
                self.assertTrue(dimension["missing_evidence"], name)
                self.assertEqual(dimension["freshness"]["as_of"], "2026-10-12")
            self.assertEqual(
                result["market_confirmation"]["derived_from"], ["curve", "products"]
            )
            self.assertEqual(
                result["market_confirmation"]["confidence"], "insufficient"
            )
            self.assertIn("market_state", result["rules"])
            self.assertEqual(
                prepare(root, date(2026, 10, 12))["assessment_id"],
                result["assessment_id"],
            )

    def test_corrupt_crack_is_reported_without_hiding_the_other_basis(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            pricing = root / "data/derived/pricing"
            pricing.mkdir(parents=True)
            points = [
                dict(date=p["date"], value=p["value"])
                for p in sessions([float(i) for i in range(300)], end=date(2026, 10, 9))
            ]
            entries = []
            for name in ("nyh_gasoline_crack", "nyh_diesel_crack"):
                content = json.dumps({"points": points}).encode()
                sha = hashlib.sha256(content).hexdigest()
                (pricing / f"{name}.json").write_bytes(
                    content if name == "nyh_gasoline_crack" else b"corrupted"
                )
                entries.append(
                    dict(
                        id=name,
                        name=name,
                        unit="USD/barrel",
                        file=f"{name}.json",
                        sha256=sha,
                        status="current",
                        archival=False,
                    )
                )
            (pricing / "index.json").write_text(json.dumps({"series": entries}))
            result = prepare(root, date(2026, 10, 12))
            products = result["dimensions"]["products"]
            gasoline = next(
                r
                for r in products["evidence"]
                if r["id"] == "products/nyh_gasoline_crack"
            )
            self.assertTrue(gasoline["eligible"])
            self.assertEqual(gasoline["direction"], "bullish")
            self.assertTrue(
                any(e["id"] == "pricing/nyh_diesel_crack" for e in result["errors"])
            )
            # One eligible input of three cannot carry the Gasoline family (existing 75% family rule).
            self.assertEqual(products["family_votes"], {})
            self.assertEqual(products["confidence"], "insufficient")
            self.assertTrue(
                any(
                    g["evidence"] == "US gasoline stocks"
                    for g in products["missing_evidence"]
                )
            )


if __name__ == "__main__":
    unittest.main()


def test_late_capture_excludes_only_its_own_market_dimension():
    late = "2026-10-14T20:01:00-04:00"
    payload = options_payload()
    payload["contracts"]["quality"]["snapshot"]["captured_at"] = late
    result = m.options_dimension(payload, AS_OF)
    assert result["regime"] is None
    assert any(r["id"] == "options/put_call_oi_ratio" for r in result["evidence"])
    vol = vol_payload()
    vol["latest"]["timestamp"] = late
    assert m.volatility_dimension(vol, [], AS_OF)["regime"] is None

"""CLI and JSON API for the COT positioning predictability study.

    python -m backend.analytics.positioning_research.api build                    # run the study (~1-2 min), write the cache and report
    python -m backend.analytics.positioning_research.api study '{}'               # dashboard payload (JSON envelope)
    python -m backend.analytics.positioning_research.api curve '{"test": "wti.oth.z@10"}'   # one walk-forward equity curve

The study is a manual research build, like the signal research: its inputs are weekly history and its result changes only
when a COT report, the CL history or the method changes. ``study`` serves the cached result and reports whether the
inputs have changed since (``stale``); it never recomputes inside a web request.
"""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

from backend.storage.path_io import data_digest, data_exists, data_stamp

from . import data, features as feat, stats as st, study
from backend.common.paths import ROOT

LEGACY_CACHE = "data/derived/positioning_research/study.json"
CACHE = "data/derived/positioning_research/study_v4.json"
REPORT_MD = "reports/positioning_research_v4.md"
METHOD_VERSION = 6
MARKETS = ("wti", "brent")
NULL_SHIFTS = 12

CAVEATS = [
    "COT values are the current stored vintage; first-release values are not archived. CFTC revisions are rare and small, "
    "but this is not a strict vintage replay.",
    "From the transition, weekly finals wait for the applicable calendar and collection evidence. Earlier releases follow a conservative rule (Friday, moved to the next business day in any week with a federal holiday; "
    "shutdown catch-ups at their end). Where CFTC actually published earlier, the study acts later than possible, never earlier.",
    "Before the transition ICE Brent COT timing is assumed to be one business day after the CFTC-rule day. Brent futures prices are not stored, so "
    "Brent positioning is tested only as a predictor of CL returns.",
    "CL returns: EIA archival contract ranks to 2024-04-05 and IBKR listed-contract daily closes from 2024-10-16. Outcomes "
    "whose window touches the 2024-04-08 – 2024-10-15 gap are dropped (spot is not a tradable futures return).",
    "Execution is at the settlement of the first CL session after release. Costs are assumptions (ticks of slippage plus fees "
    "per side, rolls as calendar spreads); market impact for large size is not modelled.",
    'A "fragile" relationship passed some checks but not all; it is a research lead, not a trading signal.',
]


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# Fingerprint ----------------------------------------------------------------------------------------------------------
def fingerprint(root, prices_cov):
    h = hashlib.sha256()
    h.update(f"method={METHOD_VERSION}".encode())
    for m in MARKETS:
        p = Path(root) / data.COT[m]
        h.update(data_digest(p).encode() if data_exists(p) else b"-")
    h.update(json.dumps(prices_cov, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


def cot_signature(root):
    """Cheap signature (stored COT revision per market) used to flag a stale cache without loading prices."""
    out = {}
    for m in MARKETS:
        stamp = data_stamp(Path(root) / data.COT[m])
        out[m] = None if stamp == "-" else stamp
    return out


# Build ----------------------------------------------------------------------------------------------------------------
def null_calibration(panel, hyps, seed=3):
    """Share of continuous tests with p <= 0.05 / 0.01 when the feature is circularly shifted against returns.

    A shift of at least one year breaks any genuine link but keeps both series' autocorrelation, so a calibrated test
    rejects at about its nominal rate."""
    rng = np.random.default_rng(seed)
    ps = []
    for hyp in hyps:
        if hyp["kind"] != "continuous":
            continue
        for h in feat.HORIZONS:
            s = study.sample(panel, hyp, h)
            if s is None or len(s["y"]) < 200 or np.ptp(s["x"]) == 0:
                continue
            n = len(s["y"])
            for _ in range(NULL_SHIFTS):
                k = int(rng.integers(52, n - 52))
                x = np.roll(s["x"], k)
                xs = (x - x.mean()) / x.std(ddof=1)
                r = st.ols_hac(s["y"], xs, study.lag_for(h))
                kk = h // 5
                po = [st.ols_hac(s["y"][o::kk], xs[o::kk], 1) for o in range(kk)]
                po = [q["p"][1] for q in po if q and q["p"][1] is not None]
                if r and r["p"][1] is not None:
                    ps.append(max(r["p"][1], float(np.median(po))) if po else r["p"][1])
    ps = np.array(ps)
    return dict(
        tests=int(len(ps)),
        reject_05=float((ps <= 0.05).mean()) if len(ps) else None,
        reject_01=float((ps <= 0.01).mean()) if len(ps) else None,
        shifts=NULL_SHIFTS,
    )


def timing_audit(cot, panel, prices):
    out = {}
    for m, rows in cot.items():
        dec = panel[m]
        bad = [
            r["date"]
            for r in dec
            if r["entry"] is not None and prices.sessions[r["entry"]] <= r["available"]
        ]
        bad += [r["date"] for r in dec if r["available"] <= r["date"]]
        out[m] = dict(
            reports=len(rows),
            decisions=len(dec),
            first=rows[0]["date"],
            last=rows[-1]["date"],
            holiday_shifted=sum(
                1 for r in rows if r["note"] and "holiday" in r["note"]
            ),
            shutdown_delayed=sum(
                1 for r in rows if r["note"] and "shutdown" in r["note"]
            ),
            backlog_skipped=sum(1 for r in rows if not r["decision"]),
            entry_after_release_violations=len(bad),
            median_days_position_to_entry=float(
                np.median(
                    [
                        (
                            datetime.fromisoformat(prices.sessions[r["entry"]])
                            - datetime.fromisoformat(r["date"])
                        ).days
                        for r in dec
                        if r["entry"] is not None
                    ]
                )
            ),
        )
    return out


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        v = float(o)
        return round(v, 6) if math.isfinite(v) else None
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    return o


def weekly_curve(c, prices):
    """Sample every fifth settlement and always include the last settlement once."""
    days = c["days"]
    last = len(days) - 1
    idx = [*range(0, last, 5), last]
    # The return ending at the entry close belongs to the preceding position.
    held = slice(prices.index[days[0]] + 1, prices.index[days[-1]] + 1)
    simple = np.expm1(prices.trade_ret[held])
    px = prices.price[held]
    roll = prices.roll[held] * study.COSTS["base"]["roll"]
    cost = np.divide(roll, px, out=np.full_like(px, np.nan), where=px > 0)
    long_only = np.concatenate(([0.0], np.cumsum(simple - cost)))
    return dict(
        days=[days[i] for i in idx],
        net=[float(c["net"][i]) for i in idx],
        gross=[float(c["gross"][i]) for i in idx],
        long_only=[float(long_only[i]) for i in idx],
    )


def build(root=ROOT, log=print):
    root = Path(root)
    cot = {m: data.load_cot(root, m) for m in MARKETS}
    prices, coverage = data.load_prices(root)
    log("inputs loaded")
    panel = feat.build_panel(cot, prices)
    log("panel built")
    hyps, tests = study.run(panel, prices, list(MARKETS), log=log)
    log("tests done")
    curves = {}
    for t in tests:
        for k, sim in (t.get("sim") or {}).items():
            if sim and "curve" in sim:
                c = sim.pop("curve")
                if k == "base":
                    curves[t["id"]] = weekly_curve(c, prices)
    lead = {
        m: {c: study.lead_lag(panel, m, c) for c in data.CATEGORIES} for m in MARKETS
    }
    payload = dict(
        provenance="reconstructed",
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        method_version=METHOD_VERSION,
        fingerprint=fingerprint(root, coverage),
        cot_signature=cot_signature(root),
        inputs=dict(prices=coverage, timing=timing_audit(cot, panel, prices)),
        settings=dict(
            window_reports=feat.WINDOW,
            min_history=feat.MIN_HISTORY,
            horizons=list(feat.HORIZONS),
            horizon_labels=feat.HORIZON_LABELS,
            high=study.HIGH,
            low=study.LOW,
            neutral=list(study.NEUTRAL),
            eras=[e[0] for e in study.ERAS],
            min_train=study.MIN_TRAIN,
            min_train_events=study.MIN_TRAIN_EVENTS,
            costs=study.COSTS,
            q_support=study.Q_SUPPORT,
            core_checks=list(study.CORE_CHECKS),
            check_labels=study.CHECK_LABELS,
            boot_reps=study.BOOT_REPS,
        ),
        baseline=study.baseline(panel, prices),
        hypotheses=hyps,
        tests=tests,
        distributions=study.distributions(panel, list(MARKETS)),
        lead_lag=lead,
        null=null_calibration(panel, hyps),
        caveats=CAVEATS,
    )
    payload["verdict"] = verdict(payload)
    payload = _clean(payload)
    write_json(root / CACHE, dict(payload=payload, curves=_clean(curves)))
    (root / REPORT_MD).parent.mkdir(parents=True, exist_ok=True)
    (root / REPORT_MD).write_text(report_md(payload))
    log(f"wrote {CACHE} and {REPORT_MD}")
    return payload


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(obj, handle, allow_nan=False, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def ranked(tests):
    order = dict(supported=0, fragile=1, rejected=2, insufficient=3)
    ev = [t for t in tests if t["status"] != "insufficient"]
    return sorted(
        ev,
        key=lambda t: (
            order[t["status"]],
            -t["passed"],
            t["insample"]["p"] if t["insample"]["p"] is not None else 1,
        ),
    )


def verdict(p):
    tests = p["tests"]
    counts = {
        k: sum(1 for t in tests if t["status"] == k)
        for k in ("supported", "fragile", "rejected", "insufficient")
    }
    ev = [t for t in tests if t["status"] != "insufficient"]
    min_q = min((t["q"] for t in ev if t["q"] is not None), default=None)
    min_q_oos = min((t["q_oos"] for t in ev if t["q_oos"] is not None), default=None)
    if counts["supported"]:
        text = (
            f"{counts['supported']} of {len(ev)} positioning relationships pass every pre-registered check "
            "(multiple-testing correction, controls, walk-forward after costs, eras, crisis exclusion)."
        )
    elif not ev:
        text = "Too few observations to evaluate any positioning relationships."
    else:
        text = (
            f"None of {len(ev)} relationships passes all pre-registered checks. "
            f"Smallest adjusted q in sample {_f(min_q)}, out of sample {_f(min_q_oos)}. "
            f"{counts['fragile']} are fragile leads. No trading signal is derived."
        )
    return dict(
        counts=counts,
        tests=len(ev),
        min_q=min_q,
        min_q_oos=min_q_oos,
        text=text,
        ranking=[t["id"] for t in ranked(tests)],
    )


# Report ---------------------------------------------------------------------------------------------------------------
def _f(v, pct=False, d=2):
    if v is None:
        return "–"
    return f"{v * 100:+.{d}f}%" if pct else f"{v:.{d}f}"


def hyp_label(p, hid):
    return next((h["label"] for h in p["hypotheses"] if h["id"] == hid), hid)


def _rate(value):
    return "–" if value is None else f"{value * 100:.1f}%"


def report_md(p):
    v = p["verdict"]
    lines = [
        "# COT positioning predictability · reconstructed research",
        "",
        "Uses stored COT values and estimated publication dates.",
        "",
        f"Generated {p['generated_at']} · method v{p['method_version']} · fingerprint `{p['fingerprint']}`",
        "",
        f"**Verdict.** {v['text']}",
        "",
        f"Null calibration (features circularly shifted ≥ 1 year, {p['null']['tests']} tests): "
        f"{_rate(p['null']['reject_05'])} reject at 5%, {_rate(p['null']['reject_01'])} at 1%.",
        "",
        "## Ranked relationships (top 25)",
        "",
        "| # | Relationship | Horizon | Status | Effect | p | q (BH) | p controls | OOS net SR (base / stress) | OOS q | Eras | Checks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    by_id = {t["id"]: t for t in p["tests"]}
    for k, tid in enumerate(v["ranking"][:25], 1):
        t = by_id[tid]
        i = t["insample"]
        sim = t.get("sim") or {}
        b, s = sim.get("base") or {}, sim.get("stress") or {}
        lines.append(
            f"| {k} | {hyp_label(p, t['hyp'])} | {p['settings']['horizon_labels'][str(t['h'])]} | {t['status']} | "
            f"{_f(i['effect'], True)} | {_f(i['p'], d=3)} | {_f(t['q'])} | {_f((i.get('controls') or {}).get('p'), d=3)} | "
            f"{_f(b.get('sharpe_net'))} / {_f(s.get('sharpe_net'))} | {_f(t['q_oos'])} | {t['eras_agree']}/{t['eras_n']} | "
            f"{t['passed']} |"
        )
    lines += [
        "",
        "Effect: continuous features, log return per 1 sd of the feature; extremes, mean log return minus the "
        "neutral (25th–75th percentile) mean.",
        "",
        "## Unconditional CL forward returns (WTI decisions)",
        "",
        "| Horizon | n | Mean | Median | Hit rate | Mean drawdown |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for h, b in p["baseline"].items():
        lines.append(
            f"| {p['settings']['horizon_labels'][h]} | {b['n']} | {_f(b['mean'], True)} | {_f(b['median'], True)} | "
            f"{_rate(b['hit'])} | {_f(b['mae_mean'], True)} |"
        )
    lines += [
        "",
        "## Contemporaneous versus predictive (1-week change in net % OI)",
        "",
        "| Market | Category | Same week (contemporaneous) | Tue→Tue next week (includes unpublished days) | Tradable 1w after release |",
        "| --- | --- | --- | --- | --- |",
    ]
    for m, cats in p["lead_lag"].items():
        for c, v_ in cats.items():
            d = v_["d1_raw"]
            cell = lambda x: (
                "–"
                if not x or x["corr"] is None
                else f"{x['corr']:+.2f} (p {_f(x['p'], d=3)})"
            )
            lines.append(
                f"| {m} | {c} | {cell(d['contemporaneous'])} | {cell(d['naive_next_week'])} | {cell(d['tradable_1w'])} |"
            )
    lines += ["", "## Caveats", ""] + [f"* {c}" for c in p["caveats"]]
    return "\n".join(lines) + "\n"


# Serving --------------------------------------------------------------------------------------------------------------
def load_cache(root=ROOT):
    path = Path(root) / CACHE
    if not path.exists():
        path = Path(root) / LEGACY_CACHE
    if not path.exists():
        raise ApiError(
            "The positioning research has not been built yet: run python -m backend.analytics.positioning_research.api build",
            503,
        )
    return json.loads(path.read_text())


def handle(endpoint, params, root=ROOT):
    if endpoint in ("study", "curve"):
        params = dict(params)
        provenance = params.pop("provenance", "strict")
        if provenance not in ("strict", "reconstructed"):
            raise ApiError("provenance must be strict or reconstructed")
        allowed = {"test"} if endpoint == "curve" else set()
        if unknown := set(params) - allowed:
            raise ApiError(f"Unknown parameter: {sorted(unknown)[0]}")
        if provenance == "strict":
            raise ApiError(
                "Strict study unavailable. It requires verified CFTC and ICE COT values and release dates.",
                422,
            )
    if endpoint == "study":
        unknown = set(params) - set()
        if unknown:
            raise ApiError(f"Unknown parameter: {sorted(unknown)[0]}")
        cache = load_cache(root)
        payload = dict(cache["payload"], provenance="reconstructed")
        sig = cot_signature(root)
        payload["stale"] = (
            sig != payload.get("cot_signature")
            or payload.get("method_version") != METHOD_VERSION
        )
        payload["current_cot_signature"] = sig
        return payload
    if endpoint == "curve":
        test = params.get("test")
        if not isinstance(test, str) or not test:
            raise ApiError('curve needs {"test": "<test id>"}')
        cache = load_cache(root)
        if test not in cache["curves"]:
            raise ApiError(f"No walk-forward curve for {test}", 404)
        # Older additive curves include the entry return and may repeat the final
        # settlement. Correct those cached studies without rewriting local data.
        curve = cache["curves"][test]
        days = curve["days"]
        if len(days) > 1 and days[-2] == days[-1]:
            curve = {key: values[:-1] for key, values in curve.items()}
        reference = curve["long_only"]
        if reference and reference[0] != 0:
            curve["long_only"] = [
                round(v - reference[0], 6) if v is not None else None for v in reference
            ]
        return dict(
            test=test,
            provenance="reconstructed",
            method_version=cache.get("payload", {}).get("method_version"),
            **curve,
        )
    raise ApiError(f"Unknown endpoint: {endpoint}")


def main(argv):
    if len(argv) >= 2 and argv[1] == "build":
        build(log=lambda *a: print(*a, file=sys.stderr))
        return
    endpoint = argv[1] if len(argv) > 1 else "study"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        if not isinstance(params, dict):
            raise ValueError
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except ValueError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main(sys.argv)

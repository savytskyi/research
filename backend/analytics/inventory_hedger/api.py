"""CLI and JSON API for the inventory-hedger study.

    python -m backend.analytics.inventory_hedger.api build                      # run the study (~10 s), write the cache and report
    python -m backend.analytics.inventory_hedger.api study '{}'                 # dashboard payload (JSON envelope)
    python -m backend.analytics.inventory_hedger.api curve '{"test": "s13.cl@20"}'   # one walk-forward equity curve

Like the positioning research, this is a manual research build. ``study`` serves the cache and reports whether a newer
WPSR week or COT report exists (``stale``); it never recomputes inside a web request.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import numpy as np

from backend.storage.path_io import data_stamp
from backend.analytics.positioning_research import stats as st
from backend.analytics.positioning_research.api import write_json, _clean
from backend.analytics.positioning_research.data import load_prices, load_cot, COT
from . import data as D, panel as P, study as S
from backend.common.paths import ROOT

LEGACY_CACHE = "data/derived/inventory_hedger/study.json"
CACHE = "data/derived/inventory_hedger/study_v4.json"
REPORT_MD = "reports/inventory_hedger_v4.md"
METHOD_VERSION = 6

OBSERVED_VS_INFERRED = [
    dict(
        item="Commercial crude and Cushing stocks",
        kind="observed",
        note="EIA WPSR weekly levels (survey data, stored vintage)",
    ),
    dict(
        item="Seasonally adjusted stocks",
        kind="derived",
        note="Deviation from the prior 5 years’ same week; a statistic of observed data",
    ),
    dict(
        item="CL calendar spreads",
        kind="observed",
        note="Settlements of identified contracts; no interpolation",
    ),
    dict(
        item="PMPU, swap-dealer, managed-money positions",
        kind="observed",
        note="CFTC disaggregated COT, NYMEX WTI futures only",
    ),
    dict(
        item="Inventory hedgers’ short futures exposure",
        kind="latent",
        note="Not reported anywhere. PMPU mixes producers, refiners, "
        "merchants and end users; swap dealers intermediate OTC hedges and index flows; inventory hedges also sit in ICE WTI, "
        "Brent and OTC swaps",
    ),
    dict(
        item="Carry-storage hedge proxy",
        kind="inferred",
        note="Cushing stocks above the seasonal norm in contango weeks; "
        "an assumption that carry storage is sold forward, not a measurement",
    ),
    dict(
        item="Regimes and scarcity index",
        kind="derived",
        note="Rules on observed stocks and spreads, point in time",
    ),
]

CAVEATS = [
    "Inventory values are the stored vintage. WPSR weekly crude stocks are rarely revised, but this is not a first-release replay.",
    "WPSR release times come from the events database from 2010; earlier weeks assume Thursday 10:30 ET (one day later than the "
    "Wednesday rule), and the Friday decision grid leaves at least a day of margin either way.",
    "CL1-CL2 and CL1-CL3 use EIA contract ranks to 2024-04-05 and IBKR listed contracts from 2024-10-16; the 2024 gap has no curve. "
    "CL1-CL6 exists only from 2024-10-16 and is described, not tested.",
    "Spread returns are per barrel of front-contract notional at settlement; calendar spreads have far lower volatility than "
    "outright CL, so compare Sharpe ratios and t-statistics, not raw percentages.",
    "COT positions are the current stored vintage, with conservative release days (positioning_research).",
    "Brent - WTI uses EIA spot assessments lagged 10 calendar days; listed BZ-CL starts 2025-10 and is not used.",
    "Costs are assumptions (ticks plus fees per side; rolls re-trade the position). No market impact or margin.",
    "In-sample statistics use the whole history; only the walk-forward rows are out of sample.",
]


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def signature(root):
    """Stored revision of the WPSR (crude, Cushing) and COT inputs: cheap staleness check."""
    out = {}
    for k, path in D.INVENTORIES.items():
        stamp = data_stamp(Path(root) / path)
        out[k] = None if stamp == "-" else stamp
    stamp = data_stamp(Path(root) / COT["wti"])
    if stamp != "-":
        out["cot"] = stamp
    return out


def timing_audit(panel, release, cot_rows):
    """Re-check every tested decision: inventory released by the cutoff, COT available, entry after D."""
    from datetime import date, time
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    cot_avail = {r["date"]: r["available"] for r in cot_rows}
    v_inv = v_cot = v_entry = 0
    inv_age, cot_age = [], []
    for t, d in enumerate(panel["date"]):
        cutoff = datetime.combine(date.fromisoformat(d), time(14, 30), ny)
        for k in ("crude_week", "cush_week"):
            w = panel[k][t]
            if w:
                if release(w) > cutoff:
                    v_inv += 1
                if k == "crude_week":
                    inv_age.append((date.fromisoformat(d) - date.fromisoformat(w)).days)
        c = panel["cot_date"][t]
        if c:
            if cot_avail[c] > d:
                v_cot += 1
            cot_age.append((date.fromisoformat(d) - date.fromisoformat(c)).days)
        e = panel["entry"][t]
        if e >= 0 and panel["i0"][t] >= e:
            v_entry += 1
    return dict(
        decisions=len(panel["date"]),
        inventory_violations=v_inv,
        cot_violations=v_cot,
        entry_violations=v_entry,
        inventory_age_days=st.quantiles(inv_age, (5, 50, 95)),
        cot_age_days=st.quantiles(cot_age, (5, 50, 95)),
        rule="D = Friday. Inventory week released by 14:30 New York on D; COT available on or before D; "
        "entry at the settlement of the first session after D.",
    )


def coverage(prices, cov, curve, inventories, cot_rows, bw, recorded):
    def span(d):
        ks = sorted(d)
        return dict(first=ks[0], last=ks[-1], n=len(ks)) if ks else None

    sess = prices.sessions

    def curve_span(m):
        ok = ~np.isnan(curve[m]["level"])
        idx = np.where(ok)[0]
        return (
            dict(first=sess[idx[0]], last=sess[idx[-1]], n=int(ok.sum()))
            if len(idx)
            else None
        )

    return dict(
        crude=span(inventories["crude"]),
        cush=span(inventories["cush"]),
        wpsr_release_recorded=recorded,
        cl=cov,
        cl1_cl2=curve_span(2),
        cl1_cl3=curve_span(3),
        cl1_cl6=curve_span(6),
        cot=dict(first=cot_rows[0]["date"], last=cot_rows[-1]["date"], n=len(cot_rows)),
        brent_wti=dict(first=bw[0][0], last=bw[-1][0], n=len(bw)) if bw else None,
    )


def compact_test(t):
    """The test without its equity curve (served separately)."""
    out = {k: v for k, v in t.items() if k != "sim"}
    out["sim"] = {
        k: ({kk: vv for kk, vv in v.items() if kk != "curve"} if v else None)
        for k, v in (t.get("sim") or {}).items()
    }
    return out


def weekly_series(panel, regimes, proxy):
    X = panel["X"]

    def col(a, scale=1.0, d=3):
        return [None if not np.isfinite(v) else round(float(v) * scale, d) for v in a]

    return dict(
        date=panel["date"],
        crude_sa=col(X["crude_sa"], 1, 2),
        cush_sa=col(X["cush_sa"], 1, 2),
        crude_mb=col(panel["crude_level_mb"], 1, 1),
        cush_mb=col(panel["cush_level_mb"], 1, 1),
        s12=col(X["s12"], 100, 3),
        s13=col(X["s13"], 100, 3),
        s16=col(panel["s16"], 100, 3),
        scarcity=col(X["scarcity"], 1, 3),
        scarcity_long=col(X["scarcity_long"], 1, 3),
        pmpu=col(panel["cot_net"]["pmpu"], 100, 2),
        sd=col(panel["cot_net"]["sd"], 100, 2),
        mm=col(panel["cot_net"]["mm"], 100, 2),
        hedge=col(panel["cot_net"]["hedge"], 100, 2),
        proxy=col(proxy, 1, 2),
        brent_wti=col(X["brent_wti"], 1, 2),
        price=col(panel["price"], 1, 2),
        regime=list(regimes),
    )


def current(panel, regimes, pct, regimes_cush, proxy):
    t = len(panel["date"]) - 1
    X = panel["X"]

    def v(a, scale=1.0):
        x = a[t]
        return None if not np.isfinite(x) else float(x) * scale

    def hist_pct(a):
        x = a[t]
        w = a[~np.isnan(a)]
        if not np.isfinite(x) or len(w) < 52:
            return None
        return float(((w < x).sum() + 0.5 * (w == x).sum()) / len(w) * 100)

    return dict(
        date=panel["date"][t],
        crude_week=panel["crude_week"][t],
        cush_week=panel["cush_week"][t],
        cot_date=panel["cot_date"][t],
        regime=regimes[t],
        regime_cushing=regimes_cush[t],
        crude_pct_10y=None if not np.isfinite(pct[t]) else float(pct[t]),
        crude_sa=v(X["crude_sa"]),
        cush_sa=v(X["cush_sa"]),
        crude_d4=v(X["crude_d4"]),
        cush_d4=v(X["cush_d4"]),
        crude_mb=v(panel["crude_level_mb"]),
        cush_mb=v(panel["cush_level_mb"]),
        crude_dev_mb=v(panel["crude_dev_mb"]),
        cush_dev_mb=v(panel["cush_dev_mb"]),
        s12=v(X["s12"], 100),
        s13=v(X["s13"], 100),
        s16=v(panel["s16"], 100),
        s13_d4=v(X["s13_d4"], 100),
        scarcity=v(X["scarcity"]),
        scarcity_pct=hist_pct(X["scarcity"]),
        scarcity_long_pct=hist_pct(X["scarcity_long"]),
        scarcity_long=v(X["scarcity_long"]),
        curve_resid=v(X["curve_resid"], 100),
        brent_wti=v(X["brent_wti"]),
        hedge_z=v(X["hedge"]),
        pmpu_z=v(X["pmpu"]),
        sd_z=v(X["sd"]),
        mm_z=v(X["mm"]),
        hedge_net=v(panel["cot_net"]["hedge"], 100),
        mm_net=v(panel["cot_net"]["mm"], 100),
        proxy_mb=None if not np.isfinite(proxy[t]) else float(proxy[t]),
    )


def verdict(tests):
    by = {
        s: [t for t in tests if t["status"] == s]
        for s in ("supported", "fragile", "not_supported", "insufficient")
    }
    ins = [
        t["insample"]["p"]
        for t in tests
        if t.get("insample") and t["insample"]["p"] is not None
    ]
    qs = [t["q_insample"] for t in tests if t.get("q_insample") is not None]
    qo = [t["q_oos"] for t in tests if t.get("q_oos") is not None]

    def rank(t):
        return (
            len([c for c in t["checks"].values() if c]) * -1,
            t["insample"]["p"] if t.get("insample") else 1,
        )

    return dict(
        tests=len(tests),
        supported=len(by["supported"]),
        fragile=len(by["fragile"]),
        not_supported=len(by["not_supported"]),
        insufficient=len(by["insufficient"]),
        raw_p05=sum(p <= 0.05 for p in ins),
        min_q_insample=min(qs) if qs else None,
        min_q_oos=min(qo) if qo else None,
        supported_ids=[t["id"] for t in by["supported"]],
        top=[t["id"] for t in sorted(by["supported"] + by["fragile"], key=rank)[:12]],
        signal="none" if not by["supported"] else "see supported tests",
    )


def build(root=ROOT, log=print):
    root = Path(root)
    prices, cov = load_prices(root, since="1986-01-01")
    curve = D.load_curve(
        root, prices.sessions, cov["cl_eia"]["last"], cov["cl_ibkr"]["first"]
    )
    inventories = D.load_inventories(root)
    release, recorded = D.wpsr_release_times(root)
    cot_rows = load_cot(root, "wti")
    bw = D.load_brent_wti(root)
    log("inputs loaded")
    panel, meas = P.build(prices, curve, inventories, release, cot_rows, bw)
    regimes, pct = S.classify_regimes(panel, "crude_sa")
    regimes_cush, _ = S.classify_regimes(panel, "cush_sa")
    log("panel built")
    tests = S.run(panel, prices, curve, regimes, log=log)
    curves = {}
    for t in tests:
        base = (t.get("sim") or {}).get("base")
        if base and base.get("curve"):
            curves[t["id"]] = dict(
                days=list(base["curve"]["days"]),
                net=[float(x) for x in base["curve"]["net"]],
            )
    inferred = S.inferred_hedge(panel)
    proxy = inferred.pop("series")
    reg_by_date = dict(zip(panel["date"], regimes))
    payload = dict(
        provenance="reconstructed",
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        method_version=METHOD_VERSION,
        signature=signature(root),
        inputs=coverage(prices, cov, curve, inventories, cot_rows, bw, recorded),
        timing=timing_audit(panel, release, cot_rows),
        observed_vs_inferred=OBSERVED_VS_INFERRED,
        settings=dict(
            horizons=list(P.HORIZONS),
            horizon_labels=P.HORIZON_LABELS,
            outcomes=list(P.OUTCOMES),
            outcome_labels=P.OUTCOME_LABELS,
            features=S.FEATURE_LABELS,
            expected=S.EXPECTED,
            models=["+".join(m) for m in S.MODELS],
            eras=[e[0] for e in S.ERAS],
            era_notes=S.ERA_NOTES,
            min_train=S.MIN_TRAIN,
            q_support=S.Q_SUPPORT,
            costs=S.COSTS,
            core_checks=list(S.CORE_CHECKS),
            check_labels=S.CHECK_LABELS,
            regimes=list(S.REGIMES),
            regime_labels=S.REGIME_LABELS,
            regime_rules=S.REGIME_RULES,
            z_window=P.Z_WINDOW,
            spot_lag_days=D.SPOT_LAG_DAYS,
        ),
        current=current(panel, regimes, pct, regimes_cush, proxy),
        storage=S.storage_curve(panel),
        attribution=S.positioning_attribution(
            cot_rows, prices, curve, {k: D.seasonal(v) for k, v in inventories.items()}
        ),
        inferred=inferred,
        lead_lag=S.lead_lag(meas),
        price_vs_spread=S.price_vs_spread(meas, reg_by_date),
        regimes=dict(
            crude=S.regime_study(panel, regimes),
            cushing=S.regime_study(panel, regimes_cush),
        ),
        tests=[compact_test(t) for t in tests],
        null=S.null_calibration(panel),
        series=weekly_series(panel, regimes, proxy),
        caveats=CAVEATS,
    )
    payload["verdict"] = verdict(payload["tests"])
    payload = _clean(payload)
    write_json(root / CACHE, dict(payload=payload, curves=_clean(curves)))
    (root / REPORT_MD).parent.mkdir(parents=True, exist_ok=True)
    (root / REPORT_MD).write_text(report_md(payload))
    log(f"wrote {CACHE} and {REPORT_MD}")
    return payload


def _f(v, scale=1.0, d=2, suffix=""):
    return "–" if v is None else f"{v * scale:.{d}f}{suffix}"


def report_md(p):
    v = p["verdict"]
    lines = [
        f"# Inventory hedger study · reconstructed research · {p['generated_at']}",
        "",
        "Uses stored inventory and COT values with incomplete first-release coverage.",
        "",
        f"{v['tests']} tests: {v['supported']} supported, {v['fragile']} fragile, {v['not_supported']} not supported, "
        f"{v['insufficient']} insufficient. Raw p ≤ 0.05: {v['raw_p05']}. Smallest q in sample {_f(v['min_q_insample'])}, "
        f"out of sample {_f(v['min_q_oos'])}.",
        "",
        "| Test | n | coef/sd | t | p | q | OOS R² | CW p | net Sharpe | status |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in sorted(p["tests"], key=lambda t: (t["insample"] or {}).get("p") or 1)[:40]:
        i, o, s = (
            t["insample"] or {},
            t.get("oos") or {},
            (t.get("sim") or {}).get("base") or {},
        )
        lines.append(
            f"| {t['id']} | {i.get('n')} | {_f((i.get('coefs') or [None])[0], 100, 3)} | {_f((i.get('t') or [None])[0])} | "
            f"{_f(i.get('p'), 1, 3)} | {_f(t.get('q_insample'), 1, 2)} | {_f(o.get('r2_oos'), 100, 2, '%')} | "
            f"{_f(o.get('cw_p'), 1, 3)} | {_f(s.get('sharpe_net'))} | {t['status']} |"
        )
    lines += ["", "## Caveats", ""] + [f"* {c}" for c in p["caveats"]]
    return "\n".join(lines) + "\n"


def load_cache(root=ROOT):
    path = Path(root) / CACHE
    if not path.exists():
        path = Path(root) / LEGACY_CACHE
    if not path.exists():
        raise ApiError(
            "The inventory-hedger study has not been built yet: run python -m backend.analytics.inventory_hedger.api build",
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
                "Strict study unavailable. It requires verified COT releases and historical editions for the full inventory basket.",
                422,
            )
    if endpoint == "study":
        if params:
            raise ApiError(f"Unknown parameter: {sorted(params)[0]}")
        payload = dict(load_cache(root)["payload"], provenance="reconstructed")
        sig = signature(root)
        payload["stale"] = (
            sig != payload.get("signature")
            or payload.get("method_version") != METHOD_VERSION
        )
        payload["current_signature"] = sig
        return payload
    if endpoint == "curve":
        test = params.get("test")
        if not isinstance(test, str) or not test or set(params) - {"test"}:
            raise ApiError('curve needs {"test": "<test id>"}')
        cache = load_cache(root)
        if test not in cache["curves"]:
            raise ApiError(f"No walk-forward curve for {test}", 404)
        return dict(
            test=test,
            provenance="reconstructed",
            method_version=cache.get("payload", {}).get("method_version"),
            **cache["curves"][test],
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

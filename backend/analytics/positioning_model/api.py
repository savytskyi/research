"""JSON API for the Managed Money Momentum Model panel on Market Pulse.

frontend/server/research/positioningModel.ts runs ``python -m backend.analytics.positioning_model.api model '{}'`` and relays the one envelope
printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 503, "error": "..."}.

Everything is computed from stored COT reports and CL prices. The walk-forward run takes a few seconds, so its result is
cached in a versioned file under data/derived/positioning_model, keyed by a fingerprint of the inputs (COT file, the daily return
series with its bases, the configuration and MODEL_VERSION). Deleting the cache only costs one recomputation.

    python -m backend.analytics.positioning_model.api model            # payload (JSON envelope)
    python -m backend.analytics.positioning_model.api model '{"refresh": true}'
"""

from datetime import date, datetime, timezone
from backend.common.cot import scheduled
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

from backend.storage.path_io import data_digest, data_exists

from . import backtest as bt, features as feat, prices as px
from backend.common.paths import ROOT

CONFIG = "config/positioning_model.json"
MODEL_VERSION = 5
CACHE = f"data/derived/positioning_model/model_v{MODEL_VERSION}.json"
PRIMARY_MODEL = "ridge"
ENDPOINTS = ("model",)
LABELS = dict(
    ridge="Ridge momentum model (rolling 5 years)",
    zero="Unchanged positions",
    persistence="Last week's change repeated",
    linear_weekly="Linear: weekly CL return only",
    linear_momentum="Linear momentum (OLS, 5 horizons)",
    ridge_expanding="Ridge, expanding window (sensitivity)",
    boosted="Boosted stumps (exploratory comparison)",
)
FEATURE_LABELS = dict(
    trend_flip="Trend direction change",
    vol_shock="Volatility shock × position side",
    position_z="Published net % OI vs 3-year history",
    last_change="Last published weekly change",
)
HISTORY_NOTE = (
    "History is reconstructed using estimated COT publication dates (weekly finals under the applicable calendar, "
    "with conservative dates for shutdown catch-ups). Known corrections enter on their revision capture date. Only the current stored COT vintage is available."
)
CAVEATS = [
    "CFTC managed money is an imperfect proxy for CTAs: it also holds discretionary macro funds, commodity pools and "
    "other money managers, and CTAs can sit in other categories or trade other venues.",
    "Estimated changes are model outputs from prices, not observed or confirmed trades. A week not yet published is a "
    "nowcast of a position change that has already happened, to be compared with the CFTC report when it is released.",
    "The price-position relationship is contemporaneous: it describes how positions moved with prices, not where prices "
    "go next (see the lead-lag check).",
    "NYMEX WTI futures-only report: ICE WTI, options and other venues are excluded.",
    "Momentum sign-change moves are mechanical properties of this model's lookback definitions, not CTA trigger levels.",
]


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_config(root=ROOT):
    return json.loads((Path(root) / CONFIG).read_text())


def _r(x, digits=4):
    if x is None:
        return None
    if isinstance(x, (float, np.floating)):
        return round(float(x), digits) if math.isfinite(x) else None
    return x


def _ann(vol):
    return None if vol is None else vol * math.sqrt(252) * 100


def fingerprint(root, cfg, prices, *, today=None, coverage=None):
    h = hashlib.sha256()
    h.update(f"v{MODEL_VERSION}".encode())
    h.update(str(today or datetime.now(timezone.utc).date()).encode())
    h.update(json.dumps(coverage, sort_keys=True, default=_clean).encode())
    h.update(json.dumps(cfg, sort_keys=True).encode())
    h.update(data_digest(Path(root) / cfg["dataset"]).encode())
    # The spot-change correlation uses spot levels even where futures supply returns.
    spot = Path(root) / px.SPOT
    if data_exists(spot):
        h.update(data_digest(spot).encode())
    for d, r, b in zip(prices.sessions, prices.log_returns, prices.bases, strict=True):
        h.update(f"{d}{r!r}{b}".encode())
    return h.hexdigest()


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".model.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(obj, handle, allow_nan=False, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Payload pieces --------------------------------------------------------------------------------------------------------
def scenario_rows(prices, rows, t, model, names, pred_t, cfg):
    """Model-implied change for the NEXT position date if CL moves k weekly sds by then (5 sessions, volatility held at
    its current level, position features at their published values and this week's estimate). Conditional
    sensitivities of this model, not forecasts."""
    p = rows[t]["price"]
    i, hs, vol = p["session_index"], cfg["horizons"], p["vol"]
    week_sd = vol * math.sqrt(5)
    base = dict(rows[t]["features"])
    out = []
    for k in cfg["scenario_weekly_sd"]:
        move = k * week_sd
        # the next observation's n-session window = the newest n - 5 sessions of today's window + the 5 new sessions
        r_new = {n: move + (prices.cumulative(i, n - 5) if n > 5 else 0.0) for n in hs}
        vals = {f"z{n}": r_new[n] / (vol * math.sqrt(n)) for n in hs}
        vals.update({f"z{n}_prev": p[f"z{n}"] for n in hs})
        direction = sum(feat.sign(r_new[n]) for n in hs) / len(hs)
        vals.update(
            trend_flip=direction - p["direction"],
            vol_shock=0.0,
            position_z=base["position_z"],
            last_change=pred_t,
        )
        x = np.array([vals[n] for n in names])
        est = float(model.predict(x[None, :])[0])
        out.append(
            dict(
                weekly_sd=k,
                move_pct=(math.exp(move) - 1) * 100,
                estimated_change=est,
                direction=direction,
                flipped=[
                    n for n in hs if 0 != feat.sign(r_new[n]) != feat.sign(p[f"r{n}"])
                ],
            )
        )
    return out


def momentum_table(prices, p, q, cfg):
    i = p["session_index"]
    out = []
    for n in cfg["horizons"]:
        older = (
            prices.cumulative(i, n - 5) if n > 5 else 0.0
        )  # the part of today's window still inside it next week
        flip = None if older is None else (math.exp(-older) - 1) * 100
        out.append(
            dict(
                horizon=n,
                return_pct=(math.exp(p[f"r{n}"]) - 1) * 100,
                z=p[f"z{n}"],
                z_prev=q[f"z{n}"] if q else None,
                direction=feat.sign(p[f"r{n}"]),
                direction_prev=feat.sign(q[f"r{n}"]) if q else None,
                sign_change_move_pct=flip,
            )
        )
    return out


def drivers(rows, t, model, names, x):
    contrib = model.contributions(x)
    groups = {}
    for n, c, v, b in zip(names, contrib, x, model.coef):
        g = feat.feature_group(n)
        groups.setdefault(g, dict(group=g, contribution=0.0, features=[]))
        groups[g]["contribution"] += float(c)
        groups[g]["features"].append(
            dict(
                feature=n,
                label=FEATURE_LABELS.get(n, _mom_label(n)),
                value=float(v),
                standardized_coefficient=float(b),
                contribution=float(c),
            )
        )
    out = sorted(groups.values(), key=lambda g: -abs(g["contribution"]))
    return dict(
        date=rows[t]["date"],
        reported=rows[t]["reported"],
        intercept=float(model.intercept),
        lam=model.lam,
        estimate=float(model.intercept + contrib.sum()),
        groups=out,
    )


def _mom_label(n):
    h = n[1:].split("_")[0]
    return (
        f"{h}-session momentum (this week)"
        if not n.endswith("_prev")
        else f"{h}-session momentum (previous week)"
    )


def lead_lag(rows):
    """Contemporaneous vs. lagged correlations between weekly CL returns and managed-money changes (full history)."""
    rep = [r for r in rows if r["reported"]]

    def corr(pairs):
        pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
        if len(pairs) < 30:
            return dict(n=len(pairs), correlation=None)
        a = np.array(pairs, float)
        return dict(n=len(pairs), correlation=float(np.corrcoef(a.T)[0, 1]))

    nxt = list(zip(rep[:-1], rep[1:]))
    return dict(
        contemporaneous=corr([(r["weekly_return"], r["change"]) for r in rep]),
        position_change_then_next_return=corr(
            [
                (a["change"], b["weekly_return"])
                for a, b in nxt
                if b["prev_date"] == a["date"]
            ]
        ),
        return_then_next_position_change=corr(
            [
                (a["weekly_return"], b["change"])
                for a, b in nxt
                if b["prev_date"] == a["date"]
            ]
        ),
    )


def price_correlation(rows, root):
    """Correlation of weekly price changes and managed-money net position changes."""
    rep = [
        r
        for r in rows
        if r["reported"] and r["change"] is not None and r["weekly_return"] is not None
    ]
    spot = px.load_spot(root)
    days = sorted(spot)
    from bisect import bisect_right

    def on(d):
        i = bisect_right(days, d) - 1
        return spot[days[i]] if i >= 0 else None

    def corr(pairs):
        a = np.array(pairs, float)
        return float(np.corrcoef(a.T)[0, 1]) if len(a) > 30 else None

    usd = [
        (on(r["date"]) - on(r["prev_date"]), r["change"])
        for r in rep
        if on(r["date"]) is not None and on(r["prev_date"]) is not None
    ]
    periods = []
    for lo, hi, label in (
        ("2006", "2011", "2006–2010"),
        ("2011", "2015", "2011–2014"),
        ("2015", "2020", "2015–2019"),
        ("2020", "2023", "2020–2022"),
        ("2023", "9999", "2023–present"),
    ):
        sub = [(r["weekly_return"], r["change"]) for r in rep if lo <= r["date"] < hi]
        periods.append(dict(period=label, n=len(sub), correlation=corr(sub)))
    return dict(
        start=rep[0]["date"] if rep else None,
        end=rep[-1]["date"] if rep else None,
        n=len(rep),
        cl_log_return=corr([(r["weekly_return"], r["change"]) for r in rep]),
        spot_usd_change=corr(usd) if usd else None,
        periods=periods,
        note="Same weeks, final report to final report.",
    )


def build(root=ROOT, cfg=None, prices=None, coverage=None, now=None):
    root = Path(root)
    cfg = cfg or load_config(root)
    if prices is None:
        prices, coverage = px.load(root)
    reports = feat.load_reports(root, cfg["dataset"])
    today = (now or datetime.now(timezone.utc)).date().isoformat()
    if prices.sessions and prices.sessions[-1] > today:
        from bisect import bisect_right

        size = bisect_right(prices.sessions, today)
        prices = px.DailyReturns(
            prices.sessions[:size], prices.log_returns[:size], prices.bases[:size]
        )
        coverage = dict(coverage)
        for basis in ("cl_eia", "cl_ibkr", "spot"):
            dates = [
                d
                for d, b, r in zip(
                    prices.sessions, prices.bases, prices.log_returns, strict=True
                )
                if b == basis and r is not None
            ]
            coverage[basis] = dict(
                first=dates[0] if dates else None,
                last=dates[-1] if dates else None,
                sessions=len(dates),
            )
        last = coverage["cl_ibkr"]["last"]
        coverage["spot"]["tail_sessions"] = (
            sum(b == "spot" and d > last for d, b in zip(prices.sessions, prices.bases))
            if last
            else 0
        )

    reports = [
        r
        for r in reports
        if r["available"] and r["available"] <= today and r["date"] <= today
    ]
    if len(reports) < cfg["min_train_weeks"] + cfg["state_min"]:
        raise ApiError(f"only {len(reports)} COT reports stored", 503)
    rows = [r for r in feat.build_rows(reports, prices, cfg) if r["date"] <= today]
    names = feat.feature_names(cfg)
    F, preds, fits = bt.walk_forward(rows, cfg)
    for t, f in enumerate(F):
        rows[t]["features"] = f["values"] if f else None
    models = list(bt.MODELS)
    weeks, table, dm, _ = bt.evaluate(rows, preds, models, PRIMARY_MODEL, cfg)
    if not weeks:
        raise ApiError("no out-of-sample weeks: not enough published history", 503)
    pred = preds[PRIMARY_MODEL]
    bands = bt.residual_bands(rows, pred, cfg)
    levels = bt.level_estimates(rows, F, pred, bands)
    regimes, cuts = bt.regime_table(rows, weeks, preds)

    series = []
    first = weeks[0]
    for t, r in enumerate(
        rows
    ):  # from the first evaluated week: earlier actual history is charted by the COT panels
        if t < first or (r["net"] is None and t not in pred):
            continue
        lv = levels.get(t)
        b = bands.get(t)
        series.append(
            dict(
                date=r["date"],
                reported=r["reported"],
                available=r["available"],
                net=r["net"],
                change=r["change"],
                estimate=pred.get(t),
                lo80=b and b["0.8"][0],
                hi80=b and b["0.8"][1],
                lo95=b and b["0.95"][0],
                hi95=b and b["0.95"][1],
                est_net=lv and lv[0],
                est_steps=lv and lv[1],
                est_net_lo80=lv and lv[2] and lv[2]["0.8"][0],
                est_net_hi80=lv and lv[2] and lv[2]["0.8"][1],
                est_net_lo95=lv and lv[2] and lv[2]["0.95"][0],
                est_net_hi95=lv and lv[2] and lv[2]["0.95"][1],
                residual=r["change"] - pred[t]
                if r["change"] is not None and t in pred
                else None,
                linear_weekly=preds["linear_weekly"].get(t),
                linear_momentum=preds["linear_momentum"].get(t),
                boosted=preds["boosted"].get(t),
                weekly_return_pct=(math.exp(r["weekly_return"]) - 1) * 100
                if r["weekly_return"] is not None
                else None,
                direction=r["price"]["direction"] if r["price"] else None,
                vol_pct=_ann(r["price"]["vol"]) if r["price"] else None,
                spot_sessions=r["price"]["spot_sessions"] if r["price"] else None,
            )
        )

    predicted = sorted(pred)
    latest = predicted[-1]
    lp, lq = rows[latest]["price"], rows[latest]["prev_price"]
    model = fits[latest]
    unpublished = [
        t for t in predicted if not rows[t]["reported"] or rows[t]["available"] > today
    ]
    last_report = max(t for t, r in enumerate(rows) if r["reported"])
    nowcast = []
    for t in unpublished:
        lv, b = levels.get(t), bands.get(t)
        nowcast.append(
            dict(
                date=rows[t]["date"],
                estimate=pred[t],
                band80=b and list(b["0.8"]),
                band95=b and list(b["0.95"]),
                est_net=lv and lv[0],
                est_net80=lv and lv[2] and list(lv[2]["0.8"]),
                est_steps=lv and lv[1],
                anchor=rows[F[t]["known"]]["date"],
                spot_sessions=rows[t]["price"]["spot_sessions"],
                price_session=rows[t]["price"]["session"],
                expected_release=scheduled(date.fromisoformat(rows[t]["date"]))
                .date()
                .isoformat(),
            )
        )
    recent_drivers = [
        drivers(
            rows, t, fits[t], names, np.array([rows[t]["features"][n] for n in names])
        )
        for t in predicted[-13:]
        if t in fits
    ]

    warnings = []
    ib = coverage.get("cl_ibkr", {})
    if coverage.get("spot", {}).get("tail_sessions"):
        warnings.append(
            f"CL futures bars end {ib.get('last') or coverage['cl_eia']['last']}; the {coverage['spot']['tail_sessions']} "
            f"later sessions through {prices.sessions[-1]} use EIA Cushing spot (RWTC) returns, so the latest "
            "estimate is partly spot-based."
        )
    if ib.get("error"):
        warnings.append(f"IBKR CL bars unreadable: {ib['error']}")
    if not nowcast:
        warnings.append(
            "No unpublished week can be estimated: prices do not reach the next position date yet."
        )

    return dict(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        model_version=MODEL_VERSION,
        as_of=today,
        market=cfg["market"],
        barrels_per_contract=feat.CONTRACT_BARRELS,
        primary=PRIMARY_MODEL,
        history_note=HISTORY_NOTE,
        labels=LABELS,
        config={
            k: cfg[k]
            for k in (
                "horizons",
                "vol_window",
                "vol_short",
                "vol_long",
                "train_weeks",
                "min_train_weeks",
                "inner_validation_weeks",
                "lambdas",
                "band_residuals",
                "bands",
                "state_window",
            )
        },
        features=[
            dict(
                id=n,
                group=feat.feature_group(n),
                label=FEATURE_LABELS.get(n, _mom_label(n)),
            )
            for n in names
        ],
        inputs=dict(
            cot=dict(
                dataset=cfg["dataset"],
                first=rows[0]["date"],
                last=rows[last_report]["date"],
                last_available=rows[last_report]["available"],
                reports=sum(r["reported"] for r in rows),
                delayed_reports=sum(1 for r in rows if r["delay_note"]),
                delay_notes=sorted({r["delay_note"] for r in rows if r["delay_note"]}),
            ),
            prices=dict(coverage, last_session=prices.sessions[-1]),
        ),
        price_correlation=price_correlation(rows, root),
        lead_lag=lead_lag(rows),
        evaluation=dict(
            start=rows[weeks[0]]["date"],
            end=rows[weeks[-1]]["date"],
            weeks=len(weeks),
            models=[
                dict(id=m, label=LABELS[m], baseline=m in bt.BASELINES, **table[m])
                for m in models
            ],
            diebold_mariano={m: d for m, d in dm.items()},
            coverage=bt.coverage(rows, weeks, pred, bands),
            multiweek=bt.multiweek(rows, weeks, pred),
        ),
        stability=dict(
            bt.stability(rows, weeks, fits, names),
            rolling_r2=bt.rolling_skill(
                rows, weeks, preds, ["ridge", "linear_weekly", "linear_momentum"]
            ),
        ),
        regimes=dict(rows=regimes, vol_cuts_annualized_pct=cuts),
        events=bt.direction_events(
            rows, weeks, pred, [n for n in cfg["horizons"] if n >= 20]
        ),
        latest=dict(
            date=rows[latest]["date"],
            reported=rows[latest]["reported"],
            price_session=lp["session"],
            vol_pct=_ann(lp["vol"]),
            direction=lp["direction"],
            strength=lp["strength"],
            weekly_sd_pct=(math.exp(lp["vol"] * math.sqrt(5)) - 1) * 100,
            momentum=momentum_table(prices, lp, lq, cfg),
            scenarios=scenario_rows(
                prices, rows, latest, model, names, pred[latest], cfg
            ),
        ),
        drivers=recent_drivers,
        nowcast=nowcast,
        series=columns(series),
        warnings=warnings,
        caveats=CAVEATS,
    )


FEED_MAX_AGE_DAYS = 4  # a weekend plus one exchange holiday
WITHHELD_SERIES_FIELDS = (
    "estimate",
    "lo80",
    "hi80",
    "lo95",
    "hi95",
    "est_net",
    "est_steps",
    "est_net_lo80",
    "est_net_hi80",
    "est_net_lo95",
    "est_net_hi95",
    "linear_weekly",
    "linear_momentum",
    "boosted",
)


def apply_price_feed(data, today):
    """CL futures feed status, applied after the cache because it depends on the date (the model also depends on the report publication day).

    The feed is degraded when the newest CL futures bar is more than FEED_MAX_AGE_DAYS old. An unpublished week whose
    price window runs past the newest CL bar (spot-filled sessions) is withheld: its estimate is removed from the
    nowcast, the weekly series and the drivers, so no consumer can read a spot-based number as a fresh estimate."""
    p = data["inputs"]["prices"]
    cl_last = (p.get("cl_ibkr") or {}).get("last") or (p.get("cl_eia") or {}).get(
        "last"
    )
    age = (today - date.fromisoformat(cl_last)).days if cl_last else None
    withheld = {
        n["date"]
        for n in data["nowcast"]
        if cl_last is None or n["price_session"] > cl_last
    }
    reasons = []
    if age is None or age > FEED_MAX_AGE_DAYS:
        reasons.append(
            f"CL futures bars end {cl_last or 'nowhere'} ({age if age is not None else '?'} days old); unpublished "
            "weeks after that date cannot be estimated from futures until collection resumes."
        )
    if withheld:
        reasons.append(
            f"Estimates for {', '.join(sorted(withheld))} withheld: their price window runs past the last CL "
            "futures bar and would rest on EIA spot returns."
        )
    data["price_feed"] = dict(
        status="degraded" if reasons else "ok",
        cl_last=cl_last,
        age_days=age,
        max_age_days=FEED_MAX_AGE_DAYS,
        withheld=sorted(withheld),
        reasons=reasons,
    )
    if not withheld:
        return data
    for n in data["nowcast"]:
        if n["date"] in withheld:
            n.update(
                estimate=None,
                band80=None,
                band95=None,
                est_net=None,
                est_net80=None,
                est_steps=None,
                withheld=True,
            )
    fields = data["series"]["fields"]
    di, blank = (
        fields.index("date"),
        [fields.index(f) for f in WITHHELD_SERIES_FIELDS if f in fields],
    )
    for row in data["series"]["rows"]:
        if row[di] in withheld:
            for j in blank:
                row[j] = None
    data["drivers"] = [d for d in data["drivers"] if d["date"] not in withheld]
    if data["latest"]["date"] in withheld:
        data["latest"]["scenarios"] = []
        data["latest"]["withheld"] = True
    return data


def model_payload(root=ROOT, refresh=False, today=None):
    root = Path(root)
    cfg = load_config(root)
    today = today or datetime.now(timezone.utc).date()
    try:
        prices, coverage = px.load(root)
    except FileNotFoundError as error:
        raise ApiError(f"price input missing: {error}", 503)
    key = fingerprint(root, cfg, prices, today=today, coverage=coverage)
    cache = root / CACHE
    if not refresh and cache.exists():
        try:
            stored = json.loads(cache.read_text())
            if stored.get("fingerprint") == key:
                return apply_price_feed(stored["data"], today)
        except (OSError, ValueError):
            pass
    data = compact(
        json.loads(
            json.dumps(
                build(
                    root,
                    cfg,
                    prices,
                    coverage,
                    datetime.combine(today, datetime.min.time(), timezone.utc),
                ),
                allow_nan=False,
                default=_clean,
            )
        )
    )
    _write_json(cache, dict(fingerprint=key, data=data))
    return apply_price_feed(json.loads(json.dumps(data)), today)


def columns(dicts):
    """[{field: value}] -> {fields: [...], rows: [[...]]} (the weekly series is the bulk of the payload)."""
    fields = list(dicts[0]) if dicts else []
    return dict(fields=fields, rows=[[d[f] for f in fields] for d in dicts])


def compact(obj):
    """Round for transport: magnitudes of at least 100 (contracts) to whole numbers, everything else to 4 decimals."""
    if isinstance(obj, float):
        return round(obj) if abs(obj) >= 100 else round(obj, 4)
    if isinstance(obj, dict):
        return {k: compact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [compact(v) for v in obj]
    return obj


def _clean(x):
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    raise TypeError(f"not JSON serializable: {type(x).__name__}")


def handle(endpoint, params, root=ROOT):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"unknown endpoint: {endpoint}", 404)
    unknown = set(params) - {"refresh"}
    if unknown:
        raise ApiError(f"unknown parameter: {sorted(unknown)[0]}")
    return model_payload(root, refresh=bool(params.get("refresh")))


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "model"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        if not isinstance(params, dict):
            raise ApiError("parameters must be a JSON object")
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(
        json.dumps(envelope, allow_nan=False, default=_clean, separators=(",", ":"))
    )


if __name__ == "__main__":
    main(sys.argv)

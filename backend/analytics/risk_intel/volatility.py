"""Options-market context for the risk screen, assembled from what the options stack already publishes.

Nothing here computes implied volatility. Sources and their categories (lib/volatility.py, never mixed):

* ``market_options_iv``: data/derived/options/volatility_cl.json (options/volatility): our
  Model-free and Black-76 ATM IV per CL contract, forward vol, 25-delta skew, 30-day constant maturity and IV rank.
* ``external_benchmark``: Cboe OVX (USO ETF options), unavailable without an entitled feed.
* ``realized``: the settlement-based RV in the volatility artifact when available; otherwise a clearly labelled proxy
  from EIA Cushing WTI spot (``basis: eia_spot_proxy``): sample SD of daily log returns x sqrt(252) x 100.
* Gamma exposure and open interest: options.api ``gamma-contracts``, with its own freshness alerts.
  The sign of any signed GEX figure is a positioning **assumption** (``inferred_not_observed``), never observed.
"""

from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path

from backend.common.volatility import MARKET_OPTIONS_IV, REALIZED, ovx_unavailable
from .book import sessions_behind
from .positioning import load_daily
from backend.common.paths import ROOT


def _age_hours(stamp, now):
    if not stamp:
        return None
    moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return round((now - moment).total_seconds() / 3600.0, 1)


def realized_proxy(daily, window, end=None):
    points = [p for p in daily if end is None or p[0] <= end]
    if len(points) < window + 1:
        return dict(
            window=window,
            value=None,
            status="insufficient_history",
            observations=max(len(points) - 1, 0),
        )
    tail = points[-(window + 1) :]
    returns = [
        math.log(b[1] / a[1]) for a, b in zip(tail, tail[1:]) if a[1] > 0 and b[1] > 0
    ]
    if len(returns) < window:
        return dict(
            window=window,
            value=None,
            status="non_positive_prices",
            observations=len(returns),
        )
    mean = sum(returns) / len(returns)
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1))
    return dict(
        window=window,
        value=sd * math.sqrt(252) * 100.0,
        status="ok",
        observations=len(returns),
        start=tail[0][0],
        end=tail[-1][0],
    )


def _contract_history(history):
    """{contract: [(tradingDate, atm, vixStyle)]} from the artifact's per-run history (last run of each trading date)."""
    out = {}
    for run in history:
        for c in run.get("contracts", []):
            out.setdefault(c["contract"], {})[run["tradingDate"]] = (
                c.get("atmVolatility"),
                c.get("impliedVolatility"),
            )
    return {k: sorted((d, *v) for d, v in days.items()) for k, days in out.items()}


def _change_against(series, current_date, days_back):
    """Change of the latest value against the last value at or before current_date - days_back."""
    if not series:
        return None
    cutoff = (date.fromisoformat(current_date) - timedelta(days=days_back)).isoformat()
    base = [p for p in series if p[0] <= cutoff and p[1] is not None]
    current = series[-1]
    if not base or current[1] is None:
        return None
    return dict(value=current[1] - base[-1][1], base_date=base[-1][0])


def gamma_summary(cfg):
    if not cfg["volatility"].get("gamma", True):
        return dict(status="disabled")
    try:
        from backend.markets.options import api as options_api

        # OptionsAnalytics.open migrates and refreshes catalogs; risk requests must never do that.
        from backend.markets.options.analytics import (
            AnalyticsSettings,
            OptionsAnalytics,
        )
        from backend.markets.options.pipeline import schedule_settings
        from backend.markets.options.rates import rate_provider
        from .readonly import open_readonly

        root = ROOT
        # OPTIONS_DB (legacy backend.markets.options.sqlite3 path or a root) selects the application root whose storage databases
        # are attached read-only; the default is this checkout.
        config = json.loads((root / "config/options.json").read_text())
        db = open_readonly(os.environ.get("OPTIONS_DB") or root)
        if db is None:
            raise FileNotFoundError("options database not found")
        try:
            analytics = OptionsAnalytics(
                db,
                AnalyticsSettings.from_config(config, "CL"),
                refresh=False,
                rates=rate_provider(config["volatility"]["rates"], root),
            )
            analytics.schedule = schedule_settings(config)
            data = options_api.handle(analytics, "gamma-contracts", {"symbol": "CL"})
        finally:
            db.close()
    except Exception as error:  # the screen still loads; the section says why
        return dict(status="unavailable", reason=str(error))
    if data.get("status") != "ok":
        return dict(
            status=data.get("status", "unavailable"),
            reason=data.get("reason") or data.get("detail"),
        )
    quality = data.get("quality") or {}
    contracts = []
    for c in data["contracts"]:
        if c.get("status") != "ok":
            continue
        contracts.append(
            {
                k: c.get(k)
                for k in (
                    "contract",
                    "contract_rank",
                    "future_price",
                    "open_interest",
                    "futures_open_interest",
                    "gross_gamma_exposure",
                    "call_gross_gamma_exposure",
                    "put_gross_gamma_exposure",
                    "signed_gex_proxy",
                    "gamma_regime",
                    "gamma_flip_proxy",
                    "distance_to_gamma_flip_pct",
                    "largest_gross_gamma_strike",
                )
            }
            | dict(
                call_wall=(c.get("call_wall") or {}).get("strike"),
                put_wall=(c.get("put_wall") or {}).get("strike"),
            )
        )
    return dict(
        status="ok",
        snapshot=quality.get("snapshot"),
        freshness=quality.get("freshness"),
        alerts=quality.get("alerts", []),
        complete=quality.get("complete"),
        coverage=quality.get("coverage"),
        total=data.get("total"),
        contracts=contracts,
        units=data.get("units"),
        positioning="inferred_not_observed",
        scenario=data.get("scenario"),
        note=(
            "Open interest does not show who is long or short. Signed GEX assumes a dealer positioning scenario; "
            "treat walls and the flip level as context, not observed dealer exposure."
        ),
    )


def summary(root, cfg, now=None):
    now = now or datetime.now(timezone.utc)
    vcfg = cfg["volatility"]
    path = Path(root) / vcfg["artifact"]
    spot = load_daily(Path(root) / vcfg["spot_csv"])
    out = dict(category=MARKET_OPTIONS_IV, gamma=gamma_summary(cfg))
    try:
        artifact = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError) as error:
        artifact = None
        out.update(
            status="unavailable",
            reason=f"{vcfg['artifact']} unavailable ({error}); run python -m scripts.sync_options",
        )
    metrics = (artifact or {}).get("metrics") or {}
    out["ovx"] = ovx_unavailable()
    settlement_rv = (metrics.get("overview") or {}).get("realized") or {}
    proxy = {f"rv{w}": realized_proxy(spot, w) for w in vcfg["rv_windows"]}
    out["realized"] = dict(
        category=REALIZED,
        settlement={k: v for k, v in settlement_rv.items()},
        proxy=dict(
            basis="eia_spot_proxy",
            label="EIA Cushing WTI spot, daily log returns (proxy: "
            "spot, published with a lag; not CL settlements)",
            **proxy,
        ),
    )
    if artifact is None:
        return out
    latest = artifact.get("latest") or {}
    stamp = latest.get("timestamp")
    age = _age_hours(stamp, now)
    contracts = []
    for c in latest.get("contracts", []):
        skew = c.get("skew") or {}
        contracts.append(
            dict(
                contract=c["contract"],
                option_expiry=c.get("optionExpiry"),
                dte=c.get("dte"),
                future_price=c.get("futurePrice"),
                atm_iv=c.get("atmVolatility"),
                model_free_iv=c.get("impliedVolatility"),
                forward_iv=c.get("forwardVolatility"),
                forward_status=c.get("forwardStatus"),
                quality=c.get("quality"),
                flags=c.get("flags", []),
                put_share=c.get("putShare"),
                call_share=c.get("callShare"),
                skew=dict(
                    status=skew.get("status"),
                    put_iv=skew.get("putIv"),
                    call_iv=skew.get("callIv"),
                    atm_iv=skew.get("atmIv"),
                    risk_reversal=skew.get("riskReversal"),
                    butterfly=skew.get("butterfly"),
                    target_delta=skew.get("targetDelta"),
                ),
            )
        )
    history = _contract_history(artifact.get("history", []))
    trading = latest.get("tradingDate")
    for c in contracts:
        series = [(d, atm) for d, atm, _ in history.get(c["contract"], [])]
        c["atm_change"] = dict(
            d1=_change_against(series, trading, 1) if trading else None,
            w1=_change_against(series, trading, 7) if trading else None,
        )
    daily = metrics.get("daily") or []
    focus = metrics.get("overview") or {}
    cm = metrics.get("constantMaturity") or {}
    series30 = [(d["tradingDate"], d.get("atmIv30d")) for d in daily]
    rr = [(d["tradingDate"], d.get("riskReversal")) for d in daily]
    atm30 = (cm.get("atmIv") or {}).get("value")
    rv20 = proxy.get("rv20", {}).get("value")
    settlement_rv20 = (settlement_rv.get("rv20") or {}).get("value")
    out.update(
        status=latest.get("status") or "unknown",
        trading_date=trading,
        timestamp=stamp,
        age_hours=age,
        sessions_behind=sessions_behind(stamp, now),
        stale=stamp is None
        or sessions_behind(stamp, now) > vcfg["stale_after_sessions"],
        method=artifact.get("methodVersion"),
        contracts=contracts,
        focus=dict(
            contract=focus.get("contract"),
            option_expiry=focus.get("optionExpiry"),
            dte=focus.get("dte"),
            atm_iv=focus.get("atmIv"),
            model_free_iv=focus.get("vixStyleIv"),
            skew=focus.get("skew"),
            quality=focus.get("quality"),
            rule=metrics.get("focusRule"),
        ),
        constant_maturity=dict(
            days=cm.get("days"),
            atm_iv=atm30,
            model_free_iv=(cm.get("vixStyleIv") or {}).get("value"),
        ),
        iv_changes=dict(
            atm30_d1=_change_against(series30, trading, 1)
            if trading and series30
            else None,
            atm30_w1=_change_against(series30, trading, 7)
            if trading and series30
            else None,
            rr_d1=_change_against(rr, trading, 1) if trading and rr else None,
            rr_w1=_change_against(rr, trading, 7) if trading and rr else None,
        ),
        daily=[
            dict(
                date=d["tradingDate"],
                atm30=d.get("atmIv30d"),
                mfiv30=d.get("vixStyle30d"),
                rr=d.get("riskReversal"),
                fly=d.get("butterfly"),
            )
            for d in daily
        ],
        iv_rank=metrics.get("ivRank"),
        vol_of_vol=metrics.get("volOfVol"),
        iv_rv=dict(
            settlement=None
            if atm30 is None or settlement_rv20 is None
            else atm30 - settlement_rv20,
            proxy=None if atm30 is None or rv20 is None else atm30 - rv20,
            note="30-day ATM IV minus 20-session realized volatility; the proxy uses EIA spot, not CL settlements.",
        ),
        conventions=metrics.get("conventions"),
    )
    return out

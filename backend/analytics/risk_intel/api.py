"""JSON API for the Positioning, Volatility & Portfolio Risk screen and its Market Pulse summary.

frontend/server/research/riskIntel.ts runs ``python -m backend.analytics.risk_intel.api <endpoint> '<json params>'`` and relays the one envelope
printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.

Read-only by construction: the options and ibkr DuckDB databases (storage layer, docs/storage.md) are attached READ_ONLY
(risk_intel/readonly.py; no write, no live IBKR request; ``source=live`` only reads the cache the portfolio page last
refreshed). ``db_path`` / ``OPTIONS_DB`` may still name the legacy ``<root>/data/options/options.sqlite3``: it selects
the application root ``<root>`` whose storage databases are read; the SQLite file itself is never opened. There is no order, trade or
position-editing capability anywhere in this package.

Endpoints: overview (source), scenario (source, price, vol, days), signals (compact, for Market Pulse), definitions.
"""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys

from backend.markets.options.rates import rate_provider
from backend.storage import LockTimeout
from . import (
    book as book_mod,
    context,
    dashboard,
    intelligence,
    positioning,
    scenarios,
    volatility,
)
from . import readonly
from backend.common.paths import ROOT

CONFIG = "config/risk_intel.json"
ENDPOINTS = ("overview", "scenario", "signals", "definitions")
SOURCES = ("latest", "live")

ASSUMPTIONS = [
    "Positions are the manual CL/MCL portfolio (Options Flow · Portfolio). Nothing is read from a broker account and no "
    "position is inferred; a position without usable market data is listed as unpriced and excluded from scenario totals.",
    "Options are repriced at each scenario’s futures price, time to expiry and volatility. Futures P/L is "
    "quantity × price change × multiplier.",
    "Price shocks are absolute USD/bbl and parallel across every futures month; real curves rarely move in parallel.",
    "Scenario futures prices may be zero or negative. Futures P/L uses the actual price change. Positive-strike "
    "options use Black-76 at positive prices and discounted intrinsic at zero or below, with zero call value "
    "and no rebound time value. The legacy price_floored flag identifies scenario prices below $0.01/bbl. "
    "The baseline still requires positive Black-76 inputs.",
    "Volatility shocks are absolute vol points applied to each option's own IV (sticky-strike); skew does not move "
    "with price, although in practice call skew tends to rise in rallies and put skew in sell-offs.",
    "Time decay is calendar days to the contract’s last trading cutoff. An option reaching expiry inside the horizon is "
    "worth its intrinsic value at the scenario price; exercise into futures and assignment are not modelled further.",
    "The baseline is the model value at today's inputs, so a zero scenario is exactly zero P/L. The gap between that "
    "model value and the quoted mark is shown per position.",
    "Implied volatility per option: Black-76 IV of the snapshot bid/ask midpoint at the snapshot futures price; else "
    "IBKR's IV for that exact conId; else unpriced.",
    "NYMEX CL options (LO and weeklies) are American-style; Black-76 is European. Early-exercise value is ignored "
    "and a discounted deep in-the-money put can be worth less than immediate exercise.",
    "Multipliers come from IBKR contract metadata (CL 1,000 bbl, MCL 100 bbl) and are applied once. CL-equivalent = "
    "barrels / 1,000, so 1 MCL = 0.1 CL.",
    "Interest rate: the options stack's chain (Federal Reserve H.15 3-month T-bill or the flagged configured fallback); it only discounts "
    "option premiums (NYMEX premium paid up front).",
    "Scenario P/L is a model estimate under these assumptions, not a forecast and not a guaranteed outcome. Liquidity, "
    "gaps, bid/ask, margin and correlation between months are not modelled.",
]


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_config(root=ROOT):
    return json.loads((Path(root) / CONFIG).read_text())


def options_config(root=ROOT):
    return json.loads((Path(root) / "config/options.json").read_text())


def open_readonly(path):
    """Open the portfolio reader for the request's data-loading phase."""
    return readonly.open_readonly(path, require_table="portfolio_positions")


def _number(raw, name, limit, default=0.0):
    value = raw.get(name, default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ApiError(f"{name} must be a number")
    if not math.isfinite(number) or abs(number) > limit:
        raise ApiError(f"{name} must be between -{limit} and {limit}")
    return number


def _source(raw, cfg):
    source = raw.get("source") or cfg["portfolio"].get("default_source", "latest")
    if source not in SOURCES:
        raise ApiError(f"source must be one of: {', '.join(SOURCES)}")
    return source


class Inputs:
    def __init__(self, root, cfg, source, now, db_path=None):
        self.root, self.cfg, self.now = Path(root), cfg, now
        self.options_cfg = options_config(root)
        path = db_path or os.environ.get("OPTIONS_DB") or self.root
        try:
            db = open_readonly(path)
            self.book, self.book_error = None, None
            if db is None:
                self.book_error = "Options database or portfolio table not found. Record positions in Options Flow · Portfolio."
                return
            with db:
                evaluated = book_mod.evaluate(db, self.options_cfg, cfg, source, now)
        except LockTimeout as exc:
            raise ApiError(
                "Portfolio storage is busy. Try again shortly.", 503
            ) from exc
        rates = rate_provider(self.options_cfg["volatility"]["rates"], self.root)
        self.book = book_mod.reprice(evaluated, self.options_cfg, cfg, now, rates)


def _public_book(book):
    if book is None:
        return None
    out = {k: v for k, v in book.items() if k != "now"}
    priced = book_mod.priced(book)
    active = book["totals"]["positions"]
    out["model_totals"] = {}
    for key in ("cl_delta", "cl_gamma", "theta_usd", "vega_usd", "barrel_delta"):
        values = [
            p["model"]["exposure"][key]
            for p in priced
            if p["model"]["exposure"][key] is not None
        ]
        out["model_totals"][key] = sum(values) if values or not active else None
    return out


def overview(root, cfg, raw, now, db_path=None):
    source = _source(raw, cfg)
    inputs = Inputs(root, cfg, source, now, db_path)
    book = inputs.book
    pos = positioning.summary(root, cfg, now.date())
    vol = volatility.summary(root, cfg, now)
    ctx = context.load(root)
    active = book and any(not p["expired"] for p in book["positions"])
    standard = scenarios.standard(book, cfg) if active else None
    intel = (
        intelligence.build(book, standard, pos, vol, ctx, cfg, now)
        if book
        else dict(
            status="unavailable",
            items=[],
            reason=inputs.book_error,
            caveat=intelligence.CAVEAT,
        )
    )
    return dict(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        as_of=now.isoformat(timespec="seconds"),
        read_only=True,
        portfolio=_public_book(book),
        portfolio_error=inputs.book_error,
        has_positions=bool(active),
        scenarios=standard,
        ladder=scenarios.ladder(book, cfg) if active else None,
        matrix=scenarios.matrix(book, cfg) if active else None,
        dashboard=dashboard.build(book, ctx, cfg, now) if book else None,
        intelligence=intel,
        positioning=pos,
        volatility=vol,
        context=dict(
            inventory=_compact_inventory(ctx.get("inventory")),
            supply_demand=_compact_sd(ctx.get("supply_demand")),
            market_structure=_compact_ms(ctx.get("market_structure")),
            gulf=ctx.get("gulf"),
            errors=ctx["errors"],
        ),
        assumptions=ASSUMPTIONS,
        limits=cfg["scenarios"]["custom_limits"],
        caveat=intelligence.CAVEAT,
        documentation="docs/oil-research.md",
    )


def _compact_inventory(inv):
    return inv and dict(
        outcome=inv.get("outcome"),
        explanation=inv.get("explanation"),
        period=inv.get("latest_weekly_period"),
        link=inv.get("link"),
    )


def _compact_sd(sd):
    return sd and dict(
        direction=sd.get("direction"),
        state=sd.get("state"),
        text=sd.get("text"),
        released=(sd.get("release") or {}).get("released"),
        link=sd.get("link"),
    )


def _compact_ms(ms):
    return ms and dict(
        reading=(ms.get("reading") or {}).get("reading"),
        state=(ms.get("reading") or {}).get("state"),
        front=(ms.get("reading") or {}).get("front"),
        date=(ms.get("reading") or {}).get("date"),
        overall=(ms.get("summary") or {}).get("overall"),
        link=ms.get("link"),
    )


def scenario(root, cfg, raw, now, db_path=None):
    limits = cfg["scenarios"]["custom_limits"]
    price = _number(raw, "price", limits["price"])
    vol = _number(raw, "vol", limits["vol"])
    days = _number(raw, "days", limits["days"])
    if days < 0:
        raise ApiError("days must be zero or positive")
    inputs = Inputs(root, cfg, _source(raw, cfg), now, db_path)
    if inputs.book is None:
        raise ApiError(inputs.book_error, 503)
    return dict(
        scenario=dict(
            scenarios.run(inputs.book, price, vol, days), rate=inputs.book["rate"]
        ),
        quality=inputs.book["quality"],
        assumptions=ASSUMPTIONS,
    )


def signals(root, cfg, raw, now, db_path=None):
    """Compact risk context for Market Pulse: exposure headline, worst standard scenario, top notes, positioning, vol."""
    inputs = Inputs(
        root, cfg, cfg["portfolio"].get("default_source", "latest"), now, db_path
    )
    book = inputs.book
    pos = positioning.summary(root, cfg, now.date())
    vol = volatility.summary(
        root, dict(cfg, volatility=dict(cfg["volatility"], gamma=False)), now
    )
    active = book and any(not p["expired"] for p in book["positions"])
    standard = scenarios.standard(book, cfg) if active else None
    # Only the intelligence items reach this response, and without an active position they are always empty
    # (intelligence.build 'no_positions'), so the engine context (Inventory, Supply & Demand and Market Structure,
    # ~10-20 s of recomputation) is loaded only when there is a position to explain.
    intel = (
        intelligence.build(book, standard, pos, vol, context.load(root), cfg, now)
        if active
        else None
    )
    exposure, worst, quality = None, None, None
    if active:
        public = _public_book(book)
        exposure = dict(
            public["model_totals"],
            ibkr=dict(
                cl_delta=book["totals"]["cl_delta"],
                cl_gamma=book["totals"]["cl_gamma"],
                theta_usd=book["totals"]["theta_usd"],
                vega_usd=book["totals"]["vega_usd"],
            ),
            positions=book["totals"]["positions"],
        )
        candidates = [
            s
            for family in ("price", "combined")
            for s in standard[family]
            if s["pnl_usd"] is not None
        ]
        if candidates:
            w = min(candidates, key=lambda s: s["pnl_usd"])
            worst = dict(
                id=w["id"],
                label=w["label"],
                pnl_usd=w["pnl_usd"],
                complete=w["coverage"]["complete"],
            )
        q = book["quality"]
        quality = dict(
            complete=q["complete"],
            exposure_complete=q["exposure_complete"],
            missing=book["totals"]["missing"],
            unpriced=len(q["unpriced"]),
            stale=len(q["stale"]),
            source=book["source"],
            newest=q.get("newest"),
            oldest=q.get("oldest"),
        )
    return dict(
        as_of=now.isoformat(timespec="seconds"),
        link="/risk",
        read_only=True,
        has_positions=bool(active),
        portfolio_error=inputs.book_error,
        exposure=exposure,
        worst_scenario=worst,
        quality=quality,
        notes=[
            dict(
                id=i["id"],
                severity=i["severity"],
                title=i["title"],
                exposure=i["exposure"],
                drivers=[d["text"] for d in i["market"]][:3],
            )
            for i in (intel or {}).get("items", [])
            if i["severity"] in ("high", "medium")
        ][:4],
        positioning=None
        if pos.get("status") != "ok"
        else dict(
            date=pos["date"],
            net=pos["net"],
            change=pos["changes"]["net"]["w1"],
            state=pos["crowding"]["state"],
            text=pos["crowding"]["text"],
            percentile_3y=next(
                (w["value"] for w in pos["percentiles"]["net"] if w["years"] == 3), None
            ),
        ),
        volatility=None
        if vol.get("status") in (None, "unavailable")
        else dict(
            trading_date=vol.get("trading_date"),
            stale=vol.get("stale"),
            atm30=(vol.get("constant_maturity") or {}).get("atm_iv"),
            atm30_w1=((vol.get("iv_changes") or {}).get("atm30_w1") or {}).get("value"),
            risk_reversal=((vol.get("focus") or {}).get("skew") or {}).get(
                "riskReversal"
            ),
            ovx=(vol.get("ovx") or {}).get("value"),
            ovx_date=(vol.get("ovx") or {}).get("date"),
        ),
        caveat=intelligence.CAVEAT,
    )


def definitions(root, cfg, raw, now, db_path=None):
    return dict(
        assumptions=ASSUMPTIONS,
        scenarios=cfg["scenarios"],
        positioning=cfg["positioning"],
        intelligence=cfg["intelligence"],
        units=dict(
            cl_delta="CL-equivalent contracts (1 CL = 1,000 bbl; 1 MCL = 0.1 CL)",
            cl_gamma="CL-equivalent delta change per +1 USD/bbl",
            theta_usd="USD per calendar day",
            vega_usd="USD per +1 implied-volatility point",
            pnl_usd="USD, full revaluation",
        ),
    )


HANDLERS = dict(
    overview=overview, scenario=scenario, signals=signals, definitions=definitions
)


def handle(endpoint, params, root=ROOT, now=None, db_path=None):
    if endpoint not in HANDLERS:
        raise ApiError(f"unknown endpoint: {endpoint}", 404)
    if not isinstance(params, dict):
        raise ApiError("parameters must be a JSON object")
    return HANDLERS[endpoint](
        root, load_config(root), params, now or datetime.now(timezone.utc), db_path
    )


def _clean(value):
    """NaN/inf never reach JSON: they become null (a missing value stays visibly missing)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "overview"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        envelope = dict(ok=True, data=_clean(handle(endpoint, params)))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, default=str))


if __name__ == "__main__":
    main(sys.argv)

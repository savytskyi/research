"""Read-only market context for Scenarios: WTI futures curve, CL options skew, US weekly stocks, STEO, Hormuz transits.

Every source is an existing dashboard output read without writing and without importing other project modules:

- WTI futures: ``futures_daily_bars`` in ibkr.duckdb and CL ``volatility_skew`` / ``analytics_runs`` in options.duckdb
  (storage layer, read-only connections; MI_PRICE_DB only selects the application root, see prices.price_root).
- US stocks / production: data/clean/eia/us_*_weekly.csv (EIA weekly).
- STEO: data/clean/steo/<vintage>-*.json (EIA Short-Term Energy Outlook, series ``wtipuus``).
- Hormuz: PortWatch chokepoint6 daily transits via data/clean/portwatch_global/current.json (sha256 checked).

Each reader returns ``{'error': ...}`` instead of raising, so one missing source never hides the others.
Figures are observations; nothing here forecasts or recommends.
"""

from datetime import date, timedelta
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path

import duckdb

import backend.storage as storage
from backend.storage.path_io import read_dataset_csv

from .prices import WtiBars, price_root

CLEAN = "data/clean"
HORMUZ = "chokepoint6"
EIA_SERIES = {
    "commercial_crude": (
        "us_commercial_crude_stocks_weekly.csv",
        "US commercial crude stocks",
        "mb",
        1000,
    ),
    "cushing": ("cushing_crude_stocks_weekly.csv", "Cushing crude stocks", "mb", 1000),
    "spr": ("us_spr_crude_stocks_weekly.csv", "SPR crude stocks", "mb", 1000),
    "production": (
        "us_crude_production_weekly.csv",
        "US crude production",
        "mb/d",
        1000,
    ),
}


def clean_dir(root):
    return Path(os.environ.get("MI_CLEAN_DIR") or Path(root) / CLEAN)


def _error(e):
    return {"error": str(e) or e.__class__.__name__}


def _days(iso, n):
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


# ------------------------------------------------------------------ WTI futures
def load_bars(root, days=420):
    """CL daily bars (all delivery months) for the last ``days`` calendar days, or None."""
    since = (date.today() - timedelta(days=days)).isoformat()
    return WtiBars.load(price_root(root), since=since)


def _close_on_or_before(dates, closes, day):
    import bisect

    i = bisect.bisect_right(dates, day)
    return (dates[i - 1], closes[i - 1]) if i else (None, None)


def contract_for(bars, day):
    """The CL contract trading on ``day``: earliest delivery month whose last trade date is after it."""
    for month in sorted(bars.contracts):
        symbol, expiry, dates, closes = bars.contracts[month]
        if expiry > day and dates:
            return month
    return None


def change(bars, start, end):
    """Close-to-close change of one contract (the one trading at ``end``) between the last sessions on/before the dates."""
    if bars is None:
        return None
    month = contract_for(bars, end)
    if month is None:
        return None
    symbol, _, dates, closes = bars.contracts[month]
    d0, c0 = _close_on_or_before(dates, closes, start)
    d1, c1 = _close_on_or_before(dates, closes, end)
    if c0 is None or c1 is None or d0 == d1 or not c0:
        return None
    return {
        "contract": symbol,
        "from": d0,
        "to": d1,
        "from_close": c0,
        "to_close": c1,
        "change": round(c1 - c0, 2),
        "pct": round((c1 / c0 - 1) * 100, 2),
    }


def front_series(bars, since):
    """Front-month closes per session (the contract trading that session); ``roll`` marks a contract switch."""
    if bars is None:
        return []
    sessions = sorted(
        {d for _, _, dates, _ in bars.contracts.values() for d in dates if d >= since}
    )
    out, previous = [], None
    for day in sessions:
        for month in sorted(bars.contracts):
            symbol, expiry, dates, closes = bars.contracts[month]
            if expiry <= day:
                continue
            d, c = _close_on_or_before(dates, closes, day)
            if d == day:
                out.append(
                    {
                        "date": day,
                        "close": c,
                        "contract": symbol,
                        "roll": previous is not None and symbol != previous,
                    }
                )
                previous = symbol
            break
    return out


def wti_curve(bars):
    if bars is None:
        return {
            "error": "No CL daily bars available (options database missing or unreadable)"
        }
    session = bars.through
    contracts = []
    for month in sorted(bars.contracts):
        symbol, expiry, dates, closes = bars.contracts[month]
        if expiry <= session or not dates or dates[-1] != session:
            continue
        contracts.append(
            {
                "contract": symbol,
                "delivery_month": month,
                "expiry": expiry,
                "close": closes[-1],
            }
        )
    if not contracts:
        return {"error": f"No contract settled on {session}"}
    front = contracts[0]
    changes = {
        label: change(bars, _days(session, -n), session)
        for label, n in (("1w", 7), ("1m", 30), ("3m", 91))
    }
    by_rank = {i + 1: c["close"] for i, c in enumerate(contracts)}
    spreads = {
        f"m1_m{n}": round(by_rank[1] - by_rank[n], 2)
        for n in (2, 6, 12)
        if n in by_rank
    }
    return {
        "session": session,
        "front": front,
        "contracts": contracts[:18],
        "changes": changes,
        "spreads": spreads,
    }


def reference_contract(curve, horizon_date):
    """The contract still trading on the horizon date, priced at the latest session."""
    if not curve or curve.get("error"):
        return None
    for c in curve["contracts"]:
        if c["expiry"] > horizon_date:
            return {**c, "session": curve["session"]}
    return None


# ------------------------------------------------------------------ CL options skew
def skew(root, symbols):
    """Latest 25-delta risk reversal / ATM IV per contract, and the value about a week earlier."""
    st = storage.for_root(price_root(root))
    if not st.database("options").path.exists():
        return {"error": "Options database not found"}
    try:
        with st.read("options") as db:
            latest = db.execute("""SELECT a.id, a.as_of, a.trading_date FROM analytics_runs a
                                   WHERE a.symbol = 'CL' AND a.status IN ('ok', 'partial')
                                     AND EXISTS (SELECT 1 FROM volatility_skew s WHERE s.analytics_run_id = a.id)
                                   ORDER BY a.as_of DESC LIMIT 1""").fetchone()
            if not latest:
                return {"error": "No skew calculations stored"}
            earlier = db.execute(
                """SELECT a.id, a.as_of, a.trading_date FROM analytics_runs a
                                    WHERE a.symbol = 'CL' AND a.status IN ('ok', 'partial') AND a.trading_date <= ?
                                      AND EXISTS (SELECT 1 FROM volatility_skew s WHERE s.analytics_run_id = a.id)
                                    ORDER BY a.as_of DESC LIMIT 1""",
                [_days(latest[2], -7)],
            ).fetchone()

            def rows(run_id):
                return {
                    r[0]: {
                        "risk_reversal": r[1],
                        "atm_iv": r[2],
                        "put_iv": r[3],
                        "call_iv": r[4],
                        "status": r[5],
                    }
                    for r in db.execute(
                        """SELECT future_local_symbol, risk_reversal, atm_iv, put_iv, call_iv, status
                                               FROM volatility_skew WHERE analytics_run_id = ?""",
                        [run_id],
                    ).fetchall()
                }

            now, before = rows(latest[0]), rows(earlier[0]) if earlier else {}
    except (duckdb.Error, storage.StorageError, storage.LockTimeout) as e:
        return _error(e)
    out = []
    for symbol in symbols:
        if symbol not in now:
            continue
        cur, old = now[symbol], before.get(symbol) or {}
        rr_change = (
            round(cur["risk_reversal"] - old["risk_reversal"], 2)
            if cur["risk_reversal"] is not None and old.get("risk_reversal") is not None
            else None
        )
        out.append(
            {
                "contract": symbol,
                **{
                    k: (round(v, 2) if isinstance(v, float) else v)
                    for k, v in cur.items()
                },
                "rr_change": rr_change,
            }
        )
    return {
        "as_of": latest[1],
        "trading_date": latest[2],
        "compare_date": earlier[2] if earlier else None,
        "contracts": out,
        "note": "25-delta risk reversal = call IV − put IV (vol points); negative means puts are richer.",
    }


# ------------------------------------------------------------------ EIA weekly
def _read_weekly(path):
    rows = read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict("records")
    return sorted(
        (r["period"], float(r["value"]))
        for r in rows
        if r.get("value") not in (None, "")
    )


def _five_year(rows, day):
    """Average of the same week (nearest period within ±3 days) in each of the previous five years."""
    index = dict(rows)
    vals = []
    d = date.fromisoformat(day)
    for k in range(1, 6):
        target = (
            d.replace(year=d.year - k)
            if not (d.month == 2 and d.day == 29)
            else d.replace(year=d.year - k, day=28)
        )
        for off in (0, -1, 1, -2, 2, -3, 3):
            v = index.get((target + timedelta(days=off)).isoformat())
            if v is not None:
                vals.append(v)
                break
    return sum(vals) / len(vals) if len(vals) == 5 else None


def weekly(root, key):
    name, label, unit, divisor = EIA_SERIES[key]
    path = clean_dir(root) / "eia" / name
    try:
        rows = _read_weekly(path)
    except (OSError, ValueError, KeyError) as e:
        return {"label": label, **_error(e)}
    if len(rows) < 5:
        return {"label": label, "error": "Not enough weekly observations"}
    day, value = rows[-1]
    avg5 = _five_year(rows, day)
    scale = lambda v: (
        round(v / divisor, 2 if unit == "mb/d" else 1) if v is not None else None
    )
    return {
        "label": label,
        "unit": unit,
        "period": day,
        "value": scale(value),
        "change_1w": scale(value - rows[-2][1]),
        "change_4w": scale(value - rows[-5][1]),
        "vs_5y": scale(value - avg5) if avg5 is not None else None,
        "avg_5y": scale(avg5),
    }


def inventories(root):
    return {key: weekly(root, key) for key in EIA_SERIES}


# ------------------------------------------------------------------ STEO
def steo(root, horizon_date=None):
    """WTI spot forecast from the latest STEO vintage, and the previous vintage's figure for the same month."""
    directory = clean_dir(root) / "steo"
    try:
        files = sorted(
            p for p in directory.glob("*.json") if p.name[:7].replace("-", "").isdigit()
        )
    except OSError as e:
        return _error(e)
    vintages = {}
    for p in files:
        vintages[p.name[:7]] = (
            p  # last file of a vintage wins (names sort by vintage, then content hash)
        )
    if not vintages:
        return {"error": "No STEO vintages stored"}
    keys = sorted(vintages)

    def series(key):
        doc = json.loads(vintages[key].read_text())
        return doc, {v["period"]: v for v in doc.get("values", {}).get("wtipuus", [])}

    try:
        doc, cur = series(keys[-1])
        prev_doc, prev = series(keys[-2]) if len(keys) > 1 else (None, {})
    except (OSError, ValueError) as e:
        return _error(e)
    month = (horizon_date or date.today().isoformat())[:7]
    forecast = [
        {"period": p, "value": v["value"], "status": v.get("status")}
        for p, v in sorted(cur.items())
        if p >= date.today().isoformat()[:7]
    ][:15]
    at = cur.get(month)
    before = prev.get(month)
    return {
        "vintage": keys[-1],
        "released": doc.get("released"),
        "previous_vintage": prev_doc.get("vintage") if prev_doc else None,
        "month": month,
        "value": at["value"] if at else None,
        "status": at.get("status") if at else None,
        "previous_value": before["value"] if before else None,
        "revision": round(at["value"] - before["value"], 2) if at and before else None,
        "forecast": forecast,
        "label": "EIA STEO WTI spot (monthly average)",
    }


# ------------------------------------------------------------------ Hormuz (PortWatch)
def _portwatch_rows(root):
    clean = clean_dir(root)
    manifest = json.loads((clean / "portwatch_global" / "current.json").read_text())
    entry = manifest["files"]["series"]["chokepoints"][HORMUZ]
    path = (clean.parent.parent / entry["path"]).resolve()
    if not str(path).startswith(str((clean / "portwatch_global").resolve())):
        raise ValueError("Invalid PortWatch path")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("PortWatch integrity check failed")
    rows = list(csv.DictReader(io.StringIO(gzip.decompress(raw).decode())))
    return manifest, rows


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def hormuz(root):
    """Tanker transits through Hormuz (7-day average) against the same week a year earlier."""
    try:
        manifest, rows = _portwatch_rows(root)
    except (OSError, ValueError, KeyError) as e:
        return _error(e)
    rows = [
        r
        for r in rows
        if r.get("observed") == "True" and _num(r.get("n_tanker_7d")) is not None
    ]
    if not rows:
        return {"error": "No observed Hormuz transits"}
    last = rows[-1]
    yoy = _num(last.get("n_tanker_7d_yoy_pct"))
    state = (
        None
        if yoy is None
        else "disrupted"
        if yoy <= -50
        else "below_normal"
        if yoy <= -15
        else "near_normal"
    )
    return {
        "date": last["date"],
        "provisional": last.get("provisional") == "True",
        "tankers_7d": _num(last.get("n_tanker_7d")),
        "tankers_7d_prior_year": _num(last.get("n_tanker_7d_prior_year")),
        "tankers_7d_yoy_pct": yoy,
        "capacity_7d_yoy_pct": _num(last.get("capacity_tanker_7d_yoy_pct")),
        "state": state,
        "label": "PortWatch Hormuz AIS-visible tanker transits (vessel count, 7-day average)",
        "units": "tanker vessels per day",
        "note": (
            "A count of vessels in PortWatch's tanker category (all tanker types, not only crude) whose AIS "
            "track crosses the strait. It is not a volume of crude oil, and transits made with AIS switched "
            "off are not counted, so it can understate traffic."
        ),
        # state classifies the AIS count only. physical_flow is what it can say about actual crude flows: unknown
        # whatever the count. A low count is compatible with AIS-dark transits; a near-normal count shows visible
        # shipping activity, not crude volumes, so it cannot confirm normalization without volume / export evidence.
        "physical_flow": None if state is None else "unknown",
        "state_rule": (
            "AIS vessel count vs the same 7 days a year earlier: ≤ −50% very low, ≤ −15% below normal, "
            "otherwise near normal. The count does not establish crude flows: a low count may be AIS-dark "
            "transits and a near-normal count shows visible shipping activity, not volumes, so physical "
            "flow is shown as unknown / insufficient evidence."
        ),
        "attribution": manifest.get("attribution"),
    }


# ------------------------------------------------------------------ bundle
def context(root, horizon_date=None, bars=None):
    bars = bars if bars is not None else load_bars(root)
    curve = wti_curve(bars)
    ref = reference_contract(curve, horizon_date) if horizon_date else None
    symbols = [
        s
        for s in (
            (curve.get("front") or {}).get("contract"),
            (ref or {}).get("contract"),
        )
        if s
    ]
    return {
        "wti": curve,
        "reference": ref,
        "skew": skew(root, list(dict.fromkeys(symbols)))
        if symbols
        else {"error": "No futures contracts"},
        "inventories": inventories(root),
        "steo": steo(root, horizon_date),
        "hormuz": hormuz(root),
    }

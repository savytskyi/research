"""Multi-day gamma / open-interest heatmap: snapshot time x strike of one CL futures contract.

Options Flow -> Gamma -> panel 10. X = every full-chain snapshot run over the last N CME sessions, at its actual
capture time (no column is invented for a missing snapshot); Y = the listed strikes of the column's own future.
Every value is computed with the gamma engine's formulas (formulas.py): per option |Γ|·OI·mult·F²·0.01 (USD of
delta notional per 1% move) or |Γ|·OI·mult_option/mult_future (futures contracts of delta per +1 USD/bbl), with
the option's own underlying price F of that snapshot. Signed = calls − puts is the Signed GEX proxy (scenario A,
dealers long calls / short puts): a convention, never observed dealer positioning.

Cache. One full run is ~10k observations; re-aggregating 60 runs per request would take a minute. Each run is
reduced once (one INSERT ... SELECT, ~0.5 s) to one row per (future, option expiry, strike) holding each side's OI
and its exposure PER OPTION (gamma_trace_strikes / gamma_trace_futures, module 'gamma_trace'). From that, exposure = OI × per-option exposure in
either unit, OI changes are matched contract by contract (one contract per expiry, strike and right), and the
gamma change splits exactly into OI-driven and repricing parts as in oi_changes.py. A run re-catalogued after the
calculation, or a different method version / move, recomputes (gamma_store.cached_runs).

Contracts. A column holds options on ONE future only. 'front' takes, per snapshot, the nearest-ranked future with
gamma in that run (the dashboard's default focus); a change of contract is a roll: the column is marked, and
nothing (gamma change, OI change, price line) is differenced or drawn across it.

Open interest is exchange-reported once per session (IBKR tick 101, prior session). Each column carries its OI
session (``oi_trading_date``); OI change is measured against the latest earlier column of the same contract with
an EARLIER OI session, and a column repeating the previous column's OI session is flagged ``oi_new = False``: its
OI is not a new intraday change.
"""

from datetime import date, datetime, timedelta
import math

from backend.markets.pricing import cme_calendar

from ..expiration import MONTHLY_CLASS, futures_last_trade
from ..store import dump, now_iso
from ..values import oi_trading_date, reference_price
from . import expected_move
from . import comparison
from . import formulas as f
from . import oi_changes as oc
from . import gamma_store as store
from .gamma import contract_ranks
from .session import derived, read_ibkr
from .snapshots import utc_timestamp

# Stored identifiers of the schema v14 cache (analytics_runs.module, method version, gamma_trace_* tables): kept as
# they are until the DuckDB migration renames them.
MODULE = "gamma_trace"
METHOD_VERSION = "gamma-trace-2"
DAY_CHOICES = (1, 5, 10, 20)
UNITS = dict(
    usd_1pct="USD of delta notional per 1% move of the option's own underlying future (|Γ|·OI·mult·F²·0.01)",
    futures_1usd="futures contracts of delta per +1 USD/bbl move of the option's own underlying future "
    "(|Γ|·OI·option multiplier / futures multiplier)",
    open_interest="option contracts (exchange-reported, prior session)",
)
SOURCE_CODES = {"model": 1, "bid_ask_mean": 2}
SOURCE_NAMES = {1: "IBKR model", 2: "bid/ask mean"}
DISTANCE_BANDS = ((0, 2), (2, 5), (5, 10), (10, None))
DEFINITIONS = dict(
    gross="call + put gamma exposure; every option counts positively: where gamma sits, no positioning claim",
    signed_proxy=(
        "calls − puts (Signed GEX proxy, scenario A: dealers long calls, short puts). OI has no side: "
        "an ASSUMPTION, not observed dealer gamma"
    ),
    oi_change=(
        "current − base OI of the SAME option contract; base = the latest earlier snapshot of the same future "
        "whose OI session is earlier. Contracts without a base are not counted"
    ),
    oi_new=(
        "false when the previous snapshot of the same future carries the same exchange OI session: OI is "
        "published once per session, so the column shows no new positioning"
    ),
    gamma_change="gross exposure change on qualified option contracts present in both captures of the same future",
    attribution=(
        "Comparable gross change splits into OI = (OI now − OI base)·x now and repricing = "
        "OI base·(x now − x base). Observed totals and excluded contracts are reported separately."
    ),
    implied_move=(
        "±1 standard deviation to the expiry: F·σ_ATM·√T, σ_ATM = OTM smile interpolated at K = F "
        "(as the volatility panels), T = ACT/365 to the series last trading cutoff. A lognormal-free approximation "
        "of the options-implied range, not a forecast"
    ),
    largest_oi=(
        "strike with the most call (put) open interest; ties go to the lower strike. A concentration of "
        "contracts, not support or resistance, and it does not show who is long"
    ),
)


# Cache ---------------------------------------------------------------------------------------
def cache_config(settings):
    return dict(move=settings.move)


def _rows_sql(run_id, symbol, move):
    rows, params = store.snapshot_rows_sql(run_id, symbol)
    # USD per quoted price unit: multiplier / priceMagnifier (formulas.py); gamma is already in the quote unit.
    x_usd = f"ABS(r.gamma) * r.multiplier / r.price_magnifier * r.future_price * r.future_price * {float(move)!r}"
    x_fut = "ABS(r.gamma) * r.multiplier * 1.0 / NULLIF(fm.multiplier, 0)"
    src = "CASE r.gamma_source WHEN 'model' THEN 1 WHEN 'bid_ask_mean' THEN 2 END"
    side = lambda right, expr: f"MAX(CASE WHEN r.\"right\" = '{right}' THEN {expr} END)"  # noqa: E731
    strikes = (
        f"SELECT r.future_con_id, r.expiry_id, r.strike, "
        f"MAX(CAST(r.\"right\" = 'C' AS INTEGER)) + 2 * MAX(CAST(r.\"right\" = 'P' AS INTEGER)), "
        f"{side('C', 'r.open_interest')}, {side('P', 'r.open_interest')}, "
        f"{side('C', x_usd)}, {side('P', x_usd)}, {side('C', x_fut)}, {side('P', x_fut)}, "
        f"{side('C', 'r.iv')}, {side('P', 'r.iv')}, {side('C', src)}, {side('P', src)} "
        f"FROM ({rows}) r LEFT JOIN futures_contracts fm ON fm.con_id = r.future_con_id "
        f"GROUP BY r.future_con_id, r.expiry_id, r.strike"
    )
    futures = (
        f"SELECT r.future_con_id, AVG(r.future_price), MIN(r.captured_at), MAX(r.captured_at), COUNT(*), "
        f"COUNT(r.open_interest), COUNT(r.gamma), "
        f"COUNT(ABS(r.gamma) * r.open_interest * r.multiplier * r.future_price) "
        f"FROM ({rows}) r GROUP BY r.future_con_id"
    )
    return strikes, futures, params


def _store(con, symbol, run, settings):
    strikes, futures, params = _rows_sql(run["run_id"], symbol, settings.move)
    analytics_id = con.execute(
        "INSERT INTO analytics_runs(module, symbol, snapshot_run_id, calculated_at, as_of, trading_date, status, "
        "method_version, config, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (
            MODULE,
            symbol,
            run["run_id"],
            now_iso(),
            run["captured_at"],
            run["trading_date"],
            "ok",
            METHOD_VERSION,
            dump(cache_config(settings)),
            dump(dict(scope=run["scope"])),
        ),
    ).fetchone()[0]
    con.execute(
        f"INSERT INTO gamma_trace_strikes(analytics_run_id, future_con_id, expiry_id, strike, sides, "
        f"call_oi, put_oi, call_x_usd, put_x_usd, call_x_fut, put_x_fut, call_iv, put_iv, call_src, put_src) "
        f"SELECT {int(analytics_id)}, * FROM ({strikes})",
        params,
    )
    con.execute(
        f"INSERT INTO gamma_trace_futures(analytics_run_id, snapshot_run_id, future_con_id, future_price, "
        f"first_captured_at, last_captured_at, contracts, with_oi, with_gamma, with_exposure) "
        f"SELECT {int(analytics_id)}, {int(run['run_id'])}, * FROM ({futures})",
        params,
    )
    return analytics_id


def materialize(db, symbol, run, settings):
    """Reduce one snapshot run (all futures, usable expiries) to the heatmap cache (a derived write, session.derived;
    the reduction is SQL inside the database); returns the analytics run id."""
    with derived(db) as con:
        return _store(con, symbol, run, settings)


def ensure_cached(db, symbol, runs, settings):
    """{snapshot run id: analytics run id}, computing the missing ones (one derived write per batch of runs)."""
    config = cache_config(settings)
    cached = store.cached_runs(
        db,
        [r["run_id"] for r in runs],
        settings,
        module=MODULE,
        method_version=METHOD_VERSION,
        config=config,
    )
    missing = [r for r in runs if r["run_id"] not in cached]
    for i in range(0, len(missing), store.BATCH):
        with derived(db) as con:
            for run in missing[i : i + store.BATCH]:
                cached[run["run_id"]] = _store(con, symbol, run, settings)
    return cached


# Sessions ------------------------------------------------------------------------------------
def sessions_back(anchor, days):
    """The last ``days`` CME sessions up to ``anchor`` (YYYY-MM-DD), oldest first, plus the weekday exchange
    holidays between them (closed all day or abbreviated without settlement) so the axis can show them."""
    day, out = date.fromisoformat(str(anchor)[:10]), []
    while sum(1 for x in out if x["session"]) < days:
        holiday = cme_calendar.holiday(day)
        if day.weekday() < 5:
            out.append(
                dict(
                    trading_date=day.isoformat(),
                    session=holiday is None,
                    holiday=holiday,
                )
            )
        day -= timedelta(days=1)
    return out[::-1]


# Helpers -------------------------------------------------------------------------------------
def _sig(value, digits=6):
    if value is None or value == 0 or not math.isfinite(value):
        return value
    return round(value, digits - 1 - int(math.floor(math.log10(abs(value)))))


def _add(a, b):
    return b if a is None else a if b is None else a + b


def _best(by_strike, field):
    """Strike with the largest positive ``field``; ties go to the lower strike."""
    best = None
    for strike in sorted(by_strike):
        value = by_strike[strike].get(field)
        if value and value > 0 and (best is None or value > best[1]):
            best = (strike, value)
    return best


def _instant(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


class _Column:
    """One snapshot of one future: the cache rows plus derived per-strike sums in the chosen unit."""

    def __init__(self, run, head, rows, unit, expiries):
        self.run, self.head, self.rows = (
            run,
            head,
            rows,
        )  # rows: {(expiry_id, strike): row}
        self.x = f"_x_{'usd' if unit == 'usd_1pct' else 'fut'}"
        self.by_strike = {}
        for (expiry_id, strike), r in rows.items():
            s = self.by_strike.setdefault(
                strike, dict(call_oi=None, put_oi=None, call=None, put=None, mask=0)
            )
            for side in ("call", "put"):
                oi, x = r[f"{side}_oi"], r[f"{side}{self.x}"]
                s[f"{side}_oi"] = _add(s[f"{side}_oi"], oi)
                s[side] = _add(
                    s[side], oi * x if oi is not None and x is not None else None
                )
            if (r["call_oi"] or 0) > 0 or (r["put_oi"] or 0) > 0:
                s["mask"] |= 1 << expiries[expiry_id]

    def totals(self):
        call = put = None
        call_oi = put_oi = None
        for s in self.by_strike.values():
            call, put = _add(call, s["call"]), _add(put, s["put"])
            call_oi, put_oi = _add(call_oi, s["call_oi"]), _add(put_oi, s["put_oi"])
        gross = _add(call, put)
        return dict(
            call=call,
            put=put,
            gross=gross,
            signed_proxy=(call or 0) - (put or 0) if gross is not None else None,
            call_oi=call_oi,
            put_oi=put_oi,
        )


def _oi_change(now, base):
    """Matched OI changes by strike and excluded current OI."""
    matched = comparison.pairs(
        now.contract_rows, base.contract_rows, now.head["last_captured_at"]
    )
    included, excluded = comparison.qualified(matched, "open_interest")
    out = {}
    for a, b in included:
        i = 0 if a["right"] == "C" else 1
        pair = out.setdefault(a["strike"], [None, None])
        pair[i] = _add(pair[i], a["open_interest"] - b["open_interest"])
    no_base = sum(
        a["open_interest"]
        for a, b, _ in matched
        if a is not None
        and a["open_interest"] is not None
        and (b is None or b["open_interest"] is None)
    )
    return out, no_base, dict(compared=len(included), excluded=excluded)


def attribution(now, base):
    """Split comparable gross exposure change and account for excluded observations."""
    matched = comparison.pairs(
        now.contract_rows, base.contract_rows, now.head["last_captured_at"]
    )
    observed = dict(current=now.totals()["gross"], base=base.totals()["gross"])
    totals = dict(oi=None, repricing=None, total=None)
    by_strike, excluded = {}, {}
    compared = 0
    for a, b, reason in matched:
        if reason is None:
            reason = comparison.field_issue(a, b, "open_interest")
        if reason is None:
            reason, parts = oc.gamma_change(a, b, now.unit, now.move)
            if reason == "ok":
                compared += 1
                for field, part in (
                    ("oi", "gex_change_oi"),
                    ("repricing", "gex_change_reprice"),
                    ("total", "gex_change"),
                ):
                    totals[field] = _add(totals[field], parts[part])
                strike = a["strike"]
                by_strike[strike] = _add(by_strike.get(strike), parts["gex_change"])
                continue
        detail = excluded.setdefault(reason, dict(contracts=0, current=None, base=None))
        detail["contracts"] += 1
        for side, row in (("current", a), ("base", b)):
            if row:
                detail[side] = _add(detail[side], oc.gex(row, now.unit, now.move))
    error = totals["total"] - totals["oi"] - totals["repricing"] if compared else None
    return by_strike, dict(
        {k: _sig(v) for k, v in totals.items()},
        observed={k: _sig(v) for k, v in observed.items()},
        coverage=dict(compared=compared, excluded=excluded),
        identity_error=_sig(error),
    )


def implied_move(column, expiry_id, cutoff, atm_band):
    """±1σ to ``expiry`` at the column's price from that expiry's OTM smile at K = F."""
    price = column.head["future_price"]
    rows = sorted((k[1], r) for k, r in column.rows.items() if k[0] == expiry_id)
    if price is None or not rows:
        return None
    smile = [
        (strike, f.smile_point(strike, price, r["call_iv"], r["put_iv"], atm_band)[0])
        for strike, r in rows
    ]
    atm = f.interpolate_at([p for p in smile if p[1] is not None], price)
    at = _instant(column.head["first_captured_at"])
    years = (cutoff - at).total_seconds() / (365 * 86400)
    move = expected_move.implied_move(price, atm, years)
    if move is None:
        return None
    return dict(
        expiry_id=expiry_id,
        atm_iv=_sig(atm),
        days_to_expiry=_sig(years * 365),
        move=_sig(move),
        upper=_sig(price + move),
        lower=_sig(price - move),
    )


# Query ---------------------------------------------------------------------------------------
def heatmap(
    db,
    symbol,
    *,
    settings,
    atm_band,
    schedule=None,
    future_con_id=None,
    expiry_id=None,
    iv_expiry_id=None,
    end=None,
    days=5,
    range_pct=20.0,
    strike_min=None,
    strike_max=None,
    unit="usd_1pct",
    scope="full",
    windows_on=None,
):
    """Heatmap columns, strike layers and per-snapshot metrics. ``future_con_id`` None = front (rolling)."""
    if unit not in UNITS or unit == "open_interest":
        raise ValueError(f"unknown unit {unit!r}")
    if expiry_id is not None and future_con_id is None:
        raise ValueError("an option expiry belongs to one contract: pass future_con_id")
    futures_filter = [future_con_id] if future_con_id is not None else None
    latest = next(
        (
            r
            for r in store.snapshot_runs(db, symbol, end=end, futures=futures_filter)
            if store.in_scope(r, scope)
        ),
        None,
    )
    result = dict(
        symbol=symbol,
        mode="contract" if future_con_id else "front",
        unit=unit,
        units=UNITS,
        definitions=DEFINITIONS,
        method_version=METHOD_VERSION,
        days=days,
    )
    if latest is None:
        return dict(
            result,
            status="no_data",
            reason="no full-chain snapshot of the selection",
            sessions=[],
            columns=[],
            strikes=[],
            layers={},
            expiries=[],
        )
    anchor = str(end or latest["trading_date"])
    sessions = sessions_back(anchor, days)
    start = sessions[0]["trading_date"]
    lookback = (date.fromisoformat(start) - timedelta(days=10)).isoformat()
    runs = [
        r
        for r in reversed(
            store.snapshot_runs(
                db, symbol, start=lookback, end=anchor, futures=futures_filter
            )
        )
        if store.in_scope(r, scope)
    ]
    first_visible = next(
        (i for i, r in enumerate(runs) if r["trading_date"] >= start), len(runs)
    )
    runs = runs[
        max(0, first_visible - 3) :
    ]  # bases for the first visible columns (gamma change, OI change)
    meta = {
        r["id"]: dict(r)
        for r in db.execute(
            f"SELECT id, started_at, finished_at, oi_trading_date FROM option_snapshot_runs WHERE id IN "
            f"({','.join('?' * len(runs)) or 'NULL'})",
            [r["run_id"] for r in runs],
        )
    }
    cached = ensure_cached(db, symbol, runs, settings)
    ids = list(cached.values())
    heads = {}
    for row in db.execute(
        f"SELECT * FROM gamma_trace_futures WHERE analytics_run_id IN ({','.join('?' * len(ids)) or 'NULL'})",
        ids,
    ):
        heads.setdefault(row["analytics_run_id"], {})[row["future_con_id"]] = dict(row)
    known = store.known_futures(db, symbol)
    names = {x["con_id"]: x["local_symbol"] for x in known}
    picks = []  # (run, analytics id, con id, rank)
    for run in runs:
        aid = cached[run["run_id"]]
        ranks = contract_ranks(known, run["trading_date"])
        held = heads.get(aid, {})
        if future_con_id is not None:
            con = future_con_id if future_con_id in held else None
        else:
            live = [
                c
                for c, h in held.items()
                if h["with_exposure"] and ranks.get(c) is not None
            ]
            con = min(live, key=lambda c: ranks[c]) if live else None
        if con is not None:
            picks.append((run, aid, con, ranks.get(con)))
    if not any(p[0]["trading_date"] >= start for p in picks):
        return dict(
            result,
            status="no_data",
            reason="no snapshot of the selection in the range",
            sessions=_sessions(sessions, [], windows_on),
            columns=[],
            strikes=[],
            layers={},
            expiries=[],
        )

    where = " OR ".join("(analytics_run_id = ? AND future_con_id = ?)" for _ in picks)
    params = [v for p in picks for v in (p[1], p[2])]
    if expiry_id is not None:
        where, params = f"({where}) AND expiry_id = ?", params + [expiry_id]
    rows_by = {}
    for row in db.execute(f"SELECT * FROM gamma_trace_strikes WHERE {where}", params):
        rows_by.setdefault((row["analytics_run_id"], row["future_con_id"]), {})[
            (row["expiry_id"], row["strike"])
        ] = dict(row)
    expiry_ids = sorted({k[0] for rows in rows_by.values() for k in rows})
    expiry_meta = {
        r["id"]: dict(r)
        for r in db.execute(
            f"SELECT e.id, e.expiry, e.trading_class, f.local_symbol AS contract FROM option_expiries e "
            f"JOIN futures_contracts f ON f.con_id = e.underlying_con_id WHERE e.id IN ({','.join('?' * len(expiry_ids)) or 'NULL'}) "
            f"ORDER BY e.expiry, e.trading_class",
            expiry_ids,
        )
    }
    ordered = list(expiry_meta)
    index = {e: i for i, e in enumerate(ordered)}
    cutoffs = {
        e: futures_last_trade(symbol, m["trading_class"], m["expiry"])
        for e, m in expiry_meta.items()
    }

    columns = []
    for run, aid, con, rank in picks:
        col = _Column(run, heads[aid][con], rows_by.get((aid, con), {}), unit, index)
        col.contract_rows = store.snapshot_rows(
            db,
            run["run_id"],
            symbol,
            futures=[con],
            expiry_ids=[expiry_id] if expiry_id is not None else None,
        )
        col.unit, col.move = unit, settings.move
        col.expiry_cutoffs = cutoffs
        col.contract, col.con, col.rank = names.get(con, str(con)), con, rank
        m = meta[run["run_id"]]
        col.oi_session = m["oi_trading_date"] or oi_trading_date(run["trading_date"])
        col.started_at, col.finished_at = m["started_at"], m["finished_at"]
        columns.append(col)

    out_columns, visible = [], [c for c in columns if c.run["trading_date"] >= start]
    for col in visible:
        i = columns.index(col)
        prev = columns[i - 1] if i else None
        same = prev is not None and prev.con == col.con
        oi_base = next(
            (
                b
                for b in reversed(columns[:i])
                if b.con == col.con and b.oi_session < col.oi_session
            ),
            None,
        )
        col.prev, col.oi_base = (prev if same else None), oi_base
        col.roll = prev is not None and not same
        col.oi_new = not same or prev.oi_session < col.oi_session
        col.oi_by_strike, col.no_base_oi, col.oi_comparison_coverage = (
            _oi_change(col, oi_base) if oi_base and col.oi_new else ({}, None, None)
        )
        col.gross_by_strike, col.change = (
            attribution(col, col.prev) if col.prev else ({}, None)
        )
    reference = visible[-1].head["future_price"]
    if strike_min is None and strike_max is None and reference:
        strike_min, strike_max = (
            reference * (1 - range_pct / 100),
            reference * (1 + range_pct / 100),
        )
    all_strikes = sorted({k for c in visible for k in c.by_strike})
    strikes = [
        k
        for k in all_strikes
        if (strike_min is None or k >= strike_min)
        and (strike_max is None or k <= strike_max)
    ]

    layers = {
        name: []
        for name in (
            "call",
            "put",
            "call_oi",
            "put_oi",
            "call_oi_change",
            "put_oi_change",
            "gross_change",
            "expiries",
        )
    }
    for k in strikes:
        line = {name: [] for name in layers}
        for c in visible:
            s = c.by_strike.get(k)
            line["call"].append(_sig(s["call"]) if s else None)
            line["put"].append(_sig(s["put"]) if s else None)
            line["call_oi"].append(s["call_oi"] if s else None)
            line["put_oi"].append(s["put_oi"] if s else None)
            change = c.oi_by_strike.get(k)
            line["call_oi_change"].append(change[0] if change else None)
            line["put_oi_change"].append(change[1] if change else None)
            line["gross_change"].append(_sig(c.gross_by_strike.get(k)))
            line["expiries"].append(s["mask"] if s else 0)
        for name in layers:
            layers[name].append(line[name])

    for c in visible:
        out_columns.append(
            _column_out(c, expiry_id, iv_expiry_id, expiry_meta, atm_band)
        )
    return dict(
        result,
        status="ok",
        reason=None,
        reference_price=_sig(reference),
        strike_range=dict(
            min=_sig(strike_min),
            max=_sig(strike_max),
            range_pct=range_pct,
            listed_in_range=len(strikes),
            listed_total=len(all_strikes),
        ),
        sessions=_sessions(sessions, out_columns, windows_on),
        columns=out_columns,
        strikes=strikes,
        layers=layers,
        expiries=[
            dict(
                index=i,
                expiry_id=e,
                option_expiry=expiry_meta[e]["expiry"],
                trading_class=expiry_meta[e]["trading_class"],
                contract=expiry_meta[e]["contract"],
            )
            for i, e in enumerate(ordered)
        ],
    )


def _sessions(sessions, columns, windows_on):
    out = []
    for s in sessions:
        expected = windows_on(s["trading_date"]) if windows_on and s["session"] else []
        out.append(
            dict(
                s,
                columns=[
                    i
                    for i, c in enumerate(columns)
                    if c["trading_date"] == s["trading_date"]
                ],
                expected_windows=expected,
            )
        )
    known = {s["trading_date"] for s in sessions}
    for i, c in enumerate(
        columns
    ):  # a snapshot dated outside the CME calendar (e.g. a holiday run) still shows
        if c["trading_date"] not in known:
            known.add(c["trading_date"])
            out.append(
                dict(
                    trading_date=c["trading_date"],
                    session=False,
                    holiday=cme_calendar.holiday(date.fromisoformat(c["trading_date"])),
                    columns=[
                        j
                        for j, x in enumerate(columns)
                        if x["trading_date"] == c["trading_date"]
                    ],
                    expected_windows=[],
                )
            )
    return sorted(out, key=lambda s: s["trading_date"])


def _column_out(c, expiry_id, iv_expiry_id, expiry_meta, atm_band):
    h, price = c.head, c.head["future_price"]
    totals = c.totals()
    bands = []
    for lo, hi in DISTANCE_BANDS:
        value = None
        for k, s in c.by_strike.items():
            gross = _add(s["call"], s["put"])
            if gross is None or not price:
                continue
            d = abs(k / price - 1) * 100
            if (d > lo or lo == 0) and (
                hi is None or d <= hi
            ):  # |d| <= 2, 2 < |d| <= 5, ..., > 10 (as share_within_*)
                value = _add(value, gross)
        bands.append(
            dict(
                low_pct=lo,
                high_pct=hi,
                value=_sig(value),
                share=_sig(value / totals["gross"])
                if value is not None and totals["gross"]
                else None,
            )
        )
    gross_by = {
        k: dict(
            gross=_add(s["call"], s["put"]), call_oi=s["call_oi"], put_oi=s["put_oi"]
        )
        for k, s in c.by_strike.items()
    }

    def level(field):
        best = _best(gross_by, field)
        if best is None:
            return None
        return dict(
            strike=best[0],
            value=_sig(best[1]),
            distance=_sig(best[0] - price) if price else None,
            distance_pct=_sig((best[0] / price - 1) * 100) if price else None,
        )

    # 1σ: the selected expiry, else the requested one, else the contract's nearest live LO monthly, else nearest live.
    at = _instant(h["first_captured_at"])
    live = [
        e
        for e in expiry_meta
        if expiry_meta[e]["contract"] == c.contract
        and c.expiry_cutoffs[e] is not None
        and c.expiry_cutoffs[e] > at
        and any(k[0] == e for k in c.rows)
    ]
    choice = (
        expiry_id
        if expiry_id in live
        else iv_expiry_id
        if iv_expiry_id in live
        else next(
            (e for e in live if expiry_meta[e]["trading_class"] == MONTHLY_CLASS["CL"]),
            live[0] if live else None,
        )
    )
    move = (
        implied_move(c, choice, c.expiry_cutoffs[choice], atm_band)
        if choice is not None
        else None
    )
    prev, oi_base = c.prev, c.oi_base
    return dict(
        run_id=c.run["run_id"],
        trading_date=c.run["trading_date"],
        started_at=c.started_at,
        finished_at=c.finished_at,
        first_captured_at=h["first_captured_at"],
        last_captured_at=h["last_captured_at"],
        contract=c.contract,
        future_con_id=c.con,
        contract_rank=c.rank,
        future_price=_sig(price),
        roll=c.roll,
        oi_trading_date=c.oi_session,
        oi_new=c.oi_new,
        oi_base=dict(
            run_id=oi_base.run["run_id"],
            oi_trading_date=oi_base.oi_session,
            captured_at=oi_base.head["last_captured_at"],
        )
        if oi_base
        else None,
        no_base_oi=c.no_base_oi,
        oi_comparison_coverage=c.oi_comparison_coverage,
        previous=dict(
            run_id=prev.run["run_id"], captured_at=prev.head["last_captured_at"]
        )
        if prev
        else None,
        coverage=dict(
            contracts=h["contracts"],
            with_oi=h["with_oi"],
            with_gamma=h["with_gamma"],
            with_exposure=h["with_exposure"],
            oi_coverage=_sig(h["with_oi"] / h["contracts"]) if h["contracts"] else None,
            gamma_coverage=_sig(h["with_gamma"] / h["contracts"])
            if h["contracts"]
            else None,
            exposure_coverage=_sig(h["with_exposure"] / h["contracts"])
            if h["contracts"]
            else None,
        ),
        gamma_sources=sorted(
            {
                SOURCE_NAMES[r[f"{s}_src"]]
                for r in c.rows.values()
                for s in ("call", "put")
                if r[f"{s}_src"] in SOURCE_NAMES
            }
        ),
        totals={k: _sig(v) for k, v in totals.items()},
        distance_bands=bands,
        levels=dict(
            largest_call_oi=level("call_oi"),
            largest_put_oi=level("put_oi"),
            largest_gross=level("gross"),
        ),
        change=c.change,
        implied_move=move,
        implied_move_expiry=dict(
            option_expiry=expiry_meta[choice]["expiry"],
            trading_class=expiry_meta[choice]["trading_class"],
        )
        if choice is not None
        else None,
    )


def price_quotes(db, picks):
    """{(run id, future con id): [[captured_at, price], ...]}: the future's own quotes captured during the run
    (values.reference_price: midpoint, else last, mark, close). Nothing between runs is filled in."""
    if not picks:
        return {}
    where = " OR ".join("(run_id = ? AND future_con_id = ?)" for _ in picks)
    out = {}
    for row in db.execute(
        f"SELECT run_id, future_con_id, captured_at, bid, ask, last, mark_price, close "
        f"FROM option_underlying_quotes WHERE {where} ORDER BY captured_at",
        [v for p in picks for v in p],
    ):
        price, _ = reference_price(dict(row))
        if price is not None:
            out.setdefault((row["run_id"], row["future_con_id"]), []).append(
                [utc_timestamp(row["captured_at"]), price]
            )
    return out


def session_ranges(db, pairs):
    """{(con id, session date): {high, low, close}} of the futures' full-Globex-session TRADES daily bars
    (futures_daily_bars, IBKR historical bars): where the price traded between snapshots, without drawing a path."""
    if not pairs:
        return {}
    where = " OR ".join("(con_id = ? AND session_date = ?)" for _ in pairs)
    with read_ibkr(
        db
    ) as con:  # futures bars live in ibkr.duckdb (options/storage_map.py)
        return {
            (r["con_id"], r["session_date"]): dict(
                high=r["high"], low=r["low"], close=r["close"]
            )
            for r in con.execute(
                f"SELECT con_id, session_date, high, low, close FROM futures_daily_bars "
                f"WHERE what_to_show = 'TRADES' AND use_rth = 0 AND ({where})",
                [v for p in pairs for v in p],
            )
        }

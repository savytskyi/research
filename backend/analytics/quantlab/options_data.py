"""Read verified CL capture editions and exact-delivery outcomes without materializing caches."""

import json
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from math import isfinite
from statistics import median

import numpy as np

from backend import storage
from backend.markets.instruments import FUTURES
from backend.markets.options import duck
from backend.markets.options.analytics import (
    black76,
    comparison,
    expected_move,
    gamma,
    gamma_profile,
)
from backend.markets.options.analytics.chain_analytics import (
    MAX_ATM_DISTANCE,
    MAX_IV,
    POLICY,
)
from backend.markets.options.analytics.gamma_history import expiry_kind
from backend.markets.options.analytics.gamma_store import run_scope, snapshot_rows
from backend.markets.options.expiration import row_last_trade
from backend.markets.options.rates import FixedRate, growth_factor
from backend.markets.options.store import PUBLISHED_RUN_SQL
from backend.markets.options.volatility.calculator import atm_volatility
from backend.markets.options.volatility.pipeline import SECONDS_PER_YEAR, parse_time
from backend.markets.options.volatility.quotes import OptionQuote, filter_chain
from backend.markets.pricing import bar_editions, contract_editions
from backend.markets.pricing import cme_calendar as cme
from backend.markets.pricing.clprices_ibkr import sessions

HORIZONS = (1, 3, 5)
EXPIRIES = ("monthly", "weekly")
SETTINGS = gamma_profile.ProfileSettings(range_pct=10.0, min_hours_to_expiry=4)
RATE = FixedRate(0.04, "study assumption").rate(None, None)
DAY = timedelta(days=1)
MIN_COVERAGE = 0.90
EXPOSURE_COMPARISON_VERSION = 3
EXPOSURE_FIELDS = ("signed_gex_proxy", "vanna", "charm")
RV_WINDOW = 20


def opening(day):
    return datetime.combine(
        date.fromisoformat(day) - DAY, time(cme.SESSION_ROLLOVER_HOUR), cme.NEW_YORK
    )


def shortened(day):
    name = cme.holiday(day)
    return name is not None and name not in cme.FULL_CLOSURE


def capture_runs(db, days, start, end):
    cutoff = bar_editions.day_cutoff(end)
    rows = db.execute(
        f"""SELECT id, trading_date, started_at, finished_at, status, market_data_type,
                  config, contracts_requested, contracts_qualified, oi_trading_date,
                  selected_futures
           FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND symbol='CL' AND trading_date BETWEEN ? AND ?
             AND TRY_CAST(finished_at AS TIMESTAMPTZ) < ?
           ORDER BY TRY_CAST(finished_at AS TIMESTAMPTZ) DESC NULLS LAST, id DESC""",
        [start, end, cutoff],
    ).fetchall()
    completed, full, selected = [], [], {}
    counts = Counter(row["status"] for row in rows)
    for row in rows:
        if row["status"] not in ("ok", "partial"):
            continue
        day = row["trading_date"]
        completed.append(day)
        if not run_scope(row)["full_chain"]:
            continue
        full.append(day)
        i = bisect_right(days, day)
        started, finished = (
            parse_time(row["started_at"]),
            parse_time(row["finished_at"]),
        )
        if (
            i == 0
            or days[i - 1] != day
            or not started
            or not finished
            or not started <= finished < opening(days[i])
            or cme.trading_date(started) != date.fromisoformat(day)
            or row["market_data_type"] != 1
        ):
            continue
        selected.setdefault(day, (dict(row), i))
    usable_runs, usable_sessions = db.execute(
        f"""SELECT COUNT(DISTINCT e.run_id), COUNT(DISTINCT e.trading_date)
           FROM option_expiry_snapshots e JOIN option_snapshot_runs r ON r.id=e.run_id
           WHERE {PUBLISHED_RUN_SQL} AND e.symbol='CL' AND e.usable=1 AND e.trading_date BETWEEN ? AND ?
             AND TRY_CAST(r.finished_at AS TIMESTAMPTZ) < ?""",
        [start, end, cutoff],
    ).fetchone()
    coverage = dict(
        runs=sum(counts.values()),
        usable_runs=usable_runs,
        usable_sessions=usable_sessions,
        status_counts=dict(counts),
        completed_runs=len(completed),
        completed_sessions=len(set(completed)),
        first=min(completed, default=None),
        last=max(completed, default=None),
        full_runs=len(full),
        full_sessions=len(set(full)),
        selected_sessions=len(selected),
        selected_dates=sorted(selected),
    )
    return selected, coverage


def live_row(row, start, finish):
    tick, captured, underlying = (
        parse_time(row[key])
        for key in ("last_tick_at", "captured_at", "underlying_captured_at")
    )
    return (
        tick is not None
        and captured is not None
        and underlying is not None
        and start <= tick <= captured <= finish
        and (captured - tick).total_seconds() <= POLICY.max_quote_age_seconds
        and (finish - captured).total_seconds() <= 45 * 60
        and start <= underlying <= finish
        and abs((underlying - captured).total_seconds()) <= 30
        and row["observed_future"] == row["future_con_id"] == row["quoted_future"]
        and row["market_data_type"] == row["underlying_feed"] == 1
        and row["underlying_price_source"] in ("midpoint", "last", "mark_price")
        and row["multiplier"] == row["future_multiplier"] == FUTURES["CL"].multiplier
        and black76.positive_finite(row["future_price"])
    )


def chain_features(rows, run, spot):
    qualified = []
    finish = parse_time(run["finished_at"])
    expiry_at = row_last_trade(rows[0], "CL")
    live = [
        r
        for r in rows
        if expiry_at is not None
        and r["verified"]
        and parse_time(r["captured_at"]) < expiry_at
        and abs(r["future_price"] / spot - 1) <= 0.01
    ]
    quote_as_of = max((parse_time(r["captured_at"]) for r in live), default=finish)
    live = [
        r
        for r in live
        if (quote_as_of - parse_time(r["last_tick_at"])).total_seconds()
        <= POLICY.max_quote_age_seconds
    ]
    quote_rows = [
        OptionQuote(
            r["strike"],
            r["right"],
            r["bid"],
            r["ask"],
            quote_time=parse_time(r["last_tick_at"]),
            market_data_type=1,
        )
        for r in live
    ]
    clean = filter_chain(quote_rows, POLICY, quote_as_of)
    years = (
        (expiry_at - quote_as_of).total_seconds() / SECONDS_PER_YEAR
        if expiry_at
        else 0.0
    )
    atm = atm_volatility(
        spot,
        years,
        growth_factor(SETTINGS.discounting, RATE.rate, years),
        [r for r in clean.rows if 100 * abs(r.strike / spot - 1) <= MAX_ATM_DISTANCE],
    )
    pair = expected_move.nearest_pair(clean.rows, spot)
    iv = (
        atm.volatility / 100
        if atm.volatility and atm.volatility <= 100 * MAX_IV
        else None
    )
    oi_day = run["oi_trading_date"]
    oi_current = (
        oi_day
        == cme.previous_session(date.fromisoformat(run["trading_date"])).isoformat()
    )
    measured = (
        [
            gamma.measure(r)
            for r in live
            if gamma_profile.valid_open_interest(r["open_interest"])
            and r["gamma"] is not None
            and r["gamma"] >= 0
        ]
        if oi_current
        else []
    )
    strikes, flip, exposure = [], None, {}
    if len(measured) >= MIN_COVERAGE * len(rows):
        strikes = gamma.strike_profile(measured, spot)
        model = gamma_profile.prepare(
            [r for r in measured if r["iv"] is not None and 1e-4 <= r["iv"] <= MAX_IV],
            SETTINGS,
            RATE,
        )
        if len(model.rows) >= MIN_COVERAGE * len(rows):
            profile = gamma_profile.future_profile(
                model, rows[0]["future_con_id"], spot, measured, SETTINGS
            )
            flip = profile["primary_signed_gex_zero_level"]
            qualified = profile["signed_gex_zero_levels"]
            prices = np.array([r["future_price"] for r in model.rows])
            delta = black76.delta_array(
                prices,
                model.strike,
                model.years,
                model.iv,
                model.is_call,
                model.discount,
            )
            vanna, charm = black76.delta_sensitivities_array(
                prices,
                model.strike,
                model.years,
                model.iv,
                delta,
                model.discount,
                RATE.rate,
            )
            scale = np.where(model.is_call, 1, -1) * model.oi
            for r, v, c in zip(
                model.rows, vanna * scale / 100, charm * scale / 365, strict=True
            ):
                exposure[r["option_con_id"]] = dict(r, vanna=float(v), charm=float(c))
    return dict(
        iv=iv,
        straddle=pair.call + pair.put
        if pair and abs(pair.strike / spot - 1) <= 0.01
        else None,
        strikes=[
            [s["strike"], s["gross_gamma_exposure"]]
            for s in strikes
            if s["gross_gamma_exposure"] is not None
        ],
        flip=round(flip["x"], 2) if flip else None,
        crossings=len(qualified),
        exposure=exposure,
        oi_current=oi_current,
        observed_legs=len(rows),
        gamma_legs=len(measured),
    )


def read_chains(db, selected, identities):
    result = {}
    for day, (run, _) in sorted(selected.items()):
        tracked = json.loads(run["selected_futures"])
        if not tracked:
            continue
        future = min(tracked, key=lambda f: (f["last_trade_date"], f["con_id"]))
        cid = future["con_id"]
        started, finished = (
            parse_time(run["started_at"]),
            parse_time(run["finished_at"]),
        )
        edition = bar_editions.known(identities.get(cid, ()), finished, inclusive=False)
        terms = None
        if edition is not None and edition[1] is not None:
            available_at, contract = edition
            terms = dict(contract, available_at=available_at.isoformat())
        rows = snapshot_rows(
            db, run["id"], "CL", futures=[cid], lineage=True, frozen_terms=True
        )
        expiry_rows = defaultdict(list)
        for r in rows:
            kind = expiry_kind(r["trading_class"])
            if kind is not None:
                if terms is not None:
                    r.update(
                        future=terms["local_symbol"],
                        future_expiry=terms["expiration_date"],
                        future_multiplier=terms["multiplier"],
                    )
                r["verified"] = terms is not None and live_row(r, started, finished)
                expiry_rows[(r["option_expiry"], r["trading_class"])].append(r)
        result[day] = (future, terms, expiry_rows)
    return result


def read_bars(db, first, end):
    result = defaultdict(dict)
    for (cid, day), versions in bar_editions.read(
        db, "CL", first=first, last=end
    ).items():
        result[cid][day] = versions
    return result


def select_bar(versions, cutoff):
    edition = bar_editions.known(versions, cutoff, inclusive=False)
    if edition is not None:
        known, op, hi, lo, close = edition
        if (
            all(value is not None and isfinite(value) for value in (op, hi, lo, close))
            and lo <= min(op, close) <= max(op, close) <= hi
        ):
            return [op, hi, lo, close, known.isoformat()]
    return None


def realized_baseline(days, i, bars, cutoff):
    """Last fully available window, permitting at most three sessions of publication lag."""
    for stop in range(i - 1, max(RV_WINDOW - 1, i - 5), -1):
        window = [
            select_bar(bars.get(day, ()), cutoff)
            for day in days[stop - RV_WINDOW : stop + 1]
        ]
        if any(bar is not None and bar[3] <= 0 for bar in window) or any(
            bar is not None and bar[0] <= 0 for bar in window[1:]
        ):
            return None
        if all(window):
            changes = np.diff(np.log([bar[3] for bar in window]))
            intraday = np.log([bar[3] / bar[0] for bar in window[1:]])
            # Match entry at the open: one intraday variance plus later close-to-close variances.
            return dict(
                intraday=float(np.mean(intraday**2)),
                daily=float(np.mean(changes**2)),
                momentum=float(sum(changes[-5:])),
                first=days[stop - RV_WINDOW],
                last=days[stop],
            )
    return None


def load(root, start, end):
    dbs = storage.for_root(root)
    options, ibkr = dbs.database("options"), dbs.database("ibkr")
    first = str(date.fromisoformat(start) - 60 * DAY)
    days = sessions(first, str(date.fromisoformat(end) + 10 * DAY))
    if not options.path.exists():
        return dict(coverage={}, records=[])
    identities, bars = {}, {}
    if ibkr.path.exists():
        spec = FUTURES["CL"]
        with ibkr.read() as connection:
            identities = contract_editions.read(
                duck.Connection(connection),
                "CL",
                dict(
                    symbol="CL",
                    exchange=spec.exchange,
                    currency=spec.currency,
                    multiplier=spec.multiplier,
                ),
                require_last_trade=True,
            )
            bars = read_bars(connection, first, end)
    with options.read() as connection:
        db = duck.Connection(connection)
        selected, coverage = capture_runs(db, days, start, end)
        chains = read_chains(db, selected, identities)
    records, cached, previous = [], {}, {}
    evaluation_cutoff = bar_editions.day_cutoff(end)
    for day, (run, i) in sorted(selected.items()):
        if day not in chains:
            continue
        future, terms, expiries = chains[day]
        cid = future["con_id"]
        contract_bars = bars.get(cid, {})
        expiry_day = date.fromisoformat(terms["expiration_date"]) if terms else None
        resolved = {}
        for (expiry, trading_class), rows in sorted(expiries.items()):
            verified = [r["future_price"] for r in rows if r["verified"]]
            if not verified or row_last_trade(rows[0], "CL") is None:
                continue
            spot = median(verified)
            resolved[(expiry, trading_class)] = (spot, chain_features(rows, run, spot))
        cached.clear()
        history = (
            realized_baseline(days, i, contract_bars, parse_time(run["finished_at"]))
            if terms
            else None
        )
        for h in HORIZONS:
            window = days[i : i + h]
            if len(window) != h:
                continue
            last = date.fromisoformat(window[-1])
            editions = [
                [
                    row
                    for row in contract_bars.get(day, ())
                    if row[0] < evaluation_cutoff
                ]
                for day in window
            ]
            selected_bars = [
                select_bar(versions, evaluation_cutoff) for versions in editions
            ]
            missing_bars = [d for d, bar in zip(window, selected_bars) if bar is None]
            reason = None
            if window[-1] > end:
                reason = "after_study_end"
            elif expiry_day is None:
                reason = "unverified_futures_contract_terms"
            elif last >= expiry_day:
                reason = "delivery_ends_in_window"
            elif any(shortened(date.fromisoformat(d) - DAY) for d in window):
                reason = "abbreviated_holiday"
            elif missing_bars:
                reason = (
                    "unavailable_exact_delivery_bars"
                    if all(editions)
                    else "missing_exact_delivery_bars"
                )
            for family in EXPIRIES:
                eligible = next(
                    (
                        (expiry, cls)
                        for expiry, cls in sorted(expiries)
                        if (cls == "LO") == (family == "monthly")
                        and expiry > last.strftime("%Y%m%d")
                    ),
                    None,
                )
                common = dict(
                    session=day,
                    i=i,
                    entry=window[0],
                    last=window[-1],
                    horizon=h,
                    expiry_family=family,
                    run_id=run["id"],
                    cutoff=run["finished_at"],
                    oi_day=run["oi_trading_date"],
                    future=cid,
                    contract=(terms or future)["local_symbol"],
                    future_terms=(
                        dict(
                            available_at=terms["available_at"],
                            multiplier=terms["multiplier"],
                            last_trade_date=terms["expiration_date"],
                        )
                        if terms
                        else None
                    ),
                    expiry=eligible[0] if eligible else None,
                    series=eligible[1] if eligible else None,
                    bars=selected_bars if reason is None else None,
                    bar_editions=[
                        [[at.isoformat(), *values] for at, *values in versions]
                        for versions in editions
                    ]
                    if reason
                    in (
                        None,
                        "unavailable_exact_delivery_bars",
                        "missing_exact_delivery_bars",
                    )
                    else None,
                    missing_bars=missing_bars,
                    window_exclusion=reason,
                    rv=history,
                )
                if eligible not in resolved:
                    if (
                        reason is None
                        and eligible is not None
                        and not any(
                            r["multiplier"] == terms["multiplier"]
                            for r in expiries[eligible]
                        )
                    ):
                        common.update(
                            bars=None,
                            bar_editions=None,
                            window_exclusion="unverified_option_contract_terms",
                        )
                    records.append(common)
                    continue
                spot, features = resolved[eligible]
                if eligible not in cached:
                    prior = previous.get((cid, eligible))
                    cached[eligible] = exposure_change(
                        prior, i, features["exposure"], run["finished_at"]
                    )
                records.append(
                    dict(
                        common,
                        spot=spot,
                        option_last_trade_at=row_last_trade(
                            {
                                "option_expiry": eligible[0],
                                "trading_class": eligible[1],
                            },
                            "CL",
                        ).isoformat(),
                        changes=cached[eligible][0],
                        comparison_coverage=cached[eligible][1],
                        **{k: v for k, v in features.items() if k != "exposure"},
                    )
                )
        previous = {
            (cid, key): (i, features["exposure"])
            for key, (_, features) in resolved.items()
        }
    return dict(
        coverage=coverage,
        records=records,
        exposure_comparison_version=EXPOSURE_COMPARISON_VERSION,
    )


def exposure_change(prior, i, current, captured_at):
    if not prior or prior[0] != i - 1:
        return None, dict(compared=0, excluded={"no_adjacent_capture": len(current)})
    earlier = prior[1]
    included, excluded = comparison.qualified(
        comparison.pairs(current.values(), earlier.values(), captured_at),
        "signed_gex_proxy",
    )
    exclusions = Counter(excluded)
    values = []
    for now, base in included:
        issue = comparison.field_issue(now, base, "iv")
        if (
            issue is None
            and not np.isfinite(
                [now[k] for k in EXPOSURE_FIELDS] + [base[k] for k in EXPOSURE_FIELDS]
            ).all()
        ):
            issue = "nonfinite_exposure"
        if issue:
            exclusions[issue] += 1
        else:
            values.append([now[k] - base[k] for k in EXPOSURE_FIELDS])
    coverage = dict(compared=len(values), excluded=dict(exclusions))
    if not values or len(values) < MIN_COVERAGE * max(len(earlier), len(current)):
        return None, coverage
    return np.sum(values, axis=0).tolist(), coverage

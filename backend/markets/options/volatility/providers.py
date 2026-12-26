"""Provider boundaries for daily volatility observations."""

import json
from collections import defaultdict
from datetime import UTC, datetime, time

from backend.common.data_providers import require
from backend.markets.equities.providers import Unavailable, Window
from backend.markets.options.expiration import futures_last_trade
from backend.markets.options.store import CAPTURE_TERMS_SQL, PUBLISHED_RUN_SQL
from backend.markets.options.values import number

from . import metrics
from .observations import VolatilityObservation, VolatilitySeries
from .sessions import DAY


def ohlc_index(target, provider, method, reference, bars, start, end, collected):
    series = VolatilitySeries(
        target.underlying,
        provider,
        "volatility_index",
        method,
        reference,
        target.tenor_days,
    )
    for bar in bars:
        day = bar.start_at.date()
        if start <= day <= end and (bounds := target.sessions.bounds(day)):
            yield VolatilityObservation(
                series,
                day,
                collected,
                bar.close / 100,
                bar.open / 100,
                bar.high / 100,
                bar.low / 100,
                bounds[1],
                collected,
            )


def listed_index(root, feed, target, start, end, now, provider):
    require("cboe", root)
    item = target.item
    if feed is None or item is None or provider not in item.references:
        raise Unavailable(f"{provider} index history is unavailable")
    ref = item.references[provider]
    window = Window(start, end + DAY)
    if provider == "ibkr" and (end - start).days > 365:
        try:
            bars = feed.history(item, ref, window, now, duration="5 Y")
        except Unavailable as error:
            if "duration" not in str(error).casefold() or feed.blocked:
                raise
            bars = feed.history(item, ref, window, now, duration="1 Y")
    else:
        bars = feed.fetch(item, ref, next(feed.series(item, "1d")), window, now)
    return list(
        ohlc_index(
            target, provider, "cboe_published_index", ref.value, bars, start, end, now
        )
    )


def deribit_index(client, target, start, end, now):
    def epoch(day):
        return int(datetime.combine(day, time(), UTC).timestamp()) * 1000

    series = VolatilitySeries(
        target.underlying,
        "deribit",
        "volatility_index",
        "deribit_dvol_index",
        f"{target.underlying.id}-DVOL",
        30,
    )
    first, cursor = epoch(start), epoch(end + DAY) - 1
    bars = {}
    while cursor >= first:
        payload = client.get(
            "get_volatility_index_data",
            currency=target.underlying.id,
            resolution="1D",
            start_timestamp=first,
            end_timestamp=cursor,
        )
        for stamp, opening, high, low, close in payload["data"]:
            at = datetime.fromtimestamp(stamp / 1000, UTC)
            if not start <= at.date() <= end or at + DAY > now:
                continue
            bars[at.date()] = VolatilityObservation(
                series,
                at.date(),
                now,
                float(close) / 100,
                float(opening) / 100,
                float(high) / 100,
                float(low) / 100,
                at + DAY,
                now,
            )
        next_cursor = payload.get("continuation")
        if next_cursor is None:
            break
        if not first <= next_cursor < cursor:
            raise Unavailable("Deribit DVOL history pagination did not advance")
        cursor = next_cursor
    return list(bars.values())


def interpolated(
    target,
    points,
    *,
    day,
    observed,
    available,
    collected,
    method,
    reference,
    provenance,
):
    if target.sessions.bounds(day) is None:
        return []
    rows = []
    for tenor in (30, 45, 60):
        outcome = metrics.constant_maturity(points, tenor, min_dte=7)
        if outcome["value"] is None:
            continue
        series = VolatilitySeries(
            target.underlying, "ibkr", "implied", method, reference, tenor
        )
        rows.append(
            VolatilityObservation(
                series,
                day,
                available,
                outcome["value"],
                observed_at=observed,
                collected_at=collected,
                provenance=json.dumps(
                    {**provenance, "interpolation_days": outcome["legs"]},
                    sort_keys=True,
                ),
            )
        )
    return rows


def archived_futures(history, target, start, end, now):
    """Reuse the existing commodity-options calculations and their snapshot identities."""
    db = history.db
    if not db.path.exists():
        return []
    with db.read() as con:
        records = con.execute(
            f"""
            SELECT a.id, CAST(a.trading_date AS DATE), CAST(a.as_of AS TIMESTAMPTZ),
                   CAST(a.calculated_at AS TIMESTAMPTZ), a.method_version, a.snapshot_run_id,
                   p.dte, p.atm_volatility, p.future_con_id, p.option_expiry, p.option_trading_class,
                   CAST(p.expires_at AS TIMESTAMPTZ), CAST(p.as_of AS TIMESTAMPTZ)
            FROM analytics_runs a JOIN volatility_points p ON p.analytics_run_id = a.id
            JOIN option_snapshot_runs r ON r.id = a.snapshot_run_id
            WHERE {PUBLISHED_RUN_SQL} AND r.status IN ('ok','partial') AND a.module = 'volatility' AND a.symbol = ? AND a.status IN ('ok', 'partial')
                AND CAST(a.trading_date AS DATE) BETWEEN ? AND ?
                AND TRY_CAST(a.calculated_at AS TIMESTAMPTZ) <= ?
                AND TRY_CAST(a.as_of AS TIMESTAMPTZ) <= TRY_CAST(a.calculated_at AS TIMESTAMPTZ)
                AND TRY_CAST(p.as_of AS TIMESTAMPTZ) <= TRY_CAST(a.calculated_at AS TIMESTAMPTZ)
                AND isfinite(p.atm_volatility) AND p.quality = 'good' AND p.atm_volatility > 0
            ORDER BY a.calculated_at, a.id, p.dte
            """,
            [target.underlying.id, start, end, now],
        ).fetchall()
    runs = defaultdict(list)
    for run_id, *point in records:
        cutoff = futures_last_trade(target.underlying.id, point[9], point[8])
        if (
            cutoff is not None
            and point[10] == cutoff
            and point[11] is not None
            and point[11] < cutoff
        ):
            runs[run_id].append(point)
    result = []
    latest = {}
    for run_id, points in runs.items():
        key = (points[0][0], points[0][3])
        observed, calculated = points[0][1:3]
        if (
            observed is not None
            and calculated is not None
            and (key not in latest or (observed, calculated) > latest[key][0])
        ):
            latest[key] = (observed, calculated), run_id, points
    for _, run_id, points in latest.values():
        day, observed, calculated, version, snapshot_id, *_ = points[0]
        if observed is None or calculated is None:
            continue
        result.extend(
            interpolated(
                target,
                [(point[5], point[6] / 100) for point in points],
                day=day,
                observed=observed,
                available=now,
                collected=now,
                method=f"black76_atm_total_variance:{version}",
                reference=f"{target.underlying.id}:options_archive",
                provenance=dict(
                    run_id=run_id,
                    snapshot_run=snapshot_id,
                    contracts=[dict(con_id=p[7], expiration=p[8]) for p in points],
                ),
            )
        )
    if target.underlying.id == "CL":
        covered = {
            row.session_date
            for row in result
            if row.series.tenor_days == target.tenor_days
        }
        missing = set(target.sessions.dates(start, end)) - covered
        if missing:
            result.extend(archived_cl_quotes(db, target, sorted(missing), now))
    return result


def archived_cl_quotes(db, target, sessions, now):
    """Reuse paired live bid/ask IV and the linked futures quote from retained CL snapshots."""
    with db.read() as con:
        records = con.execute(
            f"""
            SELECT r.id, CAST(r.trading_date AS DATE), CAST(r.finished_at AS TIMESTAMPTZ),
                   c.expiry, c.trading_class, c.underlying_con_id, c.strike,
                   CAST(o.captured_at AS TIMESTAMPTZ), u.id, (u.bid + u.ask) / 2,
                   c.right, c.con_id, o.bid, o.ask, o.bid_iv, o.ask_iv
            FROM option_snapshot_runs r JOIN option_observations o ON o.run_id = r.id
            JOIN option_contracts c ON c.id = o.option_contract_id
            {CAPTURE_TERMS_SQL}
            JOIN option_underlying_quotes u ON u.id = o.underlying_quote_id
                AND u.run_id = r.id AND u.future_con_id = c.underlying_con_id
                AND u.future_con_id = o.underlying_con_id
            WHERE {PUBLISHED_RUN_SQL} AND r.symbol = 'CL' AND CAST(r.trading_date AS DATE) IN (SELECT unnest(?))
                AND r.status IN ('ok', 'partial')
                AND TRY_CAST(r.finished_at AS TIMESTAMPTZ) <= ?
                AND TRY_CAST(o.captured_at AS TIMESTAMPTZ) <= TRY_CAST(r.finished_at AS TIMESTAMPTZ)
                AND o.market_data_type = 1 AND u.market_data_type = 1
                AND u.bid > 0 AND u.ask >= u.bid
                AND c.symbol = 'CL' AND json_extract_string(t.details, '$.option_exchange') = ?
                AND TRY_CAST(json_extract_string(t.details, '$.option_multiplier') AS DOUBLE) = ?
                AND json_extract_string(t.details, '$.currency') = 'USD'
                AND o.status != 'failed' AND isfinite(u.bid) AND isfinite(u.ask)
                AND TRY_CAST(o.last_tick_at AS TIMESTAMPTZ) BETWEEN TRY_CAST(r.started_at AS TIMESTAMPTZ) AND TRY_CAST(o.captured_at AS TIMESTAMPTZ)
                AND TRY_CAST(o.captured_at AS TIMESTAMPTZ) - TRY_CAST(o.last_tick_at AS TIMESTAMPTZ) <= INTERVAL '10 minutes'
                AND TRY_CAST(u.captured_at AS TIMESTAMPTZ) BETWEEN TRY_CAST(r.started_at AS TIMESTAMPTZ) AND TRY_CAST(r.finished_at AS TIMESTAMPTZ)
                AND abs(epoch(TRY_CAST(u.captured_at AS TIMESTAMPTZ) - TRY_CAST(o.captured_at AS TIMESTAMPTZ))) <= 30
                AND abs(c.strike / ((u.bid + u.ask) / 2) - 1) <= 0.03
            ORDER BY CAST(r.finished_at AS TIMESTAMPTZ) DESC, r.id DESC,
                     c.expiry, c.strike, CAST(o.captured_at AS TIMESTAMPTZ) DESC
            """,
            [sessions, now, target.spec["exchange"], target.spec["multiplier"]],
        ).fetchall()

    pairs = defaultdict(dict)
    for *key, right, con_id, bid, ask, bid_iv, ask_iv in records:
        vol = live_option_iv(
            dict(
                marketDataType=1,
                bid=bid,
                ask=ask,
                bidGreeks={"impliedVol": bid_iv},
                askGreeks={"impliedVol": ask_iv},
            )
        )
        if vol is not None:
            pairs[tuple(key)][right] = (con_id, vol)
    runs = defaultdict(lambda: defaultdict(dict))
    for (
        run_id,
        day,
        finished,
        expiry,
        series,
        delivery,
        strike,
        observed,
        _,
        mark,
    ), pair in pairs.items():
        if (
            pair.keys() != {"C", "P"}
            or observed > finished
            or not target.sessions.captures(day, observed)
        ):
            continue
        cutoff = futures_last_trade("CL", series, expiry)
        if cutoff is None or observed >= cutoff:
            continue
        dte = (cutoff - observed).total_seconds() / DAY.total_seconds()
        if dte < 7:
            continue
        gap = abs(strike / mark - 1)
        expiries = runs[(run_id, day, finished)][expiry]
        key = (delivery, series)
        if key not in expiries or gap < expiries[key][0]:
            calls, puts = pair["C"], pair["P"]
            expiries[key] = (
                gap,
                dte,
                (calls[1] + puts[1]) / 2,
                observed,
                {
                    "expiry": expiry,
                    "delivery": delivery,
                    "trading_class": series,
                    "options": [calls[0], puts[0]],
                    "strike": strike,
                    "underlying_mid": mark,
                    "captured_at": observed.isoformat(),
                    "dte": dte,
                },
            )

    result, current = [], set()
    for (run_id, day, finished), expiries in runs.items():
        if day in current:
            continue
        # A given expiry must resolve to one underlying delivery and trading class.
        legs = [
            next(iter(choices.values()))
            for choices in expiries.values()
            if len(choices) == 1
        ]
        if not legs:
            continue
        values = interpolated(
            target,
            [(leg[1], leg[2]) for leg in legs],
            day=day,
            observed=max(leg[3] for leg in legs),
            available=now,
            collected=now,
            method="ibkr_fop_archive_near_atm_bid_ask_iv_total_variance_v1",
            reference="CL:options_snapshot",
            provenance=dict(
                snapshot_run=run_id,
                snapshot_finished_at=finished.isoformat(),
                legs=[leg[4] for leg in legs],
            ),
        )
        if any(row.series.tenor_days == target.tenor_days for row in values):
            result.extend(values)
            current.add(day)
    return result


def option_dte(option, now, spec):
    expires = futures_last_trade(spec["symbol"], option.trading_class, option.expiry)
    return (expires - now).total_seconds() / 86400 if expires else None


def live_mid(raw):
    bid, ask = raw.get("bid"), raw.get("ask")
    if (
        raw.get("marketDataType") != 1
        or number(bid) is None
        or number(ask) is None
        or not 0 < bid <= ask
    ):
        return None
    return (ask + bid) / 2


def live_option_iv(raw):
    # Both sides must be live, priced, and reasonably tight. Use the vendor model
    # computations on the bid and ask, with a separate methodology from Black-76.
    midpoint = live_mid(raw)
    if midpoint is None or (raw["ask"] - raw["bid"]) / midpoint > 0.3:
        return None
    bid = (raw.get("bidGreeks") or {}).get("impliedVol")
    ask = (raw.get("askGreeks") or {}).get("impliedVol")
    if bid is None or ask is None or not 0 < bid <= ask < 5:
        return None
    return (bid + ask) / 2

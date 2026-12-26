"""Read BTC/ETH option research from captured observations."""

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
from time import time

import backend.storage as storage
from backend.markets.options.analytics.formulas import change
from backend.markets.options.volatility.metrics import realized_volatility
from .deribit import ASSETS
from .option_metrics import DAY, atm30, curve, model_greeks, positioning
from .store import existing

PREFIX = "deribit_option_"
PREVIOUS_DAY = timedelta(days=1)


def query(con, sql, args=()):
    cursor = con.execute(sql, args)
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def chain_at(con, asset, settlement, captured):
    return query(
        con,
        f"""
        SELECT c.*, i.strike, i.expiry, i.side, i.style, i.quote, i.counter, i.settlement,
               i.contract_size, i.tick_size, i.min_amount, i.listed_at
        FROM {PREFIX}chain c JOIN {PREFIX}instruments i USING (symbol)
        WHERE c.captured = ? AND i.asset = ? AND i.settlement = ? ORDER BY i.expiry, i.strike, i.side
    """,
        [captured, asset, settlement],
    )


def volatility_history(con, asset, settlement, now):
    # Latest observation per completed UTC day, and today's latest observation. The RV window
    # only includes closes already known at that observation.
    records = con.execute(
        f"""
        SELECT captured, iv30 FROM {PREFIX}atm WHERE asset = ? AND settlement = ? AND captured > ?
        QUALIFY row_number() OVER (PARTITION BY floor(captured / ?) ORDER BY captured DESC) = 1
        ORDER BY captured
    """,
        [asset, settlement, now - 120 * DAY, DAY],
    ).fetchall()
    closes = con.execute(
        f"SELECT day, close FROM {PREFIX}spot_daily WHERE asset = ? AND day >= ? ORDER BY day",
        [
            asset,
            datetime.fromtimestamp(now / 1000, timezone.utc).date()
            - timedelta(days=151),
        ],
    ).fetchall()
    result = []
    for captured, iv in records:
        as_of = datetime.fromtimestamp(captured / 1000, timezone.utc).date()
        rv = realized(closes, as_of)
        result.append(dict(time=captured, iv=iv, rv=rv))
    return result, realized(
        closes, datetime.fromtimestamp(now / 1000, timezone.utc).date()
    )


def realized(closes, as_of):
    return realized_volatility(
        closes,
        30,
        as_of=as_of,
        trading_days=365,
        previous=lambda day: day - PREVIOUS_DAY,
    )["value"]


def trades_at(con, asset, settlement, end, hours):
    start = end - hours * 3_600_000
    scope = f"""
        WITH tape AS (
            SELECT * FROM {PREFIX}trades
            WHERE asset = ? AND currency = ? AND event >= ? AND event < ?
        ), rates AS (
            SELECT captured, quote_usd FROM {PREFIX}runs
            WHERE asset = ? AND settlement = 'USDC' AND captured >= ? AND captured < ?
        ), converted AS (
            SELECT t.*, t.amount * t.index_price AS native_notional,
                CASE WHEN t.currency <> 'USDC' THEN 1.0
                     WHEN t.event - r.captured <= 900000 THEN r.quote_usd END AS index_usd
            FROM tape t ASOF LEFT JOIN rates r ON t.event >= r.captured
        )
    """
    params = [asset, settlement, start, end, asset, start - 900_000, end]
    fields = """event, id, symbol, side, amount, contracts, price, iv, block_id, combo_id,
        native_notional, native_notional * index_usd AS notional,
        amount * price * CASE WHEN currency = 'USDC' THEN 1 ELSE index_price END AS premium"""
    flow = query(
        con,
        scope
        + """SELECT event // 900000 * 900000 AS time, side, count(*) AS trades,
        sum(native_notional) AS notional FROM converted GROUP BY 1, 2 ORDER BY 1, 2""",
        params,
    )
    trades = query(
        con,
        scope
        + f"SELECT {fields} FROM converted ORDER BY event DESC, id DESC LIMIT 100",
        params,
    )
    large = query(
        con,
        scope
        + f"SELECT {fields} FROM converted ORDER BY native_notional DESC NULLS LAST, event DESC, id DESC LIMIT 30",
        params,
    )
    latest = con.execute(
        f"SELECT max(event) FROM {PREFIX}trades WHERE asset = ? AND currency = ?",
        [asset, settlement],
    ).fetchone()[0]
    return dict(
        flow=flow, trades=trades, large=large, start=start, end=end, latest=latest
    )


def research(root, asset, style, captured=None, trade_day=None, hours=24, view="all"):
    settlement = asset if style == "inverse" else "USDC"
    db = storage.for_root(
        root, overrides={"lock_timeout": 3, "read_idle_seconds": 0}
    ).database("deribit")
    now = int(time() * 1000)
    output = dict(
        asset=asset,
        settlement=settlement,
        available=[],
        chain=[],
        expiries=[],
        history=[],
        tape=dict(flow=[], trades=[], large=[], start=None, end=None, latest=None),
    )
    with existing(db) as con:
        if con is None:
            return output
        if view in ("all", "trades"):
            end = (
                now
                if trade_day is None
                else (trade_day + PREVIOUS_DAY - date(1970, 1, 1)).days * DAY
            )
            output["tape"] = trades_at(
                con, asset, settlement, end, hours if trade_day is None else 24
            )
            if view == "trades":
                return output
        if view in ("all", "volatility"):
            output["history"], output["rv30"] = volatility_history(
                con, asset, settlement, now
            )
        runs = query(
            con,
            f"""
            SELECT * FROM {PREFIX}runs WHERE asset = ? AND settlement = ?
            QUALIFY row_number() OVER (
                PARTITION BY CASE WHEN captured >= ? THEN captured ELSE floor(captured / ?) END
                ORDER BY captured DESC
            ) = 1
            ORDER BY captured DESC LIMIT 480
        """,
            [asset, settlement, now - DAY, DAY],
        )
        output["available"] = [r["captured"] for r in runs]
        if not runs:
            return output
        if captured is None:
            run = runs[0]
        else:
            matches = query(
                con,
                f"SELECT * FROM {PREFIX}runs WHERE asset = ? AND settlement = ? AND captured = ?",
                [asset, settlement, captured],
            )
            if not matches:
                return output
            run = matches[0]
        captured = run["captured"]
        base = (
            con.execute(
                f"""
            SELECT coalesce(max(captured) FILTER (WHERE captured <= ?), max(captured))
            FROM {PREFIX}runs WHERE asset = ? AND settlement = ? AND captured < ?
        """,
                [captured - DAY, asset, settlement, captured],
            ).fetchone()[0]
            if view != "volatility"
            else None
        )
        rows = chain_at(con, asset, settlement, captured)
        previous = (
            {r["symbol"]: r["oi"] for r in chain_at(con, asset, settlement, base)}
            if base is not None
            else {}
        )
    groups = defaultdict(list)
    for row in rows:
        if view != "volatility":
            row["oi_change"] = change(row["oi"], previous.get(row["symbol"]))
            row["model"] = model_greeks(row, captured)
            fx = run["spot_usd"] if row["style"] == "reversed" else run["quote_usd"]
            row["mark_usd"] = (
                row["mark"] * fx if row["mark"] is not None and fx is not None else None
            )
        groups[row["expiry"]].append(row)
    term = {item["expiry"]: item for item in curve(rows, captured)}
    expiries = []
    for expiry, chain in sorted(groups.items()):
        term_item = term.get(
            expiry,
            dict(
                expiry=expiry,
                dte=(expiry - captured) / DAY,
                forward=None,
                atm=None,
                skew=None,
                smile=[],
            ),
        )
        metrics = (
            positioning(chain, captured, run["spot_usd"], run["quote_usd"])
            if view != "volatility"
            else {}
        )
        expiries.append({**term_item, **metrics, "contracts": len(chain)})
    return {
        **output,
        "run": run,
        "baseline": base,
        "chain": rows if view != "volatility" else [],
        "expiries": expiries,
        "iv30": atm30(term.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", choices=ASSETS)
    parser.add_argument("style", choices=("inverse", "linear"))
    parser.add_argument("--snapshot", type=int)
    parser.add_argument("--trade-day", type=date.fromisoformat)
    parser.add_argument("--hours", choices=(1, 24, 168), type=int, default=24)
    parser.add_argument(
        "--view", choices=("all", "chain", "volatility", "trades"), default="all"
    )
    args = parser.parse_args()
    from backend.common.common import ROOT

    print(
        json.dumps(
            research(
                ROOT,
                args.asset,
                args.style,
                args.snapshot,
                args.trade_day,
                args.hours,
                args.view,
            ),
            separators=(",", ":"),
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()

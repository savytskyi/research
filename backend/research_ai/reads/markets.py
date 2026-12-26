"""Daily market series, volatility rankings and stored option chains."""

from collections import defaultdict
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta, timezone
import json
import re

from backend.common.paths import ROOT
from backend.research_ai.sql_guard import QueryRejected
from backend.research_ai.reads.base import Unavailable, plain, storage


def market_series(instrument):
    """Daily closes and a chained index of same-instrument daily returns, from the cross-asset return service."""
    from backend.markets.macro_market import cross_asset

    st = storage()
    kind, _, name = instrument.partition(":")
    prices = {}
    if kind == "futures":
        from backend.markets.options.store import Connection
        from backend.markets.pricing.futures_history import continuous
        from backend.markets.pricing.ibkr_futures import ibkr_source

        product = name.split(":")[0].upper()
        db = st.database("ibkr")
        if not db.path.is_file():
            raise Unavailable("Futures history is not collected on this installation")
        points = cross_asset.futures(db, ROOT, product)
        source, _ = ibkr_source(ROOT)
        if not points or not source:
            raise Unavailable(f"No daily futures history for {product}")
        with db.read() as raw:
            rows = continuous(
                Connection(raw), product, source["products"][product], ranks=1
            )["rows"]
        prices = {str(r["session_date"]): r["prices"][0] for r in rows if r["prices"]}
        basis = (
            "Front listed contract, IBKR daily TRADES bars. Prices are unadjusted. Returns hold one contract at a time: "
            "on a roll the new contract is measured from its own previous close."
        )
        providers, calendar = ["ibkr"], "exchange sessions"
    elif kind == "equity":
        from backend.markets.equities.earnings_reactions import price_series
        from backend.markets.equities.sessions import calendar as sessions

        db = st.database("equities")
        if not db.path.is_file():
            raise Unavailable("Equity history is not collected on this installation")
        with db.read() as con:
            found = con.execute(
                "SELECT id FROM equity_instruments WHERE id = ? OR upper(symbol) = upper(?) ORDER BY id",
                [name, name],
            ).fetchall()
            if not found:
                raise Unavailable(f"No instrument {name}. Use search_instruments.")
            if len(found) > 1:
                raise QueryRejected(
                    f"{name} is ambiguous: use one of {', '.join('equity:' + r[0] for r in found)}"
                )
            candidates = price_series(con, [found[0][0]]).get(found[0][0], {})
        eligible = [(k, v) for k, v in candidates.items() if k[2] == "regular" and v]
        if not eligible:
            raise Unavailable(
                f"No daily history for {name}. For an index, use a fund that tracks it: QQQ for the Nasdaq-100, SPY for the S&P 500."
            )
        key, series = max(eligible, key=lambda x: (len(x[1]), x[0][0] == "ibkr", x[0]))
        days = [
            d
            for d in cross_asset.calendar_days(min(series), max(series))
            if sessions(d.year).is_session(d)
        ]
        prices = {str(d): v for d, v in series.items()}
        points = cross_asset.daily_returns(days, series)
        basis = f"{key[0]} split-adjusted daily closes, regular session. Distributions are excluded."
        providers, calendar = [key[0]], "New York sessions"
    elif kind == "crypto":
        exchange = name.split(":")[0]
        if exchange not in ("binance", "kraken", "hyperliquid"):
            raise QueryRejected(
                f"crypto:{name} has no daily history. Name an exchange that has it (binance, kraken or hyperliquid), "
                "its market and symbol, for example crypto:binance:spot:BTCUSDT. search_instruments returns exact IDs."
            )
        db = st.database(exchange)
        if not db.path.is_file():
            raise Unavailable(f"{exchange} is not collected on this installation")
        # The same rule as the cross-asset service: a day counts only when its final minute was recorded.
        with db.read() as con:
            rows = con.execute(
                """SELECT time_ms // 86400000 AS day, arg_max(close, time_ms), max(time_ms)
                   FROM crypto_observations WHERE instrument = ? AND feed = 'bars' AND close IS NOT NULL
                   GROUP BY 1 HAVING max(time_ms) % 86400000 = 86340000 ORDER BY 1""",
                [name],
            ).fetchall()
        if not rows:
            raise Unavailable(f"No daily history for {name}. Use search_instruments.")
        origin = date(1970, 1, 1)
        series = {origin + timedelta(days=r[0]): float(r[1]) for r in rows}
        prices = {str(d): v for d, v in series.items()}
        points = cross_asset.daily_returns(
            cross_asset.calendar_days(min(series), max(series)), series
        )
        basis = "Close of the final one-minute bar of each completed UTC day."
        providers, calendar = [exchange], "every UTC day"
    else:
        raise QueryRejected("Use futures:, equity: or crypto: for market prices")
    index, segment, chain = 1.0, 0, []
    for day, value in points:
        if value is None:
            segment += 1
            index = 1.0
            if day in prices:
                chain.append([day, index, segment])
        else:
            index *= 1 + value
            chain.append([day, index, segment])
    last = max(prices)
    return dict(
        id=instrument,
        prices=sorted([d, v] for d, v in prices.items()),
        chain=[row for row in chain if row[0] <= last],
        basis=basis,
        providers=providers,
        calendar=calendar,
    )


def volatility_monitor(lookback="1Y"):
    from backend.markets.options import research_web

    found = research_web.request(
        ROOT, "monitor", dict(lookback=lookback), datetime.now(timezone.utc)
    )
    return json.loads(
        json.dumps(found, default=lambda v: asdict(v) if is_dataclass(v) else str(v))
    )


CHAINS = {
    "futures": """
        WITH run AS (SELECT id, started_at, finished_at, status FROM option_snapshot_runs
                     WHERE upper(symbol) = upper($symbol) AND complete_count + partial_count > 0 ORDER BY started_at DESC LIMIT 1)
        SELECT o.captured_at, c.expiry, c.strike, c."right" AS option_right, c.local_symbol, c.underlying_month AS underlying,
               o.bid, o.ask, coalesce(o.model_iv, o.implied_volatility) AS iv, o.model_delta AS delta, o.model_gamma AS gamma,
               o.model_vega AS vega, o.model_theta AS theta, o.volume, o.open_interest, o.underlying_price, c.multiplier
        FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id
        WHERE o.run_id = (SELECT id FROM run)""",
    "crypto": """
        WITH run AS (SELECT max(captured) AS captured FROM deribit_option_runs WHERE asset = upper($symbol) AND observed > 0)
        SELECT epoch_ms(c.captured) AS captured_at, epoch_ms(i.expiry)::DATE AS expiry, i.strike, i.side AS option_right,
               c.symbol AS local_symbol, i.settlement, i.contract_size AS multiplier, c.bid, c.ask, c.mark, c.iv,
               c.delta, c.gamma, c.vega, c.theta, c.volume, c.oi AS open_interest, c.forward AS underlying_price
        FROM deribit_option_chain c JOIN deribit_option_instruments i ON i.symbol = c.symbol
        WHERE c.captured = (SELECT captured FROM run) AND i.asset = upper($symbol)""",
    "equity": """
        WITH item AS (SELECT id FROM equity_instruments WHERE id = $symbol OR upper(symbol) = upper($symbol)),
             run AS (SELECT instrument_id, max(captured_at) AS captured_at FROM equity_option_observations
                     WHERE instrument_id IN (SELECT id FROM item) GROUP BY 1 ORDER BY 2 DESC LIMIT 1)
        SELECT captured_at, expiry, strike, option_right, local_symbol, bid, ask, iv, delta, gamma, vega, theta, volume,
               open_interest, underlying_price, multiplier
        FROM equity_option_observations WHERE (instrument_id, captured_at) IN (SELECT (instrument_id, captured_at) FROM run)""",
}


def options_chain(kind, symbol, expiry=None, strikes=20):
    """The latest stored chain snapshot. Never contacts a broker."""
    database = {"futures": "options", "crypto": "deribit", "equity": "equities"}[kind]
    st = storage()
    if not st.database(database).path.is_file():
        raise Unavailable("Option chains are not collected on this installation")
    with st.read(database) as con:
        cursor = con.execute(CHAINS[kind], dict(symbol=symbol))
        names = [c[0] for c in cursor.description]
        rows = [dict(zip(names, map(plain, row))) for row in cursor.fetchall()]
    if not rows:
        raise Unavailable(f"No stored option chain for {symbol}")
    for row in rows:
        text = str(row["expiry"])
        row["expiry"] = (
            f"{text[:4]}-{text[4:6]}-{text[6:]}"
            if re.fullmatch(r"\d{8}", text)
            else text[:10]
        )
        row["option_right"] = str(row["option_right"])[0].upper()
    captured = max(str(row["captured_at"]) for row in rows)
    groups = defaultdict(list)
    for row in rows:
        groups[row["expiry"]].append(row)
    summary = [
        dict(
            expiry=day,
            contracts=len(items),
            quoted=sum(r["bid"] is not None and r["ask"] is not None for r in items),
            call_open_interest=sum(
                r["open_interest"] or 0 for r in items if r["option_right"] == "C"
            ),
            put_open_interest=sum(
                r["open_interest"] or 0 for r in items if r["option_right"] == "P"
            ),
            with_open_interest=sum(r["open_interest"] is not None for r in items),
        )
        for day, items in sorted(groups.items())
    ]
    chosen = expiry or summary[0]["expiry"]
    if chosen not in groups:
        raise QueryRejected(f"No expiry {chosen}. Available: {', '.join(groups)}")
    chain = groups[chosen]
    price = next((r["underlying_price"] for r in chain if r["underlying_price"]), None)
    levels = sorted({r["strike"] for r in chain}, key=lambda k: abs(k - (price or k)))
    kept = set(levels[:strikes])
    return dict(
        symbol=symbol.upper(),
        captured_at=captured,
        expiry=chosen,
        underlying_price=price,
        contracts=sorted(
            (r for r in chain if r["strike"] in kept),
            key=lambda r: (r["strike"], r["option_right"]),
        ),
        strikes_available=len(levels),
        strikes_returned=len(kept),
        expiries=summary,
    )

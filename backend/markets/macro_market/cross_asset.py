"""Read daily close-to-close returns for Cross-Asset research."""

from datetime import date, datetime, time, timedelta, timezone
import json
from math import isfinite
import sys

import backend.storage as storage
from backend.markets.macro_market.instruments import (
    EQUITIES,
    FX,
    INSTRUMENTS,
    MARKETS,
    NEW_YORK,
)
from backend.markets.pricing import cme_calendar
from backend.common.paths import ROOT

DAY = timedelta(days=1)
ETF_PROXIES = {"gld": ("Gold ETF (GLD)", "GLD"), "slv": ("Silver ETF (SLV)", "SLV")}
ETFS = EQUITIES | ETF_PROXIES
SPOT = {
    "wti_spot": ("WTI Cushing spot (EIA)", "EIA", "RWTC"),
    "gas_spot": ("Henry Hub natural gas spot (EIA)", "EIA", "RNGWHHD"),
}


def price_return(previous, close):
    if (
        previous is None
        or close is None
        or not isfinite(previous)
        or not isfinite(close)
        or min(previous, close) <= 0
    ):
        return None
    return float(close / previous - 1)


def daily_returns(days, prices):
    previous = None
    result = []
    for day in days:
        close = prices.get(day)
        value = price_return(previous, close)
        result.append((str(day), value))
        previous = close
    return result


def calendar_days(first, last):
    return (first + DAY * step for step in range((last - first).days + 1))


def month_end(day):
    return (day.replace(day=28) + 4 * DAY).replace(day=1) - DAY


def futures(db, root, product):
    from backend.markets.options.store import Connection
    from backend.markets.pricing.contracts import entitled
    from backend.markets.pricing.futures_history import continuous
    from backend.markets.pricing.ibkr_futures import ibkr_source

    source, _ = ibkr_source(root)
    if not source or not entitled(source) or product not in source["products"]:
        return []
    with db.read() as raw:
        if not db.table_exists("futures_daily_bars", raw):
            return []
        rows = continuous(
            Connection(raw), product, source["products"][product], ranks=1
        )["rows"]
        closes = {
            (str(day), contract): close
            for day, contract, close in raw.execute(
                """
            SELECT session_date, con_id, close FROM futures_daily_bars
            WHERE product=? AND what_to_show='TRADES' AND use_rth=0
        """,
                [product],
            ).fetchall()
        }
    result = []
    for before, current in zip(rows, rows[1:]):
        value = None
        if before["prices"] and current["prices"]:
            # Hold the new contract from the prior close on a roll. Missing overlap breaks the chain.
            start = closes.get((before["session_date"], current["con_ids"][0]))
            end = current["prices"][0]
            value = price_return(start, end)
        result.append((current["session_date"], value))
    if rows:
        last = date.fromisoformat(rows[-1]["session_date"])
        result.extend(
            (str(day), None)
            for day in calendar_days(last + DAY, month_end(last))
            if cme_calendar.is_session(day)
        )
    return result


def equity(db, root, symbol):
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.earnings_reactions import price_series
    from backend.markets.equities.sessions import calendar

    item = next(
        (
            item
            for item in load_catalog(root / "config/equities.json").values()
            if item.kind == "etf" and item.symbol == symbol
        ),
        None,
    )
    if not item:
        return [], None
    with db.read() as con:
        if not db.table_exists("equity_latest_bars", con):
            return [], None
        candidates = price_series(con, [item.id]).get(item.id, {})
    # One provider/reference throughout, with greatest coverage. Avoid jumps at provider boundaries.
    eligible = [
        (key, series) for key, series in candidates.items() if key[2] == "regular"
    ]
    if not eligible:
        return [], None
    (provider, _, _), prices = max(
        eligible, key=lambda x: (len(x[1]), x[0][0] == "ibkr", x[0])
    )
    last = month_end(max(prices))
    days = (
        day
        for day in calendar_days(min(prices), last)
        if calendar(day.year).is_session(day)
    )
    return daily_returns(days, prices), provider


def published_quotes(view, source, code, *, h10=False):
    from pandas.tseries.holiday import USFederalHolidayCalendar

    bindings = view.provider_series(source, [code])
    if not bindings:
        return []
    payload, _ = view.history(bindings[0]["id"])
    prices = {
        date.fromisoformat(point["date"]): point["value"] for point in payload["points"]
    }
    if not prices:
        return []
    start, end = min(prices), month_end(max(prices))
    holidays = set(USFederalHolidayCalendar().holidays(start, end).date)
    days = (
        day
        for day in calendar_days(start, end)
        if day.weekday() < 5
        and (
            prices.get(day) is not None
            or (day not in holidays and (h10 or not cme_calendar.holiday(day)))
        )
    )
    return daily_returns(days, prices)


def crypto(db, instrument_id, through):
    from backend.markets.crypto.api import read_market
    from backend.markets.crypto.model import DAY as DAY_MS, INSTRUMENTS, MINUTE

    instrument = next(item for item in INSTRUMENTS if item.id == instrument_id)
    basis = (
        f"Kraken {instrument.base}/USD spot price returns require the final minute "
        "bar of each completed UTC day from the Kraken spot archive."
    )
    end = datetime.combine(through + DAY, time.min, tzinfo=timezone.utc)
    prices = {}
    if db.path.is_file():
        with db.read() as con:
            if db.table_exists("crypto_observations", con):
                bars = read_market(
                    con, instrument, 0, int(end.timestamp()) * 1000, DAY_MS, "prices"
                )["bars"]
                prices = {
                    datetime.fromtimestamp(bucket / 1000, timezone.utc).date(): close
                    for bucket, _, _, _, close, _, last, _ in bars
                    if last == bucket + DAY_MS - MINUTE
                    and close is not None
                    and isfinite(close)
                    and close > 0
                }
    if not prices:
        return [], f"{basis} No eligible closes through {through}."

    first, last = min(prices), max(prices)
    missing = (through - first).days + 1 - len(prices)
    points = daily_returns(calendar_days(first, through), prices)
    return points, (
        f"{basis} Eligible closes span {first} to {last}. "
        f"Missing UTC daily closes through {through}: {missing} since {first}."
    )


def energy_quotes(root, source, code, *, h10, generation):
    from backend.markets.energy.catalog import Catalog, NotPublished

    catalog = Catalog(root)
    try:
        if generation is not None and not catalog.exists():
            raise NotPublished(f"energy generation {generation} is not published")
        with catalog.at(generation) as view:
            return published_quotes(view, source, code, h10=h10), view.generation
    except NotPublished:
        if generation is not None:
            raise
        return [], None


def market_returns(root, instrument, *, generation=None):
    st = storage.for_root(root)
    today = datetime.now(NEW_YORK).date()
    through = today.replace(day=1) - DAY
    energy_generation = None
    if instrument in MARKETS and MARKETS[instrument][-1]:
        db = st.database("ibkr")
        points = futures(db, root, MARKETS[instrument][1]) if db.path.is_file() else []
        basis = "IBKR front-contract price returns. Same-contract daily changes, with the new contract held from the prior close on rolls. Collateral interest and trading costs are excluded."
    elif instrument in ETFS:
        db = st.database("equities")
        points, provider = (
            equity(db, root, ETFS[instrument][1]) if db.path.is_file() else ([], None)
        )
        basis = f"{provider or 'Equity archive'} split-adjusted price returns. Distributions are excluded."
        if not points:
            basis += " No eligible published daily history."
    elif instrument in FX:
        points, energy_generation = energy_quotes(
            root,
            "Federal Reserve Board",
            FX[instrument][1],
            h10=True,
            generation=generation,
        )
        basis = "Federal Reserve H.10 noon quote changes in the displayed pair direction. Interest and carry are excluded."
    elif instrument in SPOT:
        _, source, code = SPOT[instrument]
        points, energy_generation = energy_quotes(
            root, source, code, h10=False, generation=generation
        )
        basis = "Reported USD spot benchmark price changes. These series track physical market quotes."
    else:
        db = st.database_for("kraken")
        points, basis = crypto(db, MARKETS[instrument][1], through)
    if instrument in SPOT:
        label = SPOT[instrument][0]
    elif instrument in ETFS:
        label = ETFS[instrument][0]
    else:
        label = INSTRUMENTS[instrument]["label"]
    return dict(
        instrument=instrument,
        label=label,
        basis=basis,
        through=str(through),
        points=[point for point in points if point[0] <= str(through)],
        **({"generation": energy_generation} if energy_generation is not None else {}),
    )


if __name__ == "__main__":
    print(json.dumps(market_returns(ROOT, sys.argv[1]), allow_nan=False))

"""Rows for the futures bar and curve charts (frontend/server/charts/chartBars.ts), read from ibkr.duckdb.

    python -m backend.markets.pricing.chart_bars_rows daily PRODUCT [CON_ID]
    python -m backend.markets.pricing.chart_bars_rows front PRODUCT
    python -m backend.markets.pricing.chart_bars_rows intraday PRODUCT [CON_ID]
    python -m backend.markets.pricing.chart_bars_rows contracts PRODUCT
    python -m backend.markets.pricing.chart_bars_rows curve PRODUCT
    python -m backend.markets.pricing.chart_bars_rows screener PRODUCT ...

Prints ``{"ok": true, "data": [...]}``. The selections are the ones the web server formerly ran with node:sqlite
against the legacy options SQLite file (data/options/options.sqlite3), which the collectors no longer write: the
charts were therefore always empty. A missing database (never created here) or one without bars returns [].
"""

from datetime import date, timedelta
import json
import sys


import backend.storage as storage  # noqa: E402
from backend.common.paths import ROOT
from .cme_calendar import session_gaps
from .front_month import daily_front

DAILY_SQL = (
    "SELECT session_date, contract_id, delivery_month, expiration_date, open, high, low, close, volume, "
    "revisions FROM futures_daily_bars WHERE product = ? AND what_to_show = 'TRADES' AND use_rth = 0"
)
INTRADAY_SQL = (
    "SELECT bar_time, contract_id, delivery_month, expiration_date, open, high, low, close, volume "
    "FROM futures_intraday_bars WHERE product = ? AND bar_size = '15 mins' AND what_to_show = 'TRADES'"
)
CURVE_LATEST_SQL = (
    "SELECT max(session_date) FROM futures_daily_bars "
    "WHERE product = ? AND what_to_show = 'TRADES' AND use_rth = 0"
)
CURVE_SQL = (
    "SELECT session_date, delivery_month, contract_id, expiration_date, close, volume FROM futures_daily_bars "
    "WHERE product = ? AND what_to_show = 'TRADES' AND use_rth = 0 AND session_date >= ?"
)
TABLES = {
    "daily": "futures_daily_bars",
    "intraday": "futures_intraday_bars",
    "curve": "futures_daily_bars",
}


def _rows(con, sql, params):
    cur = con.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [
        dict(zip(names, (str(v) if hasattr(v, "isoformat") else v for v in row)))
        for row in cur.fetchall()
    ]


def contract_coverage(con, db, product):
    selects = []
    for table, basis in (
        ("futures_daily_bars", "what_to_show = 'TRADES' AND use_rth = 0"),
        ("futures_intraday_bars", "what_to_show = 'TRADES' AND bar_size = '15 mins'"),
    ):
        if not db.table_exists(table, con):
            continue
        interval = "1d" if table == "futures_daily_bars" else "15m"
        column = "session_date" if interval == "1d" else "bar_time"
        selects.append(
            f"SELECT con_id, arg_max(contract_id, {column}) AS contract_id, "
            f"arg_max(delivery_month, {column}) AS delivery_month, "
            f"arg_max(expiration_date, {column}) AS expiration_date, '{interval}' AS bar_interval, "
            f"min({column}) AS first_bar, max({column}) AS last_bar, count(*) AS bars "
            f"FROM {table} WHERE product = ? AND {basis} GROUP BY con_id"
        )
    if not selects:
        return []
    return _rows(
        con,
        " UNION ALL ".join(selects)
        + " ORDER BY delivery_month DESC, con_id, bar_interval",
        [product] * len(selects),
    )


def rows(root, kind, product, con_id=None):
    if kind not in (*TABLES, "contracts"):
        raise ValueError(f"unknown kind {kind!r}")
    db = storage.for_root(root).database("ibkr")
    if not db.path.exists():  # a reader never creates the database
        return []
    with db.read() as con:
        if kind == "contracts":
            return contract_coverage(con, db, product)
        if not db.table_exists(TABLES[kind], con):
            return []
        if kind in ("daily", "intraday"):
            sql = DAILY_SQL if kind == "daily" else INTRADAY_SQL
            if con_id is not None:
                return _rows(con, sql + " AND con_id = ?", [product, int(con_id)])
            return _rows(con, sql, [product])
        latest = con.execute(CURVE_LATEST_SQL, [product]).fetchone()[0]
        if latest is None:
            return []
        # only the last ~6 weeks of sessions are needed for the latest / 1 week / 1 month snapshots
        since = (date.fromisoformat(str(latest)[:10]) - timedelta(days=45)).isoformat()
        return _rows(con, CURVE_SQL, [product, since])


def screener_rows(root, products):
    """Read the screener's markets together under one short IBKR read lease."""
    if (
        not products
        or len(products) > 12
        or any(not p.isalnum() or len(p) > 3 for p in products)
    ):
        raise ValueError("invalid futures products")
    db = storage.for_root(root).database("ibkr")
    result = {"bars": [], "quotes": [], "intraday": [], "front": {}}
    if not db.path.exists():
        return result
    slots = ", ".join("?" for _ in products)
    with db.read() as con:
        if db.table_exists("futures_daily_bars", con):
            sql = DAILY_SQL.replace("SELECT ", "SELECT product, ", 1).replace(
                "product = ?", f"product IN ({slots})"
            )
            result["bars"] = _rows(con, sql, products)
        if db.table_exists("futures_intraday_bars", con):
            sql = INTRADAY_SQL.replace("SELECT ", "SELECT product, ", 1).replace(
                "product = ?", f"product IN ({slots})"
            )
            result["intraday"] = _rows(
                con,
                sql + " AND bar_time >= ?",
                [*products, (date.today() - timedelta(days=7)).isoformat()],
            )
        if all(
            db.table_exists(table, con)
            for table in ("futures_curve_points", "futures_curve_snapshots")
        ):
            result["quotes"] = _rows(
                con,
                f"""
                SELECT p.product, p.contract_id, p.unit, p.price, p.price_at, p.quote_status,
                       p.price_source, s.price_type, s.trading_date, s.source
                FROM futures_curve_points p JOIN futures_curve_snapshots s ON s.id = p.snapshot_id
                WHERE p.product IN ({slots}) AND p.rank = 1 AND p.price IS NOT NULL
                  AND p.expiration_date >= s.trading_date AND p.price_at IS NOT NULL
                QUALIFY row_number() OVER (PARTITION BY p.product
                    ORDER BY s.trading_date DESC, p.price_at DESC, s.id DESC) = 1
            """,
                products,
            )
    for product in products:
        front = daily_front(
            product,
            [row for row in result["bars"] if row["product"] == product],
            estimate_first=True,
        )
        gaps = session_gaps([bar["t"][:10] for bar in front["bars"]])
        result["front"][product] = dict(
            bars=front["bars"], missingSessions=gaps["missingSessions"]
        )
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] == "screener":
            data = screener_rows(ROOT, argv[1:])
            print(json.dumps({"ok": True, "data": data}, allow_nan=False))
            return
        if len(argv) != 2 and not (len(argv) == 3 and argv[0] in ("daily", "intraday")):
            raise ValueError(
                "usage: python -m backend.markets.pricing.chart_bars_rows daily|intraday|curve|contracts PRODUCT [CON_ID]"
            )
        if argv[0] == "front":
            product = argv[1]
            data = daily_front(product, rows(ROOT, "daily", product))
            data.update(session_gaps([bar["t"][:10] for bar in data["bars"]]))
        else:
            data = rows(ROOT, *argv)
        out = {"ok": True, "data": data}
    except Exception as exc:  # the web server shows the message in the chart
        out = {"ok": False, "status": 500, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()

"""Rows for the weekly price panel (frontend/server/markets/weeklyPrice.ts), read from ibkr.duckdb.

    python -m backend.markets.pricing.weekly_price_rows <product> <intraday_since_iso> <daily_from> <daily_to>

Prints ``{"ok": true, "data": {"intraday": [...], "daily": [...]}}``. The selection is exactly the one the web
server formerly ran with node:sqlite against the options SQLite file; all presentation logic stays in TypeScript.
A missing database (never created here) or one without bars yet returns empty lists.
"""

import json
import sys


import backend.storage as storage  # noqa: E402
from backend.common.paths import ROOT
from .cme_calendar import session_gaps

INTRADAY_SQL = (
    "SELECT bar_time, contract_id, delivery_month, expiration_date, open, high, low, close, volume "
    "FROM futures_intraday_bars WHERE product = ? AND bar_size = '15 mins' AND what_to_show = 'TRADES' "
    "AND bar_time >= ?"
)
DAILY_SQL = (
    "SELECT session_date, contract_id, delivery_month, expiration_date, open, high, low, close, volume "
    "FROM futures_daily_bars WHERE product = ? AND what_to_show = 'TRADES' AND use_rth = 0 "
    "AND session_date >= ? AND session_date <= ?"
)


def _rows(con, sql, params):
    cur = con.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [
        dict(zip(names, (str(v) if hasattr(v, "isoformat") else v for v in row)))
        for row in cur.fetchall()
    ]


def rows(root, product, intraday_since, daily_from, daily_to):
    st = storage.for_root(root)
    db = st.database("ibkr")
    if not db.path.exists():  # a reader never creates the database
        return {"intraday": [], "daily": [], "missingSessions": []}
    with db.read() as con:
        intraday = (
            _rows(con, INTRADAY_SQL, [product, intraday_since])
            if db.table_exists("futures_intraday_bars", con)
            else []
        )
        daily = (
            _rows(con, DAILY_SQL, [product, daily_from, daily_to])
            if db.table_exists("futures_daily_bars", con)
            else []
        )
    gaps = session_gaps(sorted({row["session_date"] for row in daily}))
    return {
        "intraday": intraday,
        "daily": daily,
        "missingSessions": gaps["missingSessions"],
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) != 4:
            raise ValueError(
                "usage: python -m backend.markets.pricing.weekly_price_rows PRODUCT INTRADAY_SINCE DAILY_FROM DAILY_TO"
            )
        out = {"ok": True, "data": rows(ROOT, *argv)}
    except Exception as exc:  # the web server shows the message in the panel
        out = {"ok": False, "status": 500, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()

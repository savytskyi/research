"""Contract-period benchmark rates from retained IBKR daily TRADES bars."""

from datetime import date, timedelta
import json
import sys

import backend.storage as storage
from backend.markets.pricing.chart_bars_rows import _rows
from backend.common.paths import ROOT


RATE_PRODUCTS = frozenset(("ZQ", "SR3", "ER3", "SO3"))


def month_offset(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def third_wednesday(month):
    return month + timedelta(days=(2 - month.weekday()) % 7 + 14)


def reference_period(product, delivery_month, last_trade):
    if product == "ZQ":
        start = date.fromisoformat(delivery_month + "-01")
        if last_trade.replace(day=1) != start:
            return None
        return start, month_offset(start, 1)
    # The last trade is on or immediately before the final fixing in the end
    # month. Use that month for the accrual window regardless of the IBKR month label.
    end_month = last_trade.replace(day=1)
    end = third_wednesday(end_month)
    if not end - timedelta(days=7) <= last_trade <= end:
        return None
    if product in ("SR3", "SO3") and end_month.month % 3:
        return None
    return third_wednesday(month_offset(end_month, -3)), end


def rate_rows(root, products, today=None):
    if not products or set(products) - RATE_PRODUCTS:
        raise ValueError("Unknown rate futures product")
    today = today or date.today()
    db = storage.for_root(root).database("ibkr")
    if not db.path.exists():
        return []
    slots = ", ".join("?" for _ in products)
    with db.read() as con:
        if not db.table_exists("futures_daily_bars", con):
            return []
        rows = _rows(
            con,
            f"""
            SELECT product, con_id, contract_id, session_date, delivery_month, expiration_date, close, volume
            FROM futures_daily_bars
            WHERE product IN ({slots}) AND what_to_show = 'TRADES' AND use_rth = 0
                AND session_date BETWEEN ? AND ? AND session_date <= expiration_date
                AND close BETWEEN 75 AND 125 AND volume > 0 AND isfinite(volume)
            ORDER BY session_date, product, delivery_month, con_id
        """,
            [*products, (today - timedelta(days=730)).isoformat(), today.isoformat()],
        )

    result = []
    for row in rows:
        day = date.fromisoformat(row["expiration_date"])
        bounds = reference_period(row["product"], row["delivery_month"], day)
        if bounds:
            start, end = bounds
            result.append(
                dict(
                    product=row["product"],
                    conId=row["con_id"],
                    contract=row["contract_id"],
                    session=row["session_date"],
                    start=start.isoformat(),
                    end=end.isoformat(),
                    price=row["close"],
                    implied=round(100 - row["close"], 6),
                    volume=row["volume"],
                )
            )
    return result


if __name__ == "__main__":
    try:
        data = rate_rows(ROOT, sys.argv[1:])
        print(json.dumps({"ok": True, "data": data}, allow_nan=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))

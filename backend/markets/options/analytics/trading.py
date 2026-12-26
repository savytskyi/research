"""Read-only trading views over completed futures-options captures."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import logging

from backend.markets.pricing.chart_bars_rows import rows as futures_bars
from backend.storage import LockTimeout, StorageError

from ..expiration import futures_last_trade
from ..volatility.metrics import constant_maturity, rank_and_percentile, realized_set
from .formulas import canonical_greek_sql, canonical_iv_sql, smile_point, volume_sql
from .queries import MULTIPLIER

PRODUCTS = ("CL", "MCL", "NG", "GC", "SI")
log = logging.getLogger(__name__)


def latest_run(db, symbol, cutoff):
    return db.execute(
        "SELECT run_id, captured_at, trading_date FROM option_expiry_snapshots WHERE symbol = ? AND usable = 1 "
        "AND (? IS NULL OR captured_at <= ?) ORDER BY captured_at DESC, run_id DESC LIMIT 1",
        (symbol, cutoff, cutoff),
    ).fetchone()


def scan(db, symbol, cutoff, right, target, tolerance, minimum, maximum):
    capture = latest_run(db, symbol, cutoff)
    if capture is None:
        return dict(status="no_data", contracts=[])
    # Live searches count calendar days from today in New York. Replay counts from the captured trading date.
    now = datetime.now(ZoneInfo("America/New_York"))
    anchor = capture["trading_date"] if cutoff else now.date().isoformat()
    delta = canonical_greek_sql("delta")
    rows = db.execute(
        f"""
        WITH candidates AS (
            SELECT e.id AS expiry_id, e.expiry, e.trading_class, f.local_symbol AS future, c.strike, c.right,
                   s.captured_at, o.captured_at AS quote_at, o.market_data_type,
                   date_diff('day', CAST(? AS DATE), CAST(try_strptime(e.expiry, ['%Y-%m-%d', '%Y%m%d']) AS DATE)) AS dte,
                   {MULTIPLIER} AS multiplier, o.bid, o.ask, {delta} AS delta,
                   o.open_interest, {volume_sql()} AS volume, {canonical_iv_sql()} AS iv
            FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id
            JOIN futures_contracts f ON f.con_id = e.underlying_con_id
            JOIN option_contracts c ON c.expiry_id = e.id
            JOIN option_observations o ON o.option_contract_id = c.id AND o.run_id = s.run_id
            WHERE s.run_id = ? AND s.symbol = ? AND s.usable = 1 AND c.right = ?
              AND (? IS NULL OR (s.captured_at <= ? AND o.captured_at <= ?)) AND o.status <> 'failed'
        )
        SELECT * FROM candidates
        WHERE dte BETWEEN ? AND ? AND abs(abs(delta) - ?) <= ? AND abs(delta) <= 1
          AND CASE WHEN "right" = 'P' THEN delta < 0 ELSE delta > 0 END
        QUALIFY row_number() OVER (PARTITION BY expiry_id ORDER BY abs(abs(delta) - ?), strike) <= 3
        ORDER BY dte, future, expiry_id, abs(abs(delta) - ?), strike
    """,
        (
            anchor,
            capture["run_id"],
            symbol,
            right,
            cutoff,
            cutoff,
            cutoff,
            minimum,
            maximum,
            target,
            tolerance,
            target,
            target,
        ),
    )
    at = datetime.fromisoformat(cutoff) if cutoff else now
    contracts = [
        dict(row)
        for row in rows
        if (
            last_trade := futures_last_trade(
                symbol, row["trading_class"], row["expiry"]
            )
        )
        is not None
        and at < last_trade
    ]
    return dict(
        status="ok",
        captured_at=capture["captured_at"],
        anchor=anchor,
        contracts=contracts,
    )


def model_iv_history(db, symbol, capture, cutoff, settings):
    """One latest usable capture per day, with strict 30-day total-variance interpolation."""
    as_of = date.fromisoformat(capture["trading_date"])
    start = (as_of - timedelta(days=364)).isoformat()
    iv = canonical_iv_sql()
    rows = db.execute(
        f"""
        WITH daily AS (
            SELECT trading_date, run_id FROM option_expiry_snapshots
            WHERE symbol = ? AND usable = 1 AND trading_date BETWEEN ? AND ?
              AND (? IS NULL OR captured_at <= ?)
            QUALIFY row_number() OVER (PARTITION BY trading_date ORDER BY captured_at DESC, run_id DESC) = 1
        ), near_atm AS (
            SELECT s.trading_date, e.id, e.expiry, e.trading_class, s.captured_at, s.future_price, c.strike,
                   MAX(CASE WHEN c.right = 'C' THEN {iv} END) AS call_iv,
                   MAX(CASE WHEN c.right = 'P' THEN {iv} END) AS put_iv
            FROM daily d JOIN option_expiry_snapshots s USING (run_id, trading_date)
            JOIN option_expiries e ON e.id = s.expiry_id
            JOIN option_contracts c ON c.expiry_id = e.id
            JOIN option_observations o ON o.option_contract_id = c.id AND o.run_id = s.run_id
            WHERE s.symbol = ? AND s.usable = 1 AND s.future_price > 0 AND o.status <> 'failed'
              AND (? IS NULL OR (s.captured_at <= ? AND o.captured_at <= ?))
              AND abs(c.strike / s.future_price - 1) <= ?
              AND date_diff('day', CAST(s.trading_date AS DATE), CAST(try_strptime(e.expiry, ['%Y-%m-%d', '%Y%m%d']) AS DATE)) BETWEEN 7 AND 75
            GROUP BY s.trading_date, e.id, e.expiry, e.trading_class, s.captured_at, s.future_price, c.strike
        )
        SELECT trading_date, near_atm.* EXCLUDE (trading_date) FROM daily LEFT JOIN near_atm USING (trading_date)
        ORDER BY trading_date, expiry, id, abs(strike / future_price - 1), strike
    """,
        (
            symbol,
            start,
            as_of.isoformat(),
            cutoff,
            cutoff,
            symbol,
            cutoff,
            cutoff,
            cutoff,
            settings.term_atm_window,
        ),
    )
    daily = {}
    for row in rows:
        day = row["trading_date"]
        points = daily.setdefault(day, {})
        if row["expiry"] is None:
            continue
        expires = futures_last_trade(symbol, row["trading_class"], row["expiry"])
        if expires is None:
            continue
        days = (
            expires - datetime.fromisoformat(row["captured_at"])
        ).total_seconds() / 86400
        if days not in points:
            value, _ = smile_point(
                row["strike"],
                row["future_price"],
                row["call_iv"],
                row["put_iv"],
                settings.smile_atm_band,
            )
            if value is not None:
                points[days] = 100 * value
    history = [
        (day, constant_maturity(list(points.items()), 30, min_dte=7)["value"])
        for day, points in daily.items()
    ]
    return dict(
        history=[dict(date=day, iv=value) for day, value in history],
        rank=rank_and_percentile(history, as_of=as_of, days=365, min_observations=60),
    )


def realized(root, symbol, con_id, trading_date):
    try:
        bars = futures_bars(root, "daily", symbol, con_id)
    except (LockTimeout, StorageError) as error:
        log.warning("Futures bars unavailable for option RV: %s", error)
        bars = []
    series = [(bar["session_date"], bar["close"]) for bar in bars]
    return realized_set(series, (5, 10, 20, 60), as_of=trading_date)

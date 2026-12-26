"""Volatility persistence in options.duckdb (storage/schema/options/analytics).

Reads raw snapshots written by options.collector and appends calculated results to
analytics_runs / volatility_points / volatility_forwards / volatility_skew. ``self.db`` is an analytics Session
(options/analytics/session.py): reads share one read connection, every write is a short transaction on the
``derived`` commit channel (the results are rebuildable from the captures). Nothing is held between calls.
"""

import json
from datetime import datetime, timedelta, timezone

from ..analytics.session import Session
from ..store import PUBLISHED_RUN_SQL, dump, now_iso

MODULE = "volatility"
POINT_COLUMNS = (
    "analytics_run_id",
    "tenor_rank",
    "future_con_id",
    "future_local_symbol",
    "future_expiry",
    "option_trading_class",
    "option_expiry",
    "expires_at",
    "as_of",
    "time_to_expiry_years",
    "dte",
    "future_bid",
    "future_ask",
    "future_last",
    "future_price",
    "future_price_source",
    "future_quote_at",
    "rate",
    "rate_source",
    "growth_factor",
    "k0",
    "variance",
    "implied_volatility",
    "atm_volatility",
    "atm_method",
    "put_variance",
    "call_variance",
    "put_share",
    "call_share",
    "strikes_listed",
    "strikes_retrieved",
    "strikes_quoted",
    "strikes_used",
    "puts_used",
    "calls_used",
    "lowest_strike_used",
    "highest_strike_used",
    "status",
    "quality",
    "flags",
    "diagnostics",
)
FORWARD_COLUMNS = (
    "analytics_run_id",
    "tenor_rank",
    "near_con_id",
    "near_local_symbol",
    "far_con_id",
    "far_local_symbol",
    "t1",
    "t2",
    "variance1",
    "variance2",
    "forward_variance",
    "forward_volatility",
    "status",
    "quality",
    "flags",
)
SKEW_COLUMNS = (
    "analytics_run_id",
    "future_con_id",
    "future_local_symbol",
    "method_version",
    "target_delta",
    "put_iv",
    "call_iv",
    "atm_iv",
    "risk_reversal",
    "butterfly",
    "put_status",
    "call_status",
    "status",
    "diagnostics",
    "calculated_at",
)
# volatility_points without the bulky diagnostics: enough for daily metrics over the whole history.
SUMMARY_COLUMNS = (
    "analytics_run_id",
    "tenor_rank",
    "future_con_id",
    "future_local_symbol",
    "option_trading_class",
    "option_expiry",
    "as_of",
    "dte",
    "future_price",
    "implied_volatility",
    "atm_volatility",
    "quality",
)
JSON_COLUMNS = {"flags", "diagnostics"}


class VolatilityStore:
    def __init__(self, options_store):
        self.store = options_store
        self.db = Session(
            options_store, hold=False
        )  # never holds a read between calls (the job writes too)

    def write(self):
        return self.db.write(mark="derived")

    def close(self):
        self.db.release()

    # Snapshot input ------------------------------------------------------------------
    def latest_snapshot_run(self, symbol):
        row = self.db.execute(
            f"SELECT id FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND symbol=? AND status IN ('ok','partial') "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return row[0] if row else None

    def load_snapshot(self, run_id):
        with self.db.reading():
            return self._load_snapshot(run_id)

    def _load_snapshot(self, run_id):
        run = self.db.execute(
            f"SELECT * FROM option_snapshot_runs r WHERE {PUBLISHED_RUN_SQL} AND status IN ('ok','partial') AND id=?",
            (run_id,),
        ).fetchone()
        if run is None:
            raise ValueError(f"Options snapshot run {run_id} not found")
        selected = [
            item["con_id"] for item in json.loads(run["selected_futures"] or "[]")
        ]
        futures = {
            r["con_id"]: dict(r)
            for r in self.db.execute(
                f"SELECT * FROM futures_contracts WHERE con_id IN ({','.join('?' * len(selected))})",
                selected,
            )
        }
        quotes = {}
        for r in self.db.execute(
            "SELECT * FROM option_underlying_quotes WHERE run_id=? ORDER BY captured_at, id",
            (run_id,),
        ):
            quotes.setdefault(r["future_con_id"], []).append(dict(r))
        expiries = [
            dict(r)
            for r in self.db.execute(
                "SELECT DISTINCT e.* FROM option_expiries e JOIN option_contracts c ON c.expiry_id=e.id "
                "JOIN option_observations o ON o.option_contract_id=c.id WHERE o.run_id=? ORDER BY e.expiry",
                (run_id,),
            )
        ]
        observations = [
            dict(r)
            for r in self.db.execute(
                "SELECT c.con_id, c.underlying_con_id, c.expiry_id, c.trading_class, c.expiry, c.strike, c.right, "
                "c.last_trade_time, c.time_zone, o.status, o.captured_at, o.last_tick_at, o.market_data_type, o.bid, o.ask, "
                "o.last, o.volume, o.option_volume, o.open_interest FROM option_observations o "
                "JOIN option_contracts c ON c.id=o.option_contract_id WHERE o.run_id=? ORDER BY o.id",
                (run_id,),
            )
        ]
        return dict(
            run=dict(run),
            futures=[futures[c] for c in selected if c in futures],
            underlying_quotes=quotes,
            expiries=expiries,
            observations=observations,
        )

    # Results -------------------------------------------------------------------------
    def start_run(self, symbol, snapshot_run_id, method_version, config):
        with self.write() as con:
            return con.execute(
                "INSERT INTO analytics_runs(module,symbol,snapshot_run_id,calculated_at,status,method_version,config) "
                "VALUES (?,?,?,?,?,?,?) RETURNING id",
                (
                    MODULE,
                    symbol,
                    snapshot_run_id,
                    now_iso(),
                    "running",
                    method_version,
                    dump(config),
                ),
            ).fetchone()[0]

    def abort_unfinished_runs(self, symbol, older_than_minutes):
        """Fail calculations left 'running' by a killed process (status CHECK has no 'aborted'); returns the count."""
        cutoff = (
            (datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes))
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        with self.write() as con:
            return con.execute(
                "UPDATE analytics_runs SET status='failed', error=COALESCE(error,'aborted: run did not finish') "
                "WHERE module=? AND symbol=? AND status='running' AND calculated_at<?",
                (MODULE, symbol, cutoff),
            ).rowcount

    def finish_run(
        self, run_id, status, *, as_of=None, trading_date=None, summary=None, error=None
    ):
        with self.write() as con:
            con.execute(
                "UPDATE analytics_runs SET status=?, as_of=?, trading_date=?, summary=?, error=? WHERE id=?",
                (status, as_of, trading_date, dump(summary or {}), error, run_id),
            )

    def save(self, run_id, points, forwards):
        def values(row, columns):
            return tuple(
                dump(row.get(c)) if c in JSON_COLUMNS else row.get(c) for c in columns
            )

        with self.write() as con:
            con.executemany(
                f"INSERT INTO volatility_points({','.join(POINT_COLUMNS)}) VALUES ({','.join('?' * len(POINT_COLUMNS))})",
                [
                    values(dict(p, analytics_run_id=run_id), POINT_COLUMNS)
                    for p in points
                ],
            )
            con.executemany(
                f"INSERT INTO volatility_forwards({','.join(FORWARD_COLUMNS)}) "
                f"VALUES ({','.join('?' * len(FORWARD_COLUMNS))})",
                [
                    values(dict(f, analytics_run_id=run_id), FORWARD_COLUMNS)
                    for f in forwards
                ],
            )

    def save_skew(self, run_id, rows):
        """Append skew rows (options/volatility/skew.py); an existing run/future/method row is kept."""
        stamp = now_iso()
        with self.write() as con:
            con.executemany(
                f"INSERT OR IGNORE INTO volatility_skew({','.join(SKEW_COLUMNS)}) VALUES ({','.join('?' * len(SKEW_COLUMNS))})",
                [
                    tuple(
                        dump(row.get(c)) if c == "diagnostics" else row.get(c)
                        for c in SKEW_COLUMNS
                    )
                    for row in (
                        dict(r, analytics_run_id=run_id, calculated_at=stamp)
                        for r in rows
                    )
                ],
            )

    # Reads for publishing --------------------------------------------------------------
    def runs(self, symbol, since=None, statuses=("ok", "partial")):
        sql = (
            "SELECT * FROM analytics_runs WHERE NOT EXISTS ("
            "SELECT 1 FROM option_snapshot_runs r WHERE r.id = analytics_runs.snapshot_run_id "
            f"AND (NOT {PUBLISHED_RUN_SQL} OR r.status NOT IN ('ok','partial'))) "
            f"AND module=? AND symbol=? AND status IN ({','.join('?' * len(statuses))})"
            + (" AND as_of>=?" if since else "")
            + " ORDER BY as_of, id"
        )
        return [
            dict(r)
            for r in self.db.execute(
                sql, (MODULE, symbol, *statuses, *((since,) if since else ()))
            )
        ]

    def last_attempt(self, symbol):
        row = self.db.execute(
            "SELECT * FROM analytics_runs WHERE module=? AND symbol=? ORDER BY id DESC LIMIT 1",
            (MODULE, symbol),
        ).fetchone()
        return dict(row) if row else None

    def points(self, run_ids):
        return self._rows("volatility_points", run_ids)

    def point_summaries(self, run_ids):
        return self._rows("volatility_points", run_ids, SUMMARY_COLUMNS)

    def skews(self, run_ids, method_version):
        """{run id: {future con id: skew row}} for one skew method version."""
        rows = self._rows(
            "volatility_skew",
            run_ids,
            order="future_con_id",
            where=("method_version = ?", (method_version,)),
        )
        return {
            run: {r["future_con_id"]: r for r in items} for run, items in rows.items()
        }

    def forwards(self, run_ids):
        return self._rows("volatility_forwards", run_ids)

    def _rows(self, table, run_ids, columns=None, order="tenor_rank", where=None):
        with self.db.reading():
            return self._read_rows(table, run_ids, columns, order, where)

    def _read_rows(self, table, run_ids, columns, order, where):
        run_ids = list(run_ids)
        result = {}
        select = ",".join(columns) if columns else "*"
        extra, params = (f" AND {where[0]}", tuple(where[1])) if where else ("", ())
        for start in range(0, len(run_ids), 500):  # bounded parameter lists
            chunk = run_ids[start : start + 500]
            for r in self.db.execute(
                f"SELECT {select} FROM {table} WHERE analytics_run_id IN "
                f"({','.join('?' * len(chunk))}){extra} ORDER BY {order}",
                (*chunk, *params),
            ):
                row = dict(r)
                for column in JSON_COLUMNS & row.keys():
                    row[column] = json.loads(row[column] or "null")
                result.setdefault(row["analytics_run_id"], []).append(row)
        return result

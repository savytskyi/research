"""Read collector row counts for one synchronization step."""


class RunLogCursor:
    """Rows appended to the collector run log (lib.common.append_run_log: table run_log in system.sqlite, formerly
    logs/sync_runs.csv) during a step: the rows whose id is above the highest id seen when the cursor was made and,
    when ``run_id``/``step`` are given, that this step wrote (append_run_log records SR_RUN_ID/SR_STEP), so rows
    of steps in other, concurrently running tiers are not counted."""

    def __init__(self, root, run_id=None, step=None):
        import backend.storage as storage

        self.storage = storage.for_root(root)
        self.run_id, self.step = run_id, step
        self.offset = self._top()

    def _rows(self, sql, args=()):
        if not self.storage.database("system").path.exists():
            return (
                [(0,)] if "MAX(id)" in sql else []
            )  # nothing logged yet; a reader never creates the database
        with self.storage.read("system") as con:
            return con.execute(sql, args).fetchall()

    def _top(self):
        try:
            return self._rows("SELECT COALESCE(MAX(id), 0) FROM run_log")[0][0]
        except (
            Exception
        ):  # run log unavailable: counts are reported as unknown, never fail the step
            return None

    def collect(self):
        if self.offset is None:
            self.offset = self._top()
            return None
        try:
            top = self._rows("SELECT COALESCE(MAX(id), 0) FROM run_log")[0][0]
            if self.run_id and self.step:
                rows = self._rows(
                    "SELECT id, status, new_rows, revised_rows FROM run_log WHERE id > ? AND id <= ? "
                    "AND run_id = ? AND step = ? ORDER BY id",
                    (self.offset, top, self.run_id, self.step),
                )
            else:
                rows = self._rows(
                    "SELECT id, status, new_rows, revised_rows FROM run_log WHERE id > ? AND id <= ? "
                    "ORDER BY id",
                    (self.offset, top),
                )
        except Exception:
            return None
        self.offset = top
        if not rows:
            return None
        return dict(
            datasets=len(rows),
            new_rows=sum(int(r[2] or 0) for r in rows),
            revised_rows=sum(int(r[3] or 0) for r in rows),
            errors=sum(r[1] in ("error", "failed") for r in rows),
        )

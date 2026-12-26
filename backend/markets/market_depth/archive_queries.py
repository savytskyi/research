"""Shared query helpers for Depth Archive history and analytics."""

from contextlib import contextmanager
from threading import Timer
from time import perf_counter

import duckdb


def event_db(threads=2):
    return duckdb.connect(config={"threads": threads, "memory_limit": "384MiB"})


@contextmanager
def bounded_events(deadline=None):
    """Interrupt a scheduled archive query without publishing partial results."""
    with event_db(1) as db:
        if deadline is None:
            yield db
            return
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError("Trade query reached its preparation time limit")
        timer = Timer(remaining, db.interrupt)
        timer.start()
        try:
            yield db
        except duckdb.InterruptException as exc:
            raise TimeoutError(
                "Trade query reached its preparation time limit"
            ) from exc
        finally:
            timer.cancel()
            timer.join()


def records(db, sql, parameters):
    cursor = db.execute(sql, parameters)
    names = [col[0] for col in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]

"""Assemble company research responses from stored statements, actions and daily closes."""

from datetime import UTC, date, datetime
import json

from .fundamentals import (
    add_metrics,
    next_earnings,
    periods_at,
    read_actions,
    read_statements,
)
from .quotes import MAX_AGE, archive_basis
from .valuation_history import daily_valuations, filing_valuations


def company_statements_as_of(store, instrument_id, as_of):
    periods = []
    if store.db.path.exists():
        with store.db.read() as con:
            if con.execute("""
                SELECT count(*) FROM information_schema.tables
                WHERE table_name = 'equity_company_periods'
            """).fetchone()[0]:
                periods = periods_at(read_statements(con, instrument_id), as_of)
    return dict(
        as_of=as_of,
        annual=[row for row in periods if row["frequency"] == "annual"],
        quarterly=[row for row in periods if row["frequency"] == "quarterly"],
    )


def stored_research(store, item):
    """One company's statements, issuer actions and daily closes from a single read."""
    if not store.db.path.exists():
        return None
    with store.db.read() as con:
        exists = con.execute("""
            SELECT count(*) FROM information_schema.tables WHERE table_name = 'equity_company_profiles'
        """).fetchone()[0]
        if not exists:
            return None
        record = con.execute(
            """
            SELECT profile, collected_at FROM equity_company_profiles WHERE instrument_id = ?
        """,
            [item.id],
        ).fetchone()
        if not record:
            return None
        statements = read_statements(con, item.id)
        actions = read_actions(con, item.id).get(item.id)
        series = next(
            (
                row
                for row in store.series(item.id, con=con)
                if row["interval"] == "1d" and row["basis"] == "split_adjusted"
            ),
            None,
        )
        bars = store.bars(item.id, series, 5000, con=con) if series else []
    return dict(
        profile=json.loads(record[0]),
        collected_at=record[1],
        statements=statements,
        actions=actions,
        series=series,
        bars=[
            dict(bar, **archive_basis(series["basis"], bar["observed_at"]))
            for bar in bars
        ],
    )


def company_response(store, item, *, quote=None):
    stored = stored_research(store, item)
    if stored is None:
        return dict(profile=None, annual=[], quarterly=[], actions=[], current={})
    collected_at = stored.pop("collected_at")
    profile, series, bars = stored["profile"], stored["series"], stored["bars"]
    if quote is None and bars:
        last = bars[-1]
        if datetime.now(UTC).date() - date.fromisoformat(last["date"]) <= MAX_AGE:
            quote = dict(last, provider=series["provider"])
    periods = periods_at(stored["statements"])
    current = add_metrics(
        periods,
        stored["actions"],
        quote=quote if profile.get("share_class_count", 1) == 1 else None,
    )
    at_filing = filing_valuations(**stored)
    for row in periods:
        row["filing_valuation"] = at_filing[row["frequency"], row["end"]]
    quarterly = [row for row in periods if row["frequency"] == "quarterly"]
    return dict(
        profile=profile,
        annual=[row for row in periods if row["frequency"] == "annual"],
        quarterly=quarterly,
        actions=[row for row in stored["actions"] or [] if "after" not in row],
        current=current,
        upcoming=next_earnings(profile, quarterly, datetime.now(UTC).date()),
        collected_at=collected_at.astimezone(UTC).isoformat(),
    )


def valuation_history_response(store, item):
    stored = stored_research(store, item)
    if stored is None:
        return dict(reason="company_not_collected", points=[])
    del stored["collected_at"]
    return daily_valuations(**stored)

"""Which stored order book snapshots may be used as a view of the market at their time.

A snapshot is dated by the moment it was saved. The exchange's own time shows how old it
was then. The archive keeps every snapshot as it was recorded. Readers that calculate
something use only validated ones, and readers that show the archive name the others.

    sample             validated: saved within ``MAX_EVENT_DELAY_MS`` of its exchange time
    exchange_clock     stale: further from its exchange time than that
    no_exchange_time   unknown age
    any other text     the feed itself was starting, stopped or broken

A step without any snapshot is missing and has no state.
"""

from .flow_decode import MAX_EVENT_DELAY_MS

VALIDATED = "sample"
STALE = "exchange_clock"
UNKNOWN_AGE = "no_exchange_time"
# The collector stores the exchange time of every Kraken book from here on. Earlier ones ran
# up to several minutes behind the trades. The books of the other venues were on time.
KRAKEN_DATED_FROM_MS = 1_797_853_860_000  # 21 December 2026, 11:51 UTC
WORDS = {
    VALIDATED: "validated",
    STALE: "stale: more than 10 seconds behind its exchange time",
    UNKNOWN_AGE: "unknown age: saved without its exchange time",
}


def needs_exchange_time(instrument):
    return instrument.startswith("kraken:")


def book_state(columns, instrument=None):
    """SQL for the state of a stored book. ``columns`` are those of its files.

    Without ``instrument`` the rule reads the ``instrument`` column of each row.
    """
    status = "coalesce(status, 'sample')" if "status" in columns else "'sample'"
    event = "event_ms" if "event_ms" in columns else "NULL::BIGINT"
    if instrument is None:
        undated = f"CASE WHEN starts_with(instrument, 'kraken:') THEN '{UNKNOWN_AGE}' ELSE '{VALIDATED}' END"
    else:
        undated = f"'{UNKNOWN_AGE if needs_exchange_time(instrument) else VALIDATED}'"
    return f"""CASE WHEN {status}<>'sample' THEN {status} WHEN {event} IS NULL THEN {undated}
        WHEN abs(time_ms - {event}) > {MAX_EVENT_DELAY_MS} THEN '{STALE}' ELSE '{VALIDATED}' END"""


def undated_part(instrument, start_ms):
    """What a view of the raw archive must say about its Kraken snapshots, or None."""
    if needs_exchange_time(instrument) and start_ms < KRAKEN_DATED_FROM_MS:
        return dict(state=UNKNOWN_AGE, before_ms=KRAKEN_DATED_FROM_MS)
    return None

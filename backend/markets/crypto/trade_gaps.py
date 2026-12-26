"""Restore Kraken perpetual trades that the live feed did not deliver.

Kraken publishes every execution of a listing without a time limit. The records carry no
sequence ID, so a stored trade is recognised by its millisecond, side, price and size.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal

import duckdb
import requests

from backend.common.common import ROOT, atomic_write_json, load_json
from .catalog import instruments, now_ms, selection
from .flow_decode import trade
from .flow_routes import regular_flow_items
from .flow_storage import FlowStorage
from .http import PublicApi, Throttled
from .model import DAY, HOUR, MINUTE

EXECUTIONS = "https://futures.kraken.com/api/history/v3/market/{symbol}/executions"
SPACING = {"public": 1.2}
# The feed can deliver trades minutes late. Compare only what had time to arrive.
SETTLE = 20 * MINUTE
# Compared at once. A recurring run catches up at most this much per listing.
SPAN = 6 * HOUR
KEEP_CHECKS = 7 * DAY
# Kraken can publish executions late. After this, an unmatched window no longer holds up later ones.
RETRY_UNMATCHED = DAY


class UnmatchedTrades(ValueError):
    """Stored trades are absent from Kraken's executions."""


def supported(item):
    return item.exchange == "kraken" and item.market == "perp"


def executions(api, item, start, end):
    """Pages of published trades in [start, end), identified by Kraken's execution UID."""
    params = dict(since=start, before=end, sort="asc", count=1000)
    seen = set()
    while True:
        data = api.query(EXECUTIONS.format(symbol=item.symbol), params=params)
        fills = [
            element["event"]["Execution"]["execution"] for element in data["elements"]
        ]
        yield [
            trade(
                fill["uid"],
                fill["timestamp"],
                fill["takerOrder"]["direction"].lower(),
                fill["price"],
                fill["quantity"],
            )
            for fill in fills
            if start <= fill["timestamp"] < end
        ]
        token = data.get("continuationToken")
        if not token:
            return
        if token in seen:
            raise ValueError("Kraken execution cursor did not advance")
        seen.add(token)
        params = {**params, "continuation_token": token}


def content(time_us, side, price, quantity):
    return (
        time_us // 1000,
        side,
        Decimal(price).normalize(),
        Decimal(quantity).normalize(),
    )


def stored_trades(st, item, start, end):
    with st.read_lock([item.exchange]):
        files = st.files(item.exchange, "trades", start, end)
        if not files:
            return Counter()
        with duckdb.connect() as con:
            rows = con.execute(
                """
                SELECT unnest(any_value(struct_pack(time_us, side, price, quantity)))
                FROM read_parquet(?) WHERE instrument = ? AND time_us >= ? AND time_us < ?
                GROUP BY id
                """,
                [files, item.id, start * 1000, end * 1000],
            ).fetchall()
    return Counter(content(*row) for row in rows)


def restore(st, api, item, start, end):
    """Append the published trades missing from [start, end). Stored rows stay as they are.

    Raises without writing when a stored trade was never published, because the two
    records then cannot be matched safely.
    """
    published = {
        row["id"]: row for page in executions(api, item, start, end) for row in page
    }
    stored = stored_trades(st, item, start, end)
    unmatched = stored.copy()
    missing = []
    for row in published.values():
        key = content(row["time_us"], row["side"], row["price"], row["quantity"])
        if unmatched[key] > 0:
            unmatched[key] -= 1
        else:
            missing.append(row)
    unknown = sum(unmatched.values())
    if unknown:
        raise UnmatchedTrades(
            f"{item.id}: {unknown} stored trades are absent from Kraken's executions"
        )
    if missing:
        st.append(item, "trades", missing)
    return dict(
        start=start,
        end=end,
        published=len(published),
        stored=stored.total(),
        restored=len(missing),
    )


def check_recent(root, *, clock=now_ms):
    """Compare the trades recorded since the last check. Returns failures for the run status."""
    items = [
        item
        for item, trades, _ in regular_flow_items(
            instruments(root).values(), selection(root)
        ).values()
        if trades and supported(item)
    ]
    path = root / "state" / "crypto_kraken_trades.json"
    try:
        state = load_json(path)
    except (FileNotFoundError, ValueError):
        state = {}
    now = clock()
    ready = (now - SETTLE) // MINUTE * MINUTE
    st = FlowStorage(root)
    failures = []
    with requests.Session() as session:
        api = PublicApi(session, SPACING)
        for item in items:
            entry = state.setdefault(
                item.id, dict(checked_until=ready - HOUR, checks=[])
            )
            start = entry["checked_until"]
            end = min(ready, start + SPAN)
            if end <= start:
                continue
            try:
                check = restore(st, api, item, start, end)
            except (
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
            ) as error:
                entry["error"] = str(error)
                failures.append(f"{item.id} trades: {error}")
                if isinstance(error, Throttled):
                    break
                if isinstance(error, UnmatchedTrades) and end <= now - RETRY_UNMATCHED:
                    # Nothing was written. Keep the window on record for a manual run with --since.
                    entry.setdefault("unresolved", []).append(
                        dict(start=start, end=end, error=str(error))
                    )
                    entry["checked_until"] = end
                continue
            entry.pop("error", None)
            entry["checked_until"] = end
            entry["checks"] = [
                old for old in entry["checks"] if old["end"] > now - KEEP_CHECKS
            ] + [check]
    atomic_write_json(state, path)
    return failures


def utc_time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return int(stamp.timestamp() * 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instrument")
    parser.add_argument("--since", type=utc_time, required=True, help="UTC start")
    parser.add_argument("--until", type=utc_time, help="Exclusive UTC end")
    args = parser.parse_args()
    item = instruments(ROOT).get(args.instrument)
    if item is None or not supported(item):
        parser.error("Choose a Kraken perpetual listing")
    end = min(args.until or now_ms(), now_ms() - SETTLE)
    if end <= args.since:
        parser.error("--until must be after --since and at least 20 minutes ago")
    st = FlowStorage(ROOT)
    totals = Counter()
    with requests.Session() as session:
        api = PublicApi(session, SPACING)
        start = args.since
        while start < end:
            stop = min(start // SPAN * SPAN + SPAN, end)
            result = restore(st, api, item, start, stop)
            totals.update(
                {key: result[key] for key in ("published", "stored", "restored")}
            )
            window = datetime.fromtimestamp(start / 1000, timezone.utc)
            print(
                f"{window:%Y-%m-%d %H:%M} {item.id}: {result['published']:,} published, "
                f"{result['stored']:,} stored, {result['restored']:,} restored",
                flush=True,
            )
            start = stop
    print(
        f"{item.id}: restored {totals['restored']:,} of {totals['published']:,} trades"
    )


if __name__ == "__main__":
    main()

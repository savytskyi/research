"""IBKR historical bars for event reactions, through the existing options.ibkr.IbkrGateway session
(read-only, live-account guard, reconnects; host/port from config/options.json and .env).

  discover  reqContractDetails(Future(..., includeExpired=True)) per product -> contract cache.
            IBKR keeps expired futures for about two years; older events cannot be covered.
  plan      the cache keys the events need and that are not cached yet:
              intraday  1-minute TRADES bars of every leg for the event's trading session
              daily     daily TRADES bars per contract (settlement and next-day settlement)
  fetch     requests through the Pacer, one key at a time. Each outcome is committed at once,
            so an interrupted run loses nothing and a rerun continues where it stopped.
"""

from datetime import datetime, timedelta, timezone
import logging

from backend.markets.options.models import GatewayError
from backend.markets.pricing.ibkr_history import (
    HistoryGateway as HistoryGateway,
    classify,
)

from .bars import iso
from .contracts import SelectionError, expiry_of, select_legs
from .sessions import first_settlement_after, next_session, session_end, trading_session

log = logging.getLogger("events.reactions.history")


# Planning -------------------------------------------------------------------------------------------
def anchor_of(row, order):
    """(UTC instant, basis) of the event: the first of ``order`` (released_at, scheduled_at) that is set."""
    for field in order:
        if row[field]:
            return datetime.fromisoformat(row[field].replace("Z", "+00:00")), field
    return None, None


def plan(events, catalog, cfg, cache, now, *, retry=()):
    """Requests still needed for ``events`` (rows with id/released_at/scheduled_at). Returns (requests, skipped)."""
    bars, products = cfg["bars"], cfg["products"]
    order = cfg["reaction"]["anchor"]
    delay = timedelta(minutes=bars.get("settle_delay_minutes", 30))
    intraday, daily, skipped = {}, {}, []
    expiry = {
        f.con_id: expiry_of(f, products.get(p, {}))
        for p, fs in catalog.items()
        for f in fs
    }
    for row in events:
        anchor, _ = anchor_of(row, order)
        if anchor is None:
            skipped.append((row["id"], "no event time"))
            continue
        try:
            legs = select_legs(catalog, products, anchor)
        except SelectionError as error:
            skipped.append((row["id"], f"{error.reason}: {error}"))
            continue
        session = trading_session(anchor)
        end = session_end(session)
        if end + delay > now:
            skipped.append((row["id"], "event session not finished"))
            continue
        settle = first_settlement_after(anchor)
        needed = next_session(settle)
        for leg in legs.values():
            con_id = leg["con_id"]
            key = (
                con_id,
                bars["intraday_size"],
                bars["what_to_show"],
                session.isoformat(),
            )
            if not cache.is_cached(*key, retry=retry):
                intraday[key] = dict(
                    con_id=con_id,
                    bar_size=key[1],
                    what=key[2],
                    session=key[3],
                    end=end,
                    duration=bars["intraday_duration"],
                    label=f"{leg['local_symbol']} {session} 1m",
                )
            # Daily bars through the later of the two settlements, capped at the contract's last session and
            # at the last session already closed; an expired contract therefore needs one request ever. A daily
            # bar requested while its session still trades (14:30-17:00) would cache a last trade, not the settle.
            last = min(needed, expiry[con_id].date())
            while session_end(last) + delay > now:
                last -= timedelta(days=1)
            through = daily.get(con_id, {}).get("through")
            if through is None or last > through:
                daily[con_id] = dict(through=last, label=leg["local_symbol"])
    requests = list(intraday.values())
    for con_id, item in sorted(daily.items()):
        if (
            cache.daily_covered(
                con_id, bars["daily_size"], bars["what_to_show"], item["through"]
            )
            and "daily" not in retry
        ):
            continue
        requests.append(
            dict(
                con_id=con_id,
                bar_size=bars["daily_size"],
                what=bars["what_to_show"],
                session=f"through:{item['through'].isoformat()}",
                end=session_end(item["through"]),
                duration=bars["daily_duration"],
                label=f"{item['label']} daily through {item['through']}",
            )
        )
    return requests, skipped


# Fetching -------------------------------------------------------------------------------------------
def fetch(
    gateway,
    cache,
    requests,
    pacer,
    *,
    attempts=3,
    max_requests=None,
    clock=None,
    progress=None,
):
    """Execute planned requests in order, honouring the pacer. Never raises for one bad request."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    summary = dict(
        planned=len(requests),
        sent=0,
        ok=0,
        empty=0,
        errors=0,
        not_entitled=0,
        pacing_violations=0,
        stopped=None,
    )
    for index, request in enumerate(requests):
        if max_requests is not None and summary["sent"] >= max_requests:
            summary["stopped"] = (
                f"request budget of {max_requests} reached; {len(requests) - index} left for the next run"
            )
            break
        status, message, bars = "error", None, []
        for _ in range(max(1, attempts)):
            pacer.wait()
            summary["sent"] += 1
            try:
                bars, errors = gateway.historical_bars(
                    request["con_id"],
                    request["end"],
                    request["duration"],
                    request["bar_size"],
                    request["what"],
                )
            except GatewayError as exc:
                status, message = "error", str(exc)
                if not gateway.is_connected():
                    summary["stopped"] = f"IBKR connection lost: {exc}"
                    break
                continue
            status, message = classify(bars, errors)
            if status != "pacing":
                break
            summary["pacing_violations"] += 1
            pacer.violation()
        if status == "pacing":
            status = "error"
        cache.record(
            request["con_id"],
            request["bar_size"],
            request["what"],
            request["session"],
            status,
            bars if status == "ok" else [],
            end_at=iso(request["end"]),
            duration=request["duration"],
            error=message,
            now=clock(),
        )
        summary[
            "ok"
            if status == "ok"
            else "empty"
            if status == "empty"
            else "not_entitled"
            if status == "not_entitled"
            else "errors"
        ] += 1
        if progress:
            progress(index + 1, len(requests), request, status, len(bars))
        if summary["stopped"]:
            break
    summary["paced_seconds"] = round(pacer.waited, 1)
    return summary


def discover(gateway, cache, products, now):
    """Refresh the contract cache from IBKR (expired contracts included). Returns {product: count | error}."""
    found = {}
    for product, spec in products.items():
        try:
            futures = gateway.listed_futures(spec)
            cache.upsert_contracts(
                product,
                [
                    f
                    for f in futures
                    if not spec.get("trading_class")
                    or f.trading_class == spec["trading_class"]
                ],
                now,
            )
            found[product] = len(futures)
        except GatewayError as exc:
            found[product] = f"error: {exc}"
    return found

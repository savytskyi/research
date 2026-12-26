"""Equities data, bounded price refreshes, and collection controls."""

from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from .catalog import load_catalog, load_universe, research_config

DAY = timedelta(days=1)

KINDS = ("stock", "etf", "index")


def listing(item):
    return asdict(item)


def series_key(item):
    return ":".join(item[k] for k in ("provider", "basis", "session", "reference"))


def response(root, endpoint, params):
    catalog = (
        load_catalog(root / "config/equities.json")
        if (root / "config/equities.json").exists()
        else load_catalog()
    )
    if endpoint == "instruments":
        query = params.get("q", "").casefold().split()
        companies = research_config(root / "config")
        research_only = params.get("coverage") == "research"
        kind = params.get("kind", "")
        if kind and kind not in KINDS:
            return 400, {"error": "Unknown instrument type"}
        try:
            page = int(params.get("page", "1"))
        except ValueError:
            page = 0
        if not 1 <= page <= 10000:
            return 400, {"error": "Invalid catalog page"}
        items = []
        for item in sorted(catalog.values(), key=lambda row: (row.symbol, row.venue)):
            if research_only and item.id not in companies:
                continue
            company = companies.get(item.id, {})
            terms = " ".join(
                (
                    item.symbol,
                    item.name,
                    item.venue,
                    item.id,
                    company.get("sector", ""),
                    company.get("country", ""),
                    company.get("cik", ""),
                    *(ref.value for ref in item.references.values()),
                )
            ).casefold()
            if (not kind or item.kind == kind) and all(word in terms for word in query):
                items.append(item)
        if query:
            items.sort(
                key=lambda item: (
                    item.symbol.casefold() != " ".join(query),
                    not item.symbol.casefold().startswith(query[0]),
                )
            )
        size = 25
        start = (page - 1) * size
        return 200, {
            "instruments": [
                dict(listing(item), research=item.id in companies)
                for item in items[start : start + size]
            ],
            "total": len(items),
            "page": page,
            "page_size": size,
        }
    if endpoint == "peers":
        from .peers import peer_response, read_snapshot

        if params.get("id") not in catalog:
            return 404, {"error": "Instrument not found"}
        if (snapshot := read_snapshot(root)) is not None:
            return 200, peer_response(root, catalog, catalog[params["id"]], snapshot)
    from backend.storage import LockTimeout, StorageUnavailable

    try:
        return stored_response(root, catalog, endpoint, params)
    except (LockTimeout, StorageUnavailable):
        return 503, {"error": "Equity storage is unavailable"}


def stored_response(root, catalog, endpoint, params):
    from backend.storage import for_root

    from . import collection
    from .store import EquityStore

    if endpoint == "etfs":
        from .etfs import get

        return get(root, catalog, params)
    if endpoint == "ownership":
        from .ownership import get

        return get(root, catalog, params)
    if endpoint == "options":
        from .options_api import get

        return get(root, catalog, params)
    if endpoint in ("earnings", "earnings/refresh"):
        from .earnings_reactions import earnings_response

        period_end = params["periodEnd"] if endpoint == "earnings/refresh" else None
        return earnings_response(
            root, catalog, EquityStore(for_root(root)), params, period_end=period_end
        )
    if endpoint == "index-breadth":
        from .index_breadth import get

        return get(
            root, catalog, EquityStore(for_root(root)), params.get("symbol", "SPX")
        )
    if endpoint == "market":
        from .market import market_response

        return 200, market_response(
            EquityStore(for_root(root)),
            catalog,
            load_universe(root / "config"),
            root=root,
        )
    if endpoint == "volatility":
        from .volatility import DEFAULT_LOOKBACK, eligible, view

        ids = list(dict.fromkeys(params["ids"].split(","))) if params.get("ids") else []
        if len(ids) > 5 or any(
            key not in catalog or not eligible(catalog[key]) for key in ids
        ):
            return 400, {"error": "Select up to five mapped stocks or ETFs"}
        try:
            percentile = int(params.get("percentile", DEFAULT_LOOKBACK))
            rank = int(params.get("rank", DEFAULT_LOOKBACK))
            if not all(2 <= days <= 504 for days in (percentile, rank)):
                raise ValueError("lookback out of range")
        except ValueError:
            return 400, {
                "error": "Lookbacks must be between 2 and 504 trading sessions"
            }
        return 200, view(
            root, EquityStore(for_root(root)), catalog, ids, percentile, rank
        )
    if endpoint == "collection":
        store = EquityStore(for_root(root))
        current, jobs = {}, []
        if store.db.path.exists():
            with store.db.read() as con:
                current = collection.settings(store, con=con)
                jobs = collection.jobs(store, con=con)
        policies = [
            dict(policy, symbol=catalog[item_id].symbol)
            for item_id, policy in current.items()
            if item_id in catalog
        ]
        path = root / "config/equities.json"
        if path.exists():
            defaults = collection.default_policies(root)
            for item_id in (defaults.keys() & catalog.keys()) - current.keys():
                policy = collection.default_settings(root, item_id, defaults)
                if policy["enabled"]:
                    policies.append(dict(policy, symbol=catalog[item_id].symbol))
        result = dict(
            settings=sorted(
                policies, key=lambda row: (-row["priority"], row["symbol"])
            ),
            jobs=jobs,
            **operational_state(root),
        )
        return 200, result
    if endpoint == "manage":
        return manage(root, catalog, params)
    if endpoint not in (
        "instrument",
        "instrument/refresh",
        "live",
        "research",
        "valuation-history",
        "peers",
    ):
        return 404, {"error": "Equities endpoint not found"}
    item = catalog.get(params.get("id"))
    if item is None:
        return 404, {"error": "Instrument not found"}
    store = EquityStore(for_root(root))
    if endpoint == "peers":
        from .peers import peer_response, stored_data

        return 200, peer_response(
            root, catalog, item, stored_data(store, datetime.now(UTC))
        )
    if endpoint == "valuation-history":
        from .research import valuation_history_response

        return 200, valuation_history_response(store, item)
    if endpoint == "research":
        from .research import company_response, company_statements_as_of

        if "asOf" in params:
            cutoff = params["asOf"]
            try:
                day = date.fromisoformat(cutoff)
                if (
                    str(day) != cutoff
                    or day > datetime.now(ZoneInfo("America/New_York")).date()
                ):
                    raise ValueError
            except (TypeError, ValueError):
                return 400, {
                    "error": "Choose an SEC filing date in YYYY-MM-DD format through today"
                }
            return 200, company_statements_as_of(store, item.id, cutoff)

        from .quotes import latest_quotes
        from .sessions import latest_daily_session

        now = datetime.now(UTC)
        quote = latest_quotes(root, now).get(item.id)
        result = company_response(store, item, quote=quote)
        known_price = (quote or {}).get("date") or result["current"].get(
            "price_date", ""
        )
        result["price_refresh_needed"] = bool(
            result["profile"] and known_price < str(latest_daily_session(now))
        )
        return 200, result
    interval = params.get("interval", "1d")
    if interval not in ("1d", "1m"):
        return 400, {"error": "Unknown bar interval"}
    policy = collection.default_settings(root, item.id)
    if endpoint == "live":
        live = dict(stream=None, quote=None)
        if store.db.path.exists():
            with store.db.read() as con:
                live_detail(store, item, live, con)
        return 200, live
    has_research = item.id in research_config(root / "config")
    result = dict(
        instrument=dict(listing(item), research=has_research),
        series=[],
        selected=None,
        bars=[],
        collection=policy,
        jobs=[],
        gaps=[],
        stream=None,
        quote=None,
        timeliness="historical_unverified_latency",
    )
    from .benchmarks import shared_closes, shared_daily

    now = datetime.now(UTC)
    window = None
    if days := params.get("days"):
        from .on_demand import DAILY_RANGES, requested_window

        if days not in set(map(str, DAILY_RANGES)) | {"all"}:
            return 400, {"error": "Unknown chart range"}
        if days != "all":
            window = requested_window(item, interval, int(days), now)
    benchmark = shared_daily(root).get(item.id)
    key = params.get("series")
    if benchmark and interval == "1d" and not key:
        result["benchmark_closes"] = [
            [row["date"], row["close"]]
            for row in shared_closes(root, benchmark)
            if not window or str(window.start) <= row["date"] < str(window.end)
        ]
    if not read_instrument(store, item, interval, window, key, result):
        return 404, {"error": "Equity price series not found"}
    if window and not (benchmark and interval == "1d" and not key):
        from .on_demand import missing_windows, refresh

        if missing_windows(item, interval, window, result["bars"], now):
            result.setdefault("price_status", "needs refresh")
            if endpoint == "instrument/refresh":
                result["price_status"] = refresh(
                    root,
                    store,
                    item,
                    interval,
                    window,
                    result["bars"],
                    result["selected"],
                    now,
                    explicit=bool(key),
                )
                if result["price_status"] == "updated":
                    read_instrument(store, item, interval, window, key, result)
    return 200, result


def read_instrument(store, item, interval, window, key, result):
    if not store.db.path.exists():
        return not key
    with store.db.read() as con:
        detail(store, item, result, con)
        result["series"] = [
            dict(row, key=series_key(row)) for row in store.series(item.id, con=con)
        ]
        candidates = [s for s in result["series"] if s["interval"] == interval]
        if key:
            result["selected"] = next((s for s in candidates if s["key"] == key), None)
            if result["selected"] is None:
                return False
        else:
            expected = "index_level" if item.kind == "index" else "split_adjusted"
            result["selected"] = next(
                (s for s in candidates if s["basis"] == expected), None
            )
        if result["selected"]:
            if result["selected"]["adjustment_pending"]:
                result["price_status"] = "adjustment reconciliation pending"
            result["bars"] = store.bars(
                item.id,
                result["selected"],
                2000 if interval == "1d" else 3000,
                window.start if window else None,
                window.end if window else None,
                con=con,
            )
    return True


def operational_state(root):
    from backend.common.common import read_json

    report = read_json(root / "reports/source_status.json", {}) or {}
    source = next(
        (row for row in report.get("sources", []) if row["id"] == "equity_market"), {}
    )
    historical = read_json(root / "state/equity_market.json", {}) or {}
    cooldowns = read_json(root / "state/equity_market_cooldowns.json", {}) or {}
    now = datetime.now(UTC).timestamp()
    return dict(
        next_collection=(source.get("schedule") or {}).get("next_attempt_at"),
        providers=historical.get("providers", {}),
        provider_attempts={
            key: row.get("provider_attempts", {})
            for key, row in historical.get("series", {}).items()
        },
        cooldowns={key: value for key, value in cooldowns.items() if value > now},
        fmp_probe=read_json(root / "state/equity_fmp_probe.json", {}) or {},
    )


def detail(store, item, result, con):
    from . import collection

    result["collection"] = collection.settings(store, con=con).get(
        item.id, result["collection"]
    )
    result["jobs"] = collection.jobs(store, item.id, con=con)
    result["gaps"] = [
        dict(
            provider=provider,
            interval=interval,
            missing=missing,
            sessions=sessions,
            first=first,
            last=last,
        )
        for provider, interval, missing, sessions, first, last in store.read_rows(
            """
        SELECT provider, interval, sum(missing), count(*), min(session_date), max(session_date)
        FROM equity_gaps WHERE instrument_id = ? GROUP BY provider, interval
    """,
            [item.id],
            con=con,
        )
    ]
    result["gap_dates"] = [
        dict(provider=provider, interval=interval, date=day, missing=missing)
        for provider, interval, day, missing in store.read_rows(
            """
        SELECT provider, interval, session_date, missing FROM equity_gaps
        WHERE instrument_id = ? ORDER BY session_date DESC LIMIT 50
    """,
            [item.id],
            con=con,
        )
    ]
    live_detail(store, item, result, con)


def live_detail(store, item, result, con):
    status = store.read_rows(
        "SELECT status, feed, error, checked_at FROM equity_stream_status WHERE instrument_id = ?",
        [item.id],
        con=con,
    )
    if status:
        state, feed, error, at = status[0]
        if state != "disconnected" and (datetime.now(UTC) - at).total_seconds() > 30:
            state = "stale"
        from .stream import session_state

        result["stream"] = dict(
            status=state,
            session=session_state(item, datetime.now(UTC)),
            feed=feed,
            error=error,
            checked_at=at.isoformat(),
        )
    quotes = store.read_rows(
        """
        SELECT received_at, trade_at, feed, bid, ask, last FROM equity_quote_observations
        WHERE instrument_id = ? ORDER BY received_at DESC LIMIT 1
    """,
        [item.id],
        con=con,
    )
    if quotes:
        at, trade, feed, bid, ask, last = quotes[0]
        age = max(0, (datetime.now(UTC) - at).total_seconds())
        result["quote"] = dict(
            received_at=at.isoformat(),
            trade_at=trade.isoformat() if trade else None,
            feed=feed,
            bid=bid,
            ask=ask,
            last=last,
            age_seconds=round(age),
            stale=age > 30,
        )


def manage(root, catalog, body):
    from backend.storage import for_root

    from . import collection
    from .store import EquityStore

    if not isinstance(body, dict) or not isinstance(body.get("id"), str):
        return 400, {"error": "Expected an instrument and collection action"}
    item = catalog.get(body["id"])
    if item is None:
        return 404, {"error": "Instrument not found"}
    if not item.references.keys() & {"ibkr", "fmp"}:
        return 400, {"error": "No historical provider mapping for this listing"}
    action = body.get("action")
    if action in ("options-settings", "options-capture"):
        from .options_api import manage as manage_options

        return manage_options(root, catalog, item, body)
    now = datetime.now(UTC)
    if action == "volatility" and set(body) == {"id", "action"}:
        from .volatility import eligible, refresh

        if not eligible(item):
            return 400, {
                "error": "Underlying IV requires a stock or ETF with an IBKR mapping"
            }
        return 200, refresh(root, EquityStore(for_root(root)), item, now)
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    if action == "settings" and set(body) == {"id", "action", *collection.SETTINGS[1:]}:
        row = dict(
            instrument_id=item.id, **{key: body[key] for key in collection.SETTINGS[1:]}
        )
        intervals, priority = row["intervals"], row["priority"]
        if (
            any(
                type(row[key]) is not bool
                for key in ("enabled", "stream_quotes", "stream_minutes")
            )
            or type(priority) is not int
            or not 0 <= priority <= 100
            or not isinstance(intervals, list)
            or not all(i in collection.INTERVALS for i in intervals)
            or len(set(intervals)) != len(intervals)
            or (row["stream_minutes"] and "1m" not in intervals)
        ):
            return 400, {"error": "Invalid intervals, streaming selection or priority"}
        if "ibkr" not in item.references and (
            row["stream_quotes"] or row["stream_minutes"]
        ):
            return 400, {"error": "IBKR mapping is required for streaming"}
        if row["enabled"] and not (intervals or row["stream_quotes"]):
            return 400, {
                "error": "Select an interval or streaming quotes to enable collection"
            }
        store = EquityStore(for_root(root))
        collection.put_settings(store, row)
        return 200, {"collection": row}
    if action == "backfill" and set(body) <= {
        "id",
        "action",
        "interval",
        "from",
        "through",
    }:
        if "ibkr" not in item.references:
            return 400, {"error": "IBKR mapping is required for archive backfills"}
        interval = body.get("interval")
        if interval not in collection.INTERVALS:
            return 400, {"error": "Choose a daily or minute backfill"}
        try:
            start = date.fromisoformat(body["from"]) if body.get("from") else None
            through = (
                date.fromisoformat(body["through"])
                if body.get("through")
                else today - DAY
            )
            if through >= today or (
                start and (start < date(1900, 1, 1) or start > through)
            ):
                raise ValueError("invalid range")
        except (ValueError, TypeError):
            return 400, {"error": "Choose dates through the prior exchange date"}
        store = EquityStore(for_root(root))
        policy = collection.settings(store).get(
            item.id, collection.default_settings(root, item.id)
        )
        if not policy["enabled"] or interval not in policy["intervals"]:
            return 409, {
                "error": "Enable collection for this interval before queuing a backfill"
            }
        collection.queue(store, item, interval, start, through + DAY, now)
        return 202, {"jobs": collection.jobs(store, item.id)}
    return 400, {"error": "Unknown or incomplete collection action"}


def main():
    root, endpoint, params = sys.argv[1:]
    payload = json.loads(params)
    status, body = response(Path(root), endpoint, payload)
    options = endpoint == "options" or (
        endpoint == "manage" and str(payload.get("action")).startswith("options-")
    )

    def encode(value):
        return (
            value.astimezone(UTC).isoformat()
            if options and isinstance(value, datetime)
            else str(value)
        )

    print(json.dumps(dict(status=status, body=body), default=encode, allow_nan=False))


if __name__ == "__main__":
    main()

"""Underlying IV history and same-session comparisons with trailing realized volatility."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
import json
from math import log
from statistics import stdev

from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json
from backend.common.common import read_json

from backend.markets.options.volatility.metrics import annualize, relative_range

from . import adjustment
from .broker import BrokerDeferred
from .collection import publish_bars
from .catalog import research_config
from .providers import Unavailable, Window
from .sessions import calendar, latest_daily_session

DEFAULT_LOOKBACK = 252
LOOKBACK_PRESETS = (20, 63, 126, DEFAULT_LOOKBACK, 504)
IV_DATA = "OPTION_IMPLIED_VOLATILITY"
STATE = "state/equity_volatility.json"
SNAPSHOT = "state/equity_volatility_data.json"
CHARTS = "state/equity_volatility_charts.json"


def enabled(root):
    return (read_json(root / "config/equities.json", {}) or {}).get(
        "implied_volatility", {}
    )


def eligible(item):
    return (
        item.kind in ("etf", "stock", "index")
        and "ibkr" in item.references
        and item.id != "cboe-vix"
    )


def history(con, catalog, ids=None):
    if not con.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_name = 'equity_implied_volatility'"
    ).fetchone()[0]:
        return {}
    bindings = {
        key: item.references["ibkr"].value
        for key, item in catalog.items()
        if eligible(item) and (ids is None or key in ids)
    }
    if not bindings:
        return {}
    rows = con.execute(
        """
        SELECT instrument_id, reference, session_date, open, high, low, close
        FROM equity_implied_volatility WHERE instrument_id IN (SELECT unnest(?))
        ORDER BY session_date
    """,
        [list(bindings)],
    ).fetchall()
    result = defaultdict(list)
    for key, ref, day, opening, high, low, close in rows:
        if bindings[key] == ref:
            result[key].append((day, opening, high, low, close))
    return result


def exchange_days(first, last):
    for year in range(first.year, last.year + 1):
        for stamp in calendar(year).sessions_in_range(
            max(first, date(year, 1, 1)), min(last, date(year, 12, 31))
        ):
            yield stamp.date()


def iv_window(values, close, days):
    count = len(values)
    high, low = max(values), min(values)
    percentile = (
        100 * sum(value < close for value in values) / (days - 1)
        if count == days
        else None
    )
    rank = relative_range(close, low, high) if count == days else None
    return count, percentile, rank, high * 100, low * 100


def analytics(
    iv,
    prices,
    percentile_days=DEFAULT_LOOKBACK,
    rank_days=DEFAULT_LOOKBACK,
    *,
    full=True,
    presets=False,
):
    """Use exchange sessions as the time axis, with gaps counting against coverage."""
    if not iv:
        return None, []
    px = {
        date.fromisoformat(bar["date"]): bar["close"]
        for bar in prices
        if bar["close"] > 0
    }
    last = iv[-1][0]
    padding = max(percentile_days, rank_days, 31) * 2 + 20
    first = (iv[0][0] if full else last) - timedelta(days=padding)
    sessions = list(exchange_days(first, last))
    index = {day: i for i, day in enumerate(sessions)}
    closes = {day: close for day, _, _, _, close in iv}
    returns = [
        log(px[day] / px[prior]) if day in px and prior in px else None
        for prior, day in zip(sessions, sessions[1:])
    ]
    returns.insert(0, None)
    window_sizes = dict.fromkeys(
        (*LOOKBACK_PRESETS, percentile_days, rank_days)
        if presets
        else (percentile_days, rank_days)
    )
    points = []
    for day, opening, high, low, close in iv if full else iv[-1:]:
        if day not in index:
            continue
        i = index[day]

        def window(days):
            return [
                closes[d] for d in sessions[max(0, i - days + 1) : i + 1] if d in closes
            ]

        windows = {days: iv_window(window(days), close, days) for days in window_sizes}
        percentile_count, percentile, *_ = windows[percentile_days]
        rank_count, _, rank, high_close, low_close = windows[rank_days]

        def realized(days):
            values = returns[max(0, i - days + 1) : i + 1]
            count = sum(value is not None for value in values)
            return (annualize(stdev(values)) if count == days else None), count

        rv20, rv20_count = realized(20)
        rv30, rv30_count = realized(30)
        point = dict(
            date=str(day),
            open=opening * 100,
            high=high * 100,
            low=low * 100,
            iv=close * 100,
            iv_high=high_close,
            iv_low=low_close,
            iv_percentile=percentile,
            iv_rank=rank,
            percentile_count=percentile_count,
            rank_count=rank_count,
            rv20=rv20,
            rv30=rv30,
            rv20_count=rv20_count,
            rv30_count=rv30_count,
            iv_rv=close * 100 / rv30 if rv30 else None,
            vrp=close * 100 - rv30 if rv30 is not None else None,
        )
        for lag in (1, 5, 20):
            prior = closes.get(sessions[i - lag]) if i >= lag else None
            point[f"change_{lag}d"] = (
                100 * (close - prior) if prior is not None else None
            )
        if presets:
            point["lookbacks"] = windows
        points.append(point)
    if not points:
        return None, []
    return dict(
        points[-1],
        observations=len(iv),
        first=str(iv[0][0]),
        percentile_days=percentile_days,
        rank_days=rank_days,
    ), points if full else []


def write_iv(store, item, bars, collected_at):
    """The existing OHLC archive is the only store for native equity IV bars."""
    from backend.storage.ingest import upsert

    records = [
        dict(
            instrument_id=item.id,
            reference=item.references["ibkr"].value,
            session_date=bar.start_at.date(),
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            collected_at=collected_at,
        )
        for bar in bars
    ]
    if records:
        with store.db.write(priority="bulk") as con:
            upsert(
                con,
                "equity_implied_volatility",
                records,
                keys=["instrument_id", "reference", "session_date"],
                compare=["open", "high", "low", "close"],
            )


def collect_one(
    root,
    store,
    item,
    feed,
    now,
    *,
    expected=None,
    repair_iv=False,
    missing_iv_dates=None,
    fields=("iv", "price"),
):
    """Called under equity_sync.lock. Advance price and IV independently so partial runs can resume."""
    expected = expected or latest_daily_session(now, completed=True)
    through = expected + timedelta(days=1)
    path = root / STATE
    state = read_json(path, {}) or {}
    ref = item.references["ibkr"]
    prior = state.get(item.id, {})
    if prior.get("reference") != ref.value:
        prior = {}
    report = dict(
        prior, reference=ref.value, checked_at=now.isoformat(), expected=str(expected)
    )
    for key in fields:
        what = IV_DATA if key == "iv" else "TRADES"
        report[f"{key}_checked_at"] = now.isoformat()
        series = next(feed.series(item, "1d")) if key == "price" else None
        if report.get(f"{key}_through") == str(expected) and not (
            (key == "iv" and repair_iv)
            or (
                series
                and adjustment.needs_refresh(store, item, [(feed, ref, series)], now)
            )
        ):
            continue
        # The IBKR binding's configured chart start can be a UI onboarding date. The conId is the durable identity.
        last = report.get(f"{key}_through")
        start = (
            date.fromisoformat(last) - timedelta(days=10)
            if last
            else through - timedelta(days=366 * 5)
        )
        duration = None if last else "5 Y"
        if key == "iv" and missing_iv_dates:
            start, duration = min(missing_iv_dates), None
        if last and duration is None and (through - start).days > 365:
            start, duration = through - timedelta(days=366 * 5), "5 Y"
        basis_generation = (
            adjustment.generation(store, item, ref, series, now) if series else None
        )
        try:
            try:
                bars = feed.history(
                    item, ref, Window(start, through), now, what=what, duration=duration
                )
            except Unavailable as exc:
                if (
                    duration != "5 Y"
                    or "duration" not in str(exc).casefold()
                    or feed.blocked
                ):
                    raise
                start = through - timedelta(days=366)
                bars = feed.history(
                    item, ref, Window(start, through), now, what=what, duration="1 Y"
                )
        except Unavailable as exc:
            report[key] = dict(
                status="deferred" if isinstance(exc, BrokerDeferred) else "unavailable",
                reason=str(exc),
            )
            if key == "iv":
                break
            continue
        unique = {
            bar.start_at.date(): bar
            for bar in bars
            if start <= bar.start_at.date() < through
            and (
                key != "iv"
                or not missing_iv_dates
                or bar.start_at.date() in missing_iv_dates
            )
        }
        bars = [unique[day] for day in sorted(unique)]
        if not bars:
            report[key] = dict(status="empty")
            if key == "iv" and not last:
                break
            continue
        if key == "iv":
            write_iv(store, item, bars, now)
        else:
            store.register([item])
            try:
                publish_bars(
                    store,
                    item,
                    feed,
                    ref,
                    series,
                    bars,
                    now,
                    lambda: now,
                    basis_generation,
                )
            except Unavailable as exc:
                report[key] = dict(status="unavailable", reason=str(exc))
                continue
        last_day = str(bars[-1].start_at.date())
        report[f"{key}_through"] = max(last or "", last_day)
        report[key] = dict(
            status="ok" if report[f"{key}_through"] == str(expected) else "behind",
            observations=len(bars),
            first=str(bars[0].start_at.date()),
            last=last_day,
        )
    state[item.id] = report
    atomic_write_json(state, path)
    return report


def publish(root, store, catalog, *, configured_only=False):
    """Refresh the local dashboard projection in one read after committing new data."""
    from backend.storage.locks import try_flock

    lock = try_flock(
        store.db.storage.settings.lock_dir / "equity_iv_publish.lock", exclusive=True
    )
    if lock is None:
        return False
    try:
        return publish_charts(root, store, catalog, configured_only=configured_only)
    finally:
        lock.release()


def price_commit(store):
    try:
        return store.db.commit_marker().read_text().strip()
    except OSError:
        return None


def publish_charts(root, store, catalog, *, configured_only):
    from backend.storage import LockTimeout, StorageUnavailable
    from .store import daily_bars

    settings = enabled(root)
    commit = price_commit(store)
    try:
        with store.db.read() as con:
            observed = history(con, catalog, settings if configured_only else None)
            prices = (
                daily_bars(con, ids=list(observed), archive=True) if observed else {}
            )
    except (LockTimeout, StorageUnavailable):
        return False
    snapshot = {
        key: dict(
            reference=catalog[key].references["ibkr"].value,
            iv=[[str(day), *ohlc] for day, *ohlc in bars],
            prices=[
                dict(date=bar["date"], close=bar["close"])
                for bar in prices.get(key, [])
            ],
        )
        for key, bars in observed.items()
    }
    snapshot["_equity_commit"] = commit
    atomic_write_json(snapshot, root / SNAPSHOT)
    ids = list(dict.fromkeys([*settings, *observed]))
    chart_data = format_view(
        root,
        catalog,
        settings,
        ids,
        observed,
        prices,
        DEFAULT_LOOKBACK,
        DEFAULT_LOOKBACK,
        full=True,
        presets=True,
    )
    chart_data["lookbacks"] = LOOKBACK_PRESETS
    chart_data["equity_commit"] = commit
    atomic_write_bytes(
        root / CHARTS, json.dumps(chart_data, separators=(",", ":")).encode()
    )
    return True


def collect_scheduled(root, store, catalog, feed, now, limit=4):
    if not feed or feed.blocked:
        return
    expected = str(latest_daily_session(now, completed=True))
    state = read_json(root / STATE, {}) or {}
    ids = [key for key in enabled(root) if key in catalog and eligible(catalog[key])]
    ids.sort(key=lambda key: state.get(key, {}).get("checked_at", ""))
    pending = [
        key
        for key in ids
        if state.get(key, {}).get("reference") != catalog[key].references["ibkr"].value
        or any(
            state.get(key, {}).get(f"{field}_through") != expected
            for field in ("iv", "price")
        )
    ]
    for key in pending[:limit]:
        if feed.blocked:
            break
        result = collect_one(root, store, catalog[key], feed, now)
        print(
            f"IV {catalog[key].symbol}: {result.get('iv')} · price {result.get('price')}",
            flush=True,
        )
    snapshot = root / CHARTS
    if (
        pending
        or not snapshot.exists()
        or (
            (root / STATE).exists()
            and snapshot.stat().st_mtime < (root / STATE).stat().st_mtime
        )
    ):
        publish(root, store, catalog)


def refresh(root, store, item, now):
    from backend.storage.locks import try_flock
    from .broker import broker_busy
    from .feeds import configured_feeds, load_cooldowns, save_cooldowns

    lock = try_flock(
        store.db.storage.settings.lock_dir / "equity_sync.lock", exclusive=True
    )
    if lock is None:
        return dict(status="deferred", reason="Scheduled equity collection is running")
    try:
        if busy := broker_busy(root):
            return dict(status="deferred", reason=busy)
        cached = (read_json(root / STATE, {}) or {}).get(item.id, {})
        if cached.get("reference") == item.references["ibkr"].value and cached.get(
            "checked_at"
        ):
            if now - datetime.fromisoformat(cached["checked_at"]) < timedelta(
                minutes=15
            ):
                return dict(status="recently checked", result=cached)
        feeds = configured_feeds(root, ("ibkr",), {}, interactive=True)
        if "ibkr" not in feeds:
            return dict(
                status="unavailable", reason="IBKR equity history is not configured"
            )
        path, cooldowns = load_cooldowns(root, feeds, now)
        feed = feeds["ibkr"]
        try:
            outcome = collect_one(root, store, item, feed, now)
            from .catalog import load_catalog

            publish(root, store, load_catalog(root / "config/equities.json"))
            iv = outcome.get("iv", {})
            return dict(
                status=iv.get("status", "ok"), reason=iv.get("reason"), result=outcome
            )
        finally:
            feed.gateway.close()
            save_cooldowns(path, feeds, cooldowns)
    finally:
        lock.release()


def view(root, store, catalog, ids, percentile_days, rank_days):
    from .store import daily_bars

    settings = enabled(root)
    target_ids = ids or list(settings)
    snapshot = read_json(root / SNAPSHOT, {}) or {}
    if snapshot.get("_equity_commit") != price_commit(store):
        snapshot = {}
    stored, prices = {}, {}
    for key in target_ids:
        item, cached = catalog.get(key), snapshot.get(key)
        if (
            item
            and eligible(item)
            and cached
            and cached["reference"] == item.references["ibkr"].value
        ):
            stored[key] = [
                (date.fromisoformat(day), *ohlc) for day, *ohlc in cached["iv"]
            ]
            prices[key] = cached["prices"]
    missing = set(target_ids) - stored.keys()
    if missing and store.db.path.exists():
        with store.db.read() as con:
            observed = history(con, catalog, missing)
            if observed:
                stored.update(observed)
                prices.update(daily_bars(con, ids=list(observed), archive=bool(ids)))
    return format_view(
        root,
        catalog,
        settings,
        target_ids,
        stored,
        prices,
        percentile_days,
        rank_days,
        full=bool(ids),
    )


def format_view(
    root,
    catalog,
    settings,
    target_ids,
    stored,
    prices,
    percentile_days,
    rank_days,
    *,
    full,
    presets=False,
):
    config = research_config(root / "config")
    state = read_json(root / STATE, {}) or {}
    rows, series = [], {}
    for key in target_ids:
        item = catalog.get(key)
        if not item or not eligible(item):
            continue
        metadata = settings.get(key, {})
        summary, points = analytics(
            stored.get(key, []),
            prices.get(key, []),
            percentile_days,
            rank_days,
            full=full,
            presets=presets,
        )
        category = metadata.get("category") or (
            "Individual equity" if item.kind == "stock" else "Other ETF"
        )
        rows.append(
            dict(
                id=key,
                symbol=item.symbol,
                name=item.name,
                kind=item.kind,
                currency=item.currency,
                sector=metadata.get("sector") or config.get(key, {}).get("sector"),
                category=category,
                research=key in config,
                sp500=False,
                fundamentals={},
                volatility=summary,
                collection=state.get(key, {}).get("iv"),
                enabled=key in settings,
            )
        )
        if full:
            series[key] = points
    expected = latest_daily_session(datetime.now(UTC), completed=True)
    return dict(instruments=rows, history=series, expected=str(expected))

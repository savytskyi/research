"""Supply the shared Event Studies engine with retained macro releases and market bars."""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import json
import math
from zoneinfo import ZoneInfo

from backend.analytics.events.store import EventError
from backend.markets.macro_market.calendar_sources import DEFINITIONS
from backend.markets.macro_market.instruments import (
    EQUITIES,
    FX,
    INSTRUMENTS,
    MARKETS,
    NEW_YORK,
)
from backend.markets.pricing import cme_calendar
from . import study
from .compute import BAR

TYPES = (
    "us-cpi",
    "us-core-cpi",
    "us-pce",
    "us-payrolls",
    "us-unemployment",
    "us-claims",
    "us-gdp",
    "us-retail",
    "us-housing",
    "us-ism-manufacturing",
    "us-ism-services",
    "us-fed",
    "ea-ecb",
)
RELEASE_GROUP = {"us-core-cpi": "us-cpi", "us-unemployment": "us-payrolls"}
INTRADAY = {
    "t+5": "5 minutes",
    "t+15": "15 minutes",
    "t+30": "30 minutes",
    "t+60": "60 minutes",
}
DAILY = {
    "d0": "Release-session close",
    "d1": "Next session",
    "d3": "3 sessions later",
    "d5": "5 sessions later",
}


def available_types():
    return [
        dict(event_type=key, title=DEFINITIONS[key][0], enabled=True) for key in TYPES
    ]


def timestamp(value):
    stamp = datetime.fromisoformat(value) if value else None
    return (
        stamp.astimezone(timezone.utc)
        if stamp and stamp.utcoffset() is not None
        else None
    )


def number(value):
    return (
        float(value)
        if not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        else None
    )


def release_metric(row, anchor):
    quality = row.get("actual_basis")
    available = timestamp(row.get("actual_available_at"))
    release = anchor or timestamp(row.get("released_at"))
    exact = (
        row.get("time_precision") == "timestamp"
        and available
        and release
        and available <= release
    )
    curated = row.get("event") in ("us-ism-manufacturing", "us-ism-services")
    trusted = quality == "Publisher decision" or (
        quality == "Publisher first release" and (exact or curated)
    )
    actual = number(row.get("actual")) if trusted else None
    forecast = row.get("forecast") or {}
    captured = timestamp(forecast.get("captured_at"))
    surprise = number(row.get("surprise"))
    # The calendar only calculates surprise for a reviewed definition, matching unit and reference period.
    # Require the capture to precede both the scheduled and publisher-confirmed release, when available.
    scheduled = timestamp(row.get("scheduled_at"))
    expected = number(forecast.get("value"))
    valid = (
        actual is not None
        and expected is not None
        and surprise is not None
        and captured
        and scheduled
        and anchor
        and timestamp(forecast.get("scheduled_at")) == scheduled
        and captured < min(anchor, scheduled)
    )
    return dict(
        actual=actual,
        actual_quality=quality if actual is not None else None,
        expected=expected if valid else None,
        surprise_abs=surprise if valid else None,
    )


class MacroDataset:
    instruments = INSTRUMENTS
    default_horizon = "d0"

    def __init__(self, root, event_type, now, horizon=None):
        self.root, self.event_type, self.now = root, event_type, now
        self.intraday = horizon in INTRADAY
        self.horizon_labels = INTRADAY if self.intraday else DAILY
        self.default_horizon = "t+5" if self.intraday else "d0"
        self.points = (
            ("ref", 0),
            *[
                (key, int(key[2:]) if self.intraday else None)
                for key in self.horizon_labels
            ],
        )
        self.rows = []
        path = root / "data/clean/macro_calendar/current.json"
        if path.is_file():
            self.rows = [
                row
                for row in json.loads(path.read_text())["releases"]
                if self.elapsed(row)
            ]

    def elapsed(self, row):
        if row.get("released_at"):
            return timestamp(row["released_at"]) <= self.now
        day = self.now.astimezone(
            ZoneInfo(row.get("publisher_timezone") or "UTC")
        ).date()
        return row["date"] < day.isoformat() and not row.get("tentative")

    def type_config(self, event_type):
        if event_type != self.event_type or event_type not in TYPES:
            raise EventError(400, "Unknown macro event type")
        name, _, _, _, units, _, _ = DEFINITIONS[event_type]
        return dict(
            metrics=[
                dict(metric="release", label=name, units=units or "", basis="level")
            ]
        )

    def metric_config(self, event_type, name):
        if name != "release":
            raise study.StudyError("Unknown macro release metric")
        return self.type_config(event_type)["metrics"][0]

    def options(self, config, oil_types):
        metrics = self.type_config(self.event_type)["metrics"]
        consensus = sum(
            release_metric(row, timestamp(row.get("released_at")))["surprise_abs"]
            is not None
            for row in self.rows
            if row["event"] == self.event_type
        )
        return study.options_payload(
            config,
            self.event_type,
            [*oil_types, *available_types()],
            metrics,
            {"release": consensus},
            {},
            INSTRUMENTS,
            {**DAILY, **INTRADAY},
            {},
        )

    def load(self, query):
        rows = [row for row in self.rows if row["event"] == self.event_type]
        events = {}
        by_day = defaultdict(list)
        for row in self.rows:
            if row["event"] in TYPES:
                by_day[row["date"]].append(row)
        for row in rows:
            key = f"{row['event']}:{row['date']}"
            anchor = timestamp(row.get("released_at"))
            overlap = []
            for other in by_day[row["date"]]:
                if other["event"] == self.event_type:
                    continue
                other_anchor = timestamp(other.get("released_at"))
                bundled = RELEASE_GROUP.get(
                    row["event"], row["event"]
                ) == RELEASE_GROUP.get(other["event"], other["event"])
                if (
                    bundled
                    or not self.intraday
                    or not other_anchor
                    or not anchor
                    or abs(anchor - other_anchor) <= 60 * BAR
                ):
                    overlap.append(DEFINITIONS[other["event"]][0])
            metric = release_metric(row, anchor)
            events[key] = dict(
                id=key,
                reference_period=row["date"],
                release_date=row["date"],
                released_at=anchor.isoformat() if anchor else None,
                source_url=row.get("release_url") or row["source_url"],
                overlaps=sorted(overlap),
                actual_unit=row.get("value_unit"),
                metrics={"release": metric},
                display_metrics={"release"},
                reactions={},
            )
        if self.intraday and not any(event["released_at"] for event in events.values()):
            for event in events.values():
                for name in INSTRUMENTS:
                    record(event, name, status="unverified_timestamp")
            return events
        if events:
            import backend.storage as storage

            st = storage.for_root(self.root)
            import duckdb

            loaders = [
                (
                    self.load_futures,
                    (st, events),
                    [name for name, market in MARKETS.items() if market[-1]],
                ),
                (
                    self.load_crypto,
                    (st, events, {row["date"]: row for row in rows}),
                    [name for name, market in MARKETS.items() if not market[-1]],
                ),
                (self.load_equities, (st, events), EQUITIES),
            ]
            if not self.intraday:
                loaders.append((self.load_fx, (st, events), FX))
            for loader, args, names in loaders:
                try:
                    loader(*args)
                except (
                    storage.LockTimeout,
                    storage.StorageUnavailable,
                    duckdb.IOException,
                ):
                    for event in events.values():
                        for name in names:
                            if name not in event["reactions"]:
                                record(event, name, status="source_unavailable")
        return events

    def load_futures(self, st, events):
        from backend.markets.options.store import Connection
        from backend.markets.pricing.futures_history import (
            known_identities,
            month_before,
        )
        from backend.markets.pricing.ibkr_futures import ibkr_source

        source, _ = ibkr_source(self.root)
        db = st.database("ibkr")
        if not source or not db.path.is_file():
            return
        from backend.markets.pricing.contracts import entitled

        if not entitled(source):
            return
        with db.read() as raw:
            con = Connection(raw)
            for name, (_, product, _, clock) in MARKETS.items():
                if clock is None or product not in source["products"]:
                    continue
                contracts = known_identities(con, product, source["products"][product])
                previous = {c["delivery_month"]: c for c in contracts}
                bars = {}
                if self.intraday:
                    for con_id, start, close in raw.execute(
                        """SELECT con_id, bar_time, close FROM futures_intraday_bars
                           WHERE product=? AND bar_size='15 mins' AND what_to_show='TRADES'
                           AND close IS NOT NULL AND volume>0""",
                        [product],
                    ).fetchall():
                        bars[(con_id, timestamp(str(start)))] = close
                else:
                    for con_id, session, close in raw.execute(
                        """SELECT con_id, session_date, close FROM futures_daily_bars
                           WHERE product=? AND what_to_show='TRADES' AND use_rth=0 AND close IS NOT NULL""",
                        [product],
                    ).fetchall():
                        bars[(con_id, str(session))] = close
                for event in events.values():
                    day = date.fromisoformat(event["release_date"])
                    anchor = timestamp(event["released_at"])
                    if self.intraday and not anchor:
                        record(event, name, status="unverified_timestamp")
                        continue
                    if anchor:
                        local = anchor.astimezone(NEW_YORK)
                        day = local.date()
                    session = cme_calendar.next_session(day)
                    if not self.intraday:
                        # Stored daily closes follow the settlement basis. Shift post-settlement
                        # releases to the next trading session before selecting the active front contract.
                        cutoff = datetime.combine(day, clock, NEW_YORK)
                        if anchor and anchor >= cutoff:
                            session = cme_calendar.next_session(day + timedelta(days=1))
                    leg = next(
                        (
                            c
                            for c in contracts
                            if (
                                c["expiration_date"] >= str(session)
                                if self.intraday
                                else c["expiration_date"] > str(session)
                            )
                        ),
                        None,
                    )
                    before = (
                        previous.get(month_before(leg["delivery_month"]))
                        if leg
                        else None
                    )
                    if not before or (
                        before["expiration_date"] >= str(session)
                        if self.intraday
                        else before["expiration_date"] > str(session)
                    ):
                        record(event, name, status="catalog_gap")
                        continue
                    con_id, symbol = leg["con_id"], leg["local_symbol"]
                    if self.intraday:
                        if not cme_calendar.is_session(day) or leg[
                            "expiration_date"
                        ] == str(day):
                            record(event, name, status="session_or_expiry")
                            continue
                        steps = minute_targets(anchor, self.now, minutes=15)
                        prices = {
                            key: bars.get((con_id, start))
                            for key, start in steps.items()
                        }
                        record(
                            event,
                            name,
                            prices,
                            "IBKR 15-minute trades",
                            symbol,
                            volatility=intraday_volatility(
                                steps, lambda start: bars.get((con_id, start)), 15
                            ),
                        )
                    else:
                        first = cme_calendar.previous_session(session)
                        targets = {"ref": first}
                        for index in range(6):
                            if f"d{index}" in DAILY:
                                targets[f"d{index}"] = session
                            session = cme_calendar.next_session(
                                session + timedelta(days=1)
                            )
                        prices = {
                            key: bars.get((con_id, str(day)))
                            if str(day) < leg["expiration_date"]
                            and datetime.combine(day, time(17), NEW_YORK) <= self.now
                            else None
                            for key, day in targets.items()
                        }
                        record(event, name, prices, "IBKR daily contract close", symbol)

    def load_equities(self, st, events):
        from backend.markets.equities.catalog import load_catalog
        from backend.markets.equities.sessions import calendar, regular_hours

        db = st.database("equities")
        if not db.path.is_file():
            return
        catalog = load_catalog(self.root / "config/equities.json")
        listings = {
            item.symbol: item
            for item in catalog.values()
            if item.kind == "etf"
            and item.symbol in {symbol for _, symbol in EQUITIES.values()}
        }
        with db.read() as con:
            if self.intraday:
                raw = con.execute(
                    """
                    SELECT instrument_id, start_at, close FROM equity_latest_bars
                    WHERE instrument_id IN (SELECT unnest(?::VARCHAR[]))
                      AND interval='1m' AND provider='ibkr' AND session='regular' AND basis='unadjusted'
                      AND volume>0
                """,
                    [[item.id for item in listings.values()]],
                ).fetchall()
                prices = defaultdict(dict)
                for instrument, start, close in raw:
                    prices[instrument][start] = close
            else:
                from backend.markets.equities.earnings_reactions import price_series

                prices = price_series(con, [item.id for item in listings.values()])
        if self.intraday:
            first_day = min(
                (start.date() for _, start, _ in raw), default=self.now.date()
            )
        else:
            first_day = min(
                (
                    day
                    for listing in prices.values()
                    for series in listing.values()
                    for day in series
                ),
                default=self.now.date(),
            ) - timedelta(days=14)
        for event in events.values():
            anchor = timestamp(event["released_at"])
            day = (
                date.fromisoformat(event["release_date"])
                if not anchor
                else anchor.astimezone(NEW_YORK).date()
            )
            if day < first_day:
                continue
            cal = calendar(day.year)
            for name, (_, symbol) in EQUITIES.items():
                item = listings.get(symbol)
                if not item:
                    continue
                if self.intraday:
                    hours = regular_hours(item, day)
                    plan = minute_targets(anchor, self.now) if anchor and hours else {}
                    values = {
                        point: prices[item.id].get(at)
                        for point, at in plan.items()
                        if hours[0] <= at and at + BAR <= hours[1]
                    }
                    record(
                        event,
                        name,
                        values,
                        "IBKR regular-session trades",
                        symbol,
                        volatility=intraday_volatility(
                            {p: at for p, at in plan.items() if p in values},
                            prices[item.id].get,
                        ),
                        status="unverified_timestamp"
                        if not anchor
                        else "closed_market"
                        if not hours
                        else None,
                    )
                    continue
                first = cal.date_to_session(day, direction="next")
                if anchor and cal.session_close(first) <= anchor:
                    first = cal.next_session(first)
                before = cal.previous_session(first)
                sessions = [
                    before.date(),
                    *(cal.session_offset(first, step).date() for step in range(6)),
                ]
                candidates = []
                for (provider, ref, basis), series in prices.get(item.id, {}).items():
                    values = [
                        series.get(session)
                        if cal.session_close(session) <= self.now
                        else None
                        for session in sessions
                    ]
                    candidates.append((values, provider, ref, basis))
                if candidates:
                    values, provider, _, _ = max(
                        candidates,
                        key=lambda source: (
                            source[0][0] is not None,
                            source[0][1] is not None,
                            sum(v is not None for v in source[0]),
                            source[1] == "ibkr",
                            source[1:],
                        ),
                    )
                    record(
                        event,
                        name,
                        daily_points(values),
                        f"{provider} split-adjusted close",
                        symbol,
                    )

    def load_fx(self, st, events):
        db = st.database("fundamentals")
        if not db.path.is_file():
            return
        quotes = defaultdict(dict)
        with db.read() as con:
            for code, day, value in con.execute(
                """
                SELECT DISTINCT s.source_series_id, CAST(o.period AS DATE), r.value
                FROM observations o JOIN observation_revisions r ON r.id=o.revision_id
                JOIN series s ON s.id=o.series_id
                WHERE s.source='Federal Reserve Board' AND s.source_series_id IN (SELECT unnest(?::VARCHAR[]))
            """,
                [[code for _, code, _ in FX.values()]],
            ).fetchall():
                quotes[code][day] = value
        # The H.10 source labels US holidays and missing observations with an empty value.
        # Use other H.10 pairs to establish the observation calendar, alongside Federal Reserve holidays.
        from pandas.tseries.holiday import USFederalHolidayCalendar

        covered = sorted({day for series in quotes.values() for day in series})
        if not covered:
            return
        start, end = covered[0], covered[-1]
        holidays = set(USFederalHolidayCalendar().holidays(start, end).date)
        # Federal Reserve Banks remain open the Friday before a Saturday federal holiday.
        holidays -= {
            day
            for day in covered
            if any(series.get(day) is not None for series in quotes.values())
        }
        dates = [
            start + timedelta(days=index)
            for index in range((end - start).days + 1)
            if (start + timedelta(days=index)).weekday() < 5
            and start + timedelta(days=index) not in holidays
        ]
        for event in events.values():
            anchor = timestamp(event["released_at"])
            day = date.fromisoformat(event["release_date"])
            # Date-only events use the prior quote as the reference and the first quote on/after the date.
            if anchor:
                local = anchor.astimezone(NEW_YORK)
                day = local.date() + timedelta(days=local.time() >= time(12))
            start = bisect_left(dates, day)
            if start == 0 or start >= len(dates):
                continue
            for name, (_, code, _) in FX.items():
                values = [
                    quotes[code].get(session)
                    for session in dates[start - 1 : start + 6]
                ]
                record(
                    event,
                    name,
                    daily_points(values),
                    "Federal Reserve H.10 noon rate",
                    name.upper(),
                )

    def load_crypto(self, st, events, rows):
        from backend.markets.crypto.store import existing

        plans = {}
        for key, event in events.items():
            anchor = timestamp(event["released_at"])
            if self.intraday:
                plans[key] = minute_targets(anchor, self.now) if anchor else {}
            else:
                day = date.fromisoformat(event["release_date"])
                local_zone = ZoneInfo(
                    rows[event["release_date"]].get("publisher_timezone") or "UTC"
                )
                plans[key] = {
                    point: datetime.combine(
                        day + timedelta(days=offset), time(0), local_zone
                    ).astimezone(timezone.utc)
                    - BAR
                    for point, offset in (
                        ("ref", 0),
                        ("d0", 1),
                        ("d1", 2),
                        ("d3", 4),
                        ("d5", 6),
                    )
                }
        wanted = set()
        for plan in plans.values():
            if self.intraday and "ref" in plan:
                start = plan["ref"]
                last = max(plan.values())
                wanted.update(
                    to_ms(start + index * BAR)
                    for index in range((last - start) // BAR + 1)
                )
            else:
                wanted.update(
                    to_ms(start) for start in plan.values() if start + BAR <= self.now
                )
        wanted = sorted(wanted)
        prices = {}
        for exchange in ("binance", "kraken"):
            products = [
                market[1]
                for market in MARKETS.values()
                if market[1].startswith(exchange + ":")
            ]
            if not wanted:
                continue
            with existing(st.database(exchange)) as con:
                if con is not None:
                    prices.update(
                        {
                            (instrument, start): float(close)
                            for instrument, start, close in con.execute(
                                """
                        SELECT instrument, time_ms, close
                        FROM crypto_observations
                        JOIN unnest(?::BIGINT[]) AS wanted(stamp) ON stamp=time_ms
                        WHERE instrument IN (SELECT unnest(?::VARCHAR[])) AND feed='bars'
                          AND time_ms BETWEEN ? AND ?
                        QUALIFY row_number() OVER (PARTITION BY instrument,time_ms ORDER BY received_ns DESC)=1
                    """,
                                [wanted, products, wanted[0], wanted[-1]],
                            ).fetchall()
                            if close is not None
                        }
                    )
        for key, event in events.items():
            for name, (_, product, _, clock) in MARKETS.items():
                if clock is not None:
                    continue
                plan = plans[key]
                close = lambda start: prices.get((product, to_ms(start)))
                values = {point: close(start) for point, start in plan.items()}
                record(
                    event,
                    name,
                    values,
                    product.split(":")[0].title() + " spot",
                    volatility=intraday_volatility(plan, close)
                    if self.intraday
                    else None,
                    status="unverified_timestamp"
                    if self.intraday and not event["released_at"]
                    else None,
                )


def daily_points(values):
    return {
        key: values[index]
        for key, index in (("ref", 0), ("d0", 1), ("d1", 2), ("d3", 4), ("d5", 6))
        if index < len(values)
    }


def minute_targets(anchor, now, minutes=1):
    """Exact completed bars. A bar crossing T0 is excluded from post-release returns."""
    if anchor.second or anchor.microsecond:
        return {}
    width = minutes * BAR
    result = {}
    for key, offset in [("ref", 0), *((key, int(key[2:])) for key in INTRADAY)]:
        target = anchor + BAR * offset
        start = (
            datetime.fromtimestamp(
                int(target.timestamp())
                // int(width.total_seconds())
                * width.total_seconds(),
                timezone.utc,
            )
            - width
        )
        if (
            target <= now
            and (not offset or start >= anchor)
            and target - (start + width) < BAR
        ):
            result[key] = start
    return result


def to_ms(at):
    return int(at.timestamp() * 1000)


def intraday_volatility(plan, close, minutes=1):
    if "ref" not in plan:
        return {}
    result = {}
    start = plan["ref"]
    step = BAR * minutes
    for point, end in plan.items():
        # A non-aligned T0 has a crossing bar between the reference and the first valid endpoint.
        if point == "ref" or (end - start) % step:
            continue
        prices = [
            close(start + step * index) for index in range((end - start) // step + 1)
        ]
        if len(prices) >= 2 and all(
            value is not None and value > 0 for value in prices
        ):
            result[point] = 100 * math.sqrt(
                sum(((b - a) / a) ** 2 for a, b in zip(prices, prices[1:]))
            )
    return result


def record(
    event, name, prices=None, source=None, symbol=None, status=None, volatility=None
):
    prices = prices or {}
    volatility = volatility or {}
    ref = prices.get("ref")
    anchor = event["released_at"]
    points = {}
    if ref is not None:
        for point, price in prices.items():
            change = float(price - ref) if price is not None else None
            points[point] = dict(
                status="ok" if change is not None else "missing",
                price=price,
                change=change,
                pct=100 * change / float(ref)
                if change is not None and ref > 0 and price > 0
                else None,
                stale_minutes=None,
                source=source,
                volatility=volatility.get(point),
            )
    event["reactions"][name] = dict(
        status=status or ("ok" if ref is not None else "no_reference"),
        points=points,
        ref_price=ref,
        anchor_at=anchor or event["release_date"],
        anchor_basis="publisher" if anchor else "release_date",
        verified_timestamp=bool(anchor),
        legs=[{"local_symbol": symbol}] if symbol else [],
        timing_ratio=None,
        front_days_to_expiry=None,
    )

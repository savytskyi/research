"""Read-only adapters for the terminal's historical prices and publication evidence."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import math
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np

from backend.markets.energy.db import Database
from backend.markets.energy.pit import timestamp
import backend.storage as storage
from backend.analytics.inventory_intel.seasonal import SeasonalSeries
from backend.storage.path_io import read_data_rows
from backend.analytics.positioning_research.data import load_cot, load_prices
from backend.markets.pricing import bar_editions, contract_editions
from backend.markets.pricing.futures_history import known_identities
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION, sessions
from backend.markets.pricing.contracts import source_config

from .dated_prices import DatedPrices, outcome
from .futures_roll import (
    futures_series as futures_series,
    ratio_return,
    series,
)
from backend.common.common import finite_float

NY = ZoneInfo("America/New_York")
DAY = timedelta(days=1)
FUTURES = ("CL", "MCL", "NG", "GC", "SI")
MACRO = {
    "real": ("real_yield_10y_daily", "DFII10"),
    "usd": ("broad_usd_index_daily", "DTWEXBGS"),
}
EVENTS = ("eia_wpsr", "eia_wngsr")


def futures(root, market, start=None, *, listed_only=False, dated=False):
    if dated:
        return listed_futures(root, market, dated=True)
    if market == "CL":
        from backend.markets.pricing.clprices_ibkr import (
            IbkrContinuousCL,
            load_bars,
        )

        if listed_only or (start is not None and start >= "2024-04-06"):
            closes, contracts, _ = load_bars(root)
            if closes:
                days = sorted({day for bars in closes.values() for day in bars})
                cl = IbkrContinuousCL(closes, sessions(days[0], days[-1]), contracts)
                rolls = [False] + [
                    a != b and a is not None and b is not None
                    for a, b in zip(cl.contract, cl.contract[1:])
                ]
                result = series(
                    cl.days,
                    cl.prices,
                    cl.log_returns,
                    rolls,
                    basis=["cl_ibkr"] * len(cl.days),
                )
                from backend.markets.pricing.ibkr_futures import contract_code

                months = {
                    contract_code("CL", month.replace("-", "")): month
                    for month in contracts
                }
                held = cl.contract
                result.lineage = dict(
                    contracts={
                        contract_code("CL", month.replace("-", "")): dict(
                            symbol=symbol, last_trade=expiry, delivery_month=month
                        )
                        for month, (symbol, expiry) in contracts.items()
                    },
                    held_contracts=held,
                    roll_sessions=cl.roll_days,
                    roll_method_version=LISTED_ROLL_VERSION,
                    roll_marks=[
                        dict(
                            day=day,
                            outgoing_contract=held[i - 1],
                            outgoing_close=closes.get(months.get(held[i - 1]), {}).get(
                                day
                            ),
                            previous_close=closes.get(months.get(held[i - 1]), {}).get(
                                cl.days[i - 1]
                            ),
                            incoming_contract=held[i],
                            incoming_close=finite_float(cl.prices[i]),
                        )
                        for i, day in enumerate(cl.days)
                        if rolls[i]
                    ],
                )
                return result
        else:
            try:
                prices, _ = load_prices(root)
            except (FileNotFoundError, IndexError):
                pass
            else:
                # The EIA and IBKR bases cannot be joined into one holding window.
                for i, basis in enumerate(prices.basis):
                    if i and basis != prices.basis[i - 1]:
                        prices.trade_ret[i] = np.nan
                result = series(
                    prices.sessions,
                    prices.price,
                    prices.trade_ret,
                    prices.roll,
                    basis=prices.basis,
                )
                if "cl_ibkr" in prices.basis:
                    result.lineage = dict(roll_method_version=LISTED_ROLL_VERSION)
                return result
    return listed_futures(root, market)


def listed_futures(root, market, *, dated=False):
    """Build the listed holding schedule and optionally retain its price editions."""
    db = storage.for_root(root).database("ibkr")
    if not db.path.exists():
        return (
            DatedPrices.from_editions({}, {}, market=market)
            if dated
            else series([], [], [])
        )
    config = source_config(root)
    spec = next(s["products"][market] for s in config["sources"] if s["type"] == "ibkr")
    from backend.markets.energy.db import Connection

    with db.read() as con:
        if dated:
            identities = contract_editions.read(
                Connection(con), market, spec, require_last_trade=True
            )
            versions = bar_editions.read(con, market)
        else:
            contracts = known_identities(
                Connection(con), market, spec, require_last_trade=True
            )
            bars = {
                (cid, day): finite_float(close)
                for cid, day, close in con.execute(
                    """SELECT con_id, session_date, close FROM futures_daily_bars
                       WHERE product=? AND what_to_show='TRADES' AND use_rth=0""",
                    [market],
                ).fetchall()
            }
    if dated:
        return DatedPrices.from_editions(versions, identities, market=market)
    if not bars or not contracts:
        return series([], [], [])
    # Earlier bars in distant deliveries cannot establish coverage before the oldest known expiry.
    start = max(min(d for _, d in bars), min(c["expiration_date"] for c in contracts))
    end = max(d for _, d in bars)
    return futures_series(contracts, bars, sessions(start, end), end)


def level_series(days, values, difference=False):
    levels = [values.get(d) for d in days]
    changes = [None]
    for before, after in zip(levels, levels[1:]):
        if difference:
            # Convert percentage-point changes to bp on display (the common multiplier is 100).
            changes.append(
                after - before if before is not None and after is not None else None
            )
        else:
            changes.append(ratio_return(before, after))
    return series(days, levels, changes[: len(days)])


def macro_levels(root, market):
    dataset, code = MACRO[market]
    return {
        r["observation_date"]: finite_float(r[code])
        for r in read_data_rows(root / "data/clean/us_macro" / f"{dataset}.csv")
    }


def observations(root, market, start=None, end=None):
    if market in FUTURES:
        return futures(root, market, start)
    if market in MACRO:
        values = macro_levels(root, market)
        # Macro series can supply explicit nulls on their calendar. Exclude known US market holidays.
        days = exchange_days(min(values), max(values)) if values else []
        return level_series(days, values, difference=market == "real")
    if market in ("SPY", "XLE"):
        from backend.markets.equities.market import daily_bars

        db = storage.for_root(root).database("equities")
        if not db.path.exists():
            return series([], [], [])
        with db.read() as con:
            ids = [
                row[0]
                for row in con.execute(
                    "SELECT id FROM equity_instruments WHERE symbol=? AND currency='USD'",
                    [market],
                ).fetchall()
            ]
            history = daily_bars(con, ids=ids, archive=True)
        if not history:
            return series([], [], [])
        rows = max(history.values(), key=len)
        days = exchange_days(rows[0]["date"], rows[-1]["date"])
        return level_series(days, {r["date"]: finite_float(r["close"]) for r in rows})
    return bitcoin(root, start, end)


def bitcoin(root, start, end):
    # Aggregate the existing minute feed to complete UTC days. A day is named by its own date,
    # because it is compared with sessions that close on that date.
    from backend.markets.crypto.model import DAY as DAY_MS

    db = storage.for_root(root).database("kraken")
    if not db.path.exists():
        return series([], [], [])
    from backend.markets.crypto.api import read_market
    from backend.markets.crypto.model import INSTRUMENTS, MINUTE

    item = next(
        i
        for i in INSTRUMENTS
        if i.exchange == "kraken" and i.market == "spot" and i.base == "BTC"
    )

    def epoch(day):
        return int(
            datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000
        )

    stop = min(
        epoch(end) + DAY_MS,
        int(datetime.now(timezone.utc).timestamp() * 1000) // DAY_MS * DAY_MS,
    )
    with db.read() as con:
        first = con.execute(
            "SELECT min(time_ms) FROM crypto_observations WHERE instrument=? AND feed='bars'",
            [item.id],
        ).fetchone()[0]
        if first is None:
            return series([], [], [])
        bars = read_market(
            con, item, max(first, epoch(start) - DAY_MS), stop, DAY_MS, "prices"
        )["bars"]
    values = {
        str(datetime.fromtimestamp(ms / 1000, timezone.utc).date()): finite_float(close)
        for ms, _, _, _, close, _, last, _ in bars
        if last >= ms + DAY_MS - 5 * MINUTE
    }
    today = str(datetime.now(timezone.utc).date())
    days = (
        []
        if not values
        else [str(d) for d in date_range(min(values), min(today, max(values)))]
    )
    return level_series(days, values)


def exchange_days(first, last):
    from backend.markets.equities.sessions import calendar

    days = []
    for year in range(int(first[:4]), int(last[:4]) + 1):
        start, end = max(first, f"{year}-01-01"), min(last, f"{year}-12-31")
        days.extend(str(d.date()) for d in calendar(year).sessions_in_range(start, end))
    return days


def date_range(first, last):
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return (start + i * DAY for i in range((end - start).days + 1))


def eia_rows(root, event):
    db = Database(root, "events")
    if not db.exists():
        return []
    metric = "crude_inventories" if event == "eia_wpsr" else "gas_storage_change"
    return db.execute(
        """SELECT reference_period, scheduled_at, released_at, schedule_basis, released_basis,
            actual, actual_level, actual_quality, first_seen_at, event_id, metric,
            actual_attached_at, source, units
        FROM events JOIN event_metrics ON id=event_id
        WHERE event_type=? AND metric=? AND status='released' ORDER BY reference_period""",
        [event, metric],
    ).fetchall()


def ny_day(stamp):
    return str(timestamp(stamp).astimezone(NY).date())


def eia_releases(
    root, indicator, exploratory, *, coverage=None, source_inputs=None, end=None
):
    crude = indicator == "crude"
    event = "eia_wpsr" if crude else "eia_wngsr"
    rows = eia_rows(root, event)
    archived = {}
    if crude:
        from backend.analytics.asof.wpsr_archive import levels

        db = Database(root)
        if db.exists():
            archived = {row["period"]: dict(row) for row in levels(db, lineage=True)}

    else:
        from backend.analytics.asof import wngsr_archive

        gas_editions = wngsr_archive.national_releases(root)
        if end:
            gas_editions = wngsr_archive.through(gas_editions, end)
        archived = {
            period: dict(fields["change"], fields=fields)
            for period, fields in gas_editions.items()
            if "change" in fields
        }
    if end:
        archived = {
            period: r for period, r in archived.items() if r["publication_date"] <= end
        }
        rows = [
            r
            for r in rows
            if r["reference_period"] <= end
            and all(
                not r[k] or ny_day(r[k]) <= end
                for k in ("released_at", "first_seen_at", "actual_attached_at")
            )
        ]
    values = {}
    exclusions = {}
    for row in rows:
        period = row["reference_period"]
        stamp = row["released_at"]
        verified = (
            row["actual_quality"] == "first_release"
            and row["released_basis"] == "schedule_confirmed"
            and bool(row["first_seen_at"])
            and bool(row["actual_attached_at"])
        )
        if exploratory and row["schedule_basis"] in ("rule", "override"):
            stamp = stamp or row["scheduled_at"]
        if not stamp or (not exploratory and not verified):
            exclusions[period] = (
                "Publication date unverified"
                if not stamp or row["released_basis"] != "schedule_confirmed"
                else "Only later-vintage values or reconstructed changes"
                if row["actual_quality"] != "first_release"
                else "First-release capture or metric attachment timestamp missing"
            )
            continue
        day = ny_day(stamp)
        if verified:
            # A different metric may have supplied the event's first capture.
            day = max(
                day, ny_day(row["first_seen_at"]), ny_day(row["actual_attached_at"])
            )
        value = finite_float(row["actual_level"] if crude else row["actual"])
        if value is None:
            exclusions[period] = "Release observation missing"
        else:
            values[period] = dict(
                period=period,
                date=day,
                actual=value,
                basis="Captured first release" if verified else "Reconstructed release",
                edition=dict(row),
                verified=verified,
            )
    for period, row in archived.items():
        captured = values.get(period)
        if (
            captured
            and captured["verified"]
            and captured["date"] < row["publication_date"]
        ):
            if not crude:
                captured["edition"]["fields"] = row["fields"]
            continue
        values[period] = dict(
            period=period,
            date=row["publication_date"],
            actual=row["value"],
            basis=(
                "Archived EIA edition"
                if crude or row["edition"] == "report"
                else "Dated EIA storage companion"
            ),
            edition=row,
            verified=True,
        )
    if coverage is not None:
        coverage.update(
            archive_editions=len(archived),
            eligible=len(values),
            excluded=len({r["reference_period"] for r in rows} - values.keys()),
            later_vintage=sum(not row["verified"] for row in values.values()),
        )
        if not crude:
            missing = {
                period: reason
                for period, reason in exclusions.items()
                if period not in values
            }
            last = max(
                (*gas_editions, *(r["reference_period"] for r in rows)), default=None
            )
            if last:
                week = date(2002, 5, 3)  # EIA's first WNGSR reference week
                through = date.fromisoformat(last)
                while week <= through:
                    period = str(week)
                    if period not in values:
                        fields = gas_editions.get(period, {})
                        missing[period] = (
                            "Verified level or implied flow only; published net change missing"
                            if fields
                            else missing.get(
                                period, "No verified original WNGSR observation"
                            )
                        )
                    week += 7 * DAY
            coverage.update(
                excluded=len(missing),
                first_verified=min(
                    (r["date"] for r in values.values() if r["verified"]), default=None
                ),
                last_verified=max(
                    (r["date"] for r in values.values() if r["verified"]), default=None
                ),
                exclusions=dict(Counter(missing.values())),
                excluded_periods=missing,
            )

    ordered = [values[period] for period in sorted(values)]
    if source_inputs is not None:
        source_inputs[event] = ordered

    return ordered


# From the report of October 13, 2016 commercial crude excludes lease stocks, about 31 million
# barrels. Original editions before and after it measure different things.
# https://www.eia.gov/todayinenergy/detail.php?id=28292
CRUDE_REDEFINED = "2016-10-07"


def comparable(earlier, later):
    """Whether original commercial crude levels of two weeks have one definition."""
    return not earlier < CRUDE_REDEFINED <= later


def seasonal_level(row, releases, key="actual"):
    """Crude against its own season. ``releases`` are original editions."""
    points = [
        SimpleNamespace(period=p["period"], value=p[key])
        for p in releases
        if p["period"] < row["period"]
        and p["date"] < row["date"]
        and comparable(p["period"], row["period"])
    ]
    return SeasonalSeries(points, "weekly").seasonal_level(
        date.fromisoformat(row["period"]), row[key], 5
    )


def eia_observations(
    root, indicator, exploratory, *, coverage=None, source_inputs=None, end=None
):
    releases = eia_releases(
        root,
        indicator,
        exploratory,
        coverage=coverage,
        source_inputs=source_inputs,
        end=end,
    )
    if indicator != "crude":
        return [dict(row, value=row["actual"]) for row in releases]
    observations = []
    for row in releases:
        seasonal = seasonal_level(row, releases)
        if seasonal["available"]:
            observations.append(
                dict(
                    row,
                    value=seasonal["deviation"],
                    seasonal_average=seasonal["average"],
                    seasonal_periods=seasonal["periods"],
                )
            )
    return observations


def eia_signals(
    root, indicator, exploratory, *, coverage=None, source_inputs=None, end=None
):
    observations = eia_observations(
        root,
        indicator,
        exploratory,
        coverage=coverage,
        source_inputs=source_inputs,
        end=end,
    )
    return [
        (row["date"], row["value"] if indicator == "crude" else abs(row["value"]))
        for row in observations
    ]


def macro_changes(root, name, *, coverage=None, source_inputs=None, end=None):
    """Use one change per available Board edition, from two observations in that edition."""
    from backend.markets.energy.catalog import Catalog, NotPublished
    from backend.markets.macro_market import publisher_vintages as archive

    _, code = MACRO[name]
    rows = []
    try:
        with Catalog(root).at() as view:
            rows = archive.records(
                view.db, code, max_id=view.vintage_cutoff("Federal Reserve Board")
            )
    except NotPublished:
        pass
    out, evidence = [], []
    newest = ""
    for instant, candidates in archive.edition_boundaries(rows):
        available = instant.date().isoformat()
        if end and available > end:
            break
        edition = archive.agreeing_edition(candidates)
        if len(edition) < 2:
            continue
        before, after = [edition[period] for period in sorted(edition)[-2:]]
        period = after["period"]
        gap = (date.fromisoformat(period) - date.fromisoformat(before["period"])).days
        delay = (date.fromisoformat(available[:10]) - date.fromisoformat(period)).days
        if period <= newest or not 1 <= gap <= 4 or not 0 <= delay <= 10:
            continue
        prior, actual = finite_float(before["value"]), finite_float(after["value"])
        if (
            prior is None
            or actual is None
            or before.get("unit") != after.get("unit")
            or before.get("methodology") != after.get("methodology")
        ):
            continue
        if name == "real":
            change = actual - prior
        elif (ret := ratio_return(prior, actual)) is not None:
            change = 100 * math.expm1(ret)
        else:
            continue
        newest = period
        out.append((available, change))
        evidence.append(dict(edition=after, prior_in_edition=before))
    if coverage is not None:
        coverage.update(
            eligible=len(out),
            publisher_editions=len(evidence),
            first_available=out[0][0] if out else None,
            last_available=out[-1][0] if out else None,
        )
    if source_inputs is not None:
        source_inputs["publisher_vintages/" + code] = evidence
    return out


def indicator_values(
    root,
    name,
    market_prices,
    exploratory,
    *,
    coverage=None,
    source_inputs=None,
    forecast_region=None,
    price_cutoff=None,
    end=None,
):
    if forecast_region is not None:
        from . import weather

        return weather.indicators(
            root,
            name,
            forecast_region,
            coverage=coverage,
            source_inputs=source_inputs,
            end=end,
        )
    if name == "momentum":
        values = []
        for i, day in enumerate(market_prices.sessions):
            if i < 5:
                continue
            if isinstance(market_prices, DatedPrices):
                value = outcome(market_prices, i - 5, 5, day)
            else:
                window = market_prices.forward(i - 5, 5)
                value = 100 * math.expm1(window[0]) if window is not None else None
            if value is not None:
                values.append((day, value))
        return values
    if name in ("crude", "gas"):
        return eia_signals(
            root,
            name,
            exploratory,
            coverage=coverage,
            source_inputs=source_inputs,
            end=end,
        )
    if name == "cot":
        try:
            rows = load_cot(root, "wti")
        except FileNotFoundError:
            return []
        if coverage is not None:
            coverage.update(eligible=len(rows), later_vintage=len(rows), excluded=0)
        if source_inputs is not None:
            source_inputs["CFTC/NYMEX_WTI"] = rows
        return [
            (r["available"], 100 * (r["mm"][0] - r["mm"][1]) / r["oi"])
            for r in rows
            if r["decision"]
        ]
    if name == "ratio":
        gold, silver = (futures(root, market, dated=True) for market in ("GC", "SI"))
        if price_cutoff:
            gold, silver = gold.through(price_cutoff), silver.through(price_cutoff)
        if source_inputs is not None:
            from .saved import encode_prices

            source_inputs.update(GC=encode_prices(gold), SI=encode_prices(silver))
        values = []
        for i, day in enumerate(gold.sessions):
            j = silver.index.get(day)
            if j is None:
                continue
            cutoff = bar_editions.day_cutoff(day)
            a = gold.mark(i, cutoff) if isinstance(gold, DatedPrices) else gold.price[i]
            b = (
                silver.mark(j, cutoff)
                if isinstance(silver, DatedPrices)
                else silver.price[j]
            )
            if a is not None and b is not None and a > 0 and b > 0:
                values.append((day, a / b))
        return values
    return macro_changes(
        root, name, coverage=coverage, source_inputs=source_inputs, end=end
    )


def event_dates(root, event, *, source_inputs=None, end=None):
    from backend.analytics.events.release_calendar import is_holiday

    releases = {}
    evidence = {}
    ruled = {}  # week ending -> the day that only the schedule rule gives
    published = {}  # week ending -> the day of the publisher's own edition
    for row in eia_rows(root, event):
        stamp = row["released_at"] or row["scheduled_at"]
        if not stamp or row["released_basis"] == "seen_before_schedule":
            continue
        day = date.fromisoformat(ny_day(stamp))
        day_text = str(day)
        if end and day_text > end:
            continue
        if row["schedule_basis"] == "override":
            releases[day_text] = "Publisher calendar override"
        elif row["released_basis"] == "schedule_confirmed":
            releases[day_text] = "Schedule corroborated by collection"
        elif row["schedule_basis"] == "rule" and day_text not in releases:
            monday = day - timedelta(days=day.weekday())
            if any(is_holiday(monday + i * DAY) for i in range(5)):
                continue
            releases[day_text] = "Regular-week schedule"
            ruled[str(row["reference_period"])] = day_text
        else:
            continue
        evidence[day_text] = dict(
            date=day_text,
            **{
                k: row[k]
                for k in (
                    "reference_period",
                    "scheduled_at",
                    "released_at",
                    "schedule_basis",
                    "released_basis",
                )
            },
        )
    if event == "eia_wpsr":
        releases.update(
            wpsr_edition_evidence(
                root, source_inputs=source_inputs, end=end, published=published
            )
        )
    else:
        from backend.analytics.asof.wngsr_archive import national_releases, through

        editions = national_releases(root)
        if end:
            editions = through(editions, end)
        for period, fields in sorted(editions.items()):
            if change := fields.get("change"):
                label = (
                    "Publisher WNGSR edition"
                    if change["edition"] == "report"
                    else "EIA storage companion"
                )
                day = change["publication_date"]
                description = f"{label} · Week ending {period} · Net change {change['value']:+g} Bcf"
                releases[day] = description
                published.setdefault(str(period), day)
        if source_inputs is not None:
            source_inputs["EIA/WNGSR/editions"] = editions
    # The rule misses delays that no calendar predicts. Where the publisher's edition
    # of the same week is dated otherwise, the edition is the release day.
    for period, day in ruled.items():
        moved = published.get(period, day) != day
        if moved and releases.get(day) == "Regular-week schedule":
            del releases[day], evidence[day]
    if source_inputs is not None:
        source_inputs[event] = [evidence[day] for day in sorted(evidence)]
    return sorted(releases.items())


def wpsr_edition_evidence(root, *, source_inputs=None, end=None, published=None):
    """Add dated original WPSR observations to the existing release evidence field.

    ``published`` receives the first edition day of each week ending.
    """
    from backend.analytics.asof.wpsr_archive import levels

    db = Database(root)
    if not db.exists():
        return {}
    fields = {
        "WCESTUS1": ("Crude stocks ex-SPR", "million bbl"),
        "W_EPC0_SAX_YCUOK_MBBL": ("Cushing stocks", "million bbl"),
        "WCRFPUS2": ("Crude production", "kb/d"),
        "WCRIMUS2": ("Crude imports", "kb/d"),
        "WCREXUS2": ("Crude exports", "kb/d"),
        "WRPUPUS2": ("Total petroleum product supplied", "kb/d"),
        "WPULEUS3": ("Refinery utilization", "%"),
    }
    by_edition = defaultdict(lambda: defaultdict(list))
    editions = []
    for code, (label, unit) in fields.items():
        for row in levels(db, code, lineage=source_inputs is not None):
            if end and row["publication_date"] > end:
                continue
            if source_inputs is not None:
                editions.append(dict(row))
            if published is not None:
                first = published.setdefault(
                    str(row["period"]), row["publication_date"]
                )
                published[str(row["period"])] = min(first, row["publication_date"])
            by_edition[row["publication_date"]][row["period"]].append(
                f"{label} {row['value']:,.6g} {unit}"
            )
    if source_inputs is not None:
        source_inputs["EIA/WPSR/editions"] = editions
    return {
        day: "Publisher WPSR edition · "
        + " | ".join(
            f"Week ending {period} · " + " · ".join(values)
            for period, values in sorted(periods.items())
        )
        for day, periods in by_edition.items()
    }

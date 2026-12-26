"""Independent U.S. natural gas readings from the dashboard's retained datasets."""

import csv
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from backend.analytics.assessment import gas_weather
from backend.analytics.asof import wngsr_archive
from backend.analytics.assessment.calculations import (
    finite,
    net_open_interest,
    previous_period,
)
from backend.analytics.assessment.oil_components import (
    anchored,
    component,
    point,
    ranked,
    steo_scores,
)
from backend.analytics.inventory_intel.data import NEW_YORK, Obs
from backend.analytics.inventory_intel.seasonal import SeasonalSeries
from backend.common.release_schedule import release_status
from backend.common.seasonal_dates import shift_year
from backend.common.stats import midpoint_percentile
from backend.markets.energy import eia930, gas_monthly, gas_storage
from backend.markets.energy.catalog import Catalog, NotPublished
from backend.markets.pricing.build import bar_spread
from backend.storage import datasets, for_root

PHYSICAL = "Physical fundamentals"
FORECAST = "Forecast outlook"
FINANCIAL = "Financial positioning & curve"
CONTEXT = "Physical context"
STORAGE = "us_working_gas_storage"
REGIONS = {
    "east": "East",
    "midwest": "Midwest",
    "mountain": "Mountain",
    "pacific": "Pacific",
    "south_central": "South Central",
}
SECTORS = ("residential", "commercial", "industrial", "power")
DEMAND = {f"gas_{sector}_consumption": 1 for sector in SECTORS}
TRADE = {"gas_lng_exports": 1, "gas_pipeline_exports": 1, "gas_pipeline_imports": -1}
STEO_LEGS = {
    "ngprpus": 1,
    "ngimpus_pipe": 1,
    "ngexpus_pipe": -1,
    "ngexpus_lng": -1,
    "ngtcpus": -1,
}
VINTAGE = "Latest published data · revised history"
EDITION = "Verified EIA STEO editions"
COT_CODE = "CFTC_Contract_Market_Code"
COT_DATASET = "clean.cftc.cftc_disaggregated_all"
COT_FIELDS = (
    "M_Money_Positions_Long_All",
    "M_Money_Positions_Short_All",
    "Open_Interest_All",
)


def number(value):
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if finite(value) else None


def storage_reading(key, label, values, now, *, headline=False, pace=False):
    today = now.astimezone(NEW_YORK).date()
    series = SeasonalSeries(
        [Obs(str(day), value, None) for day, value in sorted(values.items())], "weekly"
    )
    history = []
    for day, value in sorted(values.items()):
        if day < shift_year(today, 6):
            continue
        reference = series.seasonal_level(day, value, 5)
        rank = series.seasonal_percentile(day, value, 5) if headline else {}
        score = 100 - rank["percentile"] if "percentile" in rank else None
        if pace:
            change = series.change_at(day)
            reference = series.seasonal_change(day, change, 5, 20)
            value = change / 7 if change is not None else None
        baseline = reference.get("norm" if pace else "average")
        if pace and baseline is not None:
            baseline /= 7
        history.append(
            point(
                day,
                None,
                value,
                score,
                baseline=baseline,
                deviation=value - baseline
                if baseline is not None and value is not None
                else None,
                sample=rank.get("n")
                if headline
                else 5
                if baseline is not None
                else None,
                reason=rank.get("reason")
                or reference.get("reason")
                or reference.get("norm_reason"),
            )
        )
    method = (
        "Weekly stock change divided by seven. Positive is a net injection, negative a net withdrawal. "
        "The reference averages the matched weeks from five prior years; consecutive weeks are required."
        if pace
        else "The seasonal average uses the matched week in each of the five prior years."
    )
    if headline:
        method += (
            " The score inverts the stock percentile across the matched week ±2 weeks in each of those years "
            "(20 observations minimum). Lower stocks score higher."
        )
    result = component(
        key,
        label,
        PHYSICAL if headline else CONTEXT,
        "Bcf/d" if pace else "Bcf",
        method,
        history,
        stale_days=16,
    )
    if result["current"]:
        result["release_schedule"] = "eia_wngsr"
        result["release_state"] = release_status(
            "eia_wngsr", result["current"]["date"], now
        )["state"]
    return dict(
        result,
        basis=f"EIA weekly storage · {VINTAGE}",
        context=not headline,
        frequency="weekly",
    )


def monthly_reading(
    key, label, legs, monthly, today, *, direction=None, now=None, latest=None
):
    periods = set().union(*(monthly.get(code, {}) for code in legs))
    if latest:
        periods = {day for day in periods if day <= latest}
        periods.add(latest)
    period = sorted(periods)
    levels = {}
    for day in period:
        values = [monthly.get(code, {}).get(day) for code in legs]
        if all(finite(value) for value in values):
            levels[day] = sum(
                value * sign for value, sign in zip(values, legs.values())
            )
    changes = {
        day: value - levels[prior]
        for day, value in levels.items()
        if (prior := shift_year(day, 1)) in levels
    }
    history = []
    for day in period:
        if day < shift_year(today, 6):
            continue
        change = changes.get(day)
        sample = [
            value
            for prior, value in changes.items()
            if shift_year(day, 3) <= prior < day
        ]
        score = (
            midpoint_percentile(
                change * direction, [v * direction for v in sample], minimum=24
            )
            if direction is not None and change is not None
            else None
        )
        reason = None
        if day not in levels:
            missing = sum(not finite(monthly.get(code, {}).get(day)) for code in legs)
            reason = f"Incomplete month: {missing} of {len(legs)} input series missing"
        elif change is None:
            reason = "Same month last year is unavailable"
        elif direction is not None and score is None:
            reason = f"{len(sample)} prior changes available; 24 required"
        history.append(
            point(
                day,
                None,
                change,
                score,
                level=levels.get(day),
                sample=len(sample) if direction is not None else None,
                reason=reason,
            )
        )

    method = "Change from the same month last year in daily rates. Monthly volumes are divided by calendar days."
    if key == "demand":
        method += " The four end-use sectors are summed, then ranked once."
    if key == "trade":
        method += " Adds LNG exports to pipeline exports less pipeline imports for the same month."
    if direction is not None:
        method += " Ranked against year-on-year changes in the preceding three years (24 months minimum)."
        method += (
            " Lower production scores higher."
            if direction < 0
            else " A larger increase scores higher."
        )
    current = history[-1] if history else None
    result = component(
        key,
        label,
        CONTEXT if direction is None else PHYSICAL,
        "Bcf/d",
        method,
        history,
        current=current,
    )
    if current:
        result["release_schedule"] = "eia_ngm"
        result["release_state"] = release_status("eia_ngm", current["date"], now)[
            "state"
        ]
    return dict(
        result,
        basis=f"EIA Natural Gas Monthly · {VINTAGE}",
        context=direction is None,
        frequency="monthly",
    )


def generation_history(hours, now):
    today = now.astimezone(eia930.UTC).date()
    return [
        point(
            day["date"],
            None,
            day["value"],
            None,
            sample=day["observedHours"],
            reason="Incomplete UTC day" if day["value"] is None else None,
        )
        for day in eia930.daily_points(hours)
        if str(today - timedelta(days=400)) <= day["date"] < str(today)
    ]


def gas_forecast(current, previous):
    issue = date.fromisoformat(current["vintage"] + "-01")
    months = [
        divmod(issue.year * 12 + issue.month - 1 + offset, 12) for offset in range(1, 4)
    ]
    targets = [f"{year:04d}-{month + 1:02d}" for year, month in months]
    days = [monthrange(*map(int, month.split("-")))[1] for month in targets]

    def balance(edition):
        series = edition["series"]
        totals = dict.fromkeys(targets, 0.0)
        for code, sign in STEO_LEGS.items():
            meta = series.get(code, {})
            if meta.get("unit") != "Bcf/d" or meta.get("table") != "5atab":
                return None
            forecasts = {
                row["period"]: row["value"]
                for row in edition["curves"][code]
                if row.get("status") == "estimate_forecast" and finite(row.get("value"))
            }
            if not all(month in forecasts for month in targets):
                return None
            for month in targets:
                totals[month] += sign * forecasts[month]
        return sum(totals[month] * count for month, count in zip(targets, days)) / sum(
            days
        )

    level = balance(current)
    revision = None
    if (
        level is not None
        and previous
        and previous["vintage"] == str(previous_period(issue, "monthly"))[:7]
        and all(
            current["series"].get(code, {}).get("definition")
            and current["series"][code]["definition"]
            == previous["series"].get(code, {}).get("definition")
            for code in STEO_LEGS
        )
    ):
        before = balance(previous)
        if before is not None:
            revision = level - before
    return level, revision, targets


def forecasts(root, today, *, memo=None):
    histories = ([], [])
    for released, (level, revision, targets) in steo_scores(
        root, str(today), tuple(STEO_LEGS), gas_forecast, memo
    ):
        for history, value, scale in zip(histories, (level, revision), (20, 2)):
            history.append(
                point(
                    released,
                    released,
                    value,
                    anchored(-value, scale) if value is not None else None,
                    targets=targets,
                    reason="A comparable forecast edition or required input is unavailable"
                    if value is None
                    else None,
                )
            )
    return [
        dict(
            component(
                key,
                label,
                FORECAST,
                "Bcf/d",
                method,
                sorted(history, key=lambda p: p["date"])[-60:],
                stale_days=45,
            ),
            basis=EDITION,
            frequency="monthly",
        )
        for (key, label, method), history in zip(
            (
                (
                    "outlook",
                    "STEO pre-storage balance",
                    "Dry production plus pipeline imports less pipeline exports, LNG exports and total consumption. "
                    "Excludes LNG imports and supplemental fuels. The next three forecast months are weighted by calendar days. "
                    "A deficit of 20 Bcf/d scores 100, a surplus of 20 scores 0.",
                ),
                (
                    "revision",
                    "STEO balance revision",
                    "Change in the same three forecast months against the preceding comparable edition. "
                    "A tightening of 2 Bcf/d scores 100, a loosening of 2 scores 0.",
                ),
            ),
            histories,
        )
    ]


def positioning_csv(storage):
    return datasets.select_text(
        storage,
        COT_DATASET,
        columns=[COT_CODE, "observation_date", *COT_FIELDS],
        where={COT_CODE: ["023651", "23651", "023651.0", "23651.0"]},
    )


def positioning(root, today):
    text = positioning_csv(for_root(root))
    net, oi = {}, {}
    for row in csv.DictReader((text or "").splitlines()):
        day = row["observation_date"]
        if day >= str(today):
            continue
        long, short, interest = (number(row.get(field)) for field in COT_FIELDS)
        net[day] = long - short if long is not None and short is not None else None
        oi[day] = interest
    ratios = net_open_interest(
        [dict(date=day, value=value) for day, value in net.items()],
        [dict(date=day, value=value) for day, value in oi.items()],
    )
    from backend.common.cot import final

    history = []
    for row in ratios:
        day = date.fromisoformat(row["date"])
        if day < shift_year(today, 6):
            continue
        sample = [
            p["value"]
            for p in ratios
            if str(shift_year(day, 3)) <= p["date"] < str(day)
            and final(p["date"])
            and finite(p["value"])
        ]
        history.append(
            point(
                day,
                None,
                row["value"],
                ranked(row["value"], sample, 1),
                sample=len(sample),
            )
        )
    return dict(
        component(
            "positioning",
            "NYMEX gas managed-money positioning",
            FINANCIAL,
            "% OI",
            "CFTC futures-only managed-money net divided by open interest for market 023651. Ranked against the "
            "preceding three years (52 reports minimum). Higher scores indicate more long exposure.",
            history,
            stale_days=16,
        ),
        basis=f"CFTC disaggregated futures-only · {VINTAGE}",
    )


def curve(root, today):
    rows, reason = bar_spread(root, "NG")
    history = [
        point(
            row["date"],
            None,
            row["value"],
            anchored(row["value"], 0.5),
            legs=row["legs"],
            reason=row["reason"],
        )
        for row in rows
        if str(shift_year(today, 6)) <= row["date"] < str(today)
    ]
    return dict(
        component(
            "curve",
            "Henry Hub M1–M2 calendar spread",
            FINANCIAL,
            "USD/MMBtu",
            "Front minus second consecutive listed NG contract, using proven ranks and full-session IBKR bar closes. "
            "Flat scores 50. Backwardation of $0.50 scores 100 and contango of $0.50 scores 0.",
            history,
            stale_days=7,
        ),
        basis="IBKR historical full-session bar closes · Session dates",
        reason=reason,
    )


def published_storage_comparisons(root, today, *, releases=None):
    history = []
    rows = wngsr_archive.national_releases(root) if releases is None else releases
    for period, fields in sorted(rows.items()):
        compared = wngsr_archive.seasonal_observation(fields)
        if compared and compared["publication_date"] < str(today):
            history.append(
                point(period, compared["publication_date"], compared["value"], None)
            )
    return dict(
        component(
            "storage_published_comparison",
            "Lower 48 storage vs five-year average at release",
            CONTEXT,
            "Bcf",
            "Uses the comparison published in the dated EIA edition and preserves its publication day.",
            history[-312:],
            stale_days=16,
        ),
        basis="Dated EIA WNGSR evidence · Original release comparison",
        context=True,
        frequency="weekly",
    )


_LATEST_GENERATION = object()


def load(
    root,
    now=None,
    *,
    memo=None,
    catalog_generation=_LATEST_GENERATION,
):
    from backend.markets.energy.db import catalog_snapshot

    now = now or datetime.now(timezone.utc)
    today = now.astimezone(NEW_YORK).date()
    configured = gas_monthly.core(gas_monthly.definitions(root))
    published, generation, weekly = {}, {}, {}
    energy_generation = None
    # Read all fundamentals-database inputs inside one batch snapshot and release it
    # before running pure-Python scoring or reading ibkr / positioning databases.
    with catalog_snapshot(root, heavy=True):
        if catalog_generation is not None:
            try:
                with Catalog(root).at(
                    None
                    if catalog_generation is _LATEST_GENERATION
                    else catalog_generation
                ) as view:
                    energy_generation = view.generation
                    weekly = gas_storage.published(view, gas_storage.definitions(root))
                    published = dict(gas_monthly.published(view, configured, now))
                    generation = eia930.published_hours(view, now)
            except NotPublished:
                if catalog_generation is not _LATEST_GENERATION:
                    raise
        wngsr_releases = wngsr_archive.national_releases(root)
    for_root(root).release()

    def storage_levels(name):
        return {
            day: p["value"]
            for p in weekly.get(name, {}).get("points", ())
            if p["value"] is not None and (day := date.fromisoformat(p["date"])) < today
        }

    national = storage_levels(gas_storage.NATIONAL)
    monthly = {
        name: {date.fromisoformat(p["date"]): p["value"] for p in points}
        for name, points in published.items()
    }
    month = max(gas_monthly.coverage(published, configured), default=None)
    latest_month = date.fromisoformat(month) if month else None
    physical = [
        storage_reading(
            "storage", "Lower 48 storage tightness", national, now, headline=True
        ),
        monthly_reading(
            "production",
            "Dry gas production",
            {"gas_dry_production": 1},
            monthly,
            today,
            direction=-1,
            now=now,
            latest=latest_month,
        ),
        monthly_reading(
            "demand",
            "Four-sector gas consumption",
            DEMAND,
            monthly,
            today,
            direction=1,
            now=now,
            latest=latest_month,
        ),
        monthly_reading(
            "trade",
            "LNG and net pipeline exports",
            TRADE,
            monthly,
            today,
            direction=1,
            now=now,
            latest=latest_month,
        ),
    ]
    context = [
        storage_reading(
            "pace", "Lower 48 injection / withdrawal pace", national, now, pace=True
        ),
        published_storage_comparisons(root, today, releases=wngsr_releases),
        *(
            storage_reading(
                region,
                f"{label} working gas",
                storage_levels(f"{STORAGE}_{region}_weekly"),
                now,
            )
            for region, label in REGIONS.items()
        ),
        *(
            monthly_reading(
                sector,
                f"{sector.title()} consumption",
                {f"gas_{sector}_consumption": 1},
                monthly,
                today,
                now=now,
                latest=latest_month,
            )
            for sector in SECTORS
        ),
        *(
            monthly_reading(
                code, label, {code: 1}, monthly, today, now=now, latest=latest_month
            )
            for code, label in zip(
                TRADE, ("LNG exports", "Pipeline exports", "Pipeline imports")
            )
        ),
        dict(
            component(
                "generation",
                "Gas-fired electricity generation",
                CONTEXT,
                "MWh",
                "Sum of 24 hour-ending EIA-930 observations per UTC day. Measures electricity output.",
                generation_history(generation, now),
                stale_days=4,
            ),
            basis=f"EIA-930 Lower 48 · {VINTAGE}",
            context=True,
            frequency="daily",
        ),
    ]
    return dict(
        methodology="us-natural-gas-v2",
        as_of=str(today),
        energy_generation=energy_generation,
        incomplete_storage=[
            weekly[name]["label"] for name in gas_storage.incomplete(weekly)
        ],
        indicators=[
            *physical,
            *gas_weather.readings(root, now),
            *forecasts(root, today, memo=memo),
            curve(root, today),
            positioning(root, today),
            *context,
        ],
    )

"""Descriptive oil readings with a separate evidence clock for each source."""

import json
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from statistics import mean

from backend.analytics.assessment.calculations import (
    completed_observations,
    finite,
    net_open_interest,
)
from backend.analytics.assessment.data import verified
from backend.analytics.assessment.forecasts import steo_analysis
from backend.analytics.market_structure.data import Pricing, PricingUnavailable
from backend.collectors.opec.publication import previous_month
from backend.collectors.steo.publication import (
    NEW_YORK,
    available_at,
    date_cutoff,
    edition_entries,
    select_editions,
    unresolved_edition_conflicts,
)
from backend.common.seasonal_dates import shift_year
from backend.common.stats import midpoint_percentile
from backend.markets.pricing.contracts import product_rows, synchronized, timestamp

WEEKLY = (
    ("production", "U.S. crude production", ("WCRFPUS2",), -1),
    ("consumption", "U.S. products supplied", ("WRPUPUS2",), 1),
    ("refinery", "U.S. refinery crude inputs", ("WCRRIUS2",), 1),
    ("flows", "U.S. net crude exports", ("WCREXUS2", "WCRIMUS2"), 1),
)
COT = ("cl_nymex/managed_money_net", "cl_nymex/open_interest")
WORLD = ("papr_world", "patc_world")


def point(period, edition, value, score, **details):
    return dict(
        date=str(period),
        edition=edition,
        value=value,
        score=score,
        contribution=None if score is None else score - 50,
        **details,
    )


_FROM_HISTORY = object()


def component(
    key, label, group, unit, method, history=(), current=_FROM_HISTORY, stale_days=0
):
    if current is _FROM_HISTORY:
        current = history[-1] if history else None
    return dict(
        key=key,
        label=label,
        group=group,
        unit=unit,
        method=method,
        current=current,
        stale_days=stale_days,
        history=history,
    )


def trend(day, get):
    """Four on four using exact weeks. A missing input invalidates the window."""
    weeks = [get(str(day - timedelta(weeks=i))) for i in range(8)]
    return mean(weeks[:4]) - mean(weeks[4:]) if all(finite(v) for v in weeks) else None


def ranked(value, sample, direction):
    return midpoint_percentile(
        value * direction if value is not None else None,
        [v * direction for v in sample],
        minimum=52,
    )


def weekly_components(archive, current, today, *, memo=None):
    output = []
    for key, label, codes, direction in WEEKLY:
        series = [
            {
                week: (released, value)
                for week, released, value in archive.get(code, ())
                if week < released < today and finite(value)
            }
            for code in codes
        ]
        periods = sorted(set().union(*series))

        def observation(week, cutoff):
            rows = [s.get(week) for s in series]
            if any(row is None or row[0] > cutoff for row in rows):
                return None
            if len(rows) == 2 and rows[0][0] != rows[1][0]:
                return None
            return rows[0][1] - rows[1][1] if len(rows) == 2 else rows[0][1]

        def score(records, day, edition, value):
            start = str(shift_year(day, 3))
            end = str(day)
            return ranked(
                value,
                [
                    p["value"]
                    for p in records
                    if start <= p["date"] < end
                    and p["edition"] <= edition
                    and p["value"] is not None
                ],
                direction,
            )

        def history():
            records = []
            for week in periods:
                day = date.fromisoformat(week)
                release = min(s[week][0] for s in series if week in s)
                value = trend(day, lambda w: observation(w, release))
                records.append(
                    point(day, release, value, score(records, day, release, value))
                )
            return records

        records = memo(f"wpsr_{key}", series, history) if memo else history()
        live = [current.get(code, {}) for code in codes]
        latest = max((week for s in live for week in s), default="")
        archived_week = periods[-1] if periods else ""
        snapshot = None
        if latest > archived_week or (
            latest and latest == archived_week and records[-1]["score"] is None
        ):
            day = date.fromisoformat(latest)

            def live_value(week):
                values = [s.get(week) for s in live]
                if not all(finite(v) for v in values):
                    return None
                return values[0] - values[1] if len(values) == 2 else values[0]

            value = trend(day, live_value)
            normalized = score(records, day, today, value)
            if latest > archived_week or normalized is not None:
                snapshot = point(
                    day,
                    None,
                    value,
                    normalized,
                    basis="Published EIA API snapshot",
                )
        # Omit warm-up from the chart while preserving missing observations thereafter.
        start = next(
            (i for i, p in enumerate(records) if p["score"] is not None), len(records)
        )
        method = (
            "Change in the four-week average versus the preceding four weeks, ranked against "
            "prior changes from three years of original WPSR editions (52 minimum). "
            + (
                "Lower production raises the score."
                if direction < 0
                else "A larger increase raises the score."
            )
        )
        if key == "consumption":
            method += " Products supplied is EIA’s proxy for consumption."
        if key == "flows":
            method += " Net exports equal crude exports minus imports. Positive changes reduce U.S. crude availability."
        output.append(
            component(
                key,
                label,
                "Physical fundamentals",
                "mb/d",
                method,
                records[start:],
                snapshot or (records[-1] if records else None),
                21,
            )
        )
    return output


def anchored(value, scale):
    return None if value is None else 50 + 50 * max(-1, min(1, value / scale))


@lru_cache(maxsize=62)
def _forecast(directory, filename, checksum, codes, file_version):
    payload = verified(directory, {"file": filename, "sha256": checksum})
    return dict(
        vintage=payload["vintage"],
        released=payload["released"],
        series={code: payload["series"].get(code, {}) for code in codes},
        curves={code: payload["curves"].get(code, []) for code in codes},
    )


def _steo_values(current, previous):
    month = current["vintage"]
    year, m = map(int, month.split("-"))
    targets = [
        f"{year + (m + offset - 1) // 12:04d}-{(m + offset - 1) % 12 + 1:02d}"
        for offset in range(1, 4)
    ]
    last_month = f"{year - (m == 1):04d}-{(m - 2) % 12 + 1:02d}"
    before = previous if previous and previous["vintage"] == last_month else None
    analysis = steo_analysis(current, before, targets[0])
    rows = {r["period"]: r for r in analysis["balances"]}

    def forecasts(payload):
        return {
            p["period"]
            for p in payload["curves"][WORLD[0]]
            if p.get("status") == "estimate_forecast"
        } & {
            p["period"]
            for p in payload["curves"][WORLD[1]]
            if p.get("status") == "estimate_forecast"
        }

    def average(key, eligible):
        if not set(targets) <= eligible:
            return None
        values = [rows.get(t, {}).get(key) for t in targets]
        days = [monthrange(*map(int, t.split("-")))[1] for t in targets]
        return (
            sum(v * d for v, d in zip(values, days)) / sum(days)
            if all(finite(v) for v in values)
            else None
        )

    available = forecasts(current)
    return (
        average("implied_balance", available),
        average("revision", available & forecasts(before)) if before else None,
        targets,
    )


def _steo_entries(root, today):
    directory = root / "data/derived/steo"
    try:
        index = json.loads((directory / "index.json").read_bytes())
    except (OSError, ValueError, KeyError):
        index = {}
    cutoff = min(date_cutoff(date.fromisoformat(today)), datetime.now(timezone.utc))
    entries = edition_entries(index)
    ambiguous = set()
    first = select_editions(entries, cutoff, first=True, ambiguous=ambiguous)
    eligible = [
        (available_at(entry), entry) for entry in first if entry.get("released")
    ]
    # Preserve the missing score boundary instead of carrying the older issue.
    for vintage in ambiguous:
        at = min(
            available_at(r)
            for r in entries
            if r["vintage"] == vintage and available_at(r)
        )
        eligible.append((at, {"vintage": vintage, "ambiguous": True}))
    eligible = sorted(eligible, key=lambda pair: pair[1]["vintage"])[-61:]
    return directory, eligible, index.get("edition_conflicts", []), cutoff


def _edition_version(directory, entry):
    try:
        info = (directory / entry["file"]).stat()
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except (OSError, KeyError, TypeError):
        return None


def _verified_steo_edition(directory, entry, codes):
    try:
        current = _forecast(
            directory,
            entry["file"],
            entry["sha256"],
            codes,
            _edition_version(directory, entry),
        )
        if (current["vintage"], current["released"]) == (
            entry["vintage"],
            entry["released"],
        ):
            return current
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def _steo_pairs(root, today):
    directory, entries, conflicts, cutoff = _steo_entries(root, today)
    previous = None
    previous_at = None
    for instant, entry in entries:
        local = instant.astimezone(NEW_YORK)
        score_day = local.date() + timedelta(days=local != date_cutoff(local.date()))
        score_at = min(date_cutoff(score_day), cutoff)
        errors = unresolved_edition_conflicts(conflicts, score_at)
        prior = (
            previous
            if previous_at is not None
            and not previous.get("ambiguous")
            and previous_at <= instant
            and previous["vintage"] == previous_month(entry["vintage"])
            and previous["vintage"] not in errors
            else None
        )
        verified = not entry.get("ambiguous") and entry["vintage"] not in errors
        yield directory, score_day.isoformat(), entry if verified else None, prior
        previous, previous_at = entry, instant
    if entries and score_day.isoformat() < today:
        # The release score may have been valid on its own day but cannot
        # stand in for the active edition during a later unresolved conflict.
        errors = unresolved_edition_conflicts(conflicts, cutoff)
        if previous["vintage"] in errors:
            yield directory, today, None, None


def steo_editions(root, today, codes):
    for directory, day, entry, prior in _steo_pairs(root, today):
        yield (
            day,
            _verified_steo_edition(directory, entry, codes) if entry else None,
            _verified_steo_edition(directory, prior, codes) if prior else None,
        )


def steo_scores(root, today, codes, calculate, memo):
    """Reuse a score only while both verified edition inputs still match."""
    for directory, day, entry, prior in _steo_pairs(root, today):
        unavailable = (None, None, [])
        if entry is None:
            yield day, unavailable
            continue
        verified = False

        def compute():
            nonlocal verified
            current = _verified_steo_edition(directory, entry, codes)
            previous = (
                _verified_steo_edition(directory, prior, codes) if prior else None
            )
            verified = current is not None and (not prior or previous is not None)
            try:
                return calculate(current, previous) if current else unavailable
            except (KeyError, TypeError, ValueError):
                return unavailable

        if memo:
            dependencies = [
                (item, _edition_version(directory, item))
                for item in (entry, prior)
                if item
            ]
            values = memo(
                f"steo_{entry['vintage']}", dependencies, compute, keep=lambda: verified
            )
        else:
            values = compute()
        yield day, values


def steo_components(root, today, *, memo=None):
    histories = ([], [])
    for day, values in steo_scores(root, today, WORLD, _steo_values, memo):
        balance, revision, targets = values
        for history, value, scale in zip(histories, (balance, revision), (2, 1)):
            history.append(
                point(
                    day,
                    day,
                    value,
                    anchored(-value, scale) if value is not None else None,
                    targets=targets,
                )
            )
    return [
        component(
            "balance",
            "World liquids supply–demand balance",
            "Forecast fundamentals",
            "mb/d",
            "EIA STEO supply minus consumption across the next three forecast months, weighted by days. "
            "A deficit raises the score. ±2 mb/d maps to the ends of the scale.",
            sorted(histories[0], key=lambda p: p["date"])[-60:],
            stale_days=45,
        ),
        component(
            "steo",
            "STEO balance revision",
            "Forecast fundamentals",
            "mb/d",
            "Change in the same three forecast months versus the preceding edition. A smaller surplus "
            "raises the score. ±1 mb/d maps to the ends of the scale.",
            sorted(histories[1], key=lambda p: p["date"])[-60:],
            stale_days=45,
        ),
    ]


def curve_component(root, now):
    history = []
    try:
        data = Pricing(root).contracts() or {}
        for snapshot in data.get("snapshots", []):
            evidence = snapshot.get("provenance", {}).get("products", {}).get("CL", {})
            if (
                evidence.get("quality") != "settlement"
                or snapshot["price_type"] != "settlement"
            ):
                continue
            captured = timestamp(evidence["capturedAt"])
            if not timestamp(snapshot["observed_at"]) <= captured <= now:
                continue
            legs = product_rows(snapshot, "CL")[:2]
            if len(legs) != 2 or synchronized(
                legs, snapshot, data["synchronizationSeconds"]
            ):
                continue
            front, second = legs
            a, b = [date.fromisoformat(r["delivery_month"] + "-01") for r in legs]
            if (b.year - a.year) * 12 + b.month - a.month != 1:
                continue
            value = front["price"] - second["price"]
            if finite(value):
                history.append(
                    point(
                        snapshot["trading_date"],
                        evidence["capturedAt"],
                        value,
                        anchored(value, 2),
                        legs=[r["contract_id"] for r in legs],
                    )
                )
    except (OSError, ValueError, KeyError, TypeError, PricingUnavailable):
        history = []
    history.sort(key=lambda p: p["date"])
    return component(
        "curve",
        "WTI front calendar spread",
        "Market structure",
        "USD/bbl",
        "First minus second consecutive listed CL settlements. Backwardation is above 50, contango below 50. "
        "±$2/bbl maps to the ends of the scale. Availability is the retained capture time.",
        history,
        stale_days=7,
    )


def _positioning_reading(pairs):
    from backend.common.cot import weekly_rows

    ratios = weekly_rows(
        sorted(
            (p for p in net_open_interest(*pairs) if finite(p["value"])),
            key=lambda p: p["date"],
        ),
        live=True,
    )
    if not ratios:
        return None
    latest = max(ratios, key=lambda p: p["date"])
    if any(p["date"] > latest["date"] for leg in pairs for p in leg):
        return None
    day = date.fromisoformat(latest["date"])
    sample = [
        p["value"] for p in ratios if str(shift_year(day, 3)) <= p["date"] < str(day)
    ]
    return (
        day,
        latest["value"],
        midpoint_percentile(latest["value"], sample, minimum=52),
    )


def positioning_history(revisions, now):
    """Replay retained catalog captures and take at most one reading per capture day."""
    state = ({}, {})
    events = sorted(
        ((timestamp(row[0]), *row[1:]) for row in revisions), key=lambda row: row[0]
    )
    today = now.astimezone(NEW_YORK).date()
    history = []
    previous = None
    for day, rows in groupby(
        events, key=lambda row: row[0].astimezone(NEW_YORK).date()
    ):
        if day >= today:
            break
        for captured, batch in groupby(rows, key=lambda row: row[0]):
            readings = {}
            for _, source, report, value in batch:
                readings.setdefault((source, report), set()).add(value)
            for (source, report), values in readings.items():
                state[source][report] = values.pop() if len(values) == 1 else None
        reading = _positioning_reading(
            [
                [dict(date=d, value=v) for d, v in leg.items() if d <= str(day)]
                for leg in state
            ]
        )
        if reading and reading != previous and reading[2] is not None:
            report, value, score = reading
            history.append(
                point(day, captured.isoformat(), value, score, report=str(report))
            )
            previous = reading
    return history


def positioning_component(points, revisions, now):
    pairs = [
        list(completed_observations(points.get(code, []), "weekly", now))
        for code in COT
    ]
    reading = _positioning_reading(pairs)
    snapshot = None
    if reading:
        day, value, score = reading
        snapshot = point(
            day,
            None,
            value,
            score,
            basis="Published CFTC snapshot",
        )
    return component(
        "positioning",
        "WTI managed-money positioning",
        "Financial positioning",
        "% OI",
        "Disaggregated futures-only managed-money net divided by open interest. Ranked versus the preceding "
        "three years (52 reports minimum). Higher scores indicate more long exposure. "
        "History starts with retained local catalog captures and is dated by capture day. "
        "Annual files do not establish original publication dates.",
        positioning_history(revisions, now),
        current=snapshot,
        stale_days=16,
    )


def load_components(view, archive, current, cot, revisions, now, *, memo=None):
    root = Path(view) if isinstance(view, (str, Path)) else view.root
    today = now.astimezone(NEW_YORK).date()
    return [
        *weekly_components(archive, current, today.isoformat(), memo=memo),
        *steo_components(root, today.isoformat(), memo=memo),
        curve_component(root, now),
        positioning_component(cot, revisions, now),
    ]

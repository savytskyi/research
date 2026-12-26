"""Pure calculations. No prices, learned weights, interpolation or causal claims."""

from calendar import monthrange
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from backend.common.stats import midpoint_percentile as percentile
from backend.markets.energy.pit import date_bound, timestamp

VERSION = "oil-evidence-v6"
DAYS = {"daily": 1, "weekly": 7, "monthly": 31, "business_daily": 1}


def finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def period_end(period, frequency):
    d = date.fromisoformat(period[:10])
    if frequency == "monthly":
        return d.replace(day=monthrange(d.year, d.month)[1])
    if frequency == "quarterly":
        month = ((d.month - 1) // 3 + 1) * 3
        return d.replace(month=month, day=monthrange(d.year, month)[1])
    if frequency == "annual":
        return d.replace(month=12, day=31)
    return d


def previous_period(day, frequency):
    if frequency in ("monthly", "quarterly", "annual"):
        months = {"monthly": 1, "quarterly": 3, "annual": 12}[frequency]
        year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
        return day.replace(year=year, month=month + 1, day=1)
    previous = day - timedelta(days=DAYS[frequency])
    if frequency == "business_daily":
        while previous.weekday() >= 5:
            previous -= timedelta(days=1)
    return previous


WEEKLY_TOLERANCE_DAYS = 3


def window_slots(reported_period, frequency, count, reported):
    """``count`` period dates back from ``reported_period``. A weekly slot takes the report dated within
    WEEKLY_TOLERANCE_DAYS of its expected week (nearest first; each report fills one week), so a holiday-shifted
    report (CFTC COT dated Monday instead of Tuesday) still fills its week. Unmatched slots keep the expected date."""
    slots, used = [], set()
    cursor = date.fromisoformat(reported_period)
    for _ in range(count):
        slot = cursor.isoformat()
        if frequency == "weekly":
            for offset in sorted(
                range(-WEEKLY_TOLERANCE_DAYS, WEEKLY_TOLERANCE_DAYS + 1),
                key=lambda k: (abs(k), k),
            ):
                candidate = (cursor + timedelta(days=offset)).isoformat()
                if candidate in reported and candidate not in used:
                    slot = candidate
                    break
        used.add(slot)
        slots.append(slot)
        cursor = previous_period(cursor, frequency)
    return slots


def completed_observations(points, frequency, as_of):
    """Date cutoffs are for live snapshot calculations; instants require availability evidence.

    For historical research the caller must supply vintages (for example via energy.pit).
    A recorded timestamp is a conservative first-seen bound when no release time is known.
    """
    historical = isinstance(as_of, datetime)
    if historical:
        cutoff = timestamp(as_of.isoformat())
        report_day = cutoff.date()
    else:
        report_day = as_of
        end = datetime.combine(
            as_of + timedelta(days=1), datetime.min.time(), timezone.utc
        )
        cutoff = min(datetime.now(timezone.utc), end - timedelta(microseconds=1))
    for point in points:
        if period_end(point["date"], frequency) > report_day:
            continue
        available = point.get("available_at") or point.get("published_at")
        if historical:
            available = available or point.get("recorded_at")
            if available is None:
                continue
        if available:
            # Treat release instants as inclusive, and date-only evidence
            # conservatively under the same policy as historical vintages.
            known_at = (
                date_bound(available, latest=True)
                if len(available) == 10
                else timestamp(available)
            )
            if known_at > cutoff:
                continue
        yield point


def calculate(meta, points, as_of, rule="context", polarity=1):
    """Four weekly reports vs preceding four, or adjacent complete months.

    Stocks use seasonal levels; positioning uses four-report changes in net/OI.
    Missing slots invalidate a window rather than being silently skipped.
    """
    frequency = meta["frequency"]
    completed_points = list(completed_observations(points, frequency, as_of))
    if isinstance(as_of, datetime):
        as_of = as_of.astimezone(timezone.utc).date()
    if rule == "positioning" and meta["source"] == "CFTC":
        from backend.common.cot import weekly_rows

        completed_points = weekly_rows(
            sorted(completed_points, key=lambda p: p["date"]), live=True
        )
    completed = {p["date"]: p for p in completed_points}
    duplicate_periods = len(completed_points) - len(completed)
    usable = {d: p for d, p in completed.items() if finite(p.get("value"))}
    reported_period = max(completed, default=None)
    latest = max(usable, default=None)
    base = dict(
        id=meta["id"],
        title=meta["title"],
        source=meta["source"],
        source_series_id=meta.get("source_series_id"),
        product=meta.get("product"),
        metric=meta.get("metric"),
        scope=meta.get("scope"),
        last_success_at=meta.get("last_success_at"),
        last_upstream_success_at=meta.get("last_upstream_success_at"),
        country=meta.get("country"),
        unit=meta["unit"],
        frequency=frequency,
        rule=rule,
        family=meta.get("family", meta["source"]),
        role=meta.get("role", "vote"),
        chart=meta.get("chart", "/oil-market/evidence/" + meta["id"]),
        input_sha256=meta.get("sha256"),
        sync_status=meta.get("sync_status", "unknown"),
        cached_fallback=meta.get("cached_fallback", False),
        duplicate_periods=duplicate_periods,
        direction="neutral",
        eligible=False,
    )
    if latest is None:
        return dict(
            base,
            freshness="missing",
            reason="No completed numeric observations",
            current=None,
            recent_change=None,
            percentile=None,
            coverage=0,
            history_count=0,
            history_first=None,
            period=None,
            age_days=None,
        )
    day = date.fromisoformat(latest)
    age = (as_of - period_end(latest, frequency)).days
    stale_after = meta.get(
        "stale_after_days",
        21 if frequency == "weekly" else 120 if frequency == "monthly" else 7,
    )
    freshness = "stale" if age > stale_after else "fresh"
    window = (
        4
        if frequency == "weekly"
        else 7
        if frequency == "daily"
        else 5
        if frequency == "business_daily"
        else 1
    )
    slots = window_slots(reported_period, frequency, 2 * window, completed)
    if (
        rule == "positioning"
        and meta["source"] == "CFTC"
        and reported_period >= "2026-12-14"
    ):
        from backend.common.cot import week, final

        by_week = {week(d): d for d in completed if final(d)}
        slots = [
            by_week.get(week(reported_period) - timedelta(weeks=i))
            for i in range(2 * window)
        ]
    coverage = sum(d in usable for d in slots) / len(slots)
    current = usable[latest]["value"]
    change = pct = None
    if coverage == 1:
        now = statistics.mean(usable[d]["value"] for d in slots[:window])
        before = statistics.mean(usable[d]["value"] for d in slots[window:])
        change = now - before
        pct = 100 * change / abs(before) if before else None
    history = [
        p
        for d, p in usable.items()
        if day - timedelta(days=1826) <= date.fromisoformat(d) <= day
    ]
    seasonal = rule in ("stocks", "flow") or meta.get("metric") in (
        "stocks",
        "hdd",
        "cdd",
        "temperature_anomaly",
        "flights",
        "throughput",
        "imports",
        "exports",
    )
    if seasonal:
        # Prior same-month observations; excludes the entire current calendar year.
        sample = [
            p["value"]
            for p in history
            if date.fromisoformat(p["date"]).month == day.month
            and date.fromisoformat(p["date"]).year < day.year
        ]
        minimum = 15 if frequency == "weekly" else 4 if frequency == "monthly" else 60
    else:
        sample = [p["value"] for p in history]
        minimum = 52 if frequency == "weekly" else 24 if frequency == "monthly" else 252
    rank = percentile(current, sample, minimum)
    signal = 0
    if rule == "market" and rank is not None:
        signal = 1 if rank >= 80 else -1 if rank <= 20 else 0
    elif rule == "spread":
        signal = 1 if current > 0 else -1 if current < 0 else 0
    elif rule == "stocks" and rank is not None:
        signal = 1 if rank <= 20 else -1 if rank >= 80 else 0
    elif rule in ("flow", "production") and pct is not None:
        # Flow requires seasonally consistent levels AND a material recent change.
        signal = (1 if pct >= 1 else -1 if pct <= -1 else 0) * polarity
        if rule == "flow" and (
            rank is None or (signal > 0 and rank < 60) or (signal < 0 and rank > 40)
        ):
            signal = 0
    elif rule == "positioning" and change is not None:
        signal = 1 if change >= 1 else -1 if change <= -1 else 0
    trend_conflict = (
        change is not None
        and signal != 0
        and (
            (rule == "stocks" and change * signal > 0)
            or (rule == "market" and change * signal < 0)
        )
    )
    usable_calculation = (
        rank is not None
        if rule in ("stocks", "market")
        else pct is not None
        if rule in ("production", "flow")
        else change is not None
        if rule == "positioning"
        else True
    )
    if rule == "flow":
        usable_calculation = usable_calculation and rank is not None
    eligible = (
        duplicate_periods == 0
        and usable_calculation
        and freshness == "fresh"
        and coverage == 1
        and meta.get("role", "vote") == "vote"
        and (rule not in ("stocks", "market") or rank is not None)
        and (rule != "flow" or rank is not None)
    )
    return dict(
        base,
        current=current,
        period=latest,
        reported_period=reported_period,
        age_days=age,
        stale_after_days=stale_after,
        freshness=freshness,
        recent_change=change,
        recent_pct=pct,
        coverage=coverage,
        percentile=rank,
        percentile_sample=len(sample),
        percentile_basis="Prior five years, same calendar month"
        if seasonal
        else "Trailing 1826 days including current; midrank ties",
        history_count=len(usable),
        history_first=min(usable),
        trend_conflict=trend_conflict,
        revision_id=usable[latest].get("revision_id"),
        raw_sha256=usable[latest].get("raw_sha256"),
        comparison_window=window,
        eligible=eligible,
        direction=("bullish" if signal > 0 else "bearish" if signal < 0 else "neutral")
        if eligible
        else "neutral",
        reason="Duplicate reported periods: excluded"
        if duplicate_periods
        else "Stale: excluded"
        if freshness == "stale"
        else "Recent window incomplete: excluded"
        if coverage < 1
        else "Required calculation or historical sample unavailable: excluded"
        if not usable_calculation
        else "Context only"
        if base["role"] != "vote"
        else "Rule applied",
        calculation=(
            "Market: crack percentile ≥80 bullish / ≤20 bearish; front-minus-next spread sign confirms "
            "tightness separately. Stocks: seasonal percentile ≤20 bullish, ≥80 bearish. Flows: recent "
            "average change ≥1% / ≤−1% with seasonal percentile ≥60 / ≤40. Production: change ≥1% "
            "bearish / ≤−1% bullish. Positioning: net/OI change ≥1 / ≤−1 percentage point. Context has no vote."
        ),
    )


def net_open_interest(net, open_interest):
    """Same-date managed-money net divided by strictly positive open interest."""
    grouped = {}
    for p in open_interest:
        grouped.setdefault(p["date"], []).append(p.get("value"))
    denominator = {
        d: values[0]
        for d, values in grouped.items()
        if len(values) == 1 and finite(values[0]) and values[0] > 0
    }
    return [
        dict(
            p,
            value=100 * p["value"] / denominator[p["date"]]
            if finite(p.get("value")) and p["date"] in denominator
            else None,
        )
        for p in net
    ]


def aggregate(evidence, minimum=2):
    # A country/product proliferation cannot increase a source family's weight.
    groups = {}
    for row in evidence:
        if row.get("eligible") and row.get("role", "vote") == "vote":
            groups.setdefault(row["family"], []).append(row)
    expected_rows = {}
    for row in evidence:
        if row.get("role", "vote") == "vote":
            expected_rows.setdefault(row["family"], []).append(row)
    votes = {}
    for family, rows in groups.items():
        if len(rows) / len(expected_rows[family]) < 0.75:
            continue
        signs = {r["direction"] for r in rows if r["direction"] != "neutral"}
        votes[family] = next(iter(signs)) if len(signs) == 1 else "neutral"
    bullish = sum(v == "bullish" for v in votes.values())
    bearish = sum(v == "bearish" for v in votes.values())
    enough = len(votes) >= minimum
    direction = (
        "bullish"
        if enough and bullish >= minimum and bearish == 0
        else "bearish"
        if enough and bearish >= minimum and bullish == 0
        else "neutral"
    )
    expected = len({r["family"] for r in evidence if r.get("role", "vote") == "vote"})
    completeness = len(votes) / expected if expected else 0
    degraded = any(
        r.get("trend_conflict")
        or r.get("sync_status") not in ("ok", "current")
        or r.get("cached_fallback")
        or r.get("partial_cohort")
        for r in evidence
        if r.get("eligible")
    )
    degraded = degraded or any(
        len(groups.get(family, [])) < len(rows)
        for family, rows in expected_rows.items()
    )
    internal_conflict = any(
        len({r["direction"] for r in rows if r["direction"] != "neutral"}) > 1
        for rows in groups.values()
    )
    confidence = (
        "insufficient"
        if not enough
        else "low"
        if completeness < 0.75 or degraded or (bullish and bearish) or internal_conflict
        else "medium"
    )
    # Never claim high global confidence from incomplete selected-country proxies.
    state = (
        "insufficient evidence"
        if not enough
        else "conflicting evidence"
        if bullish
        and bearish
        or internal_conflict
        or any(r.get("trend_conflict") for r in evidence if r.get("eligible"))
        else "directional evidence"
        if direction != "neutral"
        else "balanced / below thresholds"
    )
    eligible_rows = [
        r for r in evidence if r.get("eligible") and r.get("role", "vote") == "vote"
    ]
    bullish_rows = [r["id"] for r in eligible_rows if r["direction"] == "bullish"]
    bearish_rows = [r["id"] for r in eligible_rows if r["direction"] == "bearish"]
    conflicts = []
    if bullish_rows and bearish_rows:
        conflicts.append(
            dict(
                kind="opposing observations", bullish=bullish_rows, bearish=bearish_rows
            )
        )
    for row in eligible_rows:
        if row.get("trend_conflict"):
            conflicts.append(
                dict(
                    kind="level versus recent change",
                    input=row["id"],
                    detail=row["title"]
                    + ": recent change opposes the historical level signal",
                )
            )
    contradictory = [
        r["id"]
        for r in eligible_rows
        if r.get("trend_conflict")
        or (
            r["direction"] != "neutral"
            and (
                (bool(bullish_rows) and bool(bearish_rows))
                or (direction != "neutral" and r["direction"] != direction)
            )
        )
    ]
    return dict(
        direction=direction,
        state=state,
        confidence=confidence,
        completeness=completeness,
        eligible_families=len(votes),
        expected_families=expected,
        family_votes=votes,
        supporting=[
            r["id"]
            for r in eligible_rows
            if r["direction"] == direction and direction != "neutral"
        ],
        contradictory=contradictory,
        bullish_observations=bullish_rows,
        bearish_observations=bearish_rows,
        conflicts=conflicts,
        freshness={
            status: sum(r.get("freshness") == status for r in evidence)
            for status in ("fresh", "stale", "missing")
        },
        evidence=evidence,
    )

"""A descriptive U.S. oil inventory score using the existing WPSR editions."""

from datetime import date, datetime, timezone

from backend.analytics.asof.wpsr_archive import FLOWS, SERIES_UNITS, levels_by_code
from backend.analytics.assessment.calculations import completed_observations, finite
from backend.analytics.assessment.oil_components import COT, load_components
from backend.analytics.inventory_intel.data import NEW_YORK, Obs
from backend.analytics.inventory_intel.seasonal import SeasonalSeries
from backend.common.release_schedule import release_status

COMPONENTS = (
    ("WCESTUS1", "Commercial crude excluding SPR", 0.50),
    ("WGTSTUS1", "Total motor gasoline", 0.25),
    ("WDISTUS1", "Distillate fuel oil", 0.25),
)
VERSION = "us-oil-inventories-v1"
YEARS = 5
MIN_COVERAGE = 0.75


def _snapshot(week, release, readings, archive, cutoff):
    day = date.fromisoformat(week) if week else None
    components = []
    for code, label, weight in COMPONENTS:
        value = readings.get(code)
        seasonal = {}
        reference = {}
        if value is not None:
            # Even a late archived report must already have been available at
            # this edition's cutoff before it can enter the seasonal baseline.
            prior = [
                Obs(period, level, None)
                for period, published, level in archive[code]
                if period < week and published <= cutoff
            ]
            series = SeasonalSeries(prior, "weekly")
            seasonal = series.seasonal_percentile(day, value, YEARS)
            reference = series.seasonal_level(day, value, YEARS)
        percentile = seasonal.get("percentile")
        components.append(
            dict(
                code=code,
                label=label,
                weight=weight,
                value=value,
                seasonal_average=reference.get("average"),
                seasonal_percentile=percentile,
                sample_size=seasonal.get("n", 0),
                normalized=None if percentile is None else 100 - percentile,
                reason="No observation for this report week"
                if value is None
                else seasonal.get("reason"),
            )
        )
    coverage = sum(r["weight"] for r in components if r["normalized"] is not None)
    publishable = coverage >= MIN_COVERAGE
    for row in components:
        eligible = publishable and row["normalized"] is not None
        row["effective_weight"] = row["weight"] / coverage if eligible else None
        row["contribution"] = (
            row["effective_weight"] * (row["normalized"] - 50) if eligible else None
        )
    score = (
        50 + sum(r["contribution"] or 0 for r in components) if publishable else None
    )
    return dict(
        week=week,
        edition=release,
        score=score,
        coverage=coverage,
        components=components,
    )


def _archived_scores(archive):
    by_week = {}
    for code, rows in archive.items():
        for week, published, value in rows:
            by_week.setdefault(week, {}).setdefault(published, {})[code] = value

    history = []
    latest = _snapshot(None, None, {}, archive, None)
    for week, editions in sorted(by_week.items()):
        released = min(editions)
        latest = _snapshot(week, released, editions[released], archive, released)
        if history or latest["score"] is not None:
            history.append(
                dict(
                    date=week,
                    edition=released,
                    score=latest["score"],
                    coverage=latest["coverage"],
                    contributions={
                        r["code"]: r["contribution"] for r in latest["components"]
                    },
                )
            )

    return history, latest


def build(archive, current, now, *, memo=None):
    """Use original editions for history and the published EIA API for newer weeks."""
    today = now.astimezone(NEW_YORK).date().isoformat()
    archive = {
        code: [
            (week, published, value)
            for week, published, value in archive.get(code, ())
            if week <= published < today and finite(value)
        ]
        for code, _, _ in COMPONENTS
    }
    history, latest = (
        memo("wpsr_stocks", archive, lambda: _archived_scores(archive))
        if memo
        else _archived_scores(archive)
    )
    basis = "WPSR original edition" if latest["week"] else None
    current_week = max(
        (week for rows in current.values() for week in rows if week <= today),
        default="",
    )
    if current_week > (latest["week"] or ""):
        latest = _snapshot(
            current_week,
            None,
            {code: rows.get(current_week) for code, rows in current.items()},
            archive,
            today,
        )
        basis = "Published EIA API snapshot"
    status = (
        release_status("eia_wpsr", latest["week"], now)["state"]
        if latest["week"]
        else None
    )
    return dict(
        methodology=VERSION,
        minimum_coverage=MIN_COVERAGE,
        current=dict(latest, basis=basis, release_state=status),
        history=history,
    )


def load_inputs(view, now=None):
    """Read all fundamentals-database inputs for the oil score from ``view``."""
    now = now or datetime.now(timezone.utc)
    stocks = [code for code, _, _ in COMPONENTS]
    codes = [*stocks, *FLOWS]
    with view.db.read() as db:
        archive = levels_by_code(db, codes)
    for code in FLOWS:
        archive[code] = [
            (week, published, value / 1000) for week, published, value in archive[code]
        ]
    eia = {
        item["id"]: item["source_series_id"]
        for item in view.provider_series("EIA", codes)
        if item["frequency"] == "weekly"
        and item["unit"] == SERIES_UNITS[item["source_series_id"]]
    }
    cftc = {
        item["id"]: item["source_series_id"]
        for item in view.provider_series("CFTC", list(COT))
        if item["frequency"] == "weekly"
    }
    current, cot, revisions = {}, {}, []
    for sid, _, payload, error in view.histories([*eia, *cftc]):
        if error is not None:
            raise error
        if sid in eia:
            current[eia[sid]] = {
                p["date"]: p["value"] / 1000
                for p in completed_observations(payload["points"], "weekly", now)
                if finite(p.get("value"))
            }
        else:
            cot[cftc[sid]] = payload["points"]
    if cftc:
        with view.db.read() as db:
            rows = db.execute(
                """SELECT series_id, available_at, period, CASE WHEN is_deleted THEN NULL ELSE value END
                FROM observation_revision_availability
                WHERE series_id IN (SELECT unnest(?)) AND id BETWEEN 1 AND ? AND available_at IS NOT NULL
                ORDER BY id""",
                [list(cftc), view.cutoff("CFTC")],
            ).fetchall()
        # Preserve leg order for simultaneous captures in the replay.
        revisions = [
            (recorded, COT.index(code), week, value)
            for sid, code in cftc.items()
            for series_id, recorded, week, value in rows
            if series_id == sid
        ]
    return view.root, archive, current, cot, revisions


def build_response(root, archive, current, cot, revisions, now=None, *, memo=None):
    now = now or datetime.now(timezone.utc)
    stocks = [code for code, _, _ in COMPONENTS]
    result = build(
        archive, {code: current.get(code, {}) for code in stocks}, now, memo=memo
    )
    result["indicators"] = load_components(
        root, archive, current, cot, revisions, now, memo=memo
    )
    result["as_of"] = now.astimezone(NEW_YORK).date().isoformat()
    return result


def load(view, now=None, *, memo=None):
    now = now or datetime.now(timezone.utc)
    root, archive, current, cot, revisions = load_inputs(view, now)
    return build_response(root, archive, current, cot, revisions, now, memo=memo)

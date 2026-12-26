"""Catalyst detail, release tracking and post-release analysis.

One function per kind of source. Every value comes from a committed table or the event database:
  previous observation   the prior period as collected
  consensus              hand-entered only (event database); never estimated
  baseline               an explicit, labelled baseline when no consensus exists: the 5-year same-week
                         average for WPSR metrics, the previous week for COT and rig counts
  distribution           the metric's own prior values (156 weeks), no look-ahead
  reactions              event-aligned daily settlement windows (prices.py); association, not causation
"""

from datetime import date, timedelta
import math
import statistics

import duckdb

from backend.storage import StorageError

from ..presentation import serialize
from ..store import EventError
from .. import eia_wpsr
from . import schedule
from .calendar import _parse, upcoming
from .prices import mann_whitney_z, summarize
from backend.common.common import finite_float

WPSR_SLUGS = {
    "crude_inventories": "crude-stocks",
    "cushing_inventories": "cushing",
    "gasoline_inventories": "gasoline",
    "distillate_inventories": "distillates",
    "refinery_utilization": "refinery-utilization",
    "crude_production": "production",
    "crude_imports": "imports",
    "crude_exports": "exports",
    "gasoline_supplied": "gasoline-demand",
    "distillate_supplied": "distillate-demand",
    "jet_supplied": "jet-fuel",
}
HEADLINE = (
    "crude_inventories",
    "cushing_inventories",
    "gasoline_inventories",
    "distillate_inventories",
)
INVENTORIES = HEADLINE
SHORT_UNITS = {
    "million barrels": "mb",
    "percentage points": "pp",
    "kb/d": "kb/d",
    "contracts": "contracts",
    "rigs": "rigs",
}
WEEKLY = {
    "cftc_cot": [
        dict(
            metric="managed_money_net",
            label="Managed money net",
            units="contracts",
            column="managed_money_net",
            headline=True,
        ),
        dict(
            metric="producer_merchant_net",
            label="Producer/merchant net",
            units="contracts",
            column="producer_merchant_net",
        ),
        dict(
            metric="swap_dealer_net",
            label="Swap dealer net",
            units="contracts",
            column="swap_dealer_net",
        ),
        dict(
            metric="open_interest",
            label="Open interest",
            units="contracts",
            column="open_interest",
        ),
    ],
    "baker_hughes": [
        dict(
            metric="oil_rigs",
            label="Oil rigs",
            units="rigs",
            column="oil_rigs",
            headline=True,
        ),
        dict(metric="gas_rigs", label="Gas rigs", units="rigs", column="gas_rigs"),
        dict(
            metric="total_rigs", label="Total rigs", units="rigs", column="total_rigs"
        ),
    ],
}
DIST_WEEKS = 156


def fmt(value, units, signed=False, digits=None):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "n/a"
    if digits is None:
        digits = (
            2
            if units == "million barrels"
            else 1
            if units == "percentage points"
            else 0
        )
    sign = "−" if value < 0 else "+" if signed and value > 0 else ""
    return f"{sign}{abs(value):,.{digits}f} {SHORT_UNITS.get(units, units)}"


def deviation_level(values, cfg):
    """'high' | 'notable' | None from the largest |z| among the given z-scores."""
    zs = [abs(z) for z in values if z is not None]
    if not zs:
        return None
    top = max(zs)
    return (
        "high"
        if top >= cfg["high_z"]
        else "notable"
        if top >= cfg["notable_z"]
        else None
    )


def _z(value, prior):
    prior = [p for p in prior if p is not None]
    if value is None or len(prior) < 26:
        return None
    spread = statistics.stdev(prior)
    return None if spread == 0 else round((value - statistics.fmean(prior)) / spread, 3)


# WPSR -------------------------------------------------------------------------------------------------------
class WpsrData:
    """Weekly records per metric (current vintage) loaded once per request."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.metrics = {
            m["metric"]: m for m in ctx.store.type_config("eia_wpsr")["metrics"]
        }
        self.records, self.errors = {}, {}
        for name, metric in self.metrics.items():
            try:
                self.records[name] = eia_wpsr.load_metric(ctx.root, metric)
            except (OSError, ValueError, KeyError) as error:
                self.errors[name] = str(error)
        self.by_period = {
            name: {r["period"]: r for r in rows} for name, rows in self.records.items()
        }

    def prior(self, name, reference, field="value", weeks=DIST_WEEKS):
        rows = [
            r
            for r in self.records.get(name, [])
            if r["period"] < reference and r[field] is not None
        ]
        return [r[field] for r in rows[-weeks:]]

    def same_week(self, name, reference, field, years=5):
        """[(year, value)] of the record nearest the same calendar date in each of the prior `years` years (±3 days)."""
        day = date.fromisoformat(reference)
        out = []
        for k in range(1, years + 1):
            try:
                target = day.replace(year=day.year - k)
            except ValueError:  # 29 February
                target = day.replace(year=day.year - k, day=28)
            for offset in (0, -1, 1, -2, 2, -3, 3):
                row = self.by_period.get(name, {}).get(
                    (target + timedelta(days=offset)).isoformat()
                )
                if row is not None and row[field] is not None:
                    out.append((target.year, row[field]))
                    break
        return out

    def seasonal(self, name, reference, field="value"):
        values = self.same_week(name, reference, field)
        if len(values) < 3:
            return None
        nums = [v for _, v in values]
        return dict(
            mean=round(statistics.fmean(nums), 4),
            min=min(nums),
            max=max(nums),
            n=len(nums),
            years=[y for y, _ in values],
            label="5-year same-week average (current EIA vintage); a baseline, not a consensus",
        )


def _wpsr_item(ctx, row):
    for entry in upcoming(ctx)[0]:
        if entry["id"] == row["id"]:
            return entry
    cfg = ctx.types["eia_wpsr"]
    return schedule.item(
        cfg,
        "eia_wpsr",
        row["reference_period"],
        at=row["scheduled_at"],
        time_known=True,
        confirmation={"override": "confirmed", "holiday_rule": "tentative"}.get(
            row["schedule_basis"], "rule"
        ),
        status=row["status"],
        schedule_note=f"Schedule basis: {row['schedule_basis']}",
    )


def wpsr_metric_rows(ctx, data, event, reference):
    rows = []
    for m in event["metrics"]:
        name = m["metric"]
        prior = data.prior(name, reference)
        seasonal = data.seasonal(name, reference)
        actual = m["actual"]
        vs_baseline = (
            None
            if actual is None or seasonal is None
            else round(actual - seasonal["mean"], 4)
        )
        level = (
            deviation_level([m["move_z"], m["surprise_z"]], ctx.cfg["deviation"])
            if actual is not None
            else None
        )
        rows.append(
            dict(
                m,
                distribution=dict(summarize(prior), window_weeks=DIST_WEEKS),
                seasonal=seasonal,
                vs_baseline=vs_baseline,
                deviation=level,
                chart=f"/eia/{WPSR_SLUGS[name]}" if name in WPSR_SLUGS else None,
            )
        )
    return rows


def inventory_picture(data, reference, metrics):
    """Level vs the 5-year same-week average before and after the release, for stock metrics."""
    previous = (date.fromisoformat(reference) - timedelta(days=7)).isoformat()
    picture = []
    for m in metrics:
        if (
            m["metric"] not in INVENTORIES
            or m["actual_level"] is None
            or m["actual"] is None
        ):
            continue
        before_level = m["actual_level"] - m["actual"]
        after_avg = data.seasonal(m["metric"], reference, "level")
        before_avg = data.seasonal(m["metric"], previous, "level")
        if not after_avg or not before_avg:
            continue
        before = 100 * (before_level - before_avg["mean"]) / before_avg["mean"]
        after = 100 * (m["actual_level"] - after_avg["mean"]) / after_avg["mean"]
        picture.append(
            dict(
                metric=m["metric"],
                label=m["label"],
                level=round(m["actual_level"], 2),
                units=m["units"],
                vs_5y_before_pct=round(before, 2),
                vs_5y_after_pct=round(after, 2),
                change_pp=round(after - before, 2),
                text=f"{m['label']}: {before:+.1f}% → {after:+.1f}% vs 5-year same-week average",
                chart=f"/eia/{WPSR_SLUGS[m['metric']]}",
            )
        )
    return picture


def wpsr_association(ctx, data, reference):
    """Session reactions split by crude change vs its seasonal baseline, releases before `reference` only."""
    groups = {"below": [], "above": []}
    for period, at, _ in ctx.evidence.instants("eia_wpsr"):
        if period >= reference:
            continue
        row = data.by_period.get("crude_inventories", {}).get(period)
        seasonal = data.seasonal("crude_inventories", period)
        if row is None or row["value"] is None or seasonal is None:
            continue
        reaction = ctx.sessions.reaction(at)
        groups["below" if row["value"] < seasonal["mean"] else "above"].append(reaction)
    out = dict(
        split="crude inventory change vs its 5-year same-week average (current vintage)",
        groups=[],
        tests={},
    )
    for key, label in (
        ("below", "Crude change below seasonal (larger draw or smaller build)"),
        ("above", "Crude change at or above seasonal"),
    ):
        reactions = groups[key]
        out["groups"].append(
            dict(
                key=key,
                label=label,
                n=len(reactions),
                cl_pct=summarize(
                    [r["cl_pct"] for r in reactions if r["cl_status"] == "ok"]
                ),
                spread=summarize(
                    [r["spread"] for r in reactions if r["cl_status"] == "ok"]
                ),
                ovx=summarize([r["ovx"] for r in reactions if r["ovx_status"] == "ok"]),
            )
        )
    for field in ("cl_pct", "spread", "ovx"):
        status = "ovx_status" if field == "ovx" else "cl_status"
        a = [
            r[field]
            for r in groups["below"]
            if r[status] == "ok" and r[field] is not None
        ]
        b = [
            r[field]
            for r in groups["above"]
            if r[status] == "ok" and r[field] is not None
        ]
        z = mann_whitney_z(a, b)
        out["tests"][field] = None if z is None else round(z, 2)
    out["caveat"] = (
        "Daily settlement windows contain all other news of the session. A z near zero means no detectable difference; "
        "the split uses the current EIA vintage, not the first print the market traded on."
    )
    return out


def wpsr_detail(ctx, eid):
    row = ctx.store.event(eid)
    event = serialize(ctx.store, row, ctx.now, detail=True)
    data = WpsrData(ctx)
    reference = row["reference_period"]
    released = row["status"] == "released"
    previous_row = ctx.store.previous_event(row)
    previous = serialize(ctx.store, previous_row, ctx.now) if previous_row else None
    metrics = wpsr_metric_rows(ctx, data, event, reference)
    at = _parse(row["released_at"] or row["scheduled_at"])
    body = dict(
        item=_wpsr_item(ctx, row),
        event_status=event["display_status"],
        previous_observation=None
        if previous is None
        else dict(
            id=previous["id"],
            reference_period=previous["reference_period"],
            values=[
                dict(
                    metric=m["metric"],
                    label=m["label"],
                    units=m["units"],
                    basis=m["basis"],
                    actual=m["actual"],
                    actual_latest=m["actual_latest"],
                    quality=m["actual_quality"],
                )
                for m in previous["metrics"]
            ],
        ),
        metrics=metrics,
        consensus=dict(
            entered=event["consensus_entered"],
            total=len(event["metrics"]),
            log=event["expectation_log"],
            locked=event["expectations_locked"],
            entry_link="/events",
            note=None
            if event["consensus_entered"]
            else "No consensus entered. Surprise is shown only against the labelled seasonal baseline.",
        ),
        tracking=dict(
            expected_at=row["scheduled_at"],
            schedule_basis=row["schedule_basis"],
            released_at=row["released_at"],
            released_basis=row["released_basis"],
            first_seen_at=row["first_seen_at"],
            attached_at=max(
                (
                    m["actual_attached_at"]
                    for m in event["metrics"]
                    if m["actual_attached_at"]
                ),
                default=None,
            ),
            revisions=event["revisions"],
            quality=sorted(
                {m["actual_quality"] for m in event["metrics"] if m["actual_quality"]}
            ),
        ),
        errors=[dict(metric=k, error=v) for k, v in data.errors.items()],
    )
    if released:
        deviations = [
            dict(
                metric=m["metric"],
                label=m["label"],
                level=m["deviation"],
                move_z=m["move_z"],
                surprise_z=m["surprise_z"],
                text=_wpsr_deviation_text(m),
                chart=m["chart"],
            )
            for m in metrics
            if m["deviation"]
        ]
        body["post_release"] = dict(
            deviations=deviations,
            picture=inventory_picture(data, reference, metrics),
            significance=deviation_level(
                [d["move_z"] for d in deviations]
                + [d["surprise_z"] for d in deviations],
                ctx.cfg["deviation"],
            ),
        )
    body["reaction"] = ctx.sessions.reaction(at) if at and at <= ctx.now else None
    body["previous_reactions"] = [
        dict(
            id=f"eia_wpsr:{period}",
            reference_period=period,
            timing=basis,
            **ctx.sessions.reaction(moment),
        )
        for period, moment, basis in ctx.evidence.instants("eia_wpsr")
        if period < reference
    ][-10:][::-1]
    body["association"] = wpsr_association(ctx, data, reference)
    body["intraday"] = _intraday(ctx, eid)
    return body


def _wpsr_deviation_text(m):
    parts = [f"{m['label']} {fmt(m['actual'], m['units'], m['basis'] == 'change')}"]
    if m["move_z"] is not None:
        parts.append(f"{m['move_z']:+.1f}σ vs prior 156 weeks")
    if m["surprise_z"] is not None:
        parts.append(f"surprise {m['surprise_z']:+.1f}σ vs consensus")
    if m["seasonal"] and m["vs_baseline"] is not None:
        parts.append(
            f"{fmt(m['vs_baseline'], m['units'], True)} vs 5-year same-week average"
        )
    return "; ".join(parts)


def _intraday(ctx, eid):
    """IBKR 1-minute reactions when the reaction table exists for this event."""
    try:
        exists = ctx.store.db.execute(
            "SELECT 1 FROM event_reactions LIMIT 1"
        ).fetchone()
        if not exists:
            return dict(
                available=False,
                reason="No intraday bars collected on this machine (python -m backend.analytics.events.reactions.cli fetch needs TWS/Gateway).",
            )
        from ..reactions import study

        return dict(available=True, **study.event_detail(ctx.store, eid))
    except (duckdb.Error, StorageError, EventError, KeyError, ValueError) as error:
        return dict(available=False, reason=str(error))


# Weekly rule types (COT, rig count) ------------------------------------------------------------------------
def _weekly_rows(ctx, type_name):
    _, by_date = schedule.latest_observation(ctx.root, type_name)
    return by_date


def weekly_values(ctx, type_name, observation, by_date=None):
    """Metric rows for one observation: value, previous week, change, change z and distribution."""
    by_date = by_date or _weekly_rows(ctx, type_name)
    from backend.common.cot import final, adjacent, week

    cot = type_name == "cftc_cot"
    dates = sorted(d for d in by_date if not cot or final(d))

    def comparable(a, b):
        return adjacent(a, b) if cot else (b - a).days == 7

    row = by_date.get(observation)
    earlier = [d for d in dates if d < observation]
    prev = (
        by_date[earlier[-1]]
        if earlier and comparable(earlier[-1], observation)
        else None
    )
    out = []
    for spec in WEEKLY[type_name]:
        series = [(d, finite_float(by_date[d].get(spec["column"]))) for d in dates]
        changes = [
            (b[0], b[1] - a[1])
            for a, b in zip(series, series[1:])
            if comparable(a[0], b[0]) and None not in (a[1], b[1])
        ]
        prior_changes = [
            c
            for d, c in changes
            if d < observation
            and (not cot or (week(observation) - week(d)).days <= 7 * DIST_WEEKS)
        ][-DIST_WEEKS:]
        value = finite_float(row.get(spec["column"])) if row else None
        previous = finite_float(prev.get(spec["column"])) if prev else None
        change = None if value is None or previous is None else value - previous
        z = _z(change, prior_changes)
        out.append(
            dict(
                metric=spec["metric"],
                label=spec["label"],
                units=spec["units"],
                headline=spec.get("headline", False),
                value=value,
                previous=previous,
                change=change,
                change_z=z,
                distribution=dict(
                    summarize(prior_changes),
                    window_weeks=DIST_WEEKS,
                    of="weekly change",
                ),
                baseline=dict(
                    value=previous,
                    label="previous week (no consensus exists for this release)",
                ),
                deviation=deviation_level([z], ctx.cfg["deviation"]),
            )
        )
    if type_name == "cftc_cot" and row:
        z3y = finite_float(row.get("managed_money_net_z3y"))
        out[0]["positioning_z3y"] = z3y
        out[0]["deviation"] = deviation_level(
            [out[0]["change_z"], z3y], ctx.cfg["deviation"]
        )
    return out


def weekly_detail(ctx, type_name, reference):
    cfg = ctx.types[type_name]
    try:
        observation = date.fromisoformat(reference)
    except ValueError:
        raise EventError(
            400, f"{type_name} reference must be an observation date YYYY-MM-DD"
        ) from None
    by_date = _weekly_rows(ctx, type_name)
    row = by_date.get(observation)
    expected, holidays = schedule.rule_release(cfg, observation)
    released = row is not None
    published = (row or {}).get("release_date") or None
    upcoming_item = next(
        (i for i in upcoming(ctx)[0] if i["id"] == f"{type_name}:{reference}"), None
    )
    item = upcoming_item or schedule.item(
        cfg,
        type_name,
        reference,
        at=schedule.iso(expected),
        time_known=True,
        confirmation="tentative" if holidays else "rule",
        status="released" if released else schedule.clock_status(expected, ctx.now, 72),
    )
    latest = max((d for d in by_date if d < observation), default=None)
    values = weekly_values(ctx, type_name, observation, by_date) if released else None
    body = dict(
        item=item,
        event_status="released" if released else item["status"],
        previous_observation=None
        if latest is None
        else dict(
            reference_period=latest.isoformat(),
            values=weekly_values(ctx, type_name, latest, by_date),
        ),
        metrics=values,
        consensus=dict(
            entered=0,
            total=0,
            note="No consensus exists for this release; the previous week is the explicit baseline.",
        ),
        tracking=dict(
            expected_at=schedule.iso(expected),
            schedule_basis="tentative" if holidays else "rule",
            released_at=None,
            released_date=published,
            released_basis="source release date"
            if published
            else ("estimated by rule (source does not state it)" if released else None),
            estimated_release_date=(row or {}).get("estimated_release_date") or None,
            first_seen_at=None,
            revisions=[],
            revisions_note="Revisions are not tracked for this source.",
        ),
    )
    if released:
        deviations = [
            dict(
                metric=v["metric"],
                label=v["label"],
                level=v["deviation"],
                text=_weekly_text(v),
            )
            for v in values
            if v["deviation"]
        ]
        body["post_release"] = dict(
            deviations=deviations,
            picture=[],
            significance=deviation_level(
                [v["change_z"] for v in values] + [values[0].get("positioning_z3y")],
                ctx.cfg["deviation"],
            ),
        )
    at = expected if released else None
    body["reaction"] = ctx.sessions.reaction(at) if at and at <= ctx.now else None
    body["previous_reactions"] = [
        dict(
            id=f"{type_name}:{ref}",
            reference_period=ref,
            timing=basis,
            **ctx.sessions.reaction(moment),
        )
        for ref, moment, basis in ctx.evidence.instants(type_name)
        if ref < reference
    ][-10:][::-1]
    return body


def _weekly_text(v):
    text = f"{v['label']} {fmt(v['value'], v['units'])} ({fmt(v['change'], v['units'], True)} w/w"
    if v["change_z"] is not None:
        text += f", {v['change_z']:+.1f}σ of weekly changes"
    if v.get("positioning_z3y") is not None:
        text += f"; 3-year z {v['positioning_z3y']:+.1f}"
    return text + ")"


# Monthly reports --------------------------------------------------------------------------------------------
def monthly_detail(ctx, type_name, reference):
    cfg = ctx.types[type_name]
    index = schedule.load_index(ctx.root, cfg)
    history = schedule.releases(index)
    released = dict(history).get(reference)
    before = [(v, d) for v, d in history if v < reference]
    estimate = schedule.monthly_estimate(before, before[-1][0] if before else None)
    upcoming_item = next(
        (i for i in upcoming(ctx)[0] if i["id"] == f"{type_name}:{reference}"), None
    )
    item = upcoming_item or schedule.item(
        cfg,
        type_name,
        reference,
        date=released.isoformat() if released else None,
        confirmation="confirmed" if released else "estimated",
        status="released" if released else "unknown",
        schedule_note="Publication date from the stored report." if released else None,
    )
    tracking = dict(
        expected_window=None
        if not estimate or estimate["vintage"] != reference
        else [estimate["window"][0].isoformat(), estimate["window"][1].isoformat()],
        expected_date=None
        if not estimate or estimate["vintage"] != reference
        else estimate["median"].isoformat(),
        released_date=released.isoformat() if released else None,
        released_basis="publication date stored with the report" if released else None,
        revisions=[],
        revisions_note="Forecast revisions between releases are analysed on the Supply & Demand page.",
    )
    if released and tracking["expected_date"]:
        tracking["days_vs_expected"] = (
            released - date.fromisoformat(tracking["expected_date"])
        ).days
    body = dict(
        item=item,
        event_status="released" if released else item["status"],
        tracking=tracking,
        previous_observation=None
        if not before
        else dict(
            reference_period=before[-1][0], released_date=before[-1][1].isoformat()
        ),
        consensus=dict(
            entered=0, total=0, note="No consensus is collected for this report."
        ),
        metrics=None,
    )
    if released:
        # Values and forecast revisions of monthly reports are analysed by Supply & Demand Intelligence (and /opec).
        body["post_release"] = dict(
            deviations=[],
            picture=[],
            significance=None,
            values_link="/supply-demand" if type_name == "eia_steo" else "/opec",
            values_note="Reported values and revisions versus the previous report are on the linked page; "
            "no deviation test is run for monthly reports here.",
        )
    instants = dict((v, at) for v, at, _ in ctx.evidence.instants(type_name))
    at = instants.get(reference)
    body["reaction"] = ctx.sessions.reaction(at) if at and at <= ctx.now else None
    body["previous_reactions"] = [
        dict(
            id=f"{type_name}:{ref}",
            reference_period=ref,
            timing=basis,
            **ctx.sessions.reaction(moment),
        )
        for ref, moment, basis in ctx.evidence.instants(type_name)
        if ref < reference
    ][-10:][::-1]
    return body


# Exchange and manual ----------------------------------------------------------------------------------------
def exchange_detail(ctx, type_name, reference):
    entry = next(
        (i for i in upcoming(ctx, 400)[0] if i["id"] == f"{type_name}:{reference}"),
        None,
    )
    if entry is None:
        raise EventError(
            404,
            f"{type_name}:{reference} is not an upcoming contract in the IBKR catalog",
        )
    body = dict(
        item=entry,
        event_status=entry["status"],
        metrics=None,
        previous_observation=None,
        consensus=dict(entered=0, total=0, note="Not a data release."),
        tracking=dict(
            expected_at=entry["at"], schedule_basis="exchange calendar", revisions=[]
        ),
    )
    body["reaction"] = None
    body["previous_reactions"] = [
        dict(
            id=f"{type_name}:{ref}",
            reference_period=ref,
            timing=basis,
            **ctx.sessions.reaction(moment),
        )
        for ref, moment, basis in ctx.evidence.instants(type_name)
    ][-10:][::-1]
    return body


def manual_detail(ctx, type_name, reference):
    entry = ctx.manual.get((type_name, reference))
    if entry is None:
        entry = next(
            (i for i in upcoming(ctx)[0] if i["id"] == f"{type_name}:{reference}"), None
        )
    if entry is None:
        raise EventError(
            404,
            f"No entry for {type_name}:{reference} in config/catalysts.json manual_events",
        )
    return dict(
        item=entry,
        event_status=entry["status"],
        metrics=None,
        previous_observation=None,
        consensus=dict(
            entered=0,
            total=0,
            note="Outcomes of this event are not collected by the app.",
        ),
        tracking=dict(
            expected_at=entry["at"],
            expected_date=entry["date"],
            schedule_basis=entry["confirmation"],
            revisions=[],
        ),
        reaction=None,
        previous_reactions=[],
    )


# Entry point ------------------------------------------------------------------------------------------------
def detail(ctx, eid):
    if not isinstance(eid, str) or ":" not in eid:
        raise EventError(400, "id must look like <type>:<reference>")
    type_name, reference = eid.split(":", 1)
    cfg = ctx.types.get(type_name)
    if cfg is None:
        raise EventError(404, f"Unknown catalyst type: {type_name}")
    kind = cfg.get("kind")
    if kind == "event_db":
        body = wpsr_detail(ctx, eid)
    elif kind == "rule":
        body = weekly_detail(ctx, type_name, reference)
    elif kind == "monthly_index":
        body = monthly_detail(ctx, type_name, reference)
    elif kind == "exchange":
        body = exchange_detail(ctx, type_name, reference)
    elif kind in ("manual", "jodi"):
        body = (
            manual_detail(ctx, type_name, reference)
            if kind == "manual"
            else _jodi_detail(ctx, reference)
        )
    else:
        raise EventError(404, f"No detail view for {type_name}")
    evidence = ctx.evidence.for_type(type_name)
    body["item"]["importance"] = ctx.importance(type_name)
    body.update(
        now=schedule.iso(ctx.now),
        type=type_name,
        importance=evidence,
        implications=dict(
            channels=cfg.get("channels", {}),
            markets=cfg.get("markets", []),
            caveat="Mechanisms are descriptive, not forecasts. Measured numbers are associations over daily "
            "settlement windows; a move in a session that contains the release is not proof the release caused it.",
        ),
        links=cfg.get("links", []),
    )
    return body


def _jodi_detail(ctx, reference):
    entry = next((i for i in upcoming(ctx)[0] if i["id"] == f"jodi:{reference}"), None)
    if entry is None:
        raise EventError(404, f"jodi:{reference} is not the next expected JODI month")
    return dict(
        item=entry,
        event_status=entry["status"],
        metrics=None,
        previous_observation=None,
        consensus=dict(entered=0, total=0, note="No consensus exists for JODI."),
        tracking=dict(
            expected_date=entry["date"],
            expected_window=entry["window"],
            schedule_basis="estimated",
            revisions=[],
        ),
        reaction=None,
        previous_reactions=[],
    )


# Recent releases (tracking list, Market Pulse, Telegram) -------------------------------------------------------
def recent_releases(ctx, days=None):
    """Released catalysts in the last `days` days, newest first, with headline values and deviation flags."""
    days = days or ctx.cfg.get("recent_release_days", 14)
    since = ctx.now - timedelta(days=days)
    out, errors = [], []
    try:
        data = None
        for row in ctx.store.db.execute(
            "SELECT * FROM events WHERE event_type='eia_wpsr' AND status='released' AND scheduled_at>=? "
            "ORDER BY scheduled_at DESC",
            (schedule.iso(since),),
        ).fetchall():
            data = data or WpsrData(ctx)
            event = serialize(ctx.store, row, ctx.now)
            metrics = wpsr_metric_rows(ctx, data, event, row["reference_period"])
            by_name = {m["metric"]: m for m in metrics}
            headline = []
            for name in HEADLINE:
                m = by_name.get(name)
                if m and m["actual"] is not None:
                    text = f"{m['label'].replace(' (ex-SPR)', '')} {fmt(m['actual'], m['units'], True)}"
                    if m["expected"] is not None:
                        text += f" (consensus {fmt(m['expected'], m['units'], True)})"
                    elif m["seasonal"]:
                        text += (
                            f" (5y avg {fmt(m['seasonal']['mean'], m['units'], True)})"
                        )
                    headline.append(text)
            deviations = [
                dict(
                    metric=m["metric"],
                    label=m["label"],
                    level=m["deviation"],
                    text=_wpsr_deviation_text(m),
                    chart=m["chart"],
                )
                for m in metrics
                if m["deviation"]
            ]
            first_hand = any(m["actual_quality"] == "first_release" for m in metrics)
            out.append(
                _release(
                    ctx,
                    "eia_wpsr",
                    row["reference_period"],
                    row["scheduled_at"],
                    row["released_at"] or None,
                    row["released_basis"],
                    headline,
                    deviations,
                    first_hand,
                    attached_at=max(
                        (
                            m["actual_attached_at"]
                            for m in metrics
                            if m["actual_attached_at"]
                        ),
                        default=None,
                    ),
                    picture=inventory_picture(data, row["reference_period"], metrics),
                )
            )
    except Exception as error:
        errors.append(dict(source="eia_wpsr", error=str(error)))
    for type_name in ("cftc_cot", "baker_hughes"):
        try:
            cfg = ctx.types[type_name]
            by_date = _weekly_rows(ctx, type_name)
            for observation in sorted(by_date, reverse=True)[:4]:
                expected, _ = schedule.rule_release(cfg, observation)
                if expected < since:
                    break
                if expected > ctx.now:
                    continue
                values = weekly_values(ctx, type_name, observation, by_date)
                head = values[0]
                headline = [
                    f"{head['label']} {fmt(head['value'], head['units'])} ({fmt(head['change'], head['units'], True)} w/w)"
                ]
                deviations = [
                    dict(
                        metric=v["metric"],
                        label=v["label"],
                        level=v["deviation"],
                        text=_weekly_text(v),
                        chart=None,
                    )
                    for v in values
                    if v["deviation"]
                ]
                row = by_date[observation]
                out.append(
                    _release(
                        ctx,
                        type_name,
                        observation.isoformat(),
                        schedule.iso(expected),
                        None,
                        "source release date"
                        if row.get("release_date")
                        else "estimated by rule",
                        headline,
                        deviations,
                        True,
                        attached_at=None,
                        picture=[],
                    )
                )
        except Exception as error:
            errors.append(dict(source=type_name, error=str(error)))
    for type_name in ("eia_steo", "opec_momr"):
        try:
            cfg = ctx.types[type_name]
            for vintage, day in schedule.releases(schedule.load_index(ctx.root, cfg)):
                if day < since.date():
                    continue
                out.append(
                    _release(
                        ctx,
                        type_name,
                        vintage,
                        None,
                        None,
                        "publication date stored with the report",
                        [f"{cfg['short']} {vintage} published {day.isoformat()}"],
                        [],
                        True,
                        attached_at=None,
                        picture=[],
                        released_date=day.isoformat(),
                    )
                )
        except Exception as error:
            errors.append(dict(source=type_name, error=str(error)))
    out.sort(key=lambda r: r["expected_at"] or r["released_date"] or "", reverse=True)
    return dict(now=schedule.iso(ctx.now), days=days, releases=out, errors=errors)


def _release(
    ctx,
    type_name,
    reference,
    expected_at,
    released_at,
    basis,
    headline,
    deviations,
    first_hand,
    *,
    attached_at,
    picture,
    released_date=None,
):
    cfg = ctx.types[type_name]
    level = (
        "high"
        if any(d["level"] == "high" for d in deviations)
        else "notable"
        if deviations
        else None
    )
    return dict(
        id=f"{type_name}:{reference}",
        type=type_name,
        title=cfg["title"],
        short=cfg.get("short"),
        reference_period=reference,
        expected_at=expected_at,
        released_at=released_at,
        released_basis=basis,
        released_date=released_date or (expected_at or "")[:10] or None,
        attached_at=attached_at,
        first_hand=first_hand,
        headline=headline,
        deviations=deviations,
        significance=level,
        picture=picture,
        importance=ctx.importance(type_name),
        link=f"/catalysts/{type_name}:{reference}",
    )

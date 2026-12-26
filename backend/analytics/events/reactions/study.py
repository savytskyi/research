"""Event studies over stored reaction metrics. Reads only the event database.

A study selects released events of one type, filters them by surprise, actual values, date,
curve regime, inventory conditions and contract/timing quality, and summarizes one instrument's
reaction at one horizon: n, median, mean, win rate, t-statistic, percentiles, plus the average
reaction path, an instrument x horizon grid on the same events, the unfiltered baseline and the
individual events.

Guarding against over-reading small samples:
  * below study.min_sample matched events no statistic is returned (events are still listed);
  * below study.warn_sample statistics carry a warning;
  * the unfiltered baseline is always returned so a subset can be compared with the population;
  * combining several filters adds a data-mining warning.
"""

from datetime import date, timedelta
import json
import math
import re
import statistics

from backend.common.reaction_stats import percentile, summarize

from .compute import HORIZONS, INSTRUMENTS, POINTS

PRE_HORIZONS = {"pre_30": "t-30", "pre_5": "t-5"}
ALL_HORIZONS = tuple(PRE_HORIZONS) + HORIZONS
HORIZON_LABELS = {
    "pre_30": "T-30 to T0 (drift)",
    "pre_5": "T-5 to T0 (drift)",
    "t+1": "T+1 min",
    "t+5": "T+5 min",
    "t+15": "T+15 min",
    "t+30": "T+30 min",
    "t+60": "T+60 min",
    "settle": "Settlement",
    "next_settle": "Next-day settlement",
}
FIELDS = {
    "actual": "actual",
    "expected": "expected",
    "surprise": "surprise_abs",
    "surprise_z": "surprise_z",
    "move_z": "move_z",
    "level": "actual_level",
    "revision": "previous_revision",
}
OPS = {
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "=": lambda a, b: math.isclose(a, b, abs_tol=1e-9),
    "!=": lambda a, b: not math.isclose(a, b, abs_tol=1e-9),
}
CONDITION = re.compile(
    r"^\s*([a-z][a-z0-9_]{0,40})\.([a-z_]{1,20})\s*(<=|>=|!=|<|>|=)\s*([-+]?\d+(?:\.\d+)?)\s*$"
)
MAX_CONDITIONS = 6
Z_BUCKETS = {
    "le_-2": ("z <= -2σ", lambda z: z <= -2),
    "le_-1": ("z <= -1σ", lambda z: z <= -1),
    "-2_-1": ("-2σ < z <= -1σ", lambda z: -2 < z <= -1),
    "-1_0": ("-1σ < z < 0", lambda z: -1 < z < 0),
    "inside_1": ("|z| < 1σ", lambda z: abs(z) < 1),
    "0_1": ("0 < z < 1σ", lambda z: 0 < z < 1),
    "1_2": ("1σ <= z < 2σ", lambda z: 1 <= z < 2),
    "ge_1": ("z >= 1σ", lambda z: z >= 1),
    "ge_2": ("z >= 2σ", lambda z: z >= 2),
}
PARAMS = (
    "type",
    "instrument",
    "horizon",
    "measure",
    "metric",
    "surprise",
    "surprise_min",
    "surprise_max",
    "z_bucket",
    "conditions",
    "date_from",
    "date_to",
    "curve",
    "inventory",
    "min_days_to_expiry",
    "timing",
    "win",
    "limit",
)


class StudyError(ValueError):
    pass


def correlation(pairs):
    """(pearson r, OLS slope of reaction on driver, n) or Nones below 3 pairs / without variance."""
    pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
    n = len(pairs)
    if n < 3:
        return None, None, n
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    if sxx == 0 or syy == 0:
        return None, None, n
    return _r(sxy / math.sqrt(sxx * syy)), _r(sxy / sxx), n


def _r(value, digits=6):
    return None if value is None else round(value, digits)


# Parameters -----------------------------------------------------------------------------------------
def _number(raw, key, minimum=None):
    value = raw.get(key)
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise StudyError(f"{key} must be a number") from None
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise StudyError(
            f"{key} must be a finite number{'' if minimum is None else f' >= {minimum}'}"
        )
    return number


def _choice(raw, key, options, default):
    value = raw.get(key) or default
    if value not in options:
        raise StudyError(f"{key} must be one of: {', '.join(options)}")
    return value


def _date(raw, key):
    value = raw.get(key)
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise StudyError(f"{key} must be a date YYYY-MM-DD") from None


def parse_conditions(text, resolve):
    """'crude.actual<=-5; gasoline.actual>0' -> [(metric, column, op, value, label)]."""
    if text in (None, ""):
        return []
    parts = [p for p in re.split(r"[;,]", str(text)) if p.strip()]
    if len(parts) > MAX_CONDITIONS:
        raise StudyError(f"at most {MAX_CONDITIONS} conditions")
    result = []
    for part in parts:
        match = CONDITION.match(part)
        if not match:
            raise StudyError(
                f'condition "{part.strip()}" must look like metric.field<=value '
                f"(fields: {', '.join(FIELDS)})"
            )
        name, field, op, value = match.groups()
        if field not in FIELDS:
            raise StudyError(
                f'unknown condition field "{field}" (fields: {", ".join(FIELDS)})'
            )
        metric = resolve(name)
        result.append(
            (
                metric["metric"],
                FIELDS[field],
                op,
                float(value),
                f"{metric['metric']}.{field}{op}{value}",
            )
        )
    return result


def parse(
    store, raw, *, instruments=INSTRUMENTS, horizons=ALL_HORIZONS, default_horizon="t+5"
):
    unknown = [k for k in raw if k not in PARAMS]
    if unknown:
        raise StudyError(f"unknown study parameter: {unknown[0]}")
    event_type = raw.get("type") or "eia_wpsr"
    store.type_config(event_type)
    instrument = _choice(raw, "instrument", tuple(instruments), "cl_m1")
    measure = _choice(raw, "measure", ("change", "pct"), "change")
    if measure == "pct" and not instruments[instrument]["outright"]:
        raise StudyError(
            f"{instruments[instrument]['label']} is a spread: percentage reactions are undefined, use change"
        )
    resolve = lambda name: store.metric_config(event_type, name)  # noqa: E731
    metric = resolve(raw["metric"])["metric"] if raw.get("metric") else None
    surprise = _choice(raw, "surprise", ("any", "positive", "negative"), "any")
    z_bucket = raw.get("z_bucket") or None
    if z_bucket is not None and z_bucket not in Z_BUCKETS:
        raise StudyError(f"z_bucket must be one of: {', '.join(Z_BUCKETS)}")
    surprise_min, surprise_max = (
        _number(raw, "surprise_min", 0),
        _number(raw, "surprise_max", 0),
    )
    if (
        surprise != "any"
        or z_bucket
        or surprise_min is not None
        or surprise_max is not None
    ) and metric is None:
        raise StudyError("surprise filters need metric")
    limit = int(_number(raw, "limit", 1) or 200)
    return dict(
        type=event_type,
        instrument=instrument,
        horizon=_choice(raw, "horizon", horizons, default_horizon),
        measure=measure,
        metric=metric,
        surprise=surprise,
        surprise_min=surprise_min,
        surprise_max=surprise_max,
        z_bucket=z_bucket,
        conditions=parse_conditions(raw.get("conditions"), resolve),
        date_from=_date(raw, "date_from"),
        date_to=_date(raw, "date_to"),
        curve=_choice(raw, "curve", ("any", "backwardation", "contango"), "any"),
        inventory=_choice(raw, "inventory", ("any", "above_5y", "below_5y"), "any"),
        min_days_to_expiry=_number(raw, "min_days_to_expiry", 0),
        timing=_choice(raw, "timing", ("all", "verified"), "all"),
        win=_choice(raw, "win", ("up", "down"), "up"),
        limit=min(limit, 1000),
    )


# Data -----------------------------------------------------------------------------------------------
def load(store, event_type):
    """Events of a type with metrics and every instrument's reaction points."""
    db = store.db
    events = {
        r["id"]: dict(r, metrics={}, reactions={})
        for r in db.execute(
            "SELECT id, reference_period, scheduled_at, released_at FROM events WHERE event_type=? AND status='released' "
            "ORDER BY reference_period",
            (event_type,),
        )
    }
    for m in db.execute(
        "SELECT m.* EXCLUDE (position) FROM event_metrics m JOIN events e ON e.id=m.event_id WHERE e.event_type=?",
        (event_type,),
    ):
        if m["event_id"] in events:
            events[m["event_id"]]["metrics"][m["metric"]] = dict(m)
    for r in db.execute(
        "SELECT r.* FROM event_reactions r JOIN events e ON e.id=r.event_id WHERE e.event_type=?",
        (event_type,),
    ):
        if r["event_id"] in events:
            events[r["event_id"]]["reactions"][r["instrument"]] = dict(
                r, legs=json.loads(r["legs"] or "[]"), points={}
            )
    for p in db.execute(
        "SELECT p.* FROM event_reaction_points p JOIN events e ON e.id=p.event_id WHERE e.event_type=?",
        (event_type,),
    ):
        reaction = (
            events.get(p["event_id"], {}).get("reactions", {}).get(p["instrument"])
        )
        if reaction is not None:
            reaction["points"][p["point"]] = dict(p)
    # The publisher released these on another day than the schedule rule gives, at a time that
    # was not recorded. A reaction around the scheduled time would measure an empty hour.
    moved = store.type_config(event_type).get("edition_days", {})
    for event in events.values():
        if (day := moved.get(event["reference_period"])) and not event["released_at"]:
            event.update(release_date=day, reactions={})
    return events


def inventory_regimes(events, metric, years, min_years):
    """{event id: (deviation vs 5-year same-week average of the reported level, years used)}.

    Uses only earlier releases (reference periods 52*k weeks +/- 3 days back), so no look-ahead."""
    levels = {}
    for event in events.values():
        value = (event["metrics"].get(metric) or {}).get("actual_level")
        if value is not None:
            levels[date.fromisoformat(event["reference_period"])] = value
    ordered = sorted(levels)
    result = {}
    for day in ordered:
        history = []
        for k in range(1, years + 1):
            target = day - timedelta(days=364 * k)
            near = [
                d
                for d in (target + timedelta(days=o) for o in range(-3, 4))
                if d in levels
            ]
            if near:
                history.append(levels[min(near, key=lambda d: abs((d - target).days))])
        if len(history) >= min_years:
            result[day.isoformat()] = (
                round(levels[day] - statistics.fmean(history), 6),
                len(history),
            )
    return result


def reaction_value(reaction, horizon, measure):
    """(value, point row) of one reaction at a horizon; pre-event drift is ref - price(T-k)."""
    if reaction is None or reaction["status"] != "ok":
        return None, None
    point = reaction["points"].get(PRE_HORIZONS.get(horizon, horizon))
    if point is None or point["status"] != "ok":
        return None, point
    ref, price = reaction.get("ref_price"), point.get("price")
    # Also guard historical reactions saved before this restriction.
    if measure == "pct" and (
        (ref is not None and ref <= 0) or (price is not None and price <= 0)
    ):
        return None, dict(point, status="non_positive_price")
    if horizon in PRE_HORIZONS:
        change = point["change"]
        if measure == "change":
            return (None if change is None else -change), point
        start = point.get("price")
        if change is None or start is None:
            return None, point
        return _r(-100.0 * change / start, 8), point
    return point["pct" if measure == "pct" else "change"], point


# Study ----------------------------------------------------------------------------------------------
def matches(event, q, regimes, cfg, timing_floor):
    """(True, None) or (False, reason) for the non-reaction filters."""
    anchor_day = (
        event.get("release_date")
        or (
            event.get("released_at")
            or event.get("scheduled_at")
            or event["reference_period"]
        )[:10]
    )
    if q["date_from"] and anchor_day < q["date_from"].isoformat():
        return False, "date"
    if q["date_to"] and anchor_day > q["date_to"].isoformat():
        return False, "date"
    if q["metric"]:
        m = event["metrics"].get(q["metric"]) or {}
        surprise, z = m.get("surprise_abs"), m.get("surprise_z")
        needs_surprise = (
            q["surprise"] != "any"
            or q["surprise_min"] is not None
            or q["surprise_max"] is not None
        )
        if needs_surprise and surprise is None:
            return False, "no_consensus"
        if q["surprise"] == "positive" and not surprise > 0:
            return False, "surprise"
        if q["surprise"] == "negative" and not surprise < 0:
            return False, "surprise"
        if q["surprise_min"] is not None and abs(surprise) < q["surprise_min"]:
            return False, "surprise"
        if q["surprise_max"] is not None and abs(surprise) > q["surprise_max"]:
            return False, "surprise"
        if q["z_bucket"]:
            if z is None:
                return False, "no_surprise_z"
            if not Z_BUCKETS[q["z_bucket"]][1](z):
                return False, "surprise"
    for metric, column, op, value, _ in q["conditions"]:
        actual = (event["metrics"].get(metric) or {}).get(column)
        if actual is None:
            return False, "condition_missing"
        if not OPS[op](actual, value):
            return False, "condition"
    if q["curve"] != "any":
        spread = (event["reactions"].get("cl_m1_m2") or {}).get("ref_price")
        if spread is None:
            return False, "regime_missing"
        if (q["curve"] == "backwardation") != (spread > 0):
            return False, "regime"
    if q["inventory"] != "any":
        regime = regimes.get(event["reference_period"])
        if regime is None:
            return False, "regime_missing"
        if (q["inventory"] == "above_5y") != (regime[0] > 0):
            return False, "regime"
    reaction = event["reactions"].get(q["instrument"]) or {}
    if q["min_days_to_expiry"] is not None:
        days = reaction.get("front_days_to_expiry")
        if days is None or days < q["min_days_to_expiry"]:
            return False, "expiry"
    if q["timing"] == "verified":
        ratio = reaction.get("timing_ratio")
        if not reaction.get("verified_timestamp") and (
            ratio is None or ratio < timing_floor
        ):
            return False, "timing"
    return True, None


def filters_used(q):
    return sum(
        bool(x)
        for x in (
            q["metric"]
            and (
                q["surprise"] != "any"
                or q["z_bucket"]
                or q["surprise_min"] is not None
                or q["surprise_max"] is not None
            ),
            q["conditions"],
            q["date_from"] or q["date_to"],
            q["curve"] != "any",
            q["inventory"] != "any",
            q["min_days_to_expiry"],
            q["timing"] != "all",
        )
    ) + max(0, len(q["conditions"]) - 1)


def run_study(store, raw, cfg_root, *, dataset=None):
    """The study response for API/CLI. ``cfg_root`` is config/event_reactions.json (as a dict)."""
    instruments = dataset.instruments if dataset else INSTRUMENTS
    labels = dataset.horizon_labels if dataset else HORIZON_LABELS
    points = dataset.points if dataset else POINTS
    q = parse(
        store,
        raw,
        instruments=instruments,
        horizons=tuple(labels),
        default_horizon=dataset.default_horizon if dataset else "t+5",
    )
    cfg = cfg_root["study"]
    timing_floor = cfg_root["reaction"].get("timing_min_volume_ratio", 1.5)
    events = dataset.load(q) if dataset else load(store, q["type"])
    regimes = inventory_regimes(
        events,
        cfg.get("inventory_metric", "crude_inventories"),
        cfg.get("inventory_years", 5),
        cfg.get("inventory_min_years", 3),
    )
    with_reactions = [
        e
        for e in events.values()
        if (e["reactions"].get(q["instrument"]) or {}).get("status") == "ok"
    ]
    excluded, matched = {}, []
    for event in with_reactions:
        ok, reason = matches(event, q, regimes, cfg, timing_floor)
        if ok:
            matched.append(event)
        else:
            excluded[reason] = excluded.get(reason, 0) + 1
    unit = "%" if q["measure"] == "pct" else instruments[q["instrument"]]["unit"]

    rows, values, missing_horizon = [], [], 0
    driver_field = None
    if q["metric"]:
        has_surprise = any(
            (e["metrics"].get(q["metric"]) or {}).get("surprise_abs") is not None
            for e in matched
        )
        driver_field = "surprise_abs" if has_surprise else "actual"
    pairs = []
    for event in matched:
        reaction = event["reactions"][q["instrument"]]
        value, point = reaction_value(reaction, q["horizon"], q["measure"])
        if value is None:
            missing_horizon += 1
        else:
            values.append(value)
        if driver_field:
            pairs.append(
                ((event["metrics"].get(q["metric"]) or {}).get(driver_field), value)
            )
        rows.append(event_row(event, q, reaction, value, point, regimes, labels))
    volatility = [
        e["reactions"][q["instrument"]]["points"]
        .get(q["horizon"], {})
        .get("volatility")
        for e in matched
    ]
    summary = summarize(values, cfg, q["win"])
    baseline_values = [
        reaction_value(e["reactions"][q["instrument"]], q["horizon"], q["measure"])[0]
        for e in with_reactions
    ]
    baseline = summarize(baseline_values, cfg, q["win"])
    r, beta, n_pairs = correlation(pairs)
    return dict(
        query=query_echo(q),
        unit=unit,
        instrument_label=instruments[q["instrument"]]["label"],
        horizon_label=labels[q["horizon"]],
        thresholds=dict(min_sample=cfg["min_sample"], warn_sample=cfg["warn_sample"]),
        coverage=coverage(events, q["instrument"]),
        matched=len(matched),
        missing_horizon=missing_horizon,
        excluded=excluded,
        summary=summary,
        baseline=baseline,
        driver=dict(metric=q["metric"], field=driver_field, r=r, slope=beta, n=n_pairs)
        if driver_field and n_pairs >= cfg["min_sample"]
        else None,
        path=path(matched, q, cfg["min_sample"], points),
        grid=grid(
            matched,
            q,
            cfg,
            instruments,
            tuple(h for h in labels if h not in PRE_HORIZONS),
        ),
        distribution=values,
        volatility=summarize(volatility, cfg)
        if any(v is not None for v in volatility)
        else None,
        warnings=warnings(
            q,
            summary,
            matched,
            excluded,
            cfg,
            timing_floor,
            missing_horizon,
            macro=dataset is not None,
        ),
        methodology=(
            "Percentage reactions require strictly positive endpoint prices. "
            "Intraday volatility requires strictly positive prices throughout the window."
        ),
        events=sorted(rows, key=lambda r: r["reference_period"], reverse=True)[
            : q["limit"]
        ],
    )


def query_echo(q):
    echo = {
        k: (v.isoformat() if isinstance(v, date) else v)
        for k, v in q.items()
        if k != "conditions"
    }
    echo["conditions"] = [c[4] for c in q["conditions"]]
    if q["z_bucket"]:
        echo["z_bucket_label"] = Z_BUCKETS[q["z_bucket"]][0]
    return echo


def coverage(events, instrument):
    statuses = {}
    days = []
    for event in events.values():
        reaction = event["reactions"].get(instrument)
        status = reaction["status"] if reaction else "not_computed"
        statuses[status] = statuses.get(status, 0) + 1
        if reaction and reaction["status"] == "ok":
            days.append(reaction["anchor_at"][:10])
    return dict(
        events=len(events),
        statuses=statuses,
        first=min(days) if days else None,
        last=max(days) if days else None,
    )


def path(matched, q, min_sample, points=POINTS):
    """Median/mean/IQR of the chosen instrument at every point (pre points as price - ref); withheld below min_sample."""
    result = []
    for point, offset in points:
        values = []
        for event in matched:
            reaction = event["reactions"][q["instrument"]]
            p = reaction["points"].get(point)
            if p is not None and p["status"] == "ok":
                values.append(p["pct" if q["measure"] == "pct" else "change"])
        values = [v for v in values if v is not None]
        n = len(values)
        if n < min_sample:
            values = []
        ordered = sorted(values)
        result.append(
            dict(
                point=point,
                offset_minutes=offset,
                n=n,
                median=_r(statistics.median(values)) if values else None,
                mean=_r(statistics.fmean(values)) if values else None,
                p25=_r(percentile(ordered, 25)),
                p75=_r(percentile(ordered, 75)),
            )
        )
    return result


def grid(matched, q, cfg, instruments=INSTRUMENTS, horizons=HORIZONS):
    """Per-market coverage and pairwise comparisons against the selected instrument."""
    reference = {
        horizon: [
            reaction_value(e["reactions"].get(q["instrument"]), horizon, q["measure"])[
                0
            ]
            for e in matched
        ]
        for horizon in horizons
    }
    result = []
    for name, spec in instruments.items():
        measure = q["measure"] if spec["outright"] else "change"
        for horizon in horizons:
            values = [
                reaction_value(e["reactions"].get(name), horizon, measure)[0]
                for e in matched
            ]
            s = summarize(values, cfg, q["win"])
            pairs = [
                (value, ref)
                for value, ref in zip(values, reference[horizon])
                if value is not None and ref is not None
            ]
            paired = None
            if name != q["instrument"]:
                paired = dict(
                    market=summarize([value for value, _ in pairs], cfg, q["win"]),
                    reference=summarize([ref for _, ref in pairs], cfg, q["win"]),
                )
            result.append(
                dict(
                    instrument=name,
                    horizon=horizon,
                    measure=measure,
                    unit="%" if measure == "pct" else spec["unit"],
                    n=s["n"],
                    sample=s["sample"],
                    median=s.get("median"),
                    mean=s.get("mean"),
                    win_rate=s.get("win_rate"),
                    t_stat=s.get("t_stat"),
                    std=s.get("std"),
                    paired=paired,
                )
            )
    return result


def event_row(event, q, reaction, value, point, regimes, labels=HORIZON_LABELS):
    metrics = {}
    names = {q["metric"]} if q["metric"] else set()
    names |= event.get("display_metrics", set())
    names |= {c[0] for c in q["conditions"]}
    if "display_metrics" not in event:
        names |= {"crude_inventories", "gasoline_inventories", "distillate_inventories"}
    for name in sorted(n for n in names if n):
        m = event["metrics"].get(name) or {}
        metrics[name] = {
            k: m.get(k)
            for k in (
                "actual",
                "expected",
                "surprise_abs",
                "surprise_z",
                "move_z",
                "actual_quality",
            )
        }
    horizons = {h: reaction_value(reaction, h, q["measure"])[0] for h in labels}
    regime = regimes.get(event["reference_period"])
    spread = (event["reactions"].get("cl_m1_m2") or {}).get("ref_price")
    return dict(
        event_id=event["id"],
        reference_period=event["reference_period"],
        anchor_at=reaction["anchor_at"],
        anchor_basis=reaction["anchor_basis"],
        legs=[leg["local_symbol"] for leg in reaction["legs"]],
        ref_price=reaction["ref_price"],
        value=value,
        point_status=point["status"] if point else None,
        stale_minutes=point["stale_minutes"] if point else None,
        source=point["source"] if point else None,
        volatility=point.get("volatility") if point else None,
        horizons=horizons,
        metrics=metrics,
        timing_ratio=reaction["timing_ratio"],
        front_days_to_expiry=reaction["front_days_to_expiry"],
        curve=None if spread is None else "backwardation" if spread > 0 else "contango",
        inventory_vs_5y=regime[0] if regime else None,
        **{
            key: event[key]
            for key in ("release_date", "source_url", "overlaps", "actual_unit")
            if key in event
        },
        chart=[
            dict(point=p, value=r["pct" if q["measure"] == "pct" else "change"])
            for p, r in reaction["points"].items()
        ],
    )


def warnings(
    q, summary, matched, excluded, cfg, timing_floor, missing_horizon, *, macro=False
):
    out = []
    n = summary["n"]
    if summary["sample"] == "none":
        out.append("No events match these filters.")
    elif summary["sample"] == "insufficient":
        out.append(
            f"Only {n} events: below the minimum of {cfg['min_sample']}, so no statistics are shown. "
            "Individual events are listed for inspection only."
        )
    elif summary["sample"] == "small":
        out.append(
            f"Small sample ({n} events, fewer than {cfg['warn_sample']}): medians, means and win rates are "
            "unstable and one event can move them materially."
        )
    if excluded.get("no_consensus") or excluded.get("no_surprise_z"):
        skipped = excluded.get("no_consensus", 0) + excluded.get("no_surprise_z", 0)
        out.append(
            f"{skipped} events have no recorded consensus or not enough surprise history for a z-score and were "
            "excluded. Surprise filters require recorded consensus."
        )
    if filters_used(q) >= 3:
        out.append(
            "Several filters are combined. Slicing the same history many ways will find patterns by chance; "
            "compare with the unfiltered baseline and prefer filters chosen before looking at results."
        )
    vintage = sum(
        1
        for e in matched
        if any(
            (m or {}).get("actual_quality") == "current_vintage"
            for name, m in e["metrics"].items()
            if name == q["metric"] or name in {c[0] for c in q["conditions"]}
        )
    )
    if vintage:
        out.append(
            f"{vintage} matched events use the current EIA vintage of the actual, not the first print the market "
            "reacted to; revisions can move an event across a filter boundary."
        )
    weak = sum(
        1
        for e in matched
        if (e["reactions"][q["instrument"]].get("timing_ratio") or 0) < timing_floor
    )
    if weak and q["timing"] == "all" and not macro:
        out.append(
            f"{weak} events show no clear volume burst at T0 (ratio < {timing_floor:g}): the event time may be "
            "wrong (calendar rule, not a confirmed time). Use timing=verified to exclude them."
        )
    if missing_horizon:
        out.append(
            f"{missing_horizon} matched events have no valid price at this horizon (missing, stale, expired or "
            "pending) and are not in the statistics."
        )
    if q["horizon"] in ("settle", "next_settle"):
        out.append(
            "Settlement horizons include everything else that happened during the session, not only the event."
        )
    return out


def options(store, cfg_root, event_type="eia_wpsr"):
    """Choices for the Event Studies page."""
    cfg_type = store.type_config(event_type)
    events = load(store, event_type)
    with_consensus = {m["metric"]: 0 for m in cfg_type["metrics"]}
    with_z = dict(with_consensus)
    for e in events.values():
        for name, m in e["metrics"].items():
            if m.get("surprise_abs") is not None:
                with_consensus[name] = with_consensus.get(name, 0) + 1
            if m.get("surprise_z") is not None:
                with_z[name] = with_z.get(name, 0) + 1
    types = [
        dict(
            event_type=name,
            title=store.config["types"][name]["title"],
            enabled=bool(spec.get("enabled")),
        )
        for name, spec in cfg_root["events"].items()
        if name in store.config["types"]
    ]
    return options_payload(
        cfg_root,
        event_type,
        types,
        cfg_type["metrics"],
        with_consensus,
        with_z,
        INSTRUMENTS,
        HORIZON_LABELS,
        {name: coverage(events, name) for name in INSTRUMENTS},
    )


def options_payload(
    cfg_root,
    event_type,
    types,
    metrics,
    with_consensus,
    with_z,
    instruments,
    labels,
    coverage_by_market,
):
    return dict(
        types=types,
        event_type=event_type,
        instruments=[
            dict(instrument=k, label=v["label"], unit=v["unit"], outright=v["outright"])
            for k, v in instruments.items()
        ],
        horizons=[dict(horizon=h, label=label) for h, label in labels.items()],
        metrics=[
            dict(
                metric=m["metric"],
                label=m["label"],
                units=m["units"],
                basis=m["basis"],
                with_consensus=with_consensus.get(m["metric"], 0),
                with_surprise_z=with_z.get(m["metric"], 0),
            )
            for m in metrics
        ],
        z_buckets=[dict(key=k, label=v[0]) for k, v in Z_BUCKETS.items()],
        condition_fields=list(FIELDS),
        thresholds=dict(
            min_sample=cfg_root["study"]["min_sample"],
            warn_sample=cfg_root["study"]["warn_sample"],
            timing_min_volume_ratio=cfg_root["reaction"].get(
                "timing_min_volume_ratio", 1.5
            ),
        ),
        coverage=coverage_by_market,
    )


def event_detail(store, event_id):
    """Every instrument's reaction for one event (points, contracts, flags)."""
    row = store.event(event_id)
    events = load(store, row["event_type"])
    event = events.get(event_id)
    if event is None:
        return dict(event_id=event_id, reactions=[])
    reactions = []
    for name, spec in INSTRUMENTS.items():
        reaction = event["reactions"].get(name)
        if reaction is None:
            continue
        reactions.append(
            dict(
                {k: v for k, v in reaction.items() if k != "points"},
                label=spec["label"],
                unit=spec["unit"],
                points=[
                    reaction["points"][p] for p, _ in POINTS if p in reaction["points"]
                ],
            )
        )
    return dict(
        event_id=event_id, reference_period=row["reference_period"], reactions=reactions
    )

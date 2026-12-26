"""Bounded browser products; full evidence remains in existing archives/catalog."""

from datetime import date
from calendar import monthrange
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.markets.macro_market.us_data import RELEASES, STATE, clean_path, publisher
from backend.analytics.market_context.sync import read
from backend.analytics.market_context.core import (
    features,
    chart_points,
    weekly_activity,
    validate_values,
)
from backend.markets.pricing.spot_prices import spot_health, spot_values


def revisions(root):
    """Latest catalog revisions of the context series (dataset energy.catalog, formerly data/energy/catalog.sqlite3)."""
    import backend.storage as storage

    db = storage.for_root(root).database_for("energy.catalog")
    if not db.path.exists():
        return []
    with db.read() as con:
        # Keep the five newest revisions per series so high-frequency sources
        # cannot crowd out slower releases. Resolve only their recorded parents.
        cur = con.execute(
            """WITH latest AS (
                SELECT unnest(max(r.id, 5)) AS id
                FROM observation_revisions r
                JOIN series s ON s.id=r.series_id
                WHERE s.source <> 'FRED' AND (s.source = ANY(?) OR s.commodity='weather'
                OR s.metric IN ('flights','product_supplied','consumption','transport_activity')
                OR s.source='BTS')
                GROUP BY r.series_id
            )
            SELECT r.id,json_extract_string(s.definition,'$.title') AS title,
                s.source,s.unit,s.commodity,s.metric,s.product,s.country,s.region,
                r.period,r.value AS current,p.value AS previous,r.available_at AS first_seen_at,
                r.source_updated_at,r.supersedes,r.is_deleted
            FROM latest
            JOIN observation_revision_availability r ON r.id=latest.id
            JOIN series s ON s.id=r.series_id
            LEFT JOIN observation_revisions p ON p.id=r.supersedes AND p.series_id=r.series_id
            ORDER BY r.series_id,r.id DESC""",
            [list(dict.fromkeys(source for source, _ in RELEASES.values()))],
        )
        names = [col[0] for col in cur.description]
        rows = [dict(zip(names, row)) for row in cur.fetchall()]
    return [
        dict(
            r,
            kind="withdrawn"
            if r["is_deleted"]
            else "revised"
            if r["supersedes"]
            else "new",
            publication_date=None,
            availability_quality="local_catalog_capture"
            if r["first_seen_at"]
            else "unknown",
        )
        for r in rows
    ]


def macro_values(root, name, definition):
    path = clean_path(root, name, definition)
    values = {}
    if data_exists(path):
        frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
        if not {"observation_date", definition["series_id"]}.issubset(frame.columns):
            raise ValueError("Missing observation columns")
        for r in frame.to_dict("records"):
            day = r["observation_date"]
            if day in values:
                raise ValueError("Duplicate observation period")
            values[day] = (
                float(r[definition["series_id"]])
                if r[definition["series_id"]]
                else None
            )
    # Validation also applies to legacy price dependencies.
    validate_values(values, definition["frequency"])
    return values


def prepare(root=ROOT):
    cfg = read(root / "config/fred_series.json", {})
    series = []
    histories = {}
    health = {}
    us_macro = read(root / STATE, {})
    previous = read(root / "data/clean/market_context/prepared.json", {})
    old_series = {s["id"]: s for s in previous.get("series", [])}
    failures = []
    for name, definition in cfg.items():
        direct = definition.get("publisher")
        if definition.get("collect") is False and not direct:
            continue  # frozen FRED duplicate (lib/spot_prices.py); never shown here
        frequency = definition["frequency"]
        if frequency not in ("daily", "monthly") or name in (
            "wti_daily",
            "brent_daily",
            "broad_usd_index_daily",
        ):
            continue
        try:
            values = macro_values(root, name, definition) if direct else {}
            points = features(values, frequency, trading=frequency == "daily")
            if direct:
                status = us_macro.get(direct["release"], {})
                health[name] = {
                    key: status.get(key) for key in ("status", "checked_at", "detail")
                }
                raw = {"fetched_at_utc": status.get("checked_at")}
            else:
                raw = {}
                health[name] = dict(
                    status="unavailable",
                    detail="FRED collection has ended. A permitted current source is unavailable.",
                )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            values = {}
            points = []
            raw = {}
            health[name] = {
                **health.get(name, {}),
                "status": "error",
                "detail": f"Invalid local observations; last prepared values retained: {exc}",
            }
            failures.append(name)
        histories[name] = values
        source, url = publisher(definition)
        s = dict(
            id=name,
            title=definition["description"],
            country=definition.get("country", "US"),
            source=source,
            source_url=url,
            unit=definition["expected_unit"],
            frequency=definition["frequency"],
            trading=definition["frequency"] == "daily",
            kind="activity_proxy"
            if name == "vehicle_miles_monthly"
            else "market_context",
            views=["consumption", "macro"]
            if name == "vehicle_miles_monthly"
            else ["macro"],
            latest=next((p for p in reversed(points) if p["value"] is not None), None),
            points=chart_points(values, definition["frequency"]),
            checked_at=raw.get("fetched_at_utc"),
            last_success_at=raw.get("fetched_at_utc"),
            status="ok" if values else "not_synced",
            publication_date=None,
            stale_after_days=definition.get("stale_after_days", 10),
        )
        if (
            name in failures
            and name in old_series
            and old_series[name]["source"] == source
        ):
            s.update(
                latest=old_series[name]["latest"],
                points=old_series[name]["points"],
                last_success_at=old_series[name].get("last_success_at"),
            )
        s.update(health.get(name, {}))
        series.append(s)
    tsa = {}
    try:
        tsa = read(root / "data/clean/market_context/tsa.json", {})
        values = tsa.get("values", {})
        points = features(values, "daily")
        weeks = weekly_activity(values)
    except (OSError, ValueError, TypeError) as exc:
        values = {}
        points = []
        weeks = []
        failures.append("tsa")
        tsa = {**tsa, "status": "error", "detail": f"Invalid TSA observations: {exc}"}
    series.append(
        dict(
            id="tsa",
            title="TSA checkpoint travelers",
            country="US",
            source="TSA",
            source_url=tsa.get("source_url"),
            unit="travelers screened",
            frequency="daily",
            kind="activity_proxy",
            views=["aviation", "consumption"],
            latest=next((p for p in reversed(points) if p["value"] is not None), None),
            points=chart_points(values, "daily"),
            weekly_points=[
                dict(date=p["date"], value=p["value"]) for p in weeks[-104:]
            ],
            latest_week=next(
                (p for p in reversed(weeks) if p["value"] is not None), None
            ),
            checked_at=tsa.get("checked_at"),
            last_success_at=tsa.get("last_success_at"),
            status=tsa.get("status", "not_synced"),
            detail=tsa.get("detail"),
            publication_date=None,
            stale_after_days=4,
            new_observations=tsa.get("new_observations", 0),
            revised_observations=tsa.get("revised_observations", 0),
        )
    )
    if "tsa" in failures and "tsa" in old_series:
        for key in (
            "latest",
            "points",
            "weekly_points",
            "latest_week",
            "last_success_at",
        ):
            series[-1][key] = old_series["tsa"].get(key)
    # WTI comes from the canonical EIA RWTC series; FRED DCOILWTICO is frozen.
    try:
        oil = spot_values(root, "wti_daily")
        validate_values(oil, "daily")
    except (OSError, ValueError, KeyError, TypeError):
        oil = {}
        failures.append("wti_daily")
    try:
        gas = spot_values(root, "henry_hub_daily")
        validate_values(gas, "daily")
    except (OSError, ValueError, KeyError, TypeError):
        gas = {}
        failures.append("henry_hub_daily")
    relative = {
        d: v / gas[d]
        for d, v in oil.items()
        if v is not None and gas.get(d) is not None and gas[d] > 0
    }
    rp = features(relative, "daily", trading=True)
    dependency_health = [
        spot_health(root, "wti_daily"),
        spot_health(root, "henry_hub_daily"),
    ]
    dependency_failed = any(
        h.get("status") in ("error", "running") for h in dependency_health
    )
    checks = [h.get("checked_at") for h in dependency_health]
    ratio = dict(
        id="oil_gas_relative_price",
        title="WTI / Henry Hub quoted-price ratio",
        country="US",
        source="Derived from EIA RWTC and RNGWHHD",
        source_url="https://www.eia.gov/dnav/ng/hist/rngwhhdd.htm",
        unit="MMBtu/bbl",
        frequency="daily",
        trading=True,
        kind="market_context",
        views=["macro"],
        latest=rp[-1] if rp else None,
        points=chart_points(relative, "daily"),
        publication_date=None,
        checked_at=min(checks) if all(checks) else None,
        status="error" if dependency_failed else "ok" if rp else "not_synced",
        detail="WTI or Henry Hub refresh failed or is incomplete; retained observations may be shown."
        if dependency_failed
        else None,
        stale_after_days=10,
    )
    if (
        any(n in failures for n in ("wti_daily", "henry_hub_daily"))
        and ratio["id"] in old_series
    ):
        ratio.update(
            latest=old_series[ratio["id"]]["latest"],
            points=old_series[ratio["id"]]["points"],
        )
    series.append(ratio)
    outlooks = []
    context_inputs = {"tsa": tsa}
    for horizon in ("6-10", "8-14"):
        try:
            data = read(root / f"data/clean/market_context/{horizon}.json", {})
            values = data.get("values", {})
            latest = values[max(values)] if values else {}
        except (OSError, ValueError, TypeError) as exc:
            data = {"status": "error", "detail": f"Invalid local outlook: {exc}"}
            latest = {}
            failures.append(horizon)
        context_inputs[horizon] = data
        outlooks.append(
            dict(
                horizon=horizon,
                **latest,
                status=data.get("status", "not_synced"),
                detail=data.get("detail"),
                source_url=data.get("source_url"),
                checked_at=data.get("checked_at"),
            )
        )
    events = revisions(root)
    for name in ("tsa", "6-10", "8-14"):
        data = context_inputs[name]
        events += [
            dict(
                e,
                title=name,
                source="TSA" if name == "tsa" else "NOAA CPC",
                country="US",
                unit="travelers" if name == "tsa" else "probability summary",
                commodity="economy" if name == "tsa" else "weather",
                metric="transport_activity" if name == "tsa" else "forecast",
                publication_date=None if name == "tsa" else e["period"],
                availability_quality="first_seen_only"
                if name == "tsa"
                else "verified_issue_date",
            )
            for e in data.get("events", [])[-50:]
        ]
    today = date.fromisoformat(utc_now()[:10])
    for s in series:
        latest = s["latest"]
        end = date.fromisoformat(latest["date"]) if latest else None
        if end and s["frequency"] == "monthly":
            end = end.replace(day=monthrange(end.year, end.month)[1])
        s["age_days"] = (today - end).days if end else None
        s["stale"] = (
            s["age_days"] is None
            or s["age_days"] < 0
            or s["age_days"] > s["stale_after_days"]
        )
    ip = histories.get("industrial_production_monthly", {})
    vmt = histories.get("vehicle_miles_monthly", {})
    months = sorted(set(ip) | set(vmt))[-60:]
    common = [d for d in months if ip.get(d) is not None and vmt.get(d) is not None]
    comparison = []
    if common and ip[common[0]] > 0 and vmt[common[0]] > 0:
        anchor = common[0]
        # Calendar rows prevent connecting across missing source months.
        comparison = [
            dict(
                date=p["date"],
                industrial=100 * ip[p["date"]] / ip[anchor]
                if ip.get(p["date"]) is not None
                else None,
                vehicle_miles=100 * vmt[p["date"]] / vmt[anchor]
                if vmt.get(p["date"]) is not None
                else None,
            )
            for p in chart_points(
                {d: None for d in months if d >= anchor}, "monthly", limit=60
            )
        ]
    atomic_write_json(
        dict(
            schema_version=1,
            prepared_at=utc_now(),
            series=series,
            outlooks=outlooks,
            industrial_comparison=comparison,
            revisions=sorted(events, key=lambda e: e["first_seen_at"], reverse=True),
            methodology=(
                "Activity changes use exact calendar dates/months and complete 7-day windows. Market daily "
                "changes compare previous quotes within 7 days. Complete Monday–Sunday totals use 52-week "
                "YoY. Other YoY uses the same calendar period, not weekday alignment. Seasonal deviation "
                "requires all five prior same-period values, including pandemic years. Percentiles exclude "
                "current/future observations within five years, minimum 48 monthly, 208 weekly or 1000 "
                "daily values; no publication-time backtest implied. WTI/HH divides USD/bbl by USD/MMBtu; "
                "it is not an energy-equivalent spread. Breakevens include risk and liquidity premia."
            ),
        ),
        root / "data/clean/market_context/prepared.json",
    )
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(prepare())

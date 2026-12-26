"""Incremental official reports with immutable raw evidence and revision history."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, date, timedelta
import json
from urllib.parse import urlencode
import requests
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.collectors.weather.sync import Cache, read
from backend.collectors.gulf.core import (
    BSEE,
    INDEX,
    NHC_CURRENT,
    discover,
    parse_report,
    analyze,
    forecast_points,
    in_gulf,
    expand_event_index,
    advisory_text,
    discover_news,
    NEWS,
)


def advisory_key(a):
    return (
        a["id"],
        a["issuance"],
        a["raw_sha256"],
        (a.get("forecast_evidence") or {}).get("sha256"),
        (a.get("public_advisory_evidence") or {}).get("sha256"),
        a.get("forecast_error"),
    )


def sync(root=ROOT, session=None, today=None):
    now = datetime.now(timezone.utc)
    today = today or now.date()
    analysis_at = (
        now
        if today == now.date()
        else datetime.combine(today, datetime.max.time(), tzinfo=timezone.utc)
    ).isoformat()
    with locked(root, "gulf"):
        cache = Cache(root, session, namespace="gulf", extra_prefixes=(BSEE,))
        atomic_write_json(
            dict(
                checked_at=utc_now(),
                sources={
                    name: dict(status="running", checked_at=utc_now())
                    for name in ("bsee", "bsee_newsroom", "nhc")
                },
            ),
            root / "state/gulf_sync.json",
        )
        target = root / "data/clean/gulf/disruptions.json"
        old = read(target, {})
        history = {
            (r["source_url"], r["raw_sha256"]): r for r in old.get("report_history", [])
        }
        latest = {r["source_url"]: r for r in old.get("reports", [])}
        errors, discovered, seasons = (
            [],
            old.get("discovered", []),
            old.get("seasons", []),
        )
        states = {}
        newsroom = old.get("newsroom_discoveries", [])
        news_watermark = (
            old.get("newsroom_watermark")
            if old.get("newsroom_schema_version") == 2
            else None
        )
        found = {r["source_url"]: r for r in newsroom}
        try:
            if news_watermark and date.fromisoformat(news_watermark) > today:
                news_watermark = None
            query = dict(field_release_date_value_1="All", body_value="shut-in")
            if news_watermark:
                cutoff = date.fromisoformat(news_watermark) - timedelta(days=7)
                query["field_release_date_value[min]"] = cutoff.strftime("%m/%d/%Y")
            url = NEWS + "?" + urlencode(query)
            visited = set()
            while url:
                if url in visited or len(visited) >= 50:
                    raise ValueError(
                        "Newsroom pagination incomplete or cyclic; watermark retained"
                    )
                visited.add(url)
                html, _ = cache.get(url, 0 if len(visited) == 1 else 6)
                items, url = discover_news(html, url)
                for r in items:
                    prior = found.get(r["source_url"])
                    if (
                        prior is None
                        or prior["archive_published_date"] < r["archive_published_date"]
                    ):
                        found[r["source_url"]] = r
            newsroom = list(found.values())
            news_watermark = today.isoformat()
            states["bsee_newsroom"] = dict(
                status="ok",
                checked_at=utc_now(),
                detail=f"{len(newsroom)} preserved release links",
            )
        except Exception as exc:
            newsroom = list(found.values())
            states["bsee_newsroom"] = dict(
                status="error", checked_at=utc_now(), detail=str(exc)
            )
            errors.append(dict(url=NEWS, detail=str(exc)))
        try:
            html, _ = cache.get(INDEX)
            discovered, seasons = discover(html)
            expanded = []
            for item in discovered:
                if not item.get("archive_published_date"):
                    try:
                        index_html, _ = cache.get(item["source_url"], 24 * 7)
                        children = expand_event_index(index_html, item)
                        if children:
                            expanded.extend(children)
                            continue
                    except (OSError, ValueError, KeyError, requests.RequestException):
                        pass  # Collection below records the source failure.
                expanded.append(item)
            discovered = expanded
            states["bsee"] = dict(status="ok", checked_at=utc_now(), detail=None)
        except Exception as exc:
            states["bsee"] = dict(status="error", checked_at=utc_now(), detail=str(exc))
            errors.append(dict(url=INDEX, detail=str(exc)))
        by_url = {item["source_url"]: item for item in discovered}
        for item in newsroom:
            prior = by_url.get(item["source_url"])
            if prior and prior.get("archive_published_date") != item.get(
                "archive_published_date"
            ):
                item = dict(item, archive_conflicts=[prior])
            elif prior:
                continue  # Preserve archive storm grouping for precursor advisories.
            by_url[item["source_url"]] = item
        discovered = list(by_url.values())

        def collect(item):
            try:
                age = (
                    (
                        today
                        - date.fromisoformat(
                            latest[item["source_url"]]["published_date"]
                        )
                    ).days
                    if item["source_url"] in latest
                    else 0
                )
                html, meta = cache.get(item["source_url"], 24 * 7 if age > 30 else 0)
                r = parse_report(html, item)
                return dict(
                    r, raw_sha256=meta["sha256"], retrieved_at=meta["checked_at"]
                ), None
            except Exception as exc:
                return None, dict(
                    url=item["source_url"], season=item["season"], detail=str(exc)
                )

        # PDFs/legacy pages remain explicit discoveries; parse failures are visible.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for report, error in pool.map(collect, discovered):
                if error:
                    errors.append(error)
                    if "mismatch" in error["detail"]:
                        latest.pop(error["url"], None)
                        for (url, _), revision in history.items():
                            if url == error["url"]:
                                revision["quality_status"] = "quarantined_reused_url"
                else:
                    latest[report["source_url"]] = report
                    key = (report["source_url"], report["raw_sha256"])
                    previous = history.get(key, {})
                    history[key] = dict(
                        report,
                        retrieved_at=previous.get(
                            "retrieved_at", report["retrieved_at"]
                        ),
                    )
        if states["bsee"]["status"] != "error":
            states["bsee"] = dict(
                status="partial" if errors else "ok",
                checked_at=utc_now(),
                detail=f"{len(errors)} discovered reports unavailable/unparsed",
            )
        advisories = {advisory_key(a): a for a in old.get("advisory_history", [])}
        active = old.get("active_storms", [])
        try:
            text, meta = cache.get(NHC_CURRENT)
            payload = json.loads(text)
            if not isinstance(payload.get("activeStorms"), list):
                raise ValueError("Invalid NHC activeStorms response")
            new_active = []
            nhc_errors = []
            for storm in payload["activeStorms"]:
                if not storm["id"].lower().startswith("al"):
                    continue
                advisory = storm.get("forecastAdvisory") or {}
                issuance = advisory.get("issuance") or storm["lastUpdate"]
                track, track_meta, public_meta, forecast_error = [], None, None, None
                try:
                    if advisory.get("url"):
                        text, track_meta = cache.get(advisory["url"])
                        validated_text = advisory_text(text, storm["id"], advisory)
                        track = forecast_points(validated_text, issuance)
                        if "FORECAST VALID" in text and not track:
                            raise ValueError("Unrecognized forecast coordinates")
                except Exception as exc:
                    forecast_error = str(exc)
                    track = []
                    nhc_errors.append(forecast_error)
                try:
                    public_url = (storm.get("publicAdvisory") or {}).get("url")
                    if public_url:
                        public_text, public_meta = cache.get(public_url)
                        advisory_text(public_text, storm["id"], storm["publicAdvisory"])
                except Exception as exc:
                    nhc_errors.append(str(exc))
                a = dict(
                    id=storm["id"].upper(),
                    name=storm["name"],
                    issuance=issuance,
                    latitude=storm["latitudeNumeric"],
                    longitude=storm["longitudeNumeric"],
                    position_kind="advisory_estimate",
                    forecast_points=track,
                    forecast_error=forecast_error,
                    products={
                        k: storm.get(k)
                        for k in (
                            "publicAdvisory",
                            "forecastAdvisory",
                            "forecastTrack",
                            "trackCone",
                        )
                    },
                    raw_sha256=meta["sha256"],
                    forecast_evidence=track_meta,
                    public_advisory_evidence=public_meta,
                    source_url=NHC_CURRENT,
                )
                a["gulf_relevant"] = in_gulf(a["latitude"], a["longitude"]) or any(
                    in_gulf(p["latitude"], p["longitude"]) for p in track
                )
                new_active.append(a)
                advisories[advisory_key(a)] = a
            active = new_active
            states["nhc"] = dict(
                status="partial" if nhc_errors else "ok",
                checked_at=utc_now(),
                detail="; ".join(nhc_errors) or None,
            )
            errors.extend(dict(url=NHC_CURRENT, detail=e) for e in nhc_errors)
        except Exception as exc:
            states["nhc"] = dict(status="error", checked_at=utc_now(), detail=str(exc))
            errors.append(dict(url=NHC_CURRENT, detail=str(exc)))
        # Existing NOAA archive is the canonical historical position source.
        positions = old.get("historical_gulf_positions", [])
        history_fetched_at = old.get("historical_positions_fetched_at")
        try:
            storms = read(root / "data/clean/weather/storms.json", None)
            if not storms or not isinstance(storms.get("points"), list):
                raise ValueError("Existing NOAA best-track snapshot unavailable")
            positions = [
                p for p in storms["points"] if in_gulf(p["latitude"], p["longitude"])
            ]
            history_fetched_at = storms.get("fetched_at")
            weather_health = (
                read(root / "state/weather_sync.json", {}).get("storms") or {}
            )
            states["nhc_history"] = dict(
                status=weather_health.get("status", "unknown"),
                checked_at=history_fetched_at,
                detail=weather_health.get("detail"),
            )
        except Exception as exc:
            states["nhc_history"] = dict(
                status="error", checked_at=history_fetched_at, detail=str(exc)
            )
            errors.append(dict(url="https://www.nhc.noaa.gov/data/", detail=str(exc)))
        canonical_groups = {
            r.get("canonical_url", r["source_url"]): r
            for r in latest.values()
            if r.get("discovery_basis") != "official_newsroom"
        }
        for r in latest.values():
            authoritative = canonical_groups.get(
                r.get("canonical_url", r["source_url"])
            )
            if authoritative and r.get("discovery_basis") == "official_newsroom":
                for key in ("event_id", "event_name", "season", "related_events"):
                    r[key] = authoritative[key]
                history[(r["source_url"], r["raw_sha256"])].update(
                    {
                        key: r[key]
                        for key in (
                            "event_id",
                            "event_name",
                            "season",
                            "related_events",
                        )
                    }
                )
        reports = sorted(
            latest.values(), key=lambda r: (r["published_date"], r["source_url"])
        )
        # Archive-only failures need not invalidate a fresh, successfully checked report.
        latest_date = max((r["published_date"] for r in reports), default="")
        current_urls = {
            r["source_url"] for r in reports if r["published_date"] == latest_date
        }
        bsee_ok = (
            states["bsee"]["status"] != "error"
            and states["bsee_newsroom"]["status"] != "error"
            and not any(
                e["url"] in current_urls or e.get("season") == today.year
                for e in errors
            )
        )
        snapshot = dict(
            schema_version=1,
            fetched_at=utc_now(),
            analysis_at=analysis_at,
            current_estimate_eligible=bsee_ok,
            newsroom_schema_version=2,
            newsroom_discoveries=newsroom,
            newsroom_watermark=news_watermark,
            reports=reports,
            report_history=list(history.values()),
            discovered=discovered,
            seasons=seasons,
            sources=states,
            errors=errors,
            active_storms=active,
            advisory_history=list(advisories.values()),
            historical_gulf_positions=positions,
            historical_positions_fetched_at=history_fetched_at,
            **analyze(reports, today, bsee_ok, analysis_at),
        )
        atomic_write_json(snapshot, target)
        atomic_write_json(
            dict(
                status="error"
                if any(
                    states[name]["status"] == "error"
                    for name in ("bsee", "bsee_newsroom", "nhc")
                )
                else "partial"
                if errors
                else "ok",
                detail=f"{len(errors)} source coverage issues; retained history available",
                checked_at=utc_now(),
                snapshot_fetched_at=snapshot["fetched_at"],
                sources=states,
                errors=errors,
            ),
            root / "state/gulf_sync.json",
        )
        print(
            json.dumps(
                dict(
                    reports=len(reports),
                    revisions=len(history),
                    events=len(snapshot["events"]),
                    discovered=len(discovered),
                    current_estimated_oil_bpd=snapshot["current_estimated_oil_bpd"],
                    errors=len(errors),
                )
            )
        )
        return (
            1
            if any(
                states[name]["status"] == "error"
                for name in ("bsee", "bsee_newsroom", "nhc")
            )
            else 0
        )


if __name__ == "__main__":
    raise SystemExit(sync())

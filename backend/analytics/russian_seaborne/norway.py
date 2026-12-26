"""Sequential, resumable BarentsWatch tracks for Russian-area AIS identities.

Norwegian reception is transit context only. Keep it outside port replay/counts.
Schema: https://historic.ais.barentswatch.no/open/openapi/ais/openapi.json
"""

from contextlib import nullcontext
from datetime import timedelta
from functools import partial
import hashlib
import json
from urllib.parse import quote

import requests
from backend.common import app_settings
from backend.storage.path_io import atomic_write_bytes
from backend.common.http import request
from backend.analytics.tanker_activity.core import (
    digest,
    normalize,
    permission,
    stamp,
    utcnow,
)
from backend.analytics.tanker_activity.sync import atomic_json

BASE = "https://historic.ais.barentswatch.no"
TOKEN = "https://id.barentswatch.no/connect/token"
NOTE = "Kystverket / BarentsWatch, NLOD. Norwegian reception of selected MMSIs; no Russian loading, departure, cargo or complete voyage attribution."


def credentials(root):
    values = app_settings.environment(root)
    return values.get("BARENTSWATCH_CLIENT_ID"), values.get(
        "BARENTSWATCH_CLIENT_SECRET"
    )


def access_token(pair, *, session=None):
    with request(
        "POST",
        TOKEN,
        session=session,
        user_agent=None,
        data={
            "client_id": pair[0],
            "client_secret": pair[1],
            "scope": "ais",
            "grant_type": "client_credentials",
        },
        timeout=(30, 30),
    ) as response:
        return response.json()["access_token"]


def fetch_track(mmsi, start, end, token, limit, *, session=None):
    url = (
        BASE
        + "/v1/historic/tracks/"
        + str(mmsi)
        + "/"
        + quote(start, safe="")
        + "/"
        + quote(end, safe="")
    )
    with request(
        "GET",
        url,
        session=session,
        user_agent=None,
        params={"modelFormat": "Json", "filterSatellitePositions": "false"},
        headers={"Authorization": "Bearer " + token},
        timeout=(30, 30),
        stream=True,
    ) as response:
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > limit:
                raise ValueError("Norwegian AIS response exceeds limit")
            chunks.append(chunk)
    return b"".join(chunks), url


def decode(content, mmsi, start, end, received_at, url):
    data = json.loads(content)
    if not isinstance(data, list):
        raise ValueError("Norwegian AIS Json schema changed")
    sha = hashlib.sha256(content).hexdigest()
    rows = []
    for p in data:
        if str(p["mmsi"]) != str(mmsi) or not stamp(start) <= stamp(
            p["msgtime"]
        ) <= stamp(end):
            raise ValueError("Track identity/time outside requested window")
        payload = dict(
            mmsi=str(mmsi),
            timestamp=stamp(p["msgtime"]).isoformat(),
            latitude=p["latitude"],
            longitude=p["longitude"],
            ship_type=p.get("shipType"),
            name=p.get("name"),
            speed=p.get("speedOverGround"),
            course=p.get("courseOverGround"),
            heading=p.get("trueHeading"),
            navigation_status=p.get("navigationalStatus"),
            stream=p.get("stream"),
            source_url=url,
            raw_response_sha256=sha,
        )
        rid = digest({k: v for k, v in payload.items() if k != "raw_response_sha256"})
        normalized = normalize(payload, "kystverket", received_at, rid)
        # ComboSimple has no IMO or destination. Do not borrow current registry
        # fields or Russian-area static reports into historical Norwegian fixes.
        rows.append(
            (rid, str(mmsi), normalized["timestamp"], received_at, json.dumps(payload))
        )
    return rows


def poll(
    root, db, config, now, fetch=fetch_track, authenticate=access_token, clock=utcnow
):
    # db: backend.analytics.russian_seaborne.evidence.database() handle; table norwegian_transit (storage/schema/physical/russian_seaborne).
    rule = config.get("kystverket", {})
    path = root / "state/russian_seaborne_norway.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    status = {**previous, "note": NOTE}
    if not rule.get("enabled"):
        status["status"] = "disabled"
    elif not all(pair := credentials(root)):
        status["status"] = "credentials_required"
    else:
        permission(config, "kystverket")
        if (
            previous.get("last_attempt_at")
            and (stamp(now) - stamp(previous["last_attempt_at"])).total_seconds()
            < rule["minimum_poll_seconds"]
        ):
            return status
        status.update(last_attempt_at=now, status="ok")
        try:
            # Only identities actually retained by the Russian-area collectors.
            # json_extract_string = SQLite CAST(json_extract(..) AS TEXT): plain text for strings and numbers, SQL NULL
            # for a missing key or a JSON null.
            watch = [
                r["mmsi"]
                for r in db.rows(
                    "SELECT DISTINCT json_extract_string(payload,'$.mmsi') AS mmsi FROM raw WHERE json_extract_string(payload,'$.mmsi') IS NOT NULL"
                )
            ]
            watch = [
                m for m in watch if len(m) == 9 and m.isdigit() and m[0] in "234567"
            ]
            explicit = list(map(str, rule.get("mmsis", [])))
            if any(
                len(m) != 9 or not m.isdigit() or m[0] not in "234567" for m in explicit
            ):
                raise ValueError("Invalid watchlist MMSI")
            watch = sorted(set(watch + explicit))
            cursors = dict(previous.get("cursors", {}))
            offset = previous.get("cursor", 0) % max(len(watch), 1)
            use_session = fetch is fetch_track or authenticate is access_token
            with requests.Session() if use_session else nullcontext() as session:
                fetch_call = (
                    partial(fetch, session=session) if fetch is fetch_track else fetch
                )
                authenticate_call = (
                    partial(authenticate, session=session)
                    if authenticate is access_token
                    else authenticate
                )
                token = authenticate_call(pair) if watch else None
                gaps = dict(previous.get("unrecoverable_before", {}))
                for index in range(min(rule["max_requests"], len(watch))):
                    mmsi = watch[(offset + index) % len(watch)]
                    floor = stamp(now) - timedelta(days=14) + timedelta(minutes=5)
                    prior = stamp(
                        cursors.get(
                            mmsi,
                            (
                                stamp(now)
                                - timedelta(days=rule["initial_lookback_days"])
                            ).isoformat(),
                        )
                    )
                    if prior < floor:
                        gaps[mmsi] = floor.isoformat()
                    start = max(
                        floor,
                        min(prior, stamp(now))
                        - timedelta(seconds=rule["overlap_seconds"]),
                    )
                    end = min(stamp(now), start + timedelta(days=1))
                    content, url = fetch_call(
                        mmsi,
                        start.isoformat(),
                        end.isoformat(),
                        token,
                        rule["max_response_bytes"],
                    )
                    received_at = max(stamp(now), stamp(clock())).isoformat()
                    rows = decode(content, mmsi, start, end, received_at, url)
                    sha = hashlib.sha256(content).hexdigest()
                    raw = root / f"data/raw/russian_seaborne/kystverket/{sha}.json"
                    atomic_write_bytes(raw, content)
                    with (
                        db.write() as con
                    ):  # short transaction after the request, none held across it
                        con.executemany(
                            "INSERT OR IGNORE INTO norwegian_transit VALUES (?,?,?,?,?)",
                            [list(r) for r in rows],
                        )
                    cursors[mmsi] = end.isoformat()
                    status.update(
                        cursors=cursors,
                        cursor=(offset + index + 1) % len(watch),
                        last_success_at=received_at,
                        unrecoverable_before=gaps,
                        watchlist_size=len(watch),
                    )
                    # Persist each completed window so subsequent failures resume it.
                    atomic_json(path, status)
            status.pop("detail", None)
            status["watchlist_size"] = len(watch)
        except Exception as exc:
            status.update(status="failed", detail=type(exc).__name__)
    atomic_json(path, status)
    return status


def report(root, db, now):
    path = root / "state/russian_seaborne_norway.json"
    status = (
        json.loads(path.read_text()) if path.exists() else {"status": "not_collected"}
    )
    rows = db.rows(
        'SELECT * FROM norwegian_transit WHERE received_at<=? AND "timestamp"<=? ORDER BY "timestamp" DESC,id LIMIT 250',
        [now, now],
    )
    points = []
    for r in rows:
        payload = json.loads(r["payload"])
        row = normalize(payload, "kystverket", r["received_at"], r["id"])
        points.append(
            {
                **{
                    k: row.get(k)
                    for k in (
                        "id",
                        "mmsi",
                        "timestamp",
                        "latitude",
                        "longitude",
                        "classification",
                        "classification_basis",
                        "source_url",
                    )
                },
                "received_at": r["received_at"],
                "stream": payload.get("stream"),
                "raw_response_sha256": payload["raw_response_sha256"],
            }
        )
    return {
        **status,
        "note": NOTE,
        "positions": points,
        "latest_observation": points[0]["timestamp"] if points else None,
        "basis": "observed AIS transit context; MMSI linkage is unverified",
        "confirmed_departures": None,
        "cargo_quantity": None,
    }

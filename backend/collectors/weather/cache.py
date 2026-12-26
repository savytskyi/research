"""Conditional NOAA downloads and immutable response evidence."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import threading

import requests

from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json, utc_now
from backend.common.data_providers import collection_url
from backend.common.http import mount_https_retries


CPC = "https://ftp.cpc.ncep.noaa.gov/htdocs/degree_days/weighted/daily_data/"


CADB = "https://ftp.cpc.ncep.noaa.gov/cadb_v2/"


GHCN = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/"


NHC = "https://www.nhc.noaa.gov/"


BTK = "https://ftp.nhc.noaa.gov/atcf/btk/"


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def latest_upstream_timestamp(entries):
    """Cache metadata advances only after a real response (including 304)."""
    return max(
        (
            item["checked_at"]
            for item in entries
            if isinstance(item, dict) and item.get("checked_at")
        ),
        default=None,
    )


class Cache:
    def __init__(self, root, session=None, namespace="weather", extra_prefixes=()):
        self.lock = threading.Lock()
        self.root = root
        self.namespace = namespace
        self.extra_prefixes = extra_prefixes
        self.path = root / f"state/{namespace}_http.json"
        self.entries = read(self.path, {})
        self._owns_session = session is None
        self.session = session or requests.Session()
        self.session.headers.update(
            {"User-Agent": "EnergyWeather/1.0 (NOAA public daily observations)"}
        )
        mount_https_retries(self.session, total=2)

    def close(self):
        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def get(self, url, ttl_hours=0):
        if not url.startswith(
            (
                GHCN,
                NHC,
                BTK,
                CPC,
                CADB,
                *self.extra_prefixes,
            )
        ):
            raise ValueError("Unapproved weather source URL")
        previous = self.entries.get(url, {})
        path = (
            self.root
            / f"data/raw/{self.namespace}"
            / f"{previous.get('sha256', 'missing')}.bin"
        )
        content = path.read_bytes() if path.exists() else None
        if content is not None and sha256(content).hexdigest() != previous["sha256"]:
            raise ValueError("Weather raw checksum mismatch")
        age = (
            (
                datetime.now(timezone.utc)
                - datetime.fromisoformat(previous["checked_at"])
            ).total_seconds()
            / 3600
            if previous.get("checked_at")
            else float("inf")
        )
        if content is not None and age < ttl_hours:
            return content.decode(), previous
        headers = {}
        if content is not None:
            if previous.get("etag"):
                headers["If-None-Match"] = previous["etag"]
            if previous.get("last_modified"):
                headers["If-Modified-Since"] = previous["last_modified"]
        response = self.session.get(
            collection_url(url), headers=headers, timeout=(10, 90)
        )
        if response.status_code == 304:
            if content is None:
                raise ValueError("304 without cached weather data")
            meta = {**previous, "checked_at": utc_now()}
        else:
            response.raise_for_status()
            content = response.content
            digest = sha256(content).hexdigest()
            atomic_write_bytes(
                self.root / f"data/raw/{self.namespace}" / f"{digest}.bin", content
            )
            meta = dict(
                url=url,
                sha256=digest,
                checked_at=utc_now(),
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
            )
        with self.lock:
            self.entries[url] = meta
            atomic_write_json(self.entries, self.path)
        return content.decode(), meta

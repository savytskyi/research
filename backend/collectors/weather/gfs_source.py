"""Read bounded 2 m temperature messages from NOAA's original GFS cycles."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from threading import local
from xml.etree import ElementTree

import requests

from backend.common.common import utc_now
from backend.common.data_providers import collection_url
from backend.common.http import mount_https_retries

BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com/"
NORMALS = "https://www.ncei.noaa.gov/data/normals-daily/1991-2020/access/"
REGISTRY = "https://registry.opendata.aws/noaa-gfs-bdp-pds/"
LEADS = tuple(range(6, 385, 6))
CYCLE = timedelta(hours=6)
TIMEOUT = (10, 30)
_sessions = local()


def session():
    if not hasattr(_sessions, "http"):
        _sessions.http = requests.Session()
        mount_https_retries(_sessions.http, total=2)
    return _sessions.http


def object_prefix(initialized):
    return initialized.strftime("gfs.%Y%m%d/%H/atmos/gfs.t%Hz.pgrb2.1p00.f")


def manifest(initialized):
    prefix = object_prefix(initialized)
    response = session().get(
        collection_url(BUCKET),
        params={"list-type": "2", "prefix": prefix},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    listing = ElementTree.fromstring(response.content)
    ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
    if (
        listing.tag != ns + "ListBucketResult"
        or listing.findtext(ns + "IsTruncated") != "false"
    ):
        raise ValueError("Unexpected GFS cycle listing")
    return {
        item.findtext(ns + "Key"): {
            "etag": item.findtext(ns + "ETag"),
            "published_at": item.findtext(ns + "LastModified"),
            "size": int(item.findtext(ns + "Size")),
        }
        for item in listing.findall(ns + "Contents")
    }


def temperature_range(index, initialized, lead, size):
    records = [line.split(":") for line in index.splitlines()]
    needle = [
        f"d={initialized:%Y%m%d%H}",
        "TMP",
        "2 m above ground",
        f"{lead} hour fcst",
    ]
    match = [i for i, record in enumerate(records) if record[2:6] == needle]
    if len(match) != 1:
        raise ValueError(
            f"GFS f{lead:03d} has no unique 2 m forecast temperature message"
        )
    i = match[0]
    start = int(records[i][1])
    end = int(records[i + 1][1]) if i + 1 < len(records) else size
    if not 0 <= start < end <= size or end - start > 512_000:
        raise ValueError("GFS temperature range is out of bounds")
    return start, end - 1


def download(initialized, lead, objects):
    key = f"{object_prefix(initialized)}{lead:03d}"
    obj, idx = objects[key], objects[key + ".idx"]
    url = collection_url(BUCKET + key)
    # Pin the inventory and the payload to the versions in the availability manifest.
    with session().get(
        url + ".idx", headers={"If-Match": idx["etag"]}, stream=True, timeout=TIMEOUT
    ) as response:
        response.raise_for_status()
        if response.headers.get("ETag") != idx["etag"] or not 0 < idx["size"] < 160_000:
            raise ValueError("Unexpected GFS index version or size")
        inventory = response.raw.read(idx["size"] + 1)
        if len(inventory) != idx["size"]:
            raise ValueError("Truncated GFS index")
    start, end = temperature_range(
        inventory.decode("ascii"), initialized, lead, obj["size"]
    )
    with session().get(
        url,
        headers={"Range": f"bytes={start}-{end}", "If-Match": obj["etag"]},
        stream=True,
        timeout=TIMEOUT,
    ) as response:
        response.raise_for_status()
        expected = f"bytes {start}-{end}/{obj['size']}"
        if (
            response.status_code != 206
            or response.headers.get("Content-Range") != expected
            or response.headers.get("ETag") != obj["etag"]
        ):
            raise ValueError("GFS server did not honor the versioned byte range")
        body = response.raw.read(end - start + 2)
    if (
        len(body) != end - start + 1
        or not body.startswith(b"GRIB")
        or not body.endswith(b"7777")
    ):
        raise ValueError("Invalid GFS GRIB2 message")
    return body, {
        "lead_hours": lead,
        "valid_at": (initialized + timedelta(hours=lead)).isoformat(),
        "retrieved_at": utc_now(),
        "key": key,
        "object": obj,
        "index": idx,
        "range": [start, end],
        "sha256": sha256(body).hexdigest(),
    }


def decode(body, initialized, lead, sites):
    import eccodes

    message = eccodes.codes_new_from_message(body)
    try:
        # Some ecCodes concepts are centre-dependent. Check physical GRIB2
        # parameter and level identifiers as well as both time coordinates.
        for key, expected in {
            "edition": 2,
            "discipline": 0,
            "parameterCategory": 0,
            "parameterNumber": 0,
            "typeOfLevel": "heightAboveGround",
            "level": 2,
            "gridType": "regular_ll",
            "iDirectionIncrementInDegrees": 1.0,
            "jDirectionIncrementInDegrees": 1.0,
            "dataDate": int(initialized.strftime("%Y%m%d")),
            "dataTime": initialized.hour * 100,
            "forecastTime": lead,
            "stepUnits": 1,
        }.items():
            if eccodes.codes_get(message, key) != expected:
                raise ValueError(f"GFS message has unexpected {key}")
        points = eccodes.codes_grib_find_nearest_multiple(
            message,
            False,
            [p["latitude"] for p in sites],
            [p["longitude"] for p in sites],
        )
        if len(points) != len(sites) or any(not 180 < p["value"] < 340 for p in points):
            raise ValueError("Missing or invalid GFS point temperatures")
        return [round((p["value"] - 273.15) * 1.8 + 32, 3) for p in points]
    finally:
        eccodes.codes_release(message)


class IncompleteCycle(ValueError):
    def __init__(self, objects, prefix):
        self.missing_objects = [
            f"f{lead:03d}" for lead in LEADS if f"{prefix}{lead:03d}" not in objects
        ]
        self.missing_indices = [
            f"f{lead:03d}" for lead in LEADS if f"{prefix}{lead:03d}.idx" not in objects
        ]
        self.complete_leads = sum(
            all(f"{prefix}{lead:03d}{suffix}" in objects for suffix in ("", ".idx"))
            for lead in LEADS
        )
        super().__init__(
            f"{self.complete_leads}/{len(LEADS)} required lead pairs on NODD"
        )


def fetch_cycle(initialized, sites):
    objects = manifest(initialized)
    prefix = object_prefix(initialized)
    keys = [f"{prefix}{lead:03d}{suffix}" for lead in LEADS for suffix in ("", ".idx")]
    if not all(key in objects for key in keys):
        raise IncompleteCycle(objects, prefix)
    samples, evidence = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = pool.map(lambda lead: download(initialized, lead, objects), LEADS)
        for lead, (body, receipt) in zip(LEADS, results, strict=True):
            samples.append(decode(body, initialized, lead, sites))
            evidence.append(receipt)
    return samples, evidence


def available_at(evidence):
    return max(
        datetime.fromisoformat(receipt[key]["published_at"])
        for receipt in evidence
        for key in ("object", "index")
    )

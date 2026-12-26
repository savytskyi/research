"""Official NGA security catalogs and the frozen ASAM incident archive (through 2024-06-30)."""

import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import struct
from urllib.parse import urlencode
import zipfile
from backend.collectors.monitoring.nga_geo import source_geometry, geometry_matches
from backend.storage.path_io import data_digest, read_data_bytes
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json

MEDIA = "https://msi.nga.mil/api/media"
DOWNLOAD = "https://msi.nga.mil/api/publications/download"
ASAM_CUTOFF = "2024-06-30"


def read_dbf(content, encoding="utf-8"):
    if len(content) < 33:
        raise ValueError("Short ASAM DBF")
    count, header, length = struct.unpack_from("<IHH", content, 4)
    if (
        count > 100000
        or header < 33
        or length < 1
        or len(content) < header + count * length
    ):
        raise ValueError("Invalid ASAM DBF dimensions")
    fields = []
    for pos in range(32, header - 1, 32):
        data = content[pos : pos + 32]
        if data[0] == 13:
            break
        fields.append(
            (data[:11].split(b"\0")[0].decode("ascii"), chr(data[11]), data[16])
        )
    rows = []
    for pos in range(header, header + count * length, length):
        record = content[pos : pos + length]
        offset = 1
        row = {}
        for name, kind, size in fields:
            value = record[offset : offset + size].decode(encoding).strip()
            offset += size
            if kind == "D" and len(value) == 8:
                try:
                    value = datetime.strptime(value, "%Y%m%d").date().isoformat()
                except ValueError:
                    pass
            row[name] = value
        rows.append(None if record[:1] == b"*" else row)
    return rows


def read_points(content):
    if len(content) < 100 or struct.unpack_from(">I", content, 0)[0] != 9994:
        raise ValueError("Invalid ASAM shapefile")
    result = []
    pos = 100
    while pos + 8 <= len(content):
        _, words = struct.unpack_from(">II", content, pos)
        pos += 8
        size = words * 2
        if size < 4 or pos + size > len(content):
            raise ValueError("Truncated ASAM shape")
        kind = struct.unpack_from("<I", content, pos)[0]
        if kind in (1, 11, 21) and size >= 20:
            result.append(list(struct.unpack_from("<dd", content, pos + 4)))
        elif kind == 0:
            result.append(None)
        else:
            raise ValueError("ASAM archive is not point geometry")
        pos += size
    return result


def parse_archive(content, regions, source_url, retrieved_at):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 50_000_000:
            raise ValueError("ASAM archive too large")

        def member(suffix):
            names = [n for n in archive.namelist() if n.lower().endswith(suffix)]
            if len(names) != 1:
                raise ValueError("Ambiguous ASAM archive member")
            return archive.read(names[0])

        crs = member(".prj").decode()
        if "GCS_WGS_1984" not in crs:
            raise ValueError("ASAM archive CRS is not verified WGS84")
        encoding = member(".cpg").decode().strip()
        encoding = (
            "utf-8"
            if encoding in {"65001", "UTF-8", "UTF8"}
            else "cp" + encoding
            if encoding.isdigit()
            else encoding
        )
        rows = read_dbf(member(".dbf"), encoding)
        points = read_points(member(".shp"))
    if len(rows) != len(points):
        raise ValueError("ASAM attribute/shape count mismatch")
    result = []
    for row, point in zip(rows, points):
        if (
            not row
            or not point
            or not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90)
        ):
            continue
        geometry, _ = source_geometry("", point)
        matches = []
        for region in regions["regions"]:
            if geometry_matches(geometry, region):
                matches.append(
                    {
                        "id": region["id"],
                        "name": region["name"],
                        "basis": ["historical_source_coordinate"],
                        "oil_context": region["oil_context"],
                    }
                )
        if not matches:
            continue
        identifier = row["reference"]
        original = row.get("descriptio", "")
        record_id = "nga:asam:" + identifier
        result.append(
            {
                "record_id": record_id,
                "revision_id": hashlib.sha256(
                    json.dumps(row, sort_keys=True).encode()
                ).hexdigest(),
                "warning_identifier": identifier,
                "source": "NGA ASAM historical archive",
                "source_url": source_url,
                "occurred_on": row.get("dateofocc", ""),
                "published_at": row.get("nga_releas", ""),
                "original_text": original,
                "text_precision": "source DBF description field (up to 254 characters)",
                "warning_category": row.get("hostility_", ""),
                "vessel_description": row.get("victim_d", ""),
                "geographic_coordinates_json": json.dumps([point]),
                "warning_geometry_json": json.dumps(geometry),
                "region_matches_json": json.dumps(matches),
                "source_attributes_json": json.dumps(row),
                "effective_status": "historical_incident",
                "archive_cutoff": ASAM_CUTOFF,
                "retrieved_at": retrieved_at,
                "market_impact": "not_established",
            }
        )
    return result, len(rows)


def previous_table(root, manifest, name):
    entry = manifest.get("files", {}).get(name)
    if not entry:
        return []
    path = (root / entry["path"]).resolve()
    if not path.is_relative_to((root / "data/clean/nga/versions").resolve()):
        raise ValueError("Unsafe security snapshot path")
    if data_digest(path) != entry["sha256"]:
        raise ValueError("Security snapshot checksum mismatch")
    return list(csv.DictReader(io.StringIO(read_data_bytes(path).decode())))


def collect(root, fetch, regions, now):
    root = Path(root)
    manifest_path = root / "data/clean/nga/current.json"
    previous = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    incident_rows = previous_table(root, previous, "security_incidents")
    report_rows = previous_table(root, previous, "security_reports")
    receipts = []

    def retrieve(url, params):
        response = fetch(url, params=params, timeout=35, retries=2)
        content = response.content
        sha = hashlib.sha256(content).hexdigest()
        path = f"data/raw/nga/security/{sha}.bin"
        atomic_write_bytes(root / path, content)
        receipt = {
            "url": response.url,
            "retrieved_at": now,
            "raw_sha256": sha,
            "raw_path": path,
            "http_status": response.status_code,
        }
        receipts.append(receipt)
        atomic_write_json(
            receipt,
            root / f"data/raw/nga/security/{sha}-{now.replace(':', '')}.receipt.json",
        )
        return response, sha

    try:
        catalogs = {}
        reports = []
        for kind in ("ASAM", "ONI", "WW Threats Yearly"):
            response, _ = retrieve(MEDIA, {"type": kind})
            data = response.json()
            if not isinstance(data, list):
                raise ValueError("Invalid NGA security catalog")
            catalogs[kind] = data
            for item in data:
                if item.get("fileExtension", "").lower() not in {"zip", "txt", "pdf"}:
                    continue
                key = item.get("s3Key", "")
                if not key.startswith("16920958/SFH00000/"):
                    continue
                date = ""
                stamp = re.search(r"(\d{8})\d{6}", key)
                if stamp:
                    try:
                        date = (
                            datetime.strptime(stamp.group(1), "%Y%m%d")
                            .date()
                            .isoformat()
                        )
                    except ValueError:
                        pass
                reports.append(
                    {
                        "record_id": "nga:catalog:" + str(item["id"]),
                        "source": kind,
                        "title": item.get("displayName", ""),
                        "published_on": date,
                        "catalog_modified_at": item.get("lastModified", ""),
                        "source_url": DOWNLOAD
                        + "?"
                        + urlencode({"key": key, "type": "view"}),
                        "file_type": item["fileExtension"],
                        "retrieved_at": now,
                        "archive_status": "discontinued_2024_06_30"
                        if kind == "ASAM"
                        else "historical_report",
                        "market_impact": "not_established",
                    }
                )
        archive = next(
            (
                i
                for i in catalogs["ASAM"]
                if i.get("fileExtension") == "zip"
                and "shp" in i.get("filenameBase", "").lower()
            ),
            None,
        )
        if not archive:
            raise ValueError("No official ASAM shapefile download")
        response, sha = retrieve(
            DOWNLOAD, {"key": archive["s3Key"], "type": "download"}
        )
        # Reuse only when both archive and local geography are unchanged.
        old = previous.get("coverage", {}).get("security", {})
        geo_sha = hashlib.sha256(
            json.dumps(regions, sort_keys=True).encode()
        ).hexdigest()
        if old.get("archive_sha256") == sha and old.get("geography_sha256") == geo_sha:
            total = old.get("global_archive_records", 0)
        else:
            incident_rows, total = parse_archive(
                response.content, regions, response.url, now
            )
        report_rows = reports
        return (
            incident_rows,
            report_rows,
            {
                "status": "ok",
                "verified_at": now,
                "asam_status": "discontinued",
                "asam_cutoff": ASAM_CUTOFF,
                "global_archive_records": total,
                "relevant_historical_incidents": len(incident_rows),
                "archive_sha256": sha,
                "geography_sha256": geo_sha,
                "latest_oni_report": max(
                    (r["published_on"] for r in reports if r["source"] == "ONI"),
                    default="",
                ),
                "source_url": "https://msi.nga.mil/Piracy",
                "receipts": receipts,
                "retirement_source": "https://msi.nga.mil/api/publications/download?key=16920954%2FSFH00000%2FUNTM%2FSpecial_Notice.pdf&type=view",
            },
        )
    except Exception as error:
        return (
            incident_rows,
            report_rows,
            {
                "status": "failed",
                "verified_at": now,
                "detail": str(error),
                "asam_status": "discontinued",
                "asam_cutoff": ASAM_CUTOFF,
                "retained_previous_records": bool(incident_rows or report_rows),
            },
        )

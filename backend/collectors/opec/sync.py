"""Prepare OPEC MOMR charts from locally supplied reports and retained observations."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

from backend.storage.path_io import atomic_write_bytes
from backend.common.file_lock import exclusive
from backend.common.paths import ROOT
from backend.common.redaction import redact_sensitive_text
from backend.collectors.opec.build import METHODOLOGY, build_pages, freshness
from backend.collectors.opec.collector import INDEX, PARSER_VERSION, official, parse_pdf
from backend.collectors.opec.publication import publication_evidence, current_reports
from backend.collectors.opec.schedule import missing_vintages

USE_BASIS = "personal_noncommercial_not_shared"


def encoded(obj):
    return json.dumps(
        obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def atomic(path, content):
    atomic_write_bytes(path, content)


def immutable(path, content):
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError(f"Immutable evidence mismatch: {path.name}")
    else:
        atomic(path, content)


def read(path, fallback):
    return json.loads(path.read_text()) if path.exists() else fallback


def digest(content):
    return hashlib.sha256(content).hexdigest()


def target_rows(config):
    result = []
    for announcement in config["target_announcements"]:
        for country, value in announcement["values"].items():
            row = {
                k: v for k, v in announcement.items() if k not in {"values", "changes"}
            }
            row["change"] = announcement.get("changes", {}).get(
                country, announcement.get("change")
            )
            for key in ["announced", "effective_from", "effective_to"]:
                datetime.strptime(row[key], "%Y-%m-%d")
            if row["effective_from"] > row["effective_to"] or row["kind"] not in {
                "formal_ceiling",
                "net_required",
                "exemption",
            }:
                raise ValueError("Invalid target interval or kind")
            official(row["source"])
            official(row["attachment"])
            if value is not None and (
                not isinstance(value, (int, float)) or not 0 < value < 20000
            ):
                raise ValueError("Invalid target value")
            result.append(
                {
                    **row,
                    "country": country,
                    "value": value,
                    "unit": "tb/d",
                    "exemption_status": "exempt"
                    if row["kind"] == "exemption"
                    else "not_verified",
                }
            )
    return result


def load_releases(root, manifest):
    releases = []
    for row in manifest["releases"]:
        files = [("file", "data/clean/opec", "normalized_sha256")]
        if "raw" in row:
            files.append(("raw", "data/raw/opec", "sha256"))
        if any(Path(row[field]).name != row[field] for field, _, _ in files):
            raise ValueError("Unsafe OPEC manifest path")
        for field, folder, checksum in files:
            checked = (root / folder / row[field]).read_bytes()
            if digest(checked) != row[checksum]:
                raise ValueError("OPEC archive checksum failed")
            if field == "file":
                content = checked
        release = json.loads(content)
        if (
            release["vintage"] != row["vintage"]
            or release["sha256"] != row["sha256"]
            or release["parser_version"] != PARSER_VERSION
        ):
            raise ValueError(
                "OPEC archive metadata/parser changed; explicit migration required"
            )
        releases.append(release)
    return releases


def commit_report(
    root,
    manifest,
    manifest_path,
    releases,
    vintage,
    content,
    url,
    timestamp,
    extra=None,
):
    """Commit normalized observations without making a second copy of the input PDF."""
    sha = digest(content)
    existing = [r for r in releases if r["vintage"] == vintage]
    # A manual re-upload alone does not establish a publisher reinstatement.
    current, _ = current_reports(existing)
    if any(r["sha256"] == sha for r in existing) and (
        current.get(vintage, {}).get("sha256") == sha
        or not (extra or {}).get("reinstated")
    ):
        return "duplicate"
    release = {
        **parse_pdf(content, vintage),
        "sha256": sha,
        "url": url,
        "fetched_at": timestamp,
        "use_basis": USE_BASIS,
        **(extra or {}),
    }
    body = encoded(release)
    filename = f"{vintage}-{digest(body)}.json"
    immutable(root / "data/clean/opec" / filename, body)
    manifest["releases"].append(
        {
            "vintage": vintage,
            "file": filename,
            "sha256": sha,
            "normalized_sha256": digest(body),
        }
    )
    releases.append(release)
    atomic(manifest_path, encoded(manifest))
    return "added"


def published_targets(root):
    """The target list currently published in the index (offline ingestion keeps it unchanged).

    manifest['targets'] only lists each distinct target file once, so its order is not a history."""
    index = read(root / "data/derived/opec/index.json", {})
    return index.get("targets") if isinstance(index.get("targets"), list) else None


def publish_page(output, page):
    body = encoded(page)
    sha = digest(body)
    name = f"{page['vintage']}-{sha}.json"
    immutable(output / name, body)
    return dict(
        vintage=page["vintage"], file=name, sha256=sha, released=page["released"]
    )


def sync(root=ROOT, *, now=None, local_reports=(), refresh_targets=False):
    """Build pages from retained observations and optional operator-supplied PDFs."""
    config = read(root / "config/opec_sources.json", {})
    now = now or datetime.now(timezone.utc)
    timestamp = now.isoformat()
    output = root / "data/derived/opec"
    manifest_path = root / "data/clean/opec/manifest.json"
    manifest = read(manifest_path, {"releases": [], "appendices": [], "targets": []})
    releases = load_releases(root, manifest)
    for item in local_reports:
        print(f"OPEC local report: {item['vintage']}", flush=True)
        commit_report(
            root,
            manifest,
            manifest_path,
            releases,
            item["vintage"],
            item["content"],
            official(item["url"]),
            timestamp,
            item.get("extra"),
        )
    targets = published_targets(root)
    if refresh_targets:
        announcements = read(root / "config/opec_targets.json", None)
        if not announcements:
            raise ValueError("No reviewed target announcements configured")
        for announcement in announcements:
            sha = announcement["attachment_sha256"]
            if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                raise ValueError("Invalid reviewed OPEC target attachment digest")
            path = root / "data/raw/opec" / f"target-{sha}.png"
            if digest(path.read_bytes()) != sha:
                raise ValueError("Reviewed OPEC target attachment checksum failed")
        targets = target_rows({"target_announcements": announcements})
    if targets is None and manifest["targets"]:
        name = manifest["targets"][-1]
        if Path(name).name != name:
            raise ValueError("Unsafe OPEC target path")
        targets = read(root / "data/clean/opec" / name, None)
    if targets is None:
        targets = []
    body = encoded(targets)
    name = f"targets-{digest(body)}.json"
    immutable(root / "data/clean/opec" / name, body)
    if name not in manifest["targets"]:
        manifest["targets"].append(name)
    atomic(manifest_path, encoded(manifest))
    latest_versions, conflicts = current_reports(releases)
    pages = build_pages(list(latest_versions.values()), targets)
    items = [publish_page(output, page) for page in pages.values()]
    editions = []
    for release, archived in zip(releases, manifest["releases"], strict=True):
        page = build_pages([release], targets)[release["vintage"]]
        page["publication"] = publication_evidence(
            release,
            legacy_download="raw" in archived
            and release.get("acquisition") != "manual_upload",
        )
        editions.append(
            dict(
                publish_page(output, page),
                source_sha256=release["sha256"],
                publication=page["publication"],
            )
        )
    latest = max(pages.keys() | conflicts.keys(), default=None)
    if latest in conflicts:
        latest = None
    status = "partial" if conflicts else "ok" if pages else "unavailable"
    health = {
        "poll_status": status,
        "checked_at": timestamp,
        "last_poll_at": None,
        "failures": [
            dict(vintage=m, error=error) for m, error in sorted(conflicts.items())
        ],
        "freshness": freshness(latest),
        "stored_vintages": len(pages),
        "stored_versions": len(releases),
        "use_basis": USE_BASIS,
    }
    index = {
        **health,
        "latest": latest,
        "acquisition_conflicts": conflicts,
        "vintages": items,
        "editions": editions,
        "targets": targets,
        "methodology": METHODOLOGY,
        "source": INDEX,
        "copyright": "Copyright OPEC. All rights reserved.",
        "licensing": "Reports are supplied by the operator. OPEC permits attributed noncommercial use of information under its report notice. Written permission is required for full reproduction or copying. Source and copyright: OPEC.",
        "uncollected_vintages": sorted(
            ({r["vintage"] for r in config.get("bootstrap_reports", [])} - set(pages))
            | set(missing_vintages(pages, now.date()))
        ),
        "coverage": {
            "production_months": sorted(
                {r["period"] for p in pages.values() for r in p["production"]}
            ),
            "forecast_periods": sorted(
                {r["period"] for p in pages.values() for r in p["forecasts"]}
            ),
        },
        "limitations": [
            "Obtain authorized copies and upload them through Data Recovery.",
            "Image target tables require reviewed transcription. New announcements and compensation schedules are not automatically certified.",
            "Missing editions can be imported individually from operator-supplied reports.",
            "Existing archived appendices are retained. PDF forecasts drive normalized calculations.",
        ],
    }
    atomic(root / "state/opec_health.json", encoded(health))
    atomic(output / "index.json", encoded(index))
    print(f"OPEC: {status}; {len(pages)} report vintages")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rebuild", action="store_true", help="Rebuild from the local archive"
    )
    parser.add_argument(
        "--refresh-targets",
        action="store_true",
        help="Use locally verified target attachments",
    )
    args = parser.parse_args()
    lock = ROOT / "state/opec.lock"
    with exclusive(lock):
        try:
            return sync(refresh_targets=args.refresh_targets)
        except Exception as exc:
            print(f"OPEC failed: {redact_sensitive_text(exc)}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Preserve EIA release evidence and atomically publish prepared dashboard data."""

import argparse
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

from backend.collectors.steo.build import (
    build_pages,
    opec_crude_seasonal,
    opec_plus_crude_seasonal,
)
from backend.collectors.steo.collector import (
    PARSER_VERSION,
    discover,
    parse_release,
)
from backend.collectors.steo.market import SOURCES, parse_market
from backend.collectors.steo.publication import (
    ARCHIVE,
    audited_editions,
    current_issue_date,
    evidence_instant,
    publication_evidence,
    verified_editions,
)
from backend.common.file_lock import try_lock
from backend.common.http import get
from backend.common.paths import ROOT
from backend.common.redaction import redact_sensitive_text


PREPARED_VERSION = 4
PUBLICATION_SCHEMA = 3


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(content)
    os.replace(temp, path)


def encoded(value):
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def immutable(path, content):
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError(f"Corrupt STEO immutable file: {path.name}")
    else:
        atomic(path, content)


def validate_scope(start, end):
    for value in [start, end]:
        if value is not None:
            if not re.fullmatch(r"\d{4}-\d{2}", value):
                raise ValueError("STEO dates must have YYYY-MM format")
            datetime.strptime(value, "%Y-%m")
    if start and end and start > end:
        raise ValueError("STEO start must not be after end")


def fetch_evidence(release, raw, prefer_cache):
    if prefer_cache:
        candidates = sorted(
            raw.glob(f"{release['vintage']}-*{Path(release['url']).suffix.lower()}"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in candidates:
            match = re.fullmatch(r"\d{4}-\d{2}-([a-f0-9]{64})\.xlsx?", path.name)
            if match:
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() != match[1]:
                    raise ValueError(f"Corrupt cached STEO workbook: {path.name}")
                # A local file's modification time is not upstream fetch evidence.
                # Interrupted downloads without a receipt have unknown availability.
                return content, None, True
    return (
        get(release["url"], timeout=60, headers={"Cache-Control": "no-cache"}).content,
        now(),
        False,
    )


def _raw_path(raw, row):
    name = row.get(
        "raw_file", f"{row['vintage']}-{row['sha256']}{Path(row['url']).suffix.lower()}"
    )
    if Path(name).name != name:
        raise ValueError("Invalid STEO raw evidence path")
    return raw / name


def _archive_entry(row):
    return dict(
        vintage=row["vintage"],
        url=row["url"],
        archive_listed_date=row.get("archive_listed_date", row.get("released")),
    )


def _source_digests(row):
    return {name.split("-")[2] for name in row["revisions"]}


def _normalized_path(base, row):
    name = row["file"]
    if Path(name).name != name:
        raise ValueError("Invalid STEO normalized evidence path")
    return base / name


def _load_normalized(base, row):
    payload = _normalized_path(base, row).read_bytes()
    if (
        row.get("normalized_sha256")
        and hashlib.sha256(payload).hexdigest() != row["normalized_sha256"]
    ):
        raise ValueError(f"Corrupt STEO normalized evidence: {row['vintage']}")
    normalized = json.loads(payload)
    if normalized["sha256"] != row["sha256"] or normalized["vintage"] != row["vintage"]:
        raise ValueError(f"Inconsistent STEO release metadata: {row['vintage']}")
    return normalized


def _load_release(base, raw, row):
    """Verify against the committed manifest, never a newly computed checksum."""
    evidence = _raw_path(raw, row).read_bytes()
    if hashlib.sha256(evidence).hexdigest() != row["sha256"]:
        raise ValueError(f"Corrupt STEO raw evidence: {row['vintage']}")
    normalized = _load_normalized(base, row)
    if normalized.get("parser_version") == PARSER_VERSION and row.get(
        "normalized_sha256"
    ):
        return normalized, None
    # Retain earlier content-addressed normalizations when migrating parsers.
    migrated = parse_release(evidence, _archive_entry(row))
    migrated["fetched_at_utc"] = normalized.get("fetched_at_utc")
    return migrated, evidence


def _revision_files(row):
    vintage = row["vintage"]
    for name in row["revisions"]:
        match = re.fullmatch(
            rf"{re.escape(vintage)}-([a-f0-9]{{64}})-p\d+-([a-f0-9]{{16}})\.json",
            name,
        )
        if not match:
            raise ValueError(f"Invalid STEO revision reference: {vintage}")
        yield match[1], name, match[2]


def _edition_files(row):
    # Consecutive normalizations of the same workbook are parser migrations.
    # A digest that recurs after a different workbook is a separate edition.
    for digest, files in groupby(
        _revision_files(row), key=lambda revision: revision[0]
    ):
        _, name, checksum = list(files)[-1]
        yield digest, name, checksum


def _pinned_edition(row, name, digest):
    editions = row.get("editions", {})
    pinned = editions.get(name) or editions.get(digest)
    return pinned if pinned and pinned["file"] == name else None


def _retained_editions(base, raw, row, latest):
    """Recover the verified normalization for each active publisher edition."""
    for digest, name, checksum in _edition_files(row):
        if name == row["file"]:
            yield latest
            continue
        pinned = _pinned_edition(row, name, digest)
        if pinned is None:
            # Legacy manifests pinned older normalized files by their filename's
            # digest prefix and the exact source bytes by their full digest.
            body = (base / name).read_bytes()
            if not hashlib.sha256(body).hexdigest().startswith(checksum):
                raise ValueError(f"Corrupt STEO revision evidence: {name}")
            normalized = json.loads(body)
            pinned = {
                **_archive_entry(row),
                **{
                    k: normalized[k]
                    for k in ("url", "archive_listed_date")
                    if k in normalized
                },
                "file": name,
                "sha256": digest,
                "normalized_sha256": hashlib.sha256(body).hexdigest(),
            }
        normalized, _ = _load_release(base, raw, pinned)
        yield normalized


def _published_editions(base, raw, manifest, releases, archive_days):
    for vintage, row in sorted(manifest["releases"].items()):
        latest = releases.get(vintage)
        if latest is None:
            latest = _load_normalized(base, row)
        issue_day = manifest["published_issues"].get(vintage, {}).get("date")
        for ordinal, normalized in enumerate(
            _retained_editions(base, raw, row, latest)
        ):
            archive_day = (
                normalized.get("archive_listed_date")
                or archive_days.get(vintage)
                or _archive_entry(row)["archive_listed_date"]
            )
            # Preserve the edition's own observation clock across refetches,
            # parser upgrades and rebuilds.
            publication = publication_evidence(
                vintage,
                archive_day,
                issue_day,
                normalized.get("fetched_at_utc"),
                revised=ordinal > 0,
            )
            yield {
                **normalized,
                "publication": publication,
                "released": publication["published_date"],
            }


def _available_editions(entries, cutoff, conflicts):
    available, problem = verified_editions(entries, cutoff, conflicts)
    latest = available[-1]["vintage"] if available and not problem else None
    return available, latest


def _store_workbook(raw, release, digest, content):
    stem = f"{release['vintage']}-{digest}"
    path = raw / (stem + Path(release["url"]).suffix.lower())
    # A publisher link can change extension without changing the bytes.
    alternate = path.with_suffix(".xls" if path.suffix == ".xlsx" else ".xlsx")
    if alternate.exists() and not path.exists():
        path = alternate
    immutable(path, content)
    return path.name


def _commit_release(base, manifest, release, raw_name, normalized):
    digest = normalized["sha256"]
    body = encoded(normalized)
    checksum = hashlib.sha256(body).hexdigest()
    clean_name = f"{release['vintage']}-{digest}-p{PARSER_VERSION}-{checksum[:16]}.json"
    immutable(base / clean_name, body)
    old = manifest["releases"].get(release["vintage"], {})
    history = list(dict.fromkeys(old.get("revisions", []) + [clean_name]))
    edition = {
        **release,
        "file": clean_name,
        "raw_file": raw_name,
        "sha256": digest,
        "normalized_sha256": checksum,
    }
    row = {
        **edition,
        "editions": {**old.get("editions", {}), clean_name: edition},
        "revisions": history,
        "first_seen_at": old.get("first_seen_at") or normalized.get("fetched_at_utc"),
        "last_checked_at": (
            old.get("last_checked_at") if old.get("sha256") == digest else None
        )
        or normalized.get("fetched_at_utc"),
        "parser_version": PARSER_VERSION,
    }
    vintage = release["vintage"]
    atomic(
        base / "manifest.json",
        encoded({**manifest, "releases": {**manifest["releases"], vintage: row}}),
    )
    manifest["releases"][vintage] = row


def _market_paths(base, raw, row):
    paths = []
    for directory, key in ((base, "file"), (raw, "raw_file")):
        name = row[key]
        if Path(name).name != name:
            raise ValueError("Invalid STEO market supplement path")
        paths.append(directory / "market" / name)
    return paths


def _validate_wti_market(base, release, supplement):
    """The figure forecast must agree with the base workbook of its vintage."""
    prices = {
        p["period"]: p["value"]
        for p in _load_normalized(base, release)["values"]["wtipuus"]
    }
    if any(
        p["forecast"] is not None
        and (
            p["period"] not in prices or abs(p["forecast"] - prices[p["period"]]) > 1e-6
        )
        for p in supplement["points"]
    ):
        raise ValueError(
            "WTI figure forecast disagrees with the same-vintage base workbook"
        )


def _verify_market(base, raw, records):
    for kind, vintages in records.items():
        for vintage, row in vintages.items():
            clean, evidence = _market_paths(base, raw, row)
            body = clean.read_bytes()
            if (
                hashlib.sha256(body).hexdigest() != row["normalized_sha256"]
                or hashlib.sha256(evidence.read_bytes()).hexdigest() != row["sha256"]
            ):
                raise ValueError(f"Corrupt EIA market supplement: {kind} {vintage}")
            row["market_data_as_of"] = json.loads(body)["market_data_as_of"]


def _market_supplements(base, raw, records, releases, include_market, failures):
    if include_market:
        for kind, url in SOURCES.items():
            try:
                content = get(url, timeout=60).content
                digest = hashlib.sha256(content).hexdigest()
                versions = records.setdefault(kind, {})
                existing = next(
                    (
                        (vintage, row)
                        for vintage, row in versions.items()
                        if row["sha256"] == digest
                    ),
                    None,
                )
                if existing is not None:
                    vintage, row = existing
                    release = releases.get(vintage)
                    if (
                        kind == "wti_market"
                        and release
                        and row.get("checked_base") != release["normalized_sha256"]
                    ):
                        clean, _ = _market_paths(base, raw, row)
                        body = clean.read_bytes()
                        if hashlib.sha256(body).hexdigest() != row["normalized_sha256"]:
                            raise ValueError(
                                f"Corrupt EIA market supplement: {kind} {vintage}"
                            )
                        _validate_wti_market(base, release, json.loads(body))
                        row["checked_base"] = release["normalized_sha256"]
                    row["last_checked_at"] = now()
                    continue
                raw_file = f"{kind}-{digest}.xlsx"
                immutable(raw / "market" / raw_file, content)
                parsed = parse_market(content, kind)
                vintage = parsed["vintage"]
                release = releases.get(vintage)
                checked_base = None
                if kind == "wti_market" and release:
                    _validate_wti_market(base, release, parsed)
                    checked_base = release["normalized_sha256"]
                previous = versions.get(vintage, {})
                parsed["fetched_at_utc"] = now()
                body = encoded(parsed)
                checksum = hashlib.sha256(body).hexdigest()
                filename = f"{vintage}-{kind}-{digest}-{checksum[:16]}.json"
                immutable(base / "market" / filename, body)
                versions[vintage] = {
                    "file": filename,
                    "raw_file": raw_file,
                    "sha256": digest,
                    "normalized_sha256": checksum,
                    "last_checked_at": now(),
                    "market_data_as_of": parsed["market_data_as_of"],
                    "checked_base": checked_base,
                    "revisions": list(
                        dict.fromkeys(previous.get("revisions", []) + [filename])
                    ),
                }
                print(
                    f"STEO {kind}: source vintage {vintage}, market data as of {parsed['market_data_as_of']}",
                    flush=True,
                )
            except Exception as exc:
                failures.append({"vintage": kind, "error": redact_sensitive_text(exc)})
    availability = {}
    references = {}
    for kind, versions in records.items():
        if versions:
            latest = max(versions)
            availability[kind] = {
                "latest_source_vintage": latest,
                "market_data_as_of": versions[latest]["market_data_as_of"],
                "source": SOURCES[kind],
            }
            for vintage, row in versions.items():
                references.setdefault(vintage, {})[kind] = {
                    "file": row["file"],
                    "sha256": row["normalized_sha256"],
                }
    return references, availability


def _issue_path(raw, vintage, issue):
    digest = issue["sha256"]
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError(f"Invalid STEO issue evidence checksum: {vintage}")
    return raw / "publication" / f"{vintage}-{digest}.html"


def _evidence_stamps(base, raw, manifest):
    """Fingerprint previously verified files without reading their content."""
    paths = {}
    for row in manifest["releases"].values():
        paths[_raw_path(raw, row)] = row["sha256"]
        paths[_normalized_path(base, row)] = row.get("normalized_sha256")
        for digest, name, checksum in _edition_files(row):
            if name == row["file"]:
                continue
            pinned = _pinned_edition(row, name, digest)
            if pinned is not None:
                paths[_raw_path(raw, pinned)] = digest
                paths[_normalized_path(base, pinned)] = pinned["normalized_sha256"]
            else:
                paths[base / name] = checksum
                # Legacy revisions discover their original extension from the
                # normalization during checksum verification.
                stem = f"{row['vintage']}-{digest}"
                for suffix in (".xls", ".xlsx"):
                    evidence = raw / (stem + suffix)
                    if evidence.exists():
                        paths[evidence] = digest
    for vintage, issue in manifest["published_issues"].items():
        paths[_issue_path(raw, vintage, issue)] = issue
    for versions in manifest["supplements"].values():
        for row in versions.values():
            clean, evidence = _market_paths(base, raw, row)
            paths[clean] = row["normalized_sha256"]
            paths[evidence] = row["sha256"]
    stamps = {}
    for path, digest in paths.items():
        before = path.stat()
        stamps[str(path)] = [
            digest,
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ]
    return stamps


def _load_releases(base, raw, manifest):
    releases = {}
    for vintage, row in sorted(manifest["releases"].items()):
        normalized, migration = _load_release(base, raw, row)
        if migration is not None:
            _commit_release(
                base,
                manifest,
                _archive_entry(row),
                _raw_path(raw, row).name,
                normalized,
            )
        releases[vintage] = normalized
    return releases


def _verify_issues(raw, published_issues):
    for vintage, issue in published_issues.items():
        evidence = _issue_path(raw, vintage, issue).read_bytes()
        if hashlib.sha256(evidence).hexdigest() != issue["sha256"]:
            raise ValueError(f"Corrupt STEO issue publication evidence: {vintage}")
        if current_issue_date(evidence.decode()) != issue["date"]:
            raise ValueError(f"Inconsistent STEO issue publication evidence: {vintage}")


def _sync_locked(root, start, end, rebuild, refresh, workers, include_market):
    base, raw, output = (
        root / path
        for path in ["data/clean/steo", "data/raw/steo", "data/derived/steo"]
    )
    manifest_path = base / "manifest.json"
    manifest = read_json(manifest_path, {"releases": {}})
    health_path = root / "state/steo_health.json"
    previous_health = read_json(health_path, {})
    failures = (
        [
            failure
            for failure in previous_health.get("failures", [])
            if not failure.get("edition_conflict_at")
        ]
        if rebuild
        else []
    )
    discovered = []
    releases = {}
    published_issues = manifest.setdefault("published_issues", {})
    records = manifest.setdefault("supplements", {})
    editions = manifest["releases"]
    checkpoint_path = root / "state/steo_poll_inputs.json"
    index_path = output / "index.json"
    # Both files are derived. Losing either one just invalidates the reuse path.
    try:
        checkpoint = read_json(checkpoint_path, {})
        old_index = read_json(index_path, {})
    except ValueError:
        checkpoint, old_index = {}, {}
    conflict_history = manifest.get("edition_conflicts", [])
    conflicts = {
        row["vintage"]: row for row in conflict_history if not row.get("resolved_at")
    }
    stamps = _evidence_stamps(base, raw, manifest)
    verified = (
        not (rebuild or refresh)
        and checkpoint.get("parser_version") == PARSER_VERSION
        and checkpoint.get("evidence") == stamps
        and all(
            "market_data_as_of" in row
            for versions in records.values()
            for row in versions.values()
        )
    )
    if not verified:
        # Verify the committed evidence before downloads can encounter its paths.
        releases = _load_releases(base, raw, manifest)
        _verify_market(base, raw, records)
        _verify_issues(raw, published_issues)
    if not rebuild:
        try:
            response = get(ARCHIVE, timeout=60)
            discovered = discover(response.text)
            issue_day = current_issue_date(response.text)
            archive_page = response.text.encode()
            if issue_day and issue_day[:7] == discovered[-1]["vintage"]:
                vintage = issue_day[:7]
                if published_issues.get(vintage, {}).get("date") != issue_day:
                    digest = hashlib.sha256(archive_page).hexdigest()
                    immutable(
                        raw / "publication" / f"{vintage}-{digest}.html", archive_page
                    )
                    published_issues[vintage] = dict(date=issue_day, sha256=digest)
            atomic(raw / "archive_latest.html", archive_page)
        except Exception as exc:
            failures.append(
                {"vintage": "discovery", "error": redact_sensitive_text(exc)}
            )
        if discovered:
            selected = [
                r
                for r in discovered
                if (not start or r["vintage"] >= start)
                and (not end or r["vintage"] <= end)
            ]
            if not selected:
                failures.append(
                    {
                        "vintage": "scope",
                        "error": "No published STEO releases match the requested range",
                    }
                )
            recent = {r["vintage"] for r in discovered[-2:]}
            pending = [
                r
                for r in selected
                if refresh or r["vintage"] not in editions or r["vintage"] in recent
            ]
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        fetch_evidence,
                        r,
                        raw,
                        not refresh
                        and r["vintage"] not in recent
                        and r["vintage"] not in editions,
                    ): r
                    for r in pending
                }
                for future in as_completed(futures):
                    release = futures[future]
                    vintage = release["vintage"]
                    existing = editions.get(vintage)
                    conflicting = False
                    conflict = conflicts.get(vintage)
                    try:
                        content, fetched_at, from_cache = future.result()
                        digest = hashlib.sha256(content).hexdigest()
                        conflicting = (
                            existing is not None
                            and not from_cache
                            and digest != existing["sha256"]
                        )
                        raw_name = _store_workbook(raw, release, digest, content)
                        if existing is not None:
                            # Only a verified publisher response can replace or
                            # confirm a previously committed edition.
                            if from_cache:
                                continue
                            receipt = evidence_instant(fetched_at)
                            previous = evidence_instant(existing.get("last_checked_at"))
                            conflict_at = evidence_instant(
                                conflict["edition_conflict_at"] if conflict else None
                            )
                            if (
                                not receipt
                                or (conflict_at and receipt <= conflict_at)
                                or (
                                    previous
                                    and (
                                        receipt < previous
                                        or (conflicting and receipt == previous)
                                    )
                                )
                            ):
                                raise ValueError("Workbook receipt cannot be ordered")
                            if not conflicting:
                                existing["last_checked_at"] = fetched_at
                                if conflict:
                                    conflict["resolved_at"] = fetched_at
                                    del conflicts[vintage]
                                continue
                        try:
                            normalized = parse_release(
                                content, {**release, "fetched_at_utc": fetched_at}
                            )
                        except Exception:
                            if not from_cache:
                                raise
                            # An interrupted attempt may have cached a transient
                            # response. Retain the bytes and retry the publisher.
                            content, fetched_at, _ = fetch_evidence(release, raw, False)
                            digest = hashlib.sha256(content).hexdigest()
                            raw_name = _store_workbook(raw, release, digest, content)
                            normalized = parse_release(
                                content, {**release, "fetched_at_utc": fetched_at}
                            )
                        _commit_release(base, manifest, release, raw_name, normalized)
                        if conflict:
                            conflict["resolved_at"] = fetched_at
                            del conflicts[vintage]
                        releases[vintage] = normalized
                        print(
                            f"STEO {vintage}: {len(normalized['series'])} series",
                            flush=True,
                        )
                    except Exception as exc:
                        error = redact_sensitive_text(exc)
                        if conflicting and not conflict:
                            observed = evidence_instant(fetched_at) or datetime.now(
                                timezone.utc
                            )
                            previous = evidence_instant(existing.get("last_checked_at"))
                            conflict = {
                                "vintage": vintage,
                                "error": f"Active STEO edition is ambiguous: {error}",
                                "edition_conflict_at": max(
                                    observed, previous or observed
                                ).isoformat(),
                            }
                            conflicts[vintage] = conflict
                            conflict_history.append(conflict)
                            manifest["edition_conflicts"] = conflict_history
                        elif not conflicting:
                            failures.append({"vintage": vintage, "error": error})
                        print(f"STEO {vintage}: FAILED {error}", flush=True)
    failures.extend(conflicts.values())
    if not discovered and (raw / "archive_latest.html").exists():
        try:
            discovered = discover((raw / "archive_latest.html").read_text())
        except (ValueError, UnicodeError):
            pass
    archive_days = {row["vintage"]: row["archive_listed_date"] for row in discovered}
    market, market_availability = _market_supplements(
        base, raw, records, editions, include_market and not rebuild, failures
    )
    if not rebuild and (editions or records or published_issues):
        atomic(manifest_path, encoded(manifest))
    timestamp = now()
    cutoff = datetime.fromisoformat(timestamp)
    build_inputs = {
        "version": PREPARED_VERSION,
        "publication_schema": PUBLICATION_SCHEMA,
        "releases": [
            [
                vintage,
                _archive_entry(row),
                archive_days.get(vintage),
                row["file"],
                row.get("normalized_sha256"),
                row["revisions"],
                row.get("editions"),
            ]
            for vintage, row in sorted(editions.items())
        ],
        "published_issues": published_issues,
        "audited_editions": audited_editions(),
    }
    # The checkpoint is written after the index; an interrupted publication
    # will rebuild from the retained editions on the next poll.
    old_entries = old_index.get("editions", [])
    old_selected, old_latest = _available_editions(
        old_entries, cutoff, conflict_history
    )
    rebuild_pages = (
        not verified
        or checkpoint.get("build_inputs") != build_inputs
        or checkpoint.get("index_updated_at") != old_index.get("updated_at")
        or not all((output / row["file"]).is_file() for row in old_entries)
        or old_selected != old_index.get("vintages")
        or old_latest != old_index.get("latest")
    )
    health = {
        **previous_health,
        "failures": failures,
        "stored_vintages": len(editions),
        "discovered_count": len(discovered),
        "poll_status": "failed" if not editions else "partial" if failures else "ok",
    }
    if not rebuild:
        health["last_poll_at"] = timestamp
        if not failures:
            health["last_successful_poll_at"] = timestamp
    if editions:
        index = {
            **{
                key: value
                for key, value in old_index.items()
                if key
                not in (
                    "last_poll_at",
                    "last_successful_poll_at",
                    "latest_source_checked_at",
                )
            },
            "failures": failures,
            "edition_conflicts": conflict_history,
            "market_availability": market_availability,
            "market_supplements": market,
            "discovered_count": len(discovered),
            "uncollected_vintages": [
                r["vintage"] for r in discovered if r["vintage"] not in editions
            ],
            "publication_schema": PUBLICATION_SCHEMA,
            "prepared_version": PREPARED_VERSION,
        }
        health["latest_source_checked_at"] = editions[max(editions)].get(
            "last_checked_at"
        )
        if rebuild_pages:
            from backend.analytics.inventory_intel.global_stocks import prepare_release

            # One source correction can affect comparisons in older vintages.
            prepared = list(
                _published_editions(base, raw, manifest, releases, archive_days)
            )
            available, latest = _available_editions(prepared, cutoff, conflict_history)
            entries = []
            for page in build_pages(prepared, all_editions=True):
                vintage = page["vintage"]
                body = encoded(page)
                checksum = hashlib.sha256(body).hexdigest()
                filename = f"{vintage}-{checksum[:20]}.json"
                immutable(output / filename, body)
                row = editions[vintage]
                entry = {
                    "vintage": vintage,
                    "file": filename,
                    "released": page["released"],
                    "publication": page["publication"],
                    "series_count": len(page["series"]),
                    "sha256": checksum,
                    "source_sha256": page["sha256"],
                    "source_revision_count": len(_source_digests(row)),
                    "normalization_count": len(row["revisions"]),
                    "global_balance_available": bool(page["curves"].get("balance")),
                }
                # Build the extraction before publishing the index that references this page.
                prepare_release(root, entry, page)
                entries.append(entry)
            index.update(
                latest=latest,
                opec_crude_seasonal=opec_crude_seasonal(available),
                opec_plus_crude_seasonal=opec_plus_crude_seasonal(available),
                editions=entries,
                vintages=verified_editions(entries, cutoff, conflict_history)[0],
            )
            health["last_build_at"] = timestamp
        if rebuild_pages or index != old_index:
            index["updated_at"] = timestamp
            atomic(index_path, encoded(index))
        next_checkpoint = {
            "parser_version": PARSER_VERSION,
            "evidence": _evidence_stamps(base, raw, manifest),
            "build_inputs": build_inputs,
            "index_updated_at": index["updated_at"],
        }
        if checkpoint != next_checkpoint:
            atomic(checkpoint_path, encoded(next_checkpoint))
    atomic(health_path, encoded(health))
    print(
        f"STEO: {len(editions)} stored vintages; {len(discovered)} discovered archive workbooks; {len(failures)} failures. Prepared data: {output}",
        flush=True,
    )
    if failures:
        first = failures[0]
        print(f"STEO failed: {first['vintage']}: {first['error']}", flush=True)
    return 1 if failures or not editions else 0


def sync(
    root=ROOT,
    start=None,
    end=None,
    backfill=False,
    rebuild=False,
    refresh=False,
    workers=4,
    include_market=True,
):
    # backfill is retained as an explicit CLI alias. Normal operation also fills
    # archive gaps, including after an outage longer than the old 24-release window.
    validate_scope(start, end)
    if not 1 <= workers <= 8:
        raise ValueError("STEO workers must be between 1 and 8")
    base = root / "data/clean/steo"
    with try_lock(base / ".lock", blocking=False) as acquired:
        if not acquired:
            raise BlockingIOError("Another STEO sync holds the publication lock")
        try:
            return _sync_locked(
                root, start, end, rebuild, refresh, workers, include_market
            )
        except Exception as exc:
            path = root / "state/steo_health.json"
            health = read_json(path, {})
            health.update(
                poll_status="failed",
                last_failure_at=now(),
                failures=[
                    {"vintage": "generation", "error": redact_sensitive_text(exc)}
                ],
            )
            atomic(path, encoded(health))
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Fill all archive gaps (also done during normal synchronization)",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Recheck all selected source workbooks, including already stored old releases",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild from verified local evidence without network; retains collection failure status",
    )
    parser.add_argument("--start", default=os.getenv("STEO_START"))
    parser.add_argument("--end", default=os.getenv("STEO_END"))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--skip-market",
        action="store_true",
        help="Skip polling the separately dated WTI market supplements",
    )
    args = parser.parse_args()
    raise SystemExit(
        sync(
            start=args.start,
            end=args.end,
            backfill=args.backfill,
            rebuild=args.rebuild,
            refresh=args.refresh,
            workers=args.workers,
            include_market=not args.skip_market,
        )
    )


if __name__ == "__main__":
    main()

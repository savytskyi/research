"""Official annual physical-flow archives (2016–2020), never inferred flows.

Schema verified against archive_type=16, downloaded 2026-10-10. Archive rows
carry operator/point EICs, explicit offset timestamps, and native units.
"""

import csv
import hashlib
import io
import json
from datetime import datetime, date, timedelta
import re
from backend.collectors.entsog.adapter import normalize
from backend.markets.energy.models import digest
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import utc_now

PARSER_VERSION = 2


def archive_records(content, config, registry, source_url, sha):
    eics = {}
    rows_by_identity = {
        (r["operatorKey"], r["pointKey"], r["directionKey"]): r for r in registry
    }
    for p in config["points"]:
        r = rows_by_identity.get((p["operator_id"], p["point_key"], p["direction"]), {})
        key = (
            p.get("operator_eic") or r.get("tsoEicCode"),
            p.get("point_eic") or r.get("tsoItemIdentifier"),
            p["direction"],
        )
        if not all(key) or "?" in key:
            continue
        eics.setdefault(key, []).append(p)
    encoding = "utf-8-sig"
    try:
        text = content.decode(encoding)
    except UnicodeDecodeError:
        # Some official files contain non-UTF8 labels despite their HTTP charset.
        # Latin-1 preserves every byte; matching uses ASCII EICs, never labels.
        encoding = "latin-1 byte-preserving fallback; source encoding unverified"
        text = content.removeprefix(b"\xef\xbb\xbf").decode("latin-1")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    canonical = lambda s: s.strip().lower().replace("_", " ")
    required = {
        "operator eic",
        "point eic",
        "direction",
        "indicator",
        "period from",
        "period to",
        "value",
        "unit",
    }
    if not required <= {canonical(s) for s in reader.fieldnames or []}:
        raise ValueError("Unsupported official archive schema; file not checkpointed")
    selected, evidence, unmatched, ambiguous, non_daily = [], {}, 0, 0, 0
    ambiguous_timestamps, ambiguous_values, invalid_dates = 0, 0, 0
    for line, original in enumerate(reader, 2):
        r = {canonical(k): v for k, v in original.items() if k}
        if (r.get("indicator") or "").replace(" ", "") != "PhysicalFlow":
            continue
        matches = eics.get((r["operator eic"], r["point eic"], r["direction"]), [])
        if not matches:
            unmatched += 1
            continue
        day = r["period from"][:10]
        matches = [
            p
            for p in matches
            if (not p.get("valid_from") or p["valid_from"] <= day)
            and (not p.get("valid_to") or day <= p["valid_to"])
        ]
        if len(matches) != 1:
            ambiguous += 1
            continue
        try:
            left, right = (
                datetime.fromisoformat(r["period from"]),
                datetime.fromisoformat(r["period to"]),
            )
        except (TypeError, ValueError):
            invalid_dates += 1
            continue
        unknown_timezone = left.tzinfo is None or right.tzinfo is None
        if unknown_timezone:
            ambiguous_timestamps += 1
        invalid_number = False
        try:
            if r["value"] not in ("", "NULL"):
                float(r["value"])
        except (TypeError, ValueError):
            ambiguous_values += 1
            invalid_number = True
        if unknown_timezone or invalid_number:
            continue
        duration = (right - left).total_seconds() / 3600
        if not 23 <= duration <= 25:
            non_daily += 1
            continue
        p = matches[0]
        raw = r["value"]

        def timestamp(s):
            return datetime.fromisoformat(s).isoformat()

        evidence[f"{sha}:{line}"] = dict(
            archive_period_from=r["period from"],
            archive_period_to=r["period to"],
            archive_operator_eic=r["operator eic"],
            archive_point_eic=r["point eic"],
            archive_remarks={k: v for k, v in r.items() if k and k.startswith("rmk")},
        )
        selected.append(
            dict(
                id=f"{sha}:{line}",
                operatorKey=p["operator_id"],
                pointKey=p["point_key"],
                directionKey=p["direction"],
                indicator="Physical Flow",
                periodType="day",
                periodFrom=timestamp(r["period from"]),
                periodTo=timestamp(r["period to"]),
                value=None if raw in ("", "NULL") else raw,
                unit=r["unit"],
            )
        )
    records = normalize(
        selected,
        config["points"],
        config["start_date"],
        max((r["periodFrom"][:10] for r in selected), default=config["start_date"]),
    )
    for r in records:
        r.update(
            **evidence[r["source_id"]],
            archive_sha256=sha,
            source_url=source_url,
            source_kind="official_annual_archive",
        )
    return records, dict(
        matched_records=len(records),
        unmatched_rows=unmatched,
        ambiguous_rows=ambiguous,
        non_daily_rows=non_daily,
        ambiguous_timestamp_rows=ambiguous_timestamps,
        ambiguous_numeric_rows=ambiguous_values,
        invalid_date_rows=invalid_dates,
        encoding=encoding,
    )


def ingest_archives(
    root, snapshot, registry, client, commit, *, files_per_sync=1, full=False
):
    payload, entries = client.archive_catalog()
    catalogue = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    catalogue_sha = hashlib.sha256(catalogue).hexdigest()
    atomic_write_bytes(root / "data/raw/entsog" / f"{catalogue_sha}.json", catalogue)
    config = snapshot["config"]
    mapping_hash = digest(
        dict(
            points=config["points"],
            start_date=config["start_date"],
            parser_version=PARSER_VERSION,
        )
    )
    processed = 0
    checkpoints = snapshot.setdefault("archive_files", {})
    for a in entries:
        links = (
            sorted(
                a["links"],
                key=lambda link: checkpoints.get(f"{a['id']}/{link}", {}).get(
                    "checked_at", ""
                ),
            )
            if full
            else sorted(a["links"], reverse=True)
        )
        for link in links:
            year = re.search(r"CalendarYear(\d{4})", link)
            if (
                not year
                or not max(2016, config.get("archive_min_year", 2016))
                <= int(year[1])
                < date.today().year
                or "PhysicalFlow" not in link
            ):
                continue
            key = f"{a['id']}/{link}"
            stamp = a.get("creationDate")
            previous = checkpoints.get(key, {})
            cutoff = (
                date.today()
                - timedelta(days=config.get("historical_revision_days", 180))
            ).isoformat()
            downloaded_at = previous.get(
                "downloaded_at", previous.get("checked_at", "")
            )
            fresh_download = (
                previous.get("catalogue_vintage") == stamp
                and downloaded_at[:10] >= cutoff
            )
            if (
                not full
                and previous.get("mapping_hash") == mapping_hash
                and previous.get("catalogue_vintage") == stamp
                and fresh_download
            ):
                continue
            if processed >= files_per_sync:
                return
            cached = root / "data/raw/entsog" / f"{previous.get('raw_sha256', '')}.csv"
            raw = (
                cached.read_bytes()
                if not full and fresh_download and cached.exists()
                else None
            )
            if raw is not None and hashlib.sha256(raw).hexdigest() == previous.get(
                "raw_sha256"
            ):
                url = previous["source_url"]
            else:
                raw, url = client.archive_download(a, link)
                downloaded_at = utc_now()
            sha = hashlib.sha256(raw).hexdigest()
            # Bytes are retained even if mapping or normalization fails.
            atomic_write_bytes(root / "data/raw/entsog" / f"{sha}.csv", raw)
            try:
                records, diagnostics = archive_records(raw, config, registry, url, sha)
            except ValueError as exc:
                records, diagnostics = [], dict(parser_error=str(exc))
            if not records:
                checkpoints[key] = dict(
                    checked_at=utc_now(),
                    downloaded_at=downloaded_at,
                    status="quarantined",
                    raw_sha256=sha,
                    source_url=url,
                    mapping_hash=mapping_hash,
                    catalogue_vintage=stamp,
                    catalogue_sha256=catalogue_sha,
                    reason="No unambiguous daily observations; raw file retained, no history window marked complete.",
                    **diagnostics,
                )
                commit()
                processed += 1
                continue
            old = {
                (r["point"], r["indicator"], r["day"]): r for r in snapshot["records"]
            }
            for r in records:
                k = r["point"], r["indicator"], r["day"]
                if (
                    k not in old
                    or old[k].get("source_kind") == "official_annual_archive"
                ):
                    old[k] = r
            snapshot["records"] = sorted(
                old.values(), key=lambda r: (r["point"], r["indicator"], r["day"])
            )
            start, end = min(r["day"] for r in records), max(r["day"] for r in records)
            # Archive coverage reflects file geography + explicit matching, not live API checkpoints.
            snapshot["windows"]["archive:" + key] = dict(
                start=start,
                end=end,
                components=sorted({r["point"] for r in records}),
                raw_sha256=sha,
                raw_extension="csv",
                checked_at=utc_now(),
                source_url=url,
            )
            checkpoints[key] = dict(
                checked_at=utc_now(),
                downloaded_at=downloaded_at,
                status="ingested",
                raw_sha256=sha,
                source_url=url,
                mapping_hash=mapping_hash,
                catalogue_vintage=stamp,
                catalogue_sha256=catalogue_sha,
                **diagnostics,
            )
            commit()
            processed += 1

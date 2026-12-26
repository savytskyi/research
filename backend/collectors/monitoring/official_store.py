"""Immutable raw evidence and atomically committed, validated source generations."""

from datetime import datetime
import hashlib
import json
import uuid

import pandas as pd

from backend.collectors.monitoring.official_rules import VERSION, classify
from backend.collectors.monitoring.notice_rules import (
    SOURCES as NOTICE_SOURCES,
    VERSION as NOTICE_VERSION,
)

from backend.collectors.monitoring.official_sources import official_url
from backend.collectors.monitoring.schemas import (
    SCHEMAS,
    OFFICIAL_SCHEMA_VERSION,
)
from backend.storage.path_io import data_digest, read_dataset_csv
from backend.storage.path_io import atomic_write_bytes, atomic_write_csv
from backend.common.common import atomic_write_json
from backend.common.file_lock import locked


def classifier_version(source):
    return NOTICE_VERSION if source in NOTICE_SOURCES else VERSION


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def archive(root, source, response, retrieved_at):
    content_hash = digest(response.content)
    relative = f"data/raw/{source}/payloads/{content_hash}.bin"
    path = root / relative
    if not path.exists():
        atomic_write_bytes(path, response.content)
    return {
        "source_url": official_url(response.url, source),
        "retrieved_at": retrieved_at,
        "raw_path": relative,
        "raw_sha256": content_hash,
        "http_status": response.status_code,
        "content_type": response.headers.get("Content-Type", ""),
        "etag": response.headers.get("ETag", ""),
        "last_modified": response.headers.get("Last-Modified", ""),
    }


def read_snapshot(root, source):
    base = root / "data/clean" / source
    manifest = read_json(base / "current.json")
    if manifest is None:
        return {"articles": [], "official_events": [], "claims": []}
    out = {}
    for dataset in ("articles", "official_events", "claims"):
        path = root / manifest["files"][dataset]["path"]
        if not path.resolve().is_relative_to((base / "versions").resolve()):
            raise ValueError("Unsafe snapshot path")
        if data_digest(path) != manifest["files"][dataset]["sha256"]:
            raise ValueError("Committed snapshot checksum mismatch")
        out[dataset] = (
            read_json(path)
            if dataset == "articles"
            else read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict(
                "records"
            )
        )
    return out


SEMANTIC_FIELDS = (
    "source_url",
    "source_record_id",
    "title",
    "description",
    "published_at",
    "publication_date",
    "text",
)


def native_identity(article):
    return article["source_record_id"] or article["source_url"]


def stable_record_id(source, article):
    return source + ":" + digest(["native", native_identity(article)])


def publication_event_type(source, version, tags):
    # Preserve previously published source contracts when replaying older rules.
    if source not in NOTICE_SOURCES or version in (
        "official-disruption-notices-v1",
        "official-disruption-notices-v2",
    ):
        return "official_announcement"
    categories = sorted(
        {
            rule.split(":", 1)[1]
            for tag in tags
            for rule in tag["rules"]
            if rule.startswith("event:")
        }
    )
    return (
        categories[0]
        if len(categories) == 1
        else "multi_topic_notice"
        if categories
        else "infrastructure_notice"
    )


def normalize(source, article, metadata, previous=None):
    """One immutable article revision, zero or more topic-tagged claim excerpts."""
    previous = previous or {}
    record_id = previous.get("record_id") or stable_record_id(source, article)
    content_hash = digest(article)
    revision_id = (
        record_id
        + ":"
        + digest(
            [previous.get("revision_id", ""), content_hash, classifier_version(source)]
        )
    )
    captured = metadata["retrieved_at"]
    pub = article["published_at"]
    date = article["publication_date"]
    common = {
        "schema_version": str(OFFICIAL_SCHEMA_VERSION),
        "record_id": record_id,
        "revision_id": revision_id,
        "supersedes_revision_id": previous.get("revision_id", ""),
        "observation_date": date,
        "observed_at": pub,
        "observation_end_at": "",
        "time_precision": "instant" if pub else ("day" if date else "unknown"),
        "published_at": pub,
        "downloaded_at": captured,
        "retrieved_at": captured,
        "available_at": captured,
        "availability_quality": "captured",
        "source": source,
        "source_url": article["source_url"],
        "source_record_id": article["source_record_id"],
        "source_class": "official_statement",
        "asset_id": "",
        "region_id": "unspecified",
        "raw_path": metadata["raw_path"],
        "raw_sha256": metadata["raw_sha256"],
        "quality_flag": "unknown",
        "quality_notes": "Attributed official statement, not verified current physical state. "
        "Structured assertions require the versioned full-sentence grammar; other rows are mentions. "
        "Publication timestamp is not proof of this revision's availability.",
        "publication_date": date,
        "classifier_version": classifier_version(source),
        "title": article["title"],
    }
    tagged = classify(
        article["title"] + "\n" + article["text"], version=classifier_version(source)
    )
    rules = sorted({v for c in tagged for v in c["rules"]})
    keywords = sorted({v for c in tagged for v in c["keywords"]})
    event = {
        **common,
        "event_type": publication_event_type(
            source, classifier_version(source), tagged
        ),
        "document_id": article["source_record_id"],
        "matched_rules_json": json.dumps(rules, ensure_ascii=False),
        "matched_keywords_json": json.dumps(keywords, ensure_ascii=False),
        "text_snippet": tagged[0]["claim_text"][:1000] if tagged else "",
    }
    claims = []
    for c in tagged:
        cid = (
            record_id
            + ":claim:"
            + digest([c["claim_type"], c["asset_id"], c["region_id"], c["claim_text"]])
        )
        claims.append(
            {
                **common,
                "record_id": cid,
                "revision_id": revision_id + ":" + digest(cid),
                "supersedes_revision_id": "",
                "publication_revision_id": revision_id,
                "observation_date": "",
                "observed_at": "",
                "time_precision": "unknown",
                "asset_id": c["asset_id"],
                "region_id": c["region_id"],
                "claim_type": c["claim_type"],
                "claim_text": c["claim_text"],
                "claimed_status": c["claimed_status"],
                "value": c.get("value", ""),
                "unit": c.get("unit", ""),
                "effective_from": c.get("effective_from", ""),
                "effective_until": c.get("effective_until", ""),
                "matched_rules_json": json.dumps(c["rules"], ensure_ascii=False),
                "matched_keywords_json": json.dumps(c["keywords"], ensure_ascii=False),
            }
        )
    if tagged:
        assets = {c["asset_id"] for c in tagged if c["asset_id"]}
        regions = {c["region_id"] for c in tagged}
        event["asset_id"] = next(iter(assets)) if len(assets) == 1 else ""
        event["region_id"] = next(iter(regions)) if len(regions) == 1 else "unspecified"
    aliases = sorted(
        set(
            previous.get("url_aliases", [])
            + [
                previous.get("source_url", article["source_url"]),
                article["source_url"],
                metadata["source_url"],
                metadata.get("requested_url", article["source_url"]),
            ]
        )
    )
    article_row = {
        **metadata,
        **article,
        "response_url": metadata["source_url"],
        "url_aliases": aliases,
        "record_id": record_id,
        "revision_id": revision_id,
        "supersedes_revision_id": previous.get("revision_id", ""),
        "content_sha256": content_hash,
        "classifier_version": classifier_version(source),
        "relevant": bool(tagged),
    }
    return article_row, event if tagged else None, claims


def add_articles(snapshot, source, captured_articles):
    out = {name: list(rows) for name, rows in snapshot.items()}
    latest = {a["record_id"]: a for a in snapshot["articles"]}
    by_native = {native_identity(a): a for a in latest.values()}
    latest_claims = {c["record_id"]: c for c in snapshot["claims"]}
    for article, metadata in captured_articles:
        prior = by_native.get(native_identity(article))
        if (
            prior
            and prior["content_sha256"] == digest(article)
            and prior["classifier_version"] == classifier_version(source)
        ):
            continue
        row, event, claims = normalize(source, article, metadata, prior)
        latest[row["record_id"]] = row
        by_native[native_identity(article)] = row
        out["articles"].append(row)
        if event:
            # An irrelevant intervening revision exists only in the article ledger;
            # publication supersedes links always refer to that ledger.
            out["official_events"].append(event)
        for c in claims:
            c["supersedes_revision_id"] = latest_claims.get(c["record_id"], {}).get(
                "revision_id", ""
            )
            latest_claims[c["record_id"]] = c
            out["claims"].append(c)
    return out


def utc_timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset().total_seconds() != 0:
        raise ValueError("Expected a UTC timestamp")
    return dt


def validate_snapshot(root, source, snapshot):
    articles = {a["revision_id"]: a for a in snapshot["articles"]}
    if len(articles) != len(snapshot["articles"]):
        raise ValueError("Duplicate article revisions")
    seen = {}
    hashes = {}
    identity_records = {}
    for a in snapshot["articles"]:
        official_url(a["source_url"], source)
        native = native_identity(a)
        previous_record = identity_records.setdefault(native, a["record_id"])
        if previous_record != a["record_id"]:
            raise ValueError("One native article has multiple logical records")
        if a["record_id"] not in seen and a["record_id"] not in (
            source + ":" + digest(a["source_url"]),
            stable_record_id(source, a),
        ):
            raise ValueError("Invalid article identity")
        for alias in a.get("url_aliases", []):
            official_url(alias, source)
        if not a["title"] or not a["text"] or not a["source_record_id"]:
            raise ValueError("Missing article fields")
        semantic = {k: a[k] for k in SEMANTIC_FIELDS}
        if digest(semantic) != a["content_sha256"]:
            raise ValueError("Article content checksum mismatch")
        prior = a["supersedes_revision_id"]
        if prior != seen.get(a["record_id"], ""):
            raise ValueError("Broken article revision chain")
        expected_revision = (
            a["record_id"]
            + ":"
            + digest([prior, a["content_sha256"], a["classifier_version"]])
        )
        if a["revision_id"] != expected_revision:
            raise ValueError("Invalid article revision identity")
        if prior and utc_timestamp(a["retrieved_at"]) < utc_timestamp(
            articles[prior]["retrieved_at"]
        ):
            raise ValueError("Article captures are out of order")
        seen[a["record_id"]] = a["revision_id"]
        utc_timestamp(a["retrieved_at"])
        raw = (root / a["raw_path"]).resolve()
        if not raw.is_relative_to((root / "data/raw" / source).resolve()):
            raise ValueError("Cross-source raw path")
        if raw not in hashes:
            hashes[raw] = data_digest(raw)
        if hashes[raw] != a["raw_sha256"]:
            raise ValueError("Raw checksum mismatch")
    events = {e["revision_id"]: e for e in snapshot["official_events"]}
    if set(events) != {a["revision_id"] for a in snapshot["articles"] if a["relevant"]}:
        raise ValueError("Relevant article/event coverage mismatch")
    for dataset in ("official_events", "claims"):
        ids = set()
        previous_claims = {}
        for row in snapshot[dataset]:
            if set(row) != set(SCHEMAS[dataset]):
                raise ValueError("Unexpected official schema columns")
            if row["revision_id"] in ids:
                raise ValueError("Duplicate evidence revisions")
            ids.add(row["revision_id"])
            if row["source"] != source or row["source_class"] != "official_statement":
                raise ValueError("Wrong evidence ownership")
            if row["schema_version"] != str(OFFICIAL_SCHEMA_VERSION):
                raise ValueError("Wrong schema version")
            if not row["asset_id"] and not row["region_id"]:
                raise ValueError("Missing geography")
            if dataset == "claims":
                if row["supersedes_revision_id"] != previous_claims.get(
                    row["record_id"], ""
                ):
                    raise ValueError("Broken claim revision chain")
                previous_claims[row["record_id"]] = row["revision_id"]
                if not row["claim_text"] or not row["claim_type"]:
                    raise ValueError("Missing claim text/type")
                if row["observed_at"] or row["observation_date"]:
                    raise ValueError("Publication time is not claim effective time")
            pub_id = (
                row["publication_revision_id"]
                if dataset == "claims"
                else row["revision_id"]
            )
            article = articles.get(pub_id)
            if not article or (dataset == "claims" and pub_id not in events):
                raise ValueError("Missing publication reference")
            for field in (
                "raw_path",
                "raw_sha256",
                "source_url",
                "published_at",
                "publication_date",
                "source_record_id",
                "title",
                "classifier_version",
            ):
                if row[field] != article[field]:
                    raise ValueError("Evidence disagrees with article provenance")
            for field in ("downloaded_at", "available_at", "retrieved_at"):
                utc_timestamp(row[field])
                if row[field] != article["retrieved_at"]:
                    raise ValueError("Captured availability changed")
            if row["published_at"]:
                utc_timestamp(row["published_at"])
            if row["publication_date"]:
                datetime.strptime(row["publication_date"], "%Y-%m-%d")
            if row["availability_quality"] != "captured":
                raise ValueError("Unverified historical availability")
            for field in ("matched_rules_json", "matched_keywords_json"):
                v = json.loads(row[field])
                if (
                    not isinstance(v, list)
                    or not v
                    or not all(isinstance(x, str) for x in v)
                ):
                    raise ValueError("Invalid rule provenance")

    # Reproduce every vintage with its frozen classifier, including empty sets.
    # This detects missing, extra, edited and incorrectly attributed claims.
    claims_by_publication = {}
    for c in snapshot["claims"]:
        claims_by_publication.setdefault(c["publication_revision_id"], []).append(c)
    semantic_claim_fields = (
        "asset_id",
        "region_id",
        "claim_type",
        "claim_text",
        "claimed_status",
        "value",
        "unit",
        "effective_from",
        "effective_until",
    )
    for a in snapshot["articles"]:
        expected = classify(
            a["title"] + "\n" + a["text"], version=a["classifier_version"]
        )
        actual = claims_by_publication.get(a["revision_id"], [])
        if bool(expected) != a["relevant"] or len(expected) != len(actual):
            raise ValueError("Claim completeness mismatch")
        by_id = {c["record_id"]: c for c in actual}
        for tag in expected:
            cid = (
                a["record_id"]
                + ":claim:"
                + digest(
                    [
                        tag["claim_type"],
                        tag["asset_id"],
                        tag["region_id"],
                        tag["claim_text"],
                    ]
                )
            )
            row = by_id.get(cid)
            if row is None or any(
                row[k] != tag.get(k, "") for k in semantic_claim_fields
            ):
                raise ValueError("Claim differs from versioned classification")
            if row["revision_id"] != a["revision_id"] + ":" + digest(cid):
                raise ValueError("Invalid claim revision identity")
            for column, key in (
                ("matched_rules_json", "rules"),
                ("matched_keywords_json", "keywords"),
            ):
                if json.loads(row[column]) != tag[key]:
                    raise ValueError("Claim rule provenance mismatch")
            if (
                row["classifier_version"] != a["classifier_version"]
                or row["title"] != a["title"]
            ):
                raise ValueError("Claim classification vintage mismatch")
        if expected:
            event = events[a["revision_id"]]
            if (
                event["record_id"] != a["record_id"]
                or event["supersedes_revision_id"] != a["supersedes_revision_id"]
            ):
                raise ValueError("Event identity mismatch")
            if event["classifier_version"] != a["classifier_version"]:
                raise ValueError("Event classification vintage mismatch")
            assets = {tag["asset_id"] for tag in expected if tag["asset_id"]}
            regions = {tag["region_id"] for tag in expected}
            if (
                event["asset_id"] != (next(iter(assets)) if len(assets) == 1 else "")
                or event["region_id"]
                != (next(iter(regions)) if len(regions) == 1 else "unspecified")
                or event["document_id"] != a["source_record_id"]
                or event["event_type"]
                != publication_event_type(source, a["classifier_version"], expected)
                or event["text_snippet"] != expected[0]["claim_text"][:1000]
            ):
                raise ValueError("Event differs from versioned classification")
            for column, key in (
                ("matched_rules_json", "rules"),
                ("matched_keywords_json", "keywords"),
            ):
                if json.loads(event[column]) != sorted(
                    {v for tag in expected for v in tag[key]}
                ):
                    raise ValueError("Event rule provenance mismatch")


def commit_snapshot(root, source, snapshot):
    validate_snapshot(root, source, snapshot)
    base = root / "data/clean" / source
    version = base / "versions" / uuid.uuid4().hex
    files = {}
    for dataset in ("articles", "official_events", "claims"):
        path = version / (dataset + (".json" if dataset == "articles" else ".csv"))
        if dataset == "articles":
            atomic_write_json(snapshot[dataset], path)
        else:
            atomic_write_csv(
                pd.DataFrame(snapshot[dataset], columns=SCHEMAS[dataset]), path
            )
        files[dataset] = {
            "path": str(path.relative_to(root)),
            "sha256": data_digest(path),
        }
    # Readers resolve this one pointer ONCE for a consistent pair of tables.
    atomic_write_json(
        {"source": source, "schema_version": OFFICIAL_SCHEMA_VERSION, "files": files},
        base / "current.json",
    )


def record_health(
    root,
    source,
    attempted_at,
    success,
    detail,
    completed_at=None,
    partial=False,
    poll_status=None,
):
    """Failure updates never clear last success or last relevant event metadata."""
    with locked(root, "fast_source_freshness"):
        path = root / "state" / (source + "_health.json")
        try:
            old = read_json(path, {})
            if not isinstance(old, dict):
                old = {}
        except (ValueError, OSError):
            old = {}
        row = {c: old.get(c, "") for c in SCHEMAS["source_freshness"]}
        row.update(
            schema_version="2",
            source=source,
            dataset="official_events",
            checked_at=completed_at or attempted_at,
            last_attempt_at=attempted_at,
            poll_status="partial" if partial else ("ok" if success else "failed"),
            freshness_status="unknown",
            detail=detail,
        )
        if poll_status is not None:
            row["poll_status"] = poll_status
        if success:
            row["last_success_at"] = completed_at or attempted_at
        if success or partial:
            snapshot = read_snapshot(root, source)
            # Select latest article vintage before considering relevant events.
            current = {a["record_id"]: a for a in snapshot["articles"]}
            relevant_ids = {a["revision_id"] for a in current.values() if a["relevant"]}
            events = [
                e
                for e in snapshot["official_events"]
                if e["revision_id"] in relevant_ids
            ]
            for field in (
                "latest_observation_at",
                "latest_available_at",
                "latest_relevant_event_at",
                "latest_relevant_event_date",
                "latest_relevant_event_retrieved_at",
                "latest_relevant_event_url",
            ):
                row[field] = ""
            if events:
                event = max(
                    events,
                    key=lambda e: (
                        e["publication_date"],
                        e["published_at"],
                        e["retrieved_at"],
                    ),
                )
                row.update(
                    latest_observation_at=event["published_at"],
                    latest_available_at=max(e["available_at"] for e in events),
                    latest_relevant_event_at=event["published_at"],
                    latest_relevant_event_date=event["publication_date"],
                    latest_relevant_event_retrieved_at=event["retrieved_at"],
                    latest_relevant_event_url=event["source_url"],
                )
        atomic_write_json(row, path)
        from backend.collectors.monitoring.provider_state import write_freshness_report

        write_freshness_report(root, source)

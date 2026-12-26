"""Atomic source updates with explicit, non-blocking historical revisit gaps."""

from datetime import datetime
import sys
import uuid
import requests

from backend.collectors.monitoring.official_rules import VERSION
from backend.collectors.monitoring.official_sources import (
    ARAMCO_FEED,
    MINISTRY_NEWS,
    SourceFormatError,
    fetch,
    parse_aramco_feed,
    parse_aramco_article,
)
from backend.collectors.monitoring.official_store import (
    add_articles,
    archive,
    commit_snapshot,
    native_identity,
    read_json,
    read_snapshot,
    record_health,
    validate_snapshot,
)
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.system import append_run_log
from backend.common.redaction import redact_sensitive_text

# Keep old outages/request volume from consuming the source's entire run budget.
# Deterministic daily rotation covers the archive without revisiting every URL.
HISTORICAL_REVISIT_LIMIT = 5


def collect_aramco(root=ROOT, fetcher=fetch, clock=utc_now):
    """Poll RSS plus a bounded rotating historical batch for corrections.

    Current-feed failures fail the poll. Failed historical-only revisits retain
    their old evidence without blocking current news; health reports partial.
    """
    source = "aramco"
    with locked(root, source):
        attempt = clock()
        captures = []
        historical_errors = []
        historical_deferred = 0
        status = "failed"
        current_url = ARAMCO_FEED
        detail = "Collection interrupted before completion"
        record_health(root, source, attempt, False, detail)
        try:
            snapshot = read_snapshot(root, source)
            response = fetcher(ARAMCO_FEED, source)
            captures.append(archive(root, source, response, clock()))
            items = {
                native_identity(item): item
                for item in parse_aramco_feed(response.content)
            }
            current_native_ids = set(items)
            previous = {native_identity(a): a for a in snapshot["articles"]}
            # Revisit only the last known URL, not superseded URL aliases.
            history = [
                (native, a)
                for native, a in previous.items()
                if native not in current_native_ids
            ]
            if history:
                offset = (
                    datetime.fromisoformat(attempt).date().toordinal()
                    * HISTORICAL_REVISIT_LIMIT
                    % len(history)
                )
                history = history[offset:] + history[:offset]
            historical_deferred = max(0, len(history) - HISTORICAL_REVISIT_LIMIT)
            for native, a in history[:HISTORICAL_REVISIT_LIMIT]:
                items.setdefault(
                    native,
                    {
                        k: a[k]
                        for k in (
                            "source_url",
                            "source_record_id",
                            "title",
                            "description",
                            "published_at",
                            "publication_date",
                        )
                    },
                )
            captured = []
            for native, item in items.items():
                current_url = item["source_url"]
                try:
                    response = fetcher(item["source_url"], source)
                    meta = archive(root, source, response, clock())
                    meta["requested_url"] = current_url
                    captures.append(meta)
                    article = parse_aramco_article(response.content, item, response.url)
                    captured.append((article, meta))
                except (requests.RequestException, ValueError, UnicodeError) as exc:
                    if native in current_native_ids:
                        raise
                    historical_errors.append(
                        {
                            "source_record_id": native,
                            "source_url": current_url,
                            "error": redact_sensitive_text(
                                f"{type(exc).__name__}: {exc}"
                            ),
                        }
                    )
            updated = add_articles(snapshot, source, captured)
            validate_snapshot(root, source, updated)
            if (
                updated != snapshot
                or not (root / "data/clean/aramco/current.json").exists()
            ):
                commit_snapshot(root, source, updated)
            status = "partial" if historical_errors else "ok"
            detail = (
                f"{len(captured)}/{len(items)} news articles retrieved; {len(updated['official_events'])} publication "
                f"vintages; {len(updated['claims'])} claim excerpts. Rules: {VERSION}. "
                "Rolling RSS discovery, not complete historical coverage."
            )
            if historical_deferred:
                detail += f" {historical_deferred} historical articles outside today's rotating revisit batch."
            if historical_errors:
                detail += f" {len(historical_errors)} historical-only revisits failed; prior evidence retained."
                print(f"aramco: PARTIAL — {detail}", file=sys.stderr)
        except Exception as exc:
            detail = redact_sensitive_text(
                f"{current_url}: {type(exc).__name__}: {exc}"
            )
            raise
        finally:
            atomic_write_json(
                {
                    "source": source,
                    "started_at": attempt,
                    "finished_at": clock(),
                    "status": status,
                    "detail": detail,
                    "responses": captures,
                    "historical_errors": historical_errors,
                    "historical_deferred_count": historical_deferred,
                },
                root / "data/raw" / source / "polls" / (uuid.uuid4().hex + ".json"),
            )
            record_health(
                root,
                source,
                attempt,
                status == "ok",
                detail,
                clock(),
                partial=status == "partial",
            )
    return updated


def check_ministry(root=ROOT, fetcher=fetch, clock=utc_now):
    """Explicit verification gate, NOT an invented Ministry-format collector.

    The public news URL could not be reached when implementing this source.
    Retain a future response for inspection, but never parse an unverified format
    or label the source successfully synchronized. No third-party fallback.
    """
    source = "saudi_energy"
    with locked(root, source):
        attempt = clock()
        captures = []
        detail = "Ministry response format remains unverified"
        record_health(root, source, attempt, False, detail)
        try:
            response = fetcher(MINISTRY_NEWS, source)
            captures.append(archive(root, source, response, clock()))
            raise SourceFormatError(
                "Ministry page retrieved, but parser is not implemented: "
                "inspect archived response and verify format before enabling collection"
            )
        except Exception as exc:
            detail = redact_sensitive_text(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            atomic_write_json(
                {
                    "source": source,
                    "started_at": attempt,
                    "status": "failed",
                    "detail": detail,
                    "responses": captures,
                },
                root / "data/raw" / source / "polls" / (uuid.uuid4().hex + ".json"),
            )
            record_health(root, source, attempt, False, detail)


def main(source, validate=False):
    try:
        if validate:
            with locked(ROOT, source):
                if not (ROOT / "data/clean" / source / "current.json").exists():
                    raise ValueError("No committed official snapshot")
                validate_snapshot(ROOT, source, read_snapshot(ROOT, source))
        elif source == "aramco":
            collect_aramco()
        else:
            check_ministry()
        status = (
            "ok"
            if validate
            else read_json(ROOT / "state" / (source + "_health.json"))["poll_status"]
        )
        append_run_log(
            source,
            "official_events",
            status,
            note="validated" if validate else "collected",
        )
        print(
            f"{source}: {'validation' if validate else 'collection'} {status.upper()}"
        )
    except Exception as exc:
        message = redact_sensitive_text(f"{type(exc).__name__}: {exc}")
        append_run_log(source, "official_events", "failed", note=message)
        print(f"{source}: FAILED — {message}", file=sys.stderr)
        raise SystemExit(1)

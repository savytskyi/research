"""Bounded Russian seaborne evidence synchronization and offline preparation."""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path

from backend.analytics.tanker_activity.core import load_config, utcnow
from backend.analytics.tanker_activity.sanctions import refresh, save_list
from backend.analytics.tanker_activity.sync import atomic_json
from backend.storage.path_io import atomic_write_bytes
from backend.analytics.russian_seaborne.ais import backfill, poll
from backend.analytics.russian_seaborne.evidence import database
from backend.analytics.russian_seaborne.prepare import build
from backend.analytics.russian_seaborne.norway import poll as poll_norway
from backend.common.paths import ROOT


def publish(root, result):
    content = json.dumps(result, sort_keys=True, allow_nan=False).encode()
    revision = hashlib.sha256(content).hexdigest()
    folder = root / "data/derived/russian_seaborne"
    file = folder / "versions" / f"{revision}.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.exists() or hashlib.sha256(file.read_bytes()).hexdigest() != revision:
        atomic_write_bytes(file, content)
    atomic_json(
        folder / "current.json",
        {
            "schema_version": 1,
            "source": "russian_seaborne",
            "revision": revision,
            "file": str(file.relative_to(root)),
            "sha256": revision,
        },
    )
    prune_versions(folder)
    return revision


def status_summary(result, statuses, failed):
    """What the Data Sources page shows for this source (``summary`` in config/data_sources.json)."""
    vessels = [r["latest_observation"] for r in result["ais"]["regions"]]
    waiting = [
        f"{name}: {status.replace('_', ' ')}"
        for name, status in {
            **result["statuses"],
            **{name: item["status"] for name, item in statuses.items()},
        }.items()
        if status not in ("available", "ok", "cached", "refreshed")
    ]
    problems = [
        dict(item=name, error=result[name].get("detail", "failed"))
        for name, status in result["statuses"].items()
        if status == "failed"
    ]
    return dict(
        status="partial" if failed else "ok",
        generated_at=result["computed_at"],
        records=result["ais"]["raw_count"],
        records_label="AIS messages",
        latest_ais_observation=max(filter(None, vessels), default=None),
        counts=result["customs"].get("processing", {}),
        live=dict(
            state=result["feed"].get("poll_status"),
            latest=result["feed"].get("last_success_at"),
            detail="; ".join(waiting) or None,
        ),
        errors=problems,
    )


KEEP_VERSIONS = 3
VERSION_GRACE_SECONDS = 12 * 3600


def prune_versions(folder, now=None):
    """Delete superseded ~186 MB generations (7.8 GB kept by 2026-11-21, up to 8 new per day).

    Only data/derived/russian_seaborne/current.json's file is ever read (frontend/server/trade/russianSeaborne.ts);
    every generation is rebuildable offline from the retained evidence (schema russian_seaborne of physical.duckdb). Kept: the file
    current.json or a (backed-up) health state references, the newest KEEP_VERSIONS, and anything younger than the grace (in-flight reads).
    """
    import time

    now = time.time() if now is None else now
    try:
        current = json.loads((folder / "current.json").read_text())["revision"]
    except (OSError, ValueError, KeyError):
        return []  # no readable pointer: never guess what is live
    # Revisions named by the health state, or by its copies in predeploy backups, stay restorable.
    root = folder.parents[2]
    referenced = {current}
    for health in [
        root / "state/russian_seaborne_health.json",
        *root.glob("data/backups/*/state/russian_seaborne_health.json"),
    ]:
        try:
            referenced.add(json.loads(health.read_text())["revision"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    versions = sorted(
        folder.glob("versions/*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    removed = []
    for path in versions[KEEP_VERSIONS:]:
        if (
            path.stem in referenced
            or now - path.stat().st_mtime < VERSION_GRACE_SECONDS
        ):
            continue
        path.unlink()
        removed.append(path.name)
    return removed


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--offline",
        action="store_true",
        help="Prepare retained evidence without any requests",
    )
    p.add_argument(
        "--import-file",
        type=Path,
        help="Authorized normalized AIS JSONL; repeat command to resume",
    )
    p.add_argument(
        "--source", choices=("digitraffic", "aisstream", "dma", "local_receiver")
    )
    p.add_argument(
        "--received-at",
        help="Original documented availability; default first import time",
    )
    p.add_argument("--max-rows", type=int, default=10000)
    p.add_argument(
        "--eu-annex-html",
        type=Path,
        help="Retain and screen an official English consolidated Annex XLII HTML download",
    )
    p.add_argument(
        "--eu-source-url",
        help="Official EUR-Lex consolidated regulation URL for the supplied HTML",
    )
    p.add_argument(
        "--rebuild-customs",
        action="store_true",
        help="Read every customs slice again instead of only new and revised ones",
    )
    args = p.parse_args(argv)
    config = load_config(ROOT, ROOT / "config/russian_seaborne.json")
    lock_path = ROOT / "state/russian_seaborne.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = database(
            ROOT
        )  # schema russian_seaborne of physical.duckdb (russian_seaborne/evidence.py)
        now = utcnow()
        try:
            if args.eu_annex_html:
                from urllib.parse import urlparse

                if (
                    not args.eu_source_url
                    or urlparse(args.eu_source_url).hostname != "eur-lex.europa.eu"
                    or "02014R0833" not in args.eu_source_url
                ):
                    p.error(
                        "--eu-source-url must identify the official EUR-Lex consolidated 02014R0833 regulation"
                    )
                if args.eu_annex_html.stat().st_size > 100_000_000:
                    raise ValueError("EU annex exceeds size limit")
                count = save_list(
                    db,
                    "eu",
                    args.eu_annex_html.read_bytes(),
                    args.received_at or now,
                    args.eu_source_url,
                )
                print(
                    json.dumps(
                        {
                            "authority": "eu",
                            "entries": count,
                            "basis": "locally supplied official HTML; document origin not independently authenticated",
                        }
                    )
                )
            if args.import_file:
                if not args.source:
                    p.error("--source is required with --import-file")
                print(
                    json.dumps(
                        backfill(
                            db,
                            args.import_file,
                            args.source,
                            config,
                            args.received_at or now,
                            args.max_rows,
                        )
                    )
                )
            path = ROOT / "state/russian_seaborne_ais.json"
            feed = (
                json.loads(path.read_text())
                if path.exists()
                else {"poll_status": "not_collected"}
            )
            statuses = {}
            if not args.offline:
                feed = poll(ROOT, db, config, now)
                statuses = refresh(db, config, utcnow())
                norwegian = poll_norway(ROOT, db, config, utcnow())
                statuses["kystverket"] = norwegian
            ref = ROOT / config["confirmed_movements_file"]
            references = json.loads(ref.read_text()) if ref.exists() else []
            if any(r.get("sample_kind") == "synthetic" for r in references):
                raise ValueError("Synthetic references cannot be published")
            prepared_at = utcnow()
            result = build(
                ROOT,
                config,
                db,
                prepared_at,
                feed,
                references,
                rebuild_customs=args.rebuild_customs,
            )
            result["sanctions_refresh"] = statuses
            revision = publish(ROOT, result)
            failed = (
                feed["poll_status"] == "failed"
                and not args.offline
                or any(
                    v["status"] in ("refresh_failed", "failed")
                    for v in statuses.values()
                )
                or "failed" in result["statuses"].values()
            )
            atomic_json(
                ROOT / "state/russian_seaborne_health.json",
                {
                    **status_summary(result, statuses, failed),
                    "poll_status": "partial" if failed else "ok",
                    "computed_at": prepared_at,
                    "ais_poll_status": feed["poll_status"],
                    "ais_last_success_at": feed.get("last_success_at"),
                    "source_statuses": result["statuses"],
                    "revision": revision,
                    "note": "Preparation timestamp does not establish upstream freshness or complete export coverage.",
                },
            )
            print(
                json.dumps(
                    {
                        "revision": revision,
                        "ais_messages": result["ais"]["raw_count"],
                        "ais_poll_status": feed["poll_status"],
                        "source_statuses": result["statuses"],
                        "customs": result["customs"].get("processing"),
                    }
                )
            )
            return 1 if failed else 0
        finally:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())

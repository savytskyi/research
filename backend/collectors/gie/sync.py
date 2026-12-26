"""Fair, resumable GIE collection. Budget counts bounded data windows, not discovery."""

from pathlib import Path
from datetime import date, timedelta
import argparse
import hashlib
import json
import os
import time
import uuid
from backend.common.app_settings import load_environment
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.common.file_lock import locked
from backend.collectors.gie.adapter import STARTS, entities, load
from backend.collectors.gie.client import Client, GieError
from backend.collectors.gie.diagnostics import diagnostic


class BudgetExhausted(GieError):
    pass


def after(day, days=1):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def valid_day(value, fallback):
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        return fallback


def bounds(ent, end):
    return (
        max(
            STARTS[ent["platform"]],
            valid_day(ent.get("operational_start"), STARTS[ent["platform"]]),
        ),
        min(end, valid_day(ent.get("operational_end"), end)),
    )


def ranges(previous, beginning):
    # Migrate existing forward backfills without changing identities or snapshots.
    return previous.get(
        "covered_ranges",
        [[beginning, previous["covered_through"]]]
        if previous.get("covered_through")
        else [],
    )


def merge_ranges(items):
    merged = []
    for start, stop in sorted(items):
        if merged and start <= after(merged[-1][1]):
            merged[-1][1] = max(stop, merged[-1][1])
        else:
            merged.append([start, stop])
    return merged


def next_gap(previous, beginning, end):
    cursor = beginning
    for start, stop in sorted(ranges(previous, beginning)):
        if start > cursor:
            break
        cursor = max(cursor, after(stop))
    return cursor if cursor <= end else None


def pending_windows(previous):
    pending = dict(previous.get("pending_windows", {}))
    legacy = previous.get("failed_window")
    if legacy:
        pending.setdefault(legacy.get("kind", "backfill"), legacy)
    return pending


def gap_window(previous, beginning, end):
    cursor = next_gap(previous, beginning, end)
    if cursor is None:
        return None
    stop = min(end, after(cursor, 299))
    for start, _ in sorted(ranges(previous, beginning)):
        if start > cursor:
            stop = min(stop, after(start, -1))
            break
    return [cursor, stop]


def recover(root, ent, previous):
    path = root / "data/clean/gie" / f"{ent['id']}.json"
    if not path.exists() and previous.get("sha256"):
        archive = root / "data/raw/gie" / f"{previous['sha256']}.json"
        if (
            not archive.exists()
            or hashlib.sha256(archive.read_bytes()).hexdigest() != previous["sha256"]
        ):
            raise GieError("Missing GIE snapshot and valid recovery archive")
        atomic_write_bytes(path, archive.read_bytes())
    if path.exists():
        content = path.read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        if sha != previous.get("sha256"):
            old = json.loads(content)
            archive = root / "data/raw/gie" / f"{sha}.json"
            if (
                not archive.exists()
                or archive.read_bytes() != content
                or not old.get("checkpoint")
            ):
                raise GieError("GIE snapshot checksum mismatch")
            if old.get("entity", {}).get("id") != ent["id"]:
                raise GieError("GIE recovery snapshot identity mismatch")
            list(load(content))
            return {**old["checkpoint"], "sha256": sha, "entity": ent}
    return previous


def refresh(
    root,
    client,
    ent,
    previous,
    end,
    *,
    full=False,
    save=lambda item: None,
    window=None,
    full_epoch=None,
    work_kind=None,
):
    previous = recover(root, ent, previous)
    path = root / "data/clean/gie" / f"{ent['id']}.json"
    old = json.loads(path.read_bytes()) if path.exists() else {"records": []}
    beginning, end = bounds(ent, end)
    if beginning > end:
        return previous
    if full:
        cursor = (
            previous.get("full_next", beginning)
            if previous.get("full_epoch") == full_epoch
            else beginning
        )
    elif previous.get("covered_through"):
        cursor = max(beginning, after(previous["covered_through"], -14))
    else:
        cursor = beginning
    if window:
        cursor, end = window
    records = {r["gasDayStart"]: r for r in old["records"]}
    item = previous.copy()
    while cursor <= end:
        stop = min(end, after(cursor, 299))  # At most 300 daily rows: one API page.
        rows = client.records(ent["platform"], ent["params"], cursor, stop)
        stored = {day for day in records if cursor <= day <= stop}
        lost = stored - {row["gasDayStart"] for row in rows}
        # GIE withdraws single days. A response without most of the stored ones is incomplete.
        if 2 * len(lost) > len(stored):
            raise GieError(
                f"GIE replacement without {len(lost)} of {len(stored)} stored days refused; retained previous snapshot"
            )
        records = {
            day: row for day, row in records.items() if not cursor <= day <= stop
        }
        records.update({row["gasDayStart"]: row for row in rows})
        covered = merge_ranges(ranges(item, beginning) + [[cursor, stop]])
        item = dict(
            item,
            entity=ent,
            covered_ranges=covered,
            covered_through=max(item.get("covered_through", stop), stop),
            last_sync=utc_now(),
            status="ok" if records else "no_data",
        )
        if work_kind == "recent":
            item["last_recent_sync"] = item["last_sync"]
        elif work_kind == "backfill":
            item["last_backfill_sync"] = item["last_sync"]
        if full:
            item.update(full_next=after(stop), full_epoch=full_epoch)
        pending = pending_windows(item)
        kind = work_kind or ("backfill" if full else "recent")
        if pending.get(kind, {}).get("window") == [cursor, stop]:
            pending.pop(kind)
        item.pop("failed_window", None)
        item["pending_windows"] = pending
        if pending:
            item["failed_window"] = next(iter(pending.values()))
        if records:
            envelope = {
                "checkpoint": {
                    k: v for k, v in item.items() if k not in ("sha256", "entity")
                },
                "entity": ent,
                "records": [records[day] for day in sorted(records)],
            }
            content = json.dumps(
                envelope, allow_nan=False, separators=(",", ":")
            ).encode()
            list(load(content))
            sha = hashlib.sha256(content).hexdigest()
            atomic_write_bytes(root / "data/raw/gie" / f"{sha}.json", content)
            atomic_write_bytes(path, content)
            item["sha256"] = sha
        save(item)
        cursor = after(stop)
    return item


def progress(state, targets, end):
    result = {}
    for name, items in targets.items():
        complete = started = completed_days = total_days = remaining_windows = (
            not_applicable
        ) = revision_remaining = 0
        for ent in items:
            beginning, stop = bounds(ent, end)
            previous = state["files"].get(ent["id"], {})
            size = max(
                0, (date.fromisoformat(stop) - date.fromisoformat(beginning)).days + 1
            )
            done = sum(
                max(
                    0,
                    (
                        date.fromisoformat(min(b, stop))
                        - date.fromisoformat(max(a, beginning))
                    ).days
                    + 1,
                )
                for a, b in merge_ranges(ranges(previous, beginning))
            )
            done = min(size, done)
            total_days += size
            completed_days += done
            started += bool(previous.get("last_sync"))
            complete += size > 0 and done == size
            not_applicable += size == 0
            if (
                size
                and state.get("full_active")
                and name in state.get("full_platforms", ["agsi", "alsi"])
            ):
                full_cursor = (
                    previous.get("full_next", beginning)
                    if previous.get("full_epoch") == state.get("full_epoch")
                    else beginning
                )
                revision_remaining += max(
                    0,
                    (
                        (
                            date.fromisoformat(stop) - date.fromisoformat(full_cursor)
                        ).days
                        + 300
                    )
                    // 300,
                )
            # Estimate bounded work units in each unrequested interval.
            cursor = beginning
            for a, b in merge_ranges(ranges(previous, beginning)) + [
                [after(stop), after(stop)]
            ]:
                gap_stop = min(stop, after(a, -1))
                if cursor <= gap_stop:
                    remaining_windows += (
                        (date.fromisoformat(gap_stop) - date.fromisoformat(cursor)).days
                        + 300
                    ) // 300
                cursor = max(cursor, after(b))
        result[name] = dict(
            discovered_datasets=len(items),
            collected_datasets=started,
            completed_datasets=complete,
            not_applicable_datasets=not_applicable,
            remaining_datasets=len(items) - complete - not_applicable,
            requested_days=completed_days,
            available_range_days=total_days,
            historical_coverage_pct=round(100 * completed_days / total_days, 2)
            if total_days
            else 100,
            remaining_windows=remaining_windows,
            revision_windows_remaining=revision_remaining,
        )
    return result


def sync(root=ROOT, *, full=False, platform=None, budget=60, client=None):
    if budget < 1:
        raise ValueError("budget must be at least 1")
    root = Path(root)
    load_environment(root)
    with locked(root, "gie"):
        state_path = root / "state/gie_sync.json"
        state = (
            json.loads(state_path.read_text()) if state_path.exists() else {"files": {}}
        )
        state["files"] = {k: v for k, v in state["files"].items() if v}
        history = state.setdefault("error_history", [])
        for error in state.get("errors", []):
            if error not in history:
                history.append(error)
        state["error_history"] = history[-100:]
        state.update(last_attempt=utc_now(), errors=[])
        if client is None and not os.getenv("GIE_API_KEY"):
            state.update(
                status="not_configured",
                detail="Set GIE_API_KEY with AGSI and ALSI access; existing data retained.",
            )
            atomic_write_json(state, state_path)
            print(state["detail"])
            return 0
        client = client or Client(os.environ["GIE_API_KEY"])
        state.update(
            status="running", detail="Bounded daily refresh and historical backfill"
        )
        names = [platform] if platform else ["agsi", "alsi"]
        targets = {}
        end = (date.today() - timedelta(days=1)).isoformat()
        if full and not state.get("full_active"):
            state.update(
                full_active=True, full_epoch=uuid.uuid4().hex, full_platforms=names
            )
        elif full:
            state["full_platforms"] = sorted(
                set(state.get("full_platforms", names)) | set(names)
            )
        atomic_write_json(state, state_path)
        for name in names:
            listing_path = root / "data/raw/gie" / f"{name}_listing.json"
            try:
                # Discovery has its own bounded allowance; never consumes a tiny data budget.
                cached = (
                    json.loads(listing_path.read_bytes())
                    if listing_path.exists()
                    else None
                )
                stale = (
                    not listing_path.exists()
                    or time.time() - listing_path.stat().st_mtime > 7 * 86400
                )
                discovered = False
                if stale:
                    try:
                        listing = client.get(name, "/about", {"show": "listing"})
                        entities(name, listing)
                        discovered = True
                    except Exception as exc:
                        if cached is None:
                            raise
                        state["errors"].append(
                            diagnostic(exc, name, key=getattr(client, "key", None))
                        )
                        listing = cached
                else:
                    listing = cached
                targets[name] = entities(name, listing)
                if discovered:
                    atomic_write_json(listing, listing_path)
                for ent in targets[name]:
                    key = ent["id"]
                    try:
                        recovered = recover(root, ent, state["files"].get(key, {}))
                        if recovered:
                            state["files"][key] = recovered
                    except Exception as exc:
                        state["errors"].append(
                            diagnostic(exc, name, ent, key=getattr(client, "key", None))
                        )
            except Exception as exc:
                state["errors"].append(
                    diagnostic(exc, name, key=getattr(client, "key", None))
                )
        # Durable round-robin across platforms, datasets, and refresh/backfill lanes.
        failed = set()
        recent_attempted = set()
        scheduler = state.setdefault("scheduler", {})
        names = [n for n in names if n in targets]
        units = 0
        while names and units < budget:
            name = state.get("next_platform", names[0])
            if name not in names:
                name = names[0]
            state["next_platform"] = names[(names.index(name) + 1) % len(names)]
            lane = scheduler.get(name + "_lane", "recent")
            selected = None
            for candidate_lane in (lane, "backfill" if lane == "recent" else "recent"):
                items = targets[name]
                if candidate_lane == "recent":
                    items = sorted(
                        items,
                        key=lambda e: (
                            e["level"] != "aggregate",
                            state["files"].get(e["id"], {}).get("last_recent_sync", ""),
                        ),
                    )
                else:
                    offset = scheduler.get(name + "_cursor", 0) % len(items)
                    items = items[offset:] + items[:offset]
                items = sorted(
                    items,
                    key=lambda e: (
                        candidate_lane
                        not in pending_windows(state["files"].get(e["id"], {}))
                    ),
                )
                for ent in items:
                    key = ent["id"]
                    previous = state["files"].get(key, {})
                    if (key, candidate_lane) in failed:
                        continue
                    beginning, stop = bounds(ent, end)
                    if beginning > stop:
                        continue
                    retry = pending_windows(previous).get(candidate_lane)
                    if retry:
                        window = retry["window"]
                        is_full = retry.get("full", False)
                        work_kind = retry.get("kind", candidate_lane)
                    elif candidate_lane == "recent":
                        if key in recent_attempted:
                            continue
                        window = [max(beginning, after(stop, -14)), stop]
                        is_full = False
                        work_kind = "recent"
                    else:
                        work_kind = "backfill"
                        is_full = state.get("full_active", False) and name in state.get(
                            "full_platforms", ["agsi", "alsi"]
                        )
                        cursor = (
                            (
                                previous.get("full_next", beginning)
                                if previous.get("full_epoch") == state.get("full_epoch")
                                else beginning
                            )
                            if is_full
                            else next_gap(previous, beginning, stop)
                        )
                        if cursor is None or cursor > stop:
                            continue
                        window = (
                            [cursor, min(stop, after(cursor, 299))]
                            if is_full
                            else gap_window(previous, beginning, stop)
                        )
                    selected = (ent, previous, window, is_full, work_kind)
                    if candidate_lane == "backfill":
                        scheduler[name + "_cursor"] = (
                            targets[name].index(ent) + 1
                        ) % len(targets[name])
                    break
                if selected:
                    break
            if not selected:
                names.remove(name)
                continue
            ent, previous, window, is_full, work_kind = selected
            key = ent["id"]
            units += 1

            def save(item):
                scheduler[name + "_lane"] = (
                    "backfill" if work_kind == "recent" else "recent"
                )
                state["files"][key] = item
                state.setdefault("progress", {}).update(progress(state, targets, end))
                atomic_write_json(state, state_path)

            # Persist scheduling before the request; an interruption retries the
            # unfinished window, while already committed windows remain skipped.
            pending = pending_windows(previous)
            pending[work_kind] = {"window": window, "full": is_full, "kind": work_kind}
            previous = {
                **previous,
                "entity": ent,
                "pending_windows": pending,
                "failed_window": pending[work_kind],
            }
            state["files"][key] = previous
            scheduler[name + "_lane"] = work_kind
            if work_kind == "recent":
                recent_attempted.add(key)
            atomic_write_json(state, state_path)
            try:
                refresh(
                    root,
                    client,
                    ent,
                    previous,
                    end,
                    window=window,
                    full=is_full,
                    full_epoch=state.get("full_epoch"),
                    work_kind=work_kind,
                    save=save,
                )
                print(f"GIE {name} {ent['name']}: {window[0]}..{window[1]}", flush=True)
            except Exception as exc:
                state["errors"].append(
                    diagnostic(exc, name, ent, window, getattr(client, "key", None))
                )
                failed.add((key, work_kind))
                scheduler[name + "_lane"] = work_kind
                atomic_write_json(state, state_path)
                if getattr(exc, "category", None) in (
                    "authentication",
                    "rate_limit",
                    "network",
                    "upstream",
                ):
                    names.remove(name)
        state.setdefault("progress", {}).update(progress(state, targets, end))
        remaining = any(p["remaining_windows"] for p in state["progress"].values())
        if (
            state.get("full_active")
            and all(n in targets for n in state.get("full_platforms", ["agsi", "alsi"]))
            and all(
                bounds(e, end)[0] > bounds(e, end)[1]
                or (
                    state["files"].get(e["id"], {}).get("full_epoch")
                    == state.get("full_epoch")
                    and state["files"][e["id"]].get("full_next", "") > bounds(e, end)[1]
                )
                for name in state.get("full_platforms", ["agsi", "alsi"])
                for e in targets[name]
            )
        ):
            state["full_active"] = False
        state.update(
            status="error"
            if state["errors"]
            else "partial"
            if remaining or state.get("full_active")
            else "ok",
            detail=f"{units} data windows attempted; {len(state['errors'])} failures. Historical coverage is separate from freshness.",
            last_attempt=utc_now(),
        )
        atomic_write_json(state, state_path)
        print(state["detail"])
        for name, item in state["progress"].items():
            print(
                f"GIE {name.upper()}: {item['collected_datasets']}/{item['discovered_datasets']} datasets collected; "
                f"{item['remaining_windows']} backfill windows remaining; "
                f"{item['revision_windows_remaining']} historical revision windows remaining; "
                f"{item['historical_coverage_pct']}% historical date range checked"
            )
        return 1 if state["errors"] else 0


def main(argv=None):
    load_environment(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full",
        action="store_true",
        help="Resume a full historical revision pass; checkpoints survive interruption",
    )
    parser.add_argument("--platform", choices=["agsi", "alsi"])
    parser.add_argument(
        "--budget",
        type=int,
        default=int(os.getenv("GIE_REQUEST_BUDGET", "60")),
        help="Data-window allowance, plus at most two discovery requests",
    )
    args = parser.parse_args(argv)
    if args.budget < 1:
        parser.error("budget must be at least 1")
    return sync(full=args.full, platform=args.platform, budget=args.budget)


if __name__ == "__main__":
    raise SystemExit(main())

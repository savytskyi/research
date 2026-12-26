"""Point-in-time JODI crude basket vintages, rebuilt from captured source snapshots.

Evidence per annual file (kind, year, sha256):
  - local snapshot receipts (data/raw/jodi/snapshots/<kind>_<year>/*.json): the bytes were held locally at first_seen_at;
  - the fetch log (data/raw/jodi/fetch_log.jsonl, written by _sync.py on every check): fetch time and the server's
    Last-Modified for those bytes;
  - public web-archive captures (config/jodi_vintage_evidence.json): the bytes were downloadable at archived_at.

A vintage is the set of annual files in force at an instant t. For each year the file in force is the one with the
latest server timestamp at or before t (or, without one, the latest capture). It counts only when proven by t: a capture
of the same bytes between its server timestamp and t, or, for a file unchanged for at least SERVER_DATED_MIN_DAYS before
t, a later capture with the same server timestamp. Each distinct basket is placed at the first instant it is proven, never
at its release date or reference month; calendar dates (config/jodi_release_calendar.json) are labels only.
Nothing is filled: a state that cannot be proven at t is skipped, and periods before the first proof stay unavailable.

Output: data/derived/jodi/crude_basket_vintages.json, read by inventory_intel.api (jodi_basket).
"""

import csv
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from backend.common.data_providers import require


KIND = "primary"
PRODUCT, WINDOW = "crude", 5
OUTPUT = "data/derived/jodi/crude_basket_vintages.json"
FETCH_LOG = "data/raw/jodi/fetch_log.jsonl"
EVIDENCE = "config/jodi_vintage_evidence.json"
CALENDAR = "config/jodi_release_calendar.json"
# A file is accepted on its server timestamp alone only after it has been unchanged for a full monthly release cycle.
SERVER_DATED_MIN_DAYS = 30
# History needed for a WINDOW-year basket ending in year Y starts in December of Y - WINDOW - 1.
HISTORY_YEARS = WINDOW + 2
# Scheduled release matched to a vintage when its server timestamp falls within this many days of the scheduled date.
RELEASE_MATCH_DAYS = 7
UNVERIFIED_LOOKBACK_MONTHS = 24
MISSING = {"", "-", "x", "X", "..", ".", "NA"}
NEW_YORK = ZoneInfo("America/New_York")
NOT_KNOWN = "no file known by then"


def _instant(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    text = str(value)
    if text[:3].isalpha():  # HTTP-date, e.g. "Wed, 21 Oct 2026 15:08:32 GMT"
        return parsedate_to_datetime(text).astimezone(timezone.utc)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (
        parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    ).astimezone(timezone.utc)


def _iso(instant):
    return (
        instant.astimezone(timezone.utc).isoformat(timespec="seconds")
        if instant
        else None
    )


def record_fetch(root, kind, year, url, sha256, headers, fetched_at, changed):
    """Append one checked annual file to the fetch log (append-only; never rewritten)."""
    path = Path(root) / FETCH_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    modified = headers.get("Last-Modified")
    entry = dict(
        fetched_at=fetched_at,
        kind=kind,
        year=int(year),
        url=url,
        sha256=sha256,
        changed=bool(changed),
        etag=headers.get("ETag"),
        last_modified_header=modified,
        last_modified=_iso(_instant(modified)) if modified else None,
    )
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def file_evidence(root, kind=KIND):
    """{year: [observation]} with observation = dict(sha256, proven_at, last_modified, evidence, source)."""
    root = Path(root)
    found, modified = {}, {}

    def add(year, sha, proven_at, evidence, source, last_modified=None):
        found.setdefault(int(year), []).append(
            dict(
                sha256=sha,
                proven_at=_instant(proven_at),
                evidence=evidence,
                source=source,
            )
        )
        if last_modified:
            modified.setdefault(sha, _instant(last_modified))

    for receipt in sorted((root / "data/raw/jodi/snapshots").glob(f"{kind}_*/*.json")):
        r = json.loads(receipt.read_text())
        add(
            receipt.parent.name.split("_")[1],
            r["raw_sha256"],
            r["first_seen_at"],
            "local_capture",
            str(receipt.relative_to(root)),
        )
    log = root / FETCH_LOG
    if log.exists():
        for line in log.read_text().splitlines():
            e = json.loads(line)
            if e["kind"] == kind:
                add(
                    e["year"],
                    e["sha256"],
                    e["fetched_at"],
                    "local_capture",
                    FETCH_LOG,
                    e.get("last_modified"),
                )
    manifest = root / f"state/jodi_{kind}_manifest.json"
    if manifest.exists():
        for year, f in json.loads(manifest.read_text()).get("files", {}).items():
            if f.get("last_modified"):
                modified.setdefault(f["sha256"], _instant(f["last_modified"]))
    evidence = root / EVIDENCE
    if evidence.exists():
        for c in json.loads(evidence.read_text())["captures"]:
            if c["kind"] == kind:
                add(
                    c["year"],
                    c["sha256"],
                    c["archived_at"],
                    "web_archive",
                    c["archive_url"],
                    c.get("server_last_modified"),
                )
    for observations in found.values():
        for o in observations:
            o["last_modified"] = modified.get(o["sha256"])
    return found


def file_at(observations, t):
    """The file in force at t with its proof, or (None, reason). See the module docstring for the rule."""
    known = lambda o: o["last_modified"] or o["proven_at"]
    eligible = [o for o in observations if known(o) <= t]
    if not eligible:
        return None, NOT_KNOWN
    chosen = max(eligible, key=known)
    since = known(chosen)
    same = [o for o in observations if o["sha256"] == chosen["sha256"]]
    proofs = [o for o in same if since <= o["proven_at"] <= t]
    if proofs:
        first = min(proofs, key=lambda o: o["proven_at"])
        return dict(
            sha256=chosen["sha256"],
            last_modified=_iso(chosen["last_modified"]),
            proven_at=_iso(first["proven_at"]),
            evidence=first["evidence"],
        ), None
    later = [
        o
        for o in same
        if o["proven_at"] > t and o["last_modified"] == chosen["last_modified"]
    ]
    if (
        chosen["last_modified"]
        and chosen["last_modified"] <= t - timedelta(days=SERVER_DATED_MIN_DAYS)
        and later
    ):
        first = min(later, key=lambda o: o["proven_at"])
        return dict(
            sha256=chosen["sha256"],
            last_modified=_iso(chosen["last_modified"]),
            proven_at=_iso(first["proven_at"]),
            evidence="server_dated",
        ), None
    return (
        None,
        f"{chosen['sha256'][:12]} not captured between its server timestamp and then",
    )


def crude_stocks(content):
    """{country: {YYYY-MM: kb | None}} for CRUDEOIL/CLOSTLV/KBBL rows of one annual file."""
    out = {}
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        if (row["ENERGY_PRODUCT"], row["FLOW_BREAKDOWN"], row["UNIT_MEASURE"]) != (
            "CRUDEOIL",
            "CLOSTLV",
            "KBBL",
        ):
            continue
        raw = row["OBS_VALUE"].strip()
        out.setdefault(row["REF_AREA"], {})[row["TIME_PERIOD"][:7]] = (
            None if raw in MISSING else float(raw)
        )
    return out


def basket_rows(stocks):
    """energy.inventories.jodi_basket input rows from merged {country: {period: value}}."""
    native = dict(
        ENERGY_PRODUCT="CRUDEOIL", FLOW_BREAKDOWN="CLOSTLV", UNIT_MEASURE="KBBL"
    )
    return [
        dict(
            code="CRUDEOIL",
            country=c,
            unit="kb",
            observations=[(p, v, native) for p, v in sorted(values.items())],
        )
        for c, values in sorted(stocks.items())
    ]


def stock_changes(before, after, members):
    """Country-month differences between two vintages; `largest` lists revised basket-member values."""
    added = revised = withdrawn = 0
    largest = []
    for country in sorted(set(before) | set(after)):
        old, new = before.get(country, {}), after.get(country, {})
        for period in sorted(set(old) | set(new)):
            a, b = old.get(period), new.get(period)
            if a is None and b is not None:
                added += 1
            elif a is not None and b is None:
                withdrawn += 1
            elif a is not None and a != b:
                revised += 1
                if country in members:
                    largest.append(
                        dict(
                            country=country,
                            period=period,
                            previous=a / 1000,
                            value=b / 1000,
                        )
                    )
    largest.sort(key=lambda r: -abs(r["value"] - r["previous"]))
    return dict(added=added, revised=revised, withdrawn=withdrawn, largest=largest[:10])


def load_calendar(root):
    path = Path(root) / CALENDAR
    if not path.exists():
        return []
    years = json.loads(path.read_text())["years"]
    return [
        dict(
            id=d[:7],
            scheduled=d,
            time=y.get("time"),
            timezone=y.get("timezone"),
            calendar_status=y["status"],
        )
        for y in years.values()
        for d in y.get("dates", [])
    ]


def match_release(calendar, last_modified):
    if not last_modified:
        return None
    day = _instant(last_modified).date()
    near = [
        r
        for r in calendar
        if abs((datetime.fromisoformat(r["scheduled"]).date() - day).days)
        <= RELEASE_MATCH_DAYS
    ]
    if not near:
        return None
    release = min(
        near,
        key=lambda r: abs((datetime.fromisoformat(r["scheduled"]).date() - day).days),
    )
    lead = (datetime.fromisoformat(release["scheduled"]).date() - day).days
    return dict(release, server_date=str(day), days_before_scheduled=max(lead, 0))


def first_session_date(instant):
    """Conservative trading date for a proof instant: the day after its New York calendar date."""
    return str(instant.astimezone(NEW_YORK).date() + timedelta(days=1))


def build(root, now=None):
    from backend.markets.energy import inventories

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    evidence = file_evidence(root)
    calendar = load_calendar(root)
    snapshots = root / "data/raw/jodi/snapshots"
    parsed, skipped, vintages, states = {}, [], [], []
    instants = sorted(
        {
            o["proven_at"]
            for obs in evidence.values()
            for o in obs
            if o["proven_at"] <= now
        }
    )
    previous_files, previous_stocks, previous_key = None, {}, None
    for t in instants:
        files, problem = {}, None
        for year in range(t.year - HISTORY_YEARS, t.year + 1):
            chosen, reason = file_at(evidence.get(year, []), t)
            if chosen is None:
                # Only a current-year file nobody had seen yet (early January) may be absent; an unproven one blocks.
                if year < t.year or reason != NOT_KNOWN:
                    problem = f"{year}: {reason}"
                    break
                continue
            files[year] = chosen
        if problem is None:
            missing = [
                f["sha256"][:12]
                for f in files.values()
                if not (snapshots / f"{f['sha256']}.bin").exists()
            ]
            problem = (
                f"snapshot bytes not held: {', '.join(missing)} (run python -m backend.collectors.jodi.vintages --import-archive)"
                if missing
                else None
            )
        if problem:
            skipped.append(dict(at=_iso(t), reason=problem))
            continue
        shas = {y: f["sha256"] for y, f in files.items()}
        if shas == previous_files:
            continue
        stocks = {}
        for year, f in sorted(files.items()):
            if f["sha256"] not in parsed:
                parsed[f["sha256"]] = crude_stocks(
                    (snapshots / f"{f['sha256']}.bin").read_bytes()
                )
            for country, values in parsed[f["sha256"]].items():
                stocks.setdefault(country, {}).update(values)
        basket = inventories.jodi_basket(basket_rows(stocks), PRODUCT, WINDOW)
        members = {c["country"] for c in basket["countries"]}
        changed = {
            y: f
            for y, f in files.items()
            if previous_files is None or previous_files.get(y) != f["sha256"]
        }
        proven = max(
            _instant(f["proven_at"])
            for f in files.values()
            if f["evidence"] != "server_dated"
        )
        modified = max(
            (f["last_modified"] for f in changed.values() if f["last_modified"]),
            default=None,
        )
        key = json.dumps(
            [
                basket.get("end"),
                sorted(members),
                [round(x["value"], 9) for x in basket["totals"]],
            ]
        )
        state = dict(
            at=_iso(t),
            files=[dict(kind=KIND, year=y, **f) for y, f in sorted(files.items())],
            changed_years=sorted(changed),
            server_last_modified=modified,
            release=match_release(calendar, modified),
            revisions=stock_changes(previous_stocks, stocks, members)
            if previous_files
            else None,
            basket_changed=key != previous_key,
        )
        states.append(state)
        previous_files, previous_stocks = shas, stocks
        if key == previous_key:
            continue
        previous_key = key
        if not basket["available"] or len(basket["totals"]) < 2:
            skipped.append(
                dict(at=_iso(t), reason="; ".join(basket["warnings"]) or "no basket")
            )
            continue
        last, prior = basket["totals"][-1], basket["totals"][-2]
        vintages.append(
            dict(
                id=f"jodi-{_iso(proven)}",
                status="verified",
                available_at=_iso(proven),
                available=first_session_date(proven),
                evidence=next(
                    f["evidence"]
                    for f in files.values()
                    if _instant(f["proven_at"]) == proven
                ),
                server_dated_files=sorted(
                    y for y, f in files.items() if f["evidence"] == "server_dated"
                ),
                release=state["release"],
                server_last_modified=modified,
                period=basket["end"],
                change=last["value"] - prior["value"],
                value=last["value"],
                previous=prior["value"],
                start=basket["start"],
                countries=[c["country"] for c in basket["countries"]],
                candidates=basket["candidates"],
                end_reporting=basket.get("end_reporting"),
                warnings=basket["warnings"],
                revisions=state["revisions"],
                files=state["files"],
            )
        )
    first = vintages[0]["available_at"] if vintages else None
    cutoff = (now - timedelta(days=UNVERIFIED_LOOKBACK_MONTHS * 31)).date().isoformat()
    matched = {v["release"]["id"] for v in vintages if v["release"]}
    unverified = [
        dict(
            r,
            status="estimated_unverified",
            reason="Scheduled release with no captured source snapshot: its contents and the countries in it are unknown.",
        )
        for r in calendar
        if cutoff <= r["scheduled"] <= now.date().isoformat() and r["id"] not in matched
    ]
    return dict(
        built_at=_iso(now),
        product=PRODUCT,
        window=WINDOW,
        kind=KIND,
        earliest_verified=first,
        policy=dict(
            placement="First instant the complete file set is proven public; plotted on the trading day after "
            "that instant's New York date. Release calendar dates are labels, never placement.",
            server_dated_min_days=SERVER_DATED_MIN_DAYS,
            history_years=HISTORY_YEARS,
        ),
        vintages=vintages,
        states=states,
        unverified_releases=unverified,
        skipped=skipped,
    )


def import_archive(root):
    """Download web-archive captures whose bytes are not held; keep them only on an exact SHA-256 match."""
    require("jodi", root)
    from backend.common.http import get
    from backend.common.snapshots import capture

    root = Path(root)
    for c in json.loads((root / EVIDENCE).read_text())["captures"]:
        if (root / "data/raw/jodi/snapshots" / f"{c['sha256']}.bin").exists():
            continue
        content = get(c["archive_url"], timeout=300).content
        digest = hashlib.sha256(content).hexdigest()
        if digest != c["sha256"]:
            raise ValueError(
                f"{c['archive_url']}: SHA-256 {digest} does not match the recorded {c['sha256']}"
            )
        # A separate dataset name: these receipts record local possession of archived bytes, not a live download.
        capture(
            root, "jodi", f"wayback_{c['kind']}_{c['year']}", content, c["archive_url"]
        )
        print(f"imported {c['kind']} {c['year']} archived {c['archived_at']}")


def main(argv):
    from backend.common.common import ROOT, atomic_write_json

    if "--import-archive" in argv:
        import_archive(ROOT)
    result = build(ROOT)
    atomic_write_json(result, ROOT / OUTPUT)
    for v in result["vintages"]:
        print(
            f"{v['available_at']} ({v['evidence']}): {v['period']} change {v['change']:+.1f} million bbl, {len(v['countries'])} countries"
        )
    print(
        f"{len(result['vintages'])} verified vintages; earliest {result['earliest_verified']}; "
        f"{len(result['unverified_releases'])} scheduled releases without a snapshot; {len(result['skipped'])} instants skipped"
    )


if __name__ == "__main__":
    main(sys.argv[1:])

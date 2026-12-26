"""Versioned official lists. Exact valid IMO matches only; no fuzzy names."""

import csv
import hashlib
import io
import json
import os
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import certifi
from .core import digest, imo_number, stamp, utcnow

from backend.common.data_providers import collection_url


def parse_uk(content):
    text = content.decode("utf-8-sig")
    lines = text.splitlines(keepends=True)
    header = next(
        (
            i
            for i, line in enumerate(lines)
            if "Unique ID" in line and "Designation Type" in line
        ),
        None,
    )
    if header is None:
        raise ValueError("UK list header changed")
    reader = csv.DictReader(io.StringIO("".join(lines[header:])))
    entries = []
    for r in reader:
        if r.get("Designation Type", "").strip().lower() != "ship":
            continue
        for raw in re.findall(r"(?<!\d)\d{7}(?!\d)", r.get("IMO number", "")):
            if imo_number(raw):
                entries.append(
                    {
                        "imo": raw,
                        "reference_id": r["Unique ID"],
                        "name": r.get("Name 6", ""),
                        "program": r.get("Regime Name", ""),
                        "designation_date": r.get("Date Designated"),
                    }
                )
    if not entries:
        raise ValueError("UK list contains no valid vessel identifiers")
    return list({(e["imo"], e["reference_id"]): e for e in entries}.values())


def parse_ofac(content):
    root = ET.fromstring(content)
    for element in root.iter():
        element.tag = element.tag.split("}")[-1]
    entries = []
    for e in root.findall("sdnEntry"):
        if e.findtext("sdnType", "").lower() != "vessel":
            continue
        ids = [
            x.findtext("idNumber", "")
            for x in e.findall("./idList/id")
            if "imo" in x.findtext("idType", "").lower()
        ]
        # OFAC uses "Vessel Registration Identification" for IMO identifiers.
        ids += [
            x.findtext("idNumber", "")
            for x in e.findall("./idList/id")
            if "vessel registration" in x.findtext("idType", "").lower()
        ]
        for text in ids:
            for raw in re.findall(r"(?<!\d)\d{7}(?!\d)", text):
                if imo_number(raw):
                    entries.append(
                        {
                            "imo": raw,
                            "reference_id": e.findtext("uid"),
                            "name": e.findtext("lastName"),
                            "program": ", ".join(
                                x.text or "" for x in e.findall("./programList/program")
                            ),
                        }
                    )
    if not entries:
        raise ValueError("OFAC list contains no valid vessel identifiers")
    return list({(e["imo"], e["reference_id"]): e for e in entries}.values())


def parse_eu(content):
    """Extract only the targeted-vessel table in official English Annex XLII HTML.

    Deliberately reject PDF, amendments, financial lists and challenge pages.
    The full consolidated regulation is required; deletions are never inferred
    by merging amendment fragments. Exact column/heading checks fail closed.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(content, "html.parser")
    document = " ".join(soup.stripped_strings)
    if (
        "02014R0833" not in document
        or not re.search(r"(?:No\s*)?833/2014", document)
        or "Article 3s" not in document
    ):
        raise ValueError("EU consolidated regulation identity missing")
    headings = [
        element
        for element in soup.find_all(["p", "h1", "h2", "h3", "h4", "div"])
        if " ".join(element.stripped_strings) == "ANNEX XLII"
    ]
    if not any(
        " ".join(element.stripped_strings) == "ANNEX XLI"
        for element in soup.find_all(["p", "h1", "h2", "h3", "h4"])
    ):
        raise ValueError("EU full consolidated annex context missing")
    entries, tables = [], set()
    for heading in headings:
        table = heading.find_next("table")
        if table is None or id(table) in tables:
            continue
        preceding = next(
            (
                element
                for element in table.find_all_previous(["p", "h1", "h2", "h3", "h4"])
                if re.fullmatch(r"ANNEX [IVXLCDM]+", " ".join(element.stripped_strings))
            ),
            None,
        )
        if preceding is None or " ".join(preceding.stripped_strings) != "ANNEX XLII":
            raise ValueError("EU table outside Annex XLII")
        rows = table.find_all("tr")
        header_index = None
        columns = None
        for index, row in enumerate(rows):
            cells = [
                " ".join(c.stripped_strings).strip().lower()
                for c in row.find_all(["th", "td"], recursive=False)
            ]
            if "imo number" in cells and ("name of vessel" in cells or "name" in cells):
                header_index, columns = index, cells
                break
        if header_index is None:
            continue
        tables.add(id(table))
        imo_col = columns.index("imo number")
        name_col = (
            columns.index("name of vessel")
            if "name of vessel" in columns
            else columns.index("name")
        )
        for row in rows[header_index + 1 :]:
            cells = [
                " ".join(c.stripped_strings).strip()
                for c in row.find_all(["th", "td"], recursive=False)
            ]
            if not cells:
                continue
            if len(cells) != len(columns):
                raise ValueError("EU vessel table column count changed")
            raw = cells[imo_col]
            if not re.fullmatch(r"\d{7}", raw) or not imo_number(raw):
                raise ValueError("EU vessel table invalid IMO identifier")
            entries.append(
                {
                    "imo": raw,
                    "reference_id": "833/2014:XLII:" + cells[0],
                    "name": cells[name_col],
                    "program": "EU Regulation 833/2014 Article 3s / Annex XLII",
                }
            )
    if len(tables) != 1 or not entries:
        raise ValueError("EU Annex XLII table missing or ambiguous")
    if len({e["imo"] for e in entries}) != len(entries):
        raise ValueError("EU Annex XLII duplicate IMO identifier")
    return entries


EVIDENCE = "data/raw/sanctions"  # <root>/data/raw/sanctions/<authority>/<payload_sha256>: each distinct raw list once


def payload_path(root, authority, sha):
    return Path(root) / EVIDENCE / authority / sha


def keep_payload(root, authority, content):
    """Keep the raw list as an evidence file named by its SHA-256 (written once, verified); return the SHA-256."""
    sha = hashlib.sha256(content).hexdigest()
    path = payload_path(root, authority, sha)
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
        return sha
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{sha}.{os.getpid()}.tmp")
    tmp.write_bytes(content)
    if hashlib.sha256(tmp.read_bytes()).hexdigest() != sha:
        tmp.unlink()
        raise ValueError("sanctions evidence file did not verify after writing")
    os.replace(tmp, path)
    return sha


def offload_payloads(db):
    """Move payloads still stored in rows (written before storage migration 0002) to their evidence files, one row
    per heavy transaction (reading one whole list needs more than the light memory limit). Returns rows moved."""
    moved = 0
    for row in db.rows(
        "SELECT id, authority FROM sanctions WHERE payload IS NOT NULL ORDER BY fetched_at"
    ):
        with db.write(heavy=True) as con:
            found = con.execute(
                "SELECT payload FROM sanctions WHERE id = ? AND payload IS NOT NULL",
                [row["id"]],
            ).fetchall()
            if not found:
                continue
            sha = keep_payload(db.root, row["authority"], bytes(found[0][0]))
            con.execute(
                "UPDATE sanctions SET payload = NULL, payload_sha256 = ? WHERE id = ?",
                [sha, row["id"]],
            ).fetchall()
        moved += 1
    return moved


def save_list(db, authority, content, fetched_at, url):
    """Record one retrieval of a list: its parsed vessel entries and evidence reference as a row (every retrieval, so
    collection times and staleness stay exact) and the raw list as an evidence file kept once per distinct content.
    Unchanged re-fetches add a small row and no payload."""
    entries = {"uk": parse_uk, "ofac": parse_ofac, "eu": parse_eu}[authority](content)
    sha = keep_payload(db.root, authority, content)
    sid = digest(
        {"authority": authority, "content_hash": sha, "fetched_at": fetched_at}
    )
    offload_payloads(db)
    with db.write() as con:
        con.execute(
            "INSERT OR IGNORE INTO sanctions (id, authority, fetched_at, source_url, payload, entries, payload_sha256) "
            "VALUES (?,?,?,?,NULL,?,?)",
            [sid, authority, fetched_at, url, json.dumps(entries), sha],
        ).fetchall()
    return len(entries)


def refresh(db, config, now):
    status = {}
    for authority, rule in config["sanctions"].items():
        previous = next(
            iter(
                db.rows(
                    "SELECT fetched_at FROM sanctions WHERE authority=? ORDER BY fetched_at DESC LIMIT 1",
                    [authority],
                )
            ),
            None,
        )
        if not rule["enabled"]:
            status[authority] = {"status": "unavailable", "detail": rule.get("reason")}
            continue
        if (
            previous
            and (stamp(now) - stamp(previous["fetched_at"])).total_seconds() < 86400
        ):
            status[authority] = {
                "status": "cached",
                "fetched_at": previous["fetched_at"],
            }
            continue
        try:
            request = urllib.request.Request(
                rule["url"],
                headers={"User-Agent": "OilDataResearch/experimental-ais-pilot"},
            )
            # The host CA file cannot verify OFAC's chain; certifi can.
            collection_url(rule["url"])
            with urllib.request.urlopen(
                request,
                timeout=30,
                context=ssl.create_default_context(cafile=certifi.where()),
            ) as response:
                content = response.read(100_000_001)
            if len(content) > 100_000_000:
                raise ValueError("list exceeds download size limit")
            fetched_at = max(stamp(now), stamp(utcnow())).isoformat()
            count = save_list(db, authority, content, fetched_at, rule["url"])
            status[authority] = {
                "status": "refreshed",
                "entries": count,
                "fetched_at": fetched_at,
            }
        except Exception as exc:
            # Preserve last good snapshot. No credentials or arbitrary response bodies.
            status[authority] = {
                "status": "refresh_failed",
                "detail": type(exc).__name__,
                "last_success_at": previous["fetched_at"] if previous else None,
            }
    return status


def screen(db, result):
    snapshots, status = {}, {}
    for authority in result["rule_parameters"]["sanctions"]:
        # Never the raw payload: readers run under the light memory limit.
        row = next(
            iter(
                db.rows(
                    "SELECT id, fetched_at, source_url, entries FROM sanctions "
                    "WHERE authority=? AND fetched_at<=? ORDER BY fetched_at DESC LIMIT 1",
                    [authority, result["as_of"]],
                )
            ),
            None,
        )
        if row is None:
            status[authority] = {"status": "not_screened_no_snapshot"}
            continue
        age = (
            stamp(result["as_of"]) - stamp(row["fetched_at"])
        ).total_seconds() / 86400
        status[authority] = {
            "status": "stale" if age > 7 else "available",
            "fetched_at": row["fetched_at"],
            "snapshot_id": row["id"],
            "source_url": row["source_url"],
            "vessel_identifier_count": len(
                {e["imo"] for e in json.loads(row["entries"])}
            ),
            "note": "Membership in this retrieved list; not historical designation status or a compliance determination.",
        }
        snapshots[authority] = (row, json.loads(row["entries"]))
    matches = []
    observed = {
        (p["mmsi"], p["imo"])
        for p in result["positions"]
        if p["zone"] != "outside" and p["imo"]
    }
    for authority, (row, entries) in snapshots.items():
        for mmsi, imo in sorted(observed):
            for e in entries:
                if e["imo"] == imo:
                    matches.append(
                        dict(
                            e,
                            authority=authority,
                            mmsi=mmsi,
                            snapshot_id=row["id"],
                            source_url=row["source_url"],
                            snapshot_fetched_at=row["fetched_at"],
                            stale=status[authority]["status"] == "stale",
                            match_basis="exact_valid_IMO_AIS_identity_unverified",
                        )
                    )
    return {
        "coverage": status,
        "matches": matches,
        "unmatched_means_clear": False,
        "missing_imo_vessels": len(
            {
                p["mmsi"]
                for p in result["positions"]
                if p["zone"] != "outside" and not p["imo"]
            }
        ),
    }

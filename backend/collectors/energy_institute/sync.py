"""Check official EI downloads monthly; validate before atomic publication."""

from pathlib import Path
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import sys
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from backend.common.common import ROOT, atomic_write_json
from backend.storage.path_io import atomic_write_bytes
from backend.common.file_lock import locked
from backend.common.source_hold import clear_hold, set_hold
from backend.collectors.energy_institute.workbook import parse
from backend.collectors.energy_institute.oil_trade import (
    parse_trade,
    check as check_trade,
)

from backend.common.data_providers import require

INDEX = "https://www.energyinst.org/statistical-review/resources-and-data-downloads"
PARSER_VERSION = 4
CLEAN = "data/clean/energy_institute/annual.json"
# Annual inter-area oil trade from the same current workbook; never part of the country catalog.
TRADE_CLEAN = "data/clean/energy_institute/oil_trade.json"
PRIMARY_URL = "https://www.energyinst.org/__data/assets/excel_doc/0003/1810155/EI-Stats-Review-All-Data-2024.xlsx"
PRIMARY_CLEAN = "data/clean/energy_institute/primary_energy_2024.json"


class WorkbookAccessRequired(ValueError):
    """The current workbook requires the publisher's download flow."""


def official(url):
    p = urlparse(url)
    if (
        p.scheme != "https"
        or p.hostname not in ("energyinst.org", "www.energyinst.org")
        or p.username
        or p.password
    ):
        raise ValueError("EI downloads must use an official HTTPS Energy Institute URL")
    return url


def discover(html):
    """Inspect download links only, never parse rendered data tables."""
    soup = BeautifulSoup(html, "html.parser")
    # Current releases can use an email/download dialog rather than a public asset.
    gated = soup.find(attrs={"data-report-type": "all-data-xlsx"})
    if gated is not None and not any(".xlsx" in str(v) for v in gated.attrs.values()):
        raise WorkbookAccessRequired(
            "Current EI all-data XLSX requires browser download; import with --workbook PATH (archive fallback refused)"
        )
    candidates = []
    for tag in soup.find_all(True):
        for value in tag.attrs.values():
            if not isinstance(value, str):
                continue
            for path in re.findall(
                r"(?:https://[^\s\"<>]+|/[^\s\"<>]+)\.xlsx(?:\?[^\s\"<>]*)?", value
            ):
                url = official(urljoin(INDEX, path))
                context = (path + " " + tag.get_text(" ", strip=True)).lower()
                if any(
                    w in context
                    for w in ("glossary", "tracker", "narrow", "panel", "consolidated")
                ):
                    continue
                if not any(
                    w in context
                    for w in ("all-data", "all_data", "statistical", "stats-review")
                ):
                    continue
                # The current overview precedes archive links. Never rank asset IDs
                # or an archived filename year above an undated current workbook.
                label = tag.get_text(" ", strip=True).lower()
                score = 2 if label == "statistical review of world energy data" else 1
                candidates.append((score, url))
    if not candidates:
        raise ValueError(
            "Official all-data XLSX link not found; source layout may have changed"
        )
    return max(candidates, key=lambda item: item[0])[1]


def get(session, url, headers=None):
    # Validate every redirect, not just the original download URL.
    for _ in range(6):
        require("energy_institute")
        r = session.get(
            official(url),
            headers=headers or {},
            timeout=(15, 120),
            allow_redirects=False,
        )
        if r.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, r.headers["Location"])
            continue
        r.raise_for_status()
        return r
    raise ValueError("Too many EI redirects")


def sync(
    root=ROOT,
    *,
    force=False,
    url=None,
    session=None,
    now=None,
    workbook=None,
    primary=False,
):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    session = session or requests.Session()
    session.headers.update(
        {
            "User-Agent": "EnergyHistoryCollector/1.0 (official annual statistical datasets)"
        }
    )
    with locked(root, "energy_institute"):
        state_path = root / (
            "state/energy_institute_primary_2024.json"
            if primary
            else "state/energy_institute.json"
        )
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        clean = root / (PRIMARY_CLEAN if primary else CLEAN)
        trade = root / TRADE_CLEAN
        valid_trade = primary or (
            hashlib.sha256(trade.read_bytes()).hexdigest() == state.get("trade_sha256")
            if trade.exists()
            else state.get("trade_sha256") is None
        )
        valid_clean = (
            valid_trade
            and clean.exists()
            and hashlib.sha256(clean.read_bytes()).hexdigest()
            == state.get("clean_sha256")
        )
        raw_path = (
            root
            / "data/raw/energy_institute"
            / f"{state.get('raw_sha256', 'missing')}.xlsx"
        )
        raw = raw_path.read_bytes() if raw_path.exists() else None
        valid_raw = raw is not None and hashlib.sha256(raw).hexdigest() == state.get(
            "raw_sha256"
        )
        local = (
            Path(workbook).resolve()
            if workbook
            else Path(state["local_workbook"])
            if state.get("local_workbook")
            else None
        )
        local_raw = local.read_bytes() if local and local.is_file() else None
        local_sha = (
            hashlib.sha256(local_raw).hexdigest() if local_raw is not None else None
        )
        # A remembered download is watched independently from the latest remote
        # workbook. Otherwise a remote update makes the old local file look new.
        watched_sha = state.get("local_workbook_sha256", state.get("raw_sha256"))
        if (
            "local_workbook_sha256" not in state
            and local_sha is not None
            and (root / "data/raw/energy_institute" / f"{local_sha}.xlsx").exists()
        ):
            # Migrate an already-imported older local file after a remote refresh.
            watched_sha = local_sha
        local_changed = local_sha is not None and local_sha != watched_sha
        last = (
            datetime.fromisoformat(state["checked_at"])
            if state.get("checked_at")
            else None
        )
        if (
            not force
            and not url
            and not workbook
            and not local_changed
            and valid_raw
            and valid_clean
            and state.get("parser_version") == PARSER_VERSION
            and last
            and (primary or 0 <= (now - last).total_seconds() < 30 * 86400)
        ):
            print(
                "Energy Institute: monthly check not due; cached annual history retained"
            )
            if local_sha is not None and "local_workbook_sha256" not in state:
                state["local_workbook_sha256"] = local_sha
                atomic_write_json(state, state_path)
            return state
        response = None
        imported_local = bool(workbook or (not url and local_changed))
        if imported_local:
            if local_raw is None:
                raise ValueError("Local workbook does not exist")
            selected = official(
                url
                or (state.get("url") if local_sha == state.get("raw_sha256") else None)
                or (PRIMARY_URL if primary else INDEX)
            )
            raw = local_raw
        elif (
            valid_raw
            and not force
            and not url
            and (not valid_clean or state.get("parser_version") != PARSER_VERSION)
        ):
            selected = official(state["url"])
        elif (
            not force
            and not url
            and not valid_raw
            and local_sha == state.get("raw_sha256")
            and local_raw is not None
        ):
            selected = official(state["url"])
            raw = local_raw
        else:
            selected = (
                official(url)
                if url
                else PRIMARY_URL
                if primary
                else discover(get(session, INDEX).text)
            )
            headers = {}
            if valid_raw and selected == state.get("url"):
                headers = {
                    k: v
                    for k, v in [
                        ("If-None-Match", state.get("etag")),
                        ("If-Modified-Since", state.get("last_modified")),
                    ]
                    if v
                }
            response = get(session, selected, headers)
            if response.status_code == 304:
                if not valid_raw:
                    raise ValueError("304 without valid cached workbook")
            else:
                raw = response.content
        sha = hashlib.sha256(raw).hexdigest()
        if (
            sha != state.get("raw_sha256")
            or not valid_raw
            or not valid_clean
            or state.get("parser_version") != PARSER_VERSION
            or selected != state.get("url")
        ):
            payload = (
                parse(raw, selected, primary_only=True)
                if primary
                else parse(raw, selected)
            )
            payload["raw_sha256"] = sha
            # Validate the adapter contract before replacing the last successful file.
            from backend.collectors.energy_institute.adapter import load

            content = json.dumps(
                payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            list(load(content))
            trade_payload = (
                None
                if primary
                else parse_trade(raw, selected, edition=payload["edition"])
            )
            if trade_payload is not None:
                trade_payload["raw_sha256"] = sha
                trade_content = json.dumps(
                    trade_payload,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode()
                check_trade(trade_content)
            atomic_write_bytes(root / "data/raw/energy_institute" / f"{sha}.xlsx", raw)
            if trade_payload is not None:
                atomic_write_bytes(trade, trade_content)
            elif not primary and trade.exists():
                trade.unlink()  # never keep a previous edition's trade beside new history
            atomic_write_bytes(clean, content)
            print(
                f"Energy Institute: parsed {len(payload['series'])} country histories"
                + (
                    f", {len(trade_payload['records'])} oil trade records"
                    if trade_payload
                    else ""
                )
            )
        else:
            print("Energy Institute: workbook unchanged; parsing skipped")
        previous = state
        network_checked = response is not None or imported_local
        unchanged_source = sha == previous.get(
            "raw_sha256"
        ) and selected == previous.get("url")
        state = dict(
            local_workbook=str(local) if local else None,
            local_workbook_sha256=local_sha
            if local_sha is not None
            else previous.get("local_workbook_sha256"),
            url=selected,
            checked_at=now.isoformat()
            if network_checked
            else previous.get("checked_at"),
            last_upstream_success_at=now.isoformat()
            if response is not None
            else previous.get("last_upstream_success_at"),
            processed_at=now.isoformat(),
            raw_sha256=sha,
            clean_sha256=hashlib.sha256(clean.read_bytes()).hexdigest(),
            parser_version=PARSER_VERSION,
            **(
                {}
                if primary
                else {
                    "trade_sha256": hashlib.sha256(trade.read_bytes()).hexdigest()
                    if trade.exists()
                    else None
                }
            ),
            etag=response.headers.get(
                "ETag", previous.get("etag") if response.status_code == 304 else None
            )
            if response
            else previous.get("etag")
            if unchanged_source
            else None,
            last_modified=response.headers.get(
                "Last-Modified",
                previous.get("last_modified") if response.status_code == 304 else None,
            )
            if response
            else previous.get("last_modified")
            if unchanged_source
            else None,
        )
        atomic_write_json(state, state_path)
        return state


def check_current(
    root=ROOT, *, force=False, url=None, workbook=None, session=None, now=None
):
    """Throttle failed release checks too, while keeping the failure visible."""
    require("energy_institute", root)
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    health_path = root / "state/energy_institute_health.json"
    health = json.loads(health_path.read_text()) if health_path.exists() else {}
    state_path = root / "state/energy_institute.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    local = Path(state["local_workbook"]) if state.get("local_workbook") else None
    changed = (
        local
        and local.is_file()
        and hashlib.sha256(local.read_bytes()).hexdigest()
        != state.get("local_workbook_sha256")
    )
    raw = (
        root
        / "data/raw/energy_institute"
        / f"{state.get('raw_sha256', 'missing')}.xlsx"
    )
    clean = root / CLEAN
    valid_cache = (
        state.get("parser_version") == PARSER_VERSION
        and raw.exists()
        and clean.exists()
        and hashlib.sha256(raw.read_bytes()).hexdigest() == state.get("raw_sha256")
        and hashlib.sha256(clean.read_bytes()).hexdigest() == state.get("clean_sha256")
    )
    if (
        not force
        and not url
        and not workbook
        and not changed
        and valid_cache
        and health.get("status") == "error"
        and health.get("checked_at")
    ):
        elapsed = (now - datetime.fromisoformat(health["checked_at"])).total_seconds()
        if 0 <= elapsed < 30 * 86400:
            raise ValueError(
                "EI release check remains unavailable; retry deferred for 30 days. "
                + health["detail"]
            )
    try:
        result = sync(
            root, force=force, url=url, workbook=workbook, session=session, now=now
        )
    except Exception as exc:
        restricted = isinstance(exc, WorkbookAccessRequired) or (
            isinstance(exc, requests.HTTPError)
            and exc.response is not None
            and exc.response.status_code in (401, 403)
        )
        atomic_write_json(
            dict(
                status="permission_required" if restricted else "error",
                checked_at=now.isoformat(),
                detail=str(exc),
            ),
            health_path,
        )
        if restricted:
            set_hold(
                root,
                "energy_institute",
                now + timedelta(hours=72),
                kind="manual_import",
                now=now,
                reason=str(exc),
            )
        raise
    clear_hold(root, "energy_institute")
    atomic_write_json(dict(status="ok", checked_at=result["checked_at"]), health_path)
    return result


def sync_primary(root=ROOT, *, force=False, workbook=None, session=None, now=None):
    """Optional frozen archive, with throttled failures and explicit availability."""
    require("energy_institute", root)
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    health_path = root / "state/energy_institute_primary_health.json"
    health = json.loads(health_path.read_text()) if health_path.exists() else {}
    manifest_path = root / "state/energy_institute_primary_2024.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    watched = (
        Path(manifest["local_workbook"]) if manifest.get("local_workbook") else None
    )
    changed = (
        watched
        and watched.is_file()
        and hashlib.sha256(watched.read_bytes()).hexdigest()
        != manifest.get("local_workbook_sha256")
    )
    repair = manifest and (
        manifest.get("parser_version") != PARSER_VERSION
        or not (root / PRIMARY_CLEAN).exists()
        or hashlib.sha256((root / PRIMARY_CLEAN).read_bytes()).hexdigest()
        != manifest.get("clean_sha256")
    )
    if (
        not force
        and not workbook
        and not changed
        and not repair
        and health.get("status") == "error"
        and health.get("checked_at")
    ):
        elapsed = (now - datetime.fromisoformat(health["checked_at"])).total_seconds()
        if 0 <= elapsed < 30 * 86400:
            return health
    try:
        state = sync(
            root, force=force, workbook=workbook, session=session, now=now, primary=True
        )
        health = dict(
            status="ok",
            checked_at=state["checked_at"],
            detail="Frozen 2024 primary energy archive; separate from TES",
        )
    except Exception as exc:
        health = dict(
            status="error",
            checked_at=now.isoformat(),
            detail=str(exc),
            manual_action="Download the official 2024 data archive and import with --primary-workbook PATH. Previous validated data retained.",
        )
        print(f"Energy Institute primary archive unavailable: {exc}", file=sys.stderr)
        if workbook:
            raise
    finally:
        atomic_write_json(health, health_path)
    return health


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--force",
        action="store_true",
        help="Check now; unchanged bytes still skip parsing",
    )
    p.add_argument(
        "--url",
        help="Explicit official all-data XLSX URL (for reviewed release changes)",
    )
    p.add_argument(
        "--workbook",
        type=Path,
        help="Import a manually downloaded official workbook; remember its path for changed-file detection",
    )
    p.add_argument(
        "--primary-workbook",
        type=Path,
        help="Import the official 2024 archive as separate historical primary energy consumption",
    )
    args = p.parse_args()
    try:
        sync_primary(force=args.force, workbook=args.primary_workbook)
        check_current(force=args.force, url=args.url, workbook=args.workbook)
    except Exception as exc:
        print(
            f"Energy Institute sync failed; previous snapshot retained: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1)

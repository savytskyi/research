"""Official national customs feeds; retain native geography and annual vintages."""

import calendar
import csv
import io
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from backend.collectors.comtrade.mapping import PRODUCTS
from backend.collectors.petroleum_trade.normalize import number, record
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.quota import (
    Limit,
    Quota,
    QuotaExhausted,
    SyncStateCorrupt,
    COMPLETE,
    PARTIAL_BUDGET,
    PARTIAL_QUOTA,
    ERROR,
    retry_after,
    status_code,
)

from backend.common.data_providers import collection_url

KCS = "https://apis.data.go.kr/1220000/nitemtrade/getNitemtradeList"
# data.go.kr development account: 10,000 calls/day; stop locally at 9,000 (KCS_DAILY_REQUEST_CAP).
KCS_DAILY_ALLOWANCE = 10000


def kcs_quota_error(response):
    """'daily' / 'rate' when data.go.kr reports a quota error (HTTP 429 or gateway codes 22/23)."""
    if status_code(response) == 429:
        return (
            "rate"
            if (retry_after(getattr(response, "headers", None)) or 0) <= 5
            else "daily"
        )
    content = getattr(response, "content", b"")
    if (
        not isinstance(content, bytes)
        or b"LIMITED_NUMBER_OF_SERVICE_REQUESTS" not in content
        and b"<returnReasonCode>2" not in content
    ):
        return None
    if b"PER_SECOND" in content or b"<returnReasonCode>23<" in content:
        return "rate"
    if (
        b"LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS" in content
        or b"<returnReasonCode>22<" in content
    ):
        return "daily"
    return None


def japan(content, task, config):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    # Historical official CSVs use "Apl" for April (verified 2016 vintage).
    if reader.fieldnames:
        reader.fieldnames = [name.replace("-Apl", "-Apr") for name in reader.fieldnames]
    totals = task.get("scope") == "totals"
    required = {
        "Exp or Imp",
        "Year",
        "HS",
        "Unit1",
        "Unit2",
        *[
            f"{field}-{month}"
            for month in calendar.month_abbr[1:]
            for field in ("Quantity1", "Quantity2", "Value")
        ],
    }
    if not totals:
        required.add("Country")
    if not required <= set(reader.fieldnames or []):
        raise ValueError("Japan CSV schema changed")
    if totals and "Country" in reader.fieldnames:
        raise ValueError("Japan denominator is not national totals")
    rows = []
    seen = set()
    for native in reader:
        code = native["HS"].strip(" '")
        # Chapter-level confidential/unallocated buckets are not tariff lines.
        if re.fullmatch(r"\d{2}X{6}[A-Z]", code):
            continue
        if not re.fullmatch(r"\d{9}", code):
            raise ValueError("Invalid Japan statistical code")
        if native["Year"] != str(task["year"]) or native["Exp or Imp"] != (
            "2" if task["flow"] == "imports" else "1"
        ):
            raise ValueError("Japan year/direction mismatch")
        if code[:6] not in PRODUCTS:
            continue
        key = (code, "WORLD" if totals else native["Country"])
        if key in seen:
            raise ValueError("Duplicate Japan national tariff/partner row")
        seen.add(key)
        ref = (
            {"iso2": "WORLD", "name": "World"}
            if totals
            else config["japan"]["countries"].get(native["Country"])
        )
        if ref is None:
            raise ValueError("Japan country reference requires update")
        for month in range(1, task["last_month"] + 1):
            period = f"{task['year']}-{month:02d}"
            if period < config["start"]:
                continue
            product = PRODUCTS[code[:6]][0]
            profiles = [
                p
                for p in config["japan"].get("classification_profiles", [])
                if p["flow"] == task["flow"] and p["valid_from"][:7] <= period
            ]
            profile = max(profiles, key=lambda p: p["valid_from"]) if profiles else None
            if profile:
                product = profile["codes"].get(code, product)
            elif (
                task["flow"] == "imports"
                and period >= config["japan"]["imports_detail_valid_from"]
            ):
                product = config["japan"]["imports_detail"].get(code, product)
            suffix = calendar.month_abbr[month]
            measures = {"trade_value": number(native[f"Value-{suffix}"])}
            units = {"trade_value": "thousand JPY"}
            for n in (1, 2):
                unit = native[f"Unit{n}"].strip()
                if unit:
                    if unit not in ("KG", "MT", "KL"):
                        raise ValueError("Unverified Japan petroleum quantity unit")
                    measures[f"quantity{n}"] = number(native[f"Quantity{n}-{suffix}"])
                    units[f"quantity{n}"] = unit
            r = record(
                "Japan Customs",
                "JP",
                ref["iso2"] or "JP-native:" + native["Country"],
                ref["name"],
                period,
                code,
                product,
                task["flow"],
                measures,
                units,
                published_at=task["published_at"],
                release_status=task["release_status"],
                source_url=task["url"],
            )
            if profile:
                r["classification_source"] = profile["url"]
                r["classification_sha256"] = profile["sha256"]
            if not ref["iso2"]:
                r["partner_kind"] = "excluded"
            if totals:
                r["partner_kind"] = "total"
            rows.append(r)
    if not rows:
        raise ValueError("Japan file has no supported petroleum observations")
    return rows


def discover_japan(content, base, scope="bilateral"):
    found = []
    for block in BeautifulSoup(content, "html.parser").select(
        ".stat-resource_list-main"
    ):
        text = block.get_text(" ", strip=True)
        if scope == "totals":
            if "Values by Commodity" not in text or "Customs by" in text:
                continue
        elif (
            "Chapter 25-27" not in text
            or "Commodity by Country" not in text
            or "Customs by" in text
        ):
            continue
        match = re.search(r"Survey date\s*(\d{4})([A-Z][a-z]{2})\.", text)
        published = re.search(r"Update date\s*(\d{4}-\d{2}-\d{2})", text)
        link = next(
            (
                a
                for a in block.find_all("a", href=True)
                if a.get_text(strip=True) == "CSV"
            ),
            None,
        )
        if link is None and "PDF" in text:
            continue  # Unsupported historical PDF tables.
        if not match or not published or link is None:
            raise ValueError("Japan release metadata changed")
        flow = (
            "imports"
            if "/ Import" in text
            else "exports"
            if "/ Export" in text
            else None
        )
        if flow is None:
            raise ValueError("Japan flow missing")
        url = urljoin(base, link["href"])
        if urlparse(url).hostname != "www.e-stat.go.jp" or "/file-download" not in url:
            raise ValueError("Unexpected Japan download host")
        year = int(match[1])
        month = list(calendar.month_abbr).index(match[2])
        prefix = "japan-totals" if scope == "totals" else "japan"
        found.append(
            dict(
                id=f"{prefix}-{flow}-{year}",
                source="Japan Customs",
                url=url,
                year=year,
                last_month=month,
                flow=flow,
                scope=scope,
                published_at=published[1],
                release_status=text.split(" by ")[-1].split(")")[0],
            )
        )
    return found


def korea(content, task, config):
    tree = ET.fromstring(content)
    if tree.findtext(".//resultCode") != "00":
        raise ValueError("KCS API did not return success")
    items = tree.findall(".//item")
    count = tree.findtext(".//totalCount")
    if count is not None and int(count) != len(items):
        raise ValueError("Incomplete KCS response; pagination required")
    rows = []
    seen = set()
    for item in items:
        n = {child.tag: child.text or "" for child in item}
        if n.get("year") == "총계":
            continue  # Range total, never monthly data.
        period = n.get("year", "").replace(".", "").replace(" ", "")
        if not re.fullmatch(r"\d{6}", period) or period != task["period"].replace(
            "-", ""
        ):
            raise ValueError("KCS period mismatch")
        code = n.get("hsCd", "")
        partner = n.get("statCd", "")
        if code != task["code"] or partner != task["partner"]:
            raise ValueError("KCS query dimension mismatch")
        if (period, code, partner) in seen:
            raise ValueError("Duplicate KCS monthly row")
        seen.add((period, code, partner))
        for flow, prefix in [("imports", "imp"), ("exports", "exp")]:
            profile = next(
                (
                    p
                    for p in config.get("korea", {}).get("classification_profiles", [])
                    if p["year"] == int(task["period"][:4])
                ),
                None,
            )
            ref = profile["codes"].get(code) if profile else None
            if len(code) == 10 and not ref:
                raise ValueError("KCS national code/year classification unverified")
            rows.append(
                record(
                    "Korea Customs",
                    "KR",
                    partner,
                    n.get("statCdCntnKor1", partner),
                    task["period"],
                    code,
                    ref["product"] if ref else PRODUCTS[code][0],
                    flow,
                    {
                        "net_weight": number(n.get(prefix + "Wgt")),
                        "trade_value": number(n.get(prefix + "Dlr")),
                    },
                    {"net_weight": "KG", "trade_value": "USD"},
                    source_url=KCS,
                    published_at=None,
                    release_status="revisable",
                )
            )
            if ref:
                rows[-1].update(
                    classification="HSK10",
                    code_label=ref["label"],
                    classification_source=profile["source"],
                    classification_sha256=profile["sha256"],
                )
    return rows


def india(content, task, config):
    soup = BeautifulSoup(content, "html.parser")
    text = soup.get_text(" ", strip=True)
    direction = re.search(
        r"\b(Import|Export)\s*::\s*Commodity wise all Countries", text, re.I
    )
    if not direction or direction[1].lower() + "s" != task["flow"]:
        raise ValueError("India direction mismatch or missing response direction")
    table = soup.select_one("#example1")
    if table is None:
        raise ValueError("India monthly report absent; not zero")
    commodity = re.search(
        r"Commodity:\s*(\d+)\s+(.*?)\s*Unit:\s*(.*?)\s*Report Dated:", text, re.S
    )
    if not commodity or commodity[1] != task["code"]:
        raise ValueError("India commodity mismatch")
    headers = [c.get_text(" ", strip=True) for c in table.select("thead th")]
    year, month = map(int, task["period"].split("-"))
    expected = f"{calendar.month_abbr[month]}-{year}"
    if (
        len(headers) != 8
        or headers[1] != "Country"
        or not headers[3].startswith(expected)
    ):
        raise ValueError("India monthly columns changed; cumulative totals excluded")
    value_report = task["measure"] == "trade_value"
    if ("Values in US $ Million" if value_report else "Values in Quantity") not in text:
        raise ValueError("India requested measure mismatch")
    unit = "million USD" if value_report else commodity[3].strip()
    if not value_report and unit not in ("KGS", "TON"):
        raise ValueError("India physical unit not verified")
    ref = config["india"]["codes"].get(task["code"])
    if len(task["code"]) == 8:
        if (
            not ref
            or task["period"] < ref["valid_from"]
            or task["period"] > ref.get("valid_to", "9999-12")
        ):
            raise ValueError("India code outside verified validity")
        if not value_report and unit != ref["unit"]:
            raise ValueError("India published unit changed")
    product = ref["product"] if ref else PRODUCTS[task["code"]][0]
    update = re.search(r"Data last updated on:\s*(\d{2})/(\d{2})/(\d{4})", text)
    # Portal update is dissemination of this report vintage, not first publication.
    publication = f"{update[3]}-{update[2]}-{update[1]}" if update else None
    rows = []
    seen = set()
    from backend.markets.energy.countries import country

    for tr in table.select("tbody tr"):
        cells = [
            c.get_text(" ", strip=True) for c in tr.find_all("td", recursive=False)
        ]
        if not cells:
            continue
        total = len(cells) == 8 and cells[1] == "Total"
        if total:
            name = "World"
            partner = "WORLD"
            value = cells[3]
        else:
            if len(cells) != 8 or not cells[0].isdigit():
                raise ValueError("India country row changed")
            name = cells[1]
            value = cells[3]
            partner = config["india"]["countries"].get(name)
            if partner is None:
                try:
                    partner = country(name)["iso2"]
                except ValueError:
                    partner = "IN-native:" + name
        if partner in seen:
            raise ValueError("Duplicate India partner")
        seen.add(partner)
        r = record(
            "India TradeStat",
            "IN",
            partner,
            name,
            task["period"],
            task["code"],
            product,
            task["flow"],
            {task["measure"]: number(value.replace(",", ""))},
            {task["measure"]: unit},
            source_url=task["url"],
            published_at=publication,
            release_status=headers[3],
            publication_basis="portal vintage update date; first publication unknown",
        )
        r["code_label"] = commodity[2]
        r["partner_basis"] = (
            "country of consignment"
            if task["flow"] == "imports"
            else "customs-declared destination; last known destination not compiled"
        )
        r["partner_basis_source"] = (
            "https://www.dgciskol.gov.in/writereaddata/Downloads/20251010175904NMDS.pdf"
        )
        r["partner_kind"] = (
            "total"
            if total
            else "excluded"
            if partner.startswith("IN-native:")
            else "country"
        )
        rows.append(r)
    if not rows or not any(r["partner_kind"] == "total" for r in rows):
        raise ValueError("India published total missing")
    return rows


def india_tasks(config, now):
    # Portal exposes the current availability month. Never probe future months.
    last = config["india"].get(
        "latest_period", (now - timedelta(days=90)).strftime("%Y-%m")
    )
    current = int(last[:4]) * 12 + int(last[5:]) - 1
    first = (
        int(config["india"]["start"][:4]) * 12 + int(config["india"]["start"][5:]) - 1
    )
    for offset in range(current, first - 1, -1):
        year, month = divmod(offset, 12)
        period = f"{year}-{month + 1:02d}"
        codes = [
            c
            for c, r in config["india"]["codes"].items()
            if period >= r["valid_from"] and period <= r.get("valid_to", "9999-12")
        ]
        if not codes:
            codes = list(PRODUCTS)
        for code in codes:
            for flow in ("imports", "exports"):
                for measure in (
                    ("trade_value", "quantity") if len(code) == 8 else ("trade_value",)
                ):
                    yield dict(
                        id=f"india-{period}-{flow}-{code}-{measure}",
                        source="India TradeStat",
                        url=config["india"]["base"]
                        + ("import" if flow == "imports" else "export"),
                        period=period,
                        code=code,
                        flow=flow,
                        measure=measure,
                    )


def fetch_india(session, task):
    response = session.get(collection_url(task["url"]), timeout=(15, 45))
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")
    form = soup.find("form")
    token = form.find("input", attrs={"name": "_token"}) if form else None
    if token is None:
        raise ValueError("India session form unavailable")
    # Field prefixes differ between import and export; derive them from the form.
    fields = [x.get("name", "") for x in form.find_all(["input", "select"])]

    def field(suffix):
        matches = [
            f
            for f in fields
            if f.endswith(suffix)
            and not (suffix == "Year" and f.endswith("ReportYear"))
        ]
        if len(matches) != 1:
            raise ValueError("India form fields changed")
        return matches[0]

    data = {
        "_token": token["value"],
        field("HSCODE"): task["code"],
        field("Month"): str(int(task["period"][5:])),
        field("Year"): task["period"][:4],
        field("ReportVal"): "1" if task["measure"] == "trade_value" else "2",
        field("ReportYear"): "2",
    }
    response = session.post(collection_url(task["url"]), data=data, timeout=(15, 45))
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")
    # Session/CSRF tokens are irrelevant to public statistical evidence.
    for node in soup.select('input[name="_token"], meta[name="csrf-token"]'):
        node.decompose()
    return str(soup).encode()


def sync_national(
    root=ROOT,
    *,
    budget=4,
    transport=requests.get,
    now=None,
    session_factory=requests.Session,
):
    from backend.collectors.petroleum_trade.partitions import read, commit

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    config = read(root / "config/bilateral_trade.json", {})
    if not config:
        return {}
    manifest = read(
        root / "data/clean/petroleum_trade/manifest.json",
        {"schema_version": 1, "partitions": {}},
    )
    state_path = root / "state/bilateral_trade.json"
    state = read(state_path, {"japan_page": 1, "japan_tasks": {}})
    health = {
        name: dict(status=meta["status"], detail=meta["detail"])
        for name, meta in config["sources"].items()
    }
    try:
        # Refresh the latest release and advance one archive page each run.
        for page in dict.fromkeys([1, state["japan_page"]]):
            response = transport(
                collection_url(
                    config["japan"]["index"], provider="japan_customs", root=root
                ),
                params={"page": page},
                timeout=(15, 60),
            )
            response.raise_for_status()
            discovered = discover_japan(response.content, config["japan"]["index"])
            for task in discovered:
                if task["year"] < int(config["start"][:4]):
                    continue
                old = state["japan_tasks"].get(task["id"])
                if not old or (task["last_month"], task["published_at"]) > (
                    old["last_month"],
                    old["published_at"],
                ):
                    state["japan_tasks"][task["id"]] = task
            if page == state["japan_page"]:
                last = BeautifulSoup(response.content, "html.parser").select_one(
                    ".stat-paginate-last"
                )
                last_page = int(last.get("data-page", page)) if last else page
                state["japan_page"] = (
                    page + 1
                    if page < last_page
                    and any(t["year"] >= int(config["start"][:4]) for t in discovered)
                    else 1
                )
        atomic_write_json(state, state_path)
        if config["japan"].get("totals_index"):
            response = transport(
                collection_url(
                    config["japan"]["totals_index"], provider="japan_customs", root=root
                ),
                timeout=(15, 60),
            )
            response.raise_for_status()
            for task in discover_japan(
                response.content, config["japan"]["totals_index"], "totals"
            ):
                if task["year"] < int(config["start"][:4]):
                    continue
                old = state["japan_tasks"].get(task["id"])
                if not old or (task["last_month"], task["published_at"]) > (
                    old["last_month"],
                    old["published_at"],
                ):
                    state["japan_tasks"][task["id"]] = task
            atomic_write_json(state, state_path)
        candidates = []
        for task in state["japan_tasks"].values():
            old = manifest["partitions"].get(task["id"])
            if old:
                saved = json.loads((root / old["file"]).read_text())["task"]
                if (
                    all(
                        saved.get(k) == task.get(k)
                        for k in ("url", "published_at", "last_month", "release_status")
                    )
                    and old["checked_at"][:10]
                    > (now - timedelta(days=30)).date().isoformat()
                ):
                    continue
            candidates.append(task)
        candidates.sort(key=lambda t: (t["year"], t["published_at"]), reverse=True)
        for task in candidates[:budget]:
            response = transport(
                collection_url(task["url"], provider="japan_customs", root=root),
                timeout=(15, 60),
            )
            response.raise_for_status()
            rows = japan(response.content, task, config)
            commit(root, manifest, task, response.content, rows)
        health["Japan Customs"].update(
            status="partial" if candidates[budget:] else "ok",
            partitions=sum(
                e["source"] == "Japan Customs" for e in manifest["partitions"].values()
            ),
            planned_partitions=len(state["japan_tasks"]),
            detail=f"{len(state['japan_tasks'])} known year/direction archives from {config['start']}; latest vintage per year retained. Individual product/partner panels may have gaps.",
        )
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        health["Japan Customs"].update(
            status="error", detail=f"{detail}; cached partitions retained"
        )
    key = os.getenv("KCS_SERVICE_KEY", "")
    if key:
        quota = Quota(
            root,
            "kcs",
            (
                Limit(
                    "requests",
                    "day",
                    KCS_DAILY_ALLOWANCE,
                    int(os.getenv("KCS_DAILY_REQUEST_CAP", "9000")),
                ),
            ),
        )
        cursor = None
        quota_stop = None
        tasks = []
        kcs_budget = int(os.getenv("KCS_REQUEST_BUDGET") or budget)
        try:
            quota.begin()
            tasks = []
            current = now.year * 12 + now.month - 2
            first = int(config["start"][:4]) * 12 + int(config["start"][5:]) - 1
            for offset in range(current, first - 1, -1):
                year, month = divmod(offset, 12)
                period = f"{year}-{month + 1:02d}"
                profile = next(
                    (
                        p
                        for p in config.get("korea", {}).get(
                            "classification_profiles", []
                        )
                        if p["year"] == year
                    ),
                    None,
                )
                codes = list(profile["codes"]) if profile else list(PRODUCTS)
                detailed_prefixes = {c[:6] for c in codes}
                codes.extend(c for c in PRODUCTS if c not in detailed_prefixes)
                for partner in config["priority_partners"]:
                    for code in codes:
                        tasks.append(
                            dict(
                                id=f"kcs-{period}-{partner}-{code}",
                                source="Korea Customs",
                                url=KCS,
                                period=period,
                                partner=partner,
                                code=code,
                            )
                        )
            tasks.sort(
                key=lambda t: (
                    t["id"] in manifest["partitions"],
                    manifest["partitions"].get(t["id"], {}).get("checked_at", ""),
                )
            )
            recent = [
                t
                for t in tasks
                if t["id"] in manifest["partitions"]
                and t["period"] >= (now - timedelta(days=100)).strftime("%Y-%m")
                and manifest["partitions"][t["id"]]["checked_at"][:10]
                < (now - timedelta(days=7)).date().isoformat()
            ]
            selected = recent[: max(1, budget // 4)]
            ids = {t["id"] for t in selected}
            selected += (t for t in tasks if t["id"] not in ids)
            deferred = state.setdefault("kcs_deferred", {})
            selected = [
                t for t in selected if deferred.get(t["id"], "") <= now.isoformat()
            ]
            for task in selected[:kcs_budget]:
                cursor = {
                    "period": task["period"],
                    "partner": task["partner"],
                    "hs": task["code"],
                }
                quota.save_cursor(cursor)
                period = task["period"].replace("-", "")
                for attempt in range(2):
                    quota.acquire()
                    response = transport(
                        collection_url(KCS, provider="korea_customs", root=root),
                        params=dict(
                            serviceKey=key,
                            strtYymm=period,
                            endYymm=period,
                            hsSgn=task["code"],
                            cntyCd=task["partner"],
                        ),
                        timeout=(15, 60),
                    )
                    problem = kcs_quota_error(response)
                    if problem == "daily":
                        quota.exhaust(
                            "KCS/data.go.kr daily request quota exceeded", "requests"
                        )
                    if problem != "rate":
                        break
                    delay = retry_after(getattr(response, "headers", None)) or 1
                    quota.throttled(
                        delay if attempt == 0 else None, "KCS per-second rate limit"
                    )
                response.raise_for_status()
                rows = korea(response.content, task, config)
                if not rows:
                    deferred[task["id"]] = (now + timedelta(days=7)).isoformat()
                    atomic_write_json(state, state_path)
                    continue  # Never erase history or infer zero.
                commit(root, manifest, task, response.content, rows)
                deferred.pop(task["id"], None)
                atomic_write_json(state, state_path)
            cursor = next(
                (
                    {"period": t["period"], "partner": t["partner"], "hs": t["code"]}
                    for t in selected
                    if t["id"] not in manifest["partitions"]
                ),
                None,
            )
            health["Korea Customs"].update(
                status="partial",
                partitions=sum(
                    e["source"] == "Korea Customs"
                    for e in manifest["partitions"].values()
                ),
                planned_partitions=len(tasks),
            )
            capped = any(
                t["id"] not in manifest["partitions"] for t in selected[kcs_budget:]
            )
            quota.finish(
                PARTIAL_BUDGET if capped else COMPLETE,
                f"run budget of {kcs_budget} requests used (KCS_REQUEST_BUDGET)"
                if capped
                else "run complete"
                if cursor
                else "all partitions committed",
                cursor=cursor,
            )
        except QuotaExhausted as exc:
            quota_stop = str(exc)
            health["Korea Customs"].update(
                status="partial",
                partitions=sum(
                    e["source"] == "Korea Customs"
                    for e in manifest["partitions"].values()
                ),
                planned_partitions=len(tasks),
                detail=f"Quota stop: {quota_stop}; resumes next run; cached partitions retained",
            )
            quota.finish(PARTIAL_QUOTA, quota_stop, cursor=cursor)
        except SyncStateCorrupt as exc:
            # KCS only: no requests without trustworthy quota/checkpoint state; other sources continue.
            print(f"KCS: ERROR; {exc}", file=sys.stderr)
            health["Korea Customs"].update(status="error", detail=str(exc))
        except Exception as exc:
            health["Korea Customs"].update(
                status="error",
                detail=f"{type(exc).__name__}; cached partitions retained",
            )
            quota.finish(ERROR, type(exc).__name__, cursor=cursor)
    health["India TradeStat"] = sync_india(
        root, budget=budget, now=now, session_factory=session_factory
    )
    try:
        from backend.collectors.petroleum_trade.epdk import sync as sync_epdk

        health["EPDK regulatory"] = sync_epdk(
            root, budget=budget, transport=transport, now=now
        )
    except Exception as exc:
        health["EPDK regulatory"] = dict(
            status="error", detail=f"{type(exc).__name__}; cached partitions retained"
        )
    atomic_write_json(
        {"attempted_at": utc_now(), "sources": health},
        root / "state/bilateral_trade_health.json",
    )
    return health


def sync_india(root=ROOT, *, budget=24, now=None, session_factory=requests.Session):
    from backend.collectors.petroleum_trade.partitions import read, commit

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    config = read(root / "config/bilateral_trade.json", {})
    manifest = read(
        root / "data/clean/petroleum_trade/manifest.json", {"partitions": {}}
    )
    state_path = root / "state/bilateral_trade.json"
    state = read(state_path, {})
    health = {
        "India TradeStat": dict(
            status="unavailable", detail="India configuration absent"
        )
    }
    if config.get("india"):
        try:
            with session_factory() as session:
                response = session.get(
                    collection_url(
                        config["india"]["base"] + "import",
                        provider="india_dgcis",
                        root=root,
                    ),
                    timeout=(15, 45),
                )
                response.raise_for_status()
                text = BeautifulSoup(response.content, "html.parser").get_text(
                    " ", strip=True
                )
                available = re.search(
                    r"Data available:.*?to\s*([A-Z][a-z]{2})\s+(\d{4})", text, re.S
                )
                if not available:
                    raise ValueError("India availability month missing")
                config["india"]["latest_period"] = (
                    f"{available[2]}-{list(calendar.month_abbr).index(available[1]):02d}"
                )
                tasks = list(india_tasks(config, now))
                planned_partitions = len(tasks)
                planned_ids = {t["id"] for t in tasks}
                tasks = [
                    t
                    for t in tasks
                    if t["id"] not in manifest["partitions"]
                    or manifest["partitions"][t["id"]]["checked_at"][:10]
                    < (
                        now
                        - timedelta(
                            days=7
                            if t["period"]
                            >= f"{now.year if now.month >= 4 else now.year - 1}-04"
                            else 30
                        )
                    )
                    .date()
                    .isoformat()
                ]
                tasks.sort(
                    key=lambda t: (
                        t["id"] in manifest["partitions"],
                        manifest["partitions"].get(t["id"], {}).get("checked_at", ""),
                    )
                )
                financial_year_start = (
                    f"{now.year if now.month >= 4 else now.year - 1}-04"
                )
                recent = [
                    t
                    for t in tasks
                    if t["id"] in manifest["partitions"]
                    and t["period"] >= financial_year_start
                    and manifest["partitions"][t["id"]]["checked_at"][:10]
                    < (now - timedelta(days=7)).date().isoformat()
                ]
                selected = recent[: max(1, budget // 4)]
                ids = {t["id"] for t in selected}
                # Reserve backfill capacity for crude comparison months rather
                # than waiting for every product in the latest month to finish.
                latest = config["india"]["latest_period"]
                target_year = int(latest[:4]) - 1
                histories = [
                    t
                    for t in tasks
                    if t["id"] not in manifest["partitions"]
                    and t["period"] < latest
                    and (
                        config["india"]["codes"].get(t["code"], {}).get("product")
                        == "crude"
                        or t["code"] == "270900"
                    )
                    and t["flow"] == "imports"
                ]
                histories.sort(
                    key=lambda t: (
                        t["period"] != f"{target_year}{latest[4:]}",
                        -int(t["period"].replace("-", "")),
                    )
                )
                for task in histories[: max(1, budget // 4)]:
                    if task["id"] not in ids:
                        selected.append(task)
                        ids.add(task["id"])
                selected.extend(t for t in tasks if t["id"] not in ids)
                deferred = state.setdefault("india_deferred", {})
                selected = [
                    t
                    for t in selected
                    if deferred.get(t["id"], {}).get("retry_after", "")
                    <= now.isoformat()
                ]
                for task in selected[:budget]:
                    content = fetch_india(session, task)
                    if not BeautifulSoup(content, "html.parser").select_one(
                        "#example1"
                    ):
                        # A valid portal response without a report is not proof of
                        # zero trade. Retain evidence, defer it, then backfill others.
                        import hashlib
                        from backend.storage.path_io import atomic_write_bytes

                        digest = hashlib.sha256(content).hexdigest()
                        atomic_write_bytes(
                            root / f"data/raw/petroleum_trade/{digest}.html", content
                        )
                        deferred[task["id"]] = dict(
                            status="unavailable_report",
                            raw_sha256=digest,
                            checked_at=utc_now(),
                            retry_after=(now + timedelta(days=7)).isoformat(),
                        )
                        atomic_write_json(state, state_path)
                        continue
                    rows = india(content, task, config)
                    commit(root, manifest, task, content, rows)
                    deferred.pop(task["id"], None)
                    atomic_write_json(state, state_path)
                health["India TradeStat"].update(
                    status="partial"
                    if planned_ids - manifest["partitions"].keys() or deferred
                    else "ok",
                    partitions=sum(
                        e["source"] == "India TradeStat"
                        for e in manifest["partitions"].values()
                    ),
                    planned_partitions=planned_partitions,
                    awaiting_data_partitions=len(deferred),
                    detail=f"Available through {config['india']['latest_period']}; bounded HS8/HS6 backfill from 2018 and financial-year revision refresh; {len(deferred)} unavailable reports deferred without zero imputation. Imports are country of consignment, not origin.",
                )
        except Exception as exc:
            detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            health["India TradeStat"].update(
                status="error", detail=f"{detail}; cached partitions retained"
            )
    return health["India TradeStat"]

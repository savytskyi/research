"""Refresh the SEC and issuer datasets for catalogued equity research companies."""

from datetime import UTC, datetime, timedelta
import json
import sys
import time

# The sync tier launches this file as a script.

from requests import RequestException

from backend.markets.equities.actions import (
    apple_actions,
    microsoft_dividends,
    microsoft_splits,
)
from backend.common import app_settings

from backend.markets.equities.catalog import load_catalog, research_config
from backend.markets.equities.sec_facts import FORMS, normalize
from backend.markets.equities.store import EquityStore
from backend.common.common import atomic_write_json
from backend.common.http import get
from backend.common.file_lock import state_lock as flock
from backend.storage import for_root
from backend.common.paths import ROOT

SEC = "https://data.sec.gov"
STATEMENT_VERSION = 4
# Leave time in the scheduler's 240-second step for an in-flight request,
# a company transaction, and the quote and peer publications.
COLLECTION_SECONDS = 145


class CollectionBudgetReached(Exception):
    pass


def sec_user_agent():
    setting = "EQUITIES_SEC_USER_AGENT"
    agent = app_settings.get(setting, ROOT)
    if not agent or not agent.strip():
        raise ValueError(
            f"Set {setting} to your organization and contact email before collecting SEC data"
        )
    return agent.strip()


def fetch(url):
    # SEC Fair Access allows 10 requests/second. This sequential pilot uses at most four.
    time.sleep(0.25)
    return get(
        url,
        timeout=16,
        retries=1,
        retry_rate_limited=False,
        user_agent=sec_user_agent(),
    )


def ticker_key(symbol):
    return symbol.upper().replace(".", " ").replace("-", " ")


def collect_financials(item, config, previous=None, *, request=None):
    request = request or fetch
    cik = config["cik"]
    submissions = request(f"{SEC}/submissions/CIK{cik}.json").json()
    tickers = list(map(ticker_key, submissions["tickers"]))
    if int(submissions["cik"]) != int(cik) or ticker_key(item.symbol) not in tickers:
        raise ValueError("SEC issuer does not match the catalog listing")
    recent = submissions["filings"]["recent"]
    filing = next(
        (
            acc
            for acc, form, items in zip(
                recent["accessionNumber"], recent["form"], recent["items"], strict=True
            )
            if form in FORMS or (form == "8-K" and "2.02" in items.split(","))
        ),
        None,
    )
    if (
        filing
        and previous
        and previous.get("filing") == filing
        and previous.get("earnings_event_version") == 1
        and previous.get("statement_version") == STATEMENT_VERSION
    ):
        return None, []
    payload = request(f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json").json()
    if int(payload["cik"]) != int(cik):
        raise ValueError("SEC facts do not match the catalog listing")
    facts_filing = next(
        (
            acc
            for acc, form in zip(recent["accessionNumber"], recent["form"], strict=True)
            if form in FORMS
        ),
        None,
    )
    # Submissions can lead Company Facts during SEC ingestion. Retry until
    # the new statement's data is visible, without marking that filing complete.
    covered = {
        row["accn"]
        for tag in payload["facts"].get("us-gaap", {}).values()
        for rows in tag["units"].values()
        for row in rows
        if "accn" in row
    }
    older = [
        request(f"{SEC}/submissions/{row['name']}").json()
        for row in submissions["filings"]["files"]
        if row["filingTo"] >= "2008-01-01"
    ]
    periods = normalize(payload, submissions, older, item.currency)
    if not any(row["frequency"] == "annual" for row in periods):
        raise ValueError("No usable annual SEC financial statements")
    profile = {
        key: config.get(key)
        for key in (
            "cik",
            "sector",
            "country",
            "description",
            "investor_relations",
            "dividend_source",
        )
    }
    position = tickers.index(ticker_key(item.symbol))
    exchanges = submissions.get("exchanges") or []
    profile.update(
        name=submissions["name"],
        industry=submissions.get("sicDescription") or None,
        sic=submissions.get("sic") or None,
        filing=filing if facts_filing in covered else None,
        share_class_count=len(set(tickers)),
        earnings_event_version=1,
        statement_version=STATEMENT_VERSION,
        symbol=item.symbol,
        currency=item.currency,
        exchange=exchanges[position] if position < len(exchanges) else None,
    )
    if "next_earnings" in config:
        profile["next_earnings"] = config["next_earnings"]
    return profile, periods


def collect_actions(config, *, request=None):
    request = request or fetch
    url = config["dividend_source"]
    result = request(url)
    if config["action_format"] == "apple":
        rows = [dict(row, source=url) for row in apple_actions(result.text)]
    else:
        split_url = config["split_source"]
        rows = [
            dict(row, source=url) for row in microsoft_dividends(result.content)
        ] + [
            dict(row, source=split_url)
            for row in microsoft_splits(request(split_url).text)
        ]
    if not {row["kind"] for row in rows} >= {"dividend", "split"}:
        raise ValueError("Issuer corporate actions coverage is incomplete")
    return rows


def parser_changed(con, item_id, profile):
    stored = con.execute(
        "SELECT profile FROM equity_company_profiles WHERE instrument_id = ?",
        [item_id],
    ).fetchone()
    return stored is not None and (
        json.loads(stored[0]).get("statement_version")
        != profile.get("statement_version")
    )


def require_statement_history(con, item_id, periods, *, upgrade=False):
    """Refuse periods that lose stored evidence. ``upgrade``: a newer parser read them."""
    replacements = {(row["frequency"], row["end"]): row for row in periods}
    retained = con.execute(
        "SELECT details FROM equity_company_periods WHERE instrument_id = ?",
        [item_id],
    ).fetchall()
    for (details,) in retained:
        old = json.loads(details)
        versions = old.get("vintages", [])
        if not versions:
            continue  # Legacy statements have no verified historical vintages.
        key = old["frequency"], old["end"]
        replacement = replacements.get(key, {})
        by_date = {}
        dates = []
        previous = {}
        for version in replacement.get("vintages", []):
            by_date[version["available_on"]] = version, previous
            dates.append(version["available_on"])
            previous = version["metrics"] or {}

        previous = {}
        for version in versions:
            day, metrics = version["available_on"], version["metrics"]
            candidate, prior = by_date.get(day, ({}, {}))
            if not candidate and (earlier := [seen for seen in dates if seen < day]):
                # A corrected earlier vintage can already hold this date's values.
                candidate, _ = by_date[earlier[-1]]
                prior = candidate["metrics"] or {}
            if (
                replacement.get("accession") != old["accession"]
                or not candidate
                or not retains_version(
                    version, previous, candidate, prior, upgrade=upgrade
                )
            ):
                raise ValueError(
                    f"Unexplained SEC statement history loss for {item_id}: "
                    f"{key[0]} {key[1]} vintage {day} (original filing {old['accession']})"
                )
            previous = metrics or {}


def retains_version(old, previous, candidate, prior, *, upgrade=False):
    # A tombstone from the SEC reconstruction explicitly invalidates the period
    # on its own date. A later tombstone cannot account for earlier lost evidence.
    metrics = candidate["metrics"]
    if metrics is None:
        return True
    if old["metrics"] is None:
        # A newer parser can place a period that the older one had lost, if its
        # values are the ones stored before. Revenue can follow another tag.
        return upgrade and all(
            metrics.get(name) == value
            for name, value in previous.items()
            if name != "revenue"
        )
    if any(
        old.get(key) != candidate.get(key)
        for key in ("start", "fiscal_year", "quarter")
    ):
        return False
    if not set(map(tuple, old.get("amendments", ()))) <= set(
        map(tuple, candidate.get("amendments", ()))
    ):
        return False
    # Profit once stored as net income stays on record under its corrected name.
    # Quarterly EPS inferred from it was never reported, so it can be withdrawn.
    corrected = metrics.get("profit_including_minorities")
    replaced = {
        name
        for name, value in old["metrics"].items()
        if corrected is not None
        and (
            name == "net_income"
            and value == corrected
            or name == "eps"
            and old.get("estimated_eps")
        )
    }
    if upgrade and "revenue" in metrics:
        replaced.add("revenue")
    # A different line item can keep the date alive even if the amendment's
    # value fell back to the prior filing. Require the retained lines and their
    # dated changes, while allowing corrected amounts and newly available lines.
    return all(
        name in metrics
        and (
            value in (previous.get(name), metrics[name])
            or metrics[name] != prior.get(name)
        )
        for name, value in old["metrics"].items()
        if name not in replaced
    )


def save_financials(store, item_id, profile, periods, now):
    with store.db.write() as con:
        require_statement_history(
            con, item_id, periods, upgrade=parser_changed(con, item_id, profile)
        )
        con.execute(
            """
            INSERT INTO equity_company_profiles VALUES (?, ?, ?)
            ON CONFLICT (instrument_id) DO UPDATE SET profile = excluded.profile,
                                                      collected_at = excluded.collected_at
        """,
            [item_id, now, json.dumps(profile)],
        )
        con.executemany(
            """
            INSERT INTO equity_company_periods VALUES (?, ?, ?, ?)
            ON CONFLICT (instrument_id, frequency, period_end) DO UPDATE SET details = excluded.details
        """,
            [
                (item_id, row["frequency"], row["end"], json.dumps(row))
                for row in periods
            ],
        )


def save_actions(store, item_id, actions):
    with store.db.write() as con:
        con.executemany(
            """
            INSERT INTO equity_company_actions VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (instrument_id, kind, action_date, action_type) DO UPDATE SET details = excluded.details
        """,
            [
                (
                    item_id,
                    row["kind"],
                    row["date"],
                    row.get("description", ""),
                    json.dumps(row),
                )
                for row in actions
            ],
        )


def sync(root, limit=50):
    deadline = time.monotonic() + COLLECTION_SECONDS

    def request(url):
        if time.monotonic() >= deadline:
            raise CollectionBudgetReached
        return fetch(url)

    config_dir = root / "config"
    catalog = load_catalog(config_dir / "equities.json")
    config = research_config(config_dir)
    curated = json.loads((config_dir / "equity_research.json").read_text())
    store = EquityStore(for_root(root))
    status_path = root / "state/equity_research.json"
    from backend.common.common import read_json

    prior = read_json(status_path, {}) or {}
    attempts = prior.get("attempts", {})
    pending = sorted(
        config.keys() - curated.keys(), key=lambda key: (attempts.get(key, ""), key)
    )
    results, problems = prior.get("companies", {}), []
    profiles = (
        {
            key: json.loads(value)
            for key, value in store.read_rows(
                "SELECT instrument_id, profile FROM equity_company_profiles", []
            )
        }
        if store.db.path.exists()
        else {}
    )
    budget_reached = False
    for item_id in [*curated, *pending[:limit]]:
        company = config[item_id]
        item = catalog[item_id]
        status = results.setdefault(item.symbol, {})
        attempted_at = datetime.now(UTC).isoformat()
        try:
            profile, periods = collect_financials(
                item, company, profiles.get(item_id), request=request
            )
            if periods:
                save_financials(store, item_id, profile, periods, datetime.now(UTC))
                status.update(
                    periods=len(periods), through=max(row["end"] for row in periods)
                )
        except CollectionBudgetReached:
            budget_reached = True
            break
        except (RequestException, ValueError, KeyError) as exc:
            attempts[item_id] = attempted_at
            code = (
                exc.response.status_code
                if isinstance(exc, RequestException) and exc.response is not None
                else None
            )
            problems.append(f"{item.symbol} SEC: {f'HTTP {code}' if code else exc}")
            if code in (403, 429):
                break
        attempts[item_id] = attempted_at
        last_actions = status.get("actions_checked_at")
        if (
            "action_format" not in company
            or last_actions
            and datetime.now(UTC) - datetime.fromisoformat(last_actions)
            < timedelta(days=7)
        ):
            continue
        try:
            actions = collect_actions(company, request=request)
            save_actions(store, item_id, actions)
            status.update(
                actions=len(actions), actions_checked_at=datetime.now(UTC).isoformat()
            )
        except CollectionBudgetReached:
            budget_reached = True
            break
        except (RequestException, ValueError, KeyError, OSError) as exc:
            problems.append(f"{item.symbol} investor relations: {exc}")
    status = "partial" if problems else "ok"
    from backend.markets.equities.peers import publish_snapshot
    from backend.markets.equities.quotes import refresh_quotes
    from backend.markets.equities.split_evidence import save_filing_prices

    def publish():
        refresh_quotes(root, catalog, config, datetime.now(UTC))
        publish_snapshot(root, store)

    for name, step in (
        ("Split evidence", lambda: save_filing_prices(root, catalog, store)),
        ("Equity research publication", publish),
    ):
        try:
            step()
        except Exception as exc:
            problems.append(f"{name}: {exc}")
            status = "partial"
    atomic_write_json(
        dict(
            status=status,
            checked_at=datetime.now(UTC).isoformat(),
            companies=results,
            data_through=max(
                (r.get("through", "") for r in results.values()), default=""
            )
            or None,
            attempts=attempts,
            budget_reached=budget_reached,
            problems=problems,
        ),
        status_path,
    )
    for problem in problems:
        print(problem, file=sys.stderr)
    print(
        json.dumps(
            dict(
                configured=len(config),
                collected=sum(bool(row.get("periods")) for row in results.values()),
                problems=len(problems),
                budget_reached=budget_reached,
            )
        )
    )
    return int(bool(problems))


if __name__ == "__main__":
    with flock("equity_research", blocking=False) as acquired:
        if acquired:
            raise SystemExit(sync(ROOT))

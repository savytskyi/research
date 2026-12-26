"""Candidate API figures from news Hermes has already received, for manual review.

Nothing here fetches anything. It reads the Hermes RSS reader database read-only
(~/.hermes/data/market_news_rss/reader.sqlite, override with API_WEEKLY_NEWS_DB), parses headlines from
sources whose feed terms allow personal use, and lists the parsed figures as candidates. A candidate becomes
an observation only when a person approves it; it is then recorded as an ordinary secondary-source entry
(entry_method 'news_review') with the article URL, publication time and headline kept.

Sources are allowlisted by licence, not by usefulness:
  Seeking Alpha Market Currents  feed description: "Use of this feed is limited to personal, non-commercial use"
Excluded on purpose: OilPrice.com (terms §10(b) forbid automatic devices that monitor or
copy its pages; RSS is not mentioned), X posts (X terms forbid scraping without consent; Hermes collects them by
browser automation), and every other feed whose terms were not checked.
"""

from datetime import timedelta
import os
from pathlib import Path
import re
import sqlite3

from backend.analytics.events.store import EventError, iso, parse_time

from .parse import ParseError, parse_change

from backend.common.data_providers import enabled

DEFAULT_DB = Path.home() / ".hermes" / "data" / "market_news_rss" / "reader.sqlite"
LOOKBACK_DAYS = 120
# A headline more than this long after the release it describes is not trusted to describe that week.
MAX_LAG = timedelta(days=6)
EARLY = timedelta(minutes=5)

SOURCES = {
    "Seeking Alpha Market Currents": dict(
        source="Seeking Alpha",
        licence='Feed description: "Use of this feed is limited to personal, non-commercial use and is governed by '
        "Seeking Alpha's Terms of Use\". Do not republish.",
        # Expected headline structure includes direction, magnitude, unit and reporting week.
        pattern=re.compile(
            r"^U\.S\. crude (?:stockpiles|inventories|stocks) (?P<verb>rose|fell|increased|decreased|climbed|"
            r"dropped|declined|gained|grew|slid) (?P<number>\d+(?:\.\d+)?)\s?(?P<unit>[MK])\b barrels? "
            r"last week, API says$",
            re.I,
        ),
        metric="crude_inventories",
    ),
}
BUILD = {"rose", "increased", "climbed", "gained", "grew"}
EXCLUDED = {
    "OilPrice": "OilPrice.com terms §10(b) forbid any robot or automatic device that monitors or copies its pages; "
    "its terms do not mention RSS.",
    "X (Hermes feed)": "X terms forbid scraping without written consent; Hermes collects X by browser automation.",
}


def news_db():
    return Path(os.environ.get("API_WEEKLY_NEWS_DB") or DEFAULT_DB).expanduser()


def _week_for(cfg, published, schedule):
    """The week whose scheduled release is the latest one at or before the publication time."""
    local = published.date()
    reference = local - timedelta(
        days=(local.weekday() - 4) % 7
    )  # the Friday on or before
    for _ in range(3):
        scheduled, _basis = schedule(cfg, reference)
        if scheduled <= published + EARLY:
            return reference, scheduled
        reference -= timedelta(days=7)
    return None, None


def parse_headline(spec, title):
    match = spec["pattern"].match((title or "").strip())
    if not match:
        return None
    sign = "+" if match["verb"].lower() in BUILD else "-"
    raw = f"{sign}{match['number']}{match['unit'].upper()}"
    try:
        value, precision = parse_change(raw)
    except ParseError:
        return None
    return dict(raw=raw, value=value, precision=precision)


def _articles(path, since):
    if not path.exists():
        return None
    uri = f"file:{path}?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        marks = ",".join("?" * len(SOURCES))
        return [
            dict(r)
            for r in db.execute(
                f"SELECT article_id, source, title, url, published_at, discovered_at FROM articles WHERE source IN ({marks}) "
                "AND title LIKE '%API%' AND published_at>=? ORDER BY published_at DESC",
                (*SOURCES, iso(since)),
            )
        ]
    finally:
        db.close()


def candidates(store, cfg, schedule, now, path=None):
    """{available, path, sources, excluded, candidates[]} — newest first, each with its review state."""
    path = Path(path) if path else news_db()
    try:
        if enabled("hermes") and enabled("seeking_alpha"):
            rows = _articles(path, now - timedelta(days=LOOKBACK_DAYS))
        else:
            rows = []
    except sqlite3.Error as error:
        rows, problem = None, f"cannot read {path}: {error}"
    else:
        problem = None if rows is not None else f"{path} not found"
    reviews = {
        r["article_id"]: dict(r)
        for r in store.db.execute("SELECT * FROM api_news_reviews")
    }
    out = []
    for article in rows or []:
        spec = SOURCES[article["source"]]
        parsed = parse_headline(spec, article["title"])
        published = parse_time(article["published_at"])
        if parsed is None or published is None:
            continue
        week, scheduled = _week_for(cfg, published, schedule)
        issue = None
        if week is None:
            issue = "no API release scheduled before this headline"
        elif published - scheduled > MAX_LAG:
            issue = (
                f"published {published - scheduled} after the release it would describe"
            )
        review = reviews.get(article["article_id"])
        out.append(
            dict(
                article_id=article["article_id"],
                source=spec["source"],
                feed=article["source"],
                title=article["title"],
                url=article["url"],
                published_at=iso(published),
                received_at=article["discovered_at"],
                week_ending=week.isoformat() if week else None,
                scheduled_at=iso(scheduled) if scheduled else None,
                metric=spec["metric"],
                raw=parsed["raw"],
                value=parsed["value"],
                precision=parsed["precision"],
                units="million barrels, + build / - draw",
                issue=issue,
                review=review["decision"] if review else "pending",
                observation_id=review["observation_id"] if review else None,
                decided_at=review["decided_at"] if review else None,
                reason=review["reason"] if review else None,
            )
        )
    return dict(
        available=problem is None,
        problem=problem,
        path=str(path),
        extracted_by="headline pattern (no AI)",
        sources=[
            dict(feed=k, source=v["source"], licence=v["licence"])
            for k, v in SOURCES.items()
        ],
        excluded=[dict(source=k, reason=v) for k, v in EXCLUDED.items()],
        candidates=out,
    )


def review(
    store, cfg, schedule, record, article_id, decision, now, reason=None, path=None
):
    """Approve (records an observation through record()) or dismiss one candidate. Decisions are final."""
    if decision not in ("approve", "dismiss"):
        raise EventError(400, "decision must be approve or dismiss")
    if not isinstance(article_id, str) or not re.fullmatch(
        r"[0-9a-f]{8,64}", article_id
    ):
        raise EventError(400, "article_id must be a Hermes article id (hex)")
    listing = candidates(store, cfg, schedule, now, path)
    matches = [
        c for c in listing["candidates"] if c["article_id"].startswith(article_id)
    ]
    if len(matches) != 1:
        raise EventError(
            404 if not matches else 400, f"{len(matches)} candidates match {article_id}"
        )
    item = matches[0]
    if item["review"] != "pending":
        raise EventError(
            409, f"candidate {item['article_id'][:12]} is already {item['review']}"
        )
    observation_id = None
    if decision == "approve":
        if item["issue"]:
            raise EventError(
                400,
                f"cannot approve: {item['issue']}. Enter it by hand if you have checked it.",
            )
        note = f'approved from Hermes RSS {item["article_id"][:12]}: "{item["title"]}"'[
            :300
        ]
        result = record(
            [
                dict(
                    week_ending=item["week_ending"],
                    values={item["metric"]: item["raw"]},
                    source=item["source"],
                    source_kind="secondary",
                    source_url=item["url"],
                    released_at=item["published_at"],
                    retrieved_at=item["received_at"],
                    note=note,
                )
            ]
        )
        observation_id = result["results"][0]["id"]
    with store.db:
        store.db.execute(
            "INSERT INTO api_news_reviews (article_id, decision, decided_at, observation_id, reason) VALUES (?,?,?,?,?)",
            (
                item["article_id"],
                "approved" if decision == "approve" else "dismissed",
                iso(now),
                observation_id,
                (reason or "").strip()[:300] or None,
            ),
        )
    return dict(
        item,
        review="approved" if decision == "approve" else "dismissed",
        observation_id=observation_id,
    )

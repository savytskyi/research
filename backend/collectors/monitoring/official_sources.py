"""Parsers for response formats inspected on the official source, 2026-10-01."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlsplit, urlunsplit, urljoin
import xml.etree.ElementTree as ET
import requests

from backend.common.http import get

ARAMCO_FEED = "https://www.aramco.com/api/v1/com/rss/news?sc_lang=en"
MINISTRY_NEWS = "https://www.moenergy.gov.sa/en/media-center/news"
HOSTS = {
    "aramco": {"www.aramco.com", "aramco.com"},
    "saudi_energy": {"www.moenergy.gov.sa", "moenergy.gov.sa"},
}

HOSTS.update(
    ukmto={"www.ukmto.org"},
    jmic={"www.ukmto.org"},
    libya_noc={"noc.ly"},
    iraq_somo={"www.somooil.gov.iq", "somooil.gov.iq"},
    cpc={"www.cpc.ru", "cpc.ru"},
    marad={"www.maritime.dot.gov"},
)


class SourceFormatError(ValueError):
    pass


def official_url(url, source):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.hostname not in HOSTS[source]
        or p.username
        or p.password
        or p.port not in (None, 443)
    ):
        raise SourceFormatError("Non-official or unsafe URL rejected")
    return urlunsplit((p.scheme, p.netloc.lower(), p.path, p.query, ""))


def fetch(url, source):
    """Shared retries; check each redirect BEFORE requesting its target."""
    for _ in range(6):
        url = official_url(url, source)
        response = get(
            url,
            timeout=60 if source == "aramco" else 25,
            retries=2,
            allow_redirects=False,
            # Verified: Aramco responds to the normal requests UA,
            # while the legacy custom collector UA times out.
            user_agent=requests.utils.default_user_agent(),
        )
        if response.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, response.headers["Location"])
            continue
        if response.status_code != 200 or not response.content:
            raise SourceFormatError("Expected a nonempty HTTP 200 response")
        if len(response.content) > 15_000_000:
            raise SourceFormatError("Official response exceeds 15 MB limit")
        official_url(response.url, source)
        return response
    raise SourceFormatError("Too many official redirects")


def publication_time(value):
    """Date-only stays date-only. Never invent midnight or an unprovided zone."""
    if not value:
        return "", ""
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return "", datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        dt = parsedate_to_datetime(value)
    if dt.tzinfo is None:
        return "", dt.date().isoformat()
    dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds"), dt.date().isoformat()


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("p", "li", "br", "div", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in ("p", "li", "div", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plain_text(html):
    parser = TextParser()
    parser.feed(html)
    return "\n".join(
        line
        for raw in "".join(parser.parts).splitlines()
        if (line := " ".join(raw.split()))
    )


def parse_aramco_feed(payload):
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise SourceFormatError("Invalid RSS XML") from exc
    channel = root.find("channel")
    if (
        root.tag != "rss"
        or channel is None
        or "Aramco" not in channel.findtext("title", "")
    ):
        raise SourceFormatError("Expected Aramco RSS channel")
    if not channel.findall("item"):
        raise SourceFormatError(
            "Unexpected empty Aramco feed; coverage cannot be verified"
        )
    articles = {}
    native_ids = {}
    for item in channel.findall("item"):
        url = official_url(item.findtext("link", "").strip(), "aramco")
        # The actual feed mixes news, speeches and magazine articles. Only releases.
        if not urlsplit(url).path.startswith("/en/news-media/news/"):
            continue
        title = plain_text(item.findtext("title", ""))
        if not title:
            raise SourceFormatError("RSS news item missing title")
        published, date = publication_time(item.findtext("pubDate", ""))
        article = {
            "source_url": url,
            "source_record_id": item.findtext("guid", url),
            "title": title,
            "description": plain_text(item.findtext("description", "")),
            "published_at": published,
            "publication_date": date,
        }
        if (
            article["source_record_id"] in native_ids
            and native_ids[article["source_record_id"]] != url
        ):
            raise SourceFormatError(
                "Conflicting URLs for one RSS GUID in the same feed"
            )
        native_ids[article["source_record_id"]] = url
        if url in articles and article != articles[url]:
            raise SourceFormatError("Conflicting duplicate RSS items")
        articles[url] = article
    if not articles:
        raise SourceFormatError("Aramco RSS contains no news releases")
    return list(articles.values())


class JsonLdParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.scripts = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.active = True
            self.parts = []

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            self.scripts.append("".join(self.parts))
            self.active = False


def parse_aramco_article(payload, item, response_url=None):
    parser = JsonLdParser()
    parser.feed(payload.decode("utf-8-sig"))
    candidates = []
    for script in parser.scripts:
        obj = json.loads(script)
        # Verified format: WebPage.mainEntity Article, not related articles or nav.
        if isinstance(obj, dict) and obj.get("@type") == "WebPage":
            entity = obj.get("mainEntity", {})
            if isinstance(entity, dict) and entity.get("@type") == "Article":
                document_url = official_url(obj.get("url", ""), "aramco")
                allowed = {item["source_url"]}
                if response_url:
                    allowed.add(official_url(response_url, "aramco"))
                if document_url not in allowed:
                    raise SourceFormatError("Article identity differs from RSS URL")
                candidates.append((entity, document_url))
    if len(candidates) != 1:
        raise SourceFormatError("Expected one WebPage.mainEntity Article in JSON-LD")
    entity, document_url = candidates[0]
    body = plain_text(entity.get("articleBody", ""))
    title = plain_text(entity.get("headline", ""))
    if not body or not title:
        raise SourceFormatError(
            "Article body/headline missing; refusing partial coverage"
        )
    if entity.get("datePublished"):
        published, date = publication_time(entity["datePublished"])
    else:
        published, date = item["published_at"], item["publication_date"]
    return {
        **item,
        "source_url": document_url,
        "title": title,
        "text": body,
        "published_at": published,
        "publication_date": date,
    }

"""Parse only public article text; never chart images or authenticated content."""

from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urljoin, urlparse

TITLE = "中国成品油商业库存周数据统计"
PARSER_VERSION = 2


class Node:
    def __init__(self, tag="", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def text(self):
        if self.tag in {"script", "style"}:
            return ""
        return "".join(c.text() if isinstance(c, Node) else c for c in self.children)

    def find(self, predicate):
        if predicate(self):
            return self
        for child in self.children:
            if isinstance(child, Node):
                result = child.find(predicate)
                if result is not None:
                    return result
        return None

    def all(self, tag):
        result = [self] if self.tag == tag else []
        for child in self.children:
            if isinstance(child, Node):
                result.extend(child.all(tag))
        return result


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in {
            "meta",
            "link",
            "img",
            "br",
            "hr",
            "input",
            "source",
            "wbr",
            "area",
            "base",
            "embed",
            "param",
            "track",
        }:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def normalized(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def reference_date(title, body):
    # Explicit survey date first; title reference second. Never publication time.
    pattern = r"(20\d{2})(?:[-年/.]?(\d{2})[-月/.]?(\d{2})|[-年/.](\d{1,2})[-月/.](\d{1,2}))日?"

    def dates_in(text, prefix=""):
        found = []
        for match in re.finditer(prefix + pattern + r"(?!\d)", normalized(text)):
            y, m1, d1, m2, d2 = match.groups()
            found.append(date(int(y), int(m1 or m2), int(d1 or d2)))
        return set(found)

    title_dates = dates_in(title)
    # 本周期/调查日期 identify this survey; incidental 截至 dates may discuss history.
    body_dates = dates_in(body, r"(?:本周期(?:内)?|统计日期|调查日期)[(:(：]*")
    if not body_dates:
        body_dates = dates_in(body, r"截至[(:(：]*")
    if len(body_dates) > 1 or len(title_dates) > 1:
        raise ValueError("ambiguous observation dates")
    if body_dates and title_dates and body_dates != title_dates:
        raise ValueError("conflicting body/title reference dates")
    candidates = body_dates or title_dates
    if not candidates:
        raise ValueError("missing explicit observation date")
    result = next(iter(candidates))
    if result > date.today():
        raise ValueError("future observation date")
    return result.isoformat()


def parse_text(text, title):
    if TITLE not in normalized(title):
        raise ValueError("unexpected series title")
    text = normalized(text)
    result = {"period": reference_date(title, text)}
    for product, key in [("汽油", "gasoline"), ("柴油", "diesel")]:
        # Keep each percentage inside its own product clause.
        pattern = (
            product
            + r"(?:商业)?(?:库存)?(?:总量|量)?(?:为|约|:|达|达到)?([0-9]+(?:\.[0-9]+)?)万吨"
        )
        matches = list(re.finditer(pattern, text))
        if len(matches) != 1:
            raise ValueError(f"missing or ambiguous {product} absolute inventory")
        m = matches[0]
        value = Decimal(m.group(1)) * 10000
        if not 0 < value < 1_000_000_000:
            raise ValueError(f"invalid {product} inventory")
        result[f"{key}_inventory_tonnes"] = float(value)
        clause = re.split(r"汽油|柴油|来源|样本说明", text[m.end() :], maxsplit=1)[0]
        change = re.search(
            r"环比(?:变化|变动)?[,：:]?(上涨|上升|增加|增长|下跌|下降|减少|降低|涨|跌|上|下)?(?:了|为)?[,：:]?([+-]?\d+(?:\.\d+)?)%",
            clause,
        )
        wow = None
        if change:
            direction, amount = change.groups()
            wow = float(amount)
            if direction:
                if wow < 0:
                    raise ValueError("contradictory signed directional percentage")
                wow *= (
                    -1
                    if direction in {"下跌", "下降", "减少", "降低", "跌", "下"}
                    else 1
                )
            elif not amount.startswith(("+", "-")) and wow != 0:
                raise ValueError("percentage has no direction")
            if not -100 <= wow <= 1000:
                raise ValueError("invalid percentage")
        elif re.search(r"环比(?:基本)?持平", clause):
            wow = 0.0
        elif "环比" in clause:
            raise ValueError(f"unparseable {product} reported WoW percentage")
        result[f"{key}_wow_pct"] = wow
    return result


def parse_article(html, url):
    root = Document(html).root
    heading = root.find(
        lambda n: n.tag == "h1" and TITLE in normalized(n.text())
    ) or root.find(lambda n: n.tag == "title")
    body = root.find(lambda n: n.attrs.get("id") in {"article-content", "text"})
    title = heading.text().strip() if heading else ""
    if body is None:
        raise ValueError("public article body not found")
    row = parse_text(body.text(), title)
    published = root.find(
        lambda n: n.tag == "meta" and n.attrs.get("name") == "publish"
    )
    match = (
        re.search(
            r"20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?",
            published.attrs.get("content", ""),
        )
        if published
        else None
    )
    timestamp = (
        datetime.fromisoformat(match.group()).isoformat() + "+08:00" if match else None
    )
    row.update(
        source_url=url,
        title=title,
        published_at=timestamp,
        source="Mysteel / Longzhong (隆众资讯)",
        country="CN",
        frequency="weekly",
        units="metric_tonnes",
    )
    return row


def public_url(url):
    p = urlparse(url)
    return p.scheme == "https" and (
        p.hostname == "mysteel.com" or (p.hostname or "").endswith(".mysteel.com")
    )


def listing(html, url):
    root = Document(html).root
    articles, next_url = {}, None
    for anchor in root.all("a"):
        label = anchor.attrs.get("title") or anchor.text().strip()
        href = anchor.attrs.get("href", "")
        target = urljoin(url, href)
        if public_url(target) and TITLE in normalized(label) and "/a/" in target:
            articles[target] = label
        if anchor.text().strip() == "下一页":
            # Observed page script prefixes /list to /article/... links.
            if (
                href.startswith("/article/")
                and "window.location.hostname + '/list'" in html
            ):
                target = urljoin(url, "/list" + href)
            if public_url(target) and "/article/b2xsbp/" in target:
                next_url = target
    return articles, next_url

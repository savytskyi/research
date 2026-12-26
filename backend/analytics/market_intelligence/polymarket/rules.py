"""Deterministic relevance, quality and grouping rules for Polymarket markets.

Relevance answers "is this market about something that moves oil?" from the question and its
full resolution rules. Quality answers "is the traded price informative right now?" from the
order book, volume and rule text. The two are computed and stored independently: a highly
relevant market can still have a poor, uninformative price.
"""

from datetime import datetime, timezone
import re

# ------------------------------------------------------------------ relevance
# (pattern, weight, kind). kind: oil = direct oil/shipping term; iran = Iran or its proxies;
# producer = Gulf oil producer; region = other regional actor; topic = what happens.
TERMS = [
    (r"\bcrude\b", 4, "oil"),
    (r"\boil\b", 4, "oil"),
    (r"\bwti\b", 4, "oil"),
    # "Brent" alone is usually a person ("Brent Burns"); require price/crude context.
    (
        r"\bbrent (crude|oil|futures|price)|\(brent\)|\bbrent\b[^?]*\$\d|\bbrent\b.*\bcrude\b|\bcrude\b.*\bbrent\b",
        4,
        "oil",
    ),
    (r"\bopec\+?", 4, "oil"),
    (r"\bhormuz\b", 4, "oil"),
    (r"\btankers?\b", 4, "oil"),
    (r"\brefiner(y|ies)\b", 4, "oil"),
    (r"\bpipelines?\b", 4, "oil"),
    (r"\bkharg\b", 4, "oil"),
    (r"\bpetroleum\b", 4, "oil"),
    (r"\bbarrels?\b", 3, "oil"),
    (r"\bbab el-?mandeb\b", 4, "oil"),
    (r"\bperim island\b", 4, "oil"),
    (r"\bdiesel\b", 3, "oil"),
    (r"\bgas(oline)? prices?\b|\bgas hit\b|\bgas prices on\b", 4, "oil"),
    (r"\bstrategic petroleum reserve\b|\bspr\b", 4, "oil"),
    (r"\bred sea\b", 3, "oil"),
    (r"\biran(ian)?\b|\btehran\b|\bkhamenei\b|\birgc\b|\bpahlavi\b", 3, "iran"),
    (r"\bhouthis?\b", 3, "iran"),
    (r"\bsaudi\b|\bmohammed bin salman\b|\bmbs\b", 2, "producer"),
    (r"\biraq\b", 2, "producer"),
    (r"\bkuwait\b", 2, "producer"),
    (r"\buae\b|\bunited arab emirates\b", 2, "producer"),
    (r"\bqatar\b", 1.5, "producer"),
    (r"\bpersian gulf\b|\bgulf\b", 1, "region"),
    (r"\bisrael\b", 1.5, "region"),
    (r"\byemen\b", 1.5, "region"),
    (r"\bmiddle east\b", 1.5, "region"),
    (r"\boman\b", 1, "region"),
    (r"\bvenezuela\w*\b", 1.5, "region"),
    (r"\bceasefire\b|\btruce\b", 1.5, "topic"),
    (r"\bpeace\b", 1.5, "topic"),
    (r"\b(deal|agreement|talks|negotiat\w*|diplomatic)\b", 1, "topic"),
    (r"\bblockade\b", 3, "topic"),
    (r"\bsanctions?\b", 2, "topic"),
    (
        r"\b(strikes?|attacks?|military|war|invad\w*|invasion|bomb\w*|missiles?|targets?)\b",
        1.5,
        "topic",
    ),
    (
        r"\bregime\b|\bsupreme leader\b|\boverthrow\w*\b|\bcoup\b|\bleader(ship)?\b|\bout as\b",
        2,
        "topic",
    ),
    (r"\bnuclear\b|\bnukes?\b|\bnpt\b|\buranium\b|\benrich\w*", 1.5, "topic"),
    (r"\bshipping\b|\bships? transit\b|\bwarships?\b|\bvessels?\b", 2, "topic"),
    (r"\bclos(ed|ure)\b|\bcontrol\b|\bairspace\b", 1, "topic"),
]
_TERMS = [(re.compile(p, re.I), w, k) for p, w, k in TERMS]

# First match wins; tested against the headline (event title + question + group item title).
CATEGORIES = [
    (
        "oil_price",
        r"\bwti\b|\bbrent (crude|oil|futures|price)|\(brent\)|crude oil (all time high|price|hit|close)|\bgas(oline)? prices?\b|\bgas hit\b|\bgas prices on\b|\bdiesel\b",
    ),
    (
        "shipping_chokepoints",
        r"\bhormuz\b|\bbab el-?mandeb\b|\bred sea\b|\btankers?\b|\bships?\b|\bshipping\b|\bukmto\b|\bwarships?\b|\bpanama canal\b|\bperim island\b",
    ),
    (
        "oil_infrastructure",
        r"\bpipelines?\b|\brefiner(y|ies)\b|\boil fields?\b|\bkharg\b|\bterminals?\b|\binfrastructure\b|\boil facilit",
    ),
    (
        "sanctions_exports",
        r"\bsanctions?\b|\bblockade\b|\bexports?\b|\boil sales\b|\bimports?\b",
    ),
    (
        "opec_supply",
        r"\bopec\b|\bproduction\b|\bbarrels?\b|\bstrategic petroleum reserve\b|\bspr\b|\boil stocks\b|\bsupply\b",
    ),
    (
        "ceasefire_peace",
        r"\bceasefire\b|\btruce\b|\bpeace\b|\bdeal\b|\bagreement\b|\bdiplomatic\b|\btalks\b|\bmeeting\b|\bnegotiat|\buranium\b|\benrich|\bnpt\b|\bembassy\b|\brelations\b",
    ),
    (
        "regime_change",
        r"\bregime\b|\bsupreme leader\b|\boverthrow|\bcoup\b|\bout as\b|\bleader(ship)?\b|\bpahlavi\b|\bkhamenei\b|\b(fall|lead)\b",
    ),
    (
        "military_escalation",
        r"\bstrikes?\b|\battacks?\b|\bmilitary\b|\binvad|\binvasion\b|\bwar\b|\bbomb|\bmissiles?\b|\btroops\b|\bairspace\b|\bground\b|\bcontrol\b|\btargets?\b|\bnukes?\b|\bnuclear test\b|\bhouthis?\b|\benter\b",
    ),
]
_CATEGORIES = [(name, re.compile(p, re.I)) for name, p in CATEGORIES]
CATEGORY_LABELS = {
    "oil_price": "Oil & fuel prices",
    "shipping_chokepoints": "Hormuz & shipping",
    "oil_infrastructure": "Oil infrastructure",
    "sanctions_exports": "Sanctions & exports",
    "opec_supply": "OPEC & supply",
    "ceasefire_peace": "Ceasefire & diplomacy",
    "regime_change": "Regime change",
    "military_escalation": "Military escalation",
    "middle_east_other": "Middle East (other)",
}

RELEVANCE_THRESHOLD = 4.0


def relevance(headline, rules=""):
    """Score a market. Returns (score, category or None, matched terms)."""
    head_hits = [(w, k, rx.pattern) for rx, w, k in _TERMS if rx.search(headline)]
    rule_hits = [
        (w, k, rx.pattern)
        for rx, w, k in _TERMS
        if rx.search(rules or "") and not rx.search(headline)
    ]
    score = sum(w for w, _, _ in head_hits) + min(
        2.0, 0.25 * sum(w for w, _, _ in rule_hits)
    )
    kinds = {k for _, k, _ in head_hits}
    actor_topic = sum(
        w for w, k, _ in head_hits if k in ("producer", "region", "topic")
    )
    anchored = (
        "oil" in kinds
        or "iran" in kinds
        or ("producer" in kinds and "topic" in kinds)
        or ("region" in kinds and "topic" in kinds and actor_topic >= 5)
    )
    terms = sorted({_label(p) for _, _, p in head_hits})
    if score < RELEVANCE_THRESHOLD or not anchored:
        return 0.0, None, terms
    category = next(
        (name for name, rx in _CATEGORIES if rx.search(headline)), "middle_east_other"
    )
    return round(score, 2), category, terms


def _label(pattern):
    word = re.sub(r"\\b|\(|\)|\?|\\w\*|\+|\\", "", pattern).split("|")[0]
    return word.strip() or pattern


# ------------------------------------------------------------------ driver suggestions
# Keyword rules only *suggest* (registry slugs, driver_vocabulary.json); nothing is linked until approved in the UI.
def suggest_drivers(headline, category):
    text = headline.lower()
    iran = bool(re.search(r"\biran", text))
    out = []
    if category == "ceasefire_peace" and iran:
        out.append(
            "us_iran_ceasefire"
            if re.search(r"ceasefire|truce", text)
            else "us_iran_peace_agreement"
        )
    elif category == "regime_change" and iran:
        out.append("us_iran_regime_change")
    elif category == "military_escalation" and iran:
        out.append("us_iran_military_escalation")
    elif category == "shipping_chokepoints":
        if re.search(r"tanker|target|seize|attack", text):
            out.append("tanker_attacks")
        elif "hormuz" in text:
            out.append("hormuz_normalization")
    elif category == "oil_infrastructure":
        out.append("oil_infrastructure_damage")
    elif category == "sanctions_exports" and iran:
        out.append("iran_exports_blockade")
    elif category == "opec_supply":
        if "opec" in text:
            out.append("opec_plus_supply")
        elif re.search(r"strategic petroleum|\bspr\b", text):
            out.append("spr_depletion")
    return out


# ------------------------------------------------------------------ quality
STALE_HOURS = 72
MIN_LIQUIDITY = 5_000
MIN_DEPTH = 1_000
MAX_SPREAD = 0.05
MIN_VOLUME = 10_000
POOR_FLAGS = {
    "stale",
    "illiquid",
    "wide_spread",
    "no_book",
    "disputed",
    "past_deadline",
}
_DISCRETION = re.compile(
    r"sole discretion|at the discretion|subjective|ambigu|may be resolved|clarification|"
    r"polymarket (will|may) (determine|use)|in the spirit of",
    re.I,
)


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00").replace(" ", "T")
        )
    except ValueError:
        return None


def quality(market, quote=None, last_history_t=None, now=None):
    """Return (grade, flags). market: stored pm_markets row as dict; quote: latest book summary."""
    now = now or datetime.now(timezone.utc)
    if market.get("closed"):
        return "resolved", ["resolved"]
    flags = []
    deadline = parse_ts(market.get("deadline"))
    if deadline and deadline < now:
        flags.append("past_deadline")
    if market.get("resolution_status") in ("proposed", "disputed", "challenged"):
        flags.append("disputed")
    last_trade_age = (
        (now.timestamp() - last_history_t) / 3600 if last_history_t else None
    )
    # volume_1wk is missing on some Gamma rows; treat missing as unknown, not zero.
    no_weekly_volume = (
        market.get("volume_1wk") is not None and market["volume_1wk"] <= 0
    )
    if no_weekly_volume or (
        last_trade_age is not None and last_trade_age > STALE_HOURS
    ):
        flags.append("stale")
    if quote is None or quote.get("bid") is None or quote.get("ask") is None:
        flags.append("no_book")
    else:
        if quote["ask"] - quote["bid"] > MAX_SPREAD + 1e-9:
            flags.append("wide_spread")
        # Notional depth is naturally tiny at tail prices (tail_price covers those), so only test mid-range books.
        mid_range = quote.get("mid") is not None and 0.03 <= quote["mid"] <= 0.97
        if (
            mid_range
            and (quote.get("bid_depth_usd") or 0) + (quote.get("ask_depth_usd") or 0)
            < MIN_DEPTH
        ):
            flags.append("illiquid")
    if (market.get("liquidity") or 0) < MIN_LIQUIDITY and "illiquid" not in flags:
        flags.append("illiquid")
    if (market.get("volume") or 0) < MIN_VOLUME:
        flags.append("low_volume")
    rules = market.get("rules") or ""
    if len(rules) < 250 or _DISCRETION.search(rules):
        flags.append("ambiguous")
    mid = quote.get("mid") if quote else None
    if mid is not None and (mid < 0.03 or mid > 0.97):
        flags.append("tail_price")
    grade = "poor" if POOR_FLAGS & set(flags) else "fair" if flags else "good"
    return grade, flags


def book_summary(book, band=0.05):
    """Best bid/ask, midpoint and notional depth within ``band`` of the touch."""
    bids = [(float(b["price"]), float(b["size"])) for b in book.get("bids") or []]
    asks = [(float(a["price"]), float(a["size"])) for a in book.get("asks") or []]
    bid = max((p for p, _ in bids), default=None)
    ask = min((p for p, _ in asks), default=None)
    mid = round((bid + ask) / 2, 4) if bid is not None and ask is not None else None
    return {
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "spread": round(ask - bid, 4) if mid is not None else None,
        "bid_depth_usd": round(
            sum(p * s for p, s in bids if bid is not None and p >= bid - band), 2
        ),
        "ask_depth_usd": round(
            sum(p * s for p, s in asks if ask is not None and p <= ask + band), 2
        ),
    }


def display_probability(quote, last_trade):
    """Polymarket's own display rule: midpoint unless the spread exceeds 10 cents, then last trade."""
    if quote and quote.get("mid") is not None and (quote.get("spread") or 0) <= 0.10:
        return quote["mid"], "midpoint"
    if last_trade is not None:
        return last_trade, "last_trade"
    return None, None


# ------------------------------------------------------------------ grouping
_MONTHS = r"jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t(ember)?)?|oct(ober)?|nov(ember)?|dec(ember)?"
_GROUP_STRIP = [
    rf"\b(by|before|after|on|in|until|through|end of|week of|during)?\s*({_MONTHS})\b(\s+\d{{1,2}}(st|nd|rd|th)?)?(,?\s*\d{{4}})?",
    r"\b(by|before|in|end of)\s+(q[1-4]\s*)?\d{4}\b",
    r"\b20\d\d\b",
    r"\b(by|before|on)\s*(\.{2,}|…)",
    r"_{2,}",
    r"\.{2,}|…",
    r"\?",
    r"\bweek of\b",
    r"\bend of\b",
]


def group_key(title):
    """Normalise a question so the same question with a different deadline shares a key."""
    text = title.lower()
    for pattern in _GROUP_STRIP:
        text = re.sub(pattern, " ", text, flags=re.I)
    text = re.sub(r"\b(by|before|on|in)\s*$", "", text.strip())
    text = re.sub(r"[^a-z0-9$%+.\- ]", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .-")


def group_kind(event_neg_risk, item_titles, title=""):
    """How markets inside one group relate. Probabilities are never combined across markets.

    deadline_ladder: cumulative "by/before <date>" questions (a later deadline can only add probability).
    date_series: "on/through/continues until <date>" questions, where no ordering is implied.
    """
    if len(item_titles) <= 1:
        return "single"
    if event_neg_risk:
        return "exclusive"
    if all(
        re.search(_MONTHS, t or "", re.I) or re.search(r"\d{4}", t or "")
        for t in item_titles
    ):
        cumulative = re.search(r"\b(by|before)\b", title or "", re.I) and not re.search(
            r"\b(on|through|continues)\b", title or "", re.I
        )
        return "deadline_ladder" if cumulative else "date_series"
    return "thresholds"

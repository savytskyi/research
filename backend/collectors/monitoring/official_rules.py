"""Deterministic topic tagging, not a physical-state or linguistic inference engine."""

import re
from datetime import date
from decimal import Decimal
from backend.collectors.monitoring.official_rules_legacy import (
    classify as legacy_classify,
)

VERSION = "saudi-official-keywords-v3"
# Explicit aliases only. Yanbu is a region, not a unique terminal/refinery.
ASSETS = {
    "sa_east_west_pipeline": r"\b(?:east[–— -]west\s+pipeline|petroline)\b|خط\s+(?:أنابيب\s+)?شرق\s*[-–]?\s*غرب|بترولاين",
    "sa_ras_tanura": r"\bras\s+tanura\b|رأس\s+تنورة|راس\s+تنورة",
    "sa_juaymah": r"\bju[’'`]?aymah\b|الجعيمة",
}
REGIONS = {"sa_yanbu": r"\byanbu\b|ينبع"}
TOPICS = {
    "pipeline": r"\bpipelines?\b|\bpetroline\b|أنابيب|بترولاين",
    "terminal": r"\b(?:oil|crude|export|marine)\s+terminals?\b|محطات\s+(?:النفط|تصدير)|موانئ\s+(?:النفط|تصدير)",
    "crude_export": r"\b(?:crude|oil)\s+exports?\b|\bexports?\s+(?:of\s+)?(?:crude|oil)\b|صادرات\s+(?:النفط|البترول)|تصدير\s+(?:النفط|البترول)",
    "refinery": r"\brefiner(?:y|ies)\b|\brefining\b|مصفاة|مصافي|التكرير",
}
OIL = r"\b(?:oil|crude|petroleum)\b|النفط|نفطي|البترول"
EVENTS = {
    "disruption": r"\bdisrupt(?:ion|ions|ed)?\b|تعطل|اضطراب|انقطاع",
    "attack_damage": r"\b(?:attacks?|attacked|damage[d]?|strikes?|fire|explosion|drone)\b|هجوم|استهداف|أضرار|حريق|انفجار",
    "shutdown": r"\b(?:shutdowns?|shut(?:ting)?\s*down|halt(?:ed|ing|s)?|suspend(?:ed|ing|s)?|suspension|stopp(?:ed|ing|age))\b|إيقاف|توقف|تعليق",
    "restart": r"\b(?:restart(?:ed|ing|s)?|resum(?:e[ds]?|ing|ption)|restor(?:e[ds]?|ing|ation))\b|استئناف|إعادة\s+تشغيل|استعادة",
    "reduced_capacity": (
        r"\b(?:reduc(?:e[ds]?|tion)|curtail(?:ed|ment)?|cuts?|cutting)\s+"
        r"(?:(?:in|of|its|the|crude|oil)\s+){0,4}(?:capacity|production|output|throughput|exports?)\b|"
        r"\b(?:capacity|production|output|throughput|exports?)\s+"
        r"(?:(?:was|were|is|has|been|being)\s+){0,3}(?:reduced|curtailed|cut)\b|"
        r"(?:خفض|تقليص|انخفاض)\s+(?:الطاقة\s+الإنتاجية|الإنتاج|الصادرات)"
    ),
    "maintenance": r"\b(?:maintenance|turnaround)\b|صيانة",
    "capacity": r"\b(?:capacity|ramp(?:ed|ing)?\s+up)\b|الطاقة\s+الإنتاجية|القدرة\s+الإنتاجية",
}


def matches(pattern, text):
    return list(dict.fromkeys(m.group(0) for m in re.finditer(pattern, text, re.I)))


def classify(text, version=VERSION):
    """Return matching sentence/line excerpts and exact rules/keywords.

    Event terms require oil/infrastructure context in the SAME sentence. Named
    assets and infrastructure topics are relevant even without an event verb.
    Mentions do not resolve pronouns or infer current physical state. Separate
    full-sentence rules extract explicit assertions, quantities and literal dates;
    unmatched, negated and ambiguous wording remains verbatim mention evidence.
    """
    if version in (
        "official-disruption-notices-v1",
        "official-disruption-notices-v2",
        "official-disruption-notices-v3",
        "official-disruption-notices-v4",
    ):
        from backend.collectors.monitoring.notice_rules import (
            classify as notice_classify,
        )

        return notice_classify(text, version)
    if version in ("saudi-official-keywords-v1", "saudi-official-keywords-v2"):
        return legacy_classify(text, version)
    if version != VERSION:
        raise ValueError(f"Unsupported official classifier: {version}")
    found = []
    seen = set()
    # Avoid splitting decimal capacities; HTML block boundaries are already newlines.
    for sentence in re.split(r"\n+|(?<=[.!?؟])\s+", text):
        sentence = sentence.strip()
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        assets = {k: matches(v, sentence) for k, v in ASSETS.items()}
        regions = {k: matches(v, sentence) for k, v in REGIONS.items()}
        topics = {k: matches(v, sentence) for k, v in TOPICS.items()}
        events = {k: matches(v, sentence) for k, v in EVENTS.items()}
        assets = {k: v for k, v in assets.items() if v}
        regions = {k: v for k, v in regions.items() if v}
        topics = {k: v for k, v in topics.items() if v}
        events = {k: v for k, v in events.items() if v}
        oil = matches(OIL, sentence)
        if not (oil or assets) and matches(
            r"\b(?:software|data|sales|talent)\s+pipeline", sentence
        ):
            topics.pop("pipeline", None)
        if not (assets or regions or topics or (oil and events)):
            continue
        rules = (
            ["asset:" + k for k in assets]
            + ["region:" + k for k in regions]
            + ["topic:" + k for k in topics]
            + ["event:" + k for k in events]
        )
        keywords = sorted(
            set(
                sum(
                    list(assets.values())
                    + list(regions.values())
                    + list(topics.values())
                    + list(events.values()),
                    [],
                )
                + oil
            )
        )
        # Multiple named assets share the excerpt; this is not a subject/verb assertion.
        targets = [(a, "SA") for a in assets] + [("", r) for r in regions]
        if not targets:
            saudi = matches(r"\bSaudi(?:\s+Arabia)?\b|السعودية|المملكة", sentence)
            targets = [("", "SA" if saudi else "unspecified")]
        for asset, region in targets:
            for event in events or {"infrastructure_mention": []}:
                found.append(
                    {
                        "asset_id": asset,
                        "region_id": region,
                        "claim_type": event + "_mention" if events else event,
                        "claim_text": sentence,
                        "claimed_status": "unknown",
                        "rules": rules,
                        "keywords": keywords,
                    }
                )
        assertion = explicit_assertion(sentence, targets, rules, keywords)
        if assertion:
            found.append(assertion)
    return found


# Full-sentence assertion grammar. No nearby-verb heuristics, pronoun resolution,
# negation inversion, relative dates, multi-subject attribution or physical inference.
SUBJECT = (
    r"(?:the\s+)?(?:"
    + "|".join(ASSETS.values())
    + r"|Yanbu(?:\s+(?:refinery|terminal))?|Saudi Arabia|"
    r"(?:oil|crude|export|marine)\s+terminal|refinery|pipeline)"
)
PREDICATES = {
    "shut": r"(?:(?:is|was|has been|had been)\s+(?:shut down|halted|suspended)|(?:has\s+)?shut down)",
    "operating_reduced": r"(?:is|was)\s+operating at reduced capacity",
    "operating": r"(?:(?:is|was)\s+(?:operational|operating(?: normally)?)|(?:has\s+)?(?:restarted|resumed operations))",
    "restarting": r"(?:is|was)\s+(?:restarting|resuming operations)",
}
PLANNED = {
    "shut": r"will\s+(?:be shut down|shut down)",
    "operating": r"will\s+(?:restart|resume operations)",
}
DATES = (
    r"(?:\s+(?:on|since|from)\s+(?P<start>\d{4}-\d{2}-\d{2})"
    r"(?:\s+(?:until|through)\s+(?P<end>\d{4}-\d{2}-\d{2}))?)?"
)
NUMBER = r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?P<scale>million|thousand)?\s+barrels(?:\s+of\s+oil)?\s+per\s+day"
QUANTITIES = {
    "capacity_statement": r"has\s+(?:a\s+)?capacity\s+of\s+" + NUMBER,
    "throughput_statement": r"is\s+operating\s+at\s+" + NUMBER,
    "production_reduction_statement": r"(?:has\s+)?reduced\s+(?:its\s+)?(?:crude\s+oil|oil|crude)\s+production\s+by\s+"
    + NUMBER,
}


def explicit_assertion(sentence, targets, rules, keywords):
    if len(targets) != 1:
        return None
    candidates = [
        ("status_statement", status, predicate)
        for status, predicate in PREDICATES.items()
    ]
    candidates += [
        ("planned_status_statement", status, predicate)
        for status, predicate in PLANNED.items()
    ]
    candidates += [
        (kind, "unknown", predicate) for kind, predicate in QUANTITIES.items()
    ]
    for kind, status, predicate in candidates:
        match = re.fullmatch(
            r"(?P<subject>"
            + SUBJECT
            + r")\s+(?P<predicate>"
            + predicate
            + r")"
            + DATES
            + r"[.!]?",
            sentence,
            re.I,
        )
        if not match:
            continue
        fields = match.groupdict()
        start, end = fields.get("start") or "", fields.get("end") or ""
        if kind == "planned_status_statement" and not start:
            return None
        try:
            for value in (start, end):
                if value:
                    date.fromisoformat(value)
        except ValueError:
            return None
        if end and end < start:
            return None
        value, unit = "", ""
        if fields.get("number"):
            scale = {"million": 1_000_000, "thousand": 1000}.get(
                (fields.get("scale") or "").lower(), 1
            )
            value = format(
                (Decimal(fields["number"].replace(",", "")) * scale).normalize(), "f"
            )
            unit = "barrels/day"
        return dict(
            asset_id=targets[0][0],
            region_id=targets[0][1],
            claim_type=kind,
            claim_text=sentence,
            claimed_status=status,
            value=value,
            unit=unit,
            effective_from=start,
            effective_until=end,
            rules=rules
            + ["assertion:" + (status if kind.endswith("status_statement") else kind)],
            keywords=sorted(set(keywords + [match.group("predicate")])),
        )
    return None

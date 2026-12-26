"""Frozen v1/v2 rules for validating immutable historical evidence. Do not edit."""

import re

VERSION = "saudi-official-keywords-v2"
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
    "shutdown": r"\b(?:shutdowns?|shut\s*down|halt(?:ed)?|suspend(?:ed)?|stopp(?:ed|age))\b|إيقاف|توقف|تعليق",
    "restart": r"\b(?:restart(?:ed|s)?|resum(?:e[ds]?|ption)|restor(?:ed|ation))\b|استئناف|إعادة\s+تشغيل|استعادة",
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
    No pronoun resolution, numerical extraction, negation inference or current
    status inference. Negated/planned statements remain verbatim mentions.
    """
    events_table = EVENTS
    if version == "saudi-official-keywords-v1":
        events_table = {
            **EVENTS,
            "reduced_capacity": r"\b(?:reduc(?:ed|tion)|curtail(?:ed|ment)?|cuts?)\b|خفض|تقليص|انخفاض",
        }
    found = []
    seen = set()
    # Avoid splitting decimal capacities; HTML block boundaries are already newlines.
    for sentence in re.split(r"\n+|(?<=[.!?؟])\s+(?=[A-Z\"“أإا])", text):
        sentence = sentence.strip()
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        assets = {k: matches(v, sentence) for k, v in ASSETS.items()}
        regions = {k: matches(v, sentence) for k, v in REGIONS.items()}
        topics = {k: matches(v, sentence) for k, v in TOPICS.items()}
        events = {k: matches(v, sentence) for k, v in events_table.items()}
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
    return found

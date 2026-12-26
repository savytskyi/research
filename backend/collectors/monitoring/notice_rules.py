"""Conservative deterministic notice tags. Tags are not physical-state assertions."""

import re
from decimal import Decimal

VERSION = "official-disruption-notices-v4"
VERSIONS = (
    "official-disruption-notices-v1",
    "official-disruption-notices-v2",
    "official-disruption-notices-v3",
    VERSION,
)
SOURCES = ("ukmto", "jmic", "libya_noc", "iraq_somo", "cpc", "marad")
REGIONS = {
    "red_sea": r"Red Sea|البحر الأحمر",
    "hormuz": r"(?:Strait of )?Hormuz|مضيق هرمز",
    "gulf_of_oman": r"Gulf of Oman|خليج عمان",
    "suez": r"Suez(?: Canal)?|قناة السويس",
    "bab_el_mandeb": r"Bab\s*(?:el|al)[ -]Mand[ae]b|باب المندب",
    "libya": r"Libya|ليبيا|Sirte|سرت",
    "iraq": r"Iraq|العراق|العراقية",
}
ASSETS = {
    "safesea_vishnu": r"SAFESEA VISHNU",
    "zefyros": r"ZEFYROS",
    "khor_al_zubair": r"Khor (?:al[ -])?Zubair|خور الزبير",
    "cpc_marine_terminal": r"CPC Marine Terminal|Marine Terminal of (?:the )?Caspian Pipeline Consortium",
    "cpc_pipeline": r"Tengiz[–—-]Novorossiysk|CPC pipeline",
    "sharara_oilfield": r"(?:El[ -])?Sharara|الشرارة",
    "el_feel_oilfield": r"El[ -]Feel|الفيل",
    "ras_lanuf_terminal": r"Ras Lanuf|رأس لانوف",
    "es_sider_terminal": r"Es[ -]Sider|السدرة",
    "zawiya_refinery": r"Zawiya refinery|مصفاة الزاوية",
    "iraq_turkey_pipeline": r"Iraq[–— -]Turkey pipeline|Kirkuk[–— -]Ceyhan|كركوك.{0,10}جيهان",
    "ceyhan_terminal": r"Ceyhan|جيهان",
    "basra_terminal": r"Basra (?:Oil |Export )?Terminal|ميناء البصرة النفطي",
}
EVENTS = {
    "maritime_security": r"\b(?:advisory|warning|incident|suspicious activity|security threat)\b|الملاحة البحرية|الأمن البحري",
    "attack_damage": r"\b(?:attack(?:ed|s)?|damage[d]?|explosion|fire|projectile|drone)\b|هجوم|استهداف|أضرار|حريق|انفجار",
    "shutdown": r"\b(?:shutdown|shut down|halt(?:ed)?|suspend(?:ed)?|stopp(?:ed|age)|closures?)\b|إغلاق|اغلاق|توقف|إيقاف|تعليق",
    "restart": r"\b(?:restart(?:ed)?|resum(?:e[ds]?|ption)|restor(?:e[ds]?|ation))\b|استئناف|إعادة تشغيل|اعادة تشغيل",
    "force_majeure": r"\bforce majeure\b|القوة القاهرة",
    "reduced_capacity": r"\b(?:reduced capacity|curtailment|production cuts?|reduction in (?:production|capacity))\b|خفض الإنتاج|تقليص الإنتاج",
    "maintenance": r"\b(?:maintenance|turnaround|repairs?)\b|صيانة",
}
CONTEXT = r"\b(?:oil|crude|petroleum|pipeline|terminal|refinery|oilfield|tanker|shipping|vessel|maritime)\b|النفط|نفطي|أنبوب|أنابيب|مصفاة|حقل|ميناء|ناقلة|الناقلات|الملاحة"
ASSET_KIND = {
    "pipeline": r"\bpipeline\b|أنبوب|أنابيب",
    "export_terminal": r"\bterminal\b|ميناء",
    "refinery": r"\brefinery\b|مصفاة",
    "oilfield": r"\boil\s*field\b|حقل",
}
# Only exact full sentences become statuses. Negation, future, conditionals,
# reported speech, consideration and causal chains cannot match this grammar.
SUBJECT = (
    r"(?:The\s+)?(?:"
    + "|".join(ASSETS.values())
    + r"|oilfield|refinery|pipeline|export terminal)"
)
PREDICATES = {
    "shut": r"(?:is|was) (?:shut down|closed|halted|suspended)",
    "operating": r"(?:has restarted|has resumed operations|is operating normally)",
    "operating_reduced": r"is operating at reduced capacity",
}
QUANTITY = re.compile(
    r"(?P<n>\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<s>million|thousand|مليون|ألف|الف)?\s*(?P<u>barrels per day|bpd|barrels|tonnes per year|tonnes|طن|برميل يوميا|برميل يومياً)",
    re.I,
)


# Additions apply to the current version. Earlier grammars are frozen in notice_rules_legacy.
ASSETS.update(
    sharara_oilfield=r"(?:El[ -])?Sharara(?: oilfield)?|(?:حقل\s+)?الشرارة",
    el_feel_oilfield=r"El[ -]Feel(?: oilfield)?|(?:حقل\s+)?الفيل",
)
EVENTS["shutdown"] = EVENTS["shutdown"].replace("closures?", "closures?|closed")
EVENTS["capacity"] = (
    r"\b(?:capacity|throughput|production|storage)\b|الطاقة الإنتاجية|الطاقة الانتاجية|الإنتاج|الانتاج"
)
SUBJECT = (
    r"(?:The\s+)?(?:"
    + "|".join(ASSETS.values())
    + r"|oilfield|refinery|pipeline|export terminal)"
)
NUMBER = r"(?<![\w.,٫٬])(?P<n>(?:[0-9٠-٩]{1,3}(?:[,٬][0-9٠-٩]{3})+|[0-9٠-٩]+)(?:[.٫][0-9٠-٩]+)?)"
QUANTITY = re.compile(
    NUMBER + r"\s*(?P<s>million|thousand|مليون|ألف|الف)?\s*"
    r"(?P<u>barrels?(?: (?:per|a) day| daily|/day)|bbl/d|b/d|bpd|tonnes (?:per year|per day)|barrels?(?!\s*(?:/|per\b|a\b|daily\b))|tonnes(?!\s*(?:/|per\b|daily\b))|برميل يومي[ااً]+|برميل(?:اً)? في اليوم|طن(?:اً)?(?: سنوياً)?)(?![\w/])",
    re.I,
)
SCALES = {
    "million": 1000000,
    "thousand": 1000,
    "مليون": 1000000,
    "ألف": 1000,
    "الف": 1000,
}
AUTHORITY = r"(?:The\s+)?(?:NOC|National Oil Corporation|SOMO|CPC)"
FORCE_MAJEURE = {
    "force_majeure_declared": [
        r"Force majeure (?:has been|is) declared (?:at|on|for) " + SUBJECT,
        AUTHORITY
        + r" (?:has declared|declared) force majeure (?:at|on|for) "
        + SUBJECT,
        r"تم (?:إعلان|اعلان) القوة القاهرة (?:في|على|عن) " + SUBJECT,
    ],
    "force_majeure_lifted": [
        r"Force majeure (?:has been|is) lifted (?:at|on|for) " + SUBJECT,
        AUTHORITY + r" (?:has lifted|lifted) force majeure (?:at|on|for) " + SUBJECT,
        r"تم رفع القوة القاهرة (?:في|على|عن) " + SUBJECT,
    ],
}


def quantity_unit(unit):
    unit = unit.lower()
    if unit in ("bpd", "bbl/d", "b/d") or re.fullmatch(
        r"barrels?(?: (?:per|a) day| daily|/day)|برميل يومي[ااً]+|برميل(?:اً)? في اليوم",
        unit,
    ):
        return "barrels/day"
    if unit.startswith("barrel"):
        return "barrels"
    if unit.startswith("طن"):
        return "tonnes/year" if "سنوياً" in unit else "tonnes"
    return {"tonnes per year": "tonnes/year", "tonnes per day": "tonnes/day"}.get(
        unit, unit
    )


def classify(text, version=VERSION):
    if version in VERSIONS[:2]:
        from backend.collectors.monitoring.notice_rules_legacy import (
            classify as legacy_classify,
        )

        return legacy_classify(text, version)
    if version == "official-disruption-notices-v3":
        from backend.collectors.monitoring.notice_rules_v3 import (
            classify as v3_classify,
        )

        return v3_classify(text, version)
    if version != VERSION:
        raise ValueError("Unsupported notice rules")
    asset_patterns = {k: r"(?<!\w)(?:" + p + r")(?!\w)" for k, p in ASSETS.items()}
    region_patterns = {k: r"(?<!\w)(?:" + p + r")(?!\w)" for k, p in REGIONS.items()}
    out, seen = [], set()
    for sentence in re.split(r"\n+|(?<=[.!?؟])\s+", text):
        sentence = sentence.strip()
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        assets = [k for k, p in asset_patterns.items() if re.search(p, sentence, re.I)]
        if not assets and not re.search(CONTEXT, sentence, re.I):
            continue
        regions = [
            k for k, p in region_patterns.items() if re.search(p, sentence, re.I)
        ]
        events = [k for k, p in EVENTS.items() if re.search(p, sentence, re.I)]
        kinds = [k for k, p in ASSET_KIND.items() if re.search(p, sentence, re.I)]
        quantities = list(QUANTITY.finditer(sentence))
        if not events and not kinds and not quantities:
            continue
        targets = [
            (a, regions[0] if len(regions) == 1 else "unspecified") for a in assets
        ]
        if not targets:
            targets = [("", r) for r in regions] or [("", "unspecified")]
        rules = (
            ["event:" + k for k in events]
            + ["asset:" + k for k in assets]
            + ["region:" + k for k in regions]
            + ["asset_kind:" + k for k in kinds]
        )
        if not rules:
            rules = ["topic:reported_quantity"]
        keywords = sorted(
            {
                m.group()
                for p in [
                    CONTEXT,
                    *EVENTS.values(),
                    *asset_patterns.values(),
                    *region_patterns.values(),
                    *ASSET_KIND.values(),
                ]
                for m in re.finditer(p, sentence, re.I)
            }
        )
        if not keywords:
            keywords = [m.group() for m in quantities]
        base = dict(
            asset_id="",
            region_id=regions[0] if len(regions) == 1 else "unspecified",
            claim_text=sentence,
            claimed_status="unknown",
            rules=rules,
            keywords=keywords,
        )
        for asset, region in targets:
            targeted = {**base, "asset_id": asset, "region_id": region}
            out.extend(
                {**targeted, "claim_type": event + "_mention"}
                for event in events or ["infrastructure"]
            )
            if len(targets) == 1:
                for state, predicate in PREDICATES.items():
                    if re.fullmatch(
                        SUBJECT + r"\s+" + predicate + r"[.!]?", sentence, re.I
                    ):
                        out.append(
                            {
                                **targeted,
                                "claim_type": "status_statement",
                                "claimed_status": state,
                                "rules": rules + ["assertion:" + state],
                            }
                        )
                for state, patterns in FORCE_MAJEURE.items():
                    if any(
                        re.fullmatch(pattern + r"[.!؟]?", sentence, re.I)
                        for pattern in patterns
                    ):
                        out.append(
                            {
                                **targeted,
                                "claim_type": "force_majeure_statement",
                                "claimed_status": state,
                                "rules": rules + ["assertion:" + state],
                            }
                        )
        # Preserve quantities even when several assets/regions are mentioned.
        # Do not attach an ambiguous quantity to any individual named asset.
        quantity_target = (
            {**base, "asset_id": targets[0][0]} if len(targets) == 1 else base
        )
        for i, m in enumerate(quantities):
            numeric = (
                m["n"]
                .translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
                .replace(",", "")
                .replace("٬", "")
            )
            value = Decimal(numeric) * SCALES.get((m["s"] or "").lower(), 1)
            out.append(
                {
                    **quantity_target,
                    "claim_type": f"reported_quantity_{i + 1}_mention",
                    "value": format(value, "f"),
                    "unit": quantity_unit(m["u"]),
                    "rules": rules + ["quantity:literal_unit"],
                    "keywords": sorted(set(keywords + [m.group()])),
                }
            )
    return out

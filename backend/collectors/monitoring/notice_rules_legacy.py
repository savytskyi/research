"""Frozen v1/v2 notice classifiers for immutable evidence replay. Do not edit rules."""

import re
from decimal import Decimal

VERSION = "official-disruption-notices-v2"
VERSIONS = ("official-disruption-notices-v1", VERSION)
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


def classify(text, version=VERSION):
    if version not in VERSIONS:
        raise ValueError("Unsupported notice rules")
    # Preserve the first locally collected vintage when adding explicit Arabic
    # quantities and named Iraqi assets. Validation replays the frozen version.
    assets_rules = (
        ASSETS
        if version == VERSION
        else {
            k: v
            for k, v in ASSETS.items()
            if k not in ("safesea_vishnu", "zefyros", "khor_al_zubair")
        }
    )
    quantity_rule = (
        QUANTITY
        if version == VERSION
        else re.compile(
            r"(?P<n>\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<s>million|thousand)?\s*(?P<u>barrels per day|bpd|barrels|tonnes per year|tonnes|برميل يوميا|برميل يومياً)",
            re.I,
        )
    )
    subject_rule = (
        r"(?:The\s+)?(?:"
        + "|".join(assets_rules.values())
        + r"|oilfield|refinery|pipeline|export terminal)"
    )
    out = []
    seen = set()
    for sentence in re.split(r"\n+|(?<=[.!?؟])\s+", text):
        sentence = sentence.strip()
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        if not re.search(CONTEXT, sentence, re.I):
            continue
        assets = [k for k, p in assets_rules.items() if re.search(p, sentence, re.I)]
        regions = [k for k, p in REGIONS.items() if re.search(p, sentence, re.I)]
        events = [k for k, p in EVENTS.items() if re.search(p, sentence, re.I)]
        kinds = [k for k, p in ASSET_KIND.items() if re.search(p, sentence, re.I)]
        if not events and not kinds:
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
        keywords = sorted(
            {
                m.group()
                for p in [
                    CONTEXT,
                    *EVENTS.values(),
                    *assets_rules.values(),
                    *REGIONS.values(),
                    *ASSET_KIND.values(),
                ]
                for m in re.finditer(p, sentence, re.I)
            }
        )
        for asset, region in targets:
            base = dict(
                asset_id=asset,
                region_id=region,
                claim_text=sentence,
                claimed_status="unknown",
                rules=rules,
                keywords=keywords,
            )
            out.extend(
                {**base, "claim_type": event + "_mention"}
                for event in events or ["infrastructure"]
            )
            if len(targets) == 1:
                for state, predicate in PREDICATES.items():
                    if re.fullmatch(
                        subject_rule + r"\s+" + predicate + r"[.!]?", sentence, re.I
                    ):
                        out.append(
                            {
                                **base,
                                "claim_type": "status_statement",
                                "claimed_status": state,
                                "rules": rules + ["assertion:" + state],
                            }
                        )
                # A quantity mention preserves the literal unit; it is NOT lost supply.
                for i, m in enumerate(quantity_rule.finditer(sentence)):
                    scale = {
                        "million": 1000000,
                        "thousand": 1000,
                        "مليون": 1000000,
                        "ألف": 1000,
                        "الف": 1000,
                    }.get((m["s"] or "").lower(), 1)
                    unit = {
                        "طن": "tonnes",
                        "bpd": "barrels/day",
                        "barrels per day": "barrels/day",
                        "برميل يوميا": "barrels/day",
                        "برميل يومياً": "barrels/day",
                    }.get(m["u"].lower(), m["u"].lower())
                    out.append(
                        {
                            **base,
                            "claim_type": f"reported_quantity_{i + 1}_mention",
                            "value": format(
                                Decimal(m["n"].replace(",", "")) * scale, "f"
                            ),
                            "unit": unit,
                            "rules": rules + ["quantity:literal_unit"],
                            "keywords": sorted(set(keywords + [m.group()])),
                        }
                    )
    return out

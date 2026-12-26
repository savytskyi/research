"""Regional inventory selectors: separate observations, never regional sums."""

from functools import cache
import math
from .countries import by_iso2, countries
from backend.common.seasonal_dates import add_months, month_range

COLLECTING_TERMS = {
    "Australian Petroleum Statistics": (
        "CC BY 4.0 with Commonwealth/APS attribution; third-party, logo, arms and image exceptions. Acquisition mode is retained per series. An official browser workbook import does not establish unattended refresh success.",
        "https://www.energy.gov.au/copyright",
    ),
    "Statistics Canada": (
        "Statistics Canada Open Licence permits attributed reuse including commercial use. Documented WDS full-table ZIP exports are allowed; direct CSV paths disallowed by robots are not fetched.",
        "https://www.statcan.gc.ca/en/reference/licence",
    ),
    "DESNZ": (
        "UK Open Government Licence v3.0 with attribution. Public monthly workbook and notes retained; third-party exceptions apply.",
        "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
    ),
    "ANRE via e-Stat": (
        "Independently published e-Stat reserve bulletins; attributed reuse and processing allowed. Blocked ANRE website is not accessed.",
        "https://www.e-stat.go.jp/en/terms-of-use",
    ),
    "EIA": (
        "U.S. government data generally public domain; acknowledge EIA. API uses the configured key; no restricted endpoints.",
        "https://www.eia.gov/about/copyrights_reuse.php",
    ),
    "JODI": (
        (
            "Free complete statistical downloads explicitly offered. JODI reserves "
            "intellectual-property rights; no blanket open licence or express automation grant "
            "identified. Existing bounded annual downloads retained; no commercial redistribution "
            "licence asserted."
        ),
        "https://www.jodidata.org/terms-of-use.aspx",
    ),
    "Eurostat": (
        "Statistical reuse with attribution; country/third-party exceptions apply. Native API permits programmatic access. Processing is our responsibility; Eurostat is not responsible for derived presentations.",
        "https://ec.europa.eu/eurostat/help/copyright-notice",
    ),
    "METI": (
        "Official e-Stat download channel permits attributed reuse/processing including commercial use. Selected paths permitted by robots; blocked METI website is not bypassed.",
        "https://www.e-stat.go.jp/en/terms-of-use",
    ),
    "Mysteel": (
        "Existing commercial refinery survey; not an official national inventory. Rights and access subject to existing Mysteel integration terms.",
        "https://www.mysteel.net/",
    ),
}

ACCESS = [
    dict(
        source="IEA Oil Stocks of IEA Countries",
        collecting=False,
        url="https://www.iea.org/data-and-statistics/data-tools/oil-stocks-of-iea-countries",
        terms="https://www.iea.org/terms/creative-commons-cc-licenses",
        checked="2026-10-12",
        history="Public selector starts October 2008; automated history not collected.",
        frequency="monthly",
        reason="Tool is labelled CC BY 4.0; its api.iea.org delivery host disallows all automated paths in robots.txt. Disabled; no automated collector. Days of prior-year net-import cover, not physical volumes or demand cover.",
    ),
    dict(
        source="Enterprise Singapore",
        collecting=False,
        url="https://statlink.enterprisesg.gov.sg/",
        terms="https://statlink.enterprisesg.gov.sg/TermsOfUse.aspx",
        checked="2026-10-12",
        history="Licensed downloadable historical range unverified.",
        frequency="weekly",
        reason=(
            "StatLink subscription reports; terms limit use to personal, non-commercial internal use "
            "and require written consent for redistribution. Automation permission unverified. On-land "
            "light/middle distillates and residues cover only surveyed terminals; not gasoline-only or "
            "national total."
        ),
    ),
    dict(
        source="FOIZ/FEDCom",
        collecting=False,
        url="https://foiz.gov.ae/",
        terms="https://foiz.gov.ae/copyright/",
        checked="2026-10-12",
        history="Publication began January 2017; accessible licensed history not verified.",
        frequency="weekly",
        reason="Current statistics URL returns 404; copyright page contains no terms. Reliable public feed and database rights unresolved. Fujairah light/middle/heavy distillates and residues are terminal stocks, not UAE national stocks.",
    ),
    dict(
        source="PAJ",
        collecting=False,
        url="https://stats.paj.gr.jp/en/guidelines",
        terms="https://stats.paj.gr.jp/en/guidelines",
        checked="2026-10-12",
        history="Delayed current free bulletins; paid history separate.",
        frequency="weekly",
        reason=(
            "Accumulated-history disclosure requires PAJ approval except data currently on free page. "
            "No unrestricted automation/database permission verified; finished-product stocks suspended "
            "from March 2026 per existing source audit. Retained PAJ files excluded."
        ),
    ),
    dict(
        source="KNOC/Petronet",
        collecting=False,
        url="https://www.petronet.co.kr/v4/main.jsp",
        terms="https://www.petronet.co.kr/v4/htm/popup/footer_pop03.html",
        checked="2026-10-12",
        history="Permitted inventory history unverified.",
        frequency="monthly",
        reason="Copyright policy prohibits independent databases/information services, including internal nonprofit uses. No collection. Korean JODI observations remain a separately published source.",
    ),
]


@cache
def _regions():
    return {
        "North America": {"US", "CA", "MX"},
        "Europe": {c["iso2"] for c in countries() if c["region"] == "Europe"},
        "Northeast Asia": {"CN", "JP", "KR", "TW", "HK", "MO", "MN"},
        "Singapore": {"SG"},
        "Fujairah / Middle East": {
            "AE",
            "BH",
            "IR",
            "IQ",
            "IL",
            "JO",
            "KW",
            "LB",
            "OM",
            "PS",
            "QA",
            "SA",
            "SY",
            "YE",
        },
    }


def ownership(row):
    explicit = row.get("metadata", {}).get("ownership")
    if explicit:
        return explicit
    native = row.get("metadata", {}).get("native", {})
    flow = native.get("stk_flow", native.get("nrg_bal", ""))
    if flow == "STKCL_EUE_NAT_GOV" or row["scope"] == "strategic":
        return "government / strategic"
    if flow == "STKCL_EUE_NAT_CSE":
        return "central stockholding entity"
    if flow in ("STKCL_EUE_NAT_EO", "STKCL_EUE_NAT_CEO_DIR"):
        return "obligated industry (may include emergency stocks)"
    if row["scope"] == "commercial_excluding_spr" or row["source"] == "Mysteel":
        return "commercial / surveyed"
    return "not separately identified"


def inventory_view(catalog):
    from .prepared import browser_series

    rows = [
        s
        for s in catalog["series"]
        if s["commodity"] == "oil"
        and s["metric"] in ("stocks", "stock_adjustment", "stock_change")
        and (s.get("summary") or {}).get("latest_value") is not None
    ]
    series = [
        {
            **browser_series(s),
            "ownership": ownership(s),
            "acquisition": s.get("metadata", {}).get("acquisition"),
            "measure": s.get("metadata", {}).get("inventory_measure")
            or (
                "net bilateral adjustment"
                if s["metric"] == "stock_adjustment"
                else "reported days of cover"
                if s["unit"] == "days"
                else "reported stock change"
                if s["metric"] == "stock_change"
                else "physical closing stocks"
            ),
            "definition": s.get("metadata", {}).get("definition")
            or s.get("metadata", {}).get("definition_note")
            or s.get("metadata", {}).get("limitation")
            or s["title"],
        }
        for s in rows
    ]
    regions = []
    for name, members in _regions().items():
        selected = [
            s
            for s in series
            if s["country"] in members
            or (name == "Fujairah / Middle East" and s.get("facility") == "fujairah")
        ]
        regions.append(
            dict(
                name=name,
                countries=sorted({s["country"] for s in selected if s["country"]}),
                configured_countries=sorted(members),
                series_ids=[s["id"] for s in selected],
            )
        )
    return dict(
        schema_version=1,
        published_at=catalog["published_at"],
        regions=regions,
        series=series,
        access=ACCESS,
        source_terms=[
            dict(
                source=source,
                reason=COLLECTING_TERMS.get(
                    source,
                    ("Consult source-specific terms; no blanket licence asserted.", ""),
                )[0],
                terms=COLLECTING_TERMS.get(source, ("", ""))[1],
            )
            for source in sorted({s["source"] for s in series})
        ],
        methodology=(
            "Available country/source series only; no global or regional totals. Dates, frequencies, "
            "units, survey coverage, overlapping products, territorial and emergency-stock definitions "
            "remain separate. Changes require consecutive native periods. Seasonal comparisons require "
            "all five prior matching periods; weekly comparisons use 52-week intervals. Historical "
            "percentiles use prior five years with coverage thresholds. Cover denominators remain "
            "source-specific: EIA days of supply, Japanese consumption/IEA legal bases and Eurostat "
            "emergency-stock cover are not interchangeable. Product-equivalent volumes and bilateral "
            "adjustments are not physical closing stocks."
        ),
    )


# Fixed-country JODI basket (Market Pulse "International oil inventories") -----------------------------------------
# The only aggregate built from these series. It sums JODI end-month closing stocks over one fixed set of countries.
# Each member reports every month of the comparison period under a single JODI series per product. This is a
# reporting-country basket, never a world or regional total: membership is decided once for the whole period, so
# the current year and every comparison year use the same countries. Missing months exclude a country; they are
# never filled or read as zero.
BASKET_PRODUCTS = {
    "crude": dict(label="Crude oil", codes=("CRUDEOIL",)),
    "products": dict(label="Refined petroleum products", codes=("TOTPRODS",)),
    # CRUDEOIL (primary, excluding NGL and other primary oil) and TOTPRODS (secondary) are disjoint JODI categories.
    # TOTCRUDE, NGL and OTHERCRUDE are never used, because they would overlap or extend the crude definition.
    "combined": dict(
        label="Crude oil + refined products", codes=("CRUDEOIL", "TOTPRODS")
    ),
}
BASKET_FLOW, BASKET_NATIVE_UNIT, BASKET_UNIT = "CLOSTLV", "KBBL", "kb"
BASKET_MIN_COUNTRIES = 10
# A later end month is chosen only while its basket keeps at least 95% of the broadest candidate's countries.
BASKET_TOLERANCE = 0.05
BASKET_LOOKBACK = 6


def basket_start(end, window):
    """December before the first comparison year, so January changes of every compared year exist."""
    return f"{int(end[:4]) - window - 1:04d}-12"


def validated_stocks(rows, codes):
    """{country: {code: {YYYY-MM: kb}}} from catalog rows, countries rejected for unit or definition problems, and
    {country: [(period, reason)]} for invalid values (negative or non-finite), which are kept out as missing months.

    rows: [{code, country, unit, observations: [(YYYY-MM, value | None, native dict)]}]. Null values stay missing."""
    clean, rejected, invalid, seen = {}, {}, {}, set()
    for row in rows:
        code, country = row["code"], row["country"]
        if code not in codes or not country:
            continue
        if (code, country) in seen:
            rejected[country] = (
                f"{code}: more than one stock series; a single definition is required"
            )
            continue
        seen.add((code, country))
        if row["unit"] != BASKET_UNIT:
            rejected[country] = f"{code}: unit {row['unit']}, expected {BASKET_UNIT}"
            continue
        values, problem = {}, None
        for period, value, native in row["observations"]:
            if native and (
                native.get("UNIT_MEASURE"),
                native.get("FLOW_BREAKDOWN"),
                native.get("ENERGY_PRODUCT"),
            ) != (BASKET_NATIVE_UNIT, BASKET_FLOW, code):
                problem = f"{code} {period}: native {native.get('ENERGY_PRODUCT')}/{native.get('FLOW_BREAKDOWN')}/{native.get('UNIT_MEASURE')}"
                break
            if value is None:
                continue
            if not math.isfinite(value) or value < 0:
                invalid.setdefault(country, []).append(
                    (period[:7], f"{code} {period[:7]}: invalid closing stock {value}")
                )
                continue
            values[period[:7]] = float(value)
        if problem:
            rejected[country] = problem
            continue
        clean.setdefault(country, {})[code] = values
    for country in rejected:
        clean.pop(country, None)
    return clean, rejected, invalid


def basket_members(clean, codes, start, end):
    """Countries reporting every code in every month start..end."""
    need = month_range(start, end)
    return sorted(
        c
        for c, by_code in clean.items()
        if all(
            code in by_code and all(p in by_code[code] for p in need) for code in codes
        )
    )


def choose_end(candidates):
    """The latest end month whose basket keeps >= (1 - tolerance) of the broadest candidate basket."""
    broadest = max((c["countries"] for c in candidates), default=0)
    eligible = [
        c
        for c in candidates
        if c["countries"] >= BASKET_MIN_COUNTRIES
        and c["countries"] >= (1 - BASKET_TOLERANCE) * broadest
    ]
    return max(eligible, key=lambda c: c["end"])["end"] if eligible else None


def jodi_basket(rows, product, window, end=None):
    """Stable-membership basket totals in million barrels (no seasonal statistics; see inventory_intel.api)."""
    if product not in BASKET_PRODUCTS:
        raise ValueError(f"product must be one of {', '.join(BASKET_PRODUCTS)}")
    spec = BASKET_PRODUCTS[product]
    codes = spec["codes"]
    clean, rejected, invalid = validated_stocks(rows, codes)
    observed = [
        p for by_code in clean.values() for code in codes for p in by_code.get(code, {})
    ]
    base = dict(
        product=product,
        label=spec["label"],
        codes=list(codes),
        window=window,
        flow=BASKET_FLOW,
        unit="million bbl",
        products=[dict(id=k, label=v["label"]) for k, v in BASKET_PRODUCTS.items()],
        warnings=[],
    )
    if not observed:
        return dict(
            base,
            available=False,
            candidates=[],
            countries=[],
            excluded=[],
            totals=[],
            warnings=[
                "No JODI closing-stock observations are stored for this product."
            ],
        )
    newest = max(observed)
    candidates = []
    for i in range(BASKET_LOOKBACK):
        e = add_months(newest, -i)
        candidates.append(
            dict(
                end=e,
                start=basket_start(e, window),
                countries=len(basket_members(clean, codes, basket_start(e, window), e)),
            )
        )
    default_end = choose_end(candidates)
    if end is not None and end not in {c["end"] for c in candidates}:
        raise ValueError(
            f"end must be one of {', '.join(c['end'] for c in candidates)}"
        )
    end = end or default_end
    if end is None:
        return dict(
            base,
            available=False,
            candidates=candidates,
            default_end=None,
            countries=[],
            excluded=[],
            totals=[],
            warnings=[
                f"No end month in {candidates[-1]['end']}..{newest} has at least {BASKET_MIN_COUNTRIES} countries "
                f"with uninterrupted {spec['label'].lower()} stocks over the {window}-year comparison period; "
                "no basket is shown and nothing is filled in."
            ],
        )
    start = basket_start(end, window)
    members = basket_members(clean, codes, start, end)
    periods = month_range(start, end)
    excluded = []
    for country in sorted(set(clean) | set(rejected)):
        if country in members:
            continue
        if country in rejected:
            excluded.append(
                dict(country=country, name=_name(country), reason=rejected[country])
            )
            continue
        gaps = [
            p
            for p in periods
            if any(p not in clean[country].get(code, {}) for code in codes)
        ]
        if len(gaps) < len(
            periods
        ):  # reports something in the period, so its absence needs explaining
            bad = [
                reason
                for period, reason in invalid.get(country, [])
                if start <= period <= end
            ]
            excluded.append(
                dict(
                    country=country,
                    name=_name(country),
                    missing_months=len(gaps),
                    first_missing=gaps[0],
                    last_missing=gaps[-1],
                    reason=f"{len(gaps)} of {len(periods)} months missing"
                    + (f" ({'; '.join(bad[:3])})" if bad else ""),
                )
            )
    warnings = []
    if len(members) < BASKET_MIN_COUNTRIES:
        warnings.append(
            f"Only {len(members)} countries report every month {start}..{end}; at least {BASKET_MIN_COUNTRIES} are required. "
            "No basket totals are shown."
        )
        return dict(
            base,
            available=False,
            candidates=candidates,
            default_end=default_end,
            start=start,
            end=end,
            countries=[dict(country=c, name=_name(c)) for c in members],
            excluded=excluded,
            totals=[],
            warnings=warnings,
        )
    totals = [
        dict(
            period=p,
            value=sum(clean[c][code][p] for c in members for code in codes) / 1000,
        )
        for p in periods
    ]
    reporting = [
        c for c in clean if all(end in clean[c].get(code, {}) for code in codes)
    ]
    reported_end = sum(clean[c][code][end] for c in reporting for code in codes) / 1000
    if end != newest:
        warnings.append(
            f"{newest} is reported by fewer countries; the basket ends at {end} so that membership stays broad. "
            "Select a later end month to trade countries for recency."
        )
    return dict(
        base,
        available=True,
        candidates=candidates,
        default_end=default_end,
        start=start,
        end=end,
        countries=[
            dict(
                country=c,
                name=_name(c),
                latest=sum(clean[c][code][end] for code in codes) / 1000,
            )
            for c in members
        ],
        excluded=excluded,
        totals=totals,
        warnings=warnings,
        end_reporting=dict(
            countries=len(reporting),
            value=reported_end,
            basket_share=totals[-1]["value"] / reported_end * 100
            if reported_end
            else None,
        ),
    )


def _name(iso2):
    return (by_iso2().get(iso2) or {}).get("display_name") or iso2

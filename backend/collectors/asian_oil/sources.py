"""Audited provider decisions. Public visibility alone is not a database licence."""

PPAC = "https://ppac.gov.in/archives/reports"
NBS = "https://www.stats.gov.cn/english/PressRelease/"
METI = (
    "https://www.e-stat.go.jp/stat-search/files?layout=dataset&"
    "toukei=00551020&tstat=000001024838"
)

SOURCES = {
    "ppac": dict(
        source="PPAC",
        country="IN",
        enabled=True,
        url=PPAC,
        terms="https://ppac.gov.in/terms-conditions",
        access="Free public archive PDFs; no account, key or CAPTCHA used. Gated historical table downloads are excluded.",
        permission="Accurate reproduction with prominent attribution permitted. No dedicated automation grant; bounded public downloads only.",
        history="Published report links are discovered without a year cutoff. Archive material extends to 2011, but supported monthly report coverage and gaps are reported from parsed records, not assumed.",
        definition="Consumption estimated from oil-company final sales plus direct private imports from DGCIS. Crude production includes condensate. Processing and imports are separate flows. Narrative amounts retain published rounding.",
    ),
    "meti": dict(
        source="METI",
        country="JP",
        enabled=True,
        url=METI,
        terms="https://www.e-stat.go.jp/en/terms-of-use",
        access="Free official e-Stat Excel downloads, no API key required. METI-hosted pages returned HTTP 403; e-Stat is a separately published official distribution channel.",
        permission="e-Stat permits attributed reuse and processing, including commercial use. Robots permits the selected search/download paths.",
        history=(
            "Published e-Stat survey time-series vintages are paginated without a category/year cutoff. "
            "Verified observations extend to November 2013; modern, transitional and bilingual "
            "historical layouts (including shifted December 2015 bands) are supported. Per-series "
            "bounds and gaps are reported dynamically."
        ),
        definition="Petroleum products supply/demand survey. Domestic sales are a demand proxy, not measured final consumption. Fuel-oil total excludes non-fuel products. Crude processing, imports and stocks retain distinct tables and scopes.",
    ),
    "nbs": dict(
        source="NBS",
        country="CN",
        enabled=True,
        url=NBS,
        terms="https://www.stats.gov.cn/english/nbs/200701/t20070104_59236.html",
        access="Public HTML release index and energy-production releases; no credentials. robots.txt returned 404.",
        permission="Terms permit downloading and using statistical data with attribution. No special automation grant; bounded public release downloads only.",
        history=(
            "Rolling English release index has 34 pages at verification and omits older accessible "
            "releases. Verified historical links are also queued from the maintained official-release "
            "manifest. Full pre-index history remains unverified; 100% of known reports does not mean "
            "complete NBS history."
        ),
        definition=(
            "Crude production and processing by enterprises with annual main-business revenue >= RMB 20 "
            "million. Explicit crude import quantities use a separate trade scope. January–February "
            "combined periods are retained separately. Published comparable-scope growth differs from "
            "growth of historical absolute values."
        ),
    ),
    "paj": dict(
        source="PAJ",
        country="JP",
        enabled=False,
        url="https://stats.paj.gr.jp/en/pub/index",
        personal_use_only=True,
        terms="https://stats.paj.gr.jp/en/guidelines",
        access="Delayed free weekly release; paid full and analysis services separate. Product stocks suspended from week ending 2026-03-21 until further notice.",
        permission="Disabled for this integration: unrestricted reliable unattended access has not been verified. Accumulated-history disclosure requires PAJ approval; no express automation grant.",
        history="Free page exposes current and three dated bulletins; both current and prior week are retained. Older freely accessible history is not assumed. Finished product stocks currently suspended.",
        definition="Crude input includes crude/raw oil/fuel oil processed in atmospheric distillation, excluding slop. Product and crude stocks have different transport coverage.",
    ),
    "knoc": dict(
        source="KNOC",
        country="KR",
        enabled=False,
        url="https://www.data.go.kr/data/15054604/fileData.do",
        terms="https://www.data.go.kr/data/15054604/fileData.do",
        access="Official KNOC original CSV on the Korean public-data portal; free unauthenticated file download. API account/key is unnecessary for the original file.",
        permission="Disabled. A separately licensed annual CSV was previously examined; it does not establish reliable unrestricted unattended Petronet access.",
        history="Annual domestic product consumption, 1997–2025 at verification. Native calendar-year totals are never split into months.",
        definition="KNOC reported domestic consumption by product, thousand barrels. Blank quantities are missing. Annual frequency; distinct from monthly shipments and weekly stocks.",
    ),
    "petronet": dict(
        source="KNOC/Petronet",
        country="KR",
        enabled=False,
        url="https://www.petronet.co.kr/v4/main.jsp",
        terms="https://www.petronet.co.kr/v4/htm/popup/footer_pop03.html",
        access="Public landing pages and premium services. No permitted unattended database feed demonstrated.",
        permission="Copyright policy prohibits building independent databases/information services from free or paid content, explicitly including nonprofit/internal use under its listed allowances.",
        history="Downloadable historical range unverified; restricted service not collected.",
        definition="Domestic demand menu explicitly means domestic shipments; refinery utilization, product stocks and trade are separate measures.",
    ),
    "singapore": dict(
        source="Enterprise Singapore",
        country="SG",
        enabled=False,
        url="https://statlink.enterprisesg.gov.sg/",
        terms="https://statlink.enterprisesg.gov.sg/pages/Misc/FAQ.aspx",
        access=(
            "StatLink describes subscribers, payment, Corppass and weekly oil reports; closure "
            "announced for January 2027. SingStat/data.gov.sg alternatives found annual energy stock "
            "changes and merchandise trade, not a verified free weekly stock feed."
        ),
        permission="Automation and database redistribution permission unverified.",
        history="Historical downloadable coverage and original units unverified.",
        definition="Weekly on-land oil stocks exclude at-sea stocks and do not represent all Singapore terminals; light/middle distillates and residues. Not national total petroleum inventories.",
    ),
    "fujairah": dict(
        source="FOIZ/FEDCom",
        country=None,
        enabled=False,
        url="https://foiz.gov.ae/",
        terms="https://foiz.gov.ae/copyright/",
        access=(
            "Rechecked current official site: /statistics/ returns 404; /fedcom/ has no data and "
            "/terms-conditions/ says no terms content found. Historical indexed counters are not "
            "validated observations. No reliable unattended history feed demonstrated."
        ),
        permission="Indexed copyright policy restricts storage/derivatives without written consent; live copyright page is empty. Current rights unresolved.",
        history="Official FEDCom/FOIZ partnership page says weekly publication began January 2017. No validated downloadable history feed; not collected.",
        definition="Fujairah terminal product stocks: light/middle/heavy distillates and residue, thousand barrels; not UAE national stocks.",
    ),
}

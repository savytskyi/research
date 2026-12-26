"""Rebuild config/countries.json from pinned Unicode CLDR 48 XML, offline.

Run with a release-48 checkout's common directory as the sole argument.
See THIRD_PARTY_NOTICES.md for the license and upstream sources.
"""

from hashlib import sha256
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


# Existing display identifiers used in trade joins and API responses.
DISPLAY = {
    "AG": "Antigua and Barbuda",
    "BA": "Bosnia and Herzegovina",
    "BL": "Saint Barthélemy",
    "BN": "Brunei Darussalam",
    "BO": "Bolivia (Plurinational State of)",
    "BQ": "Bonaire, Sint Eustatius and Saba",
    "CD": "Democratic Republic of the Congo",
    "CG": "Congo",
    "CV": "Cabo Verde",
    "FK": "Falkland Islands (Malvinas)",
    "FM": "Micronesia (Federated States of)",
    "GB": "United Kingdom of Great Britain and Northern Ireland",
    "GS": "South Georgia and the South Sandwich Islands",
    "HK": "China, Hong Kong Special Administrative Region",
    "HM": "Heard Island and McDonald Islands",
    "KN": "Saint Kitts and Nevis",
    "KP": "Democratic People's Republic of Korea",
    "KR": "Republic of Korea",
    "LA": "Lao People's Democratic Republic",
    "LC": "Saint Lucia",
    "MD": "Republic of Moldova",
    "MF": "Saint Martin (French Part)",
    "MM": "Myanmar",
    "MO": "China, Macao Special Administrative Region",
    "NL": "Netherlands (Kingdom of the)",
    "NR": "Naoero",
    "PM": "Saint Pierre and Miquelon",
    "PN": "Pitcairn",
    "PS": "State of Palestine",
    "SH": "Saint Helena",
    "SJ": "Svalbard and Jan Mayen Islands",
    "ST": "Sao Tome and Principe",
    "SX": "Sint Maarten (Dutch part)",
    "SY": "Syrian Arab Republic",
    "TC": "Turks and Caicos Islands",
    "TT": "Trinidad and Tobago",
    "TZ": "United Republic of Tanzania",
    "UM": "United States Minor Outlying Islands",
    "VA": "Holy See",
    "VC": "Saint Vincent and the Grenadines",
    "VE": "Venezuela (Bolivarian Republic of)",
    "VI": "United States Virgin Islands",
    "VN": "Viet Nam",
    "WF": "Wallis and Futuna Islands",
}
ALIASES = {
    "IR": ["Iran (Islamic Republic of)"],
    "US": ["United States of America"],
    "RU": ["Russian Federation"],
}


def checked_xml(path, digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"Expected CLDR release-48 file: {path}")
    return ET.fromstring(data)


def build(common):
    supplemental = checked_xml(
        common / "supplemental/supplementalData.xml",
        "fb054c9f9a95f0c4da9dd1e5e0ef6dd208b6f9a73f45303011be247277d81bef",
    )
    english = checked_xml(
        common / "main/en.xml",
        "416fb34c500e969a9e3e9bd1e363f8af5938df3cdda72aa7e636fa7e72123aae",
    )
    names = {
        r.attrib["type"]: r.text
        for r in english.findall(".//territories/territory")
        if not r.get("alt")
    }
    codes = {
        r.attrib["type"]: r.attrib["alpha3"]
        for r in supplemental.findall(".//territoryCodes")
        if r.get("numeric") and r.get("alpha3")
    }
    groups = {
        r.attrib["type"]: r.attrib["contains"].split()
        for r in supplemental.findall(".//territoryContainment/group")
        if not r.get("status")
    }
    # Use CLDR's broad regional groupings and preserve application spellings.
    names.update(
        {
            "419": "Latin America and the Caribbean",
            "057": "Micronesia",
            "035": "South-eastern Asia",
            "053": "Australia and New Zealand",
        }
    )
    countries = []
    for region in groups["001"]:
        for sub in groups[region]:
            bucket = next((g for g in ("202", "419") if sub in groups[g]), sub)
            for key in groups[sub]:
                if key not in codes or key == "XK":
                    continue
                countries.append(
                    dict(
                        iso2=key,
                        iso3=codes[key],
                        display_name=DISPLAY.get(key, names[key]),
                        region="Antarctica" if key == "AQ" else names[region],
                        subregion="" if key == "AQ" else names[bucket],
                        aliases=ALIASES.get(key, []),
                    )
                )
    return dict(
        source="https://github.com/unicode-org/cldr/tree/release-48/common",
        retrieved_on="2026-12-18",
        notes="Unicode CLDR 48 codes, territory containment and English names with application display and grouping overrides. See THIRD_PARTY_NOTICES.md. Aggregates and historical codes require explicit mappings.",
        countries=sorted(countries, key=lambda r: r["iso2"]),
    )


if __name__ == "__main__":
    data = build(Path(sys.argv[1]))
    Path("config/countries.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )

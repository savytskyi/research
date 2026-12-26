"""Native customs dimensions and measures; no barrel/density conversions."""

import math
from backend.collectors.eurostat.adapter import cells
from backend.markets.energy.countries import by_iso2
from backend.common.paths import ROOT

EU27 = set(
    "AT BE BG CY CZ DE DK EE EL GR ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split()
)
# Census Schedule C names absent from the shared vocabulary (checked against the full HS27 partner
# lists, 2025-12). Kosovo has no vocabulary entry and stays unresolved.
CENSUS_COUNTRY_ALIASES = {
    "ST KITTS AND NEVIS": "KN",
    "ST LUCIA": "LC",
    "ST VINCENT AND THE GRENADINES": "VC",
    "SINT MAARTEN": "SX",
    "CURACAO": "CW",
    "VENEZUELA": "VE",
    "BOLIVIA": "BO",
    "UNITED KINGDOM": "GB",
    "NETHERLANDS": "NL",
    "CZECH REPUBLIC": "CZ",
    "MOLDOVA": "MD",
    "TURKEY": "TR",
    "BURMA": "MM",
    "VIETNAM": "VN",
    "LAOS": "LA",
    "BRUNEI": "BN",
    "MACAU": "MO",
    "KOREA, SOUTH": "KR",
    "SYRIA": "SY",
    "HONG KONG": "HK",
    "MICRONESIA": "FM",
    "COTE D'IVOIRE": "CI",
    "BRITISH INDIAN OCEAN TERRITORIES": "IO",
    "TANZANIA": "TZ",
}


def census_country(name):
    """Shared-vocabulary row for a Census partner name; ValueError if unmapped."""
    from backend.markets.energy.countries import country

    iso2 = CENSUS_COUNTRY_ALIASES.get(name.strip().upper())
    return by_iso2()[iso2] if iso2 else country(name)


def census_partner_kind(partner):
    # 4-digit Schedule C codes are countries, except the 00xx groupings (EU, OECD, USMCA...); nXXX are regions.
    return (
        "total"
        if partner == "-"
        else "country"
        if len(partner) == 4 and partner.isdigit() and partner[:2] != "00"
        else "excluded"
    )


def number(value, flag=None):
    if value in (None, "", ":") or flag == "M":
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid trade measure")
    return value


def comext(payload, mapping, reporter, start, end, *, native_flow="1"):
    if native_flow not in ("1", "2"):
        raise ValueError("Unsupported Comext flow")
    expected = ["freq", "reporter", "partner", "product", "flow", "indicators", "time"]
    if set(payload.get("id", [])) != set(expected):
        raise ValueError("Unexpected Comext dimensions")
    codes = {r["code"]: r for r in mapping["cn8"]}
    grouped = {}
    labels = {d: payload["dimension"][d]["category"].get("label", {}) for d in expected}
    for native, value, flag in cells(payload):
        code, partner, period = native["product"], native["partner"], native["time"]
        if (
            native["reporter"] != reporter
            or native["freq"] != "M"
            or native["flow"] != native_flow
            or not start <= period <= end
            or code not in codes
        ):
            raise ValueError("Comext query dimension mismatch")
        indicator = native["indicators"]
        if indicator not in (
            "VALUE_IN_EUROS",
            "QUANTITY_IN_100KG",
            "SUPPLEMENTARY_QUANTITY",
        ):
            raise ValueError("Unknown Comext measure")
        key = (period, code, partner)
        row = grouped.setdefault(
            key,
            dict(
                source="Comext",
                reporter=reporter,
                partner=partner,
                partner_name=labels["partner"].get(partner, partner),
                period=period,
                code=code,
                code_label=labels["product"].get(code, codes[code]["label"]),
                classification="CN8",
                classification_year=int(period[:4]),
                product=codes[code]["product"],
                flow="imports" if native_flow == "1" else "exports",
                district="national",
                district_name="National",
                measures={},
                flags={},
                partner_kind="total"
                if partner == "EXT_EU27_2020"
                else "country"
                if partner in by_iso2()
                and partner not in EU27
                and not (partner == "GB" and period < "2021-01")
                else "excluded",
                partner_basis="historical UK consignment; excluded from origin analysis"
                if partner == "GB" and period < "2021-01"
                else "extra-EU origin; intra-EU consignment excluded from analysis"
                if native_flow == "1"
                else "extra-EU declared destination; intra-EU destinations excluded from analysis",
            ),
        )
        row["measures"][indicator] = number(value)
        row["flags"][indicator] = flag
    return list(grouped.values())


def echoed_fields(payload):
    """Census echoes predicate variables (CTY_CODE=*, DISTRICT=-, I_COMMODITY=2709*) as extra
    columns even when they are also requested in get=. Drop the echoes only if they agree."""
    header = payload[0]
    first = {}
    for i, field in enumerate(header):
        first.setdefault(field, i)
    if len(first) == len(header):
        return payload
    keep = sorted(first.values())
    rows = [[header[i] for i in keep]]
    for values in payload[1:]:
        if not isinstance(values, list) or len(values) != len(header):
            raise ValueError("Malformed Census row")
        if any(values[i] != values[first[field]] for i, field in enumerate(header)):
            raise ValueError("Conflicting duplicate Census fields")
        rows.append([values[i] for i in keep])
    return rows


def census(payload, mapping, flow, period, scope, heading):
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise ValueError("Expected Census header and rows")
    if len(payload) >= 50000:
        raise ValueError("Census row cap reached; narrow partition")
    payload = echoed_fields(payload)
    header = payload[0]
    commodity = "I_COMMODITY" if flow == "imports" else "E_COMMODITY"
    prefix = "GEN_QY" if flow == "imports" else "QTY_"
    fields = [f"{prefix}{i}_MO" for i in (1, 2)]
    value_field = "GEN_VAL_MO" if flow == "imports" else "ALL_VAL_MO"
    required = [
        "CTY_CODE",
        "CTY_NAME",
        "DISTRICT",
        "DIST_NAME",
        commodity,
        commodity + "_LDESC",
        "time",
        value_field,
        "UNIT_QY1",
        "UNIT_QY2",
        *fields,
        *[f + "_FLAG" for f in fields],
    ]
    if not set(required) <= set(header):
        raise ValueError("Missing Census fields")
    rows, seen = [], set()
    native_profiles = list(mapping.get("us_classification_profiles", []))
    if flow == "exports":
        import json

        schedule = ROOT / "config/us_schedule_b.json"
        if schedule.exists():
            native_profiles += json.loads(schedule.read_text())["profiles"]
    profiles = [
        p
        for p in native_profiles
        if p["flow"] == flow and p["valid_from"] <= period <= p["valid_to"]
    ]
    profile = max(profiles, key=lambda p: p["valid_from"]) if profiles else None
    for values in payload[1:]:
        if len(values) != len(header):
            raise ValueError("Malformed Census row")
        native = dict(zip(header, values))
        code = native[commodity]
        if (
            native["time"] != period
            or len(code) != 10
            or not code.isdigit()
            or not code.startswith(heading)
        ):
            raise ValueError("Census period/commodity mismatch")
        district, partner = native["DISTRICT"], native["CTY_CODE"]
        if scope == "national" and district != "-":
            raise ValueError("Unexpected Census district")
        if scope == "district" and district == "-":
            continue  # Never mix district and national totals.
        key = (code, district, partner)
        if key in seen:
            raise ValueError("Duplicate Census trade row")
        seen.add(key)
        product = mapping["hs6"].get(code[:6])
        ref = profile["codes"].get(code) if profile else None
        if ref:
            product = ref["product"]
        if not product:
            continue  # LNG and waste oils are outside this petroleum scope.
        rows.append(
            dict(
                source="Census",
                reporter="US",
                partner=partner,
                partner_name=native["CTY_NAME"],
                partner_kind=census_partner_kind(partner),
                period=period,
                code=code,
                code_label=native[commodity + "_LDESC"],
                classification="HTS10" if flow == "imports" else "Schedule B10",
                classification_year=int(period[:4]),
                classification_source=profile["source"] if ref else None,
                classification_sha256=profile.get("source_excerpt_sha256")
                if ref
                else None,
                product=product,
                flow=flow,
                district=district,
                district_name=native["DIST_NAME"],
                measures={
                    value_field: number(native[value_field]),
                    **{f: number(native[f], native[f + "_FLAG"]) for f in fields},
                },
                units={f: native[f"UNIT_QY{i}"] for i, f in enumerate(fields, 1)},
                flags={f: native[f + "_FLAG"] for f in fields},
                partner_basis="country of origin"
                if flow == "imports"
                else "last known destination",
                native=native,
            )
        )
    return rows


def census_port(payload, mapping, flow, period, heading):
    """Port API publishes HS6 values/shipping weight, not HS10 native quantities."""
    if (
        not isinstance(payload, list)
        or not payload
        or not isinstance(payload[0], list)
        or len(payload) >= 50000
    ):
        raise ValueError("Invalid/truncated Census port response")
    payload = echoed_fields(payload)
    header = payload[0]
    commodity = "I_COMMODITY" if flow == "imports" else "E_COMMODITY"
    value_field = "GEN_VAL_MO" if flow == "imports" else "ALL_VAL_MO"
    required = {
        "CTY_CODE",
        "CTY_NAME",
        "PORT",
        "PORT_NAME",
        commodity,
        commodity + "_LDESC",
        "time",
        value_field,
        "AIR_WGT_MO",
        "VES_WGT_MO",
    }
    if len(set(header)) != len(header) or not required <= set(header):
        raise ValueError("Missing/duplicate Census port fields")
    rows = []
    seen = set()
    for values in payload[1:]:
        if len(values) != len(header):
            raise ValueError("Malformed Census port row")
        native = dict(zip(header, values))
        code = native[commodity]
        partner = native["CTY_CODE"]
        port = native["PORT"]
        if (
            native["time"] != period
            or len(code) != 6
            or not code.isdigit()
            or not code.startswith(heading)
        ):
            raise ValueError("Census port dimension mismatch")
        if port == "-":
            continue
        key = (code, partner, port)
        if key in seen:
            raise ValueError("Duplicate Census port row")
        seen.add(key)
        product = mapping["hs6"].get(code)
        if not product:
            continue
        rows.append(
            dict(
                source="Census",
                reporter="US",
                partner=partner,
                partner_name=native["CTY_NAME"],
                partner_kind=census_partner_kind(partner),
                period=period,
                code=code,
                code_label=native[commodity + "_LDESC"],
                classification="HS6",
                classification_year=int(period[:4]),
                product=product,
                flow=flow,
                district="port:" + port,
                district_name=native["PORT_NAME"],
                measures={
                    field: number(native[field])
                    for field in (value_field, "AIR_WGT_MO", "VES_WGT_MO")
                },
                units={"AIR_WGT_MO": "shipping kg", "VES_WGT_MO": "shipping kg"},
                flags={},
                partner_basis="country of origin"
                if flow == "imports"
                else "last known destination",
                native=native,
            )
        )
    return rows


def record(
    source,
    reporter,
    partner,
    name,
    period,
    code,
    product,
    flow,
    measures,
    units,
    **metadata,
):
    return dict(
        source=source,
        reporter=reporter,
        partner=partner,
        partner_name=name,
        partner_kind="country",
        period=period,
        code=code,
        code_label=product.replace("_", " "),
        classification="Japan statistical9"
        if reporter == "JP"
        else "ITC-HS8"
        if reporter == "IN" and len(code) == 8
        else "HS6",
        classification_year=int(period[:4]),
        product=product,
        flow=flow,
        district="national",
        district_name="National",
        measures=measures,
        units=units,
        flags={},
        partner_basis="country of origin"
        if reporter == "JP" and flow == "imports"
        else "last known destination"
        if reporter == "JP"
        else "primary trading partner; origin basis unverified",
        reexports="included in exports; never added separately",
        **metadata,
    )

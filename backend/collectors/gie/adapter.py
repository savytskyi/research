"""GIE v2 fields; preserve operator shares, virtual groups and source units."""

import json
import math
from datetime import date, datetime
from urllib.parse import urlencode
from backend.markets.energy.countries import country
from backend.markets.energy.models import Series, Observation, digest

SOURCES = {"agsi": "GIE AGSI", "alsi": "GIE ALSI"}
STARTS = {"agsi": "2011-01-01", "alsi": "2012-01-01"}
FIELDS = {
    "agsi": {
        "gasInStorage": ("storage", "TWh", "Storage volume"),
        "full": ("utilization", "%", "Storage fullness"),
        "workingGasVolume": (
            "capacity",
            "TWh",
            "Working gas volume / storage capacity",
        ),
        "injection": ("injection", "GWh/d", "Daily injection"),
        "withdrawal": ("withdrawal", "GWh/d", "Daily withdrawal"),
        "netWithdrawal": ("net_withdrawal", "GWh/d", "Net withdrawal"),
        "injectionCapacity": ("capacity", "GWh/d", "Injection capacity"),
        "withdrawalCapacity": ("capacity", "GWh/d", "Withdrawal capacity"),
    },
    "alsi": {
        "inventory": ("storage", "1000 m3 LNG", "LNG inventory"),
        "sendOut": ("sendout", "GWh/d", "LNG sendout"),
        "dtmi": ("capacity", "1000 m3 LNG", "LNG inventory capacity (DTMI)"),
        "dtrs": ("capacity", "GWh/d", "LNG sendout capacity (DTRS)"),
        "inventoryUtilization": ("utilization", "%", "LNG inventory utilization"),
        "sendoutUtilization": ("utilization", "%", "LNG sendout utilization"),
    },
}


def number(value):
    if value is None or (
        isinstance(value, str)
        and value.strip().lower() in ("", "-", "--", "n/a", "na", "null", "none")
    ):
        return None
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def entity(platform, level, code, name, params, **extra):
    native = params.get("country")
    # GIE's starred datasets have distinct coverage (e.g. post-Brexit, virtual tank).
    iso = (
        country({"GB*": "GB", "ES*": "ES"}.get(native, native))["iso2"]
        if native
        else None
    )
    identity = {"platform": platform, "level": level, "params": params}
    return dict(
        identity,
        id=digest(identity)[:24],
        code=code,
        name=name,
        country=iso,
        source_url=f"https://{platform}.gie.eu/api?" + urlencode(params),
        **extra,
    )


def entities(platform, listing):
    if not isinstance(listing, list) or not listing:
        raise ValueError("Invalid GIE EIC listing")
    result = [entity(platform, "aggregate", "eu", "EU aggregate", {"type": "eu"})]
    countries = sorted({company["country"] for company in listing})
    for native in countries:
        iso = country({"GB*": "GB", "ES*": "ES"}.get(native, native))
        result.append(
            entity(
                platform,
                "country",
                native,
                iso["display_name"] + (f" ({native})" if "*" in native else ""),
                {"country": native},
            )
        )
    for company in listing:
        for facility in company["facilities"]:
            params = {
                "country": facility["country"],
                "company": facility["company"],
                "facility": facility["eic"],
            }
            result.append(
                entity(
                    platform,
                    "facility",
                    facility["eic"],
                    facility["name"],
                    params,
                    operator=company["name"],
                    operator_eic=facility["company"],
                    facility_type=facility.get("type"),
                    operational_start=facility.get("operational_start_date"),
                    operational_end=facility.get("operational_end_date"),
                )
            )
    unique = {item["id"]: item for item in result}
    if len(unique) != len(result):
        raise ValueError("Duplicate GIE dataset identity")
    return result


def load(content):
    snapshot = json.loads(content)
    ent, records = snapshot["entity"], snapshot["records"]
    platform = ent["platform"]
    fields = dict(FIELDS[platform])
    if platform == "alsi":
        fields.update(
            inventoryGwh=("storage", "GWh", "LNG inventory energy content"),
            dtmiGwh=("capacity", "GWh", "LNG inventory capacity energy content"),
        )
    if not records:
        raise ValueError("Empty GIE snapshot")
    values = {key: [] for key in fields}
    seen = set()
    for record in records:
        day = date.fromisoformat(record["gasDayStart"]).isoformat()
        if day in seen:
            raise ValueError("Duplicate GIE gas day")
        seen.add(day)
        raw = {key: record.get(key) for key in fields}
        if platform == "alsi":
            for key in ("inventory", "dtmi"):
                quantity = record.get(key)
                raw[key] = (
                    quantity.get("lng") if isinstance(quantity, dict) else quantity
                )
                raw[key + "Gwh"] = (
                    quantity.get("gwh") if isinstance(quantity, dict) else None
                )
        native = {
            key: number(raw[key]) for key in fields if not key.endswith("Utilization")
        }
        updated = record.get("updatedAt")
        timezone = "unspecified"
        if isinstance(updated, str):
            try:
                parsed = datetime.fromisoformat(updated.replace("Z", "+00:00"))
                timezone = "explicit offset" if parsed.tzinfo else "unspecified"
            except ValueError:
                updated = None
        else:
            updated = None
        if record.get("status") == "N":
            native = dict.fromkeys(native)
        if platform == "alsi":
            for key, numerator, denominator in [
                ("inventoryUtilization", "inventory", "dtmi"),
                ("sendoutUtilization", "sendOut", "dtrs"),
            ]:
                a, b = native[numerator], native[denominator]
                ratio = (
                    100 * a / b if a is not None and b is not None and b > 0 else None
                )
                native[key] = (
                    ratio if ratio is not None and math.isfinite(ratio) else None
                )
        for key, (_, unit, _) in fields.items():
            value = native[key]
            values[key].append(
                Observation(
                    day,
                    value,
                    value,
                    unit,
                    {},
                    source_updated_at=updated,
                    metadata={
                        "raw_value": raw[key],
                        "raw_record_updated_at": record.get("updatedAt"),
                        "source_updated_at_timezone": timezone,
                        "source_updated_at_semantics": "Source-reported update; original historical publication time is not established.",
                        "status": record.get("status"),
                        "info": record.get("info", record.get("Info")),
                        "derived": key.endswith("Utilization"),
                        "raw_quantity": record.get(key.removesuffix("Gwh"))
                        if platform == "alsi"
                        else record.get(key),
                        "formula": {
                            "inventoryUtilization": "100 * inventory / dtmi",
                            "sendoutUtilization": "100 * sendOut / dtrs",
                        }.get(key),
                    },
                )
            )
    for key, (metric, unit, label) in fields.items():
        yield (
            Series(
                SOURCES[platform],
                f"{ent['id']}/{key}",
                ent["country"],
                "gas" if platform == "agsi" else "lng",
                "natural_gas" if platform == "agsi" else "lng",
                metric,
                "daily",
                unit,
                f"{ent['name']} · {label}",
                region=None if ent["country"] else "Europe",
                facility=ent["id"] if ent["level"] == "facility" else None,
                scope=f"gie:{ent['level']}:{ent['id']}:{key}",
                stale_after_days=3,
                metadata={
                    **ent,
                    "gie_field": key,
                    "definition": label,
                    "availability": "Gas day is the source observation date; retrieval is not publication time.",
                    "inflow_coverage": "ALSI official field library does not publish an inflow field; no inferred inflow.",
                },
            ),
            values[key],
        )

"""Dimension-safe conversions. mb = million barrels; EIA MBBL = thousand."""

from dataclasses import dataclass, asdict
import math
import re

# dimension, multiplier to its base unit. Gas volume is distinct from liquid volume.
UNITS = {
    "USD/tonne": ("mass_price", 1),
    "USD/MMBtu": ("gas_energy_price", 1),
    "million miles": ("vehicle_distance", 1),
    "degC": ("temperature_celsius", 1),
    "degC days": ("degree_days_celsius", 1),
    "departures": ("departures", 1),
    "kWh/d": ("energy_rate", 1e3),
    "MWh/d": ("energy_rate", 1e6),
    "kWh/h": ("energy_rate", 24e3),
    "MWh/h": ("energy_rate", 24e6),
    "GWh/d": ("energy_rate", 1e9),
    "1000 m3 LNG": ("lng_liquid_volume", 1000),
    "people": ("people", 1),
    "thousand people": ("people", 1e3),
    "thousand housing units": ("housing_units", 1e3),
    "million USD": ("currency", 1e6),
    "billion USD": ("currency", 1e9),
    "million EUR": ("EUR", 1e6),
    "billion EUR": ("EUR", 1e9),
    "million JPY": ("JPY", 1e6),
    "billion JPY": ("JPY", 1e9),
    "billion GBP": ("GBP", 1e9),
    "billion CNY": ("CNY", 1e9),
    "billion chained 2017 USD": ("chained 2017 USD", 1e9),
    "BRL per USD": ("BRL per USD", 1),
    "CNY per USD": ("CNY per USD", 1),
    "INR per USD": ("INR per USD", 1),
    "KRW per USD": ("KRW per USD", 1),
    "MXN per USD": ("MXN per USD", 1),
    "MYR per USD": ("MYR per USD", 1),
    "NOK per USD": ("NOK per USD", 1),
    "SEK per USD": ("SEK per USD", 1),
    "SGD per USD": ("SGD per USD", 1),
    "THB per USD": ("THB per USD", 1),
    "TWD per USD": ("TWD per USD", 1),
    "USD per NZD": ("USD per NZD", 1),
    "ZAR per USD": ("ZAR per USD", 1),
    "million AUD (real)": ("million AUD (real)", 1),
    "million BRL (real)": ("million BRL (real)", 1),
    "million CAD (real)": ("million CAD (real)", 1),
    "million GBP (real)": ("million GBP (real)", 1),
    "million JPY (real)": ("million JPY (real)", 1),
    "million KRW (real)": ("million KRW (real)", 1),
    "million MXN (real)": ("million MXN (real)", 1),
    "million ZAR (real)": ("million ZAR (real)", 1),
    "USD per EUR": ("USD per EUR", 1),
    "JPY per USD": ("JPY per USD", 1),
    "USD per GBP": ("USD per GBP", 1),
    "CAD per USD": ("CAD per USD", 1),
    "CHF per USD": ("CHF per USD", 1),
    "USD per AUD": ("USD per AUD", 1),
    "constant 2015 USD": ("constant 2015 USD", 1),
    "constant 2015 USD/person": ("constant 2015 USD/person", 1),
    "passengers": ("passengers", 1),
    "million tonne-km": ("million tonne-km", 1),
    "TEU": ("TEU", 1),
    "km": ("km", 1),
    "kg oil equivalent/person": ("kg oil equivalent/person", 1),
    "MJ/2021 PPP USD": ("MJ/2021 PPP USD", 1),
    "m3 oil": ("liquid_volume", 6.289810770432105),
    "million Sm3 oil": ("liquid_volume", 6.289810770432105e6),
    "1000 m3 oil": ("liquid_volume", 6.289810770432105e3),
    "10000 m3 oil": ("liquid_volume", 6.289810770432105e4),
    "bbl": ("liquid_volume", 1),
    "kb": ("liquid_volume", 1e3),
    "mb": ("liquid_volume", 1e6),
    "bbl/day": ("liquid_rate", 1),
    "kb/d": ("liquid_rate", 1e3),
    "mb/d": ("liquid_rate", 1e6),
    "kg": ("mass", 0.001),
    "USD": ("currency", 1),
    "tonnes": ("mass", 1),
    "kt": ("mass", 1e3),
    "Mt": ("mass", 1e6),
    "litres": ("volume", 0.001),
    "m3": ("volume", 1),
    "bcm": ("volume", 1e9),
    "PJ": ("energy", 1e15 / 3600),
    "Gbbl": ("liquid_volume", 1e9),
    "tcm": ("volume", 1e12),
    "bcf": ("volume", 1e9 * 0.028316846592),
    "MMcf": ("volume", 1e6 * 0.028316846592),
    "bcf/d": ("gas_volume_rate", 1e9 * 0.028316846592),
    "kboe/d": ("oil_equivalent_rate", 1),
    "kt/year": ("mass_rate", 1e3),
    "MtCO2": ("co2_mass", 1),
    "MtCO2e": ("co2_equivalent_mass", 1),
    "MtCO2/year": ("co2_capture_rate", 1),
    "EJ": ("energy", 1e18 / 3600),
    "Mtoe": ("energy", 41.868e15 / 3600),
    "MW": ("power", 1e6),
    "GW": ("power", 1e9),
    "Wh": ("energy", 1),
    "kWh": ("energy", 1e3),
    "MWh": ("energy", 1e6),
    "GWh": ("energy", 1e9),
    "TWh": ("energy", 1e12),
    "%": ("percent", 1),
    "pp": ("percentage_points", 1),
    "rigs": ("rigs", 1),
    "USD/bbl": ("price", 1),
    "USD/gal": ("retail_liquid_price", 1),
    "days": ("duration", 1),
    "index": ("index", 1),
    "count": ("count", 1),
    "contracts": ("contracts", 1),
}
ALIASES = {
    "KBD": "kb/d",
    "KBBL": "kb",
    "kbbl": "kb",
    "bbl/d": "bbl/day",
    "metric_tonnes": "tonnes",
    "USD/barrel": "USD/bbl",
}
SOURCE_ALIASES = {
    "Eurostat airports": {"FLIGHT": "departures"},
    "Eurostat": {"THS_T": "kt", "NR": "days", "KBBL": "kb", "FLIGHT": "departures"},
    "JODI": {"KTONS": "kt"},
    "EIA": {
        "DAYS": "days",
        "$/BBL": "USD/bbl",
        "$/MMBTU": "USD/MMBtu",
        "$/GAL": "USD/gal",
        "BCF": "bcf",
        "MMCF": "MMcf",
        "MBBL": "kb",
        "MBBL/D": "kb/d",
    },
}
SOURCE_ALIASES["EIA International"] = {"TBPD": "kb/d", "MBBL": "mb", "MT": "kt"}
SOURCE_ALIASES.update(
    {
        "PPAC": {"MMT": "Mt", "TMT": "kt", "Thousand Metric Tonnes": "kt"},
        "NBS": {"million tons": "Mt"},
        "METI": {"kl": "m3 oil"},
    }
)
SOURCE_ALIASES.update({"PAJ": {"kl": "m3 oil", "%": "%"}, "KNOC": {"천Bbl": "kb"}})
SOURCE_ALIASES.update(
    {
        "ANRE via e-Stat": {"万kl": "10000 m3 oil"},
        "Australian Petroleum Statistics": {"ML": "1000 m3 oil", "kT": "kt"},
    }
)


EI_UNITS = {
    "thousand barrels daily": "kb/d",
    "thousands of barrels per day": "kb/d",
    "million tonnes": "Mt",
    "million tonnes oil equivalent": "Mtoe",
    "billion cubic metres": "bcm",
    "billion cubic meters": "bcm",
    "billion cubic feet per day": "bcf/d",
    "trillion cubic metres": "tcm",
    "thousand million barrels": "Gbbl",
    "exajoules": "EJ",
    "petajoules": "PJ",
    "terawatt-hours": "TWh",
    "terawatt hours": "TWh",
    "gigawatts": "GW",
    "megawatts": "MW",
    "installed capacity (megawatts)": "MW",
    "thousand barrels of oil equivalent per day": "kboe/d",
    "million tonnes of carbon dioxide": "MtCO2",
    "million tonnes of carbon dioxide equivalent": "MtCO2e",
    "capture capacity (million tonnes per year)": "MtCO2/year",
    "production (thousand tonnes/year)": "kt/year",
}


def normalized_ei_unit(unit):
    """Strip only documented Energy Institute footnote markers; retain original labels separately."""
    return re.sub(r"\s+", " ", unit.strip().rstrip("*#†").strip()).lower()


def canonical_unit(unit, source=None):
    if source == "Energy Institute":
        unit = EI_UNITS.get(normalized_ei_unit(unit), unit)
    result = SOURCE_ALIASES.get(source, {}).get(unit, ALIASES.get(unit, unit))
    if result not in UNITS:
        raise ValueError(f"Unknown or ambiguous unit {unit!r} for source {source!r}")
    return result


@dataclass(frozen=True)
class Conversion:
    value: float | None
    unit: str
    original_value: float | None
    original_unit: str
    factor: float
    method: str

    def metadata(self):
        return asdict(self)


def convert(
    value,
    original_unit,
    target_unit,
    *,
    source=None,
    days=None,
    barrels_per_tonne=None,
    factor_reference=None,
):
    start = canonical_unit(original_unit, source)
    end = canonical_unit(target_unit)
    a, af = UNITS[start]
    b, bf = UNITS[end]
    factor, method = af / bf, f"{start} -> {end}: scale"
    if a == "mass" and b in ("liquid_volume", "liquid_rate"):
        if (
            not barrels_per_tonne
            or not factor_reference
            or not math.isfinite(barrels_per_tonne)
            or barrels_per_tonne <= 0
        ):
            raise ValueError(
                "Mass-to-barrels needs an explicit product factor and reference"
            )
        factor *= barrels_per_tonne
        method += f"; {barrels_per_tonne} bbl/tonne ({factor_reference})"
        a = "liquid_volume"
    if (a == "liquid_volume" and b == "liquid_rate") or (
        start in ("MMcf", "bcf") and b == "gas_volume_rate"
    ):
        if days is None or not math.isfinite(days) or days <= 0:
            raise ValueError("Volume-to-rate needs explicit positive period days")
        factor /= days
        method += f"; divide by {days} period days"
    elif a != b:
        raise ValueError(f"Incompatible dimensions: {start} -> {end}")
    if value is not None and not math.isfinite(float(value)):
        raise ValueError("Non-finite observation")
    result = None if value is None else float(value) * factor
    if not math.isfinite(factor) or (result is not None and not math.isfinite(result)):
        raise ValueError("Conversion overflow; result must be finite")
    return Conversion(result, end, value, original_unit, factor, method)

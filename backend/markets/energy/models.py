"""Typed adapter boundary. Identity includes geography, product and source."""

from dataclasses import dataclass, field, asdict
import hashlib
import json
from .countries import country
from .time import FREQUENCIES
from .units import canonical_unit, convert

METRICS = {
    "positioning",
    "open_interest",
    "hdd",
    "cdd",
    "temperature_anomaly",
    "injection",
    "withdrawal",
    "net_withdrawal",
    "sendout",
    "gdp_growth",
    "industrial_activity",
    "transport_activity",
    "economic_activity",
    "recession",
    "inflation",
    "employment",
    "retail_sales",
    "housing",
    "money_supply",
    "credit",
    "business_survey",
    "financial_conditions",
    "public_finance",
    "international_trade",
    "exchange_rate",
    "emissions",
    "flaring",
    "reserves",
    "supply",
    "production",
    "imports",
    "exports",
    "net_imports",
    "net_exports",
    "stocks",
    "stock_adjustment",
    "stock_change",
    "capacity",
    "throughput",
    "utilization",
    "consumption",
    "product_supplied",
    "price",
    "rate",
    "rig_count",
    "drilling",
    "flights",
    "port_activity",
    "shipping_activity",
    "pipeline_flow",
    "storage",
    "generation",
    "temperature",
    "population",
    "gdp",
    "import_dependency",
    "consumption_per_capita",
    "consumption_per_gdp",
    "production_consumption_ratio",
}
COMMODITIES = {
    "energy",
    "oil",
    "gas",
    "lng",
    "electricity",
    "coal",
    "weather",
    "economy",
    "metals",
}
PRODUCTS = {
    "crude_and_equivalents",
    "hgl_refined_products",
    "aviation_gasoline_blending",
    "gasoline_blending",
    "other_liquids",
    "petrochemical_feedstocks",
    "fuel_ethanol",
    "biofuels_except_ethanol",
    "unfinished_oils",
    "petroleum_waxes",
    "propane_propylene",
    "ngl_lrg_excluding_propane_propylene",
    "other_oils_excluding_ethanol",
    "total_kerosene",
    "crude_ngl_other",
    "other_primary_oil",
    "unfinished_gasoline",
    "unfinished_kerosene",
    "unfinished_diesel",
    "unfinished_afo",
    "lubricants",
    "light_diesel_oil",
    "aviation",
    "co2",
    "co2e",
    "hydrogen",
    "battery_storage",
    "data_centres",
    "other_generation",
    "other_renewables",
    "solar_behind_meter",
    "crude_and_condensate",
    "total_liquids",
    "renewables",
    "hydro",
    "nuclear",
    "solar",
    "wind",
    "geothermal",
    "biofuels",
    "total_oil",
    "crude_and_feedstocks",
    "refinery_feedstocks",
    "additives_oxygenates",
    "biofuels_blending",
    "other_hydrocarbons",
    "refinery_gas",
    "ethane",
    "aviation_gasoline",
    "gasoline_jet_fuel",
    "other_kerosene",
    "road_diesel",
    "heating_gasoil",
    "low_sulphur_fuel_oil",
    "very_low_sulphur_fuel_oil",
    "high_sulphur_fuel_oil",
    "petroleum_coke",
    "blended_biogasoline",
    "blended_biodiesel",
    "bio_jet_kerosene",
    "blended_bio_jet_kerosene",
    "crude",
    "condensate",
    "ngl",
    "total_petroleum_products",
    "gasoline",
    "diesel_gasoil",
    "jet_kerosene",
    "fuel_oil",
    "lpg",
    "naphtha",
    "other_products",
    "light_oils",
    "other_petroleum_oils",
    "biodiesel_petroleum_blends",
    "propane",
    "butane",
    "liquefied_olefins",
    "other_liquefied_gases",
    "petroleum_coke_uncalcined",
    "petroleum_coke_calcined",
    "petroleum_bitumen",
    "petroleum_residues",
    "copper",
    "natural_gas",
    "lng",
    "electricity",
    "coal",
    "all_energy",
    "weather",
    "economy",
}


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Series:
    source: str
    source_series_id: str
    country: str | None
    commodity: str
    product: str
    metric: str
    frequency: str
    unit: str
    title: str
    region: str | None = None
    origin_country: str | None = None
    destination_country: str | None = None
    facility: str | None = None
    # Explicit definition keeps commercial/SRP stocks and survey scopes separate.
    scope: str = "national"
    stale_after_days: float = 90
    priority: int = 100
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        for key in ("country", "origin_country", "destination_country"):
            value = getattr(self, key)
            if value is not None:
                object.__setattr__(self, key, country(value)["iso2"])
        if self.country and self.region is None:
            object.__setattr__(self, "region", country(self.country)["region"])
        if (
            self.frequency not in FREQUENCIES
            or self.metric not in METRICS
            or self.commodity not in COMMODITIES
        ):
            raise ValueError(
                "Unknown frequency, metric or commodity; extend the shared vocabulary first"
            )
        if canonical_unit(self.unit) != self.unit:
            raise ValueError("Series unit must be canonical")
        if self.product not in PRODUCTS:
            raise ValueError(
                "Unknown product; extend the shared product vocabulary first"
            )
        if not self.source or not self.source_series_id or not self.title:
            raise ValueError("Series identifiers, product and title are required")
        if self.stale_after_days <= 0:
            raise ValueError("Freshness threshold must be positive")
        if not self.country and not self.region and not self.facility:
            raise ValueError(
                "Specify country, region or facility; do not invent a country for global data"
            )

    def identity(self):
        return {
            k: v
            for k, v in asdict(self).items()
            if k not in ("title", "metadata", "stale_after_days", "priority")
        }

    @property
    def id(self):
        return digest(self.identity())[:32]

    def definition(self):
        return dict(id=self.id, **asdict(self))


@dataclass(frozen=True)
class Observation:
    period: str
    value: float | None
    original_value: float | None
    original_unit: str
    conversion: dict
    source_updated_at: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Dataset:
    source: str
    name: str
    path: str
    loader: object
    dependencies: tuple[str, ...] = ()


# Collector bookkeeping is not source content; keep it out of revision hashes.
COLLECTION_TIMES = frozenset(("first_seen_at", "revision_first_seen_at"))


def observation(row, date_key, value_key, unit, target, source):
    raw = row[value_key]
    value = None if raw.strip() in ("", ".", "NA") else float(raw)
    result = convert(value, unit, target, source=source)
    native = {k: v for k, v in row.items() if k not in COLLECTION_TIMES}
    return Observation(
        row[date_key], result.value, value, unit, {}, metadata={"native": native}
    )

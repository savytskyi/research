"""Bridge existing clean outputs; no network calls or replacement collectors."""

import json
from pathlib import Path

from backend.storage.path_io import data_exists
from backend.markets.macro_market import us_data
from .eia930 import DATASET as GENERATION_DATASET, parse_hour
from .models import Dataset, Series, observation
from .adapter_csv import rows
from .units import canonical_unit


def stored_csv(root, directory, pattern):
    """Root-relative paths of the stored tabular snapshots in ``directory`` (data/clean/...) matching ``pattern``."""
    from fnmatch import fnmatch
    import os
    from backend.storage import datasets as stored, for_root

    st, prefix = for_root(root), directory.rstrip("/") + "/"
    paths = []
    for item in stored.listing(st):
        legacy = item["legacy_path"] or ""
        if item["edition"] is not None:
            continue
        if os.path.isabs(
            legacy
        ):  # recorded absolute when written through a non-resolved root path
            legacy = os.path.relpath(os.path.realpath(legacy), st.root)
        name = legacy.removeprefix(prefix)
        if legacy.startswith(prefix) and "/" not in name and fnmatch(name, pattern):
            paths.append(Path(legacy))
    return sorted(paths)


JODI = {
    "jet_kerosene_demand_kbd": ("jet_kerosene", "consumption", "KBD"),
    "crude_production_kbd": ("crude", "production", "KBD"),
    "crude_imports_kbd": ("crude", "imports", "KBD"),
    "crude_exports_kbd": ("crude", "exports", "KBD"),
    "crude_closing_stocks_kbbl": ("crude", "stocks", "KBBL"),
    # Use the original monthly quantity, not the already-converted rate extract.
    "crude_stock_change_kbbl": ("crude", "stock_change", "KBBL"),
    "crude_refinery_intake_kbd": ("crude", "throughput", "KBD"),
    "total_products_demand_kbd": ("total_petroleum_products", "consumption", "KBD"),
    "total_products_closing_stocks_kbbl": (
        "total_petroleum_products",
        "stocks",
        "KBBL",
    ),
}


def jodi_loader(name):
    product, metric, unit = JODI[name]
    native_product = {
        "crude": "CRUDEOIL",
        "jet_kerosene": "JETKERO",
        "total_petroleum_products": "TOTPRODS",
    }[product]
    native_flow = {
        "production": "INDPROD",
        "imports": "TOTIMPSB",
        "exports": "TOTEXPSB",
        "stocks": "CLOSTLV",
        "stock_change": "STOCKCH",
        "throughput": "REFINOBS",
        "consumption": "TOTDEMO",
    }[metric]

    def load(content):
        grouped = {}
        for row in rows(content):
            if (
                row["ENERGY_PRODUCT"] != native_product
                or row["FLOW_BREAKDOWN"] != native_flow
            ):
                raise ValueError(f"Unexpected JODI product/flow in {name}")
            if row["UNIT_MEASURE"] != unit:
                raise ValueError(f"Unexpected JODI unit: {row['UNIT_MEASURE']}")
            grouped.setdefault(row["REF_AREA"], []).append(row)
        for code, values in grouped.items():
            first = values[0]
            definition = Series(
                "JODI",
                f"{first['ENERGY_PRODUCT']}/{first['FLOW_BREAKDOWN']}/{unit}",
                code,
                "oil",
                product,
                metric,
                "monthly",
                canonical_unit(unit),
                f"{product.replace('_', ' ').title()} {metric.replace('_', ' ')}",
                stale_after_days=120,
                metadata={
                    "source_url": "https://www.jodidata.org/oil/",
                    "availability": "Historical releases unknown; catalog capture is not publication time",
                },
            )
            yield (
                definition,
                [
                    observation(
                        r, "TIME_PERIOD", "OBS_VALUE", unit, definition.unit, "JODI"
                    )
                    for r in values
                ],
            )

    return load


# Explicit mapping avoids inferring national definitions from filenames.
EIA = {
    "us_working_gas_storage_weekly": ("natural_gas", "storage", "lower_48", None),
    **{
        f"us_working_gas_storage_{region}_weekly": (
            "natural_gas",
            "storage",
            region,
            None,
        )
        for region in ("east", "midwest", "mountain", "pacific", "south_central")
    },
    "us_total_petroleum_product_supplied_weekly": (
        "total_petroleum_products",
        "product_supplied",
        "national",
        None,
    ),
    GENERATION_DATASET: ("natural_gas", "generation", "lower_48", None),
    "us_crude_production_weekly": ("crude", "production", "national", None),
    "us_crude_imports_weekly": ("crude", "imports", "national", None),
    "us_crude_exports_weekly": ("crude", "exports", "national", None),
    "us_commercial_crude_stocks_weekly": (
        "crude",
        "stocks",
        "commercial_excluding_spr",
        None,
    ),
    "us_spr_crude_stocks_weekly": ("crude", "stocks", "strategic", None),
    "cushing_crude_stocks_weekly": ("crude", "stocks", "facility", "cushing"),
    "padd2_crude_stocks_weekly": ("crude", "stocks", "padd2", None),
    "padd3_crude_stocks_weekly": ("crude", "stocks", "padd3", None),
    "us_gasoline_stocks_weekly": ("gasoline", "stocks", "national", None),
    "us_distillate_stocks_weekly": ("diesel_gasoil", "stocks", "national", None),
    "us_gasoline_product_supplied_weekly": (
        "gasoline",
        "product_supplied",
        "national",
        None,
    ),
    "us_distillate_product_supplied_weekly": (
        "diesel_gasoil",
        "product_supplied",
        "national",
        None,
    ),
    "us_jetfuel_product_supplied_weekly": (
        "jet_kerosene",
        "product_supplied",
        "national",
        None,
    ),
    "us_refiner_crude_inputs_weekly": ("crude", "throughput", "national", None),
    "us_refinery_utilization_weekly": ("crude", "utilization", "national", None),
}


def eia_loader(name, config=None, *, config_path=None):
    def load(content):
        # Resolve source configuration inside the dataset failure boundary.
        cfg = (
            config
            if config is not None
            else json.loads(Path(config_path).read_text())[name]
        )
        frequency = cfg.get("frequency", "weekly")
        hourly = frequency == "hourly"
        product, metric, scope, facility = EIA[name]
        unit = "MWh" if hourly else canonical_unit(cfg["expected_unit"], "EIA")
        definition = Series(
            "EIA",
            cfg["series_id"],
            "US",
            "gas" if product == "natural_gas" else "oil",
            product,
            metric,
            frequency,
            unit,
            cfg["description"],
            scope=scope,
            facility=facility,
            stale_after_days=21,
            priority=50,
            metadata={
                "source_url": "https://www.eia.gov/electricity/930-content/about.html"
                if hourly
                else "https://www.eia.gov/naturalgas/storage/"
                if product == "natural_gas"
                else "https://www.eia.gov/petroleum/",
                "availability": "Historical releases unknown",
                "limitation": "Includes diesel; total distillate product supplied is a proxy, not heating-oil-only demand"
                if name == "us_distillate_product_supplied_weekly"
                else "Hour-ending UTC electricity generation in MWh. Gas consumption is a separate series."
                if hourly
                else None,
            },
        )
        values = rows(content)
        if not values and cfg.get("release_schedule") == "eia_wngsr":
            raise ValueError(f"Empty EIA working gas storage snapshot: {name}")
        if any(
            r["series"] != cfg["series_id"] or r["units"] != cfg["expected_unit"]
            for r in values
        ):
            raise ValueError(f"Unexpected EIA source series or unit in {name}")
        period_column = cfg.get("observation_column", "period")
        if hourly:
            for row in values:
                hour = parse_hour(row[period_column])
                if hour is None:
                    raise ValueError(
                        f"Invalid EIA-930 UTC hour ending: {row[period_column]}"
                    )
                row[period_column] = hour.isoformat(timespec="seconds")
        observations = []
        for row in values:
            withdrawn = row.pop("source_status", None) == "withdrawn"
            record = observation(
                row,
                period_column,
                "value",
                unit if hourly else row["units"],
                definition.unit,
                "EIA",
            )
            if withdrawn:
                record.metadata["withdrawn"] = True
            observations.append(record)
        yield definition, observations

    return load


def rigs_loader(content):
    """Normalize the existing collector output without fetching it again."""
    values = rows(content)
    if not values:
        raise ValueError("Empty rig snapshot; refusing to erase existing history")
    for key, commodity, product in [
        ("oil", "oil", "crude"),
        ("gas", "gas", "natural_gas"),
        ("total", "energy", "all_energy"),
    ]:
        definition = Series(
            "BakerHughes",
            f"us_rig_count_weekly/{key}",
            "US",
            commodity,
            product,
            "rig_count",
            "weekly",
            "rigs",
            f"U.S. {key} rigs",
            stale_after_days=14,
            metadata={
                "attribution": "Baker Hughes (historical observations via AOGR)",
                "source_url": "https://rigcount.bakerhughes.com/na-rig-count",
                "definition_note": "Active rotary rigs. Published component discrepancies are retained.",
            },
        )
        points = [
            observation(
                r, "observation_date", f"{key}_rigs", "rigs", "rigs", "BakerHughes"
            )
            for r in values
        ]
        if any(
            p.value is not None and (p.value < 0 or not p.value.is_integer())
            for p in points
        ):
            raise ValueError("Rig counts must be nonnegative integers")
        yield definition, points


def macro_csv(content, cfg, source, metadata):
    unit = canonical_unit(cfg["expected_unit"])
    country_code = cfg.get(
        "country",
        "US" if source != "FRED" or unit == "index" or cfg.get("commodity") else None,
    )
    region = cfg.get("region", "Global" if country_code is None else None)
    definition = Series(
        source,
        cfg["series_id"],
        country_code,
        cfg.get(
            "commodity", "economy" if source != "FRED" or unit == "index" else "oil"
        ),
        cfg.get(
            "product", "economy" if source != "FRED" or unit == "index" else "crude"
        ),
        cfg.get("metric", "price"),
        cfg["frequency"],
        unit,
        cfg["description"],
        region=region,
        scope=f"market:{cfg['series_id']}",
        stale_after_days=cfg.get("stale_after_days", 10),
        priority=90
        if cfg.get("publisher", {}).get("release") in us_data.OFFICIAL
        else 100,
        metadata=metadata,
    )
    yield (
        definition,
        [
            observation(r, "observation_date", cfg["series_id"], unit, unit, source)
            for r in rows(content)
        ],
    )


def eia_spot_loader(name):
    """Canonical EIA spot history for the catalog."""
    from backend.markets.pricing.spot_prices import CANONICAL_SPOT

    dataset, series_id, superseded = CANONICAL_SPOT[name]
    gas = name == "henry_hub_daily"
    native_unit = "$/MMBTU" if gas else "$/BBL"
    unit = canonical_unit(native_unit, "EIA")
    source_url = (
        "https://www.eia.gov/dnav/ng/hist/rngwhhdd.htm"
        if gas
        else f"https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={series_id}&f=D"
    )

    def load(content):
        values = rows(content)
        if any(r["series"] != series_id or r["units"] != native_unit for r in values):
            raise ValueError(f"Unexpected EIA source series or unit in {dataset}")
        definition = Series(
            "EIA",
            series_id,
            "US" if gas else None,
            "gas" if gas else "oil",
            "natural_gas" if gas else "crude",
            "price",
            "daily",
            unit,
            values[0]["series-description"] if values else series_id,
            region=None if gas else "Global",
            scope=f"market:{series_id}",
            stale_after_days=10,
            metadata={
                "source_url": source_url,
                "definition_note": f"Canonical spot price; FRED {superseded} republishes this series and is frozen.",
            },
        )
        yield (
            definition,
            [
                observation(r, "period", "value", native_unit, unit, "EIA")
                for r in values
            ],
        )

    return load


def cot_loader(name):
    def load(content):
        # The input archive keeps normalization timestamps. Catalog revisions
        # use their own recorded_at for cutoff eligibility.
        values = rows(content)
        for row in values:
            row.pop("revision_first_seen_at", None)
        source = "CFTC" if name == "cl_nymex" else "ICE"
        for field in (
            "open_interest",
            "producer_merchant_long",
            "producer_merchant_short",
            "swap_dealer_long",
            "swap_dealer_short",
            "managed_money_long",
            "managed_money_short",
            "producer_merchant_net",
            "swap_dealer_net",
            "managed_money_net",
        ):
            definition = Series(
                source,
                f"{name}/{field}",
                None,
                "oil",
                "crude",
                "open_interest" if field == "open_interest" else "positioning",
                "weekly",
                "contracts",
                f"{name} {field.replace('_', ' ')}",
                region="Global",
                scope=f"market:{name}:{field}",
                stale_after_days=14,
                metadata={
                    "definition_note": "Futures positioning; not physical barrels or national flows."
                },
            )
            yield (
                definition,
                [
                    observation(
                        r, "observation_date", field, "contracts", "contracts", source
                    )
                    for r in values
                ],
            )

    return load


GACC_PRODUCTS = {
    "crude_oil": "crude",
    "diesel": "diesel_gasoil",
    "gasoline": "gasoline",
    "fuel_oil": "fuel_oil",
    "naphtha": "naphtha",
    "refined_products": "total_petroleum_products",
    "jet_fuel": "jet_kerosene",
    "kerosene": "jet_kerosene",
    "other_fuel_oil": "fuel_oil",
}


def china_loader(name, source):
    def load(content):
        values = rows(content)
        if source == "GACC":
            direction = name.rsplit("_", 1)[1]
            native_product = name[len("china_") : -(len(direction) + 1)]
            product = GACC_PRODUCTS[native_product]
            metric, frequency = direction, "monthly"
            scope = (
                "national"
                if native_product
                in ("crude_oil", "gasoline", "diesel", "naphtha", "refined_products")
                else f"gacc:{native_product}"
            )
        else:
            product = {
                "gasoline": "gasoline",
                "diesel": "diesel_gasoil",
                "combined": "total_petroleum_products",
            }[name.split("_")[1]]
            metric, frequency, scope = (
                "stocks",
                "weekly",
                "mysteel_commercial_gasoline_diesel",
            )
        if any(
            r.get("country") != "CN" or r.get("units") != "metric_tonnes"
            for r in values
        ):
            raise ValueError("Unexpected China source geography/unit")
        definition = Series(
            source,
            name,
            "CN",
            "oil",
            product,
            metric,
            frequency,
            "kt",
            name.replace("_", " ").title(),
            scope=scope,
            priority=150,
            stale_after_days=150 if frequency == "monthly" else 21,
            metadata={
                "definition_note": "Source product/survey scope retained. Monthly trade quantities are not daily rates; commercial survey stocks are not national total stocks.",
                "source_url": values[-1].get("source_url") if values else None,
            },
        )
        yield (
            definition,
            [
                observation(r, "period", "value", "metric_tonnes", "kt", source)
                for r in values
            ],
        )

    return load


def activity_datasets(root, sources=None):
    """Discover selected activity snapshots without opening unrelated source files."""
    from backend.collectors.aviation.activity import load as activity_load

    activity_state = Path(root) / "state/aviation_activity.json"
    activity_files = (
        json.loads(activity_state.read_text()).get("files", {})
        if activity_state.exists()
        else {}
    )
    activity_paths = set((Path(root) / "data/clean/aviation/activity").glob("*.json"))
    activity_paths.update(
        Path(root) / f"data/clean/aviation/activity/{key}.json"
        for key, item in activity_files.items()
        if item.get("sha256")
    )
    result = []
    for path in sorted(activity_paths):
        source = activity_files.get(path.stem, {}).get("source")
        if source and sources and source not in sources:
            continue
        if not source:
            try:
                if getattr(path.stat(), "st_flags", 0) & 0x40000000:
                    raise OSError("Unmaterialized activity snapshot")
                source = json.loads(path.read_text())["source"]
            except (OSError, ValueError, KeyError, TypeError):
                # Store.ingest records the failure during full discovery.
                source = "Aviation activity"
        if not sources or source in sources:
            result.append(
                Dataset(source, path.stem, str(path.relative_to(root)), activity_load)
            )
    return result


def macro_datasets(root):
    """Enumerate economic snapshots without opening unrelated storage databases."""
    result = []
    for name, cfg in us_data.definitions(root).items():
        source, url = us_data.publisher(cfg)
        spec = cfg["publisher"]
        metadata = {
            "source_url": url,
            "source_organization": source,
            "native_key": spec["key"],
            "release": spec["release"],
            "fred_seasonal_adjustment": cfg.get("fred_seasonal_adjustment", "NSA"),
        }
        if "license_note" in cfg:
            metadata["license_note"] = cfg["license_note"]
        if spec["release"] == "dol-claims":
            metadata["edition_note"] = (
                "Latest verified readings from retained ETA releases, including explicit prior-week revisions. Coverage starts with the retained archive."
            )
        if spec["release"] == "derived":
            metadata["input_series"] = us_data.DERIVATIONS[cfg["series_id"]]
            metadata["treasury_input_start"] = us_data.TREASURY_SPREAD_START
        result.append(
            Dataset(
                source,
                name,
                str(us_data.clean_path(root, name, cfg).relative_to(root)),
                lambda content, cfg=cfg, source=source, metadata=metadata: macro_csv(
                    content, cfg, source, metadata
                ),
                (us_data.STEP,),
            )
        )
    from backend.collectors.cftc.fx import (
        FILE as fx_cot,
        SCRIPT as fx_cot_script,
        SOURCE as fx_cot_source,
        load as fx_cot_load,
    )

    result.append(
        Dataset(
            fx_cot_source,
            fx_cot,
            f"data/clean/cftc/{fx_cot}.csv",
            fx_cot_load,
            (fx_cot_script,),
        )
    )
    from backend.collectors.eurostat.adapter import (
        load as eurostat_load,
        snapshot_name,
        snapshot_paths,
    )

    result += [
        Dataset(
            "Eurostat", snapshot_name(path), str(path.relative_to(root)), eurostat_load
        )
        for path in snapshot_paths(Path(root))
    ]
    from backend.markets.macro_market.data import (
        DATASETS as MARKET_DATASETS,
        load as market_load,
    )

    result += [
        Dataset(
            provider,
            key,
            f"data/clean/macro_market/{key}.json",
            market_load,
            ("macro_market/sync.py",),
        )
        for key, (provider, _, _) in MARKET_DATASETS.items()
    ]
    from backend.collectors.world_bank.adapter import load as wb_load
    from backend.collectors.world_bank.indicators import INDICATORS

    result += [
        Dataset("World Bank", code, f"data/clean/world_bank/{code}.json", wb_load)
        for code in INDICATORS
    ]
    return result


def datasets(root, sources=None):
    """Each file is independently committed; a failed adapter cannot gate another."""
    if sources and set(sources).issubset(
        {
            "FRED",
            "Eurostat",
            "World Bank",
            "BIS",
            "ECB",
            "OECD",
            "IMF",
            "CFTC TFF",
            *(source for source, _ in us_data.RELEASES.values()),
        }
    ):
        return [
            dataset for dataset in macro_datasets(root) if dataset.source in sources
        ]
    from backend.collectors.asian_oil.sources import SOURCES as ASIAN_SOURCES
    from backend.collectors.asian_oil.adapter import load as asian_load

    asian = [
        Dataset(
            cfg["source"],
            name,
            f"data/clean/asian_oil/{name}.json",
            asian_load,
            ("asian_oil/sync.py", "asian_oil/validate.py"),
        )
        for name, cfg in ASIAN_SOURCES.items()
        if cfg["enabled"]
        and (Path(root) / f"data/clean/asian_oil/{name}.json").exists()
    ]
    if sources and set(sources).issubset(
        {cfg["source"] for cfg in ASIAN_SOURCES.values() if cfg["enabled"]}
    ):
        return [d for d in asian if d.source in sources]
    from backend.collectors.aviation.activity import LOADERS

    if sources and set(sources).issubset(LOADERS):
        return activity_datasets(root, sources)
    extractors = {
        "jet_kerosene_demand_kbd": "19_jet_kerosene_demand.py",
        "crude_production_kbd": "10_crude_production.py",
        "crude_imports_kbd": "12_crude_imports.py",
        "crude_exports_kbd": "11_crude_exports.py",
        "crude_closing_stocks_kbbl": "13_crude_closing_stocks.py",
        "crude_stock_change_kbbl": "14_crude_stock_change.py",
        "crude_refinery_intake_kbd": "15_crude_refinery_intake.py",
        "total_products_demand_kbd": "16_total_products_demand.py",
        "total_products_closing_stocks_kbbl": "17_total_products_closing_stocks.py",
    }
    result = [
        Dataset(
            "JODI",
            name,
            f"data/clean/jodi/{name}.csv",
            jodi_loader(name),
            (
                "jodi/02_sync_secondary.py"
                if name.startswith(("total_products", "jet_kerosene"))
                else "jodi/01_sync_primary.py",
                f"jodi/{extractors[name]}",
            ),
        )
        for name in JODI
    ]
    result += [
        Dataset(
            "EIA",
            name,
            f"data/clean/eia/{name}.csv",
            eia_loader(name, config_path=Path(root) / "config/eia_series.json"),
            ("eia/generation.py",)
            if name == GENERATION_DATASET
            else ("eia/gas_weekly.py",)
            if name.startswith("us_working_gas_storage_")
            else ("eia/90_sync_all_eia.py",),
        )
        for name in EIA
    ]
    from .gas_monthly import datasets as monthly_gas_datasets

    result.extend(monthly_gas_datasets(Path(root)))

    from backend.collectors.eia.international_adapter import (
        datasets as international_datasets,
    )

    result.extend(international_datasets(Path(root)))
    from backend.collectors.eia.petroleum_adapter import datasets as petroleum_datasets

    result += petroleum_datasets(Path(root))
    from backend.collectors.official_inventories.adapter import (
        datasets as official_inventory_datasets,
    )

    result += official_inventory_datasets(Path(root))
    result.append(
        Dataset(
            "BakerHughes",
            "us_rig_count_weekly",
            "data/clean/rigs/us_rig_count_weekly.csv",
            rigs_loader,
        )
    )
    from backend.markets.pricing.spot_prices import CANONICAL_SPOT

    result += [
        Dataset(
            "EIA",
            dataset,
            f"data/clean/eia/{dataset}.csv",
            eia_spot_loader(name),
            ("pricing/sync.py",),
        )
        for name, (dataset, _, _) in CANONICAL_SPOT.items()
    ]
    result += [
        Dataset(
            source,
            name,
            f"data/clean/cftc/{name}.csv",
            cot_loader(name),
            ("cftc/40_sync_disaggregated.py", step) if source == "CFTC" else (step,),
        )
        for source, name, step in [
            ("CFTC", "cl_nymex", "cftc/41_cl_nymex.py"),
            ("ICE", "brent_ice", "cftc/42_brent_ice.py"),
        ]
    ]
    result += [
        Dataset(
            "GACC",
            path.stem,
            str(path),
            china_loader(path.stem, "GACC"),
            ("gacc/90_sync_all_gacc.py",),
        )
        for path in stored_csv(root, "data/clean/gacc", "china_*.csv")
        if path.stem.rsplit("_", 1)[-1] in ("imports", "exports")
    ]
    result += [
        Dataset(
            "Mysteel",
            path.stem,
            str(path),
            china_loader(path.stem, "Mysteel"),
            ("mysteel/90_sync_all_mysteel.py",),
        )
        for path in stored_csv(
            root, "data/clean/mysteel", "china_*_commercial_inventory_weekly.csv"
        )
    ]
    from backend.collectors.weather.adapter import load as weather_load

    weather_ids = (
        {
            r["id"]
            for r in json.loads(
                (Path(root) / "config/weather_regions.json").read_text()
            )["regions"]
        }
        if (Path(root) / "config/weather_regions.json").exists()
        else set()
    )
    if (Path(root) / "config/weather_regions.json").exists():
        weather_cfg = json.loads(
            (Path(root) / "config/weather_regions.json").read_text()
        )
        weather_ids.update(
            r["id"] for r in weather_cfg.get("supplemental", {}).get("regions", [])
        )
    result += [
        Dataset("NOAA Weather", path.stem, str(path.relative_to(root)), weather_load)
        for path in sorted((Path(root) / "data/clean/weather").glob("*.json"))
        if path.stem in weather_ids
    ]
    from backend.collectors.comtrade.adapter import load as comtrade_load

    result += activity_datasets(root)
    from backend.collectors.aviation.bts import (
        DATASETS as BTS_DATASETS,
        load as bts_load,
    )

    result += [
        Dataset("BTS", code, f"data/clean/aviation/{code}.json", bts_load)
        for code in BTS_DATASETS
    ]
    result += [
        Dataset(
            "UN Comtrade",
            path.stem,
            str(path.relative_to(root)),
            comtrade_load,
            ("comtrade/sync.py", "comtrade/validate.py"),
        )
        for path in sorted((Path(root) / "data/clean/comtrade").glob("*.json"))
    ]
    result += macro_datasets(root)
    from backend.collectors.energy_institute.adapter import load as ei_load

    result.append(
        Dataset(
            "Energy Institute",
            "annual",
            "data/clean/energy_institute/annual.json",
            ei_load,
        )
    )
    if (Path(root) / "data/clean/energy_institute/primary_energy_2024.json").exists():
        result.append(
            Dataset(
                "Energy Institute",
                "primary_energy_2024",
                "data/clean/energy_institute/primary_energy_2024.json",
                ei_load,
            )
        )
    from backend.collectors.gie.adapter import load as gie_load, SOURCES

    gie_state = Path(root) / "state/gie_sync.json"
    gie_files = (
        json.loads(gie_state.read_text()).get("files", {}) if gie_state.exists() else {}
    )
    for path in sorted((Path(root) / "data/clean/gie").glob("*.json")):
        platform = gie_files.get(path.stem, {}).get("entity", {}).get("platform")
        if not platform:
            platform = json.loads(path.read_text())["entity"]["platform"]
        result.append(
            Dataset(SOURCES[platform], path.stem, str(path.relative_to(root)), gie_load)
        )
    from backend.collectors.entsog.adapter import load as entsog_load

    if (Path(root) / "data/clean/entsog/flows.json").exists():
        result.append(
            Dataset("ENTSOG", "flows", "data/clean/entsog/flows.json", entsog_load)
        )
    from backend.collectors.official_production.adapter import load as official_load
    from backend.collectors.official_production.sync import SOURCES as OFFICIAL_SOURCES

    for name, (source, _) in OFFICIAL_SOURCES.items():
        path = Path(root) / f"data/clean/official_production/{name}.json"
        if path.exists():
            result.append(
                Dataset(source, name, str(path.relative_to(root)), official_load)
            )
    result += asian
    from backend.collectors.jodi.inventories import (
        load as inventory_load,
        NAME as inventory_name,
    )

    inventory_path = Path(root) / f"data/clean/jodi/{inventory_name}.csv"
    if data_exists(inventory_path):
        result.append(
            Dataset(
                "JODI",
                inventory_name,
                str(inventory_path.relative_to(root)),
                inventory_load,
                (
                    "jodi/01_sync_primary.py",
                    "jodi/02_sync_secondary.py",
                    "jodi/inventories.py",
                ),
            )
        )
    return result

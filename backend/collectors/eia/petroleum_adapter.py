"""Normalize verified API histories into the existing energy catalog."""

import csv
import io
from backend.markets.energy.models import Series, Observation
from backend.storage.path_io import data_exists
from backend.markets.energy.units import canonical_unit
from backend.collectors.eia.petroleum_data import config, validate_api


def loader(name, cfg):
    def load(content):
        native = list(csv.DictReader(io.StringIO(content.decode())))
        verified = validate_api(native, cfg)
        if len(verified) != len(native):
            raise ValueError("Excluded rows in EIA clean history")
        grouped = {}
        for row in native:
            grouped.setdefault(row["series"], []).append(row)
        for code, rows in grouped.items():
            first = rows[0]
            product = cfg.get("product_by_series", {}).get(code, cfg["product"])
            if name == "stocks":
                product = "propane" if code == "WPRSTUS1" else "fuel_oil"
            if name == "prices":
                product = "diesel_gasoil" if code.startswith("EMD") else "gasoline"
            unit = canonical_unit(cfg["unit"], "EIA")
            destination = first["duoarea"].split("-")[0] if name == "rail" else "NUS"
            country = (
                "CA"
                if destination == "NCA"
                else None
                if destination == "ZAMN"
                else "US"
            )
            region = "North America" if destination == "ZAMN" else None
            definition = Series(
                "EIA",
                code,
                country,
                "oil",
                product,
                cfg["metric"],
                cfg["frequency"],
                unit,
                first["series-description"],
                region=region,
                scope="eia:"
                + cfg["status"]
                + ":"
                + first["duoarea"]
                + (":" + code if cfg.get("distinct_scope_by_series") else ""),
                stale_after_days=21 if cfg["frequency"] == "weekly" else 120,
                metadata={
                    "source_url": first["source_url"],
                    "publication_status": cfg["status"],
                    "geography": first["duoarea"],
                    "native_product": first["product"],
                    "native_process": first["process"],
                    "limitation": cfg["note"],
                    "inventory_measure": "reported EIA days of supply"
                    if name == "inventory_cover"
                    else None,
                },
            )
            points = []
            for row in rows:
                if row["units"] != cfg["unit"]:
                    raise ValueError("EIA petroleum adapter unit mismatch")
                value = float(row["value"]) if row["value"] else None
                points.append(
                    Observation(
                        row["period"],
                        value,
                        value,
                        cfg["unit"],
                        {},
                        metadata={
                            "release_date": row.get("release_date") or None,
                            "publication_status": cfg["status"],
                            "native_value": row.get("source_value"),
                            "source_url": row["source_url"],
                            "first_seen_at": row.get("first_seen_at") or None,
                        },
                    )
                )
            yield definition, points

    return load


def datasets(root):
    from backend.markets.energy.models import Dataset

    def configured_loader(name):
        def load(content):
            # Configuration errors belong to this dataset's ingestion boundary.
            yield from loader(name, config(root)[name])(content)

        return load

    return [
        Dataset(
            "EIA",
            "petroleum_" + name,
            f"data/clean/eia_petroleum/{name}.csv",
            configured_loader(name),
            ("eia/petroleum.py", "eia/petroleum_validate.py"),
        )
        for name in (
            "origins",
            "production",
            "rail",
            "stocks",
            "prices",
            "inventory_detail",
            "inventory_cover",
        )
        if data_exists(root / f"data/clean/eia_petroleum/{name}.csv")
    ]

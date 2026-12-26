"""Keep IES rates separate from domestic EIA and JODI production definitions."""

from backend.collectors.eia.international_integrity import (
    PRODUCTS,
    REGIONS,
    country_map,
    NOTE,
    validate,
)
from backend.markets.energy.models import Series, Observation
from backend.storage.path_io import data_exists
import csv
import io


def loader(frequency, activity, root=None):
    def load(content):
        rows = list(csv.DictReader(io.StringIO(content.decode())))
        if root is not None:
            from backend.collectors.eia.international_integrity import (
                verify_content,
                state,
            )

            name = f"{frequency}_{'production' if activity == '1' else 'consumption'}"
            verify_content(content, name, state(root))
        else:
            validate(rows, frequency, activity)
        groups = {}
        for row in rows:
            groups.setdefault((row["countryRegionId"], row["productId"]), []).append(
                row
            )
        for (geo, product), points in groups.items():
            definition = Series(
                "EIA International",
                f"INTL/{product}/{activity}/{geo}/TBPD",
                country_map().get(geo),
                "oil",
                PRODUCTS[product][0],
                "production" if activity == "1" else "consumption",
                frequency,
                "kb/d",
                PRODUCTS[product][1],
                region=REGIONS.get(geo),
                scope=f"eia_international:{product}:{activity}",
                stale_after_days=180 if frequency == "monthly" else 730,
                metadata={
                    "source_url": points[0]["source_url"],
                    "definition": NOTE,
                    "native_geography": geo,
                    "native_unit": "TBPD",
                    "conversion": "1 TBPD = 1 kb/d = 0.001 mb/d; rate retained",
                    "publication_lag": "Original publication time unknown; age from period end is reporting delay",
                },
            )
            yield (
                definition,
                [
                    Observation(
                        r["period"],
                        float(r["value"]) if r["value"] else None,
                        float(r["value"]) if r["value"] else None,
                        "TBPD",
                        {},
                        metadata={
                            "data_flag": r.get("dataFlagId") or None,
                            "data_flag_description": r.get("dataFlagDescription")
                            or None,
                            "release_date": None,
                            "source_url": r["source_url"],
                        },
                    )
                    for r in points
                ],
            )

    return load


def datasets(root):
    from backend.markets.energy.models import Dataset

    return [
        Dataset(
            "EIA International",
            f"{f}_{label}",
            f"data/clean/eia_international/{f}_{label}.csv",
            loader(f, a, root),
            ("eia/international.py", "eia/international_validate.py"),
        )
        for f in ["monthly", "annual"]
        for a, label in [("1", "production"), ("2", "consumption")]
        if data_exists(root / f"data/clean/eia_international/{f}_{label}.csv")
    ]

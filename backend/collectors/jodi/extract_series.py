"""Extract a JODI series from the captured primary or secondary tables."""

import argparse

from ._extract import extract, monthly_kbbl_to_kbd


SERIES = {
    "crude_production": (
        "crude_production_kbd",
        "primary",
        "CRUDEOIL",
        "INDPROD",
        "KBD",
    ),
    "crude_exports": ("crude_exports_kbd", "primary", "CRUDEOIL", "TOTEXPSB", "KBD"),
    "crude_imports": ("crude_imports_kbd", "primary", "CRUDEOIL", "TOTIMPSB", "KBD"),
    "crude_closing_stocks": (
        "crude_closing_stocks_kbbl",
        "primary",
        "CRUDEOIL",
        "CLOSTLV",
        "KBBL",
    ),
    "crude_stock_change": (
        "crude_stock_change_kbbl",
        "primary",
        "CRUDEOIL",
        "STOCKCH",
        "KBBL",
    ),
    "crude_refinery_intake": (
        "crude_refinery_intake_kbd",
        "primary",
        "CRUDEOIL",
        "REFINOBS",
        "KBD",
    ),
    "total_products_demand": (
        "total_products_demand_kbd",
        "secondary",
        "TOTPRODS",
        "TOTDEMO",
        "KBD",
    ),
    "total_products_closing_stocks": (
        "total_products_closing_stocks_kbbl",
        "secondary",
        "TOTPRODS",
        "CLOSTLV",
        "KBBL",
    ),
    "jet_kerosene_demand": (
        "jet_kerosene_demand_kbd",
        "secondary",
        "JETKERO",
        "TOTDEMO",
        "KBD",
    ),
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", choices=SERIES)
    series = parser.parse_args(argv).series
    extract(*SERIES[series])
    if series == "crude_stock_change":
        monthly_kbbl_to_kbd("crude_stock_change_kbbl", "crude_stock_change_kbd")


if __name__ == "__main__":
    main()

from backend.common.common import CONFIG, load_json
from ._extract import country_view


def main():
    countries = list(load_json(CONFIG / "settings.json")["important_countries"].keys())
    for source in [
        "crude_production_kbd",
        "crude_exports_kbd",
        "crude_imports_kbd",
        "crude_closing_stocks_kbbl",
        "crude_stock_change_kbbl",
        "crude_stock_change_kbd",
        "crude_refinery_intake_kbd",
        "total_products_demand_kbd",
    ]:
        try:
            country_view(source, source + "_important_countries", countries)
        except SystemExit as e:
            print(e)


if __name__ == "__main__":
    raise SystemExit(main())

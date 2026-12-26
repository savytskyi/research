"""Currency and equity-index positions from the CFTC futures-only TFF archive."""

import argparse
import csv
from decimal import Decimal
import io


from backend.collectors.cftc._sync import (
    CFTC_START_YEAR,
    FUTURES_ONLY,
    _date_column,
    _normalized_contract_code,
    _read_cftc_zip,
    _sync_year_files,
)
from backend.markets.energy.cot_health import run_fetch
from backend.markets.energy.models import Observation, Series
from backend.common.file_lock import locked
from backend.common.common import ROOT

SOURCE = "CFTC TFF"
FILE = "cftc_fx_tff"
SCRIPT = "cftc/fx.py"
DATASET = "traders_in_financial_futures_fx"
HISTORY = "https://www.cftc.gov/files/dea/history/"
REPORT = "https://publicreportinghub.cftc.gov/d/gpe5-46if"
CODE = "CFTC_Contract_Market_Code"
EQUITY_INDEX_MARKETS = {
    "13874A": ("ES", "S&P 500 E-mini"),
    "209742": ("NQ", "Nasdaq-100 E-mini"),
    "239742": ("RTY", "Russell 2000 E-mini"),
}

# Reviewed outright contracts. Each is quoted as a position in the named currency.
MARKETS = {
    "099741": ("EUR", None),
    "097741": ("JPY", "JP"),
    "096742": ("GBP", "GB"),
    "090741": ("CAD", "CA"),
    "092741": ("CHF", "CH"),
    "232741": ("AUD", "AU"),
    "112741": ("NZD", "NZ"),
    "095741": ("MXN", "MX"),
    "102741": ("BRL", "BR"),
    "122741": ("ZAR", "ZA"),
    "098662": ("USD index", "US"),
}
POSITIONS = {
    "dealer": ("Dealer", "Dealer_Positions_"),
    "asset_manager": ("Asset manager", "Asset_Mgr_Positions_"),
    "leveraged": ("Leveraged funds", "Lev_Money_Positions_"),
    "other_reportable": ("Other reportables", "Other_Rept_Positions_"),
    "nonreportable": ("Nonreportables", "NonRept_Positions_"),
}
FIELDS = (
    "Open_Interest_All",
    *(
        f"{prefix}{side}_All"
        for _, prefix in POSITIONS.values()
        for side in ("Long", "Short")
    ),
)


def select_archive(frame):
    codes = _normalized_contract_code(frame[CODE])
    selected = frame.loc[
        codes.isin(MARKETS.keys() | EQUITY_INDEX_MARKETS.keys()),
        [
            _date_column(frame),
            "observation_date",
            CODE,
            "Market_and_Exchange_Names",
            "Contract_Units",
            "FutOnly_or_Combined",
            *FIELDS,
        ],
    ].copy()
    if selected.empty:
        raise ValueError("CFTC TFF archive contains no reviewed contracts")
    selected[CODE] = codes[selected.index]
    return selected


def load(content):
    grouped = {}
    seen = set()
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        code = row[CODE].strip().removesuffix(".0").zfill(6)
        date = row["observation_date"]
        if (
            code not in MARKETS
            and code not in EQUITY_INDEX_MARKETS
            or row["FutOnly_or_Combined"].strip().casefold() != "futonly"
            or (code, date) in seen
        ):
            raise ValueError("Unexpected or duplicate CFTC TFF row")
        seen.add((code, date))
        values = {}
        for field in FIELDS:
            raw = row[field].strip()
            count = Decimal(raw) if raw else None
            if count is not None and (
                not count.is_finite() or count < 0 or count != count.to_integral_value()
            ):
                raise ValueError(f"Invalid CFTC count in {field}")
            values[field] = int(count) if count is not None else None
        grouped.setdefault(code, []).append((date, row, values))
    for code, observations in grouped.items():
        index = EQUITY_INDEX_MARKETS.get(code)
        name, country = (index[1], "US") if index else MARKETS[code]
        series_prefix = f"tff_equity_{index[0].lower()}" if index else "tff_fx"
        measures = {"open_interest": ("Open interest", "Open_Interest_All", None)}
        for slug, (title, prefix) in POSITIONS.items():
            long, short = f"{prefix}Long_All", f"{prefix}Short_All"
            measures.update(
                {
                    f"{slug}_long": (f"{title} long", long, None),
                    f"{slug}_short": (f"{title} short", short, None),
                    f"{slug}_net": (f"{title} net", long, short),
                }
            )
        for measure, (title, field, subtract) in measures.items():
            points = []
            for date, row, values in observations:
                value = values[field]
                if subtract:
                    short = values[subtract]
                    value = (
                        value - short
                        if value is not None and short is not None
                        else None
                    )
                points.append(
                    Observation(
                        date,
                        value,
                        value,
                        "contracts",
                        {},
                        metadata={
                            "market": row["Market_and_Exchange_Names"],
                            "contract_units": row["Contract_Units"],
                            "native": {
                                key: values[key] for key in (field, subtract) if key
                            },
                        },
                    )
                )
            yield (
                Series(
                    SOURCE,
                    f"{series_prefix}/{measure}",
                    country,
                    "economy",
                    "economy",
                    "open_interest" if measure == "open_interest" else "positioning",
                    "weekly",
                    "contracts",
                    f"{name} futures · {title}",
                    region="Euro area" if country is None else None,
                    scope=f"cftc:tff:futures_only:{code}:{measure}",
                    stale_after_days=14,
                    metadata={
                        "source_url": REPORT,
                        "dataset": DATASET,
                        "cftc_contract_market_code": code,
                        "native_fields": [field, subtract] if subtract else [field],
                        "definition": "Net positions are long minus short; positions are by report date.",
                        "contract_units": observations[-1][1]["Contract_Units"],
                    },
                ),
                points,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    with locked(ROOT, FILE):
        run_fetch(
            ROOT,
            FILE,
            lambda: _sync_year_files(
                "CFTC",
                HISTORY + "fut_fin_txt_{year}.zip",
                CFTC_START_YEAR,
                ".zip",
                _read_cftc_zip,
                project=select_archive,
                full=args.full,
                baseline_url=HISTORY + "fin_fut_txt_2006_2016.zip",
                file_key=FILE,
                dataset=DATASET,
                report=FUTURES_ONLY,
                output_name=FILE,
            ),
        )


if __name__ == "__main__":
    main()

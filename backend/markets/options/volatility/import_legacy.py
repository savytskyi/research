"""Read-only importers for legacy volatility archives."""

from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timedelta
import json
from math import isfinite
import re
import sqlite3

from backend.markets.options.domain import Underlying

from .metrics import constant_maturity
from .observations import VolatilityObservation, VolatilitySeries

SCANNER_METHODS = {
    "IBKR_GENERIC_30D": "legacy_scanner_ibkr_generic_30d",
    "FOP_50DELTA_VARIANCE_INTERPOLATED": "legacy_scanner_fop_50delta_variance_or_nearest",
}


def scanner(path, catalog, collected, legacy_etfs, counts):
    matches = {
        item.references["ibkr"].value: item.option_underlying
        for item in catalog.values()
        if "ibkr" in item.references
    }
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            counts["scanner_rows"] += 1
            con_id, sec_type = row["conId"], row["secType"]
            if not con_id.isdecimal() or int(con_id) <= 0:
                counts["unresolved_scanner_rows"] += 1
                continue
            if sec_type == "FUT":
                underlying = Underlying("future", row["symbol"])
                reference = f"{row['exchange']}:{row['symbol']}"
            elif sec_type == "STK":
                kind = "etf" if row["symbol"] in legacy_etfs else "stock"
                underlying = matches.get(con_id) or Underlying(kind, f"ibkr-{con_id}")
                reference = con_id
            elif sec_type == "IND":
                underlying = matches.get(con_id) or Underlying(
                    "index", f"ibkr-{con_id}"
                )
                reference = con_id
            else:
                counts["unresolved_scanner_rows"] += 1
                continue
            day = date.fromisoformat(row["date"])
            at = datetime.fromisoformat(row["timestamp"])
            provenance = json.dumps(
                dict(
                    archive="ibkr_vol_scanner",
                    symbol=row["symbol"],
                    con_id=con_id,
                    contract=row["actual_local_symbol"],
                    expiry=row["expiry"],
                    exchange=row["exchange"],
                    asset_class=row["asset_class"],
                ),
                sort_keys=True,
            )
            method = SCANNER_METHODS.get(row["IV_source"])
            if method and row["status"] == "OK":
                for tenor in (30, 45, 60):
                    value = float(row[f"IV{tenor}"] or "nan")
                    if isfinite(value) and value > 0:
                        counts[f"scanner_iv{tenor}"] += 1
                        yield VolatilityObservation(
                            VolatilitySeries(
                                underlying, "ibkr", "implied", method, reference, tenor
                            ),
                            day,
                            at,
                            value / 100,
                            observed_at=at,
                            collected_at=collected,
                            provenance=provenance,
                        )
            else:
                counts["scanner_rows_without_iv"] += 1
            value = float(row["IBKR_HV30"] or "nan")
            if isfinite(value) and value > 0:
                counts["scanner_hv30"] += 1
                yield VolatilityObservation(
                    VolatilitySeries(
                        underlying,
                        "ibkr",
                        "realized",
                        "legacy_scanner_ibkr_hv30",
                        reference,
                        30,
                    ),
                    day,
                    at,
                    value / 100,
                    observed_at=at,
                    collected_at=collected,
                    provenance=provenance,
                )


def cboe(directory, collected, counts):
    for path in sorted(directory.glob("*.csv")):
        symbol = path.stem
        if not re.fullmatch(r"[A-Z0-9]+", symbol):
            continue
        series = VolatilitySeries(
            Underlying("index", f"cboe-{symbol.lower()}"),
            "cboe",
            "volatility_index",
            "legacy_cboe_daily_index_cache",
            symbol,
            30 if symbol in {"VIX", "OVX", "GVZ", "RVX", "VXN"} else None,
        )
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                day, value = date.fromisoformat(row["date"]), float(row["iv"])
                if not isfinite(value) or value <= 0 or day > collected.date():
                    counts["unusable_cboe_rows"] += 1
                    continue
                counts["cboe_rows"] += 1
                yield VolatilityObservation(
                    series,
                    day,
                    collected,
                    value / 100,
                    collected_at=collected,
                    provenance=json.dumps(
                        {"archive": "vols/data/iv", "file": path.name}, sort_keys=True
                    ),
                )


def boris(path, mappings, collected, counts, *, constant_30d=False):
    """Import dated ATM values for explicitly identified symbols, with original local timestamps."""
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        records = db.execute(
            "SELECT id, symbol, expiration, strike, put_iv, call_iv, iv, created_at "
            "FROM volatility ORDER BY created_at, id"
        )
        latest = {}
        captures = defaultdict(list)
        for record_id, symbol, expiry, strike, put, call, iv, stamp in records:
            counts["boris_rows"] += 1
            under = mappings.get(f"{symbol}:{record_id}", mappings.get(symbol))
            if under is None:
                counts["unmapped_boris_rows"] += 1
                continue
            try:
                local = datetime.fromisoformat(stamp)
                expiration = datetime.strptime(expiry, "%Y%m%d").date()
            except ValueError:
                counts["unusable_boris_rows"] += 1
                continue
            if (
                expiration <= local.date()
                or not isfinite(iv)
                or iv <= 0
                or local.date() > collected.date()
            ):
                counts["unusable_boris_rows"] += 1
                continue
            counts["mapped_boris_rows"] += 1
            provenance = json.dumps(
                dict(
                    archive="boris/volatility.db",
                    record_id=record_id,
                    symbol=symbol,
                    created_at_original=stamp,
                    expiry=expiry,
                    strike=strike,
                    put_iv=put,
                    call_iv=call,
                ),
                sort_keys=True,
            )
            series = VolatilitySeries(
                under,
                "ibkr",
                "implied",
                "legacy_boris_expiry_near_atm",
                f"{symbol}:{expiry}",
            )
            if constant_30d and under.kind in {"stock", "etf", "index"}:
                captures[under, symbol, local.date()].append(
                    (local, (expiration - local.date()).days, iv, record_id)
                )
            latest[series, local.date()] = VolatilityObservation(
                series,
                local.date(),
                collected,
                iv,
                collected_at=collected,
                provenance=provenance,
            )
    counts["boris_daily_expiries"] = len(latest)
    yield from latest.values()
    for (under, symbol, day), records in captures.items():
        # Boris writes expiry results consecutively. Keep separate clusters and
        # only interpolate between distinct expiries in the same short capture.
        groups = []
        for record in records:
            if (
                not groups
                or record[0] - groups[-1][0][0] > timedelta(minutes=1)
                or record[1] in {row[1] for row in groups[-1]}
            ):
                groups.append([])
            groups[-1].append(record)
        for group in reversed(groups):
            outcome = constant_maturity([(dte, iv) for _, dte, iv, _ in group], 30)
            if outcome["value"] is None:
                continue
            counts["boris_30d_observations"] += 1
            yield VolatilityObservation(
                VolatilitySeries(
                    under,
                    "ibkr",
                    "implied",
                    "legacy_boris_atm_total_variance_30d",
                    symbol,
                    30,
                ),
                day,
                collected,
                outcome["value"],
                collected_at=collected,
                provenance=json.dumps(
                    dict(
                        archive="boris/volatility.db",
                        symbol=symbol,
                        legs=[
                            dict(
                                record_id=record_id,
                                dte=dte,
                                created_at_original=local.isoformat(),
                            )
                            for local, dte, _, record_id in group
                            if dte in outcome["legs"]
                        ],
                    ),
                    sort_keys=True,
                ),
            )
            break


def run(history, inputs, *, dry_run=False, batch_size=4000):
    """Independent transactional chunks. Original files are read-only and replays are safe."""
    from itertools import islice

    counts = Counter()
    for reader in inputs:
        observations = iter(reader(counts))
        while batch := list(islice(observations, batch_size)):
            counts["observations"] += len(batch)
            if not dry_run:
                counts["inserted"] += history.append(batch, skip_unchanged=True)
    return dict(counts)

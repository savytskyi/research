"""Prepare same-date spreads; never forward-fill missing prices or infer returns."""

from datetime import date
import hashlib
import json
from pathlib import Path

import pandas as pd

from backend.storage.path_io import (
    atomic_write_bytes,
    atomic_write_csv,
    data_exists,
    read_dataset_csv,
)
from backend.common.common import atomic_write_json, utc_now
from backend.markets.pricing.validation import ARCHIVE_END, PRICE_UNITS, validate_frame
from backend.markets.pricing.contracts import PRODUCTS, prepare_dashboard
from backend.markets.pricing import diesel_crack

IDENTITY_NOTE = (
    "EIA publishes rolling contract ranks, not row-level exchange symbols or expiry dates. "
    "WTI delivery month and rollover date are unknown; no continuous-contract returns are calculated. "
    "Cross-product equal-rank cracks may combine different delivery months near WTI expiry."
)
ASSUMPTIONS = (
    "42 U.S. gallons = 1 barrel. Product crack = 42 × product ($/gal) − WTI ($/bbl). "
    "3-2-1 proxy = (2 × 42 × gasoline + 42 × diesel − 3 × WTI) / 3, "
    "in $ per barrel of crude input. Gross price proxies exclude operating costs, losses, "
    "freight, quality adjustments and other refinery yields. Spot gasoline is conventional, not RBOB."
)


def delivery_month(period, rank):
    """EIA product definition: next calendar month + rank − 1 (not a verified symbol)."""
    return str(pd.Period(period, freq="M") + rank)


def calculate(prices):
    """Each output has explicit legs, formula and archival/proxy semantics."""
    output = {}

    def add(key, name, legs, formula, fn, archival=False):
        if all(leg in prices for leg in legs):
            frame = pd.concat([prices[leg].rename(leg) for leg in legs], axis=1)
            value = fn(frame).where(frame.notna().all(axis=1))
        else:
            value = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
        output[key] = (
            value,
            dict(
                name=name,
                legs=legs,
                formula=formula,
                archival=archival,
                unit="USD/barrel",
            ),
        )

    for rank in (2, 3, 4):
        add(
            f"wti_m1_m{rank}",
            f"WTI M1−M{rank} (archival rank spread)",
            ["wti_m1", f"wti_m{rank}"],
            f"WTI M1 − WTI M{rank}; positive = backwardation, negative = contango for this pair",
            lambda f: f.iloc[:, 0] - f.iloc[:, 1],
            True,
        )
    for rank in range(1, 5):
        for product in ("rbob", "ulsd"):
            add(
                f"{product}_crack_m{rank}",
                f"{product.upper()} M{rank} crack (archival equal-rank proxy)",
                [f"{product}_m{rank}", f"wti_m{rank}"],
                "42 × product − WTI; delivery months may differ",
                lambda f: 42 * f.iloc[:, 0] - f.iloc[:, 1],
                True,
            )
        add(
            f"crack321_m{rank}",
            f"3-2-1 M{rank} (archival equal-rank proxy)",
            [f"rbob_m{rank}", f"ulsd_m{rank}", f"wti_m{rank}"],
            "(2 × 42 × RBOB + 42 × ULSD − 3 × WTI) / 3; delivery months may differ",
            lambda f: (84 * f.iloc[:, 0] + 42 * f.iloc[:, 1] - 3 * f.iloc[:, 2]) / 3,
            True,
        )
    for region in ("nyh", "usgc"):
        for product in ("gasoline", "diesel", "jet"):
            add(
                f"{region}_{product}_crack",
                f"{region.upper()} {product} spot crack proxy",
                [f"{region}_{product}", "wti_spot"],
                "42 × regional product spot − WTI Cushing spot",
                lambda f: 42 * f.iloc[:, 0] - f.iloc[:, 1],
            )
        add(
            f"{region}_crack321",
            f"{region.upper()} 3-2-1 spot proxy",
            [f"{region}_gasoline", f"{region}_diesel", "wti_spot"],
            "(2 × 42 × conventional gasoline + 42 × ULSD spot − 3 × WTI spot) / 3",
            lambda f: (84 * f.iloc[:, 0] + 42 * f.iloc[:, 1] - 3 * f.iloc[:, 2]) / 3,
        )
    for product in ("gasoline", "diesel", "jet"):
        add(
            f"nyh_usgc_{product}",
            f"NYH−USGC {product} spot differential",
            [f"nyh_{product}", f"usgc_{product}"],
            "42 × (NYH − USGC); positive = NYH premium",
            lambda f: 42 * (f.iloc[:, 0] - f.iloc[:, 1]),
        )
    add(
        "brent_wti",
        "Brent−WTI spot differential",
        ["brent_spot", "wti_spot"],
        "Brent Europe spot − WTI Cushing spot",
        lambda f: f.iloc[:, 0] - f.iloc[:, 1],
    )
    return output


# Canonical listed-contract series (final daily settlements, actual legs per date). They are
# published beside, never concatenated with, the archival EIA rolling ranks above.
CONTRACT_SERIES = (
    "cl1_cl2",
    "cl1_cl3",
    "cl1_cl4",
    "cl1_cl6",
    "cl1_cl12",
    "ho1_ho2",
    "rb1_rb2",
    "bz1_bz2",
    "bz_wti",
    "ho1_crack",
    "rb1_crack",
)
CONTRACT_FRONTS = ("CL", "MCL", "HO", "RB", "BZ")
CONTRACT_NOTE = (
    "Listed-contract final daily settlements from the primary contract source. Each point keeps its "
    "actual contracts; roll marks a leg change. Levels across a roll are not returns."
)


def contract_series(contracts, as_of):
    """(id, metadata, values, legs per date) for the canonical front levels and contract spreads."""
    output = []
    spreads = {s["id"]: s for s in contracts["spreads"]}
    for key in CONTRACT_SERIES:
        spread = spreads[key]
        output.append(
            (
                f"contract_{key}",
                dict(
                    name=f"{spread['name']} (listed contracts)",
                    unit=spread["unit"],
                    formula=spread["name"],
                    category=spread["category"],
                ),
                [
                    (p["date"], p["value"], p["legs"], p["roll"])
                    for p in spread["history"]
                ],
            )
        )
    for product in CONTRACT_FRONTS:
        history = contracts["frontHistory"].get(product, [])
        output.append(
            (
                f"contract_{product.lower()}1",
                dict(
                    name=f"{product}1 front contract settlement",
                    unit=PRODUCTS[product][2],
                    formula=f"{product} rank-1 listed contract on each date",
                    category="level",
                ),
                [
                    (p["date"], p["value"], [p["contractId"]], p["roll"])
                    for p in history
                ],
            )
        )
    return output


BAR_SERIES = "contract_cl1_cl2_bars"
# M1 − Mn bar-close spreads per product: contract_cl1_cl2_bars, ..., contract_bz1_bz12_bars (the Market Structure
# calendar-spread chart; contract_cl1_cl2_bars is also the Market Pulse WTI structure chart).
BAR_SPREADS = [(product, far) for product in ("CL", "BZ") for far in (2, 6, 12)]
BAR_NOTE = (
    "IBKR historical daily bar close (TRADES, full Globex session), not a settlement. {p}1..{p}{n} ranked per CME "
    "session by delivery month among contracts not past their last trade day (pricing/futures_history.py); a "
    "session counts only when the rank is proven and both {p}1 and {p}{n} have a bar. Each point keeps every ranked "
    "contract and last trade day; roll marks a front change. Kept apart from the listed settlement and EIA archival "
    "series; levels across a roll are not returns."
)


def bar_series_id(product, far):
    p = product.lower()
    return f"contract_{p}1_{p}{far}_bars"


def bar_spread(root, product="CL", far=2):
    """(points, reason) of the <product>1 − <product><far> bar-close history from ibkr.duckdb (futures_daily_bars),
    read-only; ([], reason) without it (a missing database is never created)."""
    import duckdb
    from backend.markets.options.store import default_path, read_existing
    from backend.markets.options.storage_map import IBKR
    from backend.markets.pricing.futures_history import published_spread
    from backend.markets.pricing.ibkr_futures import ibkr_source

    source, _ = ibkr_source(root)
    spec = ((source or {}).get("products") or {}).get(product)
    if not spec:
        return [], f"No IBKR {product} source or options database"
    # default_path(root) is the legacy locator of the root's storage databases (options/store.py).
    with read_existing(default_path(root), IBKR) as db:
        if db is None:
            return [], f"No IBKR {product} source or options database"
        try:
            return published_spread(db, product, spec, far=far), None
        except duckdb.Error as exc:
            return [], f"Futures bar history unreadable: {exc}"


def analytics(values):
    values = values.sort_index()
    valid = values.dropna()
    if valid.empty:
        return [], []
    # Trailing calendar window including current observation; no future data.
    percentile = (
        valid.rolling("1826D", min_periods=252).rank(pct=True).reindex(values.index)
        * 100
    )
    points = [
        dict(
            date=d.strftime("%Y-%m-%d"),
            value=None if pd.isna(v) else float(v),
            percentile5y=None
            if pd.isna(percentile.loc[d])
            else float(percentile.loc[d]),
        )
        for d, v in values.items()
    ]
    seasons = []
    for month, group in valid.groupby(valid.index.month):
        seasons.append(
            dict(
                date=f"{month:02d}",
                value=float(group.mean()),
                p10=float(group.quantile(0.1)),
                p90=float(group.quantile(0.9)),
                count=len(group),
            )
        )
    return points, seasons


def prepare(root, config, failures=(), as_of=None, collection_mode="polled"):
    root = Path(root)
    as_of = as_of or date.today()
    prices, metadata = {}, {}
    for name, cfg in config.items():
        key = name.removeprefix("pricing_")
        path = root / "data/clean/eia" / f"{name}.csv"
        if data_exists(
            path
        ):  # a clean dataset in DuckDB (the CSV on disk is only an export)
            frame = read_dataset_csv(path)
            validate_frame(frame, cfg, name, as_of=as_of)
            index = pd.DatetimeIndex(pd.to_datetime(frame["period"], errors="raise"))
            values = pd.Series(
                pd.to_numeric(frame["value"], errors="raise").to_numpy(), index=index
            ).sort_index()
            # Preserve all heating-oil history in clean input; ULSD analytics only use
            # delivery months >= May 2013, when the specification changed.
            if cfg.get("product") == "ulsd":
                values = values[
                    [delivery_month(d, cfg["rank"]) >= "2013-05" for d in values.index]
                ]
            prices[key] = values
        metadata[key] = dict(
            name=cfg["description"],
            unit=PRICE_UNITS[cfg["expected_unit"]],
            source="EIA",
            sourceCode=cfg["series_id"],
            sourceUrl=cfg["source_url"],
            archival=cfg.get("archival", False),
            rank=cfg.get("rank"),
            product=cfg.get("product"),
        )

    combined = {
        key: (prices.get(key, pd.Series(dtype=float, index=pd.DatetimeIndex([]))), meta)
        for key, meta in metadata.items()
    }
    combined.update(calculate(prices))
    directory = root / "data/derived/pricing"
    entries = []

    def publish(payload, prefix):
        content = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        digest = hashlib.sha256(content).hexdigest()
        filename = f"{prefix}-{digest}.json"
        target = directory / filename
        if not (
            target.exists() and target.stat().st_size == len(content)
        ):  # content addressed: present = identical
            atomic_write_bytes(target, content)
        return dict(file=filename, sha256=digest)

    spread_history = {}
    for key, (values, meta) in combined.items():
        points, seasonality = analytics(values)
        latest = next(
            (point["date"] for point in reversed(points) if point["value"] is not None),
            None,
        )
        if key.startswith("wti_m1_m"):
            for point in points:
                v = point["value"]
                point["regime"] = (
                    None
                    if v is None
                    else "flat"
                    if abs(v) < 1e-9
                    else "backwardation"
                    if v > 0
                    else "contango"
                )
        status = (
            "unavailable"
            if not latest
            else "archival"
            if meta["archival"]
            else "current"
            if (as_of - date.fromisoformat(latest)).days <= 10
            else "stale"
        )
        payload = dict(
            id=key,
            **meta,
            status=status,
            latestDate=latest,
            points=points,
            seasonality=seasonality,
        )
        entries.append(
            {k: v for k, v in payload.items() if k not in ("points", "seasonality")}
            | publish(payload, key)
        )
        if "legs" in meta:
            spread_history[key] = values
    atomic_write_csv(
        pd.DataFrame(spread_history).rename_axis("period").reset_index(),
        directory / "spreads.csv",
    )
    curve_entries = {}
    for product in ("wti", "rbob", "ulsd"):
        legs = [f"{product}_m{rank}" for rank in range(1, 5)]
        frame = pd.concat(
            [
                prices.get(
                    leg, pd.Series(dtype=float, index=pd.DatetimeIndex([]))
                ).rename(leg)
                for leg in legs
            ],
            axis=1,
        )
        curves = []
        for period, row in frame.dropna(how="all").sort_index().iterrows():
            curves.append(
                dict(
                    date=period.strftime("%Y-%m-%d"),
                    contracts=[
                        dict(
                            rank=rank,
                            value=None if pd.isna(row[leg]) else float(row[leg]),
                            deliveryMonth=delivery_month(period, rank)
                            if product != "wti"
                            else None,
                            identityQuality="definition_inferred"
                            if product != "wti"
                            else "rank_only",
                            contractSymbol=None,
                            rolloverDate=None,
                            sourceCode=metadata[leg]["sourceCode"],
                        )
                        for rank, leg in enumerate(legs, 1)
                    ],
                )
            )
        curve_entries[product] = publish(
            dict(
                product=product,
                status="archival" if curves else "unavailable",
                unit="USD/barrel" if product == "wti" else "USD/gallon",
                curves=curves,
            ),
            f"curve_{product}",
        )
    try:  # M+0..M+36 forward curves from the stored daily bars (pricing/forward_curve.py)
        from backend.markets.pricing.forward_curve import build as forward_curve

        curve_entries["forward"] = publish(forward_curve(root), "forward_curve")
    except (
        Exception
    ) as exc:  # the curve is an addition; it never blocks the pricing catalog
        curve_entries["forward"] = publish(
            dict(version=1, products={}, reason=f"{type(exc).__name__}: {exc}"),
            "forward_curve",
        )
    contracts = prepare_dashboard(root)
    curve_entries["contracts"] = publish(contracts, "contract_dashboard")
    # Diesel crack section: spot, settlement and bar-close variants, each with its own legs and statistics.
    # Like the forward curve, an addition that never blocks the pricing catalog.
    try:
        crack = diesel_crack.build(
            root,
            prices,
            contracts,
            as_of,
            codes={k: m["sourceCode"] for k, m in metadata.items()},
        )
    except Exception as exc:
        reason = f"Diesel crack build failed: {type(exc).__name__}: {exc}"
        crack = dict(
            id="diesel_crack",
            unit="USD/barrel",
            asOf=as_of.isoformat() if as_of else None,
            primary="spot_brent",
            formula="",
            notes=dict(stats="", changes="", seasonal="", gross=""),
            variants=[],
            unavailable=[dict(dataset="diesel_crack", reason=reason, options="")],
            reason=reason,
        )
    curve_entries["diesel_crack"] = publish(crack, "diesel_crack")
    history_rows = []
    for key, meta, observations in contract_series(contracts, as_of):
        observations = sorted(observations, key=lambda row: row[0])
        index = (
            pd.DatetimeIndex(pd.to_datetime([d for d, *_ in observations]))
            if observations
            else pd.DatetimeIndex([])
        )
        values = pd.Series([v for _, v, *_ in observations], index=index, dtype=float)
        points, seasonality = analytics(values)
        for point, (_, _, legs, roll) in zip(points, observations):
            point.update(legs=legs, roll=roll)
        latest = next(
            (point["date"] for point in reversed(points) if point["value"] is not None),
            None,
        )
        status = (
            "unavailable"
            if not latest
            else "current"
            if (as_of - date.fromisoformat(latest)).days <= 10
            else "stale"
        )
        payload = dict(
            id=key,
            **meta,
            source=contracts["source"] or "Unavailable",
            basis="listed_contract",
            archival=False,
            status=status,
            latestDate=latest,
            note=CONTRACT_NOTE,
            points=points,
            seasonality=seasonality,
        )
        entries.append(
            {k: v for k, v in payload.items() if k not in ("points", "seasonality")}
            | publish(payload, key)
        )
    for product, far in BAR_SPREADS:
        key, name = bar_series_id(product, far), f"{product}1 − {product}{far}"
        bars, bar_reason = bar_spread(root, product, far)
        bars = sorted(bars, key=lambda row: row["date"])
        index = (
            pd.DatetimeIndex(pd.to_datetime([p["date"] for p in bars]))
            if bars
            else pd.DatetimeIndex([])
        )
        points, seasonality = analytics(
            pd.Series([p["value"] for p in bars], index=index, dtype=float)
        )
        for point, bar in zip(points, bars):
            point.update({k: v for k, v in bar.items() if k not in ("date", "value")})
        latest = next(
            (point["date"] for point in reversed(points) if point["value"] is not None),
            None,
        )
        status = (
            "unavailable"
            if not latest
            else "current"
            if (as_of - date.fromisoformat(latest)).days <= 10
            else "stale"
        )
        if not latest and not bar_reason:
            bar_reason = (
                f"No proven session with bars for both {product}1 and {product}{far} yet: the daily-bar job has not "
                f"collected that contract depth for {product}"
            )
        payload = dict(
            id=key,
            name=f"{name} (IBKR historical daily bar close)",
            unit="USD/barrel",
            formula=name,
            category="calendar",
            product=product,
            ranks=far,
            source="IBKR historical daily bars",
            basis="historical_bar",
            archival=False,
            status=status,
            latestDate=latest,
            firstDate=points[0]["date"] if points else None,
            sessions=sum(1 for p in points if p["value"] is not None),
            note=BAR_NOTE.format(p=product, n=far),
            reason=bar_reason,
            points=points,
            seasonality=seasonality,
        )
        entries.append(
            {k: v for k, v in payload.items() if k not in ("points", "seasonality")}
            | publish(payload, key)
        )
    for snapshot in contracts["snapshots"]:
        if snapshot["price_type"] == "settlement":
            for product in sorted({r["product"] for r in snapshot["contracts"]}):
                for rank, row in enumerate(
                    sorted(
                        (r for r in snapshot["contracts"] if r["product"] == product),
                        key=lambda r: r["delivery_month"],
                    ),
                    1,
                ):
                    history_rows.append(
                        dict(
                            date=snapshot["trading_date"],
                            product=product,
                            rank=rank,
                            contract_id=row["contract_id"],
                            delivery_month=row["delivery_month"],
                            expiration_date=row["expiration_date"],
                            settlement=row["price"],
                        )
                    )
    # Canonical dated-contract settlement history for downstream analytics (RV, models).
    atomic_write_csv(
        pd.DataFrame(
            history_rows,
            columns=[
                "date",
                "product",
                "rank",
                "contract_id",
                "delivery_month",
                "expiration_date",
                "settlement",
            ],
        ),
        directory / "contract_history.csv",
    )
    live = dict(
        status=contracts["status"],
        source=contracts["source"],
        latest=(contracts["latest"] or {}).get("observed_at"),
        priceType=(contracts["latest"] or {}).get("price_type"),
        reason=contracts["limitation"],
    )
    catalog = dict(
        generatedAt=utc_now(),
        asOf=as_of.isoformat(),
        contractPrices=dict(status=contracts["status"], source=contracts["source"]),
        liveCurves=live,
        archivalCutoff=ARCHIVE_END,
        identityNote=IDENTITY_NOTE,
        assumptions=ASSUMPTIONS,
        percentileNote="Trailing 1826 calendar days, including current value; average tie rank, minimum 252 observations.",
        seasonalityNote="Full available history by calendar month; p10/p90 and sample counts. Descriptive, not point-in-time.",
        unavailable=[
            "NY Harbor jet spot: no verified EIA daily series; jet differential unavailable."
        ],
        collectionMode=collection_mode,
        failures=list(failures),
        series=entries,
        curves=curve_entries,
    )
    atomic_write_json(catalog, directory / "index.json")
    return catalog

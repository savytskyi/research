"""Diesel crack spread section (``/pricing`` → Diesel crack spread), published by pricing/build.py as the
content-addressed curve ``diesel_crack``.

Every variant is one product leg against one crude leg, in USD/barrel: ``42 × diesel (USD/gallon) − crude (USD/bbl)``.
Variants are never joined to each other: spot assessments, futures settlements and futures bar closes have different
timestamps and contracts, so each keeps its own history, statistics and freshness.

Variants (``VARIANTS``):
  spot_brent      EIA NY Harbor ULSD spot vs EIA Brent spot (FOB Europe). Same observation date, but different
                  markets and assessment windows (NY Harbor product vs North Sea crude); the physical NYH-diesel-vs-
                  Brent definition, not a same-timestamp tradable spread.
  spot_wti        EIA NY Harbor ULSD spot vs EIA WTI Cushing spot. Both US assessments; location basis remains.
  fut_brent_month NYMEX HO vs NYMEX BZ (Brent last-day financial) for the SAME delivery month, final daily settlements
                  from the canonical contract source. Earliest month priced in both (normally HO2 vs BZ1).
  fut_brent_front NYMEX HO1 vs BZ1 front ranks, settlements: the screen convention, but the legs are different delivery
                  months (HO Dec vs Brent Jan for most of a month).
  fut_wti_month   NYMEX HO vs CL, same delivery month, settlements.
  bar_brent_month HO vs BZ same delivery month from IBKR historical daily bar closes (last trade, full Globex session),
                  ranks proven by pricing.futures_history.continuous. Not settlements; kept apart from them.

Futures variants are labelled as futures proxies: NYMEX HO is NY Harbor ULSD for delivery over a month, not the prompt
physical NYH barge assessment. Missing legs are never filled; a date needs both legs from the same source and basis.
"""

import calendar
from datetime import date, timedelta

import duckdb
import pandas as pd

from backend.common.stats import in_sample_rank_percentile as percentile_rank

GALLONS_PER_BARREL = 42
TO_BARREL = {"USD/barrel": 1.0, "USD/gallon": float(GALLONS_PER_BARREL)}
MONTH_CODES = "FGHJKMNQUVXZ"
TRAILING_DAYS = 1826
MIN_TRAILING = 252
CHANGE_TOLERANCE_DAYS = (
    4  # a 1W/1M baseline must lie within this many calendar days before its target date
)
FRESH_DAYS = 10
SEASON_YEARS = 5
MIN_SEASON_YEARS = 3
NORMAL_WINDOW = ("2015-01-01", "2019-12-31")

SPOT_SOURCE = "EIA daily spot prices (petroleum/pri/spt)"
SETTLEMENT_SOURCE = "Listed-contract final daily settlements (primary contract source)"
BAR_SOURCE = "IBKR historical daily bars (TRADES, full Globex session)"

VARIANTS = [
    dict(
        id="spot_brent",
        name="NY Harbor ULSD spot − Brent spot",
        benchmark="Brent",
        basis="spot",
        timing="differently_timed",
        primary=True,
        product="nyh_diesel",
        crude="brent_spot",
        productLabel="NY Harbor ULSD spot (EIA EER_EPD2DXL0_PF4_Y35NY_DPG)",
        crudeLabel="Brent spot FOB Europe (EIA RBRTE)",
        description="The physical New York Harbor diesel crack versus Brent. Both legs are same-date daily spot "
        "assessments published by EIA, but they come from different markets and assessment windows (NY "
        "Harbor barge diesel vs North Sea crude), so it is not a same-timestamp tradable spread.",
    ),
    dict(
        id="spot_wti",
        name="NY Harbor ULSD spot − WTI Cushing spot",
        benchmark="WTI",
        basis="spot",
        timing="same_date_spot",
        primary=False,
        product="nyh_diesel",
        crude="wti_spot",
        productLabel="NY Harbor ULSD spot (EIA EER_EPD2DXL0_PF4_Y35NY_DPG)",
        crudeLabel="WTI Cushing spot (EIA RWTC)",
        description="Same-date US spot assessments. Includes the Cushing-to-New York location basis.",
    ),
    dict(
        id="fut_brent_month",
        name="HO × 42 − BZ, same delivery month (futures proxy)",
        benchmark="Brent",
        basis="futures_settlement",
        timing="same_month_futures",
        primary=False,
        product="HO",
        crude="BZ",
        rule="same_month",
        productLabel="NYMEX HO (NY Harbor ULSD futures)",
        crudeLabel="NYMEX BZ (Brent last-day financial futures)",
        description="Futures proxy, not the physical NYH diesel crack. Final daily settlements of the same session "
        "and the same contract month (normally HO2 against BZ1, because Brent expires a month earlier). "
        "Same contract month is not the same expiry: HO delivers in that month, Brent expires two months "
        "before it.",
    ),
    dict(
        id="fut_brent_front",
        name="HO1 × 42 − BZ1, front ranks (futures proxy)",
        benchmark="Brent",
        basis="futures_settlement",
        timing="mixed_months_futures",
        primary=False,
        product="HO",
        crude="BZ",
        rule="front",
        productLabel="NYMEX HO front contract",
        crudeLabel="NYMEX BZ front contract",
        description="Futures proxy as commonly quoted on screens: front HO against front Brent. Same session, but the "
        "legs are usually different delivery months (e.g. HO December vs Brent January), so the level "
        "carries one month of curve structure.",
    ),
    dict(
        id="fut_wti_month",
        name="HO × 42 − CL, same delivery month (futures proxy)",
        benchmark="WTI",
        basis="futures_settlement",
        timing="same_month_futures",
        primary=False,
        product="HO",
        crude="CL",
        rule="same_month",
        productLabel="NYMEX HO (NY Harbor ULSD futures)",
        crudeLabel="NYMEX CL (WTI futures)",
        description="Futures proxy: final daily settlements of the same session and delivery month.",
    ),
    dict(
        id="bar_brent_month",
        name="HO × 42 − BZ, same delivery month (bar close)",
        benchmark="Brent",
        basis="futures_bar",
        timing="same_month_futures",
        primary=False,
        product="HO",
        crude="BZ",
        rule="same_month",
        productLabel="NYMEX HO daily bar close",
        crudeLabel="NYMEX BZ daily bar close",
        description="Futures proxy from IBKR historical daily bar closes (last trade of the full Globex session), "
        "not settlements; kept apart from the settlement series. Ranks are proven from the stored contract "
        "calendar; sessions without a proven rank or a bar for either leg stay empty.",
    ),
]

TIMING_NOTES = {
    "differently_timed": "Spot vs spot on the same date, different markets and assessment windows.",
    "same_date_spot": "Spot vs spot on the same date (US assessments).",
    "same_month_futures": "Futures, same session, same delivery month.",
    "mixed_months_futures": "Futures, same session, front ranks: delivery months usually differ.",
}

UNAVAILABLE = [
    dict(
        dataset="ICE Brent futures settlements (B)",
        reason="Not collected; ICE price data needs an ICE licence. NYMEX "
        "BZ (cash-settled on ICE Brent) is the collected stand-in.",
        options="ICE Report Center end-of-day "
        "subscription; IBKR ICE Futures Europe market-data permission; licensed vendor (Bloomberg, LSEG, Barchart).",
    ),
    dict(
        dataset="Assessed physical NYH ULSD and Dated Brent (Argus/Platts)",
        reason="Licensed price reporting agency "
        "data; not available here. EIA spot (sourced from LSEG) is the free proxy used for the spot variant.",
        options="Argus or S&P Global Platts subscription; Bloomberg/LSEG terminals.",
    ),
    dict(
        dataset="HO/BZ futures history beyond about two years",
        reason="Contract settlements are retained only since "
        "the IBKR futures job started (Oct 2026). The expired-contract bar backfill for HO and BZ is enabled "
        "(config/contract_prices.json history.budgeted_backfill) and fills about two years of IBKR bars a few "
        "contracts per run, newest first, from the budget the daily collection leaves; IBKR lists no older expired "
        "contracts, so 5-year futures statistics stay unavailable. EIA archival HO ranks end 2024-04-05 and have no "
        "Brent leg.",
        options="CME DataMine settlement history (licensed) for 5+ years.",
    ),
]


# Units and matching -------------------------------------------------------------------------------------------
def to_usd_per_barrel(value, unit):
    """USD/gallon × 42 or USD/barrel unchanged. Unknown units raise; None stays None."""
    if unit not in TO_BARREL:
        raise ValueError(f"Unsupported price unit: {unit}")
    return None if value is None else float(value) * TO_BARREL[unit]


def crack(product_usd_gallon, crude_usd_barrel):
    """42 × product (USD/gal) − crude (USD/bbl), USD/bbl; None if a leg is missing."""
    if product_usd_gallon is None or crude_usd_barrel is None:
        return None
    return to_usd_per_barrel(product_usd_gallon, "USD/gallon") - float(crude_usd_barrel)


def delivery_month_from_code(contract_id):
    """'HOF27' → '2027-01'. Dashboard contract ids end in month code + two-digit year."""
    code, year = contract_id[-3], contract_id[-2:]
    if code not in MONTH_CODES or not year.isdigit():
        raise ValueError(f"Unrecognized contract id: {contract_id}")
    return f"20{year}-{MONTH_CODES.index(code) + 1:02d}"


def match_legs(product_rows, crude_rows, rule):
    """(product row, crude row, reason). Rows are dicts with delivery_month and price, any order.

    same_month: the earliest delivery month priced in BOTH products (never a nearer month of one against a farther
    month of the other). front: the first listed row of each product by delivery month, priced or not (an expired
    front slot that has no price makes the point unavailable rather than promoting rank 2)."""
    products = sorted(product_rows, key=lambda r: r["delivery_month"])
    crudes = sorted(crude_rows, key=lambda r: r["delivery_month"])
    if rule == "front":
        if not products or not crudes:
            return None, None, "Front contract missing"
        p, c = products[0], crudes[0]
        if p.get("price") is None or c.get("price") is None:
            return p, c, "Front contract unpriced"
        return p, c, None
    if rule != "same_month":
        raise ValueError(f"Unknown matching rule: {rule}")
    priced = {r["delivery_month"]: r for r in crudes if r.get("price") is not None}
    for p in products:
        if p.get("price") is not None and p["delivery_month"] in priced:
            return p, priced[p["delivery_month"]], None
    return None, None, "No delivery month priced in both contracts"


# Point builders ----------------------------------------------------------------------------------------------
def leg(code, delivery_month, price, unit, observed):
    return dict(
        code=code,
        deliveryMonth=delivery_month,
        price=price,
        unit=unit,
        priceBbl=to_usd_per_barrel(price, unit),
        observed=observed,
    )


def spot_points(product, crude, product_code, crude_code):
    """Same-date inner join of two daily spot series (DatetimeIndex → value). No filling across dates."""
    frame = (
        pd.concat([product.rename("p"), crude.rename("c")], axis=1)
        .dropna()
        .sort_index()
    )
    points = []
    for day, row in frame.iterrows():
        d = day.strftime("%Y-%m-%d")
        points.append(
            dict(
                date=d,
                value=crack(row["p"], row["c"]),
                product=leg(product_code, None, float(row["p"]), "USD/gallon", d),
                crude=leg(crude_code, None, float(row["c"]), "USD/barrel", d),
                roll=False,
            )
        )
    return points


def settlement_points(snapshots, product, crude, rule, skew=60):
    """One point per final settlement session; legs matched by ``rule`` and checked with the contract module's
    synchronization rule (same price field, timestamps within ``skew``)."""
    from backend.markets.pricing.contracts import product_rows, synchronized

    points, previous = [], None
    for snapshot in sorted(
        (s for s in snapshots if s.get("price_type") == "settlement"),
        key=lambda s: s["trading_date"],
    ):
        p, c, reason = match_legs(
            product_rows(snapshot, product), product_rows(snapshot, crude), rule
        )
        if reason is None:
            reason = synchronized([p, c], snapshot, skew)
        if reason is None and (not p.get("price_at") or not c.get("price_at")):
            reason = "Missing settlement timestamp"
        if reason:
            points.append(
                dict(
                    date=snapshot["trading_date"], value=None, reason=reason, roll=False
                )
            )
            continue
        legs = (p["contract_id"], c["contract_id"])
        points.append(
            dict(
                date=snapshot["trading_date"],
                value=crack(p["price"], c["price"]),
                product=leg(
                    p["contract_id"],
                    p["delivery_month"],
                    p["price"],
                    "USD/gallon",
                    p["price_at"],
                ),
                crude=leg(
                    c["contract_id"],
                    c["delivery_month"],
                    c["price"],
                    "USD/barrel",
                    c["price_at"],
                ),
                sameMonth=p["delivery_month"] == c["delivery_month"],
                quality=p.get("quality"),
                roll=previous is not None and previous != legs,
            )
        )
        previous = legs
    return points


def bar_points(product_span, crude_span, rule):
    """Session points from two ``futures_history.continuous`` results; only sessions proven for both products."""

    def rows(span):
        out = {}
        for r in span["rows"]:
            if r["prices"]:
                out[r["session_date"]] = [
                    dict(
                        contract_id=cid,
                        delivery_month=delivery_month_from_code(cid),
                        price=price,
                    )
                    for cid, price in zip(r["contracts"], r["prices"])
                ]
        return out

    products, crudes = rows(product_span), rows(crude_span)
    points, previous = [], None
    for session in sorted(set(products) & set(crudes)):
        p, c, reason = match_legs(products[session], crudes[session], rule)
        if reason:
            points.append(dict(date=session, value=None, reason=reason, roll=False))
            continue
        legs = (p["contract_id"], c["contract_id"])
        points.append(
            dict(
                date=session,
                value=crack(p["price"], c["price"]),
                product=leg(
                    p["contract_id"],
                    p["delivery_month"],
                    p["price"],
                    "USD/gallon",
                    session,
                ),
                crude=leg(
                    c["contract_id"],
                    c["delivery_month"],
                    c["price"],
                    "USD/barrel",
                    session,
                ),
                sameMonth=p["delivery_month"] == c["delivery_month"],
                roll=previous is not None and previous != legs,
            )
        )
        previous = legs
    return points


# Statistics --------------------------------------------------------------------------------------------------
def month_back(day):
    year, month = (day.year, day.month - 1) if day.month > 1 else (day.year - 1, 12)
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def change(points, latest, target, label):
    """Change from the newest valid point on or before ``target`` (within the tolerance) to ``latest``, with the
    product and crude components so a move can be attributed (Δcrack = Δ(42 × product) − Δcrude)."""
    candidates = [
        p
        for p in points
        if p["value"] is not None and date.fromisoformat(p["date"]) <= target
    ]
    base = candidates[-1] if candidates else None
    if (
        base is None
        or (target - date.fromisoformat(base["date"])).days > CHANGE_TOLERANCE_DAYS
    ):
        return dict(
            label=label,
            targetDate=target.isoformat(),
            baselineDate=None,
            value=None,
            product=None,
            crude=None,
            roll=False,
            reason="No observation within 4 calendar days of the target date",
        )
    same = (base["product"]["code"], base["crude"]["code"]) == (
        latest["product"]["code"],
        latest["crude"]["code"],
    )
    return dict(
        label=label,
        targetDate=target.isoformat(),
        baselineDate=base["date"],
        value=latest["value"] - base["value"],
        product=latest["product"]["priceBbl"] - base["product"]["priceBbl"],
        crude=latest["crude"]["priceBbl"] - base["crude"]["priceBbl"],
        roll=not same,
        reason=None if same else "Contracts differ between baseline and latest (roll)",
    )


def trailing(points, latest_day):
    start = latest_day - timedelta(days=TRAILING_DAYS)
    return [
        p["value"]
        for p in points
        if p["value"] is not None
        and start < date.fromisoformat(p["date"]) <= latest_day
    ]


def summarize(points):
    """Current value, 1W/1M changes, trailing-5Y median/percentile/deviation, pre-2020 reference median."""
    valid = [p for p in points if p["value"] is not None]
    if not valid:
        return dict(latest=None, sampleCount5y=0, reason="No observations")
    latest = valid[-1]
    day = date.fromisoformat(latest["date"])
    sample = trailing(points, day)
    out = dict(
        latest=latest,
        latestDate=latest["date"],
        firstDate=valid[0]["date"],
        observations=len(valid),
        changes=[
            change(valid, latest, day - timedelta(days=7), "1W"),
            change(valid, latest, month_back(day), "1M"),
        ],
        sampleCount5y=len(sample),
    )
    if len(sample) >= MIN_TRAILING:
        series = pd.Series(sample, dtype=float)
        median, mean, std = (
            float(series.median()),
            float(series.mean()),
            float(series.std()),
        )
        out.update(
            median5y=median,
            mean5y=mean,
            p10_5y=float(series.quantile(0.1)),
            p90_5y=float(series.quantile(0.9)),
            min5y=float(series.min()),
            max5y=float(series.max()),
            percentile5y=percentile_rank(latest["value"], sample),
            deviation5y=latest["value"] - median,
            ratioToMedian5y=latest["value"] / median if median > 0 else None,
            zscore5y=(latest["value"] - mean) / std if std > 0 else None,
        )
    else:
        out["reason5y"] = (
            f"{len(sample)} observations in the trailing 5 years; {MIN_TRAILING} required"
        )
    normal = [
        p["value"] for p in valid if NORMAL_WINDOW[0] <= p["date"] <= NORMAL_WINDOW[1]
    ]
    if len(normal) >= MIN_TRAILING:
        median = float(pd.Series(normal).median())
        out.update(
            normalMedian=median,
            normalWindow=list(NORMAL_WINDOW),
            normalCount=len(normal),
            ratioToNormal=latest["value"] / median if median > 0 else None,
        )
    return out


def week_of_year(day):
    """Week 1..52 by day of year (days 358+ fold into week 52), so every year has the same 52 buckets."""
    return min((day.timetuple().tm_yday - 1) // 7 + 1, 52)


def seasonal(points):
    """Week-of-year profile: per year weekly means; range/median over the SEASON_YEARS complete calendar years before
    the latest year (a week needs MIN_SEASON_YEARS years), plus the latest and previous year's weekly means."""
    valid = [p for p in points if p["value"] is not None]
    if not valid:
        return dict(rows=[], years=[], reason="No observations")
    weekly = {}
    for p in valid:
        day = date.fromisoformat(p["date"])
        weekly.setdefault((day.year, week_of_year(day)), []).append(p["value"])
    means = {key: sum(v) / len(v) for key, v in weekly.items()}
    current_year = date.fromisoformat(valid[-1]["date"]).year
    years = list(range(current_year - SEASON_YEARS, current_year))
    present = sorted({y for y, _ in means if y in years})
    rows = []
    for week in range(1, 53):
        values = [means[(y, week)] for y in years if (y, week) in means]
        enough = len(values) >= MIN_SEASON_YEARS
        rows.append(
            dict(
                week=week,
                min=min(values) if enough else None,
                max=max(values) if enough else None,
                median=float(pd.Series(values).median()) if enough else None,
                mean=sum(values) / len(values) if enough else None,
                years=len(values),
                current=means.get((current_year, week)),
                previous=means.get((current_year - 1, week)),
            )
        )
    out = dict(
        rows=rows,
        years=present,
        currentYear=current_year,
        previousYear=current_year - 1,
        reason=None
        if len(present) >= MIN_SEASON_YEARS
        else f"{len(present)} of the {SEASON_YEARS} prior calendar years have data; {MIN_SEASON_YEARS} required",
    )
    latest_week = week_of_year(date.fromisoformat(valid[-1]["date"]))
    row = rows[latest_week - 1]
    if row["median"] is not None:
        value = valid[-1]["value"]
        out["position"] = dict(
            week=latest_week,
            value=value,
            median=row["median"],
            min=row["min"],
            max=row["max"],
            deviation=value - row["median"],
            band="above"
            if value > row["max"]
            else "below"
            if value < row["min"]
            else "within",
        )
    return out


# Assembly ----------------------------------------------------------------------------------------------------
def bar_spans(root):
    """{product: continuous span} for HO/BZ/CL from ibkr.duckdb read-only (never created), or ({}, reason)."""
    from backend.markets.options.store import default_path, read_existing
    from backend.markets.options.storage_map import IBKR
    from backend.markets.pricing.futures_history import continuous
    from backend.markets.pricing.ibkr_futures import ibkr_source

    source, _ = ibkr_source(root)
    products = (source or {}).get("products") or {}
    if not all(p in products for p in ("HO", "BZ")):
        return {}, "No IBKR HO/BZ source or options database"
    # default_path(root) is the root's legacy locator of its storage databases (options/store.py).
    with read_existing(default_path(root), IBKR) as db:
        if db is None:
            return {}, "No IBKR HO/BZ source or options database"
        try:
            return {
                p: continuous(db, p, products[p], ranks=3) for p in ("HO", "BZ")
            }, None
        except duckdb.Error as exc:
            return {}, f"Futures bar history unreadable: {exc}"


def trim(points):
    """Drop sessions before the first valid point (e.g. CL settlements retained before HO/BZ were collected)."""
    first = next((i for i, p in enumerate(points) if p["value"] is not None), None)
    return points[first:] if first is not None else []


def compact(point):
    """Chart row: crack and both legs in USD/bbl; contract ids only for futures (spot legs are fixed series)."""
    out = dict(date=point["date"], value=point["value"])
    if point["value"] is None:
        out["reason"] = point.get("reason")
        return out
    out.update(
        product=round(point["product"]["priceBbl"], 6),
        crude=round(point["crude"]["priceBbl"], 6),
    )
    if point["product"]["deliveryMonth"]:
        out.update(
            legs=[point["product"]["code"], point["crude"]["code"]], roll=point["roll"]
        )
    return out


def status_of(latest_date, as_of):
    if not latest_date:
        return "unavailable"
    return (
        "current"
        if (as_of - date.fromisoformat(latest_date)).days <= FRESH_DAYS
        else "stale"
    )


def prepare(
    prices, contracts, as_of, spans=None, span_reason=None, skew=60, codes=None
):
    """Payload of the Diesel crack section. ``prices``: EIA spot series by key (nyh_diesel, brent_spot, wti_spot);
    ``contracts``: pricing.contracts.prepare_dashboard output; ``spans``: bar spans by product (or None)."""
    codes = codes or {}
    variants = []
    for spec in VARIANTS:
        reason = None
        if spec["basis"] == "spot":
            if spec["product"] in prices and spec["crude"] in prices:
                points = spot_points(
                    prices[spec["product"]],
                    prices[spec["crude"]],
                    codes.get(spec["product"], spec["product"]),
                    codes.get(spec["crude"], spec["crude"]),
                )
            else:
                points, reason = [], "EIA spot series missing"
        elif spec["basis"] == "futures_settlement":
            points = settlement_points(
                (contracts or {}).get("snapshots", []),
                spec["product"],
                spec["crude"],
                spec["rule"],
                skew,
            )
            if not points:
                reason = "No final settlements retained for both products"
        else:
            if spans and spec["product"] in spans and spec["crude"] in spans:
                points = bar_points(
                    spans[spec["product"]], spans[spec["crude"]], spec["rule"]
                )
                reason = (
                    None
                    if any(p["value"] is not None for p in points)
                    else "No session with proven ranks for both products"
                )
            else:
                points, reason = [], span_reason or "Bar history unavailable"
        points = trim(points)
        summary = summarize(points)
        variants.append(
            dict(
                spec,
                unit="USD/barrel",
                timingNote=TIMING_NOTES[spec["timing"]],
                source=SPOT_SOURCE
                if spec["basis"] == "spot"
                else SETTLEMENT_SOURCE
                if spec["basis"] == "futures_settlement"
                else BAR_SOURCE,
                proxy=spec["basis"] != "spot",
                status=status_of(summary.get("latestDate"), as_of),
                latestDate=summary.get("latestDate"),
                reason=reason or summary.get("reason"),
                summary=summary,
                seasonal=seasonal(points),
                points=[compact(p) for p in points],
            )
        )
    return dict(
        id="diesel_crack",
        unit="USD/barrel",
        asOf=as_of.isoformat(),
        primary="spot_brent",
        formula="Crack = 42 × diesel (USD/gallon) − crude (USD/barrel); 42 US gallons per barrel.",
        notes=dict(
            stats="5Y statistics use the trailing 1,826 calendar days up to the latest observation (inclusive), "
            "at least 252 observations. Percentile = average-tie empirical rank. Deviation = latest − "
            "5Y median. The pre-2020 reference is the 2015–2019 median of the same variant.",
            changes="1W/1M compare with the newest valid observation on or before 7 days / one calendar month "
            "earlier (within 4 calendar days). Diesel and crude components are in USD/bbl, so "
            "Δcrack = Δdiesel − Δcrude. A futures change across a contract roll is flagged.",
            seasonal="Weekly means by week of year (days 358+ fold into week 52). Range and median over the five "
            "complete calendar years before the latest year; a week needs 3 years. Descriptive, not "
            "point-in-time.",
            gross="Gross price differential: excludes freight, quality, refining costs and yields. Not a "
            "refinery margin.",
        ),
        unavailable=UNAVAILABLE,
        variants=variants,
    )


def build(root, prices, contracts, as_of, codes=None):
    spans, reason = bar_spans(root)
    skew = 60
    try:
        from backend.markets.pricing.contracts import source_config

        skew = source_config(root).get("max_quote_skew_seconds", 60)
    except (
        OSError,
        ValueError,
        KeyError,
    ):  # pragma: no cover - configuration problems surface in prepare_dashboard already
        pass
    return prepare(
        prices,
        contracts,
        as_of,
        spans=spans,
        span_reason=reason,
        skew=skew,
        codes=codes,
    )

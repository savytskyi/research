"""Market Structure & Spread Intelligence: spread statistics, curve view, interpretation and the confirmation matrix.

Bases (never spliced):
  listed    canonical listed-contract settlements (and the latest live quote) from pricing/contracts.py; each point keeps
            its actual contracts, a leg change is a roll.
  spot      EIA daily spot assessments (pricing/build.py). Not futures, not tradable contracts.
  archival  EIA rolling-rank futures settlements, contract 1-4, ending 2024-04-05. Actual nearby contracts, but EIA
            publishes no contract IDs or roll dates.

No constant-maturity series is constructed. Rank spreads are levels between real contracts; across a roll they
compare different contracts, so a roll is flagged and the roll-safe "same contracts" change is reported beside them.
"""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from backend.markets.instruments import FUTURES, NYMEX_ENERGY_CLOSE
from backend.markets.pricing.contracts import coverage_note, dashboard_freshness

from . import stats

NEW_YORK = ZoneInfo("America/New_York")
# Freshness states a reading may use: 'closed' is the last listed quote before a CME Globex close, inside its grace.
USABLE = ("current", "closed")
BASIS_LABEL = {
    "listed": "Listed futures (IBKR settlements)",
    "spot": "EIA spot assessments",
    "archival": "EIA archival futures ranks",
}
CONSTRUCTION = {
    "listed": "Nearby listed contracts by delivery month (rank 1 = front until its last-trade moment). Final daily settlements; "
    "the newest point may be a live midpoint quote.",
    "spot": "Daily EIA spot price assessments. Not futures contracts; no expiry or roll.",
    "archival": 'EIA "Contract n" daily settlements: the nth nearby NYMEX contract. EIA publishes no contract IDs or roll dates, '
    "so rolls cannot be flagged. Ends 2024-04-05.",
}
CAVEAT = (
    "Spreads and fundamentals are compared as evidence of agreement or divergence, not as proof that one causes the "
    "other. Historical relationships are rank correlations over matched weekly observations; they change across regimes."
)


def ordinal(value):
    n = round(value)
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def settlement_moment(trading_date):
    return (
        datetime.combine(date.fromisoformat(trading_date), NYMEX_ENERGY_CLOSE, NEW_YORK)
        .astimezone(timezone.utc)
        .isoformat()
    )


# Series -------------------------------------------------------------------------------------------------------------
class Series:
    def __init__(
        self,
        spread,
        basis,
        ref,
        *,
        points=(),
        meta=None,
        available=True,
        reason=None,
        current=None,
        observed=None,
    ):
        self.spread, self.basis, self.ref = spread, basis, ref
        self.points, self.meta = list(points), meta or {}
        self.available, self.reason = (
            available and bool(stats.valid(self.points)) or current is not None,
            reason,
        )
        self.current = (
            current  # dict(date, value, legs, price_type, observed_at) or None
        )
        self.observed = observed or {}  # trading date -> observation instant (listed)
        if not self.available and not self.reason:
            self.reason = "No observations"


def coverage_reason(dashboard, product, latest):
    """Why a product is missing from the current curve, from the dashboard's per-product coverage state."""
    curve = next(
        (c for c in (dashboard or {}).get("curves", []) if c["product"] == product),
        None,
    )
    reason = ((curve or {}).get("coverage") or {}).get("reason")
    return (
        reason
        or f"No {product} contracts in the retained IBKR curve ({latest['trading_date']})"
    )


def contract_spread(dashboard, spread_id):
    return next(
        (s for s in (dashboard or {}).get("spreads", []) if s["id"] == spread_id), None
    )


def load_series(pricing, dashboard, spread, item):
    basis, ref = item["basis"], item["ref"]
    kind, _, key = ref.partition(":")
    if kind == "contract":
        entry = contract_spread(dashboard, key)
        if not dashboard or entry is None:
            return Series(
                spread,
                basis,
                ref,
                available=False,
                reason="Contract dashboard unavailable",
            )
        observed = {
            s["trading_date"]: s["observed_at"]
            for s in dashboard.get("snapshots", [])
            if s["price_type"] == "settlement"
        }
        points = [
            dict(
                date=p["date"],
                value=p["value"],
                legs=p["legs"],
                roll=p["roll"],
                reason=p.get("reason"),
            )
            for p in entry["history"]
        ]
        latest = dashboard.get("latest")
        current = None
        legs = [leg["contractId"] if leg else None for leg in entry["legs"]]
        if latest and entry["value"] is not None:
            current = dict(
                date=latest["trading_date"],
                value=entry["value"],
                legs=legs,
                price_type=latest["price_type"],
                observed_at=latest["observed_at"],
                legs_detail=entry["legs"],
                same_delivery=entry.get("sameDeliveryMonth"),
                quality=entry.get("quality"),
                dashboard_status=dashboard.get("status"),
                dashboard=dashboard,
            )
        reason = entry.get("reason") or dashboard.get("limitation")
        retained = {r["product"] for r in (latest or {}).get("contracts", [])}
        absent = [p for p in item.get("products", []) if p not in retained]
        if (
            not absent
            and latest
            and entry["value"] is None
            and any(leg is None for leg in entry["legs"])
        ):
            counts = {
                p: sum(1 for r in latest["contracts"] if r["product"] == p)
                for p in item.get("products", [])
            }
            reason = (
                f"{entry['name']} needs a contract beyond the retained curve "
                f"({', '.join(f'{n} {p}' for p, n in counts.items())} contracts on {latest['trading_date']})"
            )
        if absent and latest:
            reason = "; ".join(coverage_reason(dashboard, p, latest) for p in absent)
        if current and latest["price_type"] != "settlement":
            # A live/delayed quote joins the presentation as the newest point; settlement statistics are unchanged.
            points = [p for p in points if p["date"] != current["date"]] + [
                dict(current, live=True)
            ]
        elif not current:
            last = next((p for p in reversed(points) if p["value"] is not None), None)
            if last:
                current = dict(
                    date=last["date"],
                    value=last["value"],
                    legs=last["legs"],
                    price_type="settlement",
                    observed_at=observed.get(
                        last["date"], settlement_moment(last["date"])
                    ),
                    legs_detail=None,
                    same_delivery=None,
                    note=f"Latest curve: {reason}" if reason else None,
                )
        meta = dict(
            name=entry["name"],
            unit=entry["unit"],
            category=entry["category"],
            source=dashboard.get("source"),
            formula=entry["name"],
        )
        return Series(
            spread,
            basis,
            ref,
            points=points,
            meta=meta,
            current=current,
            observed=observed,
            reason=None if current else reason or "No settled value",
        )
    if kind == "series":
        found = pricing.series(key)
    elif kind == "derived":
        first, _, second = key.partition("-")
        found = pricing.derived_difference(first, second)
    else:
        raise ValueError(f"unknown spread reference {ref}")
    if not found:
        return Series(
            spread,
            basis,
            ref,
            available=False,
            reason=f"{key} is not published in data/derived/pricing",
        )
    meta, points = found
    last = next((p for p in reversed(points) if p["value"] is not None), None)
    current = (
        dict(
            date=last["date"],
            value=last["value"],
            legs=None,
            price_type="archival" if basis == "archival" else "spot",
            observed_at=None,
        )
        if last
        else None
    )
    return Series(
        spread,
        basis,
        ref,
        points=points,
        meta=meta,
        current=current,
        reason=None if current else f"{key} has no observations",
    )


# Spread statistics --------------------------------------------------------------------------------------------------
def freshness(series, today, cfg, now=None):
    """current | closed | stale | unavailable | archival. A live/delayed listed quote is judged at ``now`` by the contract
    dashboard rule (pricing/contracts.py ``dashboard_freshness``); without ``now`` the dashboard's preparation-time
    status is used."""
    if not series.current:
        return dict(status="unavailable", age_days=None, rule=None)
    age = (today - stats.day(series.current["date"])).days
    if series.basis == "archival":
        return dict(
            status="archival",
            age_days=age,
            rule="EIA discontinued these futures rank series after 2024-04-05.",
        )
    if series.current.get("price_type") in ("live", "delayed"):
        dashboard = series.current.get("dashboard")
        status = (
            dashboard_freshness(dashboard, now)
            if now is not None and dashboard
            else "stale"
            if series.current.get("dashboard_status") == "stale"
            else "current"
        )
        rule = (
            "Live or delayed quote; stale once older than its declared delay plus the collector cadence and five "
            "minutes (contract dashboard rule)."
        )
        if status == "closed":
            closed = dashboard["marketClosed"]
            rule += (
                f" CME Globex closed at {closed['closedAt']} while this quote was current: it is the last quote of the "
                f"{series.current['date']} session, not a live price, and turns stale at {closed['until']} unless the "
                "final settlement or a new quote is retained."
            )
        return dict(status=status, age_days=age, rule=rule)
    dashboard = series.current.get("dashboard")
    if series.basis == "listed" and now is not None and dashboard:
        return dict(
            status=dashboard_freshness(dashboard, now),
            age_days=age,
            rule="Uses the settlement freshness cutoff of the contract dashboard.",
        )
    limit = cfg["statistics"]["freshness_days"][series.basis]
    rule = (
        f"Settlements are stale after {limit} calendar days (contract dashboard rule)."
        if series.basis == "listed"
        else f"EIA spot is stale after {limit} calendar days (pricing rule)."
    )
    return dict(status="stale" if age > limit else "current", age_days=age, rule=rule)


def settlement_prices(dashboard):
    """trading date -> {contract_id: settlement} from retained final settlements."""
    out = {}
    for snapshot in (dashboard or {}).get("snapshots", []):
        if snapshot["price_type"] == "settlement":
            out[snapshot["trading_date"]] = {
                r["contract_id"]: r["price"] for r in snapshot["contracts"]
            }
    return out


def fixed_legs_change(series, dashboard, baseline_date):
    """Change of the spread between the contracts currently in its legs (roll-safe: the same tradable spread)."""
    current = series.current
    detail = (current or {}).get("legs_detail")
    if series.basis != "listed" or not current or not detail:
        return None
    if not baseline_date:
        return dict(
            value=None,
            baseline_date=None,
            legs=current["legs"],
            reason="No baseline session",
        )
    prices = settlement_prices(dashboard).get(baseline_date, {})
    return same_legs_change(
        current,
        prices,
        baseline_date,
        [leg["multiplier"] if leg else None for leg in detail],
    )


def same_legs_change(current, prices, baseline_date, multipliers):
    then = []
    for leg, multiplier in zip(current["legs"], multipliers, strict=True):
        price = prices.get(leg) if leg else None
        if price is None:
            return dict(
                value=None,
                baseline_date=baseline_date,
                legs=current["legs"],
                reason=f"{leg or 'leg'} has no settlement on {baseline_date}",
            )
        then.append(price * multiplier)
    return dict(
        value=current["value"] - sum(then),
        baseline_date=baseline_date,
        legs=current["legs"],
        reason=None,
    )


def same_legs_weekly_changes(points, settlements, multipliers, days, tolerance):
    changes = []
    for current, baseline in stats.weekly_pairs(points, days, tolerance):
        result = same_legs_change(
            current,
            settlements.get(baseline["date"], {}),
            baseline["date"],
            multipliers,
        )
        if result["value"] is not None:
            changes.append(result["value"])
    return changes


def lot_value(spread, value, contracts):
    """USD value of one spread lot at this spread level (contract size × quoted unit)."""
    lot = spread.get("lot")
    if not lot or value is None:
        return None
    spec = contracts[lot["product"]]
    if lot["basis"] == "per_barrel_crack":
        # One 42,000-gallon product contract against one 1,000-barrel CL contract: USD/bbl × 1,000 bbl.
        barrels = FUTURES["CL"].multiplier
        return dict(
            usd=value * barrels,
            basis=f"1 {lot['product']} vs 1 CL ({barrels:,} bbl each)",
        )
    out = dict(
        usd=value * spec["size"],
        basis=f"{spec['size']:,} {spec['size_unit']} per {lot['product']} contract",
    )
    if lot["product"] == "CL":
        out["mcl_usd"] = value * contracts["MCL"]["size"]
    return out


def spread_stats(spread, series, reference, dashboard, cfg, today, now=None):
    st = cfg["statistics"]
    out = dict(
        spread=spread["id"],
        basis=series.basis,
        basis_label=BASIS_LABEL[series.basis],
        ref=series.ref,
        construction=CONSTRUCTION[series.basis],
        available=series.available,
        reason=series.reason,
        name=series.meta.get("name"),
        source_code=series.meta.get("sourceCode"),
        source_url=series.meta.get("sourceUrl"),
        unit=spread["unit"],
    )
    out["freshness"] = freshness(series, today, cfg, now)
    if not series.available or not series.current:
        return out
    cur = series.current
    settled = [p for p in series.points if not p.get("live")]
    pts = series.points
    out["current"] = dict(
        value=cur["value"],
        date=cur["date"],
        observed_at=cur.get("observed_at"),
        price_type=cur["price_type"],
        legs=cur.get("legs"),
        same_delivery=cur.get("same_delivery"),
        note=cur.get("note"),
        timestamp_precision="instant" if cur.get("observed_at") else "date",
    )
    out["lot"] = lot_value(spread, cur["value"], cfg["contracts"])
    daily = stats.previous_change(pts, st["daily_gap_days"])
    weekly = stats.calendar_change(pts, st["weekly_days"], st["weekly_tolerance_days"])
    out["changes"] = dict(daily=daily, weekly=weekly)
    if series.basis == "listed":
        out["changes"]["daily_same_contracts"] = fixed_legs_change(
            series, dashboard, daily.get("baseline_date")
        )
        out["changes"]["weekly_same_contracts"] = fixed_legs_change(
            series, dashboard, weekly.get("baseline_date")
        )
    minimum = st["percentile_min"]
    sample = {
        k: stats.window(settled, cur["date"], y)
        for k, y in (("1y", 1), ("5y", 5), ("full", None))
    }
    out["percentiles"] = {
        k: dict(
            value=stats.percentile(cur["value"], v, minimum[k]),
            n=len(v),
            minimum=minimum[k],
        )
        for k, v in sample.items()
    }
    if spread.get("seasonal_reading"):
        season = stats.same_season(settled, cur["date"], 5, st["seasonal_window_days"])
        if len(season) < st["seasonal_min"]:
            season = stats.same_season(
                settled, cur["date"], None, st["seasonal_window_days"]
            )
        out["seasonal_percentile"] = dict(
            value=stats.percentile(cur["value"], season, st["seasonal_min"]),
            n=len(season),
            window_days=st["seasonal_window_days"],
            basis=f"same ±{st['seasonal_window_days']} calendar days in prior years",
        )
    if reference is not None and reference.available and reference.ref != series.ref:
        # The reference's own last five years (it may have ended long before the current observation).
        last = min(
            next(
                p["date"] for p in reversed(reference.points) if p["value"] is not None
            ),
            cur["date"],
        )
        tail = stats.window(reference.points, last, 5)
        out["reference_percentile"] = dict(
            value=stats.percentile(cur["value"], tail, minimum["5y"]),
            n=len(tail),
            ref=reference.ref,
            basis=reference.basis,
            window=f"5y to {last}",
            window_end=last,
            note=f"Current {BASIS_LABEL[series.basis].lower()} value ranked against the five years of "
            f"{BASIS_LABEL[reference.basis].lower()} ({reference.meta.get('name')}) ending {last}. Same construction "
            "(nth nearby contract settlements, same unit), different source and period: a historical reference, not "
            "the current-regime percentile.",
        )
    out["trend"] = stats.trend(
        pts,
        st["trend_observations"],
        st["trend_min_observations"],
        st["trend_max_span_days"],
        st["trend_t"],
    )
    days, tolerance = st["weekly_days"], st["weekly_tolerance_days"]
    if series.basis == "listed":
        detail = cur.get("legs_detail")
        scale = (
            same_legs_weekly_changes(
                settled,
                settlement_prices(dashboard),
                [leg["multiplier"] if leg else None for leg in detail],
                days,
                tolerance,
            )
            if detail
            else []
        )
        change = (out["changes"].get("weekly_same_contracts") or {}).get("value")
        basis = "own history, same contracts across each comparison"
    else:
        scale = stats.weekly_changes(settled, days, tolerance)
        basis = "own history"
        if len(scale) < 26 and reference is not None and reference.available:
            scale = stats.weekly_changes(reference.points, days, tolerance)
            basis = f"reference {reference.ref}"
        change = weekly["value"]
    std = stats.describe(scale)["std"] if len(scale) >= 26 else None
    out["weekly_z"] = dict(
        value=change / std if std and change is not None else None,
        std=std,
        n=len(scale),
        basis=basis,
        reason=(
            f"{len(scale)} historical weekly changes (needs 26)"
            if len(scale) < 26
            else "Historical weekly changes have zero variation"
            if not std
            else "Comparable current weekly change unavailable"
            if change is None
            else None
        ),
    )
    out["best_percentile"] = best_percentile(out, spread.get("seasonal_reading"))
    out["history"] = dict(
        first=next((p["date"] for p in pts if p["value"] is not None), None),
        last=cur["date"],
        observations=len(stats.valid(settled)),
        rolls=sum(1 for p in settled if p.get("roll")),
    )
    return out


def best_percentile(row, seasonal=False):
    """The percentile used for readings: same-season (seasonal spreads), own 5Y, own 1Y, own full history, then the
    labelled archival reference."""
    season = row.get("seasonal_percentile") or {}
    if seasonal and season.get("value") is not None:
        return dict(
            value=season["value"],
            basis="own same-season",
            n=season["n"],
            cross_basis=False,
        )
    p = row.get("percentiles") or {}
    for key, label in (
        ("5y", "own 5Y"),
        ("1y", "own 1Y"),
        ("full", "own full history"),
    ):
        if p.get(key, {}).get("value") is not None:
            return dict(
                value=p[key]["value"], basis=label, n=p[key]["n"], cross_basis=False
            )
    ref = row.get("reference_percentile")
    if ref and ref.get("value") is not None:
        return dict(
            value=ref["value"],
            basis=f"reference: {ref['ref']} ({ref['window']})",
            n=ref["n"],
            cross_basis=True,
        )
    return None


def primary(rows):
    """Reading basis for a spread: current listed, then current spot; archival only describes history."""
    by = {r["basis"]: r for r in rows if r.get("current")}
    for basis in ("listed", "spot"):
        if basis in by and by[basis]["freshness"]["status"] in USABLE:
            return by[basis]
    for basis in ("listed", "spot"):
        if basis in by:
            return by[basis]
    return None


# Curve --------------------------------------------------------------------------------------------------------------
def curve_view(dashboard, cfg, now):
    if not dashboard:
        return dict(
            available=False, reason="Contract dashboard unavailable", products=[]
        )
    latest = dashboard.get("latest")
    snapshots = dashboard.get("snapshots", [])
    settlements = [s for s in snapshots if s["price_type"] == "settlement"]
    # The dashboard's status and coverage are as of its preparation; re-judge them now (the page reads them later).
    status = dashboard_freshness(dashboard, now)
    products = []
    for curve in dashboard["curves"]:
        spec = cfg["contracts"].get(curve["product"])
        state = curve.get("coverage") or {}
        note = (
            coverage_note(
                curve["product"], latest, status, dashboard.get("marketClosed")
            )
            if latest
            else None
        )
        if note and state.get("state") in (
            "live",
            "settlement",
            "derived_settlement",
            "mixed",
            "stale",
            "closed",
        ):
            state = dict(
                state, **note
            )  # freshness only degrades with time: current -> closed -> stale
        if not curve["contracts"]:
            reason = (
                state.get("reason")
                or f"No {curve['product']} contracts in the retained IBKR curve"
                if spec
                else "Not collected: ICE contracts need a licensed export"
            )
            products.append(
                dict(
                    product=curve["product"],
                    name=curve["name"],
                    unit=curve["unit"],
                    available=False,
                    reason=reason,
                    contract=spec,
                    coverage=state,
                )
            )
            continue
        rows = []
        for rank, c in enumerate(curve["contracts"], 1):
            expires = (
                datetime.fromisoformat(c["expires_at"].replace("Z", "+00:00"))
                if c.get("expires_at")
                else None
            )
            rows.append(
                dict(
                    rank=rank,
                    contract_id=c["contract_id"],
                    local_symbol=c.get("local_symbol"),
                    delivery_month=c["delivery_month"],
                    expiration_date=c["expiration_date"],
                    expires_at=c.get("expires_at"),
                    days_to_expiry=None
                    if expires is None
                    else round((expires - now).total_seconds() / 86400, 2),
                    price=c["price"],
                    price_at=c["price_at"],
                    quote_status=c.get("quote_status"),
                    origin=c.get("origin"),
                    quality=c.get("quality"),
                    multiplier=c.get("multiplier"),
                    open_interest=c.get("open_interest"),
                    volume=c.get("volume"),
                )
            )
        by_contract = {}
        for label, change in curve["changes"].items():
            for v in change["values"]:
                by_contract.setdefault(v["contractId"], {})[label] = dict(
                    value=v["value"],
                    baseline=change["baselineDate"],
                    reason=v["reason"],
                )
        for row in rows:
            row["changes"] = by_contract.get(row["contract_id"], {})
        history = []
        for s in settlements:
            ordered = sorted(
                (r for r in s["contracts"] if r["product"] == curve["product"]),
                key=lambda r: r["delivery_month"],
            )
            if ordered:
                history.append(
                    dict(
                        date=s["trading_date"],
                        observed_at=s["observed_at"],
                        price_type="settlement",
                        contracts=[
                            dict(
                                rank=i,
                                contract_id=r["contract_id"],
                                delivery_month=r["delivery_month"],
                                price=r["price"],
                            )
                            for i, r in enumerate(ordered, 1)
                        ],
                    )
                )
        if latest and latest["price_type"] != "settlement":
            history.append(
                dict(
                    date=latest["trading_date"],
                    observed_at=latest["observed_at"],
                    price_type=latest["price_type"],
                    contracts=[
                        dict(
                            rank=r["rank"],
                            contract_id=r["contract_id"],
                            delivery_month=r["delivery_month"],
                            price=r["price"],
                        )
                        for r in rows
                    ],
                )
            )
        # Tenor (rank) change against the previous settlement: compares different contracts after a roll.
        tenor = []
        prior = next(
            (
                h
                for h in reversed(history)
                if h["date"] < (latest or {}).get("trading_date", "")
            ),
            None,
        )
        for row in rows:
            before = next(
                (
                    c
                    for c in (prior or {}).get("contracts", [])
                    if c["rank"] == row["rank"]
                ),
                None,
            )
            value = (
                row["price"] - before["price"]
                if before and before["price"] is not None and row["price"] is not None
                else None
            )
            tenor.append(
                dict(
                    rank=row["rank"],
                    value=value,
                    baseline=(prior or {}).get("date"),
                    baseline_contract=before["contract_id"] if before else None,
                    roll=bool(before and before["contract_id"] != row["contract_id"]),
                )
            )
        rolls = [
            dict(
                date=b["date"],
                from_contract=a["contracts"][0]["contract_id"],
                to_contract=b["contracts"][0]["contract_id"],
            )
            for a, b in zip(history, history[1:])
            if a["contracts"][0]["contract_id"] != b["contracts"][0]["contract_id"]
        ]
        front = rows[0]
        warning_days = cfg["interpretation"]["expiry_warning_days"]
        expiry_note = None
        if (
            front["days_to_expiry"] is not None
            and front["days_to_expiry"] <= warning_days
        ):
            expiry_note = (
                f"{front['contract_id']} stops trading in {front['days_to_expiry']:.1f} days: prompt spreads near expiry "
                "reflect delivery and roll flows and thin liquidity, not only the balance."
            )
        products.append(
            dict(
                product=curve["product"],
                name=curve["name"],
                unit=curve["unit"],
                available=True,
                contract=spec,
                shape=curve["shape"],
                front_regime=curve["frontRegime"],
                front_spread=curve["frontSpread"],
                reason=curve["reason"],
                priced=curve["available"],
                listed=len(rows),
                complete12=curve["complete12"],
                adjacent=curve["adjacent"],
                slope=curve["slope"],
                curvature=curve["curvature"],
                butterfly=curve["butterfly"],
                roll_yield=curve["rollYield"],
                contracts=rows,
                tenor_changes=tenor,
                history=history,
                rolls=rolls,
                expiry_note=expiry_note,
                price_type=(latest or {}).get("price_type"),
                observed_at=(latest or {}).get("observed_at"),
                trading_date=(latest or {}).get("trading_date"),
                coverage=state,
            )
        )
    return dict(
        available=any(p["available"] for p in products),
        products=products,
        status=status,
        limitation=dashboard.get("limitation"),
        source=dashboard.get("source"),
        sessions=dashboard.get("settlementSessions", 0),
        note="Contracts are actual listed futures ordered by delivery month; a contract leaves the curve at its IBKR "
        "last-trade moment. Per-contract changes compare the identical contract; tenor changes compare ranks and "
        "are flagged when the contract at that rank changed (roll). No constant-maturity prices are built.",
    )


# Interpretation -----------------------------------------------------------------------------------------------------
def classify_level(row, cfg):
    """+1 high / −1 low / 0 normal against the spread's best percentile; None when no percentile exists."""
    best = (row or {}).get("best_percentile")
    if not best:
        return None
    th = cfg["interpretation"]
    return (
        1
        if best["value"] >= th["tight_percentile"]
        else -1
        if best["value"] <= th["loose_percentile"]
        else 0
    )


def momentum(row, cfg):
    z = ((row or {}).get("weekly_z") or {}).get("value")
    if z is None:
        return None
    limit = cfg["statistics"]["material_change_z"]
    return 1 if z >= limit else -1 if z <= -limit else 0


def backwardation_state(row, cfg):
    if not row or not row.get("current"):
        return dict(
            state="unavailable", text=(row or {}).get("reason") or "Spread unavailable"
        )
    value = row["current"]["value"]
    move = momentum(row, cfg)
    z = row["weekly_z"]["value"]
    zt = (
        f" (weekly change {z:+.1f}σ, {row['weekly_z']['basis']})"
        if z is not None
        else ""
    )
    if value > 0:
        state = {
            1: "strengthening backwardation",
            -1: "weakening backwardation",
            0: "stable backwardation",
        }.get(move, "backwardation")
    elif value < 0:
        state = {
            1: "contango narrowing",
            -1: "contango deepening",
            0: "stable contango",
        }.get(move, "contango")
    else:
        state = "flat"
    unscaled = (
        ""
        if move is not None
        else " Change size is not scaled: fewer than 26 comparable weekly changes."
    )
    return dict(
        state=state,
        value=value,
        move=move,
        text=f"{row['spread'].upper().replace('_', '−')} {value:+.2f} {row['unit']}: {state}{zt}.{unscaled}",
    )


def interpretation(rows_by_spread, curve, cfg):
    th = cfg["interpretation"]
    pick = {k: primary(v) for k, v in rows_by_spread.items()}
    notes = []
    cl = next(
        (
            p
            for p in curve.get("products", [])
            if p["product"] == "CL" and p["available"]
        ),
        None,
    )
    c12, c16 = pick.get("cl1_cl2"), pick.get("cl1_cl6")
    b12, b16 = backwardation_state(c12, cfg), backwardation_state(c16, cfg)
    if cl:
        notes.append(
            dict(
                id="curve_shape",
                topic="structure",
                severity="info",
                text=f"WTI curve ({cl['priced']} priced of {cl['listed']} listed, {cl['price_type']} {cl['trading_date']}): "
                f"{cl['shape']}. Front spread {cl['front_spread']:+.2f} USD/bbl."
                if cl["front_spread"] is not None
                else f"WTI curve ({cl['priced']} priced of {cl['listed']} listed): {cl['shape']}; front pair unpriced.",
            )
        )
        if cl.get("expiry_note"):
            notes.append(
                dict(
                    id="expiry",
                    topic="structure",
                    severity="warning",
                    text=cl["expiry_note"],
                )
            )
    else:
        notes.append(
            dict(
                id="curve_shape",
                topic="structure",
                severity="warning",
                text=f"No listed WTI curve: {curve.get('limitation') or curve.get('reason') or 'unavailable'}.",
            )
        )
    for key, b in (("cl1_cl2", b12), ("cl1_cl6", b16)):
        notes.append(
            dict(
                id=f"{key}_state",
                topic="structure",
                severity="info" if b["state"] != "unavailable" else "warning",
                text=b["text"],
            )
        )
    # Front-end tightness: prompt spread rank and how much of the 5-month spread sits in the first month.
    tightness = dict(
        state="unknown",
        percentile=None,
        concentration=None,
        butterfly=cl.get("butterfly") if cl else None,
    )
    if c12 and c12.get("current"):
        best = c12.get("best_percentile")
        level = classify_level(c12, cfg)
        tightness["percentile"] = best
        conc = None
        if (
            c16
            and c16.get("current")
            and c16["current"]["value"]
            and c16["current"]["date"] == c12["current"]["date"]
        ):
            per_month = c16["current"]["value"] / 5
            conc = c12["current"]["value"] / per_month if per_month else None
        tightness["concentration"] = conc
        if level == 1 or (
            conc is not None
            and c12["current"]["value"] > 0
            and conc >= th["prompt_concentration_high"]
        ):
            tightness["state"] = "tight front"
        elif level == -1 or c12["current"]["value"] < 0:
            tightness["state"] = "loose front"
        elif level == 0:
            tightness["state"] = "normal"
        parts = [f"CL1−CL2 {c12['current']['value']:+.2f} USD/bbl"]
        if best:
            parts.append(
                f"{ordinal(best['value'])} percentile ({best['basis']}{', cross-basis' if best['cross_basis'] else ''})"
            )
        if conc is not None:
            parts.append(
                f"first month carries {conc:.2f}× the average monthly step to CL6"
            )
        if tightness["butterfly"] is not None:
            parts.append(f"M1−2·M2+M3 {tightness['butterfly']:+.2f}")
        notes.append(
            dict(
                id="front_tightness",
                topic="structure",
                severity="info",
                text=f"Front end: {tightness['state']}. " + "; ".join(parts) + ".",
            )
        )
    # Crude versus products.
    products = {}
    for key, label in (
        ("ho_crack", "Heating oil crack"),
        ("rb_crack", "Gasoline crack"),
    ):
        r = pick.get(key)
        if not r or not r.get("current"):
            notes.append(
                dict(
                    id=f"{key}_state",
                    topic="products",
                    severity="warning",
                    text=f"{label}: unavailable.",
                )
            )
            continue
        best, wk = r.get("best_percentile"), r["changes"]["weekly"]
        move = momentum(r, cfg)
        products[key] = dict(
            value=r["current"]["value"],
            basis=r["basis"],
            date=r["current"]["date"],
            move=move,
            percentile=best["value"] if best else None,
        )
        notes.append(
            dict(
                id=f"{key}_state",
                topic="products",
                severity="info",
                text=f"{label} ({r['basis_label']}, {r['current']['date']}): {r['current']['value']:.2f} USD/bbl"
                + (
                    f", {ordinal(best['value'])} percentile ({best['basis']})"
                    if best
                    else ""
                )
                + (
                    f", {wk['value']:+.2f} on the week"
                    if wk["value"] is not None
                    else ""
                )
                + {
                    1: ", widening faster than usual",
                    -1: ", narrowing faster than usual",
                    0: "",
                }.get(move, "")
                + ".",
            )
        )
    ho, rb = pick.get("ho_crack"), pick.get("rb_crack")
    if (
        ho
        and rb
        and ho.get("current")
        and rb.get("current")
        and ho["basis"] == rb["basis"]
        and ho["current"]["date"] == rb["current"]["date"]
    ):
        diff = ho["current"]["value"] - rb["current"]["value"]
        wk = [x["changes"]["weekly"]["value"] for x in (ho, rb)]
        change = (
            wk[0] - wk[1]
            if None not in wk
            and ho["changes"]["weekly"]["baseline_date"]
            == rb["changes"]["weekly"]["baseline_date"]
            else None
        )
        products["distillate_premium"] = dict(
            value=diff, change=change, basis=ho["basis"]
        )
        notes.append(
            dict(
                id="distillate_premium",
                topic="products",
                severity="info",
                text=f"Distillate crack over gasoline crack ({ho['basis']}, same date): {diff:+.2f} USD/bbl"
                + (f", {change:+.2f} on the week" if change is not None else "")
                + ".",
            )
        )
    bw = pick.get("brent_wti")
    if bw and bw.get("current"):
        best = bw.get("best_percentile")
        notes.append(
            dict(
                id="brent_wti_state",
                topic="regional",
                severity="info",
                text=f"Brent−WTI ({bw['basis_label']}, {bw['current']['date']}): {bw['current']['value']:+.2f} USD/bbl"
                + (
                    f", {ordinal(best['value'])} percentile ({best['basis']})"
                    if best
                    else ""
                )
                + ".",
            )
        )
    for r in pick.values():
        if r and r["freshness"]["status"] == "stale":
            notes.append(
                dict(
                    id=f"stale_{r['spread']}",
                    topic="quality",
                    severity="warning",
                    text=f"{r['spread']} ({r['basis']}) is stale: last observation {r['current']['date']}.",
                )
            )
    return dict(
        notes=notes,
        backwardation=dict(cl1_cl2=b12, cl1_cl6=b16),
        front=tightness,
        products=products,
        reading=structure_reading(c12, c16, b12, tightness, cfg),
    )


def spot_check(wti_spot, dashboard, tolerance=2.0):
    """Spot cracks and spot Brent − WTI use EIA's WTI Cushing spot, which tracks the prompt (expiring) contract. Compare it
    with the listed CL front settlement on the latest common date, and say so when the front was unpriced."""
    front = {
        p["date"]: p for p in (dashboard or {}).get("frontHistory", {}).get("CL", [])
    }
    spot = [p for p in stats.valid(wti_spot or []) if p["date"] in front]
    if not spot:
        return None
    latest = spot[-1]
    row = front[latest["date"]]
    if row["value"] is None:
        second = next(
            (r for r in settlement_rows(dashboard, latest["date"], "CL")[1:2]), None
        )
        return dict(
            id="spot_check",
            topic="quality",
            severity="warning",
            text=f"WTI Cushing spot {latest['value']:.2f} on {latest['date']} cannot be checked against {row['contractId']}: "
            f"the expiring front contract has no retained settlement"
            + (
                f" ({second['contract_id']} settled {second['price']:.2f})"
                if second and second["price"] is not None
                else ""
            )
            + ". Spot cracks and spot Brent − WTI around expiry carry the expiring contract.",
        )
    gap = latest["value"] - row["value"]
    if abs(gap) <= tolerance:
        return None
    return dict(
        id="spot_check",
        topic="quality",
        severity="warning",
        text=f"WTI Cushing spot {latest['value']:.2f} vs {row['contractId']} settlement {row['value']:.2f} on {latest['date']} "
        f"({gap:+.2f}). Spot-based spreads embed that gap.",
    )


def settlement_rows(dashboard, trading_date, product):
    for snapshot in (dashboard or {}).get("snapshots", []):
        if (
            snapshot["price_type"] == "settlement"
            and snapshot["trading_date"] == trading_date
        ):
            return sorted(
                (r for r in snapshot["contracts"] if r["product"] == product),
                key=lambda r: r["delivery_month"],
            )
    return []


def structure_reading(c12, c16, b12, tightness, cfg):
    """bullish / bearish / neutral / unknown reading of the WTI curve for Market Pulse.

    Needs a current listed CL1 − CL2. bullish: backwardated and (tight front or strengthening), not weakening.
    bearish: contango, or weakening backwardation with a below-median percentile. neutral otherwise."""
    if not c12 or not c12.get("current") or c12["basis"] != "listed":
        return dict(reading="unknown", reason="No listed CL1 − CL2 value")
    if c12["freshness"]["status"] not in USABLE:
        return dict(
            reading="unknown",
            reason=f"Listed CL1 − CL2 is {c12['freshness']['status']} (last {c12['current']['date']})",
        )
    value, move = c12["current"]["value"], b12.get("move")
    pct = (c12.get("best_percentile") or {}).get("value")
    if value > 0 and move != -1 and (tightness["state"] == "tight front" or move == 1):
        reading = "bullish"
    elif value < 0 or (move == -1 and pct is not None and pct < 50):
        reading = "bearish"
    else:
        reading = "neutral"
    return dict(
        reading=reading,
        reason=None,
        state=b12["state"],
        front=tightness["state"],
        date=c12["current"]["date"],
        observed_at=c12["current"]["observed_at"],
        value=value,
        percentile=c12.get("best_percentile"),
        depth=c16["current"]["value"] if c16 and c16.get("current") else None,
    )


# Fundamentals and the confirmation matrix ----------------------------------------------------------------------------
def inventory_reading(metric, kind, cfg):
    """(sign, decisive, text, period, observed_at, freshness): sign +1 = stocks high / building vs the seasonal norm."""
    if not metric or not metric.get("available"):
        return None
    th = cfg["interpretation"]
    released = metric["latest"].get("released_at")
    fresh = metric["freshness"]["status"]
    if kind == "change":
        t = metric["trend"]
        z = t.get("z")
        if z is None:
            return None
        sign = 1 if z >= 1 else -1 if z <= -1 else 0
        norm = t.get("norm")
        norm_text = f"{norm / 1000:+.1f} mb" if norm is not None else "n/a"
        return dict(
            sign=sign,
            decisive=abs(z) >= 1.5,
            period=metric["latest"]["period"],
            observed_at=released,
            freshness=fresh,
            value=t.get("change"),
            unit=metric["unit"],
            text=f"{metric['label']}: {t.get('periods', 4)}-week change {t.get('change', 0) / 1000:+.1f} mb vs seasonal norm "
            f"{norm_text} (z {z:+.1f})",
        )
    p = metric["percentile"]
    if not p.get("available"):
        return None
    pct = p["percentile"]
    sign = (
        1
        if pct >= th["tight_percentile"]
        else -1
        if pct <= th["loose_percentile"]
        else 0
    )
    dev = metric["seasonal_level"].get("deviation_pct")
    return dict(
        sign=sign,
        decisive=pct <= 100 - th["extreme_percentile"]
        or pct >= th["extreme_percentile"],
        period=metric["latest"]["period"],
        observed_at=released,
        freshness=fresh,
        value=metric["latest"]["value"],
        unit=metric["unit"],
        percentile=pct,
        text=f"{metric['label']} {metric['latest']['value'] / 1000:.1f} mb: {ordinal(pct)} same-season percentile"
        + (f", {dev:+.1f}% vs the 5-year seasonal average" if dev is not None else ""),
    )


def flow_reading(history, spec, today, cfg):
    points = history["points"] if history else []
    means = stats.rolling_mean(points, spec["average_weeks"])
    if not means:
        return None, means
    now = means[-1]
    sample = [m["value"] for m in means[-spec["window_weeks"] :]]
    pct = stats.percentile(now["value"], sample, 52)
    if pct is None:
        return None, means
    th = cfg["interpretation"]
    age = (today - stats.day(now["date"])).days
    return dict(
        sign=1
        if pct >= th["tight_percentile"]
        else -1
        if pct <= th["loose_percentile"]
        else 0,
        decisive=pct <= 100 - th["extreme_percentile"]
        or pct >= th["extreme_percentile"],
        period=now["date"],
        observed_at=next(
            (
                p.get("released_at")
                for p in reversed(points)
                if p["date"] == now["date"]
            ),
            None,
        ),
        freshness="stale" if age > 16 else "current",
        value=now["value"],
        unit=spec["unit"],
        percentile=pct,
        text=f"{spec['label']} {now['value']:,.0f} {spec['unit']}: {ordinal(pct)} percentile of the last {len(sample)} weeks",
    ), means


def balance_reading(sd):
    balance = (sd or {}).get("balance")
    if not balance or balance.get("avg3") is None:
        return None
    avg3, unc = balance["avg3"], balance.get("uncertainty")
    sign = -1 if avg3 < 0 else 1 if avg3 > 0 else 0
    unc_note = f", typical revision ±{unc:,.0f}" if unc is not None else ""
    return dict(
        sign=sign,
        decisive=unc is not None and abs(avg3) > unc,
        period=balance["period"],
        observed_at=sd["release"].get("released"),
        freshness=next(
            (s["status"] for s in sd.get("sources", []) if s.get("id") == "steo"),
            "current",
        ),
        value=avg3,
        unit="kb/d",
        text=f"EIA STEO implied stock change {avg3:+,.0f} kb/d (3-month average to {balance['period']}"
        f"{unc_note}); {sd['direction']} vs the prior three months",
    )


def outcome_reading(overview):
    t = (overview or {}).get("tightness")
    if not t or t["outcome"] == "unknown":
        return None
    sign = {"tightening": -1, "loosening": 1}.get(t["outcome"], 0)
    latest = max(
        (
            m["latest"]["period"]
            for m in overview["metrics"]
            if m.get("available") and m["frequency"] == "weekly"
        ),
        default=None,
    )
    released = max(
        (
            m["latest"].get("released_at") or ""
            for m in overview["metrics"]
            if m.get("available") and m["frequency"] == "weekly"
        ),
        default=None,
    )
    return dict(
        sign=sign,
        decisive=t["outcome"] in ("tightening", "loosening"),
        period=latest,
        observed_at=released or None,
        freshness="current",
        value=None,
        unit=None,
        text=f"Inventory Intelligence: {t['outcome']} ({t['weights']['tightening']}:{t['weights']['loosening']} weighted)",
    )


def market_reading(row, kind, spread_cfg, cfg):
    if not row or not row.get("current"):
        return None
    cur = row["current"]
    base = dict(
        value=cur["value"],
        unit=row["unit"],
        date=cur["date"],
        observed_at=cur.get("observed_at"),
        basis=row["basis"],
        basis_label=row["basis_label"],
        freshness=row["freshness"]["status"],
        cross_basis=False,
    )
    if kind == "change":
        z = row["weekly_z"]["value"]
        if z is None:
            return None
        change = (row["changes"].get("weekly_same_contracts") or {}).get("value")
        if change is None:
            change = row["changes"]["weekly"]["value"]
        limit = cfg["statistics"]["material_change_z"]
        return dict(
            base,
            sign=1 if z >= limit else -1 if z <= -limit else 0,
            decisive=abs(z) >= 2 * limit,
            z=z,
            text=f"{spread_cfg['label']} weekly change {change:+.2f} {row['unit']} ({z:+.1f}σ, {row['weekly_z']['basis']})",
        )
    best = row.get("best_percentile")
    th = cfg["interpretation"]
    if best:
        pct = best["value"]
        return dict(
            base,
            sign=1
            if pct >= th["tight_percentile"]
            else -1
            if pct <= th["loose_percentile"]
            else 0,
            decisive=pct >= th["extreme_percentile"]
            or pct <= 100 - th["extreme_percentile"],
            percentile=pct,
            cross_basis=best["cross_basis"],
            text=f"{spread_cfg['label']} {cur['value']:+.2f} {row['unit']}: {ordinal(pct)} percentile ({best['basis']})",
        )
    if spread_cfg["group"] in ("wti_calendar", "product_calendar"):
        # No percentile: the sign of a calendar spread still separates backwardation from contango.
        sign = 1 if cur["value"] > 0 else -1 if cur["value"] < 0 else 0
        return dict(
            base,
            sign=sign,
            decisive=False,
            percentile=None,
            text=f"{spread_cfg['label']} {cur['value']:+.2f} {row['unit']}: "
            f"{'backwardation' if sign > 0 else 'contango' if sign < 0 else 'flat'} (sign only: no percentile history)",
        )
    return None


def history_test(fund_points, spread_rows, comparison, rules, kind):
    """Rank correlation between the fundamental's history and the longest spread history (one basis, never spliced)."""
    best = None
    for row_series in spread_rows:
        pairs = stats.matched(fund_points, row_series.points, 4)
        if kind == "change":
            pairs = stats.lagged_changes(pairs, rules["change_weeks"])
        if len(pairs) >= rules["history_min_weeks"] and (
            best is None or len(pairs) > len(best[1])
        ):
            best = (row_series, pairs)
    if not best:
        return dict(
            available=False,
            reason=f"Fewer than {rules['history_min_weeks']} matched weekly observations on any one basis",
        )
    series, pairs = best
    rho = stats.spearman([p[1] for p in pairs], [p[2] for p in pairs])
    if rho is None:
        return dict(available=False, reason="No variation in matched observations")
    aligned = rho * comparison["expected_sign"]
    support = (
        "supportive"
        if aligned >= rules["history_supportive_rho"]
        else "weak"
        if aligned >= rules["history_weak_rho"]
        else "contrary"
        if aligned <= -rules["history_weak_rho"]
        else "none"
    )
    step = max(1, len(pairs) // 400)
    return dict(
        available=True,
        rho=rho,
        n=len(pairs),
        basis=series.basis,
        ref=series.ref,
        start=pairs[0][0],
        end=pairs[-1][0],
        support=support,
        expected_sign=comparison["expected_sign"],
        points=[dict(date=d, x=x, y=y) for d, x, y in pairs[::-step][::-1]],
        note="Spearman rank correlation over matched weekly observations"
        + (f" of {rules['change_weeks']}-week changes" if kind == "change" else "")
        + ". Evidence of co-movement, not causation.",
    )


def strength(fund, market, test, rules, today, spot_warning=None):
    """Transparent score: decisive readings (+1 each, +0.5 if only directional), historical support (+1 / +0.5 / −1),
    stale input (−1 each), observations more than the allowed days apart (−0.5), cross-basis percentile (−0.5),
    spot spread while EIA's WTI spot cannot be reconciled with the listed front contract (−0.5).
    strong ≥ 3, moderate ≥ 2, otherwise weak."""
    score, reasons = 0.0, []
    for name, r in (("fundamental", fund), ("market", market)):
        if r["decisive"]:
            score += 1
            reasons.append(f"{name} reading is extreme (+1)")
        elif r["sign"]:
            score += 0.5
            reasons.append(f"{name} reading is directional (+0.5)")
        if r["freshness"] == "stale":
            score -= 1
            reasons.append(f"{name} input is stale (−1)")
    if test.get("available"):
        delta = {"supportive": 1, "weak": 0.5, "contrary": -1}.get(test["support"], 0)
        score += delta
        if delta:
            reasons.append(
                f"history {test['support']} (ρ {test['rho']:+.2f}, n {test['n']}) ({delta:+g})"
            )
    fd, md = fund.get("period"), market.get("date")
    if fd and md:
        gap = abs((stats.day(fd) - stats.day(md)).days)
        if gap > rules["max_observation_gap_days"]:
            score -= 0.5
            reasons.append(f"observations {gap} days apart (−0.5)")
    if market.get("cross_basis"):
        score -= 0.5
        reasons.append("market percentile uses the archival reference (−0.5)")
    if spot_warning and market.get("basis") == "spot":
        score -= 0.5
        reasons.append(
            "spot WTI leg not reconciled with the listed front contract (−0.5)"
        )
    label = "strong" if score >= 3 else "moderate" if score >= 2 else "weak"
    return label, score, reasons


def comparisons(
    cfg,
    rows_by_spread,
    series_by_spread,
    overview,
    sd,
    history_source,
    today,
    spot_warning=None,
    memo=None,
):
    rules = cfg["comparison_rules"]
    seasonal_args = (
        rules["seasonal_years"],
        rules["seasonal_min_years"],
        rules["seasonal_tolerance_days"],
    )
    deviations = {}
    spreads = {s["id"]: s for s in cfg["spreads"]}
    metrics = {m["id"]: m for m in (overview or {}).get("metrics", [])}
    out = []
    for comp in cfg["comparisons"]:
        f = comp["fundamental"]
        spread_cfg = spreads[comp["spread"]]
        row = primary(rows_by_spread.get(comp["spread"], []))
        market = market_reading(row, comp["kind"], spread_cfg, cfg)
        fund, fund_points, unavailable = None, None, None
        if f["type"] in ("inventory", "inventory_trend"):
            fund = inventory_reading(
                metrics.get(f["metric"]),
                "change" if f["type"] == "inventory_trend" else "level",
                cfg,
            )
            history = (
                history_source.series(f["series"])
                if history_source and history_source.catalog
                else None
            )
            if history:
                sid = f["series"]
                if sid not in deviations:
                    points = history["points"]

                    def compute():
                        return stats.seasonal_deviation(points, *seasonal_args)

                    deviations[sid] = (
                        compute()
                        if memo is None
                        else memo(f"seasonal:{sid}", [seasonal_args, points], compute)
                    )
                fund_points = deviations[sid]
            if overview is None:
                unavailable = "Inventory Intelligence unavailable"
        elif f["type"] == "flow":
            history = (
                history_source.series(f["series"])
                if history_source and history_source.catalog
                else None
            )
            fund, fund_points = flow_reading(history, f, today, cfg)
        elif f["type"] == "global_balance":
            fund = balance_reading(sd)
        elif f["type"] == "inventory_outcome":
            fund = outcome_reading(overview)
        test = (
            history_test(
                fund_points,
                [s for s in series_by_spread.get(comp["spread"], []) if s.available],
                comp,
                rules,
                comp["kind"],
            )
            if fund_points
            else dict(
                available=False,
                reason="No fundamental history for a historical test"
                if f["type"] in ("global_balance", "inventory_outcome")
                else "Fundamental history unavailable",
            )
        )
        entry = dict(
            id=comp["id"],
            title=comp["title"],
            kind=comp["kind"],
            spread=comp["spread"],
            spread_label=spread_cfg["label"],
            rationale=comp["rationale"],
            expected_sign=comp["expected_sign"],
            fundamental=fund,
            market=market,
            history=test,
        )
        if fund is None or market is None:
            missing = []
            if fund is None:
                missing.append(unavailable or "fundamental reading unavailable")
            if market is None:
                missing.append(
                    f"{spread_cfg['label']}: "
                    + (
                        (row or {}).get("reason") or "no current value or percentile"
                        if comp["kind"] == "level"
                        else "weekly change cannot be scaled"
                    )
                )
            entry.update(
                agreement="unavailable",
                strength="insufficient",
                score=None,
                reasons=missing,
            )
        else:
            product = fund["sign"] * market["sign"] * comp["expected_sign"]
            entry["agreement"] = (
                "agree" if product > 0 else "disagree" if product < 0 else "neutral"
            )
            label, score, reasons = strength(
                fund, market, test, rules, today, spot_warning
            )
            entry.update(
                strength=label if entry["agreement"] != "neutral" else "weak",
                score=score,
                reasons=reasons,
            )
        out.append(entry)
    return out


def matrix_summary(rows):
    counts = {
        k: sum(1 for r in rows if r["agreement"] == k)
        for k in ("agree", "disagree", "neutral", "unavailable")
    }
    decisive = [
        r
        for r in rows
        if r["agreement"] in ("agree", "disagree")
        and r["strength"] in ("strong", "moderate")
    ]
    if not decisive:
        overall = "insufficient"
    else:
        a = sum(1 for r in decisive if r["agreement"] == "agree")
        d = len(decisive) - a
        overall = (
            "confirming"
            if a >= 2 * max(d, 1) and a >= 2
            else "diverging"
            if d >= 2 * max(a, 1) and d >= 2
            else "mixed"
        )
    return dict(
        counts=counts,
        overall=overall,
        rule="confirming / diverging: at least two moderate-or-strong rows one way and at least twice the other; "
        "otherwise mixed. insufficient when no row is at least moderate.",
    )


def coverage_gaps(cfg, rows_by_spread, curve, bars=()):
    """``bars``: index entries of the published IBKR bar-close calendar spreads (pricing/build.py BAR_SPREADS)."""
    gaps = []
    for spread in cfg["spreads"]:
        for row in rows_by_spread.get(spread["id"], []):
            if not row.get("current"):
                gaps.append(
                    dict(
                        id=f"{spread['id']}:{row['basis']}",
                        spread=spread["label"],
                        basis=row["basis"],
                        reason=row.get("reason") or "unavailable",
                    )
                )
        if spread.get("gap"):
            gaps.append(
                dict(
                    id=f"{spread['id']}:note",
                    spread=spread["label"],
                    basis=None,
                    reason=spread["gap"],
                )
            )
    for product in curve.get("products", []):
        if not product["available"]:
            gaps.append(
                dict(
                    id=f"curve:{product['product']}",
                    spread=f"{product['name']} curve",
                    basis="listed",
                    reason=product["reason"],
                )
            )
        elif not product["complete12"] and product["product"] == "CL":
            gaps.append(
                dict(
                    id="curve:CL:depth",
                    spread="WTI curve depth",
                    basis="listed",
                    reason=f"{product['priced']} of {product['listed']} listed contracts priced in the latest retained settlement "
                    "curve; twelve are needed for the listed CL1 − CL12 reading (the bar-close history is separate).",
                )
            )
    if curve.get("sessions", 0) < 252:
        spans = [
            f"{b['formula']} from {b['firstDate']} ({b.get('sessions', '?')} sessions)"
            for b in bars
            if b.get("firstDate")
        ]
        missing = [b["formula"] for b in bars if not b.get("firstDate")]
        history = (
            f" IBKR historical daily bar closes (trade closes, not settlements) give longer calendar-spread history, charted "
            f"separately and never mixed into these statistics: {'; '.join(spans)}."
            if spans
            else ""
        )
        if missing:
            history += f" Not available yet from bars: {', '.join(missing)}."
        gaps.append(
            dict(
                id="listed:history",
                spread="Listed-contract history",
                basis="listed",
                reason=f"{curve.get('sessions', 0)} retained settlement sessions: own 1Y percentiles need 60 and 5Y need 252."
                + history
                + " IBKR lists expired contracts for about two years only, so a longer settlement "
                "history needs a licensed settlement archive.",
            )
        )
    return gaps

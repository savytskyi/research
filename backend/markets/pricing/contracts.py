"""Contract-level futures market data: the one canonical current-curve pipeline.

Input is an atomic snapshot of listed, dated contracts from an entitled source: an
imported export (``collect``) or the IBKR adapter (``pricing/ibkr_futures.py``), which
writes the same schema. No synthetic prices, expiry inference or rank stitching.
Contract calendars must include missing-price slots; explicit front_month prevents
silently promoting M2. All retained snapshots are immutable and content-addressed,
including revisions.

Archival EIA rolling-rank series (pricing/build.py) are a separate, historical dataset
and are never mixed into these listed-contract curves.
"""

from datetime import date, datetime, time, timedelta, timezone
import hashlib
from itertools import islice
import json
import math
from pathlib import Path
import re
import statistics

from backend.common.common import atomic_write_json, utc_now
from backend.storage.path_io import read_data_rows
from backend.common.stats import midpoint_percentile as percentile
from backend.common.redaction import redact_sensitive_text
from backend.markets.ibkr_specs import future_request
from backend.markets.instruments import FUTURES
from backend.markets.pricing import cme_calendar, oil_sessions, snapshot_integrity
from backend.markets.pricing.snapshot_integrity import digest_of, read_envelope
from backend.markets.pricing.curve_regime import (
    CURVE_RULES,
    CURVE_SPREADS,
    curve_regime,
    curve_structure,
)
from backend.common.volatility import CANONICAL_OVX, EXTERNAL_BENCHMARK, REALIZED

# Products exposed by the paired live curve and settlement dashboard.
PRODUCTS = {
    product: (spec.name, spec.exchange, spec.quote_unit)
    for product in ("CL", "MCL", "BZ", "BRENT", "HO", "RB", "GASOIL")
    for spec in (FUTURES[product],)
}
# Plausibility bound on |price| per quoted unit: catches cents-for-dollars or barrel-for-gallon unit errors.
UNIT_BOUNDS = {"USD/barrel": 1000, "USD/gallon": 20, "USD/tonne": 10000}
INDICATORS = {"OVX", "CL_CVOL", "HO_CVOL", "RB_CVOL", "BRENT_IV"}
KINDS = {"live", "delayed", "settlement"}
MONTH_CODES = "FGHJKMNQUVXZ"
# 'mark' = per-contract midpoint of a two-sided quote (or last trade where the source
# allows it); each row names the field its price came from in ``price_source``.
PRICE_FIELDS = {"last", "bid", "ask", "mid", "mark"}
PRICE_SOURCES = {"mid", "last"}
QUOTE_FIELDS = (
    "bid",
    "ask",
    "mid",
    "last",
    "close",
    "volume",
    "open_interest",
    "bid_size",
    "ask_size",
)
QUOTE_STATUSES = {
    "two_sided",
    "last_only",
    "no_quote",
    "wide",
    "crossed",
    "delayed",
    "frozen",
    "not_entitled",
    "competing_session",
    "error",
    "settlement",
}
# Observation quality, best first. A settlement session is assembled per product from its best quality, so a derived
# fallback never replaces a direct settlement whatever the capture order (``select_settlements``).
#   settlement          IBKR close field (prior session settlement) of every listed contract, futures job
#   derived_settlement  the same close field carried by options-collector underlying quotes (backfill fallback:
#                       only the futures the options collector quoted)
#   live                midpoint of a current two-sided quote (never mixed with settlements)
QUALITY_RANK = {"settlement": 2, "derived_settlement": 1}
METHODS = {
    "futures_close": "settlement",
    "options_underlying_close": "derived_settlement",
    "futures_quote": "live",
    "export": None,
}
# Changes count scheduled settlement dates. An absent observation leaves the target empty.
HORIZONS = {"1D": 1, "5D": 5, "20D": 20, "60D": 60}
INTRADAY_PRESENTED = 24
# Exchanges whose shared settlement dates measure a spread's changes (NYMEX otherwise).
SPREAD_EXCHANGES = {
    "brent1_brent2": ("ICE",),
    "brent_wti_contract": ("ICE", "NYMEX"),
}


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Market timestamps must include a timezone")
    return result.astimezone(timezone.utc)


def daily(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected ISO daily date")
    return date.fromisoformat(value)


def month(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}", value):
        raise ValueError("Expected delivery month YYYY-MM")
    return date.fromisoformat(value + "-01")


def number(value):
    if value is not None and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("Price must be a finite number or null")


def session_offset_ok(stamp, trading_day, settlement, exchange="NYMEX"):
    """Check timestamp plausibility while preserving the provider’s session label."""
    days = (trading_day - cme_calendar.exchange_date(stamp, exchange)).days
    return abs(days) <= 1 if settlement else -1 <= days <= 4


def source_config(root):
    path = Path(root) / "config/contract_prices.json"
    config = (
        json.loads(path.read_text())
        if path.exists()
        else {"sources": [], "primary_source": None}
    )
    skew = config.get("max_quote_skew_seconds", 60)
    if (
        isinstance(skew, bool)
        or not isinstance(skew, (int, float))
        or not 0 <= skew <= 300
    ):
        raise ValueError("Quote timestamp tolerance must be between 0 and 300 seconds")
    ids = [s["id"] for s in config["sources"]]
    if len(ids) != len(set(ids)) or any(
        not re.fullmatch(r"[a-z0-9_]+", s) for s in ids
    ):
        raise ValueError("Source IDs must be unique safe identifiers")
    if config.get("primary_source") is not None and config["primary_source"] not in ids:
        raise ValueError("Primary source must name a configured source")
    for source in config["sources"]:
        if source.get("type") == "ibkr" and "products" in source:
            source["products"] = {
                product: {
                    **(future_request(product) if product in FUTURES else {}),
                    **settings,
                }
                for product, settings in source["products"].items()
            }
    return config


def entitled(source):
    return bool(
        source.get("license_reference")
        and all(
            source.get(k) is True
            for k in ("display_permitted", "storage_permitted", "derived_permitted")
        )
    )


def validate_snapshot(snapshot, source_id, now=None):
    now = now or datetime.now(timezone.utc)
    if snapshot.get("source") != source_id:
        raise ValueError("Snapshot source does not match licensed source")
    if snapshot.get("price_type") not in KINDS:
        raise ValueError("Unknown price type")
    settlement = snapshot["price_type"] == "settlement"
    observed = timestamp(snapshot["observed_at"])
    trading_day = daily(snapshot["trading_date"])
    exchange = "NYMEX"
    if (
        settlement
        and snapshot["contracts"]
        and all(
            r.get("exchange") in oil_sessions.ICE_EXCHANGES
            for r in snapshot["contracts"]
        )
    ):
        exchange = "ICE"
    latest_day = cme_calendar.exchange_date(now, exchange)
    if not settlement:
        latest_day += timedelta(days=4)
    if (
        observed > now
        or trading_day > latest_day
        or not session_offset_ok(observed, trading_day, settlement, exchange)
    ):
        raise ValueError("Invalid future timestamp or trading date")
    field = snapshot.get("price_field")
    if field not in ({"settlement"} if settlement else PRICE_FIELDS):
        raise ValueError("Explicit compatible price_field required")
    if settlement and snapshot.get("settlement_status") != "final":
        raise ValueError("Only final daily settlements are accepted")
    delay = snapshot.get("delay_seconds")
    if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
        raise ValueError("Explicit nonnegative delay_seconds required")
    if snapshot["price_type"] == "delayed" and delay == 0:
        raise ValueError("Delayed data must declare its delay")
    if snapshot["price_type"] == "live" and delay != 0:
        raise ValueError("Live data cannot declare a delay")
    fronts = snapshot.get("front_months", {})
    seen, slots, ranks = set(), set(), {}
    for row in snapshot["contracts"]:
        product = row["product"]
        if (
            product not in PRODUCTS
            or row["exchange"] != PRODUCTS[product][1]
            or row["unit"] != PRODUCTS[product][2]
        ):
            raise ValueError("Unsupported product, exchange or unit")
        delivery = month(row["delivery_month"])
        expiry = daily(row["expiration_date"])
        if (
            expiry < trading_day
            or expiry > delivery + timedelta(days=62)
            or expiry < delivery - timedelta(days=100)
        ):
            raise ValueError("Expired contract or implausible expiration date")
        if row.get("identity_source") is None or not row["identity_source"].strip():
            raise ValueError("Exchange/provider contract identity reference required")
        symbol = row["contract_id"]
        if (
            not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:/-]{2,80}", symbol)
            or symbol.endswith("!")
        ):
            raise ValueError("Actual provider contract identifier required")
        # Standard CME symbols must agree with the supplied delivery month.
        if row["exchange"] == "NYMEX":
            expected = (
                f"{product}{MONTH_CODES[delivery.month - 1]}{delivery.year % 100:02d}"
            )
            if symbol != expected:
                raise ValueError(f"CME symbol/month mismatch: expected {expected}")
        key = (product, row["delivery_month"])
        if symbol in seen or key in slots:
            raise ValueError("Duplicate contract or delivery slot")
        seen.add(symbol)
        slots.add(key)
        front = month(fronts[product])
        if delivery < front:
            raise ValueError("Contract precedes declared front month")
        number(row["price"])
        for name in QUOTE_FIELDS:
            number(row.get(name))
        bound = UNIT_BOUNDS.get(row["unit"])
        if bound and any(
            row.get(name) is not None and abs(row[name]) > bound
            for name in ("price", "bid", "ask", "last", "close")
        ):
            raise ValueError(
                f"{symbol} price outside the plausible {row['unit']} range (unit or scaling error)"
            )
        multiplier = FUTURES[product].multiplier
        if row.get("multiplier") is not None and float(row["multiplier"]) != multiplier:
            raise ValueError(
                f"{symbol} multiplier {row['multiplier']} is not the {product} contract size "
                f"{multiplier}"
            )
        if (
            field == "mark"
            and row["price"] is not None
            and (
                row.get("price_source") not in PRICE_SOURCES
                or row.get(row["price_source"]) != row["price"]
            )
        ):
            raise ValueError("Mark price must name the quote field it was taken from")
        if (
            row.get("quote_status") is not None
            and row["quote_status"] not in QUOTE_STATUSES
        ):
            raise ValueError("Unknown quote status")
        if "rank" in row:
            ranks.setdefault(product, []).append((row["delivery_month"], row["rank"]))
        stamp = timestamp(row["price_at"])
        if (
            stamp > observed
            or stamp > now
            or not session_offset_ok(stamp, trading_day, settlement, row["exchange"])
        ):
            raise ValueError("Invalid leg price timestamp")
        if (
            settlement
            and cme_calendar.exchange_date(stamp, row["exchange"]) != trading_day
        ):
            raise ValueError("Settlement legs must belong to the declared trading date")
    for product, rows in ranks.items():
        if [r for _, r in sorted(rows)] != list(range(1, len(rows) + 1)):
            raise ValueError(
                "Contract ranks must follow delivery months from the front contract"
            )
    for product, front in fronts.items():
        if product not in PRODUCTS or (product, front) not in slots:
            raise ValueError(
                "Declared front month must include a contract slot, even if its price is null"
            )
        months = sorted(m for p, m in slots if p == product)
        for previous, following in zip(months, months[1:]):
            p = month(previous)
            expected = date(p.year + (p.month == 12), p.month % 12 + 1, 1)
            if month(following) != expected:
                raise ValueError(
                    "Contract calendar has gaps: include null-price contracts"
                )
    indicators = snapshot.get("indicators", [])
    if len({row["id"] for row in indicators}) != len(indicators):
        raise ValueError("Duplicate volatility indicator")
    for row in indicators:
        if row["id"] not in INDICATORS or row["unit"] != "percent":
            raise ValueError("Unsupported volatility indicator or unit")
        number(row["value"])
        if row["value"] is not None and row["value"] < 0:
            raise ValueError("Negative implied volatility")
        stamp = timestamp(row["price_at"])
        if stamp > observed or not session_offset_ok(stamp, trading_day, settlement):
            raise ValueError("Invalid volatility timestamp")
        if settlement and cme_calendar.exchange_date(stamp) != trading_day:
            raise ValueError("Daily indicator must belong to the declared trading date")
    return snapshot


# Retention ------------------------------------------------------------------------------
def store_directory(root, source_id):
    return Path(root) / "data/clean/pricing/contracts" / source_id


def snapshot_path(root, source_id, snapshot, digest=None):
    directory = store_directory(root, source_id)
    if snapshot["price_type"] != "settlement":
        directory = directory / "intraday" / daily(snapshot["trading_date"]).isoformat()
    return directory / f"{digest or digest_of(snapshot)}.json"


def retain(root, source_id, snapshot, intraday=False, captured_at=None, transfer=None):
    """Commit one validated snapshot; False when identical content is already retained.

    Daily settlements live directly in the source directory. Intraday quote snapshots go to
    ``intraday/<trading date>/`` so preparation reads only recent days, not every capture.
    A snapshot imported from the collector host keeps its original ``captured_at`` (revision order) and records how
    it arrived in ``transfer``; neither is part of the content digest. A damaged file of the same name is kept beside
    the new one under a ``.damaged-*`` name."""
    digest = digest_of(snapshot)
    directory = store_directory(root, source_id)
    if intraday:
        directory = directory / "intraday" / daily(snapshot["trading_date"]).isoformat()
    target = directory / f"{digest}.json"
    damaged = None
    if target.exists():
        try:
            read_envelope(target)
            return False
        except (ValueError, KeyError, TypeError) as exc:
            snapshot_integrity.record(root, target, exc)
            content = hashlib.sha256(target.read_bytes()).hexdigest()
            damaged = target.with_name(f"{target.name}.damaged-{content[:12]}")
            target.rename(damaged)
    envelope = dict(
        capturedAt=captured_at or datetime.now(timezone.utc).isoformat(),
        sha256=digest,
        snapshot=snapshot,
    )
    if transfer:
        envelope["transfer"] = transfer
    atomic_write_json(envelope, target)
    if damaged:
        snapshot_integrity.settle(root, target, damaged.name)
    return True


def retained_paths(root, source_id, intraday_days=2):
    directory = store_directory(root, source_id)
    paths = sorted(directory.glob("*.json"))
    days = sorted(
        p
        for p in (directory / "intraday").glob("*")
        if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)
    )
    for day in days[-intraday_days:] if intraday_days else []:
        paths += sorted(day.glob("*.json"))
    return paths


def readable_envelopes(root, paths):
    """(path, envelope) of each intact snapshot. A damaged file is recorded and skipped, never deleted; an unavailable
    drive still raises, because that is not evidence about the file."""
    for path in paths:
        try:
            envelope = read_envelope(path)
        except (ValueError, KeyError, TypeError) as exc:
            snapshot_integrity.record(root, path, exc)
            continue
        yield path, envelope


def collector_outcome(root, source):
    """Collectors that write snapshots themselves (IBKR) report their last run here."""
    try:
        health = json.loads(
            (
                Path(root) / f"state/contract_prices_{source['id']}_health.json"
            ).read_text()
        )
    except FileNotFoundError:
        return dict(
            status="unavailable",
            error="Collector has not run: python -m scripts.sync_options --job futures",
        )
    status = {
        "ok": "ok",
        "partial": "ok",
        "market_closed": "ok",
        "no_quotes": "unavailable",
    }.get(health.get("status"), "failed")
    outcome = dict(
        status=status,
        imported=health.get("written", 0),
        lastRun=health.get("finished_at"),
        products={k: v.get("status") for k, v in health.get("products", {}).items()},
    )
    if health.get("transfer"):  # collected on the TWS host, imported here
        outcome["transfer"] = health["transfer"]
    if health.get("error") or health.get("status") == "partial":
        outcome["error"] = health.get(
            "error"
        ) or "Some products were unavailable: " + ", ".join(
            k for k, v in health.get("products", {}).items() if v.get("status") != "ok"
        )
    return outcome


def collect(root):
    """Import each enabled export independently; never overwrite retained snapshots."""
    root = Path(root)
    config = source_config(root)
    outcomes = []
    for source in config["sources"]:
        outcome = dict(source=source["id"], status="disabled", imported=0)
        if source.get("enabled"):
            if not entitled(source):
                outcome.update(
                    status="unavailable",
                    error="Display, storage and derived use rights are unverified",
                )
            elif source.get("type") == "ibkr":
                outcome.update(collector_outcome(root, source))
            else:
                try:
                    path = Path(source["snapshot_file"])
                    if not path.is_absolute():
                        path = root / path
                    snapshots = json.loads(path.read_text())
                    if not isinstance(snapshots, list) or not snapshots:
                        raise ValueError(
                            "Export must be a nonempty array of atomic snapshots"
                        )
                    # Validate the whole export before any clean commit.
                    for snapshot in snapshots:
                        validate_snapshot(snapshot, source["id"])
                    for snapshot in snapshots:
                        outcome["imported"] += retain(root, source["id"], snapshot)
                    outcome["status"] = "ok"
                except Exception as exc:
                    outcome.update(status="failed", error=redact_sensitive_text(exc))
        outcomes.append(outcome)
    health = dict(
        finishedAt=utc_now(),
        status="partial"
        if any(o["status"] == "failed" for o in outcomes)
        else "ok"
        if any(o["status"] == "ok" for o in outcomes)
        else "unavailable",
        sources=outcomes,
    )
    atomic_write_json(health, root / "state/contract_prices_health.json")
    return health


# Calculations -----------------------------------------------------------------------------
def synchronized(legs, snapshot, skew):
    if not legs or any(row is None or row["price"] is None for row in legs):
        return "Missing contract price"
    if snapshot["price_type"] == "settlement" and any(
        oil_sessions.is_session(daily(snapshot["trading_date"]), row.get("exchange"))
        is False
        for row in legs
    ):
        return "Exchange did not schedule a new settlement on this date"
    times = [timestamp(row["price_at"]) for row in legs]
    if (max(times) - min(times)).total_seconds() > skew:
        return "Leg timestamps exceed synchronization tolerance"
    if (
        snapshot["price_type"] != "settlement"
        and (timestamp(snapshot["observed_at"]) - min(times)).total_seconds()
        > snapshot["delay_seconds"] + 300
    ):
        return "Quote is too old for the snapshot"
    return None


def product_rows(snapshot, product):
    return sorted(
        [r for r in (snapshot or {}).get("contracts", []) if r["product"] == product],
        key=lambda r: r["delivery_month"],
    )


def regime(value):
    return (
        None
        if value is None
        else "flat"
        if abs(value) < 1e-9
        else "backwardation"
        if value > 0
        else "contango"
    )


def spread_values(snapshot, skew=60):
    groups = {p: product_rows(snapshot, p) for p in PRODUCTS}

    def rank(product, n):
        rows = groups[product]
        return rows[n - 1] if len(rows) >= n else None

    def matching(product, other):
        return next(
            (
                r
                for r in groups[product]
                if other and r["delivery_month"] == other["delivery_month"]
            ),
            None,
        )

    cl, bz = rank("CL", 1), rank("BZ", 1)
    barrel, gallon = "USD/barrel", "USD/gallon"
    definitions = [
        ("cl1_cl2", "CL1 − CL2", [cl, rank("CL", 2)], [1, -1], "calendar", barrel),
        ("cl1_cl3", "CL1 − CL3", [cl, rank("CL", 3)], [1, -1], "calendar", barrel),
        ("cl1_cl4", "CL1 − CL4", [cl, rank("CL", 4)], [1, -1], "calendar", barrel),
        ("cl1_cl6", "CL1 − CL6", [cl, rank("CL", 6)], [1, -1], "calendar", barrel),
        ("cl1_cl12", "CL1 − CL12", [cl, rank("CL", 12)], [1, -1], "calendar", barrel),
        (
            "ho1_ho2",
            "HO1 − HO2",
            [rank("HO", 1), rank("HO", 2)],
            [1, -1],
            "calendar",
            gallon,
        ),
        (
            "rb1_rb2",
            "RB1 − RB2",
            [rank("RB", 1), rank("RB", 2)],
            [1, -1],
            "calendar",
            gallon,
        ),
        ("bz1_bz2", "BZ1 − BZ2", [bz, rank("BZ", 2)], [1, -1], "calendar", barrel),
        (
            "brent1_brent2",
            "ICE Brent1 − Brent2",
            [rank("BRENT", 1), rank("BRENT", 2)],
            [1, -1],
            "calendar",
            barrel,
        ),
        (
            "bz_wti",
            "BZ1 − CL (BZ1 delivery month)",
            [bz, matching("CL", bz)],
            [1, -1],
            "intercommodity",
            barrel,
        ),
        (
            "brent_wti_contract",
            "ICE Brent − WTI (CL front delivery month)",
            [matching("BRENT", cl), cl],
            [1, -1],
            "intercommodity",
            barrel,
        ),
        (
            "ho1_crack",
            "HO1 × 42 − CL1 (front ranks)",
            [rank("HO", 1), cl],
            [42, -1],
            "crack",
            barrel,
        ),
        (
            "rb1_crack",
            "RB1 × 42 − CL1 (front ranks)",
            [rank("RB", 1), cl],
            [42, -1],
            "crack",
            barrel,
        ),
        (
            "ho_crack",
            "HO × 42 − CL (same delivery month)",
            [matching("HO", cl), cl],
            [42, -1],
            "crack",
            barrel,
        ),
        (
            "rb_crack",
            "RB × 42 − CL (same delivery month)",
            [matching("RB", cl), cl],
            [42, -1],
            "crack",
            barrel,
        ),
    ]
    output = []
    for key, name, legs, factors, category, unit in definitions:
        reason = synchronized(legs, snapshot, skew)
        value = None if reason else sum(r["price"] * f for r, f in zip(legs, factors))
        months = {r["delivery_month"] for r in legs if r is not None}
        output.append(
            dict(
                id=key,
                name=name,
                category=category,
                value=value,
                reason=reason,
                unit=unit,
                sameDeliveryMonth=len(months) == 1 if all(legs) else None,
                legs=[
                    None
                    if r is None
                    else dict(
                        contractId=r["contract_id"],
                        deliveryMonth=r["delivery_month"],
                        price=r["price"],
                        priceAt=r["price_at"],
                        multiplier=f,
                        quality=r.get("quality"),
                    )
                    for r, f in zip(legs, factors)
                ],
                quality=leg_quality(legs),
                regime=regime(value) if category == "calendar" else None,
            )
        )
    return output


def leg_quality(legs):
    """Observation quality of a spread: its legs' common quality, 'mixed' when a direct settlement is set against a
    derived one (same session and price field, so still comparable, but labelled), None while a leg is missing."""
    qualities = {r.get("quality") for r in legs if r is not None}
    if not legs or any(r is None for r in legs) or None in qualities:
        return None
    return qualities.pop() if len(qualities) == 1 else "mixed"


def month_offset(first, other):
    a, b = month(first), month(other)
    return (b.year - a.year) * 12 + b.month - a.month


def least_squares(xs, ys, degree):
    """Polynomial coefficients, highest power first (numpy.polyfit convention)."""
    import numpy

    return [float(c) for c in numpy.polyfit(xs, ys, degree)]


def curve_metrics(rows, snapshot, skew):
    """Shape analytics of one product's supplied curve. Every value needs synchronized legs.

    slope        least-squares USD per delivery month over priced contracts (negative = backwardated)
    curvature    2 × quadratic least-squares coefficient: USD per month² (positive = convex)
    butterfly    M1 − 2·M2 + M3
    rollYield    (M1 / M2 − 1) × 365 / days between their expirations, annualized; positive in
                 backwardation, the return from rolling a long position at unchanged prices
    """
    adjacent = []
    for a, b in zip(rows, rows[1:]):
        reason = synchronized([a, b], snapshot, skew) if snapshot else "Missing curve"
        adjacent.append(
            dict(
                near=a["contract_id"],
                far=b["contract_id"],
                value=None if reason else a["price"] - b["price"],
                reason=reason,
            )
        )
    priced = [r for r in rows if r["price"] is not None]
    reason = (
        synchronized(priced, snapshot, skew) if snapshot and priced else "Missing curve"
    )
    xs = (
        [month_offset(rows[0]["delivery_month"], r["delivery_month"]) for r in priced]
        if rows
        else []
    )
    ys = [r["price"] for r in priced]
    slope = least_squares(xs, ys, 1)[0] if not reason and len(priced) >= 3 else None
    curvature = (
        2 * least_squares(xs, ys, 2)[0] if not reason and len(priced) >= 4 else None
    )
    front = rows[:3]
    fly_reason = (
        synchronized(front, snapshot, skew)
        if snapshot and len(front) == 3
        else "Missing front three contracts"
    )
    butterfly = (
        None
        if fly_reason
        else front[0]["price"] - 2 * front[1]["price"] + front[2]["price"]
    )
    roll = None
    if (
        len(rows) >= 2
        and snapshot
        and not synchronized(rows[:2], snapshot, skew)
        and rows[1]["price"] > 0
        and rows[0]["price"] > 0
    ):
        days = (
            daily(rows[1]["expiration_date"]) - daily(rows[0]["expiration_date"])
        ).days
        roll = (
            (rows[0]["price"] / rows[1]["price"] - 1) * 365 / days if days > 0 else None
        )
    return dict(
        adjacent=adjacent,
        slope=slope,
        curvature=curvature,
        butterfly=butterfly,
        rollYield=roll,
        metricsReason=reason if slope is None and len(priced) >= 3 else None,
    )


LIVE_STALE_SECONDS = 300  # a polled feed: no newer quote for five minutes


def live_stale_after(primary):
    """Seconds without a newer live observation before the curve is stale: the collector's cadence while the market
    is open plus five minutes (the IBKR futures job runs every 15 minutes), else LIVE_STALE_SECONDS."""
    minutes = ((primary or {}).get("schedule") or {}).get("open_interval_minutes")
    return int(minutes * 60 + LIVE_STALE_SECONDS) if minutes else LIVE_STALE_SECONDS


def market_closed_window(
    snapshot, live_stale_seconds=LIVE_STALE_SECONDS, closed_interval_minutes=180
):
    """When CME Globex closed while this live/delayed quote was still current, the closure that follows it:
    dict(closedAt, reopensAt, until), else None (a settlement, or the quote went stale before any close).

    Uses the exchange calendar of pricing/ibkr_futures.globex_open (weekends, the 17:00-18:00 break, holiday
    closures and 13:30 holiday halts). ``until`` ends the grace: the earlier of the reopen plus the live staleness
    allowance (a fresh quote is due by then) and the moment this session's final settlement is collectible (its
    close field is attributed from 18:00 New York on the trading date) plus one closed-market collector interval
    and five minutes. A quote still presented after ``until`` is stale: the collector missed a live quote or the
    settlement."""
    if not snapshot or snapshot["price_type"] == "settlement":
        return None
    if any(
        r["exchange"] in oil_sessions.ICE_EXCHANGES
        for r in snapshot.get("contracts", [])
    ):
        return None
    observed = timestamp(snapshot["observed_at"])
    limit = (
        observed
        + timedelta(seconds=snapshot.get("delay_seconds") or 0)
        + timedelta(seconds=live_stale_seconds)
    )
    minute = observed.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while minute <= limit and cme_calendar.globex_open(minute):
        minute += timedelta(minutes=1)
    if minute > limit:
        return None
    closed, reopen = minute, minute
    for _ in range(7 * 24 * 60):  # longest closure: a holiday weekend
        if cme_calendar.globex_open(reopen):
            break
        reopen += timedelta(minutes=1)
    collectible = datetime.combine(
        daily(snapshot["trading_date"]),
        time(cme_calendar.SESSION_ROLLOVER_HOUR),
        cme_calendar.NEW_YORK,
    ).astimezone(timezone.utc)
    until = min(
        reopen + timedelta(seconds=live_stale_seconds),
        collectible
        + timedelta(minutes=closed_interval_minutes, seconds=LIVE_STALE_SECONDS),
    )
    iso = lambda moment: moment.isoformat().replace("+00:00", "Z")
    return dict(closedAt=iso(closed), reopensAt=iso(reopen), until=iso(until))


def settlement_stale_at(snapshot):
    """Earliest fifth subsequent settlement window across the products in the curve."""
    day = daily(snapshot["trading_date"])
    products = {r["product"] for r in snapshot.get("contracts", [])} or {"CL"}
    cutoffs = []
    for product in products:
        exchange = PRODUCTS[product][1]
        dates = oil_sessions.session_dates(day, (exchange,), timedelta(days=1))
        if fifth := next(islice(dates, 4, None), None):
            cutoffs.append(oil_sessions.settlement_end(fifth, product, exchange))
    return min(cutoffs) if len(cutoffs) == len(products) else None


def freshness(snapshot, now, live_stale_seconds=LIVE_STALE_SECONDS, closed=None):
    """current | closed | stale | unavailable. ``closed``: a live/delayed quote older than its allowance that was
    current when CME Globex closed, while the market is still inside ``market_closed_window`` (the last quote of the
    session, not a live price). Daily curves age by their products’ settlement schedules."""
    if not snapshot:
        return "unavailable"
    if snapshot["price_type"] == "settlement":
        cutoff = settlement_stale_at(snapshot)
        return "stale" if cutoff is None or now >= cutoff else "current"
    age = (now - timestamp(snapshot["observed_at"])).total_seconds()
    if age <= snapshot["delay_seconds"] + live_stale_seconds:
        return "current"
    if closed and timestamp(closed["closedAt"]) <= now < timestamp(closed["until"]):
        return "closed"
    return "stale"


def dashboard_freshness(dashboard, now):
    """The published dashboard's freshness re-evaluated at ``now`` (its ``status`` is as of preparation)."""
    if not dashboard:
        return "unavailable"
    return freshness(
        dashboard.get("latest"),
        now,
        dashboard.get("liveStaleAfterSeconds") or LIVE_STALE_SECONDS,
        dashboard.get("marketClosed"),
    )


def coverage_note(product, latest, status, closed=None):
    """Coverage state/reason of a priced product whose current curve is stale or from before a market close."""
    if status == "stale":
        return dict(
            state="stale",
            reason=f"Latest {product} curve is from {latest['trading_date']}"
            f" ({latest['price_type']}); no newer observation was retained",
        )
    if status == "closed":
        return dict(
            state="closed",
            reason=f"CME Globex closed at {closed['closedAt']}: the {product} curve is the last "
            f"{latest['price_type']} quote of the {latest['trading_date']} session, not a live "
            f"price; the final settlement is due by {closed['until']}",
        )
    return None


def coverage(
    product,
    latest,
    daily_rows,
    snapshots,
    collector,
    now,
    live_stale_seconds=LIVE_STALE_SECONDS,
    closed=None,
):
    """Explicit data state of one product's curve, so a missing or degraded curve says why.

    state: live | settlement | derived_settlement | mixed (the current curve's quality), or stale (the current curve is
    older than the freshness rule), closed (the last quote before a CME Globex close, inside ``market_closed_window``),
    not_entitled (the collector's last run had no market-data permission),
    not_collected (no retained observation at all), unavailable (retained before, absent from the current curve)."""
    settled = [
        s
        for s in daily_rows
        if any(
            r["product"] == product and r["price"] is not None for r in s["contracts"]
        )
    ]
    live = [
        s
        for s in snapshots
        if s["price_type"] != "settlement"
        and any(
            r["product"] == product and r["price"] is not None for r in s["contracts"]
        )
    ]
    rows = [r for r in product_rows(latest, product) if r["price"] is not None]
    collected = (collector.get("products") or {}).get(product)
    last = settled[-1] if settled else None
    out = dict(
        latestSettlement=last and last["trading_date"],
        settlementQuality=last
        and next(r["quality"] for r in last["contracts"] if r["product"] == product),
        latestLive=live[-1]["observed_at"] if live else None,
        collectorStatus=collected,
        collectorRun=collector.get("lastRun"),
        transfer=collector.get("transfer"),
    )
    if rows:
        qualities = {r.get("quality") for r in rows}
        state = qualities.pop() if len(qualities) == 1 else "mixed"
        note = coverage_note(
            product, latest, freshness(latest, now, live_stale_seconds, closed), closed
        )
        if note:
            out.update(note)
        else:
            out.update(
                state=state,
                reason=None
                if state != "derived_settlement"
                else f"{product} settlement is the options-collector fallback (only the futures it quoted)",
            )
    elif collected == "not_entitled":
        out.update(
            state="not_entitled",
            reason=f"IBKR reported no market-data permission for {product} on the last run",
        )
    elif not settled and not live:
        out.update(
            state="not_collected",
            reason=f"No {product} curve retained: the futures job has not delivered this product"
            + (f" (last collector status: {collected})" if collected else ""),
        )
    else:
        out.update(
            state="unavailable",
            reason=f"{product} is absent from the current curve"
            + (f"; last settlement {last['trading_date']}" if last else ""),
        )
    return out


def baseline_dates(latest, exchanges):
    """Expected comparison dates even when the provider missed a settlement."""
    dates = {}
    if latest:
        day = daily(latest["trading_date"])
        sessions = oil_sessions.session_dates(day, exchanges, timedelta(days=-1))
        dates = {
            i: session.isoformat()
            for i, session in enumerate(islice(sessions, max(HORIZONS.values())), 1)
        }
    return {label: dates.get(n) for label, n in HORIZONS.items()}


def contract_series(daily_rows, product, contract_id):
    """Final settlements of ONE dated contract, regardless of its rank on each date."""
    return [
        (s["trading_date"], r["price"])
        for s in daily_rows
        for r in s["contracts"]
        if r["product"] == product and r["contract_id"] == contract_id
    ]


def front_history(daily_rows, product, rank=1):
    """Canonical rank-n settlement history: actual contract per date and a roll flag.

    Levels are descriptive; a roll changes the contract, so differences across a roll are
    not returns. Use ``contract_series`` for same-contract returns (e.g. RV)."""
    history = []
    for snapshot in daily_rows:
        rows = product_rows(snapshot, product)
        if len(rows) < rank:
            continue
        row = rows[rank - 1]
        history.append(
            dict(
                date=snapshot["trading_date"],
                contractId=row["contract_id"],
                deliveryMonth=row["delivery_month"],
                expirationDate=row["expiration_date"],
                value=row["price"],
                roll=bool(history and history[-1]["contractId"] != row["contract_id"]),
            )
        )
    return history


def realized_volatility(daily_rows, product, contract_id, latest_date):
    """20 daily same-contract log returns; sample SD × √252 × 100. Needs 21 positive settlements."""
    exchange = PRODUCTS[product][1]
    end = daily(latest_date)
    if not oil_sessions.is_session(end, exchange):
        return None
    dates = oil_sessions.session_dates(
        end, (exchange,), timedelta(days=-1), include_start=True
    )
    prices = dict(contract_series(daily_rows, product, contract_id))
    window = [prices.get(day.isoformat()) for day in islice(dates, 21)]
    if len(window) != 21 or any(
        v is None or not math.isfinite(v) or v <= 0 for v in window
    ):
        return None
    logs = [math.log(price) for price in window]
    returns = [newer - older for newer, older in zip(logs, logs[1:])]
    return statistics.stdev(returns) * math.sqrt(252) * 100


def snapshot_provenance(snapshot):
    """(method, quality) of a retained snapshot. Snapshots written before provenance was recorded are recognised by
    their basis text: the options-close backfill said so in ``settlement_basis``."""
    recorded = snapshot.get("provenance") or {}
    if recorded.get("method") in METHODS:
        return recorded["method"], recorded.get("quality") or METHODS[
            recorded["method"]
        ]
    if snapshot["price_type"] != "settlement":
        return "futures_quote", "live"
    if "options-collector" in (snapshot.get("settlement_basis") or ""):
        return "options_underlying_close", "derived_settlement"
    return "futures_close", "settlement"


def mark_rows(snapshot, method, quality, extra=None):
    return [
        {**r, "method": method, "quality": quality, **(extra or {})}
        for r in snapshot["contracts"]
    ]


def select_settlements(envelopes):
    """One settlement curve per trading date, assembled per product from the best available observation.

    Per (session, product) the candidate with priced contracts and the highest ``QUALITY_RANK`` wins; within one
    quality the latest capture (a revision) wins. So a derived fallback fills a session or product the direct
    collection lacks, but never replaces a direct settlement, whichever arrived last. Every row names its ``method``
    and ``quality``; ``provenance.products`` names the capture each product came from."""
    sessions = {}
    for envelope in envelopes:
        sessions.setdefault(envelope["snapshot"]["trading_date"], []).append(envelope)
    result = []
    for trading_date, candidates in sessions.items():
        picks = {}
        for envelope in candidates:
            snapshot = envelope["snapshot"]
            method, quality = snapshot_provenance(snapshot)
            for product in {r["product"] for r in snapshot["contracts"]}:
                rows = [r for r in snapshot["contracts"] if r["product"] == product]
                key = (
                    any(r["price"] is not None for r in rows),
                    QUALITY_RANK.get(quality, 0),
                    envelope["capturedAt"],
                    envelope["sha256"],
                )
                if product not in picks or key > picks[product][0]:
                    picks[product] = (key, envelope, method, quality, rows)
        best = (
            max(picks.values(), key=lambda p: p[0][1:])[1]["snapshot"]
            if picks
            else candidates[-1]["snapshot"]
        )
        contracts, fronts, provenance = [], {}, {}
        for product in sorted(picks):
            _, envelope, method, quality, rows = picks[product]
            contracts += [{**r, "method": method, "quality": quality} for r in rows]
            fronts[product] = envelope["snapshot"]["front_months"][product]
            provenance[product] = dict(
                method=method,
                quality=quality,
                capturedAt=envelope["capturedAt"],
                sha256=envelope["sha256"],
                transfer=envelope.get("transfer"),
            )
        qualities = {p["quality"] for p in provenance.values()}
        composite = {
            k: v
            for k, v in best.items()
            if k not in ("contracts", "front_months", "provenance", "products")
        }
        composite.update(
            contracts=contracts,
            front_months=fronts,
            quality=qualities.pop() if len(qualities) == 1 else "mixed",
            provenance=dict(products=provenance),
        )
        result.append(composite)
    return result


def load_snapshots(root, primary, now):
    retained = []
    if primary and primary.get("enabled") and entitled(primary):
        paths = retained_paths(root, primary["id"], primary.get("intraday_days", 2))
        for _, envelope in readable_envelopes(root, paths):
            validate_snapshot(envelope["snapshot"], primary["id"], now)
            retained.append(envelope)
    ordered = sorted(retained, key=lambda r: (r["capturedAt"], r["sha256"]))
    settlements = select_settlements(
        [e for e in ordered if e["snapshot"]["price_type"] == "settlement"]
    )
    # Quote revisions replace the same observation only in presentation; all captures survive.
    revisions = {}
    for envelope in ordered:
        s = envelope["snapshot"]
        if s["price_type"] != "settlement":
            method, quality = snapshot_provenance(s)
            revisions[(s["observed_at"], s["price_type"], s["price_field"])] = dict(
                s,
                contracts=mark_rows(s, method, quality),
                quality=quality,
                provenance=dict(
                    s.get("provenance") or {}, transfer=envelope.get("transfer")
                ),
            )
    return sorted(
        settlements + list(revisions.values()),
        key=lambda s: timestamp(s["observed_at"]),
    )


def current_snapshot(snapshots, now, max_live_age):
    """The curve presented as current: the newest live capture while it is at most ``max_live_age`` seconds old,
    otherwise the newest settlement. A collector that stopped (or a transfer outage) therefore falls back to the last
    final settlement instead of presenting an hours-old quote; with no settlement at all the old quote stays, stale."""
    if not snapshots:
        return None
    newest = snapshots[-1]
    if (
        newest["price_type"] == "settlement"
        or (now - timestamp(newest["observed_at"])).total_seconds() <= max_live_age
    ):
        return newest
    return next(
        (s for s in reversed(snapshots) if s["price_type"] == "settlement"), newest
    )


def limitation(primary, latest):
    if not primary or not primary.get("enabled") or not entitled(primary):
        return "No entitled contract feed configured"
    if latest:
        return None
    if primary.get("type") == "ibkr":
        return "No IBKR futures curve retained yet: run python -m scripts.sync_options --job futures with TWS/IB Gateway open"
    return "The configured source has no retained contract observations"


def record_collector_health(root):
    """Refresh every IBKR source in state/contract_prices_health.json from its own collector state.

    The IBKR job republishes with --prepare-only, which never runs ``collect``; without this the
    import health (read by prepare_dashboard and frontend/server/markets/pricing.ts) reports the run before it."""
    root = Path(root)
    config = source_config(root)
    path = root / "state/contract_prices_health.json"
    try:
        health = json.loads(path.read_text())
    except FileNotFoundError:
        health = {}
    live = [
        dict(source=s["id"], **collector_outcome(root, s))
        for s in config["sources"]
        if s.get("type") == "ibkr" and s.get("enabled") and entitled(s)
    ]
    if not live:
        return health
    ids = {o["source"] for o in live}
    sources = [
        o for o in health.get("sources", []) if o.get("source") not in ids
    ] + live
    runs = [
        t for t in [health.get("finishedAt")] + [o.get("lastRun") for o in live] if t
    ]
    health = dict(
        health,
        sources=sources,
        finishedAt=max(runs, key=timestamp) if runs else None,
        status="partial"
        if any(o["status"] == "failed" for o in sources)
        else "ok"
        if any(o["status"] == "ok" for o in sources)
        else "unavailable",
    )
    atomic_write_json(health, path)
    return health


def dashboard_curve_regime(spreads, latest, baseline):
    by_id = {spread["id"]: spread for spread in spreads}
    current_front = next((r["price"] for r in product_rows(latest, "CL")), None)
    prior_front = next((r["price"] for r in product_rows(baseline, "CL")), None)
    current, previous = {}, {}
    for key, _, months in CURVE_SPREADS:
        spread = by_id[key]
        day = spread["changes"]["1D"]
        value = spread["value"]
        current[key], _ = curve_structure(value, months, current_front)
        if value is not None and day["value"] is not None and not day["roll"]:
            previous[key], _ = curve_structure(
                value - day["value"], months, prior_front
            )
    return dict(
        current=curve_regime(current),
        previous=curve_regime(previous),
        baselineDate=(baseline or {}).get("trading_date"),
        importantChangeUsd=CURVE_RULES["important_change_usd"]["1D"],
    )


def spread_histories(daily_rows, skew):
    """Settlement history of each spread: value, actual legs and a roll flag per trading date."""
    histories = {}
    for snapshot in daily_rows:
        for spread in spread_values(snapshot, skew):
            history = histories.setdefault(spread["id"], [])
            legs = leg_contracts(spread)
            history.append(
                dict(
                    date=snapshot["trading_date"],
                    value=spread["value"],
                    legs=legs,
                    roll=bool(history and history[-1]["legs"] != legs),
                    reason=spread["reason"],
                )
            )
    return histories


def leg_contracts(spread):
    return [leg["contractId"] if leg else None for leg in spread["legs"]]


def trailing_values(points, end, days):
    """Available values of the ``days`` calendar days up to ``end``; ``points`` end there."""
    start = end - timedelta(days=days)
    return [
        p["value"]
        for p in points
        if p["value"] is not None and daily(p["date"]) > start
    ]


def add_spread_statistics(spread, history, current_day, baselines):
    """Add settlement history, percentiles, seasonality and changes since each baseline date."""
    for i, point in enumerate(history):
        sample = trailing_values(history[: i + 1], daily(point["date"]), 1826)
        point["sampleCount"] = len(sample)
        point["percentile5y"] = percentile(point["value"], sample, 252)
    window = [p for p in history if daily(p["date"]) <= current_day]
    five_years = trailing_values(window, current_day, 1826)
    year = trailing_values(window, current_day, 365)
    spread.update(
        history=history,
        sampleCount=len(five_years),
        percentile5y=percentile(spread["value"], five_years, 252),
        percentile1y=percentile(spread["value"], year, 60),
        sampleCount1y=len(year),
        changes=spread_changes(spread, history, baselines),
        seasonality=[
            dict(month=m, mean=statistics.mean(values), count=len(values))
            for m in range(1, 13)
            if (
                values := [
                    p["value"]
                    for p in history
                    if p["value"] is not None and daily(p["date"]).month == m
                ]
            )
        ],
    )


def spread_changes(spread, history, baselines):
    by_date = {p["date"]: p for p in history}
    legs = leg_contracts(spread)
    changes = {}
    for label, target in baselines.items():
        point = by_date.get(target)
        value = (
            None
            if point is None or point["value"] is None or spread["value"] is None
            else spread["value"] - point["value"]
        )
        changes[label] = dict(
            baselineDate=target,
            value=value,
            roll=bool(point and point["legs"] != legs),
            reason=None
            if value is not None
            else "Settlement calendar unavailable"
            if target is None
            else "Spread unavailable at baseline or now",
        )
    return changes


def contract_changes(rows, latest, baselines, settlements, skew):
    """Same-contract price changes of one product's curve since each baseline settlement."""
    changes = {}
    for label, target in baselines.items():
        baseline = settlements.get(target)
        prior = {r["contract_id"]: r for r in (baseline or {}).get("contracts", [])}
        values = []
        for row in rows:
            previous = prior.get(row["contract_id"])
            reason = synchronized([row], latest, skew) or (
                "Settlement calendar unavailable"
                if target is None
                else "Settlement observation missing at baseline"
                if baseline is None
                else "Contract absent at baseline"
                if previous is None
                else synchronized([previous], baseline, skew)
            )
            values.append(
                dict(
                    contractId=row["contract_id"],
                    value=None if reason else row["price"] - previous["price"],
                    reason=reason,
                )
            )
        changes[label] = dict(
            sessions=HORIZONS[label], baselineDate=target, values=values
        )
    return changes


def curve_shape(rows):
    """Direction of a synchronized curve of at least two contracts."""
    steps = [a["price"] - b["price"] for a, b in zip(rows, rows[1:])]
    if all(abs(step) < 1e-9 for step in steps):
        return "flat"
    if all(step >= 0 for step in steps):
        return "backwardation"
    if all(step <= 0 for step in steps):
        return "contango"
    return "mixed"


def product_curve(product, latest, baselines, settlements, skew):
    name, _, unit = PRODUCTS[product]
    rows = product_rows(latest, product)
    pair = rows[:2]
    front_spread = (
        pair[0]["price"] - pair[1]["price"]
        if len(pair) == 2 and not synchronized(pair, latest, skew)
        else None
    )
    reason = synchronized(rows, latest, skew) if latest else "Missing curve"
    return dict(
        product=product,
        name=name,
        unit=unit,
        contracts=rows,
        available=sum(r["price"] is not None for r in rows),
        target=len(rows) or 12,
        complete12=len(rows) >= 12 and all(r["price"] is not None for r in rows[:12]),
        frontRegime=regime(front_spread),
        frontSpread=front_spread,
        shape="unavailable" if reason or len(rows) < 2 else curve_shape(rows),
        reason=reason,
        changes=contract_changes(rows, latest, baselines, settlements, skew),
        availability=((latest or {}).get("products") or {}).get(product),
        **curve_metrics(rows, latest, skew),
    )


def indicator_volatility(indicator, latest, daily_rows):
    """An imported indicator: an external benchmark. Our CL options IV lives in options/volatility."""
    history = [
        dict(date=s["trading_date"], **r)
        for s in daily_rows
        for r in s.get("indicators", [])
        if r["id"] == indicator
    ]
    current = next(
        (r for r in (latest or {}).get("indicators", []) if r["id"] == indicator), None
    )
    if (
        current
        and latest["price_type"] != "settlement"
        and (
            timestamp(latest["observed_at"]) - timestamp(current["price_at"])
        ).total_seconds()
        > latest["delay_seconds"] + 300
    ):
        current = {
            **current,
            "value": None,
            "reason": "Indicator timestamp is too old for this snapshot",
        }
    return dict(
        id=indicator,
        current=current,
        history=history,
        category=EXTERNAL_BENCHMARK,
        canonical=CANONICAL_OVX if indicator == "OVX" else None,
        note=f"30-day USO ETF options implied volatility; not CL options IV. Daily OVX is unavailable. FRED provenance for retained history is {CANONICAL_OVX}. This slot requires an entitled intraday export."
        if indicator == "OVX"
        else "Provider supplied options-implied volatility; entitlement required",
    )


def front_volatility(curve, daily_rows):
    """Realized volatility of ONE dated contract (the current front), never a rolled front series."""
    product = curve["product"]
    front = next(iter(curve["contracts"]), None)
    session = None
    if daily_rows:
        sessions = oil_sessions.session_dates(
            daily(daily_rows[-1]["trading_date"]),
            (PRODUCTS[product][1],),
            timedelta(days=-1),
            include_start=True,
        )
        session = next(sessions, None)
    as_of = session.isoformat() if session else None
    return dict(
        id=f"{product}_RV20",
        value=realized_volatility(daily_rows, product, front["contract_id"], as_of)
        if front and as_of
        else None,
        contractId=front["contract_id"] if front else None,
        category=REALIZED,
        asOf=as_of,
        note="20 daily same-contract log returns; sample SD × √252 × 100. Requires 21 positive final settlements on consecutive exchange sessions.",
    )


def selectable_curves(snapshots, daily_rows, skew):
    """Every daily settlement plus the most recent intraday captures; unsynchronized curves are not charted."""
    intraday = [s for s in snapshots if s["price_type"] != "settlement"]
    presentation = []
    for snapshot in sorted(
        daily_rows + intraday[-INTRADAY_PRESENTED:],
        key=lambda s: timestamp(s["observed_at"]),
    ):
        warnings = {
            p: synchronized(
                [r for r in product_rows(snapshot, p) if r["price"] is not None],
                snapshot,
                skew,
            )
            for p in PRODUCTS
        }
        presentation.append(
            {
                **snapshot,
                "curve_warnings": warnings,
                "contracts": [
                    {**r, "chart_price": None if warnings[r["product"]] else r["price"]}
                    for r in snapshot["contracts"]
                ],
            }
        )
    return presentation


def prepare_dashboard(root, as_of=None):
    root = Path(root)
    now = as_of or datetime.now(timezone.utc)
    config = source_config(root)
    primary = next(
        (s for s in config["sources"] if s["id"] == config.get("primary_source")), None
    )
    snapshots = load_snapshots(root, primary, now)
    latest = current_snapshot(
        snapshots, now, (primary or {}).get("live_max_age_seconds", 1800)
    )
    stale_after = live_stale_after(primary)
    closed = market_closed_window(
        latest,
        stale_after,
        ((primary or {}).get("schedule") or {}).get("closed_interval_minutes", 180),
    )
    # Keep history for different quote bases separate. Daily statistics take one final
    # settlement snapshot per trading date. Intraday snapshots never inflate samples.
    settlements = {
        s["trading_date"]: s for s in snapshots if s["price_type"] == "settlement"
    }
    daily_rows = [settlements[d] for d in sorted(settlements)]
    skew = config.get("max_quote_skew_seconds", 60)
    base_dates = {
        exchanges: baseline_dates(latest, exchanges)
        for exchanges in (("NYMEX",), ("ICE",), ("ICE", "NYMEX"))
    }
    spreads = spread_values(latest or {"contracts": []}, skew)
    histories = spread_histories(daily_rows, skew)
    current_day = daily(latest["trading_date"]) if latest else now.date()
    for spread in spreads:
        exchanges = SPREAD_EXCHANGES.get(spread["id"], ("NYMEX",))
        add_spread_statistics(
            spread, histories.get(spread["id"], []), current_day, base_dates[exchanges]
        )
    curves = [
        product_curve(product, latest, base_dates[(exchange,)], settlements, skew)
        for product, (_, exchange, _) in PRODUCTS.items()
    ]
    volatility = [
        indicator_volatility(indicator, latest, daily_rows)
        for indicator in sorted(INDICATORS)
    ] + [front_volatility(curve, daily_rows) for curve in curves]
    try:
        health = json.loads((root / "state/contract_prices_health.json").read_text())
    except FileNotFoundError:
        health = {"status": "unavailable"}
    collector = next(
        (
            o
            for o in health.get("sources", [])
            if o.get("source") == (primary or {}).get("id")
        ),
        {},
    )
    for curve in curves:
        curve["coverage"] = coverage(
            curve["product"],
            latest,
            daily_rows,
            snapshots,
            collector,
            now,
            stale_after,
            closed,
        )
    fronts = {
        p: front_history(daily_rows, p)
        for p in PRODUCTS
        if any(product_rows(s, p) for s in daily_rows)
    }
    cutoff = (
        settlement_stale_at(latest)
        if latest and latest["price_type"] == "settlement"
        else None
    )
    return dict(
        generatedAt=utc_now(),
        status=freshness(latest, now, stale_after, closed),
        liveStaleAfterSeconds=stale_after,
        marketClosed=closed,
        settlementStaleAt=cutoff.isoformat() if cutoff else None,
        curveRegime=dashboard_curve_regime(
            spreads, latest, settlements.get(base_dates[("NYMEX",)]["1D"])
        ),
        source=(primary or {}).get("id"),
        sourceType=(primary or {}).get("type", "export"),
        latest=latest,
        curves=curves,
        snapshots=selectable_curves(snapshots, daily_rows, skew),
        spreads=spreads,
        volatility=volatility,
        health=health,
        frontHistory=fronts,
        settlementSessions=len(daily_rows),
        sources=[
            dict(id=s["id"], enabled=s.get("enabled", False), entitled=entitled(s))
            for s in config["sources"]
        ],
        synchronizationSeconds=skew,
        limitation=limitation(primary, latest),
        historyNote="Final daily settlements only in spread statistics. Rolling rank levels retain actual legs and roll flags; "
        "changes compare identical contracts against the 1st/5th/20th/60th prior scheduled settlement session shared by the legs. "
        "Percentiles: trailing 5Y needs 252 settlements, trailing 1Y needs 60. Seasonality uses all retained settlement history.",
    )


def settlement_history(root, product, rank=None, contract_id=None):
    """Downstream accessor for the canonical dated-contract settlement history.

    Reads ``data/derived/pricing/contract_history.csv`` written by pricing/build.py. Select a
    rank (rolling front series with its actual contract per date) or ONE contract (returns)."""
    path = Path(root) / "data/derived/pricing/contract_history.csv"
    rows = []
    for row in read_data_rows(path):
        if (
            row["product"] != product
            or (rank is not None and int(row["rank"]) != rank)
            or (contract_id is not None and row["contract_id"] != contract_id)
        ):
            continue
        rows.append(
            dict(
                row,
                rank=int(row["rank"]),
                settlement=float(row["settlement"]) if row["settlement"] else None,
            )
        )
    return sorted(rows, key=lambda r: (r["date"], r["rank"]))

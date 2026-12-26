"""Market-state dimensions: curve, products, options, volatility and macro.

Each dimension is classified from named observations with fixed, saved thresholds. A
dimension returns its regime, confidence, the observations that caused the classification,
important changes, missing evidence and freshness. Nothing here is collapsed into one score.
Curve and products reuse the existing calculation/aggregation rules; options, volatility and
macro describe regimes and do not cast bullish/bearish votes.
"""

import json
import math

from backend.analytics.assessment.calculations import (
    calculate,
    finite,
)
from backend.analytics.assessment.context import freeze
from backend.analytics.assessment.data import energy_ref, verified
from backend.markets.pricing.curve_regime import CURVE_SPREADS
from backend.markets.pricing.curve_regime import curve_regime as curve_regime
from backend.markets.pricing.curve_regime import curve_structure as curve_structure
from backend.storage.path_io import data_exists, read_data_rows

from .market_state_derivatives import (
    GAMMA_REGIME_LABELS as GAMMA_REGIME_LABELS,
    options_dimension as options_dimension,
    put_call_label as put_call_label,
    skew_label as skew_label,
    vol_regime as vol_regime,
    volatility_dimension as volatility_dimension,
)
from .market_state_evidence import (
    NAMES as NAMES,
    RULES as RULES,
    TITLES as TITLES,
    age_days as age_days,
    clean as clean,
    dimension as dimension,
    fmt as fmt,
    freshness_label as freshness_label,
    freshness_summary as freshness_summary,
    missing as missing,
    observation as observation,
    series_points as series_points,
    session_change as session_change,
    trailing_percentile as trailing_percentile,
)
from .market_state_macro import (
    MACRO as MACRO,
    macro_dimension as macro_dimension,
    macro_label as macro_label,
    macro_signal as macro_signal,
    macro_source as macro_source,
)
from .market_state_physical import (
    choose_crack as choose_crack,
    curve_dimension as curve_dimension,
    products_dimension as products_dimension,
)


def macro_points(root, series_id, name, inputs, objects, errors, as_of):
    """Load current catalog history or the current values captured by the cutoff."""
    from .market_state_evidence import witnessed_by

    if not macro_source(series_id):
        return []  # Retained FRED copies are never current assessment inputs.
    try:
        path = root / "data/clean/us_macro" / f"{name}.csv"
        if not data_exists(path):
            return []
        points = []
        for r in read_data_rows(path):
            if as_of and (
                not witnessed_by(r.get("first_seen_at"), as_of)
                or r["observation_date"] > as_of.isoformat()
            ):
                continue
            try:
                value = float(r.get(series_id) or "")
            except ValueError:
                value = None
            points.append(
                dict(
                    date=r["observation_date"],
                    value=value if value is not None and math.isfinite(value) else None,
                )
            )
        freeze(
            root,
            "macro/" + series_id,
            dict(
                source=str(path.relative_to(root)), series_id=series_id, points=points
            ),
            inputs,
            objects,
        )
        return points
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(dict(id="macro/" + series_id, error=str(exc)))
        return []


def options_payload(root, as_of):
    """Read-only calls into the existing options analytics; outputs are frozen with the assessment."""
    try:
        from backend.markets.options.api import ApiError, run
        from backend.markets.options.store import default_path
        from backend.markets.options.store import exists as options_exists
    except ImportError as exc:
        return dict(
            status="unavailable", reason=f"Options analytics unavailable: {exc}"
        )
    path = default_path(
        root
    )  # legacy locator of the root's backend.markets.options.duckdb (options/store.py); no file is opened
    if not options_exists(path):
        return dict(
            status="unavailable",
            reason="No options database: run sync_options.py with TWS / IB Gateway",
        )
    cutoff = f"{as_of.isoformat()}T23:59:59Z"

    def call(endpoint, params):
        try:
            return run(endpoint, params, db_path=path)
        except ApiError as exc:
            return dict(status="no_data", reason=str(exc))

    contracts = call("gamma-contracts", dict(as_of=cutoff))
    flip = call("gamma-flip-history", dict(rank=1, end=as_of.isoformat()))
    focus = dict(
        reason="No monthly option expiry with ≥7 days to expiry and a snapshot"
    )
    for future in call("futures", dict(on=as_of.isoformat())).get("futures") or []:
        if future.get("expired"):
            continue
        expiries = (
            call(
                "expiries", dict(future=future["local_symbol"], on=as_of.isoformat())
            ).get("expiries")
            or []
        )
        pick = next(
            (
                e
                for e in expiries
                if e.get("monthly")
                and (e.get("dte") or 0) >= 7
                and e.get("latest_snapshot")
            ),
            None,
        )
        if pick:
            focus = dict(
                future=future["local_symbol"],
                expiry=pick["expiry"],
                trading_class=pick["trading_class"],
                dte=pick["dte"],
                reason=None,
            )
            break
    overview = movers = None
    if focus.get("future"):
        params = {
            "future": focus["future"],
            "expiry": focus["expiry"],
            "class": focus["trading_class"],
            "as_of": cutoff,
        }
        overview = call("overview", params)
        movers = call(
            "movers",
            dict(params, metrics=",".join(RULES["options"]["movers"]), limit=3),
        )
    payload = dict(
        status="ok",
        contracts=contracts,
        flip_history=flip,
        focus=focus,
        overview=overview,
        movers=movers,
        definitions=dict((contracts or {}).get("definitions") or {}),
    )
    return clean(json.loads(json.dumps(payload, default=str)))


def _load_live_curve(directory, ref, inputs, objects, errors, as_of):
    from .market_state_evidence import witnessed_by

    live = None
    if ref:
        try:
            dashboard = verified(directory, ref)
            inputs["pricing/curve_contracts"] = ref["sha256"]
            objects["pricing/curve_contracts"] = dict(
                directory="pricing", file=ref["file"], sha256=ref["sha256"]
            )
            latest = dashboard.get("latest") or {}
            prices = {
                c["rank"]: c["price"]
                for c in latest.get("contracts") or []
                if c.get("product") == "CL"
                and c.get("quote_status") == "two_sided"
                and finite(c.get("price"))
                and ("price_at" not in c or witnessed_by(c["price_at"], as_of))
            }
            if latest.get("price_type") == "live" and prices:
                live = dict(
                    trading_date=latest.get("trading_date"),
                    observed_at=latest.get("observed_at"),
                    prices=prices,
                )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(dict(id="pricing/curve_contracts", error=str(exc)))
    return live


def _product_rows(price, entries, catalog, histories, as_of, inputs, objects, errors):
    rows = []

    def priced(key, title, family):
        payload = price(key)
        entry = entries.get(key) or {}
        meta = dict(
            id="products/" + key,
            title=title,
            source="Pricing",
            frequency="business_daily",
            unit="USD/barrel",
            stale_after_days=10,
            family=family,
            role="vote",
            chart="/pricing?series=" + key,
            sha256=entry.get("sha256"),
            sync_status=entry.get("status", "missing"),
        )
        row = calculate(meta, (payload or {}).get("points", []), as_of, "market")
        row.update(input_key="pricing/" + key, label=row["direction"])
        return row if payload is not None or entry else None

    for family, listed, spot, product in (
        ("Gasoline", "contract_rb1_crack", "nyh_gasoline_crack", "RB"),
        ("Distillate", "contract_ho1_crack", "nyh_diesel_crack", "HO"),
    ):
        a = priced(listed, f"{product}1 crack (listed front ranks)", family)
        b = priced(
            spot,
            f"NYH {'gasoline' if product == 'RB' else 'diesel'} spot crack",
            family,
        )
        chosen = choose_crack(a, b)
        rows.extend(r for r in (a, b) if r is not None)
        if chosen is None:
            rows.append(
                calculate(
                    dict(
                        id=f"products/{product.lower()}_crack",
                        title=f"{product} crack",
                        source="Pricing",
                        frequency="business_daily",
                        unit="USD/barrel",
                        family=family,
                        role="vote",
                    ),
                    [],
                    as_of,
                    "market",
                )
            )
    weekly = {
        s.get("source_series_id"): s
        for s in catalog.get("series", [])
        if s.get("source") == "EIA" and s.get("frequency") == "weekly"
    }
    for code, title, rule, family in (
        ("WGTSTUS1", "US gasoline stocks", "stocks", "Gasoline"),
        ("WGFUPUS2", "US gasoline supplied", "flow", "Gasoline"),
        ("WDISTUS1", "US distillate stocks", "stocks", "Distillate"),
        ("WDIUPUS2", "US distillate supplied", "flow", "Distillate"),
        ("WPULEUS3", "US refinery utilization", "context", "Refining"),
    ):
        s = weekly.get(code)
        role = "context" if rule == "context" else "vote"
        meta = dict(
            s or dict(id="missing-" + code, source="EIA", frequency="weekly", unit=""),
            title=title,
            family=family,
            role=role,
            chart="/oil-market/evidence/" + (s or {}).get("id", ""),
        )
        try:
            if not s:
                raise KeyError(f"EIA weekly {code} is not in the catalog")
            points = histories.load(s)["points"]
            inputs[s["id"]] = s["sha256"]
            objects[s["id"]] = energy_ref(s)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            points = []
            errors.append(dict(id=meta["id"], error=str(exc)))
        row = calculate(meta, points, as_of, rule)
        row["input_key"] = meta["id"]
        rows.append(row)
    return rows


def build(root, catalog, as_of, histories, inputs, objects):
    errors = []
    directory = root / "data/derived/pricing"
    pricing, index = {}, {}
    try:
        index = json.loads((directory / "index.json").read_text())
    except (OSError, ValueError) as exc:
        errors.append(dict(id="pricing/index", error=str(exc)))
    entries = {e["id"]: e for e in index.get("series", [])}

    def price(key):
        entry = entries.get(key)
        if not entry or entry.get("archival"):
            return None
        if key not in pricing:
            try:
                pricing[key] = verified(directory, entry)
                inputs["pricing/" + key] = entry["sha256"]
                objects["pricing/" + key] = dict(
                    directory="pricing", file=entry["file"], sha256=entry["sha256"]
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                pricing[key] = None
                errors.append(dict(id="pricing/" + key, error=str(exc)))
        return pricing[key]

    # Curve: settlement spreads plus the canonical live curve.
    live = _load_live_curve(
        directory,
        (index.get("curves") or {}).get("contracts"),
        inputs,
        objects,
        errors,
        as_of,
    )
    spreads = {
        key: (price("contract_" + key) or {}).get("points")
        for key, _, _ in CURVE_SPREADS
    }
    result = dict(
        curve=curve_dimension(
            spreads, (price("contract_cl1") or {}).get("points"), live, as_of
        )
    )

    # Products: existing calculate() rules, one crack per product, product families.
    product_rows = _product_rows(
        price, entries, catalog, histories, as_of, inputs, objects, errors
    )
    result["products"] = products_dimension(product_rows, as_of)

    # Options and volatility: existing analytics outputs, frozen.
    payload = options_payload(root, as_of)
    freeze(root, "options/analytics", payload, inputs, objects)
    result["options"] = options_dimension(payload, as_of)
    vol = None
    try:
        vol = clean(
            json.loads((root / "data/derived/options/volatility_cl.json").read_text())
        )
        freeze(root, "volatility/cl", vol, inputs, objects)
    except (OSError, ValueError) as exc:
        errors.append(dict(id="volatility/cl", error=str(exc)))
    result["volatility"] = volatility_dimension(vol, [], as_of)
    result["macro"] = macro_dimension(
        {
            key: macro_points(root, sid, name, inputs, objects, errors, as_of)
            for key, sid, name, _, _ in MACRO
        },
        as_of,
    )
    return dict(dimensions=result, errors=errors)

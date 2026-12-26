"""JSON API for the Market Intelligence feature.

frontend/server/research/marketIntelligence.ts runs:
  python -m backend.analytics.market_intelligence.api <endpoint> '<json params>'
for each /api/market-intelligence/<endpoint> request and relays the JSON envelope:
  {"ok": true, "data": ...} or {"ok": false, "status": 400|404|503, "error": "..."}.

Python callers can import ``handle`` directly.
"""

import json
import sys
from backend.common.paths import ROOT


ENDPOINTS = (
    "status",
    "drivers",
    "driver",
    "review",
    "scenarios",
    "expectations",
    "scenario_chart",
    "polymarket",
    "polymarket_market",
    "polymarket_mapping",
    "review_decision",
    "scenario_save",
    "driver_expectation",
    "observations",
    "observation_save",
    "observation_approve",
)
# Endpoints that change the database; the TypeScript layer only allows them via POST.
WRITE_ENDPOINTS = (
    "polymarket_mapping",
    "review_decision",
    "scenario_save",
    "driver_expectation",
    "observation_save",
    "observation_approve",
)


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _int(params, name, default, low, high):
    raw = params.get(name)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(f"{name} must be an integer")
    if not low <= value <= high:
        raise ApiError(f"{name} must be within {low}..{high}")
    return value


def _choice(params, name, allowed):
    value = params.get(name)
    if value and value not in allowed:
        raise ApiError(f"{name} must be one of {', '.join(allowed)}")
    return value or None


def _is_date(value):
    import re

    return (
        isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is not None
    )


def handle(endpoint, params, root=ROOT):
    from .store import Store, DIRECTIONS, CATEGORIES, needs_setup, resolve_root

    if endpoint not in ENDPOINTS:
        raise ApiError(f"Market intelligence endpoint not found: {endpoint}", 404)

    readonly = endpoint not in WRITE_ENDPOINTS
    if readonly and needs_setup(resolve_root(root)):
        Store(
            root
        ).close()  # first use: seed the driver registry and scenarios (schema comes from storage migrations)
    store = Store(root, readonly=readonly)
    try:
        if readonly:
            # One read-only analytics connection (research + polymarket attached) for the whole request.
            with store.db.reading():
                return _handle(endpoint, params, root, store, DIRECTIONS, CATEGORIES)
        return _handle(endpoint, params, root, store, DIRECTIONS, CATEGORIES)
    finally:
        store.close()


def _handle(endpoint, params, root, store, DIRECTIONS, CATEGORIES):
    # store.db: research + polymarket tables (market_intelligence/db.py). Read endpoints run inside one analytics
    # session; write endpoints open short transactions per database.
    from . import drivers_view

    if endpoint == "status":
        return {
            **store.status(),
            "hermes": drivers_view.last_import(store.db),
            "review_open": drivers_view.review_open_count(store.db),
        }

    if endpoint == "drivers":
        direction = _choice(params, "direction", DIRECTIONS)
        category = _choice(params, "category", CATEGORIES)
        gulf = params.get("gulf")
        return drivers_view.driver_list(
            store.db,
            root,
            direction=direction,
            category=category,
            gulf=gulf if isinstance(gulf, dict) else None,
        )

    if endpoint == "driver":
        driver_id = _int(params, "id", None, 1, 999_999)
        if driver_id is None:
            raise ApiError("id is required")
        driver = drivers_view.driver_detail(store.db, root, driver_id)
        if driver is None:
            raise ApiError(f"Driver not found: {driver_id}", 404)
        return {"driver": driver}

    if endpoint == "review":
        return drivers_view.review_queue(
            store.db, include_dismissed=params.get("all") == "1"
        )

    if endpoint == "review_decision":
        kind = _choice(params, "kind", drivers_view.REVIEW_KINDS)
        decision = _choice(params, "decision", tuple(drivers_view.REVIEW_DECISIONS))
        key = params.get("key")
        if (
            not kind
            or not decision
            or not isinstance(key, str)
            or not key
            or len(key) > 200
        ):
            raise ApiError("kind, key and decision are required")
        changed = drivers_view.decide_review(store.db, kind, key, decision)
        if not changed:
            raise ApiError("Review item not found", 404)
        return {"changed": changed}

    if endpoint == "scenarios":
        from . import scenarios

        horizon = params.get("horizon") or None
        if horizon is not None and not _is_date(horizon):
            raise ApiError("horizon must be a date (YYYY-MM-DD)")
        return scenarios.view(store.db, root, horizon=horizon)

    if endpoint == "scenario_save":
        from . import scenarios

        try:
            return scenarios.save(
                store.db,
                root,
                params.get("horizon"),
                params.get("items"),
                params.get("note"),
            )
        except scenarios.ScenarioError as e:
            raise ApiError(str(e))

    if endpoint == "driver_expectation":
        from . import scenarios

        driver_id = _int(params, "driver_id", None, 1, 999_999)
        if driver_id is None:
            raise ApiError("driver_id is required")
        try:
            result = scenarios.save_driver_expectation(
                store.db,
                driver_id,
                params.get("probability_pct"),
                params.get("horizon_date"),
                params.get("assumption"),
                params.get("source") or "manual",
            )
        except (scenarios.ScenarioError, ValueError) as e:
            raise ApiError(str(e))
        if result is None:
            raise ApiError(f"Driver not found: {driver_id}", 404)
        return result

    if endpoint == "expectations":
        from . import expectations

        return expectations.overview(store.db, root)

    if endpoint == "scenario_chart":
        from . import expectations

        days = _int(params, "days", 90, 7, 730)
        market_id = params.get("market")
        if not market_id:
            markets = expectations.chart_markets(store.db)
            return {
                "markets": markets,
                "chart": expectations.chart(store.db, root, markets[0]["id"], days)
                if markets
                else None,
            }
        if not str(market_id).isdigit():
            raise ApiError("market must be a Polymarket market id")
        result = expectations.chart(store.db, root, str(market_id), days)
        if result is None:
            raise ApiError(f"Market not found: {market_id}", 404)
        return {"markets": expectations.chart_markets(store.db), "chart": result}

    if endpoint == "polymarket":
        from .polymarket import rules, views

        category = _choice(params, "category", tuple(rules.CATEGORY_LABELS))
        quality = _choice(params, "quality", ("good", "fair", "poor", "resolved"))
        view = _choice(params, "view", views.VIEWS) or "all"
        if view == "approved":
            return {"view": view, **views.watchlist(store.db)}
        return {
            "view": view,
            **views.polymarket_overview(
                store.db,
                category=category,
                quality=quality,
                include_closed=params.get("all") == "1",
                review=view == "review",
            ),
        }

    if endpoint == "polymarket_market":
        from .polymarket import views

        market_id = params.get("id")
        if not market_id or not str(market_id).isdigit():
            raise ApiError("id is required")
        market = views.market_detail(store.db, str(market_id))
        if market is None:
            raise ApiError(f"Market not found: {market_id}", 404)
        return {"market": market}

    if endpoint == "polymarket_mapping":
        from .polymarket import views

        mapping_id = _int(
            params, "id", None, -10_000_000, 10_000_000
        )  # < 0: recovered history (history_recovery)
        if mapping_id is None:
            raise ApiError("id is required")
        decision = _choice(
            params, "decision", (*views.DECISIONS, *views.REFERENCE_DECISIONS)
        )
        if not decision:
            raise ApiError("decision is required")
        note = params.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise ApiError("note must be a string of at most 500 characters")
        mapping = views.decide_mapping(store.db, mapping_id, decision, note)
        if mapping is None:
            raise ApiError(f"Mapping not found: {mapping_id}", 404)
        from .catalysts import link_polymarket_catalysts

        return {"mapping": mapping, "catalysts": link_polymarket_catalysts(store.db)}

    if endpoint == "observations":
        from . import observations as obs_mod

        indicator_id = params.get("indicator") or None
        status = _choice(params, "status", obs_mod.STATUSES)
        limit = _int(params, "limit", 100, 1, 500)
        rows = obs_mod.list_observations(
            store.db, indicator_id=indicator_id, status=status, limit=limit
        )
        latest = obs_mod.latest_by_indicator(store.db)
        indicators = list(
            {
                r["indicator_id"]: {
                    "id": r["indicator_id"],
                    "name": r["indicator_name"],
                    "benchmark": r["benchmark"],
                    "region": r["region"],
                }
                for r in rows
            }.values()
        )
        return {
            "observations": rows,
            "latest": latest,
            "indicators": indicators,
            "count": len(rows),
        }

    if endpoint == "observation_save":
        from . import observations as obs_mod

        try:
            obs_id, created = obs_mod.save(store.db, params)
        except obs_mod.ObservationError as e:
            raise ApiError(str(e))
        obs = obs_mod.get_observation(store.db, obs_id)
        return {"observation": obs, "created": created}

    if endpoint == "observation_approve":
        from . import observations as obs_mod

        obs_id = _int(params, "id", None, 1, 10_000_000)
        if obs_id is None:
            raise ApiError("id is required")
        changed = obs_mod.approve(store.db, obs_id)
        if not changed:
            raise ApiError("Observation not found or already approved", 404)
        return {"id": obs_id, "approved": True}


def main():
    if len(sys.argv) < 2:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": 400,
                    "error": "Usage: python -m backend.analytics.market_intelligence.api <endpoint> [params]",
                }
            )
        )
        sys.exit(1)
    endpoint = sys.argv[1]
    params = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    try:
        data = handle(endpoint, params)
        print(json.dumps({"ok": True, "data": data}))
    except ApiError as e:
        print(json.dumps({"ok": False, "status": e.status, "error": str(e)}))
    except Exception as e:
        print(json.dumps({"ok": False, "status": 500, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()

"""Market context from the existing engines, loaded independently so one failure never blanks the screen.

Each loader returns ``(value, error)``. Nothing is recomputed: readings come from the engines' own ``signals``
endpoints (Inventory Intelligence, Supply & Demand, Market Structure), the Events & Catalysts calendar, and the Gulf of
America disruption snapshot (gulf/).
"""

from datetime import datetime, timezone
import json
from pathlib import Path


def _inventory():
    from backend.analytics.inventory_intel.api import handle

    return handle("signals", {})


def _supply_demand():
    from backend.analytics.supply_demand.api import handle

    return handle("signals", {})


def _market_structure():
    from backend.analytics.market_structure.api import handle

    return handle("signals", {})


def _catalysts(days):
    def load():
        from backend.analytics.events import api as events_api

        return events_api.run("calendar", {"days": str(days)})

    return load


def _gulf(root):
    def load():
        path = Path(root) / "data/clean/gulf/disruptions.json"
        data = json.loads(path.read_text())
        return dict(
            active_storms=[
                dict(
                    name=s.get("name"), status=s.get("status"), wind_kt=s.get("wind_kt")
                )
                for s in data.get("active_storms") or []
            ],
            current_status=data.get("current_status"),
            production_freshness=data.get("production_freshness"),
            current_estimated_oil_bpd=data.get("current_estimated_oil_bpd"),
            latest_report=(data.get("latest_report") or {}).get(
                "archive_published_date"
            ),
            fetched_at=data.get("fetched_at"),
            link="/physical",
        )

    return load


def load(root, days=30):
    loaders = dict(
        inventory=_inventory,
        supply_demand=_supply_demand,
        market_structure=_market_structure,
        catalysts=_catalysts(days),
        gulf=_gulf(root),
    )
    out, errors = {}, {}
    for name, loader in loaders.items():
        try:
            out[name] = loader()
        except (
            SystemExit
        ) as error:  # an engine's CLI-style exit must not end the request
            out[name], errors[name] = None, f"exited ({error})"
        except Exception as error:
            out[name], errors[name] = None, str(error) or type(error).__name__
    out["errors"] = errors
    out["loaded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out

"""HTTP API for the manual options portfolio (options/portfolio.py).

frontend/server/options/optionsPortfolio.ts runs ``python -m backend.markets.options.portfolio_api <action> '<json params>'`` and
relays the one JSON envelope printed here: {"ok": true, "data": {...}} or {"ok": false, "status": 400 | 404 |
503, "error": "..."}. Mutations return the recalculated portfolio, so an edit needs one round trip.
"""

import json
import os
from pathlib import Path
import re
import sys

from . import portfolio
from .api_common import ApiError, Params
from .store import OptionsStore, default_path
from backend.common.paths import ROOT

SOURCES = ("latest", "live")
TEXT_LIMITS = {"broker": 60, "note": 300}


def _config():
    return json.loads((ROOT / "config/options.json").read_text())


def _source(p):
    return p.text("source", "latest", choices=SOURCES)


def _id(p, name="id"):
    return int(p.text(name, required=True, pattern=r"\d{1,12}"))


def _quantity(raw):
    text = str(raw.get("quantity", "")).strip()
    if not re.fullmatch(r"[+-]?\d{1,6}", text) or int(text) == 0:
        raise ApiError(400, "quantity must be a non-zero signed integer, e.g. +2 or -3")
    return int(text)


def _text(raw, name):
    """Optional label: absent -> not given; empty -> NULL (clears it on edit)."""
    value = raw.get(name)
    value = None if value is None else str(value).strip()
    if value and len(value) > TEXT_LIMITS[name]:
        raise ApiError(400, f"{name} is limited to {TEXT_LIMITS[name]} characters")
    return value or None


def _evaluate(db, config, source):
    settings = config.get("portfolio", {})
    return portfolio.evaluate(
        db,
        source,
        live_max_age_minutes=settings.get("live_max_age_minutes", 30),
        cl_barrels=float(settings.get("cl_equivalent_barrels", portfolio.CL_BARRELS)),
    )


# Actions --------------------------------------------------------------------------------------------
def show(db, config, raw):
    return _evaluate(db, config, _source(Params(raw)))


def add(db, config, raw):
    p = Params(raw)
    kind = p.text("instrument_type", required=True, choices=("FUTURE", "OPTION"))
    con_id = _id(p, "option_con_id" if kind == "OPTION" else "future_con_id")
    try:
        new_id = portfolio.add_position(
            db,
            kind,
            _quantity(raw),
            future_con_id=con_id if kind == "FUTURE" else None,
            option_con_id=con_id if kind == "OPTION" else None,
            broker=_text(raw, "broker"),
            note=_text(raw, "note"),
            products=tuple(config.get("portfolio", {}).get("products", ("CL", "MCL"))),
        )
    except LookupError as error:
        raise ApiError(404, str(error)) from None
    except ValueError as error:
        raise ApiError(400, str(error)) from None
    return dict(_evaluate(db, config, _source(p)), changed_id=new_id)


def update(db, config, raw):
    p = Params(raw)
    position_id = _id(p)
    fields = {}
    if "quantity" in raw:
        fields["quantity"] = _quantity(raw)
    for name in TEXT_LIMITS:
        if name in raw:
            fields[name] = _text(raw, name)
    try:
        portfolio.update_position(db, position_id, **fields)
    except LookupError as error:
        raise ApiError(404, str(error)) from None
    return dict(_evaluate(db, config, _source(p)), changed_id=position_id)


def delete(db, config, raw):
    p = Params(raw)
    try:
        portfolio.delete_position(db, _id(p))
    except LookupError as error:
        raise ApiError(404, str(error)) from None
    return _evaluate(db, config, _source(p))


def live(store, config, raw, gateway_factory=None):
    """Refresh the held contracts from live IBKR, then evaluate in live mode (with explicit fallbacks). Takes the
    OptionsStore: no database lock is held while IBKR answers."""
    if gateway_factory is None:
        from .ibkr import IbkrGateway

        gateway_factory = IbkrGateway
    refresh = portfolio.refresh_live(store, config, gateway_factory)
    with store.read() as db:
        return dict(_evaluate(db, config, "live"), live_refresh=refresh)


def futures(db, config, raw):
    product = Params(raw).text(
        "product",
        required=True,
        choices=tuple(config.get("portfolio", {}).get("products", ("CL", "MCL"))),
    )
    return dict(product=product, futures=portfolio.futures_catalog(db, product))


def expiries(db, config, raw):
    future = _id(Params(raw), "future")
    return dict(future_con_id=future, expiries=portfolio.expiries_catalog(db, future))


def strikes(db, config, raw):
    p = Params(raw)
    expiry_id, right = (
        _id(p, "expiry_id"),
        p.text("right", required=True, choices=("C", "P")),
    )
    return dict(
        expiry_id=expiry_id,
        right=right,
        contracts=portfolio.strikes_catalog(db, expiry_id, right),
    )


WRITES = (
    "add",
    "update",
    "delete",
)  # one backend.markets.options.duckdb transaction each; the other actions only read
ACTIONS = {
    "portfolio": show,
    "add": add,
    "update": update,
    "delete": delete,
    "live": live,
    "futures": futures,
    "expiries": expiries,
    "strikes": strikes,
}


def run(action, raw, db_path=None, gateway_factory=None):
    if action not in ACTIONS:
        raise ApiError(404, f"Unknown portfolio action: {action}")
    if not isinstance(raw, dict):
        raise ApiError(400, "parameters must be an object")
    path = Path(db_path or os.environ.get("OPTIONS_DB") or default_path(ROOT))
    store = OptionsStore(
        path
    )  # creates/migrates backend.markets.options.duckdb on first use
    try:
        if action == "live":
            return live(store, _config(), raw, gateway_factory)
        with store.write() if action in WRITES else store.read() as db:
            return ACTIONS[action](db, _config(), raw)
    finally:
        store.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            raise ApiError(
                400,
                "usage: python -m backend.markets.options.portfolio_api <action> [json params]",
            )
        try:
            params = json.loads(argv[1]) if len(argv) > 1 else {}
        except json.JSONDecodeError:
            raise ApiError(400, "parameters must be JSON") from None
        envelope = dict(ok=True, data=run(argv[0], params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    sys.stdout.write(json.dumps(envelope, separators=(",", ":"), default=str))


if __name__ == "__main__":
    main()

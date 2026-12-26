"""Point-in-time qualification and selection of IBKR futures metadata."""

from bisect import bisect_left
from math import isfinite

from backend.markets.energy.pit import timestamp
from backend.markets.instruments import FUTURES, futures_multiplier_conflict
from backend.markets.options.discovery import expiry_text

from backend.markets.pricing import bar_editions
from backend.markets.pricing.ibkr_futures import contract_code, expiry_moment, identity
from backend.markets.options.models import FutureContract

FIELDS = (
    "symbol",
    "local_symbol",
    "exchange",
    "currency",
    "contract_month",
    "last_trade_date",
    "real_expiration_date",
    "last_trade_time",
    "time_zone",
    "multiplier",
    "trading_class",
)


def observation_instant(value):
    """Normalize witnessed times. A legacy date is witnessed only at end of day."""
    if not value:
        return None
    if not isinstance(value, str):
        value = value.isoformat()
    try:
        return timestamp(value + "T23:59:59.999999Z" if len(value) == 10 else value)
    except ValueError:
        return None


def qualified_terms(row):
    """Evidence sufficient to replace a qualified current future identity."""
    multiplier = row["multiplier"]
    spec = FUTURES.get(row["symbol"])
    if (
        row.get("sec_type", "FUT") != "FUT"
        or row["con_id"] <= 0
        or not all(
            row[key] for key in ("symbol", "local_symbol", "exchange", "currency")
        )
        or multiplier is None
        or not isfinite(multiplier)
        or multiplier <= 0
        or (spec and row["currency"] != spec.currency)
        or futures_multiplier_conflict(row["symbol"], multiplier)
        or len(expiry_text(row["last_trade_date"], row["real_expiration_date"])) != 8
    ):
        return False
    future = FutureContract(con_id=row["con_id"], **{key: row[key] for key in FIELDS})
    try:
        contract_code(row["symbol"], future.contract_month)
        expiry_moment(future)
    except (ValueError, OverflowError):
        return False
    return True


def qualified_identity(row, product, spec, require_last_trade):
    if (row["symbol"], row["trading_class"]) != (
        spec["symbol"],
        spec.get("trading_class") or spec["symbol"],
    ):
        return None
    if futures_multiplier_conflict(row["symbol"], row["multiplier"]):
        return None
    if require_last_trade and (
        (row["exchange"], row["currency"]) != (spec["exchange"], spec["currency"])
        or row["multiplier"] is None
        or not (
            len(last_trade := row["last_trade_date"].strip()[:8]) == 8
            and last_trade.isdigit()
        )
    ):
        return None
    if (
        spec.get("multiplier") is not None
        and row["multiplier"] is not None
        and float(row["multiplier"]) != float(spec["multiplier"])
    ):
        return None
    future = FutureContract(con_id=row["con_id"], **{key: row[key] for key in FIELDS})
    try:
        return identity(future, product)
    except ValueError:
        return None


def read(db, product, spec, *, require_last_trade=False):
    """Keep each qualification state, including later changes that disqualify an identity."""
    if not db.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name='futures_contract_editions'"
    ).fetchone():
        return {}
    fields = ", ".join(FIELDS)
    rows = db.execute(
        f"""WITH editions AS (
                SELECT id, con_id, available_at, coalesce(observed_at, available_at) AS observed_at, {fields}
                FROM futures_contract_editions
                UNION ALL
                SELECT 0, con_id, available_at, available_at, {fields} FROM futures_contract_baseline b
                WHERE NOT EXISTS (SELECT 1 FROM futures_contract_editions e WHERE e.con_id=b.con_id)
            ), relevant AS (
                SELECT DISTINCT con_id FROM editions WHERE symbol=? AND trading_class=?
            )
            SELECT editions.* FROM editions JOIN relevant USING (con_id)
            ORDER BY con_id, available_at, observed_at, id""",
        [spec["symbol"], spec.get("trading_class") or spec["symbol"]],
    )
    versions = {}
    latest = {}
    for row in rows:
        if futures_multiplier_conflict(row["symbol"], row["multiplier"]):
            continue  # retained evidence cannot supersede a qualified edition
        con_id, observed = row["con_id"], row["observed_at"]
        previous = latest.get(con_id)
        if previous is not None and observed < previous[0]:
            continue  # a late receipt cannot replace terms from a newer observation
        terms = tuple(row[field] for field in FIELDS)
        if previous is not None and observed == previous[0] and terms != previous[1]:
            # Legacy imports could keep conflicting rows at one observation instant.
            terms = None
        latest[con_id] = observed, terms
        contract = (
            qualified_identity(row, product, spec, require_last_trade)
            if terms is not None
            else None
        )
        editions = versions.setdefault(row["con_id"], [])
        if (editions and editions[-1][1] != contract) or (not editions and contract):
            editions.append((row["available_at"], contract))
    return {cid: editions for cid, editions in versions.items() if editions}


class ContractHistory:
    def __init__(self, versions):
        self.versions = versions
        self.changes = sorted({at for rows in versions.values() for at, _ in rows})
        self._catalogs = {}

    def at(self, cutoff):
        """Return the catalog known strictly before cutoff in stable delivery order."""
        i = bisect_left(self.changes, cutoff)
        if i not in self._catalogs:
            self._catalogs[i] = sorted(
                (
                    row[1]
                    for rows in self.versions.values()
                    if (row := bar_editions.known(rows, cutoff, inclusive=False))
                    and row[1] is not None
                ),
                key=lambda c: (c["delivery_month"], c["con_id"]),
            )
        return self._catalogs[i]

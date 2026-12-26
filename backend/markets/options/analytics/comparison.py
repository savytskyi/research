"""Contract-level qualification and coverage for snapshot comparisons."""

from collections import Counter, defaultdict
from datetime import datetime
from math import isfinite

from ..expiration import row_last_trade
from . import formulas as f

GAMMA_FIELDS = {"gross_gamma_exposure", "signed_gex_proxy", "gamma_oi", "abs_gamma_oi"}
DELTA_FIELDS = {"delta_oi", "delta_notional"}


def spec_issue(now, base):
    fields = (
        "multiplier",
        "price_magnifier",
        "currency",
        "future_multiplier",
        "underlying_con_id",
        "right",
        "expiry_id",
        "option_expiry",
        "trading_class",
        "strike",
    )
    if any(now.get(field) != base.get(field) for field in fields):
        return "spec_mismatch"
    return None


def field_issue(now, base, field):
    if (
        now.get("observation_status", now.get("status")) == "failed"
        or base.get("observation_status", base.get("status")) == "failed"
    ):
        return "failed_observation"
    if now.get("market_data_type") != base.get("market_data_type"):
        return "source_mismatch"
    if issue := spec_issue(now, base):
        return issue
    a, b = now.get(field), base.get(field)
    if a is None or b is None:
        return f"{field}_missing"
    if (
        not isfinite(a)
        or not isfinite(b)
        or (field == "open_interest" and (min(a, b) < 0 or a % 1 or b % 1))
    ):
        return f"{field}_invalid"
    source = f"{field}_source"
    if now.get(source) != base.get(source):
        return f"{field}_source_mismatch"
    return None


def exposure_issue(now, base, field):
    if issue := field_issue(now, base, "open_interest"):
        return issue
    greek = "gamma" if field in GAMMA_FIELDS else "delta"
    if issue := field_issue(now, base, greek):
        return issue
    if now.get("multiplier") is None or now["multiplier"] <= 0:
        return "spec_missing"
    if field in {"gross_gamma_exposure", "signed_gex_proxy", "delta_notional"} and (
        now.get("future_price") is None or base.get("future_price") is None
    ):
        return "price_missing"
    return None


def pairs(current, base, captured_at):
    """Match the union by option conId and identify one-sided observations."""
    now = {r["option_con_id"]: r for r in current}
    then = {r["option_con_id"]: r for r in base}
    at = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    out = []
    for key in dict.fromkeys((*now, *then)):
        a, b = now.get(key), then.get(key)
        reason = None
        if a is None:
            cutoff = row_last_trade(b, "CL")
            reason = "expired" if cutoff and cutoff <= at else "missing_current"
        elif b is None:
            reason = "missing_base"
        out.append((a, b, reason))
    return out


def by_strike(matched):
    out = defaultdict(list)
    for a, b, reason in matched:
        out[(a or b)["strike"]].append((a, b, reason))
    return out


def qualified(matched, field, right=None):
    """Pairs with both observations qualified for this measure, plus exclusion counts."""
    included, excluded = [], Counter()
    for a, b, reason in matched:
        if right and (a or b)["right"] != right:
            continue
        if reason is None:
            reason = (
                exposure_issue(a, b, field)
                if field in GAMMA_FIELDS | DELTA_FIELDS
                else field_issue(a, b, field)
            )
        if reason is None and (a.get(field) is None or b.get(field) is None):
            reason = "measure_missing"
        if reason:
            excluded[reason] += 1
        else:
            included.append((a, b))
    return included, dict(excluded)


def change(matched, field, right=None):
    included, excluded = qualified(matched, field, right)
    now = sum(a[field] for a, _ in included) if included else None
    base = sum(b[field] for _, b in included) if included else None
    return dict(
        comparable_current=now,
        comparable_base=base,
        change=f.change(now, base),
        pct=f.pct_change(now, base),
        flag=f.change_flag(now, base) if included else "no_comparable_contracts",
        coverage=dict(compared=len(included), excluded=excluded),
    )


def measure_field(field):
    for prefix, right in (("call_", "C"), ("put_", "P")):
        if field.startswith(prefix):
            return field.removeprefix(prefix), right
    return field, None

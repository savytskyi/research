"""Gamma history: snapshot comparisons, contract vs rank series, rolls, walls, contributions,
term structure, normalized measures and change attribution. Pure Python over summaries/rows;
loading and caching live in gamma_store.py, the query surface in gamma_history_service.py.

Two series views, never mixed:

  contract view  one ACTUAL futures contract (CLZ6) through its life. Its rank may change
                 (second -> front when CLX6 expires); each such point carries ``rank_change``.
  rank view      whatever contract held rank k (1 = front) at each snapshot. It ROLLS on purpose.
                 The first point of a new contract carries roll_event = True, old_contract,
                 new_contract; its change-from-previous values are NULL (flag 'roll'), because two
                 different contracts are never differenced as if they were one.

Comparisons (current vs previous / 1W / 1M / custom) are always made on the same actual contract.
A selection by rank is resolved to its contract at the CURRENT snapshot first.
"""

from itertools import combinations
from math import factorial

import numpy as np

from ..expiration import MONTHLY_CLASS
from . import black76, comparison
from . import formulas as f
from . import gamma as g
from .gamma_profile import regime, signed_ratio

# Summary measures compared between snapshots.
COMPARED = (
    "future_price",
    "open_interest",
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "gamma_oi",
    "abs_gamma_oi",
    "delta_oi",
    "call_delta_oi",
    "put_delta_oi",
    "delta_notional",
    "call_put_gamma_ratio",
    "share_within_2pct",
    "share_within_5pct",
    "largest_gross_gamma_strike",
    "largest_call_gamma_strike",
    "largest_put_gamma_strike",
)
# Per-strike measures compared between snapshots (call_/put_/combined sums of gamma.strike_profile).
STRIKE_COMPARED = (
    "open_interest",
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "gamma_oi",
    "call_gamma_oi",
    "put_gamma_oi",
    "delta_oi",
    "call_delta_oi",
    "put_delta_oi",
    "delta_notional",
)
CONTRIBUTION_MEASURES = (
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "delta_oi",
    "delta_notional",
)
TERM_MEASURES = (
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "delta_oi",
    "delta_notional",
    "open_interest",
)
SERIES_CHANGES = (
    "future_price",
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "delta_oi",
    "delta_notional",
    "open_interest",
)

NORMALIZED_UNITS = dict(
    gamma_oi_per_1000_oi="futures contracts of delta per +1 USD/bbl per 1,000 option contracts of OI "
    "(|Γ|·OI summed / option OI x 1000) = OI-weighted mean |gamma| x 1000",
    gross_per_1000_oi="USD of delta notional per 1% move per 1,000 option contracts of OI",
    gross_to_option_notional_pct="percent: gross_gamma_exposure / (option OI x multiplier x F) x 100. Share of the "
    "options' underlying notional whose delta changes per 1% move",
    gross_to_futures_oi_notional_pct="percent: gross_gamma_exposure / (futures OI x multiplier x F) x 100. Futures-"
    "equivalent delta change per 1% move as a share of the future's own open "
    "interest (the order of magnitude of hedge flow vs the futures market)",
    share_of_total="value / selection total (signed totals can give shares outside [0, 1])",
    share_of_absolute="|value| / sum of |values|: always in [0, 1], sums to 1",
)

# CME NYMEX WTI option trading classes (as stored per expiry). Unknown classes get no kind.
EXPIRY_KINDS = dict.fromkeys(MONTHLY_CLASS.values(), "monthly")
EXPIRY_KINDS.update({f"LO{i}": "weekly_friday" for i in range(1, 6)})
EXPIRY_KINDS.update(
    {
        f"{p}{i}": kind
        for p, kind in (
            ("ML", "weekly_monday"),
            ("NL", "weekly_tuesday"),
            ("WL", "weekly_wednesday"),
            ("XL", "weekly_thursday"),
        )
        for i in range(1, 6)
    }
)


def expiry_kind(trading_class):
    return EXPIRY_KINDS.get(trading_class)


# Comparisons ---------------------------------------------------------------------------------
def summary_changes(current, base, fields=COMPARED):
    """{field: {current, base, change, pct, flag}}; a missing side gives NULL changes."""
    out = {}
    for k in fields:
        now, then = (current or {}).get(k), (base or {}).get(k)
        out[k] = dict(
            current=now,
            base=then,
            change=f.change(now, then),
            pct=f.pct_change(now, then),
            flag=f.change_flag(now, then),
        )
    return out


def strike_changes(current_strikes, base_strikes, fields=STRIKE_COMPARED):
    """Per strike of the union: current, base and change of each field. A strike missing on one
    side ('current_only' / 'base_only') has NULL changes: absence is not zero gamma."""
    now = {s["strike"]: s for s in current_strikes or []}
    then = {s["strike"]: s for s in base_strikes or []}
    out = []
    for strike in sorted(set(now) | set(then)):
        a, b = now.get(strike), then.get(strike)
        row = dict(
            strike=strike,
            presence="both" if a and b else "current_only" if a else "base_only",
            distance_pct=(a or b).get("distance_pct"),
        )  # vs the current F, else the base F
        for k in fields:
            x, y = (a or {}).get(k), (b or {}).get(k)
            row.update({k: x, f"{k}_base": y, f"{k}_change": f.change(x, y)})
        out.append(row)
    return out


# Normalized measures -------------------------------------------------------------------------
def normalized(summary, multiplier=None, futures_oi=None, option_notional=None):
    """Dimensioned normalizations (NORMALIZED_UNITS). ``multiplier`` is the USD point value
    (multiplier / priceMagnifier, formulas.py). ``option_notional`` = Σ option OI·mult·F
    (pass it for several futures); else OI·multiplier·F of the summary. NULL when a denominator is
    missing or zero. Denominators use the selection's whole option OI, so rows without gamma
    (coverage: with_gamma / contracts) lower the ratios rather than being dropped."""
    oi, gross, price = (
        summary.get("open_interest"),
        summary.get("gross_gamma_exposure"),
        summary.get("future_price"),
    )
    if option_notional is None and None not in (oi, multiplier, price):
        option_notional = oi * multiplier * price
    futures_notional = (
        futures_oi * multiplier * price
        if None not in (futures_oi, multiplier, price)
        else None
    )
    per_1000 = lambda v: g.ratio(v, oi) * 1000.0 if g.ratio(v, oi) is not None else None
    pct = lambda a, b: g.ratio(a, b) * 100.0 if g.ratio(a, b) is not None else None
    return dict(
        gamma_oi_per_1000_oi=per_1000(summary.get("abs_gamma_oi")),
        gross_per_1000_oi=per_1000(gross),
        gross_to_option_notional_pct=pct(gross, option_notional),
        gross_to_futures_oi_notional_pct=pct(gross, futures_notional),
        futures_open_interest=futures_oi,
    )


# Contributions -------------------------------------------------------------------------------
def contributions(
    parts, measures=CONTRIBUTION_MEASURES, top=None, rank_by="gross_gamma_exposure"
):
    """Per measure: total, each part's value / share_of_total / share_of_absolute, and an
    'others' bucket when ``top`` keeps only the ``top`` largest parts by |rank_by|.

    ``parts`` keep their order (futures by rank, expiries by date) and carry a ``key`` dict."""
    keep = parts
    if top is not None and len(parts) > top:
        largest = sorted(parts, key=lambda p: -abs(p.get(rank_by) or 0.0))[:top]
        keep = [p for p in parts if any(p is x for x in largest)]
    rest = [p for p in parts if not any(p is x for x in keep)]
    out = {}
    for m in measures:
        values = [p.get(m) for p in parts]
        total = g._sum(values)[0]
        absolute = g._sum([abs(v) for v in values if v is not None])[0]
        row = lambda v: dict(
            value=v,
            share_of_total=g.share(v, total),
            share_of_absolute=g.share(abs(v), absolute) if v is not None else None,
        )
        others = None
        if rest:
            value = g._sum(p.get(m) for p in rest)[0]
            others = (
                dict(count=len(rest), **row(value))
                if value is not None
                else dict(
                    count=len(rest),
                    value=None,
                    share_of_total=None,
                    share_of_absolute=None,
                )
            )
        out[m] = dict(
            total=total,
            components=[dict(p["key"], **row(p.get(m))) for p in keep],
            others=others,
        )
    return out


# Walls ---------------------------------------------------------------------------------------
def wall_point(wall, future_price, total_gross=None):
    """Wall dict (gamma.wall) -> strike, exposure value, distances, ``share`` of the wall's own side
    (call wall: of total call gross) and ``share_of_total_gross`` (of calls + puts)."""
    if not wall:
        return None
    strike = wall["strike"]
    return dict(
        strike=strike,
        value=wall["value"],
        share=wall["share"],
        share_of_total_gross=g.share(wall["value"], total_gross),
        distance=strike - future_price if future_price is not None else None,
        distance_pct=f.moneyness_pct(strike, future_price),
        neighbourhood_share=wall.get("neighbourhood_share"),
    )


# Series --------------------------------------------------------------------------------------
def latest_per_day(points):
    """Latest point (captured_at, run) per trading date, oldest first."""
    by_day = {}
    for p in points:
        key = (p["captured_at"], p["snapshot_run_id"])
        if p["trading_date"] not in by_day or key > (
            by_day[p["trading_date"]]["captured_at"],
            by_day[p["trading_date"]]["snapshot_run_id"],
        ):
            by_day[p["trading_date"]] = p
    return [by_day[d] for d in sorted(by_day)]


def series_point(
    summary, profile=None, futures_oi=None, multiplier=None, neutral_ratio=0.05
):
    """Compact series point from a cached gamma summary (+ cached profile summary)."""
    price = summary.get("future_price")
    signed, gross = summary.get("signed_gex_proxy"), summary.get("gross_gamma_exposure")
    rank = summary.get("contract_rank")
    point = dict(
        snapshot_run_id=summary["snapshot_run_id"],
        trading_date=summary["trading_date"],
        captured_at=summary["captured_at"],
        contract=summary.get("future_local_symbol"),
        future_con_id=summary.get("future_con_id"),
        contract_rank=rank,
        contract_rank_label=g.rank_label(rank)
        if summary.get("future_con_id") is not None
        else None,
        future_price=price,
        open_interest=summary.get("open_interest"),
        gross_gamma_exposure=gross,
        signed_gex_proxy=signed,
        call_gross_gamma_exposure=summary.get("call_gross_gamma_exposure"),
        put_gross_gamma_exposure=summary.get("put_gross_gamma_exposure"),
        call_put_gamma_ratio=summary.get("call_put_gamma_ratio"),
        delta_oi=summary.get("delta_oi"),
        delta_notional=summary.get("delta_notional"),
        share_within_2pct=summary.get("share_within_2pct"),
        share_within_5pct=summary.get("share_within_5pct"),
        largest_gross_gamma_strike=summary.get("largest_gross_gamma_strike"),
        call_gamma_wall=wall_point(summary.get("call_gamma_wall"), price, gross),
        put_gamma_wall=wall_point(summary.get("put_gamma_wall"), price, gross),
        gross_gamma_wall=wall_point(summary.get("gross_gamma_wall"), price, gross),
        signed_gex_ratio=signed_ratio(signed, gross),
        gamma_regime=regime(signed, gross, neutral_ratio),
        normalized=normalized(summary, multiplier, futures_oi)
        if summary.get("future_con_id") is not None
        else None,
        coverage=g.coverage(summary),
    )
    point.update(zero_gamma_point(profile))
    return point


def zero_gamma_point(profile):
    """Profile-derived fields of a series point; NULL without a calculable profile."""
    if not profile:
        return dict(
            signed_gex_zero_level=None,
            distance_to_zero_level=None,
            distance_to_zero_level_pct=None,
            signed_gex_zero_levels=[],
            signed_gex_at_current_model=None,
            profile_status="not_calculated",
        )
    primary = profile.get("primary_signed_gex_zero_level")
    # A future's zero level is a price (distance = level - F); the total's is a shift from 0 (distance = level).
    return dict(
        signed_gex_zero_level=primary["x"] if primary else None,
        distance_to_zero_level=primary.get("distance", primary["x"])
        if primary
        else None,
        distance_to_zero_level_pct=primary.get("distance_pct") if primary else None,
        signed_gex_zero_levels=[
            c["x"] for c in profile.get("signed_gex_zero_levels", [])
        ],
        signed_gex_at_current_model=profile.get("at_current", {}).get(
            "signed_gex_proxy"
        ),
        gross_gamma_peak=(profile.get("gross_gamma_peaks") or {}).get("global_max"),
        profile_status="ok",
    )


def annotate_series(points, view):
    """Changes from the previous point, roll markers (rank view) and rank changes (contract view).

    A change is computed only between two points of the SAME contract; across a roll every
    change is NULL with flag 'roll'. Wall moves are reported the same way."""
    rolls, previous = [], None
    for p in points:
        same = previous is not None and previous["future_con_id"] == p["future_con_id"]
        p["roll_event"] = bool(previous is not None and not same and view == "rank")
        if p["roll_event"]:
            roll = dict(
                snapshot_run_id=p["snapshot_run_id"],
                trading_date=p["trading_date"],
                old_contract=previous["contract"],
                new_contract=p["contract"],
                old_future_con_id=previous["future_con_id"],
                new_future_con_id=p["future_con_id"],
            )
            p.update(
                old_contract=roll["old_contract"], new_contract=roll["new_contract"]
            )
            rolls.append(roll)
        if (
            view == "contract"
            and previous is not None
            and previous["contract_rank"] != p["contract_rank"]
        ):
            p["rank_change"] = dict(
                from_rank=previous["contract_rank"], to_rank=p["contract_rank"]
            )
        changes = {}
        for k in SERIES_CHANGES + ("signed_gex_zero_level",):
            if previous is None:
                changes[k] = dict(change=None, flag="first_point")
            elif not same:
                changes[k] = dict(change=None, flag="roll")
            else:
                changes[k] = dict(
                    change=f.change(p.get(k), previous.get(k)),
                    flag=f.change_flag(p.get(k), previous.get(k)),
                )
        for wall in ("call_gamma_wall", "put_gamma_wall", "gross_gamma_wall"):
            now, then = (
                (p.get(wall) or {}).get("strike"),
                ((previous or {}).get(wall) or {}).get("strike"),
            )
            changes[f"{wall}_strike"] = dict(
                change=f.change(now, then) if same else None,
                moved=(now != then) if same and None not in (now, then) else None,
                flag=None if same else "roll" if previous else "first_point",
            )
        p["change_from_previous"] = changes
        previous = p
    return rolls


# Change attribution --------------------------------------------------------------------------
ATTRIBUTION_MEASURES = ("gross_gamma_exposure", "signed_gex_proxy", "gamma_oi")
FACTORS = ("future_price", "implied_volatility", "time_to_expiry")


def _per_oi(measure, gamma_value, row, price, move):
    """Exposure per 1 contract of OI from a gamma value at ``price`` (same formulas as gamma.measure)."""
    if measure == "gamma_oi":
        return gamma_value
    gross = np.abs(gamma_value) * row["point_value"] * price * price * move
    if measure == "gross_gamma_exposure":
        return gross
    return np.where(row["is_call"], gross, -gross)


def shapley(value, players):
    """Shapley contributions of ``players`` for value(set of current players) (vector-valued ok).
    Order-independent: every ordering of the factor changes is averaged."""
    n = len(players)
    cache = {}

    def v(subset):
        key = frozenset(subset)
        if key not in cache:
            cache[key] = value(key)
        return cache[key]

    out = {}
    for p in players:
        others = [q for q in players if q != p]
        total = 0.0
        for size in range(n):
            weight = factorial(size) * factorial(n - size - 1) / factorial(n)
            for subset in combinations(others, size):
                total = total + weight * (v(set(subset) | {p}) - v(set(subset)))
        out[p] = total
    return out


def attribute(
    current_rows,
    base_rows,
    *,
    measure,
    current_snapshot,
    discount,
    move=f.DEFAULT_GEX_MOVE,
):
    """Decompose current - base of a summed ``measure`` (ATTRIBUTION_MEASURES).

    Rows are measured rows (gamma.measure) with option_con_id, option_expiry, expiry_id, iv and
    years (time to expiry). Rows are matched by IBKR option conId (same actual option).

    Exact identity on comparable contracts: change = oi_change + repricing, where for
    an option in both snapshots with all inputs present (x = exposure per contract of OI, from the
    observed IBKR gamma and F of each snapshot):

        oi_change  = (OI_now - OI_base) · x_now        (base OI re-valued with CURRENT Greeks)
        repricing  = OI_base · (x_now - x_base)        (Greek-driven, OI held at the base)

    repricing is split (APPROXIMATE, Black-76 model) into future_price, implied_volatility and
    time_to_expiry with Shapley values (all 6 orderings averaged, so the split does not depend
    on an arbitrary order), plus model_residual = repricing - the three model terms (IBKR vs
    Black-76 differences, rate changes, cross effects with OI are none: OI is fixed at the base).
    Rows without IV/T on either side cannot be split: their repricing goes to unsplit_repricing.
    """
    matched = comparison.pairs(current_rows, base_rows, current_snapshot["captured_at"])
    included, excluded = comparison.qualified(matched, measure)
    buckets = dict(oi_change=0.0, repricing=0.0)
    split_pairs, unsplit = [], 0.0
    for a, b in included:
        oi_a, oi_b = a["open_interest"], b["open_interest"]
        xa, xb = _observed_per_oi(measure, a, move), _observed_per_oi(measure, b, move)
        buckets["oi_change"] += (oi_a - oi_b) * xa
        buckets["repricing"] += oi_b * (xa - xb)
        if all(
            r.get("iv") and r.get("years") and r["years"] > 0 for r in (a, b)
        ) and not comparison.field_issue(a, b, "iv"):
            split_pairs.append((a, b))
        else:
            unsplit += oi_b * (xa - xb)
    model = _model_split(split_pairs, measure, discount, move)
    explained = sum(model.values())
    repricing_split = dict(
        model,
        model_residual=buckets["repricing"] - unsplit - explained,
        unsplit_repricing=unsplit,
    )
    return (
        buckets,
        repricing_split,
        len(split_pairs),
        dict(compared=len(included), excluded=excluded),
        g._sum(a[measure] for a, _ in included)[0],
        g._sum(b[measure] for _, b in included)[0],
    )


def _observed_per_oi(measure, row, move):
    if measure == "gamma_oi":
        return row["gamma"]
    gross = abs(row["gamma"]) * f.row_point_value(row) * row["future_price"] ** 2 * move
    return gross if measure == "gross_gamma_exposure" or row["right"] == "C" else -gross


def _model_split(pairs, measure, discount, move):
    if not pairs:
        return {k: 0.0 for k in FACTORS}
    arr = lambda rows, k: np.array([r[k] for r in rows], dtype=float)
    a_rows, b_rows = [a for a, _ in pairs], [b for _, b in pairs]
    strike = arr(a_rows, "strike")
    oi_base = arr(b_rows, "open_interest")
    const = dict(
        point_value=np.array([f.row_point_value(r) for r in a_rows], dtype=float),
        is_call=np.array([r["right"] == "C" for r in a_rows]),
    )
    inputs = {
        k: (arr(b_rows, src), arr(a_rows, src))
        for k, src in (
            ("future_price", "future_price"),
            ("implied_volatility", "iv"),
            ("time_to_expiry", "years"),
        )
    }

    def value(current_players):
        pick = {
            k: inputs[k][1] if k in current_players else inputs[k][0] for k in FACTORS
        }
        years = pick["time_to_expiry"]
        gam = black76.gamma_array(
            pick["future_price"],
            strike,
            years,
            pick["implied_volatility"],
            discount(years),
        )
        return (
            np.nan_to_num(_per_oi(measure, gam, const, pick["future_price"], move))
            * oi_base
        )

    return {k: float(np.sum(v)) for k, v in shapley(value, FACTORS).items()}

"""Gamma / GEX analytics: per-option measures, dealer-sign scenarios, aggregation, concentration.

Four concepts, kept apart everywhere (formulas and units: formulas.py):

1. raw gamma          IBKR gamma of ONE option on ONE future per +1 price unit. Sign untouched,
                      NULL stays NULL. It describes the option, not who holds it.
2. gross exposure     gross_gamma_exposure = |Γ|·OI·mult·F²·move. Every call and put counts
                      positively. Answers "where is gamma concentrated", no positioning claim.
3. signed GEX proxy   +gross for calls, -gross for puts. A market CONVENTION (it assumes dealers
                      are long the calls and short the puts that customers trade). Open interest
                      has no side, so this is never "dealer gamma".
4. dealer scenario    hypothetical dealer gamma = weight(row) · gross, with weight in [-1, 1] given
                      by a Scenario. The proxy is scenario 'calls_positive_puts_negative'.

Every measure keeps the key (snapshot run, future conId, option expiry, strike, right).
Aggregation goes strike -> call/put -> option expiry -> future -> total, and every level keeps its
components: a total is never a replacement for the per-future and per-expiry numbers.

Pure Python over row dicts. The SQL that loads rows and the cache live in gamma_store.py.
"""

from dataclasses import dataclass
from typing import Callable

from . import formulas as f

METHOD_VERSION = "gamma-2"
POSITION_LABELS = (
    "front",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
)

# Additive per-option measures (summed per side and combined).
ADDITIVE = (
    "open_interest",
    "gamma_oi",
    "abs_gamma_oi",
    "delta_change_1usd_bbl",
    "delta_notional_change_1usd",
    "gamma_notional_1pct",
    "gamma_curvature_pnl_1pct",
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "delta_oi",
    "delta_notional",
)
SIDES = (("call_", "C"), ("put_", "P"), ("", None))

UNITS = dict(
    gamma="futures contracts of delta per +1 quoted price unit (USD/bbl for CL, US cents/bu for grains), per "
    "option (IBKR, multiplier not included)",
    delta="futures contracts per option (IBKR, multiplier not included)",
    open_interest="option contracts",
    gamma_oi="futures contracts of delta per +1 USD/bbl (Γ·OI)",
    abs_gamma_oi="futures contracts of delta per +1 USD/bbl (|Γ|·OI)",
    delta_change_1usd_bbl="barrels of delta per +1 USD/bbl (Γ·OI·mult)",
    delta_notional_change_1usd="USD of delta notional per +1 USD/bbl (Γ·OI·mult·F)",
    gamma_notional_1pct="USD of delta notional per 1% move of F (Γ·OI·mult·F²·0.01)",
    gross_gamma_exposure="USD of delta notional per 1% move of F, every option positive (|Γ|·OI·mult·F²·0.01)",
    gamma_curvature_pnl_1pct="USD, second-order P&L of holding the OI long for a 1% move (½·Γ·OI·mult·(0.01·F)²). "
    "Not GEX.",
    signed_gex_proxy="USD per 1% move: +gross for calls, -gross for puts (convention, not positioning)",
    delta_oi="futures contracts (Δ·OI)",
    delta_notional="USD (Δ·OI·mult·F)",
    point_value="USD measures use mult = multiplier / IBKR priceMagnifier (USD per quoted price unit); "
    "the same as the multiplier for every product but the CBOT grains (5000 / 100 = 50 USD per cent)",
    distance_pct="(strike / F - 1) · 100",
)
DEFINITIONS = dict(
    raw_gamma="IBKR option gamma (model computation, else bid/ask mean), in the quote unit of F (IBKR's gamma divided "
    "by its priceMagnifier, 100 for grains, 1 elsewhere). Describes one long option; "
    "it does not say whether dealers are long or short it.",
    gross_gamma_exposure="Gamma concentration. All calls and puts contribute positively. Makes no claim about "
    "market-maker positioning.",
    signed_gex_proxy="Conventional sign: calls +, puts -. It assumes dealers are long the calls and short the puts "
    "that customers trade. Open interest does not show who is long or short, so this is a PROXY, "
    "not dealer gamma.",
    dealer_scenarios="Hypothetical dealer gamma = weight x gross exposure, weight in [-1, 1] from a named scenario. "
    "Scenario results are what-if numbers, not observed positioning.",
    contract_rank_at_snapshot="1 = front: rank among futures of the symbol not expired on the snapshot trading date. "
    "Fixed per snapshot, never recomputed with today's curve.",
)


# Scenarios -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Scenario:
    """Dealer gamma sign model. ``weight(row)`` = dealers' net position per unit of OI on that
    option: +1 dealers long all of it, -1 short all of it, None = unknown (row excluded).

    Later inference (trade direction, bid/ask execution, volume, OI changes, positioning data)
    plugs in as another Scenario whose weight reads those row fields; nothing else changes.
    """

    name: str
    label: str
    description: str
    weight: Callable[[dict], float | None]
    basis: str = "assumption"  # 'assumption' today; 'inferred' / 'observed' for data-driven models
    by_right: bool = True  # weight reads only row['right'] (so it applies to per-side profile curves)


def _calls_positive_puts_negative(row):
    return {"C": 1.0, "P": -1.0}.get(row.get("right"))


SCENARIOS = {
    s.name: s
    for s in (
        Scenario(
            "calls_positive_puts_negative",
            "A: calls +, puts -",
            "Dealers long calls and short puts (customers overwrite calls and buy puts). Identical to "
            "signed_gex_proxy. Conventional, often wrong.",
            _calls_positive_puts_negative,
        ),
        Scenario(
            "dealers_short_all",
            "B: dealers short all",
            "Dealers are short every option in open interest (customers long everything): all gamma negative.",
            lambda row: -1.0,
        ),
        Scenario(
            "dealers_long_all",
            "C: dealers long all",
            "Dealers are long every option in open interest (customers short everything): all gamma positive.",
            lambda row: 1.0,
        ),
    )
}
DEFAULT_SCENARIO = "calls_positive_puts_negative"


def scenario_info(scenario):
    return dict(
        name=scenario.name,
        label=scenario.label,
        description=scenario.description,
        basis=scenario.basis,
        hypothetical=True,
    )


def side_weights(scenario):
    """(call weight, put weight) of a scenario that depends only on the option right. Curves summed per
    side (the price profile) can only be re-signed by such a scenario."""
    if not scenario.by_right:
        raise ValueError(
            f"scenario {scenario.name} weighs options by more than their right; it needs per-option "
            f"rows, not per-side curves"
        )
    return scenario.weight({"right": "C"}), scenario.weight({"right": "P"})


def dealer_gamma(row, scenario):
    """Hypothetical dealer gamma exposure (gross units) of one measured row under ``scenario``."""
    weight = scenario.weight(row)
    gross = row.get("gross_gamma_exposure")
    return weight * gross if weight is not None and gross is not None else None


# Row measures --------------------------------------------------------------------------------
def measure(row, move=f.DEFAULT_GEX_MOVE):
    """Row (strike, right, gamma, delta, open_interest, multiplier, future_price, ...) plus every
    per-option measure. Nothing is filled in: a missing input gives NULL measures. Gamma and F are in the
    quote unit; USD measures use the point value (multiplier / ``price_magnifier``, formulas.py)."""
    g, d, oi, mult, price = (
        row.get(k)
        for k in ("gamma", "delta", "open_interest", "multiplier", "future_price")
    )
    usd = f.row_point_value(row)
    gross = f.gross_gamma_exposure(g, oi, usd, price, move)
    return dict(
        row,
        raw_gamma=g,
        gamma_oi=f.gamma_oi(g, oi),
        abs_gamma_oi=f.abs_gamma_oi(g, oi),
        delta_change_1usd_bbl=f.delta_change_1usd_bbl(g, oi, mult),
        delta_notional_change_1usd=f.delta_notional_change_1usd(g, oi, usd, price),
        gamma_notional_1pct=f.gamma_notional_1pct(g, oi, usd, price, move),
        gamma_curvature_pnl_1pct=f.gamma_curvature_pnl_1pct(g, oi, usd, price, move),
        gross_gamma_exposure=gross,
        signed_gex_proxy=f.signed_gex_proxy(gross, row.get("right")),
        delta_oi=f.delta_oi(d, oi),
        delta_notional=f.delta_notional(d, oi, usd, price),
        moneyness=f.moneyness(row.get("strike"), price),
        distance_pct=f.moneyness_pct(row.get("strike"), price),
    )


# Helpers -------------------------------------------------------------------------------------
def _sum(values):
    present = [v for v in values if v is not None]
    return (sum(present) if present else None), len(present)


def share(part, whole):
    """part / whole; NULL when either is NULL or whole is 0 (no gamma means no shares)."""
    return part / whole if part is not None and whole else None


def ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def _mean(values):
    present = [v for v in values if v is not None]
    return sum(present) / len(present) if present else None


def _weighted(rows, value, weight="gross_gamma_exposure"):
    pairs = [
        (r[weight], value(r))
        for r in rows
        if r.get(weight) is not None and value(r) is not None
    ]
    total = sum(w for w, _ in pairs)
    return sum(w * v for w, v in pairs) / total if pairs and total else None


# Aggregation ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class GammaSettings:
    move: float = f.DEFAULT_GEX_MOVE
    top_n: int = 5
    cluster_width_pct: float = 2.0  # a cluster spans at most this % of F (2.0 = +/-1%)
    max_clusters: int = 3


def totals(rows, scenarios=SCENARIOS.values()):
    """Additive totals per side (call_/put_/combined) with coverage counts, scenarios and put/call split."""
    out = dict(
        contracts=len(rows),
        calls=sum(r["right"] == "C" for r in rows),
        puts=sum(r["right"] == "P" for r in rows),
        with_gamma=sum(r.get("raw_gamma") is not None for r in rows),
        with_oi=sum(r.get("open_interest") is not None for r in rows),
    )
    for prefix, right in SIDES:
        side = [r for r in rows if right is None or r["right"] == right]
        for name in ADDITIVE:
            out[f"{prefix}{name}"], out[f"{prefix}{name}_count"] = _sum(
                r.get(name) for r in side
            )
    call, put, gross = (
        out["call_gross_gamma_exposure"],
        out["put_gross_gamma_exposure"],
        out["gross_gamma_exposure"],
    )
    out.update(
        total_call_gross_gamma=call,
        total_put_gross_gamma=put,
        call_gamma_share=share(call, gross),
        put_gamma_share=share(put, gross),
        call_put_gamma_ratio=ratio(call, put),
    )
    out["scenarios"] = {}
    for s in scenarios:
        values = {
            p: _sum(
                dealer_gamma(r, s) for r in rows if right is None or r["right"] == right
            )
            for p, right in SIDES
        }
        out["scenarios"][s.name] = dict(
            total=values[""][0],
            calls=values["call_"][0],
            puts=values["put_"][0],
            count=values[""][1],
        )
    return out


def coverage(summary):
    """Data coverage of a summary (totals / cached summary): option rows with OI, with gamma, and with
    an exposure (gamma, OI, multiplier and F all present). Exposure sums cover only those rows, so
    ``complete`` is False whenever a total understates the selected chain. None without a summary."""
    if not summary:
        return None
    rows = summary.get("contracts") or 0
    with_oi, with_gamma = summary.get("with_oi"), summary.get("with_gamma")
    with_exposure = summary.get("gross_gamma_exposure_count")
    return dict(
        contracts=rows,
        with_oi=with_oi,
        with_gamma=with_gamma,
        with_exposure=with_exposure,
        oi_coverage=share(with_oi, rows),
        gamma_coverage=share(with_gamma, rows),
        exposure_coverage=share(with_exposure, rows),
        complete=bool(rows) and with_exposure == rows,
    )


NEAR_BANDS_PCT = (2.0, 5.0)  # share of gross gamma within +/- these distances of F
FAR_BAND_PCT = 10.0  # share of gross gamma farther than this


def distance_stats(rows):
    """Where gross gamma sits relative to each row's own future price (valid across futures).
    Bands use |distance_pct|: within = at most the band, beyond = strictly more."""
    weighted = [
        r
        for r in rows
        if r.get("gross_gamma_exposure") is not None
        and r.get("distance_pct") is not None
    ]
    total = sum(r["gross_gamma_exposure"] for r in weighted)

    def band(keep):
        # rounded: (110 / 100 - 1) * 100 is 10.000000000000009 in floating point
        return share(
            sum(
                r["gross_gamma_exposure"]
                for r in weighted
                if keep(round(abs(r["distance_pct"]), 9))
            ),
            total,
        )

    out = {
        f"share_within_{b:g}pct": band(lambda d, b=b: d <= b) for b in NEAR_BANDS_PCT
    }
    out[f"share_beyond_{FAR_BAND_PCT:g}pct"] = band(lambda d: d > FAR_BAND_PCT)
    out.update(
        gamma_weighted_absolute_distance_pct=_weighted(
            weighted, lambda r: abs(r["distance_pct"])
        ),
        gamma_weighted_distance_pct=_weighted(weighted, lambda r: r["distance_pct"]),
        gamma_weighted_moneyness=_weighted(weighted, lambda r: r["moneyness"]),
    )
    return out


def strike_profile(rows, future_price):
    """Per strike: call/put/combined sums of every additive measure. Combined sums the values present
    (coverage in ``with_exposure``), so one missing side does not hide the other side's gamma."""
    by_strike = {}
    for r in rows:
        by_strike.setdefault(r["strike"], []).append(r)
    out = []
    for strike in sorted(by_strike):
        group = by_strike[strike]
        row = dict(
            strike=strike,
            contracts=len(group),
            with_exposure=sum(r.get("gross_gamma_exposure") is not None for r in group),
            moneyness=f.moneyness(strike, future_price),
            distance_pct=f.moneyness_pct(strike, future_price),
        )
        for prefix, right in SIDES:
            side = [r for r in group if right is None or r["right"] == right]
            for name in ADDITIVE:
                row[f"{prefix}{name}"] = _sum(r.get(name) for r in side)[0]
        out.append(row)
    return out


def _best(strikes, field):
    """Largest value of ``field``; ties go to the lower strike. NULL/zero values never win."""
    candidates = [s for s in strikes if s.get(field)]
    return (
        max(candidates, key=lambda s: (s[field], -s["strike"])) if candidates else None
    )


def _window_sum(strikes, field, lo, hi):
    return sum(
        s[field]
        for s in strikes
        if lo <= s["strike"] <= hi and s.get(field) is not None
    )


def wall(strikes, field, future_price, total, settings=GammaSettings()):
    """Largest-``field`` strike with its neighbourhood (+/- cluster_width/2 % of F): a high
    neighbourhood share means a broad zone, a value close to the neighbourhood an isolated bar."""
    best = _best(strikes, field)
    if best is None:
        return None
    half = (future_price or 0) * settings.cluster_width_pct / 200.0
    neighbourhood = (
        _window_sum(strikes, field, best["strike"] - half, best["strike"] + half)
        if half
        else best[field]
    )
    return dict(
        strike=best["strike"],
        value=best[field],
        share=share(best[field], total),
        distance_pct=best["distance_pct"],
        neighbourhood_low=best["strike"] - half,
        neighbourhood_high=best["strike"] + half,
        neighbourhood_value=neighbourhood,
        neighbourhood_share=share(neighbourhood, total),
        peak_share_of_neighbourhood=share(best[field], neighbourhood),
    )


def clusters(
    strikes, future_price, total, field="gross_gamma_exposure", settings=GammaSettings()
):
    """Non-overlapping strike windows (width cluster_width_pct % of F) with the most ``field``,
    chosen greedily: the best window, then the best among the remaining strikes, ..."""
    width = (future_price or 0) * settings.cluster_width_pct / 100.0
    remaining = sorted((s for s in strikes if s.get(field)), key=lambda s: s["strike"])
    out = []
    while remaining and len(out) < settings.max_clusters and width > 0:
        # sliding window over sorted strikes: [i, j) = strikes within ``width`` of strike i
        prefix = [0.0]
        for s in remaining:
            prefix.append(prefix[-1] + s[field])
        best, j = None, 0
        for i, start in enumerate(remaining):
            while (
                j < len(remaining) and remaining[j]["strike"] - start["strike"] <= width
            ):
                j += 1
            if best is None or prefix[j] - prefix[i] > best[0]:
                best = (prefix[j] - prefix[i], i, j)
        window = remaining[best[1] : best[2]]
        value = sum(s[field] for s in window)
        peak = max(window, key=lambda s: (s[field], -s["strike"]))
        center = sum(s["strike"] * s[field] for s in window) / value
        out.append(
            dict(
                rank=len(out) + 1,
                low=window[0]["strike"],
                high=window[-1]["strike"],
                center=center,
                center_distance_pct=f.moneyness_pct(center, future_price),
                peak_strike=peak["strike"],
                strikes=len(window),
                value=value,
                share=share(value, total),
            )
        )
        used = {s["strike"] for s in window}
        remaining = [s for s in remaining if s["strike"] not in used]
    return out


def concentration(strikes, future_price, total, settings=GammaSettings()):
    """Largest strikes, top-N share, walls and clusters of one strike profile (one future price)."""
    ranked = sorted(
        (s for s in strikes if s.get("gross_gamma_exposure")),
        key=lambda s: (-s["gross_gamma_exposure"], s["strike"]),
    )
    top = [
        dict(
            rank=i + 1,
            strike=s["strike"],
            value=s["gross_gamma_exposure"],
            share=share(s["gross_gamma_exposure"], total),
            distance_pct=s["distance_pct"],
        )
        for i, s in enumerate(ranked[: settings.top_n])
    ]
    found = clusters(strikes, future_price, total, settings=settings)
    return dict(
        largest_gross_gamma_strike=_strike_of(_best(strikes, "gross_gamma_exposure")),
        largest_call_gamma_strike=_strike_of(
            _best(strikes, "call_gross_gamma_exposure")
        ),
        largest_put_gamma_strike=_strike_of(_best(strikes, "put_gross_gamma_exposure")),
        top_strikes=top,
        top_strikes_share=share(sum(t["value"] for t in top), total) if top else None,
        gamma_weighted_strike=_weighted(strikes, lambda s: s["strike"]),
        call_gamma_wall=wall(
            strikes,
            "call_gross_gamma_exposure",
            future_price,
            _sum(s.get("call_gross_gamma_exposure") for s in strikes)[0],
            settings,
        ),
        put_gamma_wall=wall(
            strikes,
            "put_gross_gamma_exposure",
            future_price,
            _sum(s.get("put_gross_gamma_exposure") for s in strikes)[0],
            settings,
        ),
        gross_gamma_wall=wall(
            strikes, "gross_gamma_exposure", future_price, total, settings
        ),
        dominant_gamma_cluster=found[0] if found else None,
        clusters=found,
    )


def _strike_of(row):
    return row["strike"] if row else None


def summarize(
    rows,
    *,
    settings=GammaSettings(),
    scenarios=SCENARIOS.values(),
    with_strikes=True,
    future_price=None,
):
    """Totals, distance statistics and, for one future price, the strike profile and concentration.

    ``future_price`` is the reference F of the strike profile (default: mean F of the rows). Pass
    with_strikes=False across futures: strikes of different futures do not share one price axis.
    """
    price = future_price
    if (
        price is None and len({r.get("future_con_id") for r in rows}) <= 1
    ):  # one future = one price axis
        price = _mean(r.get("future_price") for r in rows)
    if with_strikes and price is None and rows:
        raise ValueError(
            "a strike profile needs one future price: pass future_price or rows of one future"
        )
    out = dict(future_price=price, **totals(rows, scenarios), **distance_stats(rows))
    if with_strikes:
        strikes = strike_profile(rows, price)
        out.update(
            concentration(strikes, price, out["gross_gamma_exposure"], settings),
            strikes=strikes,
        )
    return out


# Futures ranking as of the snapshot ----------------------------------------------------------
def contract_ranks(futures, trading_date):
    """{con_id: rank} among ``futures`` (dicts with con_id, last_trade_date YYYYMMDD) that had not
    expired on ``trading_date`` (YYYY-MM-DD): 1 = front. A future trades through its last trade
    date, so it is still front on that date and drops out the next trading date."""
    day = str(trading_date)[:10].replace("-", "")
    live = sorted(
        (
            x
            for x in futures
            if x["last_trade_date"] and x["last_trade_date"][:8] >= day
        ),
        key=lambda x: (x["last_trade_date"], x["con_id"]),
    )
    return {x["con_id"]: i + 1 for i, x in enumerate(live)}


def rank_label(rank):
    if rank is None:
        return "expired"
    return POSITION_LABELS[rank - 1] if rank <= len(POSITION_LABELS) else f"{rank}th"


# Profile of one snapshot ---------------------------------------------------------------------
COMPONENT_FIELDS = (
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "gamma_oi",
    "gamma_notional_1pct",
    "gamma_curvature_pnl_1pct",
    "delta_oi",
    "delta_notional",
    "call_delta_notional",
    "put_delta_notional",
)


CONTRACT_FIELDS = (
    "option_con_id",
    "strike",
    "right",
    "captured_at",
    "future_price",
    "multiplier",
    "raw_gamma",
    "gamma_source",
    "delta",
    "open_interest",
    "volume",
    "moneyness",
    "distance_pct",
    "gamma_oi",
    "abs_gamma_oi",
    "delta_change_1usd_bbl",
    "delta_notional_change_1usd",
    "gamma_notional_1pct",
    "gamma_curvature_pnl_1pct",
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "delta_oi",
    "delta_notional",
)


def contract_row(row, scenarios=SCENARIOS.values()):
    """One measured option observation for output, with its hypothetical dealer gamma per scenario."""
    return dict(
        {k: row.get(k) for k in CONTRACT_FIELDS},
        dealer_gamma={s.name: dealer_gamma(row, s) for s in scenarios},
    )


def build_profile(
    rows,
    futures,
    trading_date,
    *,
    settings=GammaSettings(),
    scenarios=SCENARIOS.values(),
    with_strikes=True,
    with_contracts=False,
):
    """Hierarchy of one snapshot: total (with per-future components) -> futures (each with
    all_expiries and per-expiry summaries). ``rows`` are raw rows (see gamma_store.snapshot_rows);
    ``futures`` every known future of the symbol (for the rank at the snapshot date).
    ``with_contracts`` adds every option observation's measures to its expiry (``option_rows``)."""
    measured = [measure(r, settings.move) for r in rows]
    ranks = contract_ranks(futures, trading_date)
    by_future = {}
    for r in measured:
        by_future.setdefault(r["future_con_id"], []).append(r)
    out_futures = []
    for con_id, future_rows in by_future.items():
        first = future_rows[0]
        by_expiry = {}
        for r in future_rows:
            by_expiry.setdefault(r["expiry_id"], []).append(r)
        expiries = []
        for expiry_id, expiry_rows in sorted(
            by_expiry.items(),
            key=lambda kv: (kv[1][0]["option_expiry"], kv[1][0]["trading_class"]),
        ):
            e = expiry_rows[0]
            summary = summarize(
                expiry_rows,
                settings=settings,
                scenarios=scenarios,
                with_strikes=with_strikes,
            )
            expiries.append(
                dict(
                    expiry_id=expiry_id,
                    option_expiry=e["option_expiry"],
                    trading_class=e["trading_class"],
                    multiplier=e["multiplier"],
                    captured_at=max(r["captured_at"] for r in expiry_rows),
                    **summary,
                )
            )
            if with_contracts:
                expiries[-1]["option_rows"] = [
                    contract_row(r, scenarios) for r in expiry_rows
                ]
        rank = ranks.get(con_id)
        out_futures.append(
            dict(
                future_con_id=con_id,
                future=first["future"],
                future_expiry=first["future_expiry"],
                actual_contract=first["future"],
                contract_rank_at_snapshot=rank,
                contract_rank_label=rank_label(rank),
                option_expiries=[
                    dict(
                        expiry_id=e["expiry_id"],
                        option_expiry=e["option_expiry"],
                        trading_class=e["trading_class"],
                    )
                    for e in expiries
                ],
                all_expiries=summarize(
                    future_rows,
                    settings=settings,
                    scenarios=scenarios,
                    with_strikes=with_strikes,
                ),
                expiries=expiries,
            )
        )
    out_futures.sort(
        key=lambda x: (
            x["contract_rank_at_snapshot"] is None,
            x["contract_rank_at_snapshot"] or 0,
            x["future_expiry"] or "",
        )
    )
    total = summarize(
        measured, settings=settings, scenarios=scenarios, with_strikes=False
    )
    gross = total["gross_gamma_exposure"]
    total["components"] = [
        dict(
            future_con_id=x["future_con_id"],
            future=x["future"],
            contract_rank_at_snapshot=x["contract_rank_at_snapshot"],
            share_of_gross=share(x["all_expiries"]["gross_gamma_exposure"], gross),
            **{k: x["all_expiries"][k] for k in COMPONENT_FIELDS},
            scenarios=x["all_expiries"]["scenarios"],
        )
        for x in out_futures
    ]
    return dict(total=total, futures=out_futures)

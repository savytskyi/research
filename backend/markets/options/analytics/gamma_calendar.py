"""Calendarized gamma exposure surface: modeled gamma of TODAY's option book over future calendar dates x
hypothetical futures prices.

Unlike the multi-day heatmap (gamma_snapshot_heatmap.py, observed snapshots), nothing here is observed after the snapshot:
the surface ages one snapshot forward in time. For every column (a future calendar date) and row (a
hypothetical price of the axis future), every option of the selection is repriced with Black-76 (black76.py,
the same gamma as the static-IV price profile, gamma_profile.py):

    T(t)   = (option expiry cut-off - t) / 365 days       series last trading time;
                                                            T <= 0 -> the option has expired and is left out
    σ      = observed IV of that option (+ parallel shift in vol points, floored at 1 %)    frozen
    OI     = open interest of the snapshot                                                    frozen
    F_i    = P x F_i,ref / F_axis,ref                     each option against the future it exercises into
    D      = 1 / growth(discounting, r, T)                CME LO premium paid up front: e^{-rT}
    Γ      = Black-76 gamma(F_i, K, T, σ, D)

and summed with the multiplier exactly once, in one of the existing gamma units (formulas.py):

    usd_1pct      |Γ|·OI·mult·F_i²·0.01        USD of delta notional per 1 % move  (= gross_gamma_exposure)
    futures_1usd  |Γ|·OI·mult / futures mult   futures contracts of delta per +1 USD/bbl (= gamma_oi for CL)

Calls and puts are kept apart (Black-76 gamma is never negative), so the sign is applied afterwards by an
explicit, selectable scenario (dealer_scenarios.SCENARIOS A / B): A = calls +, puts - = the signed GEX proxy.
Open interest has no side, so a signed surface is an ASSUMPTION, never observed dealer exposure.

Futures mapping: one futures contract (``axis``) gives the price axis. With one future selected, P is its
price and F_i = P. With several futures, every future moves by the same PERCENTAGE as the axis future (a
parallel proportional shift of the curve, calendar spreads scaled with it); the axis is then labelled
"front-equivalent price". No option is ever repriced against another contract's price level.

Columns: column 0 is the snapshot itself (each option at its own capture time, so it equals the static-IV
price profile at the snapshot); column k >= 1 is calendar day k at ``eval_time`` (default 09:00 ET).
An option is live only while that instant precedes its resolved cutoff. Every calendar day is a column.
Weekends and CME holidays are flagged and time decay runs in calendar time (ACT/365).

Rows: multiples of ``step`` (strike-aligned; auto 0.10 .. 5 USD for about 120 rows). Each cell is the mean of
``subsamples`` prices evenly spaced inside the row, so a narrow gamma spike of an option near expiry is
not lost between two rows (a sampled cell could miss it entirely).
"""

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from backend.markets.pricing import cme_calendar

from ..rates import growth_factor
from ..volatility.pipeline import SECONDS_PER_YEAR, parse_time
from . import black76, comparison
from . import formulas as f
from . import gamma as g
from . import gamma_history as h
from . import gamma_profile as gp

METHOD_VERSION = "gamma-calendar-2"
HORIZONS = (7, 14, 30, 45, 60)
RANGES = (10, 20, 30)
IV_SHIFTS = (-10.0, -5.0, 0.0, 5.0, 10.0)
KINDS = ("all", "weekly", "monthly")
UNITS_CHOICES = ("usd_1pct", "futures_1usd")
STEPS = (0.1, 0.25, 0.5, 1.0, 2.0, 5.0)
TARGET_ROWS = 120
MAX_ROWS = 401
MIN_IV = black76.MIN_SCENARIO_IV
SIGNIFICANT_SHARE = 0.05  # an expiry with at least this share of the gross at the reference is "significant"
TOP_LEVELS = 3

UNITS = dict(
    usd_1pct="USD of delta notional per 1% move of each option's own future at the hypothetical price "
    "(|Γ|·OI·mult·F²·0.01, the gross_gamma_exposure unit)",
    futures_1usd="futures contracts of delta per +1 USD/bbl of each option's own future (|Γ|·OI·option mult / "
    "futures mult; for CL = Γ·OI)",
    price="USD/bbl of the axis future (several futures: front-equivalent price, every future moved by the same %)",
    iv_shift="volatility points added to every option's observed IV (5 = +5 vol points)",
)
DEFINITIONS = dict(
    surface="Modeled gamma of the CURRENT option book (open interest frozen) at each future calendar date and "
    "hypothetical futures price: Black-76 with time to expiry recomputed, IV frozen (or shifted in "
    "parallel), contracts after their expiry left out. A what-if grid, not a forecast of price, IV or OI.",
    gross="Calls + puts, every option positive: where gamma would sit. No positioning claim.",
    scenario_a="A · dealers long calls, short puts (calls +, puts −) = the Signed GEX Proxy. Assumed, not observed.",
    scenario_b="B · dealers short calls, long puts (calls −, puts +): the mirror of A. Assumed, not observed.",
    negative_region="Under the chosen sign scenario: IF dealers held that positioning, their delta hedging would "
    "buy rallies / sell dips there (amplifying). Conditional on an assumption.",
    positive_region="Under the chosen sign scenario: IF dealers held that positioning, hedging would sell rallies / "
    "buy dips there (dampening). Conditional on an assumption.",
    flip="Hypothetical price where the scenario-signed surface changes sign (A and B share it). A gamma_flip_proxy, "
    "not an observed dealer gamma flip.",
    implied_move="±1σ cone: F·(1 ± σ_ATM(t)·√t), σ_ATM from each expiry's OTM smile at K = F, total variance "
    "interpolated in time between expiries (flat beyond). The options-implied range, not a forecast.",
    multi_future="Several futures: every future is moved by the same percentage as the axis (front) future; "
    "options are repriced against their own future only.",
)
ASSUMPTIONS = [
    "Open interest is frozen at the snapshot: no new positions, closes or rolls between now and each date.",
    "Implied volatility is frozen per option (sticky strike), or shifted in parallel by the chosen vol points.",
    "The futures price is a hypothetical axis, not a forecast; several futures move by the same %.",
    "Time to expiry runs in calendar time (ACT/365) to the series last trading time; expired options are dropped.",
    "Black-76 European gamma with the snapshot's discount rate; early exercise, smile dynamics and jumps ignored.",
    "Signed surfaces assume a dealer side for all open interest (scenario A or B): positioning is not observed.",
]


@dataclass(frozen=True)
class CalendarSettings:
    horizon_days: int = 30
    range_pct: float = 20.0
    price_min: float | None = None  # custom range (both or neither)
    price_max: float | None = None
    step: float | None = None  # None = auto
    iv_shift: float = 0.0  # vol points
    unit: str = "usd_1pct"
    eval_time: str = "09:00"
    eval_timezone: str = "America/New_York"
    subsamples: int = 3

    def __post_init__(self):
        if self.unit not in UNITS_CHOICES:
            raise ValueError(f"unit must be one of {UNITS_CHOICES}")
        if not 1 <= self.horizon_days <= 90:
            raise ValueError("horizon_days must be between 1 and 90")
        if (self.price_min is None) != (self.price_max is None):
            raise ValueError("pass both price_min and price_max, or neither")
        if self.price_min is not None and not 0 < self.price_min < self.price_max:
            raise ValueError("need 0 < price_min < price_max")
        if self.price_min is None and not 0 < self.range_pct < 100:
            raise ValueError("range_pct must be in (0, 100)")
        if self.step is not None and not self.step > 0:
            raise ValueError("step must be positive")
        if not -50 <= self.iv_shift <= 50:
            raise ValueError("iv_shift must be within ±50 vol points")
        if self.subsamples < 1:
            raise ValueError("subsamples must be at least 1")


def _sig(value, digits=5):
    if value is None:
        return None
    value = float(value)
    if value == 0 or not math.isfinite(value):
        return 0.0 if value == 0 else None
    return round(value, digits - 1 - int(math.floor(math.log10(abs(value)))))


def _iso(moment):
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


# Columns and rows ----------------------------------------------------------------------------
def columns(captured_at, settings):
    """Column 0 = the snapshot; column k = calendar day k after the snapshot's date (eval zone) at eval_time."""
    zone = ZoneInfo(settings.eval_timezone)
    start = captured_at.astimezone(zone).date()
    hour, minute = (int(x) for x in settings.eval_time.split(":"))
    out = []
    for k in range(settings.horizon_days + 1):
        day = start + timedelta(days=k)
        at = captured_at if k == 0 else datetime.combine(day, time(hour, minute), zone)
        holiday = cme_calendar.holiday(day)
        out.append(
            dict(
                index=k,
                date=day.isoformat(),
                at=at,
                at_iso=_iso(at),
                anchor="snapshot" if k == 0 else "eval_time",
                weekday=day.strftime("%a"),
                session=cme_calendar.is_session(day),
                weekend=day.weekday() >= 5,
                holiday=holiday,
            )
        )
    return out


def auto_step(lo, hi):
    return next((s for s in STEPS if (hi - lo) / s <= TARGET_ROWS), STEPS[-1])


def price_rows(reference, settings):
    """(rows ascending, step, lo, hi): multiples of the step inside the range (strike-aligned)."""
    if settings.price_min is not None:
        lo, hi = settings.price_min, settings.price_max
    else:
        lo, hi = (
            reference * (1 - settings.range_pct / 100.0),
            reference * (1 + settings.range_pct / 100.0),
        )
    step = settings.step or auto_step(lo, hi)
    k0, k1 = math.ceil(lo / step - 1e-9), math.floor(hi / step + 1e-9)
    rows = [round(k * step, 6) for k in range(k0, k1 + 1) if k * step > 0]
    if len(rows) > MAX_ROWS:
        raise ValueError(
            f"{len(rows)} price rows: use a larger step or a narrower range (max {MAX_ROWS})"
        )
    if len(rows) < 2:
        raise ValueError(
            "the price range holds fewer than two rows: widen it or use a smaller step"
        )
    return rows, step, lo, hi


# Option book ---------------------------------------------------------------------------------
@dataclass
class Book:
    """Model inputs of one snapshot selection (rows with OI > 0 and a usable IV), as aligned arrays."""

    rows: list
    strike: np.ndarray
    iv: np.ndarray
    is_call: np.ndarray
    oi: np.ndarray
    mult: np.ndarray
    usd: np.ndarray  # point value: USD per quoted price unit (formulas.row_point_value)
    fut_mult: np.ndarray
    captured: np.ndarray  # epoch seconds of each observation
    cutoff: np.ndarray  # epoch seconds of each option's expiry cut-off
    future: np.ndarray  # con_id per row
    expiry: np.ndarray  # index into ``expiries``
    con_id: np.ndarray  # option con_id (matching across snapshots)
    expiries: list
    references: (
        dict  # con_id -> reference price (mean observation price, as gamma_profile)
    )
    contracts: dict  # con_id -> dict(contract, future_expiry)
    excluded: dict = field(default_factory=dict)
    zero_oi_rows: int = 0
    observed: dict = field(default_factory=dict)

    def take(self, mask):
        out = replace(self, rows=[r for r, m in zip(self.rows, mask) if m])
        for name in (
            "strike",
            "iv",
            "is_call",
            "oi",
            "mult",
            "usd",
            "fut_mult",
            "captured",
            "cutoff",
            "future",
            "expiry",
            "con_id",
        ):
            setattr(out, name, getattr(self, name)[mask])
        return out

    @property
    def size(self):
        return int(self.strike.size)


def _epoch(moment):
    return moment.timestamp()


def build_book(measured, profile_settings, futures_multipliers, contracts_meta):
    """Book from gamma.measure rows. Exclusions follow gamma_profile.prepare (no OI / multiplier / IV / F,
    expired at capture) with their observed gross. Observed zero OI is kept for comparison."""
    by_future = {}
    for r in measured:
        by_future.setdefault(r["future_con_id"], []).append(r)
    references = {
        c: g._mean(r.get("future_price") for r in rs) for c, rs in by_future.items()
    }
    references = {c: p for c, p in references.items() if p}
    rate_free = type(
        "R", (), dict(rate=0.0)
    )()  # discount is recomputed per column; prepare only filters here
    inputs = gp.prepare(measured, profile_settings, rate_free)
    kept = [r for r in inputs.rows if r["future_con_id"] in references]
    zero = sum(1 for r in inputs.rows if not r["open_interest"] > 0)
    cutoffs = {
        (r["future_con_id"], r["option_expiry"], r["trading_class"]): r["expires_at"]
        for r in kept
    }
    keys = sorted(
        cutoffs,
        key=lambda k: (
            k[1],
            contracts_meta.get(k[0], {}).get("future_expiry") or "",
            k[2],
        ),
    )
    index = {k: i for i, k in enumerate(keys)}
    expiries = []
    for con_id, expiry, trading_class in keys:
        cut = cutoffs[con_id, expiry, trading_class]
        expiries.append(
            dict(
                contract=contracts_meta.get(con_id, {}).get("contract"),
                future_con_id=con_id,
                option_expiry=expiry,
                trading_class=trading_class,
                kind=h.expiry_kind(trading_class),
                monthly=h.expiry_kind(trading_class) == "monthly",
                cutoff=_iso(cut),
                cutoff_epoch=_epoch(cut),
            )
        )
    observed = {
        f"{prefix}{name}": g._sum(r.get(field) for r in rows)[0]
        for prefix, rows in (("", measured), ("kept_", kept))
        for name, field in (("gross", "gross_gamma_exposure"), ("gamma_oi", "gamma_oi"))
    }
    arr = lambda values, dtype=float: np.array(list(values), dtype=dtype)
    return Book(
        rows=kept,
        strike=arr(r["strike"] for r in kept),
        iv=arr(r["iv"] for r in kept),
        is_call=arr((r["right"] == "C" for r in kept), bool),
        oi=arr(r["open_interest"] for r in kept),
        mult=arr(r["multiplier"] for r in kept),
        usd=arr(f.row_point_value(r) for r in kept),
        fut_mult=arr(
            futures_multipliers.get(r["future_con_id"]) or r["multiplier"] for r in kept
        ),
        captured=arr(_epoch(parse_time(r["captured_at"])) for r in kept),
        cutoff=arr(
            expiries[
                index[(r["future_con_id"], r["option_expiry"], r["trading_class"])]
            ]["cutoff_epoch"]
            for r in kept
        ),
        future=arr((r["future_con_id"] for r in kept), np.int64),
        expiry=arr(
            (
                index[(r["future_con_id"], r["option_expiry"], r["trading_class"])]
                for r in kept
            ),
            np.int64,
        ),
        con_id=arr((r.get("option_con_id") or -1 for r in kept), np.int64),
        expiries=expiries,
        references=references,
        contracts=contracts_meta,
        excluded=inputs.excluded,
        zero_oi_rows=zero,
        observed=observed,
    )


def select_kind(book, kind=None, expiry=None, trading_class=None):
    """Weekly / monthly / one expiry subset (rows and expiry list renumbered)."""
    if kind in (None, "all") and expiry is None:
        return book
    keep = []
    for i, e in enumerate(book.expiries):
        if expiry is not None:
            ok = e["option_expiry"] == expiry and (
                trading_class is None or e["trading_class"] == trading_class
            )
        else:
            ok = e["monthly"] if kind == "monthly" else not e["monthly"]
        if ok:
            keep.append(i)
    remap = np.full(len(book.expiries), -1, dtype=np.int64)
    remap[keep] = np.arange(len(keep))
    out = book.take(np.isin(book.expiry, keep))
    out.expiry = remap[out.expiry]
    out.expiries = [book.expiries[i] for i in keep]
    return out


# Evaluation ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Model:
    discounting: str
    rate: float
    move: float
    unit: str
    iv_shift: float


def _discount(model, years):
    if model.discounting == "premium_paid_upfront":
        return np.exp(-model.rate * years)
    return np.array(
        [1.0 / growth_factor(model.discounting, model.rate, t) for t in years],
        dtype=float,
    )


def exposure(book, model, ratio, prices, at, *, col0_times=None, oi=None, iv=None):
    """Per-option exposure (len(prices) x n) at instant ``at`` (epoch s; None = each row's own capture time,
    or ``col0_times``) and axis prices ``prices``; 0 for options expired at ``at``. ``ratio`` = F_i,ref /
    F_axis,ref per row; ``oi`` / ``iv`` override the book's."""
    prices = np.asarray(prices, dtype=float)
    oi = book.oi if oi is None else oi
    iv = book.iv if iv is None else iv
    now = (
        (col0_times if col0_times is not None else book.captured)
        if at is None
        else np.full(book.size, at)
    )
    years = (book.cutoff - now) / SECONDS_PER_YEAR
    live = years > 0
    out = np.zeros((prices.size, book.size))
    if not live.any():
        return out
    t, k = years[live], book.strike[live]
    vol = np.maximum(iv[live] + model.iv_shift / 100.0, MIN_IV)
    fwd = prices[:, None] * ratio[live][None, :]
    gam = black76.gamma_array(fwd, k, t, vol, _discount(model, t))
    if model.unit == "usd_1pct":
        x = gam * (oi[live] * book.usd[live]) * fwd * fwd * model.move
    else:
        x = gam * (oi[live] * book.mult[live] / book.fut_mult[live])
    out[:, live] = np.nan_to_num(np.abs(x))
    return out


def _groups(book):
    """One-hot (n x 2E): column 2e = calls of expiry e, 2e+1 = puts."""
    m = np.zeros((book.size, 2 * max(1, len(book.expiries))))
    if book.size:
        m[np.arange(book.size), 2 * book.expiry + (~book.is_call).astype(np.int64)] = (
            1.0
        )
    return m


def _sub_prices(rows, step, subsamples):
    offsets = (np.arange(subsamples) + 0.5) / subsamples - 0.5
    return (np.asarray(rows, dtype=float)[:, None] + step * offsets[None, :]).ravel()


def grid(
    book,
    model,
    ratio,
    rows,
    step,
    instants,
    subsamples,
    *,
    col0_times=None,
    iv=None,
    weights=None,
):
    """(C x R x G) sums of per-option exposure, G = columns of ``weights`` (n x G, default one-hot by expiry and side:
    column 2e = calls of expiry e, 2e+1 = puts). Exposure is linear in OI, so it is evaluated per contract once and
    every OI variant (e.g. previous vs current OI) is a weighted column: weights carry OI. Each cell is the mean over
    ``subsamples`` prices inside the row."""
    weights = _groups(book) * book.oi[:, None] if weights is None else weights
    sub = _sub_prices(rows, step, subsamples)
    unit_oi = np.ones(book.size)
    out = np.zeros((len(instants), len(rows), weights.shape[1]))
    for c, at in enumerate(instants):
        x = exposure(
            book, model, ratio, sub, at, col0_times=col0_times, oi=unit_oi, iv=iv
        )
        out[c] = (x @ weights).reshape(len(rows), subsamples, -1).mean(axis=1)
    return out


def line(book, model, ratio, price, instants, *, col0_times=None, oi=None, iv=None):
    """Exact (not row-averaged) values at one axis price per column: (C x 2E)."""
    groups = _groups(book)
    return np.array(
        [
            (
                exposure(
                    book, model, ratio, [price], at, col0_times=col0_times, oi=oi, iv=iv
                )
                @ groups
            )[0]
            for at in instants
        ]
    )


def ratios(book, axis_con_id, references=None):
    references = references or book.references
    axis = references[axis_con_id]
    return np.array([references[c] / axis for c in book.future], dtype=float)


# ATM IV and implied move --------------------------------------------------------------------
def atm_ivs(book_all, atm_band):
    """{expiry index: σ_ATM} from each expiry's OTM smile at K = F (formulas.smile_point), over ALL rows of the
    snapshot selection (OI does not matter for IV)."""
    by = {}
    for r in book_all:
        if r.get("iv") is None or not r["iv"] > 0:
            continue
        slot = by.setdefault(
            (r["future_con_id"], r["option_expiry"], r["trading_class"]), {}
        ).setdefault(r["strike"], {})
        slot["call_iv" if r["right"] == "C" else "put_iv"] = r["iv"]
    out = {}
    for key, strikes in by.items():
        prices = [
            r["future_price"]
            for r in book_all
            if (r["future_con_id"], r["option_expiry"], r["trading_class"]) == key
            and r.get("future_price")
        ]
        if not prices:
            continue
        fwd = sum(prices) / len(prices)
        smile = [
            (k, f.smile_point(k, fwd, s.get("call_iv"), s.get("put_iv"), atm_band)[0])
            for k, s in sorted(strikes.items())
        ]
        out[key] = f.interpolate_at([p for p in smile if p[1] is not None], fwd)
    return {k: v for k, v in out.items() if v}


def implied_cone(term, captured_epoch, instants, iv_shift):
    """σ_ATM(t)·√t per column (fraction of F). ``term`` = [(years to expiry at capture, σ_ATM)] ascending;
    total variance σ²T is interpolated linearly in time, σ held flat before the first and after the last."""
    term = sorted((t, max(s + iv_shift / 100.0, MIN_IV)) for t, s in term if t > 0)
    out = []
    for at in instants:
        t = 0.0 if at is None else max(0.0, (at - captured_epoch) / SECONDS_PER_YEAR)
        if not term or t <= 0:
            out.append(0.0 if term else None)
            continue
        if t <= term[0][0]:
            var = term[0][1] ** 2 * t
        elif t >= term[-1][0]:
            var = term[-1][1] ** 2 * t
        else:
            for (t0, s0), (t1, s1) in zip(term, term[1:]):
                if t0 <= t <= t1:
                    w0, w1 = s0 * s0 * t0, s1 * s1 * t1
                    var = w0 if t1 == t0 else w0 + (w1 - w0) * (t - t0) / (t1 - t0)
                    break
        out.append(math.sqrt(var))
    return out


# Surface -------------------------------------------------------------------------------------
def _crossings(prices, values, evaluate=None, iterations=0):
    return [
        dict(price=_sig(c["x"], 7), direction=c["direction"], method=c["method"])
        for c in gp.zero_crossings(list(prices), list(values), evaluate, iterations)
    ]


def _nearest(crossings, reference):
    return (
        min(crossings, key=lambda c: (abs(c["price"] - reference), c["price"]))
        if crossings
        else None
    )


def surface(
    book,
    *,
    axis_con_id,
    model,
    settings,
    atm_term,
    captured_at,
    previous=None,
    atm_band=None,
):
    """The calendarized surface of ``book`` on the axis of ``axis_con_id`` (see module docstring)."""
    reference = book.references[axis_con_id]
    rows, step, lo, hi = price_rows(reference, settings)
    cols = columns(captured_at, settings)
    instants = [None] + [_epoch(c["at"]) for c in cols[1:]]
    ratio = ratios(book, axis_con_id)
    E = len(book.expiries)
    cube = grid(
        book, model, ratio, rows, step, instants, settings.subsamples
    )  # C x R x 2E
    calls, puts = cube[:, :, 0::2].sum(axis=2), cube[:, :, 1::2].sum(axis=2)  # C x R
    gross_e = cube[:, :, 0::2] + cube[:, :, 1::2]  # C x R x E
    ref = line(book, model, ratio, reference, instants)  # C x 2E
    ref_calls, ref_puts = ref[:, 0::2], ref[:, 1::2]

    # Dominant expiries per cell (top two by gross share).
    dominant = []
    for c in range(len(cols)):
        col = []
        for r in range(len(rows)):
            v = gross_e[c, r]
            total = v.sum()
            if not total > 0 or E == 0:
                col.append(None)
                continue
            top = np.argsort(-v)[:2]
            col.append(
                [x for i in top if v[i] > 0 for x in (int(i), _sig(v[i] / total, 3))]
            )
        dominant.append(col)

    captured_epoch = _epoch(captured_at)
    col_epochs = [captured_epoch] + instants[1:]
    # Column validity: live contracts, OI still live, expiries on that date, gamma within a day of expiry.
    total_oi = float(book.oi.sum()) or None
    for c, col in enumerate(cols):
        at = col_epochs[c]
        now = book.captured if c == 0 else np.full(book.size, at)
        live = book.cutoff > now
        col["live_contracts"] = int(live.sum())
        col["live_oi_share"] = (
            _sig(float(book.oi[live].sum()) / total_oi, 4) if total_oi else None
        )
        day = col["date"]
        col["expiring"] = [
            i
            for i, e in enumerate(book.expiries)
            if datetime.fromisoformat(e["cutoff"].replace("Z", "+00:00"))
            .astimezone(ZoneInfo(settings.eval_timezone))
            .date()
            .isoformat()
            == day
        ]
        near = live & ((book.cutoff - now) < 86400)
        gross_ref = ref_calls[c].sum() + ref_puts[c].sum()
        near_ref = sum(
            ref_calls[c][e] + ref_puts[c][e] for e in set(book.expiry[near].tolist())
        )
        col["within_1d_share"] = (
            _sig(near_ref / gross_ref, 3) if gross_ref > 0 else None
        )
        col["at"] = col.pop("at_iso")

    # Signed (scenario A) zero crossings per column, refined at the snapshot.
    flips = []
    for c in range(len(cols)):
        signed = calls[c] - puts[c]
        if c == 0:

            def evaluate(p):
                v = line(book, model, ratio, p, [None])[0]
                return float(v[0::2].sum() - v[1::2].sum())

            cr = _crossings(rows, signed, evaluate, 50)
        else:
            cr = _crossings(rows, signed)
        flips.append(dict(crossings=cr, nearest=_nearest(cr, reference)))

    cone = implied_cone(atm_term, captured_epoch, instants, model.iv_shift)

    # Peaks.
    gross = calls + puts
    signed_a = calls - puts

    def cell(c, r, value):
        return dict(
            column=int(c), date=cols[c]["date"], price=rows[r], value=_sig(value)
        )

    peaks = {}
    if gross.size and gross.max() > 0:
        c, r = np.unravel_index(np.argmax(gross), gross.shape)
        peaks["gross"] = cell(c, r, gross[c, r])
        col_peak = gross.max(axis=1)
        peaks["gross_date"] = dict(
            column=int(np.argmax(col_peak)),
            date=cols[int(np.argmax(col_peak))]["date"],
            value=_sig(col_peak.max()),
            price=rows[int(np.argmax(gross[int(np.argmax(col_peak))]))],
        )
        c, r = np.unravel_index(np.argmin(signed_a), signed_a.shape)
        peaks["signed_a_min"] = (
            cell(c, r, signed_a[c, r]) if signed_a[c, r] < 0 else None
        )
        c, r = np.unravel_index(np.argmax(signed_a), signed_a.shape)
        peaks["signed_a_max"] = (
            cell(c, r, signed_a[c, r]) if signed_a[c, r] > 0 else None
        )
        ref_gross = ref_calls.sum(axis=1) + ref_puts.sum(axis=1)
        j = int(np.argmax(ref_gross))
        peaks["reference_date"] = dict(
            column=j, date=cols[j]["date"], value=_sig(ref_gross[j]), price=reference
        )

    # Expiry contributions at the reference now, and the reference line before / after each expiry.
    ref0 = ref_calls[0] + ref_puts[0]
    ref0_total = float(ref0.sum())
    # Current gamma by expiry: column 0 at each future's own reference price and the OBSERVED IV (an IV
    # scenario is a what-if for the surface, not the current exposure), observed OI. Same line() evaluation
    # as the reference line, so the per-expiry values add up to the model's current total exactly.
    now = (
        ref[0]
        if model.iv_shift == 0
        else line(book, replace(model, iv_shift=0.0), ratio, reference, [None])[0]
    )
    now_calls, now_puts = now[0::2], now[1::2]
    now_total = float(now_calls.sum() + now_puts.sum())
    expiries = []
    for i, e in enumerate(book.expiries):
        mask = book.expiry == i
        now_i = float(now_calls[i] + now_puts[i])
        expiries.append(
            dict(
                {k: v for k, v in e.items() if k != "cutoff_epoch"},
                index=i,
                contracts=int(mask.sum()),
                open_interest=float(book.oi[mask].sum()),
                gross_at_reference=_sig(ref0[i]),
                share_at_reference=_sig(ref0[i] / ref0_total, 4)
                if ref0_total > 0
                else None,
                in_horizon=e["cutoff_epoch"] <= col_epochs[-1] + 86400,
                current=dict(
                    calls=_sig(now_calls[i]),
                    puts=_sig(now_puts[i]),
                    gross=_sig(now_i),
                    share=_sig(now_i / now_total, 4) if now_total > 0 else None,
                    captured_at=_iso(
                        datetime.fromtimestamp(
                            float(book.captured[mask].max()), timezone.utc
                        )
                    )
                    if mask.any()
                    else None,
                ),
            )
        )
    ref_total = ref_calls.sum(axis=1) + ref_puts.sum(axis=1)
    steps = []
    for i, e in enumerate(book.expiries):
        days = [c for c, col in enumerate(cols) if i in col["expiring"]]
        if not days:
            continue
        j = days[0]
        if col_epochs[j] >= e["cutoff_epoch"] or j + 1 >= len(cols):
            continue  # already past the cut-off at that column, or no column after it
        share = expiries[i]["share_at_reference"] or 0.0
        steps.append(
            dict(
                expiry=i,
                date=cols[j]["date"],
                before_column=j,
                after_column=j + 1,
                before=_sig(ref_total[j]),
                after=_sig(ref_total[j + 1]),
                change=_sig(ref_total[j + 1] - ref_total[j]),
                expiring_contribution=_sig(ref_calls[j][i] + ref_puts[j][i]),
                significant=bool(e["monthly"] or share >= SIGNIFICANT_SHARE),
            )
        )

    out = dict(
        reference_price=reference,
        rows=rows,
        step=step,
        range=dict(low=_sig(lo, 7), high=_sig(hi, 7)),
        columns=cols,
        expiries=expiries,
        calls=[[_sig(v) for v in col] for col in calls],
        puts=[[_sig(v) for v in col] for col in puts],
        dominant=dominant,
        reference_line=[
            dict(
                calls=_sig(ref_calls[c].sum()),
                puts=_sig(ref_puts[c].sum()),
                by_expiry=[_sig(ref_calls[c][i] + ref_puts[c][i]) for i in range(E)],
            )
            for c in range(len(cols))
        ],
        current=dict(
            calls=_sig(now_calls.sum()),
            puts=_sig(now_puts.sum()),
            gross=_sig(now_total),
            iv="observed",
            price=reference,
            note="Gross gamma of the current book at each future's own reference price, "
            "observed OI and observed IV (no IV scenario), by option expiry.",
        ),
        flips=flips,
        implied_move=[
            None
            if s is None
            else dict(
                sigma_sqrt_t=_sig(s, 4),
                upper=_sig(reference * (1 + s), 6),
                lower=_sig(reference * (1 - s), 6),
            )
            for s in cone
        ],
        peaks=peaks,
        expiry_steps=steps,
    )
    if previous is not None:
        out["comparison"] = compare(
            book,
            previous,
            axis_con_id=axis_con_id,
            model=model,
            settings=settings,
            rows=rows,
            step=step,
            instants=instants,
            reference=reference,
        )
    return out


# Comparison with an earlier snapshot ---------------------------------------------------------
def _match(now, prev):
    """Qualified pairs by option conId, plus same-contract exclusions."""
    where = {int(c): i for i, c in enumerate(prev.con_id) if c >= 0}
    pairs, exclusions = [], Counter()
    coverage_now, coverage_prev = set(), set()
    for i, c in enumerate(now.con_id):
        if int(c) not in where:
            continue
        j = where[int(c)]
        coverage_now.add(i)
        coverage_prev.add(j)
        issue = comparison.field_issue(now.rows[i], prev.rows[j], "iv")
        if issue is None and now.fut_mult[i] != prev.fut_mult[j]:
            issue = "spec_mismatch"
        if issue:
            exclusions[issue] += 1
        else:
            pairs.append((i, j))
    return (
        np.array([p[0] for p in pairs], dtype=np.int64),
        np.array([p[1] for p in pairs], dtype=np.int64),
        np.array([i not in coverage_now for i in range(now.size)], dtype=bool),
        np.array([i not in coverage_prev for i in range(prev.size)], dtype=bool),
        dict(exclusions),
    )


def _prev_ratio(prev, now, axis_con_id):
    """Each previous row's future at the CURRENT references (the same absolute price grid); a future missing
    from the current book keeps its previous ratio to the previous axis (``axis_con_id`` must be in both)."""
    return np.array(
        [
            now.references[int(c)] / now.references[axis_con_id]
            if int(c) in now.references
            else prev.references[int(c)] / prev.references[axis_con_id]
            for c in prev.future
        ],
        dtype=float,
    )


def compare(
    now, prev, *, axis_con_id, model, settings, rows, step, instants, reference
):
    """Requires the axis future in both books. Cell-by-cell change now - previous on the CURRENT grid (same dates, same absolute prices), split per side
    into OI and IV repricing on qualified matched contracts. The headline also measures time decay and the futures
    price move on those contracts. One-sided observations have their own coverage layer."""
    i_now, i_prev, only_now, only_prev, exclusions = _match(now, prev)
    m_now = np.zeros(now.size, bool)
    m_now[i_now] = True
    m_prev = np.zeros(prev.size, bool)
    m_prev[i_prev] = True
    # Column 0 of the previous book is evaluated at the CURRENT capture instants (matched rows: the same option's
    # current capture; others: the run's last capture), so the change at every column compares the same instants.
    last_capture = float(now.captured.max()) if now.size else 0.0
    prev_col0 = np.full(prev.size, last_capture)
    prev_col0[i_prev] = now.captured[i_now]
    r_now, r_prev = ratios(now, axis_con_id), _prev_ratio(prev, now, axis_con_id)
    S = settings.subsamples
    # Previous book, one evaluation: matched rows with previous OI / current OI, unmatched rows (previous OI).
    oi_now_for_prev = np.zeros(prev.size)
    oi_now_for_prev[i_prev] = now.oi[i_now]
    call_p, put_p = prev.is_call.astype(float), (~prev.is_call).astype(float)
    mp, up = m_prev.astype(float), only_prev.astype(float)
    w_prev = np.stack(
        [
            call_p * mp * prev.oi,
            put_p * mp * prev.oi,
            call_p * mp * oi_now_for_prev,
            put_p * mp * oi_now_for_prev,
            call_p * up * prev.oi,
            put_p * up * prev.oi,
        ],
        axis=1,
    )
    p = grid(
        prev,
        model,
        r_prev,
        rows,
        step,
        instants,
        S,
        col0_times=prev_col0,
        weights=w_prev,
    )
    # Current book, one evaluation: matched and new rows.
    call_n, put_n = now.is_call.astype(float), (~now.is_call).astype(float)
    mn, un = m_now.astype(float), only_now.astype(float)
    w_now = np.stack(
        [
            call_n * mn * now.oi,
            put_n * mn * now.oi,
            call_n * un * now.oi,
            put_n * un * now.oi,
        ],
        axis=1,
    )
    n = grid(now, model, r_now, rows, step, instants, S, weights=w_now)
    base, with_oi, gone = p[:, :, 0:2], p[:, :, 2:4], p[:, :, 4:6]
    current_matched, appeared = n[:, :, 0:2], n[:, :, 2:4]
    oi_part, iv_part = with_oi - base, current_matched - with_oi
    total = oi_part + iv_part
    matched_rights = (np.any(now.is_call[m_now]), np.any(~now.is_call[m_now]))

    def sides(x, present=matched_rights):
        return {
            side: [[_sig(v) if present[i] else None for v in col] for col in x[:, :, i]]
            for i, side in enumerate(("calls", "puts"))
        }

    # Headline at the reference price, column 0 (exact prices, no row averaging).
    def at_ref(book, ratio, price, col0, oi=None, iv=None):
        if book.size == 0:
            return np.zeros(2)
        x = exposure(book, model, ratio, [price], None, col0_times=col0, oi=oi, iv=iv)[
            0
        ]
        return np.array([x[book.is_call].sum(), x[~book.is_call].sum()])

    prev_axis_ref = prev.references[axis_con_id]
    own = ratios(prev, axis_con_id)  # previous futures at their previous references
    v0 = at_ref(prev, own, prev_axis_ref, None)
    matched_prev = prev.take(m_prev)
    base_matched = at_ref(matched_prev, own[m_prev], prev_axis_ref, None)
    v1 = at_ref(matched_prev, own[m_prev], prev_axis_ref, prev_col0[m_prev])
    b = at_ref(matched_prev, r_prev[m_prev], reference, prev_col0[m_prev])
    w = at_ref(
        prev.take(m_prev),
        r_prev[m_prev],
        reference,
        prev_col0[m_prev],
        oi=oi_now_for_prev[m_prev],
    )
    cm = at_ref(now.take(m_now), r_now[m_now], reference, None)
    ap = at_ref(now.take(only_now), r_now[only_now], reference, None)
    gn = at_ref(
        prev.take(only_prev), r_prev[only_prev], reference, prev_col0[only_prev]
    )
    v_now = at_ref(now, r_now, reference, None)

    def rights(book, mask=slice(None)):
        side = book.is_call[mask]
        return np.any(side), np.any(~side)

    def pair(x, present=matched_rights):
        return dict(
            calls=_sig(x[0]) if present[0] else None,
            puts=_sig(x[1]) if present[1] else None,
        )

    headline = dict(
        previous=pair(v0, rights(prev)),
        current=pair(v_now, rights(now)),
        comparable_previous=pair(base_matched),
        comparable_current=pair(cm),
        time_decay=pair(v1 - base_matched),
        price_move=pair(b - v1),
        oi_change=pair(w - b),
        iv_change=pair(cm - w),
        listed_or_new=pair(ap, rights(now, only_now)),
        not_in_current=pair(-gn, rights(prev, only_prev)),
        dealer_model_change=pair(np.zeros(2)),
        identity_error=pair(
            (cm - base_matched) - ((v1 - base_matched) + (b - v1) + (w - b) + (cm - w))
        ),
    )
    return dict(
        matched_contracts=int(i_now.size),
        current_only=int(only_now.sum()),
        previous_only=int(only_prev.sum()),
        coverage=dict(
            excluded=exclusions,
            current_quality=now.excluded,
            base_quality=prev.excluded,
        ),
        previous_reference_price=prev_axis_ref,
        total=sides(total),
        oi_change=sides(oi_part),
        iv_change=sides(iv_part),
        contract_set=sides(
            appeared - gone,
            tuple(
                a or b for a, b in zip(rights(now, only_now), rights(prev, only_prev))
            ),
        ),
        headline=headline,
    )


def calendar_levels(rows, references, axis_con_id, contracts, top=TOP_LEVELS):
    """Largest OI and largest observed (IBKR) gross gamma strikes of the selection, each with its price on the
    surface axis (strike x F_axis / F_own: the same proportional mapping as the surface)."""
    by = {}
    for r in rows:
        slot = by.setdefault(
            (r["future_con_id"], r["strike"]),
            dict(oi=0.0, gross=0.0, call_oi=0.0, put_oi=0.0),
        )
        oi = r.get("open_interest") or 0.0
        slot["oi"] += oi
        slot["call_oi" if r["right"] == "C" else "put_oi"] += oi
        slot["gross"] += r.get("gross_gamma_exposure") or 0.0
    axis = references[axis_con_id]

    def item(key, v):
        con_id, strike = key
        return dict(
            contract=contracts.get(con_id, {}).get("contract"),
            strike=strike,
            axis_price=_sig(strike * axis / references[con_id], 7),
            open_interest=v["oi"],
            call_open_interest=v["call_oi"],
            put_open_interest=v["put_oi"],
            gross_gamma_exposure=_sig(v["gross"]),
        )

    ranked = lambda field: [
        item(k, v)
        for k, v in sorted(by.items(), key=lambda kv: (-kv[1][field], kv[0][1]))[:top]
        if v[field] > 0
    ]
    return dict(open_interest=ranked("oi"), gross_gamma=ranked("gross"))


def reference_comparison(book, axis_id, model0, unit):
    """Compare modeled and observed IBKR gamma for the selected snapshot rows."""
    # Agreement with the observed (IBKR) gamma of the same rows at the snapshot (reference line, column 0).
    model_gross = (model0["calls"] or 0.0) + (model0["puts"] or 0.0)
    if unit == "usd_1pct":
        observed = sum(
            r["gross_gamma_exposure"]
            for r in book.rows
            if r.get("gross_gamma_exposure") is not None
        )
    else:
        observed = sum(
            abs(r["gamma_oi"]) * r["multiplier"] / (book.fut_mult[i] or r["multiplier"])
            for i, r in enumerate(book.rows)
            if r.get("gamma_oi") is not None
        )
    with_gamma = sum(1 for r in book.rows if r.get("gamma") is not None)
    return dict(
        price=_sig(book.references[axis_id], 7),
        calls=model0["calls"],
        puts=model0["puts"],
        gross=_sig(model_gross),
        signed_a=_sig((model0["calls"] or 0) - (model0["puts"] or 0)),
        observed_gross=_sig(observed),
        observed_rows_with_gamma=with_gamma,
        rows=book.size,
        model_to_observed=_sig(model_gross / observed, 4) if observed else None,
        note="Model = Black-76 at the mean futures price of the snapshot with each option's IV "
        "(column 0, row-exact); observed = IBKR gamma at each observation's own underlying "
        "price, the figure the other gamma panels use.",
    )

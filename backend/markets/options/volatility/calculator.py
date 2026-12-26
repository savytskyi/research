"""Model-free implied variance (Cboe VIX white-paper formula) for one option expiration, plus ATM and forward volatility.

Methodology reference: https://cdn.cboe.com/api/global/us_indices/governance/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf

Pure and deterministic: inputs are a forward price, time to expiry, a premium growth factor
exp(rT) (see options.rates) and filtered strike rows (options.volatility.quotes). No IBKR,
database or clock access, so the same code serves live runs, backfills and tests.

    sigma^2 = (2/T) * sum(dK/K^2 * G * Q(K)) - (1/T) * (F/K0 - 1)^2      G = exp(rT)
    IV      = 100 * sqrt(sigma^2)

K0 is the first listed strike at or below F. OTM puts are used below K0, OTM calls above,
and the call/put midpoint average at K0. Each wing stops after ``consecutive_missing_stop``
consecutive strikes without a usable quote (CBOE VIX rule), so isolated far-OTM quotes beyond
dead strikes never enter the sum. dK is computed over the strikes actually in the strip.

Methodological limitation: NYMEX LO options are American-style; the replication formula
assumes European options. Early-exercise premium is small for OTM futures options, so the
index is a close but slightly upward-biased approximation. It is not the official CBOE OVX
(which is computed from USO ETF options).
"""

from collections import Counter
from dataclasses import dataclass, field
import math

EPSILON = 1e-12


@dataclass(frozen=True)
class StripPolicy:
    consecutive_missing_stop: int = 2
    min_strikes_per_side: int = 2  # OTM puts and OTM calls, excluding K0
    min_total_strikes: int = 6
    monotonic_wings: bool = True  # OTM premiums must not rise moving away from K0

    @classmethod
    def from_config(cls, settings):
        return cls(**(settings or {}))


@dataclass(frozen=True)
class StripStrike:
    strike: float
    kind: str  # 'put' | 'call' | 'k0'
    price: float  # Q(K)
    delta_k: float
    contribution: float  # (2/T) * dK/K^2 * G * Q(K), annualized variance units


@dataclass
class VarianceResult:
    status: str  # ok | invalid_inputs | no_k0 | insufficient_strikes | non_positive_variance
    forward: float | None
    time_to_expiry: float | None
    growth: float | None
    k0: float | None = None
    variance: float | None = None
    implied_volatility: float | None = None  # percent
    correction: float | None = None  # (1/T) * (F/K0 - 1)^2
    put_variance: float | None = None  # gross put contribution (K0 split 50/50)
    call_variance: float | None = None
    put_share: float | None = None  # percent of gross strip
    call_share: float | None = None
    strip: list = field(default_factory=list)
    excluded: Counter = field(default_factory=Counter)  # strip-level exclusions
    truncated_low: bool = (
        False  # put wing reached the last retrieved strike while still quoted
    )
    truncated_high: bool = False
    warnings: list = field(default_factory=list)

    @property
    def ok(self):
        return self.status == "ok"

    @property
    def strikes_used(self):
        return len(self.strip)

    @property
    def puts_used(self):
        return sum(s.kind == "put" for s in self.strip)

    @property
    def calls_used(self):
        return sum(s.kind == "call" for s in self.strip)


# Strip construction ----------------------------------------------------------------
def select_k0(strikes, forward):
    """First strike at or below the forward; None when the forward is below every strike."""
    eligible = [k for k in strikes if k <= forward + EPSILON]
    return max(eligible) if eligible else None


def strike_intervals(strikes):
    """dK per strike: half the distance between neighbours; the edge distance at the boundaries."""
    n = len(strikes)
    if n < 2:
        return [0.0] * n
    result = []
    for i in range(n):
        if i == 0:
            result.append(strikes[1] - strikes[0])
        elif i == n - 1:
            result.append(strikes[-1] - strikes[-2])
        else:
            result.append((strikes[i + 1] - strikes[i - 1]) / 2)
    return result


def _walk(rows, side, policy, excluded, start_price):
    """Walk away from K0; stop after N consecutive unusable strikes. Returns (picked, truncated)."""
    picked, missing, previous = [], 0, start_price
    for index, row in enumerate(rows):
        price = getattr(row, side)
        if (
            price is not None
            and policy.monotonic_wings
            and previous is not None
            and price > previous + EPSILON
        ):
            excluded["non_monotonic"] += 1
            price = None
        if price is None:
            missing += 1
            if missing >= policy.consecutive_missing_stop:
                excluded["beyond_stop"] += len(rows) - index - 1
                return picked, False
            continue
        missing = 0
        previous = price
        picked.append((row.strike, side, price))
    return picked, bool(picked) and missing == 0


def build_strip(rows, k0, policy):
    """Select (strike, kind, Q) pairs around K0. Returns (picked, excluded, truncated_low, truncated_high, warnings)."""
    rows = sorted(rows, key=lambda r: r.strike)
    excluded, warnings, picked = Counter(), [], []
    at_k0 = next((r for r in rows if abs(r.strike - k0) < EPSILON), None)
    call, put = (at_k0.call, at_k0.put) if at_k0 else (None, None)
    if call is not None and put is not None:
        picked.append((k0, "k0", (call + put) / 2))
    elif put is not None or call is not None:
        picked.append((k0, "k0", put if put is not None else call))
        warnings.append("k0_put_only" if put is not None else "k0_call_only")
    else:
        warnings.append("k0_unquoted")
    puts, truncated_low = _walk(
        [r for r in reversed(rows) if r.strike < k0 - EPSILON],
        "put",
        policy,
        excluded,
        put,
    )
    calls, truncated_high = _walk(
        [r for r in rows if r.strike > k0 + EPSILON], "call", policy, excluded, call
    )
    picked = sorted(puts + picked + calls, key=lambda item: item[0])
    return picked, excluded, truncated_low, truncated_high, warnings


# Variance ---------------------------------------------------------------------------
def _valid_number(value, positive=False):
    return (
        value is not None and math.isfinite(value) and (value > 0 if positive else True)
    )


def model_free_variance(forward, time_to_expiry, growth, rows, policy=StripPolicy()):
    """Model-free implied variance for one expiration. Never raises for bad market data."""
    result = VarianceResult("invalid_inputs", forward, time_to_expiry, growth)
    if not (
        _valid_number(forward, True)
        and _valid_number(time_to_expiry, True)
        and _valid_number(growth, True)
    ):
        return result
    k0 = select_k0([r.strike for r in rows], forward)
    if k0 is None:
        result.status = "no_k0"
        return result
    result.k0 = k0
    (
        picked,
        result.excluded,
        result.truncated_low,
        result.truncated_high,
        result.warnings,
    ) = build_strip(rows, k0, policy)
    strikes = [p[0] for p in picked]
    scale = 2.0 / time_to_expiry
    result.strip = [
        StripStrike(k, kind, q, dk, scale * dk / (k * k) * growth * q)
        for (k, kind, q), dk in zip(picked, strike_intervals(strikes))
    ]
    puts, calls = result.puts_used, result.calls_used
    if (
        puts < policy.min_strikes_per_side
        or calls < policy.min_strikes_per_side
        or len(result.strip) < policy.min_total_strikes
    ):
        result.status = "insufficient_strikes"
        return result
    gross = sum(s.contribution for s in result.strip)
    k0_part = sum(s.contribution for s in result.strip if s.kind == "k0") / 2
    result.put_variance = (
        sum(s.contribution for s in result.strip if s.kind == "put") + k0_part
    )
    result.call_variance = (
        sum(s.contribution for s in result.strip if s.kind == "call") + k0_part
    )
    if gross > 0:
        result.put_share = 100.0 * result.put_variance / gross
        result.call_share = 100.0 * result.call_variance / gross
    result.correction = (forward / k0 - 1.0) ** 2 / time_to_expiry
    variance = gross - result.correction
    result.variance = variance
    if not math.isfinite(variance) or variance <= 0:
        result.status = "non_positive_variance"
        return result
    result.implied_volatility = 100.0 * math.sqrt(variance)
    result.status = "ok"
    return result


# ATM volatility (Black-76 on our own midpoints, not IBKR's model IV) -------------------
def _norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def black76_price(forward, strike, years, discount, vol, right):
    if right not in ("C", "P"):
        raise ValueError(f"Option right must be 'C' or 'P', got {right!r}")
    intrinsic = (
        max(forward - strike, 0.0) if right == "C" else max(strike - forward, 0.0)
    )
    if years <= 0:
        return discount * intrinsic
    if not (_valid_number(forward, True) and _valid_number(strike, True)):
        raise ValueError(
            "Black–76 requires a strictly positive futures price and strike"
        )
    if vol <= 0:
        return discount * intrinsic
    sd = vol * math.sqrt(years)
    d1 = ((math.log(forward) - math.log(strike)) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if right == "C":
        return discount * (forward * _norm_cdf(d1) - strike * _norm_cdf(d2))
    return discount * (strike * _norm_cdf(-d2) - forward * _norm_cdf(-d1))


def black76_implied_vol(
    price, forward, strike, years, discount, right, low=1e-4, high=5.0, tolerance=1e-10
):
    """Decimal implied vol by bisection, or None outside no-arbitrage bounds."""
    if right not in ("C", "P"):
        return None
    if not all(
        _valid_number(v, True) for v in (price, forward, strike, years, discount)
    ):
        return None
    intrinsic = discount * (
        max(forward - strike, 0.0) if right == "C" else max(strike - forward, 0.0)
    )
    ceiling = discount * (forward if right == "C" else strike)
    if not intrinsic + EPSILON < price < ceiling:
        return None
    if (
        not black76_price(forward, strike, years, discount, low, right)
        <= price
        <= black76_price(forward, strike, years, discount, high, right)
    ):
        return None
    for _ in range(200):
        mid = (low + high) / 2
        if black76_price(forward, strike, years, discount, mid, right) < price:
            low = mid
        else:
            high = mid
        if high - low < tolerance:
            break
    return (low + high) / 2


@dataclass(frozen=True)
class AtmResult:
    volatility: float | None  # percent
    method: str | None  # interpolated | k0_straddle | single_strike


def atm_volatility(forward, years, growth, rows):
    """OTM put at the strike at/below F and OTM call at the strike above F, interpolated to F."""
    if not (
        _valid_number(forward, True)
        and _valid_number(years, True)
        and _valid_number(growth, True)
    ):
        return AtmResult(None, None)
    discount = 1.0 / growth
    rows = sorted(rows, key=lambda r: r.strike)
    below = [r for r in rows if r.strike <= forward + EPSILON]
    above = [r for r in rows if r.strike > forward + EPSILON]
    lo, hi = (below[-1] if below else None), (above[0] if above else None)

    def leg_iv(row, right):
        if row is None:
            return None
        price = row.put if right == "P" else row.call
        if price is None:
            return None
        return black76_implied_vol(price, forward, row.strike, years, discount, right)

    def iv(row, preferred):
        return leg_iv(row, preferred) or leg_iv(row, "C" if preferred == "P" else "P")

    if lo is not None and abs(lo.strike - forward) < EPSILON:
        values = [v for right in ("P", "C") if (v := leg_iv(lo, right)) is not None]
        if values:
            method = "k0_straddle" if len(values) == 2 else "single_strike"
            return AtmResult(100.0 * sum(values) / len(values), method)
        lo = None
    lo_iv, hi_iv = iv(lo, "P"), iv(hi, "C")
    if lo_iv is not None and hi_iv is not None:
        weight = (forward - lo.strike) / (hi.strike - lo.strike)
        return AtmResult(100.0 * (lo_iv + weight * (hi_iv - lo_iv)), "interpolated")
    single = lo_iv if lo_iv is not None else hi_iv
    return AtmResult(
        None if single is None else 100.0 * single,
        None if single is None else "single_strike",
    )


# Forward volatility -----------------------------------------------------------------
@dataclass(frozen=True)
class ForwardResult:
    variance: float | None
    volatility: float | None  # percent
    status: str  # ok | negative_forward_variance | invalid_inputs


def forward_variance(t1, variance1, t2, variance2):
    """Implied variance between two expiries: (T2*s2^2 - T1*s1^2) / (T2 - T1).

    ``t1 = 0`` gives the spot-start segment (now -> first expiry). Noisy inputs that imply a
    non-positive forward variance keep the raw value but return no volatility.
    """
    numbers = (t1, t2, variance2) + ((variance1,) if t1 else ())
    if not all(_valid_number(v) for v in numbers) or t1 < 0 or t2 <= t1:
        return ForwardResult(None, None, "invalid_inputs")
    value = (t2 * variance2 - t1 * (variance1 or 0.0)) / (t2 - t1)
    if value <= 0:
        return ForwardResult(value, None, "negative_forward_variance")
    return ForwardResult(value, 100.0 * math.sqrt(value), "ok")

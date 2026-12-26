"""Qualify existing chain observations for expected moves and OI scenarios."""

from dataclasses import dataclass

from math import isfinite, log1p
from statistics import median

import numpy as np

from backend.markets.instruments import FUTURES, INDEX_OPTIONS

from ..expiration import ET, Expiration, contract_expiration, futures_expiration
from ..rates import growth_factor, rate_at
from ..volatility.calculator import atm_volatility
from ..volatility.pipeline import parse_time, SECONDS_PER_YEAR
from ..volatility.quotes import OptionQuote, QuotePolicy, filter_chain
from . import dealer_scenarios, expected_move
from .black76 import positive_finite
from .gamma_profile import ProfileSettings
from .spot_delta import SpotDelta

# This endpoint serves the archived commodity chains. WTI has its own view.
ARCHIVE_PRODUCTS = frozenset(("NG", "GC", "SI", "HG", "ZC", "ZW", "ZS"))
FEEDS = {"live": 1, "frozen": 2, "delayed": 3, "delayed_frozen": 4}
POLICY = QuotePolicy(max_relative_spread=0.25, accepted_market_data_types=(1, 3))
MAX_ATM_DISTANCE = 5
MAX_IV = 5


@dataclass(frozen=True)
class Terms:
    timing: Expiration
    unit: str
    multiplier: float
    hedge_multiplier: float
    exercise_style: str
    model: str
    hedge_unit: str


def unavailable(reason):
    return dict(
        reason=reason, implied_move=None, straddle_move=None, delta_sensitivity=None
    )


def stored_chain(expiry, rows, snapshot, rates):
    product = expiry["symbol"]
    spec = FUTURES.get(product)
    if (
        product not in ARCHIVE_PRODUCTS
        or not spec.options
        or expiry["trading_class"] != spec.options.monthly_class
    ):
        return unavailable(
            "Pricing conventions are unavailable for this option series."
        )
    multiplier = spec.multiplier
    timing = futures_expiration(
        expiry["symbol"], expiry["trading_class"], expiry["expiry"]
    )
    if timing is None:
        return unavailable("Last trading time could not be verified.")
    if (
        expiry["multiplier"] != multiplier
        or expiry.get("future_multiplier") != multiplier
    ):
        return unavailable(
            "The option and its underlying futures multipliers could not be verified."
        )
    terms = Terms(
        timing,
        spec.quote_unit,
        multiplier,
        multiplier,
        spec.options.exercise_style,
        "Black-76 European approximation",
        "futures contracts",
    )
    if not snapshot or not rows:
        return unavailable("No option observations are available for this expiry.")
    records = [
        dict(
            row,
            tick_at=row.get("last_tick_at"),
            qualification_issue="unverified_underlying_identity"
            if row["underlying_con_id"] != expiry["underlying_con_id"]
            else None,
        )
        for row in rows
    ]
    return analyze(
        records,
        expiry["expiry"],
        expiry["trading_class"],
        snapshot["captured_at"],
        terms,
        rates,
        symbol=expiry["symbol"],
    )


def broker_chain(chain, rates):
    if not chain or not chain.contracts:
        return unavailable("No option observations are available for this expiry.")
    if not chain.quotes:
        return unavailable(
            "The broker supplied no quote observations for the selected contracts."
        )
    first = chain.contracts[0]
    identity = (
        first.venue,
        first.series,
        first.expiration,
        first.exercise_style,
        first.settlement,
        first.deliverable,
        first.multiplier,
    )
    if any(
        (
            c.venue,
            c.series,
            c.expiration,
            c.exercise_style,
            c.settlement,
            c.deliverable,
            c.multiplier,
        )
        != identity
        or (c.strike_currency, c.quote_currency, c.settlement_currency) != ("USD",) * 3
        for c in chain.contracts
    ):
        return unavailable(
            "The chain contains incompatible settlement or deliverable terms."
        )
    kind = chain.underlying.kind
    index = INDEX_OPTIONS.get(first.series) if kind == "index" else None
    multiplier = index.multiplier if index else 100
    if first.multiplier != multiplier:
        return unavailable(
            f"A standard multiplier of {multiplier} could not be verified."
        )
    timing = contract_expiration(first)
    if timing is None:
        return unavailable("Last trading time could not be verified.")
    if chain.captured_at >= timing.last_trade:
        return unavailable("The series has passed its last trading cutoff.")
    if index and (
        first.exercise_style,
        first.settlement,
        first.deliverable,
    ) == (index.exercise_style, index.settlement, index.deliverable):
        terms = Terms(
            timing,
            index.quote_unit,
            index.multiplier,
            1,
            index.exercise_style,
            "Black–Scholes with continuous dividend yield",
            "USD delta per index point",
        )
    elif kind in ("stock", "etf") and (
        first.exercise_style,
        first.settlement,
        first.deliverable,
    ) == ("american", "physical", "100-standard-shares"):
        # Mark the move to the underlying close, including shortened sessions.
        terms = Terms(
            timing,
            "USD/share",
            100,
            1,
            "american",
            "American binomial with continuous dividend yield",
            "shares",
        )
    else:
        return unavailable(
            "Pricing conventions are unavailable for this option series."
        )
    rows = [
        dict(
            strike=float(q.contract.strike),
            right=q.contract.right,
            multiplier=float(q.contract.multiplier),
            bid=q.bid,
            ask=q.ask,
            open_interest=q.open_interest,
            captured_at=q.captured_at,
            tick_at=q.tick_at,
            market_data_type=FEEDS.get(q.market_data),
            future_price=q.underlying_price,
            model_iv=q.model_implied_volatility,
            model_underlying_price=q.model_underlying_price,
            dividend_pv=q.dividend_pv,
            qualification_issue="indicative_quote" if q.indicative else None,
        )
        for q in chain.quotes
    ]
    return analyze(
        rows,
        first.expiration.strftime("%Y%m%d"),
        first.series,
        chain.captured_at,
        terms,
        rates,
        listed=len(chain.contracts),
    )


def _quote_issue(row, observed, multiplier):
    """Use the same eligible contracts for the reference price and every chain measure."""
    if row["qualification_issue"]:
        return row["qualification_issue"]
    if row["multiplier"] != multiplier or not positive_finite(
        row["future_price"], row["strike"]
    ):
        return "unverified_contract_or_underlying"
    if row["market_data_type"] not in (1, 3):
        return "unverified_quote_feed"
    try:
        captured = parse_time(row["captured_at"])
        tick = parse_time(row["tick_at"]) if row["tick_at"] else captured
    except (ValueError, OverflowError):
        return "stale_quote"
    if (
        not tick
        or not captured
        or not tick <= captured <= observed
        or (observed - tick).total_seconds() > POLICY.max_quote_age_seconds
    ):
        return "stale_quote"
    return None


def analyze(
    rows, expiry, series, captured_at, terms, rates, *, listed=None, symbol=None
):
    observed = parse_time(captured_at)
    expires = terms.timing.valuation_at
    settings = (
        ProfileSettings(symbol=symbol, option_trading_class=series)
        if symbol is not None
        else ProfileSettings()
    )
    years = (expires - observed).total_seconds() / SECONDS_PER_YEAR
    if observed >= terms.timing.last_trade:
        return unavailable("The series has passed its last trading cutoff.")
    if years <= 0:
        return unavailable(
            "The valuation fixing has passed at the time of this capture."
        )
    is_future = terms.hedge_unit == "futures contracts"
    issues = [_quote_issue(row, observed, terms.multiplier) for row in rows]
    prices = [r["future_price"] for r, issue in zip(rows, issues) if not issue]
    if not prices:
        if rows and all(
            r.get("qualification_issue") == "indicative_quote" for r in rows
        ):
            return unavailable(
                "The broker returned only indicative quotes. Analytics require qualified market quotes."
            )
        if rows and all(r["market_data_type"] in (2, 4) for r in rows):
            return unavailable(
                "The broker returned only frozen quotes. Analytics require an active live or delayed feed."
            )
        if rows and all(r["market_data_type"] is None for r in rows):
            return unavailable("The broker quote feed could not be verified.")
        return unavailable("No synchronized price for the exact underlying.")
    price = median(prices)
    try:
        rate = rate_at(rates, observed, years, on_date=observed.astimezone(ET).date())
    except ValueError:
        rate = None
    full_quotes = {}
    qualified = []
    for row, issue in zip(rows, issues):
        key = row["strike"], row["right"]
        underlying = row["future_price"]
        if not issue and abs(underlying / price - 1) > 0.01:
            issue = "unverified_contract_or_underlying"
        if not issue:
            full_quotes[key] = row
        iv = row["model_iv"]
        if not issue and (not positive_finite(iv) or not 1e-4 <= iv <= MAX_IV):
            issue = "no_qualified_model_iv"
        carry = None
        if not issue and not is_future:
            pv = row["dividend_pv"]
            model_price = row["model_underlying_price"]
            if (
                not positive_finite(model_price)
                or abs(model_price / price - 1) > 0.01
                or pv is None
                or not isfinite(pv)
                or not 0 <= pv < model_price
            ):
                issue = "no_verified_dividend_carry"
            else:
                time_left = (
                    expires - parse_time(row["captured_at"])
                ).total_seconds() / SECONDS_PER_YEAR
                if time_left <= 0:
                    issue = "expired"
                else:
                    carry = -log1p(-pv / model_price) / time_left
                    if carry > 1:
                        issue = "implausible_dividend_carry"
        qualified.append(
            dict(
                row,
                qualification_issue=issue,
                future_price=underlying
                if is_future
                else row.get("model_underlying_price"),
                iv=iv,
                carry=carry,
                option_expiry=expiry,
                trading_class=series,
                expiry_id=1,
                future_con_id=1,
            )
        )
    feeds = {r["market_data_type"] for r in full_quotes.values()}
    # Do not combine live and delayed markets in one chain result.
    if len(feeds) > 1:
        return unavailable("The capture mixes live and delayed observations.")
    quotes = filter_chain(
        [
            OptionQuote(strike, right, r["bid"], r["ask"])
            for (strike, right), r in full_quotes.items()
        ],
        POLICY,
        observed,
    )
    pair = expected_move.nearest_pair(quotes.rows, price)
    flags = ["delayed"] if feeds == {3} else []
    near = pair is not None and 100 * abs(pair.strike / price - 1) <= MAX_ATM_DISTANCE
    quoted = expected_move.quoted_move(pair, price, flags) if near else None
    if is_future and rate is not None:
        growth = growth_factor(settings.discounting, rate.rate, years)
        atm = atm_volatility(
            price,
            years,
            growth,
            [
                r
                for r in quotes.rows
                if 100 * abs(r.strike / price - 1) <= MAX_ATM_DISTANCE
            ],
        )
        atm_iv = atm.volatility / 100 if atm.volatility is not None else None
        iv_source = "Black-76 IV from filtered quotes"
    elif not is_future:
        atm_ivs = (
            [full_quotes[(pair.strike, right)]["model_iv"] for right in ("C", "P")]
            if near
            else []
        )
        atm_iv = (
            sum(atm_ivs) / len(atm_ivs)
            if atm_ivs
            and all(positive_finite(iv) and 1e-4 <= iv <= MAX_IV for iv in atm_ivs)
            else None
        )
        iv_source = "Broker model IV at the quoted ATM pair"
    else:
        atm_iv, iv_source = None, None
    coverage, scenarios, excluded = (
        None,
        {},
        {"missing_discount_rate": {"rows": len(rows), "observed_gross": None}},
    )
    if rate is not None:
        coverage, scenarios, excluded = dealer_scenarios.sensitivity_scenarios(
            qualified,
            settings,
            rate,
            terms.hedge_multiplier,
            valuation_at=expires,
            model_for=None
            if is_future
            else lambda inputs: SpotDelta(
                rate.rate,
                np.array([r["carry"] for r in inputs.rows]),
                terms.exercise_style == "american",
            ),
        )
    return dict(
        reason=None,
        implied_move=expected_move.implied_move(price, atm_iv, years),
        straddle_move=quoted,
        reference_price=price,
        expiry_at=expires.isoformat(),
        last_trade_at=terms.timing.last_trade.isoformat(),
        expiration_date=terms.timing.expiration_date.isoformat(),
        iv_source=iv_source,
        price_unit=terms.unit,
        feed="delayed" if flags else "live" if feeds else None,
        exercise_style=terms.exercise_style,
        model=terms.model,
        hedge_unit=terms.hedge_unit,
        multiplier=terms.multiplier,
        delta_sensitivity=coverage,
        scenarios=scenarios,
        excluded=excluded,
        rate=dict(rate=rate.rate, source=rate.source, fallback=rate.fallback)
        if rate
        else None,
        listed=listed if listed is not None else len(rows),
    )

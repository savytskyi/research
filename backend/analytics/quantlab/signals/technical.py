"""Conventional technical signals over completed bars of any instrument."""

from types import SimpleNamespace

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from . import indicators as ta
from .model import EVENT, FEATURE, STATE, Observations, Param, Signal, Unavailable
from .timeline import DAY, TIMEFRAMES


def evaluate_bars(history, request, warmup, compute):
    """Run ``compute`` on each unbroken run of bars, with enough earlier bars to settle.

    ``compute`` receives continuous prices plus raw ``price``. It returns one value
    per bar. Values never cross an archive gap or an unjoined roll.
    """
    step = TIMEFRAMES[request.timeframe]
    # Futures trade about five days in seven. The extra span only loads more history.
    lead = int((warmup + 2) * step * 1.7) + 10 * DAY
    bars = history.bars(
        request.instrument, request.timeframe, request.start - lead, request.end
    )
    if not len(bars):
        raise Unavailable(f"{request.instrument} has no completed bars in this range")
    value = np.full(len(bars), np.nan)
    known = np.empty(len(bars), np.int64)
    edges = np.flatnonzero(np.diff(bars.segment, prepend=bars.segment[0] - 1))
    for first, last in zip(edges, np.append(edges[1:], len(bars))):
        part = bars.take(slice(first, last))
        value[first:last] = compute(
            SimpleNamespace(
                open=part.adjusted("open"),
                high=part.adjusted("high"),
                low=part.adjusted("low"),
                close=part.adjusted("close"),
                price=part.close,
                offset=part.offset,
                volume=part.volume,
                contract=part.contract,
            ),
            SimpleNamespace(**request.params),
        )
        known[first:last] = np.maximum.accumulate(part.available)
    return Observations(
        bars.end, known, value, expires=np.maximum(bars.expires, known), provenance=bars.provenance
    )  # fmt: skip


PERIOD = dict(minimum=2, maximum=1000)
DIRECTION = Param("direction", "up", "Crossing direction", choices=("up", "down"))
SIDE = Param("side", "above", choices=("above", "below"))
MACD = (
    Param("fast", 12, "Fast EMA period", **PERIOD),
    Param("slow", 26, "Slow EMA period", **PERIOD),
    Param("signal", 9, "Signal EMA period", **PERIOD),
)
AVERAGES = (
    Param("average", "sma", "Moving average type", choices=("sma", "ema")),
    Param("fast", 50, "Fast period", **PERIOD),
    Param("slow", 200, "Slow period", **PERIOD),
)
ICHIMOKU = (
    Param("conversion", 9, "Conversion line period", **PERIOD),
    Param("base", 26, "Base line period", **PERIOD),
    Param("span", 52, "Leading span B period", **PERIOD),
    Param("displacement", 26, "Cloud displacement in bars", **PERIOD),
)
BANDS = (
    Param("period", 20, **PERIOD),
    Param("width", 2.0, "Standard deviations", minimum=0.1, maximum=10),
)
STOCHASTIC = (
    Param("period", 14, **PERIOD),
    Param("smooth", 3, "Smoothing of %K", minimum=1, maximum=100),
    Param("signal", 3, "Smoothing of %D", minimum=1, maximum=100),
)


def period(default, description=""):
    return Param("period", default, description, **PERIOD)


def level(default):
    return Param("level", default, minimum=0, maximum=100)


def side_of(a, b, p):
    return ta.above(a, b) if p.side == "above" else ta.strictly_below(a, b)


def cross_of(a, b, p):
    return ta.crossed(a, b) if p.direction == "up" else ta.crossed(b, a)


def ordered(p):
    if p.fast >= p.slow:
        raise StudyError("The fast period must be shorter than the slow period")
    return p


def macd(b, p):
    ordered(p)
    return ta.macd(b.close, p.fast, p.slow, p.signal)


def averages(b, p):
    ordered(p)
    average = getattr(ta, p.average)
    return average(b.close, p.fast), average(b.close, p.slow)


def cloud(b, p):
    return ta.ichimoku(b.high, b.low, b.close, p.conversion, p.base, p.span, p.displacement)  # fmt: skip


def cloud_component(b, p):
    values = cloud(b, p)[p.component]
    # Price levels return to the quotes of the contract held at that bar.
    return values if p.component == "lagging" else values - b.offset


def cloud_position(b, p):
    lines = cloud(b, p)
    over = ta.above(b.close, lines["cloud_top"])
    under = ta.strictly_below(b.close, lines["cloud_bottom"])
    if p.position == "inside":
        return np.where(np.isnan(over) | np.isnan(under), np.nan, (over + under) == 0)
    return over if p.position == "above" else under


def cloud_break(b, p):
    lines = cloud(b, p)
    if p.direction == "up":
        return ta.crossed(b.close, lines["cloud_top"])
    return ta.crossed(lines["cloud_bottom"], b.close)


def percent_move(b, count):
    """Holding return in percent, based on the earlier price in the held contract's terms."""
    change = b.close - ta.lagged(b.close, count)
    before = b.price - change
    return np.where(before > 0, 100 * ta.ratio(change, before), np.nan)


def versus_average(b, p):
    average = getattr(ta, p.average)(b.close, p.period) - b.offset
    return np.where(average > 0, 100 * (ta.ratio(b.price, average) - 1), np.nan)


def band(b, p):
    low, middle, high = ta.bollinger(b.close, p.period, p.width)
    if p.measure == "percent_b":
        return ta.ratio(b.close - low, high - low)
    return 100 * ta.ratio(high - low, np.where(middle - b.offset > 0, middle - b.offset, np.nan))  # fmt: skip


def band_break(b, p):
    low, _, high = ta.bollinger(b.close, p.period, p.width)
    return (
        ta.crossed(b.close, high) if p.direction == "up" else ta.crossed(low, b.close)
    )


def average_range(b, p):
    size = ta.atr(b.high, b.low, b.close, p.period)
    if p.unit == "price":
        return size
    return np.where(b.price > 0, 100 * ta.ratio(size, b.price), np.nan)


def breakout(b, p):
    """The first close beyond the extreme of the preceding bars."""
    if p.direction == "up":
        return ta.crossed(b.close, ta.lagged(ta.highest(b.high, p.period), 1))
    return ta.crossed(ta.lagged(ta.lowest(b.low, p.period), 1), b.close)


def range_position(b, p):
    top, bottom = ta.highest(b.high, p.period), ta.lowest(b.low, p.period)
    return 100 * ta.ratio(b.close - bottom, top - bottom)


def relative_volume(b, p):
    """Unknown until the window lies inside one contract, whose volume differs from the next."""
    same = np.zeros(len(b.volume), bool)
    same[p.period :] = b.contract[p.period :] == b.contract[: -p.period]
    usual = ta.lagged(ta.sma(b.volume, p.period), 1)
    return np.where(same, ta.ratio(b.volume, usual), np.nan)


def oscillator(b, p):
    return ta.stochastic(b.high, b.low, b.close, p.period, p.smooth, p.signal)


def strength(b, p):
    return dict(zip(("adx", "plus_di", "minus_di"), ta.adx(b.high, b.low, b.close, p.period)))[p.measure]  # fmt: skip


def exponential(count):
    return int(ta.SETTLE * (count + 1) / 2) + 1


def average_warmup(p, count):
    return exponential(count) if p.average == "ema" else count + 1


def macd_warmup(p):
    return exponential(p.slow) + exponential(p.signal)


def cloud_warmup(p):
    return max(p.conversion, p.base, p.span) + p.displacement + 1


def wilder_warmup(p):
    return ta.SETTLE * p.period + 2


def rows():
    """(id suffix, kind, description, unit, parameters, warmup, computation)"""
    yield (
        "macd_cross",
        EVENT,
        "MACD line crosses its signal line",
        "",
        (*MACD, DIRECTION),
        macd_warmup,
        lambda b, p: cross_of(*macd(b, p)[:2], p),
    )
    yield (
        "macd_state",
        STATE,
        "MACD line is above or below its signal line",
        "",
        (*MACD, SIDE),
        macd_warmup,
        lambda b, p: side_of(*macd(b, p)[:2], p),
    )
    yield (
        "macd_histogram",
        FEATURE,
        "MACD line minus its signal line",
        "price",
        MACD,
        macd_warmup,
        lambda b, p: macd(b, p)[2],
    )
    yield (
        "rsi",
        FEATURE,
        "Wilder relative strength index",
        "0-100",
        (period(14),),
        wilder_warmup,
        lambda b, p: ta.rsi(b.close, p.period),
    )
    yield (
        "rsi_state",
        STATE,
        "RSI is above or below a level",
        "",
        (period(14), level(30), Param("side", "below", choices=("above", "below"))),
        wilder_warmup,
        lambda b, p: side_of(ta.rsi(b.close, p.period), p.level, p),
    )
    yield (
        "rsi_cross",
        EVENT,
        "RSI crosses a level",
        "",
        (period(14), level(30), DIRECTION),
        wilder_warmup,
        lambda b, p: cross_of(ta.rsi(b.close, p.period), p.level, p),
    )
    yield (
        "ichimoku",
        FEATURE,
        "Ichimoku component usable at the bar. cloud_* is the cloud in effect at the bar, lead_* is the cloud being projected forward, and lagging is the close minus the close one displacement earlier",
        "price",
        (
            *ICHIMOKU,
            Param(
                "component",
                "cloud_top",
                choices=(
                    "conversion",
                    "base",
                    "cloud_a",
                    "cloud_b",
                    "cloud_top",
                    "cloud_bottom",
                    "lead_a",
                    "lead_b",
                    "lagging",
                ),
            ),
        ),
        cloud_warmup,
        cloud_component,
    )
    yield (
        "ichimoku_cloud",
        STATE,
        "Close is above, below or inside the cloud in effect",
        "",
        (*ICHIMOKU, Param("position", "above", choices=("above", "below", "inside"))),
        cloud_warmup,
        cloud_position,
    )
    yield (
        "ichimoku_cloud_break",
        EVENT,
        "Close leaves the far side of the cloud in effect",
        "",
        (*ICHIMOKU, DIRECTION),
        cloud_warmup,
        cloud_break,
    )
    yield (
        "ichimoku_cross",
        EVENT,
        "Conversion line crosses the base line",
        "",
        (*ICHIMOKU, DIRECTION),
        cloud_warmup,
        lambda b, p: cross_of(cloud(b, p)["conversion"], cloud(b, p)["base"], p),
    )
    yield (
        "ma_cross",
        EVENT,
        "Fast moving average crosses the slow one",
        "",
        (*AVERAGES, DIRECTION),
        lambda p: average_warmup(p, p.slow),
        lambda b, p: cross_of(*averages(b, p), p),
    )
    yield (
        "ma_state",
        STATE,
        "Fast moving average is above or below the slow one",
        "",
        (*AVERAGES, SIDE),
        lambda p: average_warmup(p, p.slow),
        lambda b, p: side_of(*averages(b, p), p),
    )
    yield (
        "price_vs_ma",
        FEATURE,
        "Close relative to its moving average",
        "%",
        (AVERAGES[0], period(50)),
        lambda p: average_warmup(p, p.period),
        versus_average,
    )
    yield (
        "bollinger",
        FEATURE,
        "Position in the Bollinger Bands (0 lower, 1 upper) or their width",
        "ratio or %",
        (*BANDS, Param("measure", "percent_b", choices=("percent_b", "bandwidth"))),
        lambda p: p.period,
        band,
    )
    yield (
        "bollinger_break",
        EVENT,
        "Close crosses outside a Bollinger Band",
        "",
        (*BANDS, DIRECTION),
        lambda p: p.period + 1,
        band_break,
    )
    yield (
        "atr",
        FEATURE,
        "Wilder average true range",
        "% or price",
        (period(14), Param("unit", "percent", choices=("percent", "price"))),
        wilder_warmup,
        average_range,
    )
    yield (
        "rate_of_change",
        FEATURE,
        "Holding return over a number of bars",
        "%",
        (period(10),),
        lambda p: p.period,
        lambda b, p: percent_move(b, p.period),
    )
    yield (
        "momentum",
        FEATURE,
        "Price change over a number of bars",
        "price",
        (period(10),),
        lambda p: p.period,
        lambda b, p: b.close - ta.lagged(b.close, p.period),
    )
    yield (
        "volume",
        FEATURE,
        "Volume of the held contract or listing",
        "native units",
        (),
        lambda p: 1,
        lambda b, p: b.volume,
    )
    yield (
        "relative_volume",
        FEATURE,
        "Volume against the mean of the preceding bars",
        "ratio",
        (period(20),),
        lambda p: p.period + 1,
        relative_volume,
    )
    yield (
        "breakout",
        EVENT,
        "Close moves beyond the high or low of the preceding bars",
        "",
        (period(20), DIRECTION),
        lambda p: p.period + 2,
        breakout,
    )
    yield (
        "range_position",
        FEATURE,
        "Close within the recent high-low range",
        "0-100",
        (period(20),),
        lambda p: p.period,
        range_position,
    )
    yield (
        "adx",
        FEATURE,
        "Wilder trend strength or a directional indicator",
        "0-100",
        (period(14), Param("measure", "adx", choices=("adx", "plus_di", "minus_di"))),
        lambda p: 2 * wilder_warmup(p),
        strength,
    )
    yield (
        "stochastic",
        FEATURE,
        "Stochastic oscillator",
        "0-100",
        (*STOCHASTIC, Param("line", "k", choices=("k", "d"))),
        lambda p: p.period + p.smooth + p.signal,
        lambda b, p: oscillator(b, p)[p.line == "d"],
    )
    yield (
        "stochastic_cross",
        EVENT,
        "%K crosses %D",
        "",
        (*STOCHASTIC, DIRECTION),
        lambda p: p.period + p.smooth + p.signal + 1,
        lambda b, p: cross_of(*oscillator(b, p), p),
    )


def register(registry):
    for name, kind, description, unit, params, warmup, compute in rows():

        def evaluate(history, request, warmup=warmup, compute=compute):
            count = warmup(SimpleNamespace(**request.params))
            return evaluate_bars(history, request, count, compute)

        registry.signal(
            Signal(
                id="technical." + name,
                kind=kind,
                category="technical",
                description=description,
                evaluate=evaluate,
                params=params,
                timeframes=tuple(TIMEFRAMES),
                unit=unit,
                dependencies=("bars",),
            )
        )

"""Conventional textbook strategies as starting points. They make no claim about markets."""


def _event(signal, **params):
    return dict(signal=signal, params=params)


def _macd(direction):
    return _event("technical.macd_cross", direction=direction)


def _rsi(op, value, **extra):
    return dict(signal="technical.rsi", op=op, value=value, **extra)


def _cloud(position):
    return _event("technical.ichimoku_cloud", position=position)


def _lines(op):
    line = "technical.ichimoku"
    return dict(
        signal=line,
        params=dict(component="conversion"),
        op=op,
        other=dict(signal=line, params=dict(component="base")),
    )


TEMPLATES = (
    dict(
        id="macd",
        name="MACD crossover",
        description="Long after a bullish MACD crossover, until the bearish one.",
        strategy=dict(
            long=dict(entry=dict(all=[_macd("up")]), exit=dict(any=[_macd("down")]))
        ),
    ),
    dict(
        id="rsi",
        name="RSI reversal",
        description="Long when RSI falls below 30, until it is above 50.",
        strategy=dict(
            long=dict(entry=dict(all=[_rsi("<", 30)]), exit=dict(any=[_rsi(">", 50)])),
            risk=dict(max_holding="sessions:20"),
        ),
    ),
    dict(
        id="macd-rsi",
        name="MACD and RSI",
        description="Long after a bullish MACD crossover while RSI is, or was within ten bars, below 30.",
        strategy=dict(
            long=dict(
                entry=dict(
                    all=[
                        _macd("up"),
                        dict(
                            any=[
                                _rsi("<", 30),
                                dict(
                                    signal="technical.rsi_cross",
                                    params=dict(level=30, direction="down"),
                                    within="bars:10",
                                ),
                            ]
                        ),
                    ]
                ),
                exit=dict(any=[_macd("down")]),
            ),
            risk=dict(
                stop_loss=dict(type="atr", value=2, period=14),
                take_profit=dict(type="atr", value=4, period=14),
                max_holding="sessions:20",
            ),
        ),
    ),
    dict(
        id="ichimoku",
        name="Ichimoku trend",
        description="Long above the cloud and short below it while the conversion line agrees, until it crosses back.",
        strategy=dict(
            long=dict(
                entry=dict(all=[_cloud("above"), _lines(">")]),
                exit=dict(any=[_lines("<"), _cloud("below")]),
            ),
            short=dict(
                entry=dict(all=[_cloud("below"), _lines("<")]),
                exit=dict(any=[_lines(">"), _cloud("above")]),
            ),
        ),
    ),
)

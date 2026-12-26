"""Performance of an equity curve and its trades."""

import math

import numpy as np

from ..signals.timeline import DAY, iso

MIN_DAYS = 20
YEAR = dict(sessions=252, days=365)
MAX_POINTS = 2000
MAX_BUCKETS = 30


class Calendar:
    """Trading days of a price path: exchange sessions, or UTC days for a market that never closes."""

    def __init__(self, path):
        self.closes = path.closes(int(path.start[0]) - DAY, int(path.end[-1]) + 14 * DAY)  # fmt: skip
        self.basis = "days" if self.closes is None else "sessions"
        self.per_year = YEAR[self.basis]

    def day(self, end):
        """The day index of each bar close."""
        if self.closes is None:
            return (end - 1) // DAY
        return np.searchsorted(self.closes, end, "left")

    def label(self, day):
        if self.closes is None:
            return iso(int(day) * DAY)[:10]
        return iso(self.closes[min(int(day), len(self.closes) - 1)] - 1)[:10]


def daily(calendar, end, equity):
    """(day index, last equity) of every day with prices."""
    days = calendar.day(end)
    last = np.append(np.flatnonzero(np.diff(days)), len(days) - 1)
    return days[last], equity[last]


def drawdown(equity, initial):
    """Percent below the running peak of bar closes, starting from the initial capital."""
    peak = np.maximum(np.maximum.accumulate(equity), initial)
    return 100 * (equity / peak - 1)


def _ratio(mean, spread, per_year):
    return float(mean / spread * math.sqrt(per_year)) if spread > 1e-12 else None


def trade_statistics(trades):
    net = np.array([trade["net"] for trade in trades], float)
    returns = np.array([trade["return_pct"] for trade in trades], float)
    wins, losses = net[net > 0], net[net < 0]
    lost = -float(losses.sum())
    return dict(
        trades=len(trades),
        long=sum(trade["side"] == "long" for trade in trades),
        win_rate=100 * len(wins) / len(net) if len(net) else None,
        profit_factor=float(wins.sum()) / lost if lost else None,
        expectancy=float(net.mean()) if len(net) else None,
        expectancy_pct=float(returns.mean()) if len(net) else None,
        average_win=float(wins.mean()) if len(wins) else None,
        average_loss=float(losses.mean()) if len(losses) else None,
        average_win_pct=float(returns[net > 0].mean()) if len(wins) else None,
        average_loss_pct=float(returns[net < 0].mean()) if len(losses) else None,
        gross=float(sum(trade["gross"] for trade in trades)),
        slippage=float(sum(trade["slippage"] for trade in trades)),
        commission=float(sum(trade["commission"] for trade in trades)),
        funding=float(sum(trade["funding"] for trade in trades)),
        net=float(net.sum()),
    )


def summary(calendar, end, equity, exposure, trades, traded, initial):
    """Metrics of one period. ``initial`` is the equity when the period begins."""
    days, held = daily(calendar, end, equity)
    returns = np.diff(np.append(initial, held)) / np.append(initial, held)[:-1]
    count = len(returns)
    # Days without stored prices still pass. Their returns are part of the next day with prices.
    years = int(days[-1] - days[0] + 1) / calendar.per_year
    per_year = count / years
    total = equity[-1] / initial - 1
    enough = count >= MIN_DAYS and equity.min() > 0
    downside = math.sqrt(float(np.mean(np.minimum(returns, 0) ** 2)))
    spread = float(returns.std(ddof=1)) if count > 1 else 0.0
    share = np.abs(exposure) / np.maximum(equity, 1e-9)
    average = float(equity.mean())
    return dict(
        first=iso(end[0]),
        last=iso(end[-1]),
        trading_days=count,
        final_equity=float(equity[-1]),
        total_return=100 * float(total),
        annualized_return=100 * ((1 + float(total)) ** (1 / years) - 1) if enough else None,
        annualized_volatility=100 * spread * math.sqrt(per_year) if enough else None,
        sharpe=_ratio(float(returns.mean()), spread, per_year) if enough else None,
        sortino=_ratio(float(returns.mean()), downside, per_year) if enough else None,
        max_drawdown=float(drawdown(equity, initial).min()),
        time_in_market=100 * float(np.mean(exposure != 0)),
        average_exposure=100 * float(share.mean()),
        maximum_exposure=100 * float(share.max()),
        turnover=float(traded) / average / years if average > 0 and enough else None,
        **trade_statistics(trades),
    )  # fmt: skip


def calendar_returns(calendar, end, equity, initial):
    """Percent returns by month and by year, chained from the last close of the one before."""
    days, held = daily(calendar, end, equity)
    labels = [calendar.label(day) for day in days]
    result = {}
    for name, size in (("monthly", 7), ("annual", 4)):
        rows, before = [], initial
        for i, value in enumerate(held):
            if i + 1 < len(held) and labels[i + 1][:size] == labels[i][:size]:
                continue
            change = 100 * (float(value) / before - 1) if before > 0 else None
            rows.append(dict(period=labels[i][:size], value=change))
            before = float(value)
        result[name] = rows
    return result


def curve(end, first, equity, benchmark, initial):
    """Points for charts. Each keeps the deepest drawdown since the previous one."""
    count = len(end)
    stops = np.unique(np.linspace(1, count, min(count, MAX_POINTS)).astype(int))
    bounds = np.append(0, stops[:-1])

    def deepest(values):
        return [float(v) for v in np.minimum.reduceat(drawdown(values, initial), bounds)]  # fmt: skip

    last = stops - 1
    return dict(
        start=iso(first),
        time=[iso(value) for value in end[last]],
        equity=[float(value) for value in equity[last]],
        benchmark=[float(value) for value in benchmark[last]],
        drawdown=deepest(equity),
        benchmark_drawdown=deepest(benchmark),
    )


def distribution(trades):
    """Trades counted by their return on the entry value."""
    values = np.array([trade["return_pct"] for trade in trades], float)
    if not len(values):
        return None
    edges = np.histogram_bin_edges(values, "auto")
    if len(edges) > MAX_BUCKETS + 1:
        edges = np.linspace(values.min(), values.max(), MAX_BUCKETS + 1)
    counts, _ = np.histogram(values, edges)
    return dict(edges=[float(e) for e in edges], counts=[int(c) for c in counts])

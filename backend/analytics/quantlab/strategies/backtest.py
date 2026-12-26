"""Resolve a strategy, simulate it on stored prices and report what happened."""

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from ..saved import digest
from ..signals import engine
from ..signals.model import RECONSTRUCTED, Order, Request, Unavailable, resolve_params
from ..signals.outcomes import Horizon
from ..signals.research import DEFAULT_START
from ..signals.timeline import DAY, TIMEFRAMES, duration, iso, nanoseconds
from . import conditions, execution, funding, performance, terms
from .simulator import Plan, Settings, Simulator

VERSION = 1  # of the saved strategy format
# Of the simulation. Perpetual backtests use a revised funding coverage check.
METHOD = 2
PERPETUAL_METHOD = 3
FIELDS = (
    "version instrument timeframe price_timeframe from to as_of availability out_of_sample_from "
    "long short trigger risk sizing limits capital costs execution"
)
SIDES = ("long", "short")
SIZINGS = ("units", "capital", "equity", "risk")
DISTANCES = ("percent", "price", "atr")
FINE_BARS = 1_500_000
NOTABLE_UNKNOWN = 0.05  # of the bars at which a trade could open
NOTABLE_SHARE = 0.05  # of the volume of the bar that fills an order


def _object(raw, fields, name):
    return engine._known({} if raw is None else raw, fields, name)


def _amount(value, name, low=0.0, high=1e12):
    value = engine._number(value, name)
    if not low < value <= high:
        raise StudyError(f"{name.capitalize()} must be above {low:g} and at most {high:g}")  # fmt: skip
    return value


def _cost(value, name, high):
    value = engine._number(value, name)
    if not 0 <= value <= high:
        raise StudyError(f"{name.capitalize()} must be between 0 and {high:g}")
    return value


def _distance(raw, name):
    if raw is None:
        return None
    _object(raw, "type value period", name)
    kind = raw.get("type")
    if kind not in DISTANCES:
        raise StudyError(f"Choose {name} from {', '.join(DISTANCES)}")
    rule = dict(type=kind, value=_amount(raw.get("value"), name, high=1e6))
    if name == "stop loss" and kind == "percent" and rule["value"] >= 100:
        raise StudyError("A percent stop loss must be below 100")
    if kind == "atr":
        rule["period"] = raw.get("period", 14)
    elif "period" in raw:
        raise StudyError("Only an ATR distance has a period")
    return rule


def _holding(value):
    if value is None:
        return None
    Horizon.parse(value)
    return value


def _choice(raw, name, allowed):
    value = raw.get(name, allowed[0])
    if value not in allowed:
        raise StudyError(f"Choose {name} from {', '.join(allowed)}")
    return value


def _sizing(raw, risk):
    raw = _object(raw or dict(type="equity", value=100), "type value", "sizing")
    if raw.get("type") not in SIZINGS:
        raise StudyError(f"Choose position sizing from {', '.join(SIZINGS)}")
    if raw["type"] == "risk" and not risk["stop_loss"]:
        raise StudyError("Risk-based sizing needs a stop loss")
    high = dict(risk=100, equity=1000).get(raw["type"], 1e12)
    return dict(type=raw["type"], value=_amount(raw.get("value"), "position size", high=high))  # fmt: skip


def resolve(registry, history, raw):
    """Validate a strategy and fill every default. The result is itself a valid strategy."""
    engine._known(raw, FIELDS, "strategy")
    if raw.get("version", VERSION) != VERSION:
        raise StudyError("This strategy was saved by an unsupported version")
    instrument = history.resolve(engine._instrument(raw.get("instrument")))
    native = history.timeframes(instrument)
    timeframe = raw.get("timeframe", "1d")
    if timeframe not in TIMEFRAMES:
        raise StudyError(f"Choose a timeframe from {', '.join(TIMEFRAMES)}")
    price = raw.get("price_timeframe") or ("1d" if timeframe == "1w" else timeframe)
    if price == "1w":
        raise StudyError("Execute on daily or finer prices")
    for name in (timeframe, price):
        if name not in native:
            raise Unavailable(f"{instrument} has no {name} bars. Choose {', '.join(native)}.")  # fmt: skip
    start = engine._instant(raw.get("from") or DEFAULT_START, "from")
    end = min(engine._instant(raw.get("to") or iso(history.as_of), "to"), history.as_of)
    if not start < end:
        raise StudyError("The backtest range is empty")
    defaults = dict(instrument=instrument, timeframe=timeframe)
    rules = {}
    for side in SIDES:
        if raw.get(side) is None:
            continue
        rule = _object(raw[side], "entry exit", f"{side} rules")
        if not rule.get("entry"):
            raise StudyError(f"Add an entry condition for {side} positions")
        leave = rule.get("exit")
        rules[side] = dict(
            entry=conditions.resolve(registry, history, rule["entry"], defaults),
            exit=conditions.resolve(registry, history, leave, defaults) if leave else None,
        )  # fmt: skip
    if not rules:
        raise StudyError("Add an entry condition")
    risk = _object(raw.get("risk"), "stop_loss take_profit max_holding", "risk rules")
    risk = dict(
        stop_loss=_distance(risk.get("stop_loss"), "stop loss"),
        take_profit=_distance(risk.get("take_profit"), "take profit"),
        max_holding=_holding(risk.get("max_holding")),
    )
    contract = terms.load(history.root, instrument)
    limits = _object(raw.get("limits"), "max_exposure_pct max_units", "limits")
    units = limits.get("max_units")
    costs = _object(raw.get("costs"), "per_unit bps", "costs")
    fills = _object(raw.get("execution"), "model params roll max_gap", "execution")
    model = registry.find(registry.executions, fills.get("model", execution.DEFAULT))
    params = dict(fills.get("params") or {})
    if model.id == execution.DEFAULT:
        for name in ("slippage_ticks", "slippage_bps"):
            params.setdefault(name, contract.defaults[name])
    gap = fills.get("max_gap", "1d")
    engine._duration(gap, "longest gap")
    config = {
        "version": VERSION,
        "instrument": instrument,
        "timeframe": timeframe,
        "price_timeframe": price,
        "from": iso(start),
        "to": iso(end),
        "as_of": iso(history.as_of),
        "availability": history.availability,
        **rules,
        "trigger": _choice(raw, "trigger", ("change", "always")),
        "risk": risk,
        "sizing": _sizing(raw.get("sizing"), risk),
        "limits": dict(
            max_exposure_pct=_amount(limits.get("max_exposure_pct", 100), "maximum exposure", high=10_000),
            max_units=None if units is None else _amount(units, "maximum units"),
        ),
        "capital": _amount(raw.get("capital", 100_000), "capital"),
        "costs": dict(
            per_unit=_cost(costs.get("per_unit", contract.defaults["per_unit"]), "cost per unit", 1e6),
            bps=_cost(costs.get("bps", contract.defaults["bps"]), "cost in basis points", 1000),
        ),
        "execution": dict(
            model=model.id,
            params=resolve_params(model, params),
            roll=_choice(fills, "roll", ("roll", "exit")),
            max_gap=gap,
        ),
    }  # fmt: skip
    if raw.get("out_of_sample_from"):
        cut = engine._instant(raw["out_of_sample_from"], "out_of_sample_from")
        if not start < cut < end:
            raise StudyError("The out-of-sample period must start inside the range")
        config["out_of_sample_from"] = iso(cut)
    return config, contract


def decision_windows(path, step):
    """How far back an event counts at each decision: since the previous one.

    After missing data only the last bar's length counts, so an old signal does not
    trade at the first price after an outage.
    """
    window = np.full(len(path), step, np.int64)
    if len(path) > 1:
        window[1:] = np.diff(path.start)
        missing = path.missing(path.end[:-1], path.start[1:]) > 0
        window[1:][missing] = step
    return np.maximum(window, 1)


def latest_exits(path, holding):
    """For an entry at each bar, the first bar whose open ends the holding period."""
    count = len(path)
    index = np.arange(count)
    if holding is None:
        return np.full(count, count)
    horizon = Horizon.parse(holding)
    if horizon.mode == "bars":
        return index + horizon.count
    if horizon.mode == "elapsed":
        return np.maximum(np.searchsorted(path.start, path.start + horizon.count), index + 1)  # fmt: skip
    closes = path.closes(int(path.start[0]), int(path.end[-1]) + 1)
    if closes is None:
        until = (path.start // DAY + horizon.count) * DAY
    else:
        ends = np.append(closes, path.end[-1] + DAY)
        until = ends[np.minimum(np.searchsorted(closes, path.start, "right") + horizon.count - 1, len(closes))]  # fmt: skip
    return np.maximum(np.searchsorted(path.start, until), index + 1)


class FinerBars:
    """Orders two touches inside one bar with the finest stored bars, loaded when first needed."""

    def __init__(self, history, instrument, path, timeframe, start, end):
        self.history, self.instrument, self.path = history, instrument, path
        self.start, self.end = start, end
        self.names = [
            name
            for name in history.timeframes(instrument)
            if TIMEFRAMES[name] < TIMEFRAMES[timeframe]
            and (end - start) // TIMEFRAMES[name] <= FINE_BARS
        ]
        self.bars = None

    def first(self, i, contract, stop, target, sign):
        """``stop`` or ``target``, or None when the stored bars cannot tell."""
        if not self.names:
            return None
        if self.bars is None:
            try:
                self.bars = self.history.bars(self.instrument, self.names[0], self.start, self.end)  # fmt: skip
            except Unavailable:
                self.names = []
                return None
        fine, begin, end = self.bars, self.path.start[i], self.path.end[i]
        a, b = np.searchsorted(fine.start, begin), np.searchsorted(fine.end, end, "right")  # fmt: skip
        if b <= a or (fine.contract[a:b] != contract).any():
            return None
        low, high = fine.low[a:b], fine.high[a:b]
        lost = low <= stop if sign > 0 else high >= stop
        won = high >= target if sign > 0 else low <= target
        touched = np.flatnonzero(lost | won)
        if not len(touched):
            return None
        k = touched[0]
        observed = fine.missing(np.append(begin, fine.end[a : a + k]), fine.start[a : a + k + 1])  # fmt: skip
        if (observed > 0).any() or (lost[k] and won[k]):
            return None
        return "stop" if lost[k] else "target"


def _average_range(registry, history, config, at, start, end):
    """The ATR known at each decision, in price units, on the strategy's timeframe."""
    rules = [r for r in (config["risk"]["stop_loss"], config["risk"]["take_profit"]) if r and r["type"] == "atr"]  # fmt: skip
    if not rules:
        return None
    if len({rule["period"] for rule in rules}) > 1:
        raise StudyError(
            "Use the same ATR period for the stop loss and the take profit"
        )
    definition = registry.signals["technical.atr"]
    params = resolve_params(definition, dict(period=rules[0]["period"], unit="price"))
    lead = 5 * TIMEFRAMES[config["timeframe"]] + 5 * DAY
    request = Request(config["instrument"], config["timeframe"], params, start - lead, end)  # fmt: skip
    rows = definition.evaluate(history, request).validated(definition)
    return engine.alignment.current(rows, at)[0]


def _changes(found):
    """Where conditions start to hold after they were known not to, or a new event completes them."""
    began = np.append(-1, found.truth[:-1]) == 0
    return (found.truth == 1) & (began | found.fresh)


def _plan(registry, history, config, path, start, end):
    step = TIMEFRAMES[config["price_timeframe"]]
    at, window = path.start, decision_windows(path, step)
    count, evaluated, decisions = len(path), {}, {}
    for side in SIDES:
        rules = config.get(side) or {}
        for name in ("entry", "exit"):
            tree = rules.get(name)
            decisions[side, name] = np.zeros(count, bool)
            if tree is None:
                continue
            found = conditions.evaluate(registry, history, tree, at, window, start, end, step)  # fmt: skip
            evaluated[side, name] = found
            changes = name == "entry" and config["trigger"] == "change"
            decisions[side, name] = _changes(found) if changes else found.truth == 1  # fmt: skip
    plan = Plan(
        decisions["long", "entry"],
        decisions["short", "entry"],
        decisions["long", "exit"],
        decisions["short", "exit"],
        latest_exits(path, config["risk"]["max_holding"]),
        _average_range(registry, history, config, at, start, end),
    )
    return plan, evaluated


def _settings(config, contract, **changes):
    values = dict(
        capital=config["capital"],
        sizing=config["sizing"],
        terms=contract,
        stop=config["risk"]["stop_loss"],
        target=config["risk"]["take_profit"],
        max_exposure=config["limits"]["max_exposure_pct"],
        max_units=config["limits"]["max_units"],
        per_unit=config["costs"]["per_unit"],
        bps=config["costs"]["bps"],
        roll=config["execution"]["roll"],
        max_gap=duration(config["execution"]["max_gap"]),
    )
    return Settings(**{**values, **changes})


def funding_of(root, contract, start, end, as_of):
    """Stored settlements of a perpetual future. None for everything that pays no funding."""
    if contract.kind != "perp":
        return None
    return funding.load(root, contract.instrument, start, end, as_of)


def perpetual_limits(trades, breached, exposure):
    """What stored funding and the missing margin model leave open."""
    rows = []
    unknown = sum(not trade["funding_known"] for trade in trades)
    if unknown:
        rows.append(["insufficient", f"Funding coverage could not be verified for {unknown} of {len(trades)} trades. Funding costs include only recorded settlements."])  # fmt: skip
    if breached:
        rows.append(["insufficient", f"On {breached} bars the worst price would have used up the whole capital. A broker or exchange would have closed the position there."])  # fmt: skip
    elif exposure > 100:
        rows.append(["warning", "Positions may exceed the capital. Margin calls, liquidation and the interest on borrowed money are not modeled."])  # fmt: skip
    return rows


def _filler(registry, history, config, contract, path):
    model = registry.executions[config["execution"]["model"]]
    params = config["execution"]["params"]

    def fill(kind, side, units, price, at, bar):
        order = Order(config["instrument"], kind, side, units, price, at, path, bar, contract, dict(params))  # fmt: skip
        return model.price(history, order)

    return fill


def _hold(path, config, contract, fill, first, last, funding=None):
    """Buy at the first open with all capital and stay invested, with the same costs and rolls."""
    count = len(path)
    plan = Plan(np.ones(count, bool), *(np.zeros(count, bool) for _ in range(3)), np.full(count, count))  # fmt: skip
    settings = _settings(
        config, contract, sizing=dict(type="equity", value=100), stop=None, target=None,
        max_exposure=100, max_units=None, roll="roll", whole_lots=False, funding=funding,
    )  # fmt: skip
    return Simulator(path, plan, settings, fill).run(first, last)


def _periods(config, path, calendar, first, last, result, benchmark):
    """Full, in-sample and out-of-sample metrics. A trade belongs to the period it entered."""
    spans = dict(all=(first, last))
    if "out_of_sample_from" in config:
        cut = int(np.searchsorted(path.start, nanoseconds(config["out_of_sample_from"])))  # fmt: skip
        if first < cut < last:
            spans.update(in_sample=(first, cut), out_of_sample=(cut, last))
    rows = {}
    for name, (a, b) in spans.items():

        def measure(run):
            trades = [t for t in run.trades if a <= t["entry_bar"] < b]
            initial = config["capital"] if a == first else float(run.equity[a - 1])
            if initial <= 0:
                return None
            traded = run.traded if name == "all" else sum(_traded(t) for t in trades)
            return performance.summary(
                calendar, path.end[a:b], run.equity[a:b], run.exposure[a:b], trades, traded, initial
            )  # fmt: skip

        carried = sum(t["entry_bar"] < a <= t["exit_bar"] for t in result.trades)
        rows[name] = dict(
            start=iso(path.start[a]),
            strategy=measure(result),
            benchmark=measure(benchmark),
            carried_in=carried,
        )
    return rows


def _traded(trade):
    """Entry and exit value of a trade. Rolls are part of the full-period turnover only."""
    return trade["entry_value"] * (1 + abs(trade["exit_price"] / trade["entry_price"])) if trade["entry_price"] else 0.0  # fmt: skip


def _ledger(result, evaluated, path):
    rows = []
    for number, trade in enumerate(result.trades, 1):
        side = trade["side"]
        row = {k: v for k, v in trade.items() if k not in ("entry_bar", "exit_bar", "unobserved_ns")}  # fmt: skip
        leaving = evaluated.get((side, "exit"))
        row.update(
            number=number,
            entry_time=iso(trade["entry_time"]),
            exit_time=iso(trade["exit_time"]),
            exit_bar_start=iso(path.start[trade["exit_bar"]]),
            rolls=[dict(roll, time=iso(roll["time"])) for roll in trade["rolls"]],
            bars=trade["exit_bar"]
            - trade["entry_bar"]
            + (trade["exit_inside_bar"] or trade["reason"] in AT_CLOSE),  # fmt: skip
            unobserved_hours=round(trade["unobserved_ns"] / (DAY / 24), 2),
            entry_conditions=evaluated[side, "entry"].evidence(trade["entry_bar"]),
            exit_conditions=leaving.evidence(trade["exit_bar"])
            if leaving and trade["reason"] == "signal"
            else None,
        )
        rows.append(row)
    return rows


AT_CLOSE = ("end_of_range", "depleted", "data_gap", "contract_end")


def _condition_report(tree_evaluation, first, last):
    rows = []
    for condition, observations, truth, _, reason in tree_evaluation.parts:
        known = ~np.isnan(observations.value)
        shown = truth[first:last]
        codes = np.array(engine.alignment.REASONS, object)[reason[first:last] * (shown < 0)]  # fmt: skip
        rows.append(
            dict(
                condition=condition,
                observations=len(observations.value),
                first=iso(observations.event_time[known].min()) if known.any() else None,
                true=int((shown == 1).sum()),
                false=int((shown == 0).sum()),
                unknown=int((shown < 0).sum()),
                missing=engine._reasons(codes),
            )
        )  # fmt: skip
    return rows


def _coverage(evaluated, path, first, last):
    path = path.take(slice(first, last))
    gaps = np.maximum(path.missing(path.end[:-1], path.start[1:]), 0) if len(path) > 1 else np.zeros(0)  # fmt: skip
    rules = {}
    for (side, name), found in evaluated.items():
        truth = found.truth[first:last]
        rules[f"{side}_{name}"] = dict(
            true=int((truth == 1).sum()),
            false=int((truth == 0).sum()),
            unknown=int((truth < 0).sum()),
            conditions=_condition_report(found, first, last),
        )
    return dict(
        prices=engine.path_coverage(path),
        gaps=int((gaps > 0).sum()),
        longest_gap_hours=round(float(gaps.max(initial=0)) / (DAY / 24), 1),
        decisions=len(path),
        rules=rules,
    )


def _volume_share(path, simulated):
    """The largest part of one bar's volume that a fill would have taken.

    The volume of the contract sold in a roll is not part of these bars.
    """
    volume, shares = path.volume, []
    for trade in simulated:
        rolled = [roll["bar"] for roll in trade["rolls"]]
        for i in (trade["entry_bar"], *rolled, trade["exit_bar"]):
            shares.append(trade["units"] / volume[i] if volume[i] > 0 else np.nan)
    shares = np.array(shares, float)
    known = shares[~np.isnan(shares)]
    return dict(
        maximum_pct=100 * float(known.max()) if len(known) else None,
        above_limit=int((known > NOTABLE_SHARE).sum()),
        unknown=int(np.isnan(shares).sum()),
        fills=len(shares),
    )


def _limits(
    config,
    contract,
    coverage,
    trades,
    skipped,
    volume,
    days,
    breached,
    benchmark_trades,
):
    """What the stored data cannot support, most serious first, as [level, text]."""
    rows = [list(row) for row in contract.limits]
    if "short" in config and contract.short_limit:
        rows.append(["warning", contract.short_limit])
    rows += perpetual_limits(trades, breached, config["limits"]["max_exposure_pct"])
    if any(not trade["funding_known"] for trade in benchmark_trades):
        rows.append(["insufficient", "Funding coverage could not be verified for buy and hold. Benchmark funding costs include only recorded settlements."])  # fmt: skip
    # An assumed order inside a bar can only understate the result, but it is still an assumption.
    assumed = sum(t["same_bar"] == "assumed_stop" for t in trades)
    if assumed:
        rows.append(["warning", f"{assumed} of {len(trades)} trades touched the stop and the target inside one bar and no finer bars could order them. The stop was assumed first."])  # fmt: skip
    broken = sum(t["reason"] == "data_gap" for t in trades)
    if broken:
        rows.append(["insufficient", f"{broken} positions were closed at the last known price because the data stop for longer than {config['execution']['max_gap']} or no price joins the contracts. Those exits were not executable."])  # fmt: skip
    ended = sum(t["reason"] == "contract_end" for t in trades)
    if ended:
        rows.append(["warning", f"{ended} positions were closed at the last bar of an expiring contract, because these bars hold no quote that joins it to the next one."])  # fmt: skip
    crossed = sum(t["unobserved_hours"] > 0 for t in trades)
    if crossed:
        rows.append(["warning", f"{crossed} trades were held through missing prices. Their stops could not be checked during that time."])  # fmt: skip
    if volume["above_limit"]:
        rows.append(["insufficient", f"{volume['above_limit']} fills exceed {100 * NOTABLE_SHARE:.0f}% of the volume of their bar. Fills of that size would move the price."])  # fmt: skip
    if volume["unknown"]:
        rows.append(["warning", f"{volume['unknown']} of {volume['fills']} fills are on bars without a volume, so their liquidity is unknown."])  # fmt: skip
    if TIMEFRAMES[config["price_timeframe"]] >= DAY and (config["risk"]["stop_loss"] or config["risk"]["take_profit"]):  # fmt: skip
        rows.append(["info", "Stops and targets are checked against daily highs and lows. The time of day of those fills is unknown."])  # fmt: skip
    for name, rule in coverage["rules"].items():
        if name.endswith("_entry") and rule["unknown"] > NOTABLE_UNKNOWN * coverage["decisions"]:  # fmt: skip
            rows.append(["warning", f"The {name.replace('_', ' ')} conditions were unknown at {rule['unknown']} of {coverage['decisions']} bars, mostly while indicators collect their first bars. No trade could open then, but buy and hold is measured from the first bar."])  # fmt: skip
    if days < 250:
        rows.append(["warning", f"The test covers {days} trading days. Annualized figures and ratios are unreliable on less than a year."])  # fmt: skip
    small = skipped.get("below_minimum_size")
    if small:
        rows.append(["warning", f"{small} {'entry was' if small == 1 else 'entries were'} skipped because the position size or exposure limit came to less than the smallest tradable size, {contract.lot:g} {contract.unit}. More capital or a higher exposure limit would allow them."])  # fmt: skip
    if not trades:
        rows.append(["warning", "The strategy opened no position in this range."])
    elif len(trades) < 30:
        rows.append(["warning", f"Only {len(trades)} completed trades. That is too few to tell skill from luck."])  # fmt: skip
    if config["availability"] == RECONSTRUCTED:
        rows.append(["info", "Reconstructed availability assumes every bar was usable at its close and may contain later corrections."])  # fmt: skip
    order = dict(insufficient=0, warning=1, info=2)
    return sorted(rows, key=lambda row: order[row[0]])


NOTES = (
    "Decisions use only values computed by the open of a bar and fill at that open. A signal from a bar's close fills at the next open, never at that close.",
    "A stop or target can fill inside the entry bar. A stop fills at its level, or at the open when the price gapped past it, and pays slippage. A target fills at its level or a better open.",
    "Futures trade raw prices of dated contracts. A roll sells the old contract and buys the next at their own opens, with costs on both.",
    "A perpetual future pays or receives each stored funding settlement while the position is held, at the published mark or the last price. When a stop or target fills inside a bar with a settlement, a payment is charged and a receipt is not.",
    "Sharpe and Sortino use daily returns and a zero risk-free rate. Drawdown is measured between bar closes, so moves inside a bar can be deeper.",
    "Buy and hold invests all capital at the first open in fractional units, with the same costs and rolls.",
)


def run(registry, history, raw, progress=lambda done, total, label: None):
    """A JSON-ready backtest. The same configuration, inputs and code give the same digest."""
    config, contract = resolve(registry, history, raw)
    start, end = nanoseconds(config["from"]), nanoseconds(config["to"])
    progress(0, 4, "Reading prices")
    path = history.bars(config["instrument"], config["price_timeframe"], start - 5 * DAY, end)  # fmt: skip
    first, last = int(np.searchsorted(path.start, start)), len(path)
    if last - first < 2:
        raise Unavailable(f"{config['instrument']} has no stored {config['price_timeframe']} prices in this range")  # fmt: skip
    # Signals need no history before the first price that could trade them.
    begin = max(start, int(path.start[first]))
    progress(1, 4, "Evaluating conditions")
    plan, evaluated = _plan(registry, history, config, path, begin, end)
    progress(2, 4, "Simulating trades")
    fill = _filler(registry, history, config, contract, path)
    finer = FinerBars(history, config["instrument"], path, config["price_timeframe"], begin, end)  # fmt: skip
    paid = funding_of(history.root, contract, begin, end, history.as_of)
    result = Simulator(path, plan, _settings(config, contract, funding=paid), fill, finer.first).run(first, last)  # fmt: skip
    benchmark = _hold(path, config, contract, fill, first, last, paid)
    progress(3, 4, "Measuring performance")
    calendar = performance.Calendar(path)
    trades = _ledger(result, evaluated, path)
    coverage = _coverage(evaluated, path, first, last)
    volume = _volume_share(path, result.trades)
    periods = _periods(config, path, calendar, first, last, result, benchmark)
    held, passive, ends = result.equity[first:last], benchmark.equity[first:last], path.end[first:last]  # fmt: skip
    model = registry.executions[config["execution"]["model"]]
    data = dict(
        config=config,
        config_sha256=digest(config),
        methodology=dict(
            backtest=PERPETUAL_METHOD if paid is not None else METHOD,
            engine=engine.VERSION,
            signals={
                leaf["signal"]: registry.signals[leaf["signal"]].version
                for side in SIDES
                for tree in (config.get(side) or {}).values()
                if tree
                for leaf in conditions.leaves(tree)
            },
            execution=model.version,
        ),
        terms=contract.describe(),
        calendar=dict(basis=calendar.basis, per_year=calendar.per_year),
        periods=periods,
        curve=performance.curve(
            ends, path.start[first], held, passive, config["capital"]
        ),  # fmt: skip
        returns=performance.calendar_returns(calendar, ends, held, config["capital"]),
        benchmark_returns=performance.calendar_returns(
            calendar, ends, passive, config["capital"]
        ),  # fmt: skip
        distribution=performance.distribution(trades),
        trades=trades,
        skipped=dict(sorted(result.skipped.items())),
        depleted=result.depleted,
        coverage=coverage,
        volume=volume,
        limits=_limits(
            config,
            contract,
            coverage,
            trades,
            result.skipped,
            volume,
            periods["all"]["strategy"]["trading_days"],
            result.breached,
            benchmark.trades,
        ),  # fmt: skip
        notes=list(NOTES),
    )
    progress(4, 4, "Saving")
    return dict(data, result_sha256=digest(data))

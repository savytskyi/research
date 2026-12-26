import { fetchJson } from './http.ts'
import {
  followJob, horizonLabel, researchApi, signalName, validHorizon, words,
  type Catalog, type JobRunner, type Params, type ResearchConfig, type SignalDefinition,
} from './quantlabResearch.ts'

// Contracts of backend/analytics/quantlab/strategies and the plain-language form of a strategy.

export type Operand = { signal: string; params?: Params }
export type Condition = Operand & {
  timeframe?: string | null
  /** Another market whose signal is used. The traded one when left out. */
  instrument?: string
  op?: string
  value?: number | boolean
  /** A second number to compare with, in place of `value`. */
  other?: Operand
  /** How long an event or crossing counts: `3d` or `bars:5`. */
  within?: string | null
}
export type Group = { all: Node[] } | { any: Node[] }
export type Node = Condition | Group
export type Rules = { entry: Group; exit?: Group | null }
export type Side = 'long' | 'short'
export type Distance = { type: 'percent' | 'price' | 'atr'; value: number; period?: number }
export type Sizing = { type: 'units' | 'capital' | 'equity' | 'risk'; value: number }

export type Strategy = {
  instrument: string
  timeframe: string
  price_timeframe?: string
  from?: string
  to?: string
  as_of?: string
  out_of_sample_from?: string
  availability: 'strict' | 'reconstructed'
  long?: Rules | null
  short?: Rules | null
  trigger?: 'change' | 'always'
  risk?: { stop_loss?: Distance | null; take_profit?: Distance | null; max_holding?: string | null }
  sizing: Sizing
  limits?: { max_exposure_pct?: number; max_units?: number | null }
  capital: number
  /** Left out for conventional costs of the instrument's market. */
  costs?: { per_unit?: number; bps?: number }
  execution?: { model?: string; params?: Params; roll?: 'roll' | 'exit'; max_gap?: string }
}
export type StrategyTemplate = { id: string; name: string; description: string; strategy: Partial<Strategy> }

export type Metrics = {
  first: string; last: string; trading_days: number; final_equity: number; total_return: number
  annualized_return: number | null; annualized_volatility: number | null; sharpe: number | null; sortino: number | null
  max_drawdown: number; time_in_market: number; average_exposure: number; maximum_exposure: number; turnover: number | null
  trades: number; long: number; win_rate: number | null; profit_factor: number | null; expectancy: number | null; expectancy_pct: number | null
  average_win: number | null; average_loss: number | null; average_win_pct: number | null; average_loss_pct: number | null
  gross: number; slippage: number; commission: number; net: number
  /** Paid for perpetual futures, negative when received. Absent in runs made before it was charged. */
  funding?: number
}
export type Period = { start: string; strategy: Metrics | null; benchmark: Metrics | null; carried_in: number }
export type PeriodName = 'all' | 'in_sample' | 'out_of_sample'
export type Evidence = { holds: boolean | null; value: number | null; event_time: string | null; computed: string | null }
export type Trade = {
  number: number; side: Side; units: number; entry_time: string; exit_time: string; exit_bar_start: string; exit_inside_bar: boolean
  entry_price: number; exit_price: number; entry_contract: string; exit_contract: string
  rolls: { time: string; from_contract: string; to_contract: string; sold_or_bought: number; reopened: number }[]
  stop: number | null; target: number | null; gross: number; slippage: number; commission: number; funding?: number; funding_known?: boolean; net: number; return_pct: number
  reason: string; same_bar: string | null; size_reduced: boolean; bars: number; unobserved_hours: number
  entry_conditions: Evidence[]; exit_conditions: Evidence[] | null
}
export type RunSummary = {
  id: string; name: string | null; strategy_id: string | null; strategy_version: number | null; created_at: string; code_revision: string | null
  config: Strategy & { as_of: string; from: string; to: string }; config_sha256: string; result_sha256: string
  periods: Partial<Record<PeriodName, Period>> & { all: Period }; limits: [Level, string][]; currency: string
}
export type Level = 'insufficient' | 'warning' | 'info'
type PeriodReturn = { period: string; value: number | null }
export type BacktestResult = Omit<RunSummary, 'currency'> & {
  terms: { kind?: string; position?: string; unit: string; currency: string; quote_unit: string; point_value: number; tick: number | null; lot: number }
  calendar: { basis: string; per_year: number }
  curve: { start: string; time: string[]; equity: number[]; benchmark: number[]; drawdown: number[]; benchmark_drawdown: number[] }
  returns: { monthly: PeriodReturn[]; annual: PeriodReturn[] }
  benchmark_returns: { monthly: PeriodReturn[]; annual: PeriodReturn[] }
  distribution: { edges: number[]; counts: number[] } | null
  trades: Trade[]; skipped: Record<string, number>; depleted: boolean; notes: string[]
  coverage: {
    decisions: number; gaps: number; longest_gap_hours: number
    prices: { bars: number; first?: string; last?: string; contracts?: number; provenance?: { source?: string } }
    rules: Record<string, { true: number; false: number; unknown: number }>
  }
  volume: { maximum_pct: number | null; above_limit: number; unknown: number; fills: number }
}
export type SavedStrategy = {
  id: string; name: string; created_at: string; updated_at: string; versions: { version: number; saved_at: string; strategy: Strategy }[]
}
export type BacktestRequest = { strategy: Strategy; name?: string; strategy_id?: string; strategy_version?: number }

export const defaultStrategy: Strategy = {
  instrument: 'futures:CL', timeframe: '1d', availability: 'reconstructed', trigger: 'change',
  long: { entry: { all: [] } }, sizing: { type: 'equity', value: 100 }, capital: 100_000,
}
export const comparisons: [string, string][] = [
  ['<', 'is below'], ['<=', 'is at or below'], ['>', 'is above'], ['>=', 'is at or above'], ['crosses_above', 'crosses above'], ['crosses_below', 'crosses below'],
]
const operators: Record<string, string> = { ...Object.fromEntries(comparisons), '==': 'equals', '!=': 'differs from' }
export const crossing = (op: string | undefined) => op === 'crosses_above' || op === 'crosses_below'

// ---------------------------------------------------------------- condition trees

export const isGroup = (node: Node): node is Group => 'all' in node || 'any' in node
export const kindOf = (group: Group) => 'all' in group ? 'all' as const : 'any' as const
export const childrenOf = (group: Group) => 'all' in group ? group.all : group.any
export const groupOf = (kind: 'all' | 'any', items: Node[]): Group => kind === 'all' ? { all: items } : { any: items }

/** Conditions in reading order, which is the order of the evidence in a trade. */
export function leavesOf(node: Node | null | undefined): Condition[] {
  if (!node) return []
  return isGroup(node) ? childrenOf(node).flatMap(leavesOf) : [node]
}

/** Swap an item with its neighbour. Out of range leaves the list unchanged. */
export function moved<T>(items: T[], from: number, by: -1 | 1) {
  const to = from + by
  if (to < 0 || to >= items.length) return items
  const next = [...items]
  ;[next[from], next[to]] = [next[to], next[from]]
  return next
}

/** A condition of the right form for a signal: an event, a state or a comparison. */
export function conditionFor(signal: SignalDefinition, timeframe?: string): Condition {
  const base = { signal: signal.id, params: {}, ...(timeframe && signal.timeframes.includes(timeframe) ? { timeframe } : {}) }
  if (signal.kind === 'state') return { ...base, value: true }
  if (signal.kind === 'feature') return { ...base, op: '<', value: signal.output.unit === '0-100' ? 30 : 0 }
  // A publication has no bars to count, so its validity is stated.
  return signal.timeframes.length ? base : { ...base, within: '1d' }
}

// ---------------------------------------------------------------- plain language

function operandText(item: Operand, signal: SignalDefinition | undefined) {
  const parameters = signal?.parameters ?? []
  const value = (name: string, fallback: unknown) => String(item.params?.[name] ?? fallback)
  const chosen = parameters.filter(row => row.choices.length).map(row => value(row.name, row.default).replaceAll('_', ' '))
  const rest = parameters.filter(row => !row.choices.length).map(row => value(row.name, row.default)).filter(Boolean)
  return [signalName(item.signal), ...chosen].join(' ') + (rest.length ? ` (${rest.join(', ')})` : '')
}

export function withinText(within: string) {
  const [kind, count] = within.split(':')
  return kind === 'bars' ? `within the last ${count} bars` : `within the last ${horizonLabel(within)}`
}

export function conditionText(item: Condition, signals: Map<string, SignalDefinition>, timeframe?: string, instrument?: string) {
  const signal = signals.get(item.signal)
  let text = operandText(item, signal)
  if (item.op) text += ` ${operators[item.op] ?? item.op} ${item.other ? operandText(item.other, signals.get(item.other.signal)) : item.value}`
  else if (item.value === false) text = `not ${text}`
  if (item.timeframe && item.timeframe !== timeframe) text += ` on ${horizonLabel(item.timeframe)} bars`
  if (instrument && item.instrument && item.instrument !== instrument) text += ` in ${item.instrument}`
  return item.within ? `${text} ${withinText(item.within)}` : text
}

export function groupText(group: Group, signals: Map<string, SignalDefinition>, timeframe?: string): string {
  const parts = childrenOf(group).map(node => {
    if (!isGroup(node)) return conditionText(node, signals, timeframe)
    const text = groupText(node, signals, timeframe)
    return childrenOf(node).length > 1 ? `(${text})` : text
  }).filter(Boolean)
  return parts.join(kindOf(group) === 'all' ? ' and ' : ' or ')
}

function distanceText(rule: Distance, unit: string) {
  if (rule.type === 'percent') return `${rule.value}%`
  return rule.type === 'atr' ? `${rule.value} × ATR (${rule.period ?? 14})` : `${rule.value} ${unit}`.trim()
}

export function sizingText({ type, value }: Sizing) {
  const amount = value.toLocaleString('en-US')
  return { units: `${amount} ${value === 1 ? 'unit' : 'units'} per trade`, capital: `${amount} of capital per trade`,
    equity: `${amount}% of equity per trade`, risk: `${amount}% of equity at risk to the stop` }[type]
}


/** The whole strategy as short sentences. */
export function describeStrategy(strategy: Strategy, signals: Map<string, SignalDefinition>, name = strategy.instrument, unit = '') {
  const lines: string[] = []
  const { risk = {}, timeframe } = strategy
  const protections = [
    risk.stop_loss ? `the stop loss at ${distanceText(risk.stop_loss, unit)} is reached` : '',
    risk.take_profit ? `the take profit at ${distanceText(risk.take_profit, unit)} is reached` : '',
    risk.max_holding ? `${horizonLabel(risk.max_holding)} have passed` : '',
  ].filter(Boolean)
  for (const side of ['long', 'short'] as const) {
    const rules = strategy[side]
    if (!rules) continue
    const entry = groupText(rules.entry, signals, timeframe)
    lines.push(`Enter ${side} ${name} ${strategy.trigger === 'always' ? 'whenever' : 'when'} ${entry || '…'}, on ${horizonLabel(timeframe)} bars.`)
    const leave = [rules.exit ? groupText(rules.exit, signals, timeframe) : '', ...protections].filter(Boolean)
    lines.push(leave.length ? `Exit when ${leave.join(', or when ')}.` : 'There is no exit, so a position is held to the end of the range.')
  }
  lines.push(`Trade ${sizingText(strategy.sizing)}, starting with ${strategy.capital.toLocaleString('en-US')}. Orders fill at the open after the signal.`)
  return lines
}

// ---------------------------------------------------------------- validation and requests

function incomplete(node: Node, signals: Map<string, SignalDefinition>): string | null {
  if (isGroup(node)) {
    if (!childrenOf(node).length) return 'Add a condition to every group.'
    for (const child of childrenOf(node)) {
      const problem = incomplete(child, signals)
      if (problem) return problem
    }
    return null
  }
  const signal = signals.get(node.signal)
  if (!node.signal) return 'Choose a signal for every condition.'
  if (!signal) return `${signalName(node.signal)} is not available on this installation.`
  if (signal.kind === 'feature' && !node.op) return `Choose a comparison for ${signalName(node.signal)}.`
  if (node.other && !node.other.signal) return `Choose what ${signalName(node.signal)} is compared with.`
  if (node.within && !validHorizon(node.within)) return `${node.within} is not a validity window. Use 3d or bars:5.`
  return null
}

/** The same rules on another market or timeframe. Costs and price bars fall back to that market's defaults. */
export function retargeted(strategy: Strategy, change: { instrument?: string; timeframe?: string }): Strategy {
  const next = { ...strategy, ...change }
  if (next.timeframe !== strategy.timeframe) next.price_timeframe = undefined
  if (next.instrument === strategy.instrument) return next
  return { ...next, costs: undefined, price_timeframe: undefined, execution: strategy.execution && { ...strategy.execution, params: undefined } }
}

export function strategyProblem(strategy: Strategy, signals: Map<string, SignalDefinition>): string | null {
  if (!strategy.instrument) return 'Choose an instrument.'
  if (!strategy.long && !strategy.short) return 'Choose long, short or both.'
  for (const side of ['long', 'short'] as const) {
    const rules = strategy[side]
    if (!rules) continue
    if (!childrenOf(rules.entry).length) return `Add an entry condition for ${side} positions.`
    const problem = incomplete(rules.entry, signals) ?? (rules.exit && childrenOf(rules.exit).length ? incomplete(rules.exit, signals) : null)
    if (problem) return problem
  }
  if (strategy.sizing.type === 'risk' && !strategy.risk?.stop_loss) return 'Risk-based sizing needs a stop loss.'
  const holding = strategy.risk?.max_holding
  if (holding && !validHorizon(holding)) return `${holding} is not a holding period. Use 5d, bars:10 or sessions:5.`
  return null
}

/** The definition to run or save, without empty exit groups. */
export function cleaned(strategy: Strategy): Strategy {
  const rules = (side: Rules | null | undefined) => side
    ? { entry: side.entry, ...(side.exit && childrenOf(side.exit).length ? { exit: side.exit } : {}) } : undefined
  const { long, short, ...rest } = strategy
  const [up, down] = [rules(long), rules(short)]
  return { ...rest, ...(up ? { long: up } : {}), ...(down ? { short: down } : {}) }
}

/** A stored run's configuration as an editable strategy, without its cutoff and the defaults that follow the instrument and timeframe. */
export function editable(config: RunSummary['config']): Strategy {
  const { as_of, from, to, long, short, ...rest } = config
  const plain = (node: Node): Node => {
    if (isGroup(node)) return groupOf(kindOf(node), childrenOf(node).map(plain))
    const { instrument, timeframe, within, ...condition } = node
    return { ...condition, ...(instrument && instrument !== config.instrument ? { instrument } : {}),
      ...(timeframe && timeframe !== config.timeframe ? { timeframe } : {}), ...(within ? { within } : {}) }
  }
  const rules = (side: Rules) => ({ entry: plain(side.entry) as Group, ...(side.exit ? { exit: plain(side.exit) as Group } : {}) })
  return { ...rest, ...(long ? { long: rules(long) } : {}), ...(short ? { short: rules(short) } : {}), ...(from.startsWith('1990-01-01') ? {} : { from }), ...(to === as_of ? {} : { to }) }
}

export function fromTemplate(template: StrategyTemplate, current: Strategy): Strategy {
  const { instrument, timeframe, availability, capital, sizing, from, to, out_of_sample_from, limits, costs, execution } = current
  return { trigger: 'change', instrument, timeframe, availability, capital, sizing, limits, costs, execution, from, to, out_of_sample_from, ...template.strategy }
}

/** The researched signal as an entry, held for the first researched horizon. */
export function strategyFromResearch(config: ResearchConfig, signal: SignalDefinition | undefined): Strategy {
  const [timeframe = '1d'] = config.timeframes
  const base = signal ? conditionFor(signal) : { signal: config.signal }
  const condition: Condition = { ...base, params: config.params, ...config.condition }
  return {
    ...defaultStrategy, instrument: config.instruments[0] ?? defaultStrategy.instrument, timeframe, availability: config.availability,
    long: undefined, [config.side]: { entry: { all: [condition] } }, risk: { max_holding: config.horizons?.[0] ?? 'sessions:5' },
    ...(config.from && !config.from.startsWith('1990-01-01') ? { from: config.from } : {}),
    ...(config.holdout_from ? { out_of_sample_from: config.holdout_from } : {}),
  }
}

export const strategyLink = (strategy: Strategy) => `/quantlab/strategies?${new URLSearchParams({ strategy: JSON.stringify(cleaned(strategy)) })}`

function validNode(value: unknown): boolean {
  if (typeof value !== 'object' || value === null) return false
  const items = 'all' in value ? value.all : 'any' in value ? value.any : null
  return items === null ? 'signal' in value && typeof value.signal === 'string' : Array.isArray(items) && items.every(validNode)
}

/** A strategy from a link, or null when the link is damaged. */
export function parseStrategy(text: string | null): Strategy | null {
  if (!text) return null
  try {
    const value = JSON.parse(text) as Partial<Strategy> | null
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null
    for (const side of [value.long, value.short]) if (side && (!validNode(side.entry) || (side.exit && !validNode(side.exit)))) return null
    return { ...defaultStrategy, long: undefined, ...value }
  } catch {
    return null
  }
}

const strategiesApi = '/api/quantlab/strategies'
const backtestsApi = '/api/quantlab/backtests'
const json = (method: string, body: unknown) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const fresh = (signal: AbortSignal) => ({ signal, cache: 'no-store' as const })

export const runBacktest: JobRunner<BacktestRequest, BacktestResult> = (request, signal, onState) => followJob('backtest', request, signal, onState)
export const loadStrategies = async (signal: AbortSignal) => (await fetchJson<{ saved: SavedStrategy[] }>(strategiesApi, fresh(signal))).saved
export const createStrategy = (name: string, strategy: Strategy) => fetchJson<SavedStrategy>(strategiesApi, json('POST', { name, strategy }))
export const updateStrategy = (id: string, change: { name?: string; strategy?: Strategy }) => fetchJson<SavedStrategy>(`${strategiesApi}/${id}`, json('PATCH', change))
export const deleteStrategy = (id: string) => fetchJson<unknown>(`${strategiesApi}/${id}`, { method: 'DELETE' })
export const loadRuns = async (signal: AbortSignal) => (await fetchJson<{ runs: RunSummary[] }>(backtestsApi, fresh(signal))).runs
export const loadRun = (id: string, signal: AbortSignal) => fetchJson<BacktestResult>(`${backtestsApi}/${id}`, { signal })
export const deleteRun = (id: string) => fetchJson<unknown>(`${backtestsApi}/${id}`, { method: 'DELETE' })
export const pricesApi = `${researchApi}/bars`
export const signalMap = (catalog: Catalog | null) => new Map(catalog?.signals.map(item => [item.id, item]))

// ---------------------------------------------------------------- results

const reasons: Record<string, string> = {
  signal: 'Exit condition', stop_loss: 'Stop loss', take_profit: 'Take profit', max_holding: 'Holding period', end_of_range: 'End of range',
  contract_roll: 'Contract roll', contract_end: 'Contract ended', data_gap: 'Missing prices', depleted: 'Capital lost',
}
export const exitReason = (code: string) => reasons[code] ?? words(code)
const skips: Record<string, string> = {
  below_minimum_size: 'the size was below one tradable unit', conflicting_directions: 'long and short conditions held together', exit_condition_holds: 'the exit condition already held',
  non_positive_price: 'the price was not above zero', unknown_stop_distance: 'the stop or target distance was unknown', not_filled: 'the execution model refused the order',
}
export const skipReason = (code: string) => skips[code] ?? words(code).toLowerCase()

const quoted = (value: unknown) => {
  let text = value == null ? '' : String(value)
  // A spreadsheet runs text that starts like a formula. Numbers keep their sign.
  if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text) && !Number.isFinite(Number(text))) text = `'${text}`
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
}

/** The trade ledger with the value of every condition at entry. */
export function tradesCsv(result: BacktestResult, signals: Map<string, SignalDefinition>) {
  const columns = ['number', 'side', 'units', 'entry_time', 'entry_price', 'entry_contract', 'exit_time', 'exit_price', 'exit_contract', 'stop', 'target', 'reason',
    'bars', 'gross', 'slippage', 'commission', 'funding', 'net', 'return_pct', 'same_bar', 'unobserved_hours'] as const
  const { config } = result
  const rows = result.trades.map(trade => {
    const conditions = leavesOf(config[trade.side]?.entry).map((item, i) => {
      const seen = trade.entry_conditions[i]
      return `${conditionText(item, signals)}: ${seen?.holds === null ? 'unknown' : seen?.holds ? 'true' : 'false'}${seen?.value == null ? '' : ` (${seen.value})`}`
    })
    return [...columns.map(key => trade[key]), trade.rolls.length, conditions.join('; ')]
  })
  return [[...columns, 'rolls', 'entry_conditions'], ...rows].map(row => row.map(quoted).join(',')).join('\n') + '\n'
}

/** Curves of several runs as percent returns on shared dates. A run has values only inside its own range. */
export function comparedCurves(runs: BacktestResult[]) {
  const series = runs.map(run => {
    const days = new Map<string, number>()
    run.curve.time.forEach((time, i) => days.set(time.slice(0, 10), 100 * (run.curve.equity[i] - run.config.capital) / run.config.capital))
    return days
  })
  const dates = [...new Set(series.flatMap(days => [...days.keys()]))].sort()
  const held: (number | null)[] = runs.map(() => null)
  const last = series.map(days => [...days.keys()].at(-1) ?? '')
  return dates.map(date => {
    series.forEach((days, i) => {
      held[i] = date > last[i] ? null : days.get(date) ?? held[i]
    })
    return { time: Date.parse(date), values: [...held] }
  })
}

import { fetchJson, postJson } from './http.ts'
import type { StrategyTemplate } from './quantlabStrategies.ts'

// Contracts of backend/analytics/quantlab/signals/research.py and the URL form of a research configuration.

export type Mode = 'signal' | 'feature' | 'matrix'
export type Kind = 'event' | 'state' | 'feature'
export type ParamValue = string | number | boolean
export type Params = Record<string, ParamValue>
export type Bins = { type: 'quantile' | 'width'; count: number } | { type: 'edges'; edges: number[] }

export type ResearchConfig = {
  mode: Mode
  instruments: string[]
  signal: string
  params: Params
  /** `value` for a state, `op` and `value` for a number. */
  condition?: { op?: string; value: number | boolean }
  timeframes: string[]
  /** Left out for horizons on the scale of the signal. */
  horizons?: string[]
  outcome: { outcome: string; params: Params }
  side: 'long' | 'short'
  from?: string
  to?: string
  as_of?: string
  holdout_from?: string
  availability: 'strict' | 'reconstructed'
  bins?: Bins
}

export type Parameter = {
  name: string; type: 'integer' | 'number' | 'choice' | 'string' | 'boolean'; default: ParamValue
  minimum: number | null; maximum: number | null; choices: string[]; description: string
}
export type SignalDefinition = {
  id: string; kind: Kind; category: string; description: string; output: { type: string; unit: string }
  parameters: Parameter[]; timeframes: string[]; instruments: string[]; availability: string; history: string; version: number; owner: string
}
export type OutcomeDefinition = { id: string; description: string; parameters: Parameter[]; unit: string; requires_target: boolean; owner: string }
export type ExecutionDefinition = { id: string; description: string; parameters: Parameter[]; owner: string }
export type Catalog = { signals: SignalDefinition[]; outcomes: OutcomeDefinition[]; executions?: ExecutionDefinition[]; templates?: StrategyTemplate[]; extensions: { id: string; status: string; error?: string }[] }
export type ResearchInstrument = {
  id: string; symbol: string; name: string; asset_class: string; alias: string | null; timeframes: string[]; first?: string; last?: string
}

export type Effect = { value: number; ci95: [number, number] | null; p: number | null; p_holm?: number | null; q?: number | null }
export type Description = {
  n: number; independent: number; mean?: number; median?: number; std?: number | null; positive?: number; negative?: number
  positive_ci95?: [number, number] | null; percentiles?: Record<string, number>; ci95?: [number, number] | null
}
export type Comparison = {
  signal: Description; baseline: Description; excess: Effect | null; excess_positive: Effect | null
  matched?: { mean: number; positive: number; matched: number; unmatched: number; controls: number; excess: Effect } | null
}
export type Excursion = { mean: number; median: number; p90: number } | null
export type BinResult = Comparison & { low: number | null; high: number | null; warnings: string[] }
export type Association = { rho: number; p: number | null; n: number } | null
type HorizonBase = {
  horizon: string; status: 'ok' | 'unavailable'; reason?: string; price_timeframe?: string; occurrences?: number
  missing?: Record<string, number>; window_bars?: number
}
export type HorizonResult = HorizonBase & Partial<Comparison> & {
  warnings?: string[]; excursions?: { favorable: Excursion; adverse: Excursion }
  holdout?: { development: Comparison; holdout: Comparison }
  distribution?: { edges: number[]; signal: number[]; baseline: number[]; note: string } | null
  edges?: number[]; bins?: BinResult[]; association?: Association
}
/** A horizon with outcomes, which carries every statistic. */
export type MeasuredHorizon = HorizonResult & Comparison
export type OccurrenceTable = {
  total: number
  columns: {
    evaluated: string[]; event_time: string[]; value: (number | null)[]; reference_price: (number | null)[]
    entry_time: (string | null)[]; entry_price: (number | null)[]
  }
  horizons: Record<string, { outcome: (number | null)[]; reason: string[]; favorable: (number | null)[]; adverse: (number | null)[] }>
}
export type PriceCoverage = { bars: number; first: string | null; last: string | null; runs?: number } & Record<string, unknown>
export type Analysis = {
  instrument: string; timeframe: string | null; status: 'ok' | 'unavailable'; reason?: string; horizons: HorizonResult[]
  coverage?: {
    observations: number; first: string | null; last: string | null; instants: number; occurrences: number; unknown: number
    unknown_reasons: Record<string, number>; prices: Record<string, PriceCoverage>
  }
  event_study?: {
    timeframe: string; windows: number; baseline_windows: number
    points: { offset: number; mean: number; low: number | null; high: number | null; baseline: number }[]
  } | null
  occurrences?: OccurrenceTable
}
export type ResearchResult = {
  key: string; cached: boolean; created_at: string; code_revision: string | null; config: ResearchConfig & { as_of: string }
  config_sha256: string; result_sha256: string; methodology: Record<string, number>
  signal: { id: string; kind: Kind; description: string; unit: string; availability: string }
  outcome: { id: string; description: string; unit: string; directional: boolean }
  analyses: Analysis[]; family: { tests: number; methods: string; scope: string }; comparability: string[]; notes: string[]
}
export type SavedResearch = {
  id: string; name: string; created_at: string; updated_at: string; config: ResearchConfig
  provenance: { as_of?: string; created_at?: string; config_sha256?: string; result_sha256?: string; code_revision?: string | null; methodology?: Record<string, number> }
}

export const researchApi = '/api/quantlab/signals'
export const timeframes = ['1m', '5m', '15m', '30m', '1h', '2h', '4h', '1d', '1w']
export const maxInstruments = 16

export const defaultConfig: ResearchConfig = {
  mode: 'signal', instruments: [], signal: '', params: {}, timeframes: ['1d'],
  outcome: { outcome: 'forward.return', params: {} }, side: 'long', availability: 'reconstructed',
}

// ---------------------------------------------------------------- URL form

const flat = ['from', 'to', 'as_of', 'holdout_from'] as const

/** The link of a configuration. `run` starts it on arrival. */
export function researchLink(config: Partial<ResearchConfig> & { signal: string }, run = true) {
  const query = new URLSearchParams()
  const { mode, instruments, params, condition, timeframes: frames, horizons, outcome, side, availability, bins } = config
  if (mode && mode !== 'signal') query.set('mode', mode)
  query.set('signal', config.signal)
  if (instruments?.length) query.set('instruments', instruments.join(','))
  if (frames?.length) query.set('timeframes', frames.join(','))
  if (horizons?.length) query.set('horizons', horizons.join(','))
  for (const [key, value] of Object.entries(params ?? {})) query.set(`p.${key}`, String(value))
  if (condition?.op) query.set('op', condition.op)
  if (condition) query.set('value', String(condition.value))
  if (outcome && outcome.outcome !== defaultConfig.outcome.outcome) query.set('outcome', outcome.outcome)
  for (const [key, value] of Object.entries(outcome?.params ?? {})) query.set(`o.${key}`, String(value))
  if (side === 'short') query.set('side', side)
  if (availability === 'strict') query.set('availability', availability)
  if (bins) query.set('bins', bins.type === 'edges' ? bins.edges.join(',') : `${bins.type}:${bins.count}`)
  for (const key of flat) if (config[key]) query.set(key, config[key])
  if (run) query.set('run', '1')
  return `/quantlab/signals?${query}`
}

function scalar(text: string): ParamValue {
  if (text === 'true' || text === 'false') return text === 'true'
  const number = Number(text)
  return text.trim() && Number.isFinite(number) ? number : text
}

export function parseBins(text: string): Bins | undefined {
  const named = /^(quantile|width):(\d+)$/.exec(text)
  if (named) return { type: named[1] as 'quantile' | 'width', count: Number(named[2]) }
  const edges = text.split(/[\s,]+/).filter(Boolean).map(Number)
  return edges.length && edges.every(Number.isFinite) ? { type: 'edges', edges } : undefined
}

export function parseResearch(query: URLSearchParams): ResearchConfig {
  const list = (key: string) => query.get(key)?.split(',').filter(Boolean) ?? []
  const prefixed = (prefix: string) => Object.fromEntries([...query].filter(([key]) => key.startsWith(prefix))
    .map(([key, value]) => [key.slice(prefix.length), scalar(value)]))
  const mode = query.get('mode')
  const value = query.get('value')
  const op = query.get('op')
  const parsed = value === null ? undefined : scalar(value)
  return {
    ...defaultConfig,
    mode: mode === 'feature' || mode === 'matrix' ? mode : 'signal',
    signal: query.get('signal') ?? '',
    instruments: list('instruments'),
    timeframes: query.has('timeframes') ? list('timeframes') : defaultConfig.timeframes,
    ...(query.has('horizons') ? { horizons: list('horizons') } : {}),
    params: prefixed('p.'),
    ...(typeof parsed === 'number' || typeof parsed === 'boolean' ? { condition: { ...(op ? { op } : {}), value: parsed } } : {}),
    outcome: { outcome: query.get('outcome') ?? defaultConfig.outcome.outcome, params: prefixed('o.') },
    side: query.get('side') === 'short' ? 'short' : 'long',
    availability: query.get('availability') === 'strict' ? 'strict' : 'reconstructed',
    ...(query.get('bins') ? { bins: parseBins(query.get('bins')!) } : {}),
    ...Object.fromEntries(flat.flatMap(key => query.get(key) ? [[key, query.get(key)]] : [])),
  }
}

/** The request for the current form: only the fields that apply to its signal and mode. */
export function researchRequest(config: ResearchConfig, signal: SignalDefinition): ResearchConfig {
  const { condition, bins, horizons, ...rest } = config
  const names = new Set(signal.parameters.map(item => item.name))
  const comparable = condition !== undefined && (signal.kind === 'state' ? typeof condition.value === 'boolean'
    : signal.kind === 'feature' && config.mode !== 'feature' && Boolean(condition.op))
  return {
    ...rest,
    params: Object.fromEntries(Object.entries(config.params).filter(([key]) => names.has(key))),
    timeframes: signal.timeframes.length ? config.mode === 'matrix' ? config.timeframes : config.timeframes.slice(0, 1) : [],
    ...(horizons?.length ? { horizons: config.mode === 'matrix' ? horizons.slice(0, 1) : horizons } : {}),
    ...(comparable ? { condition } : {}),
    ...(config.mode === 'feature' && bins ? { bins } : {}),
  }
}

/** Why the form cannot run yet, or null. */
export function researchProblem(config: ResearchConfig, signal: SignalDefinition | undefined): string | null {
  if (!config.instruments.length) return 'Choose at least one instrument.'
  if (config.instruments.length > maxInstruments) return `Choose up to ${maxInstruments} instruments.`
  if (!signal) return 'Choose a signal.'
  if (config.mode === 'feature' && signal.kind !== 'feature') return 'This signal has no numeric value. Choose a numeric feature.'
  if (config.mode !== 'feature' && signal.kind === 'feature' && (!config.condition?.op || typeof config.condition.value !== 'number')) {
    return 'This signal is a number. Add a threshold, or use Numeric feature.'
  }
  if (signal.timeframes.length && !config.timeframes.length) return 'Choose a signal timeframe.'
  if (config.mode === 'matrix' && config.horizons?.length !== 1) return 'Choose one forward horizon for the matrix.'
  const bad = config.horizons?.find(horizon => !validHorizon(horizon))
  if (bad) return `${bad} is not a horizon. Use 30m, 4h, 1d, bars:5 or sessions:3.`
  const missing = signal.parameters.find(item => item.type === 'string' && !String(config.params[item.name] ?? item.default))
  return missing ? `Enter ${words(missing.name).toLowerCase()}.` : null
}

// ---------------------------------------------------------------- labels

export const validHorizon = (text: string) => /^(?:[1-9]\d{0,3}[mhdw]|(?:bars|sessions):[1-9]\d{0,2})$/.test(text)
export const words = (text: string) => {
  const plain = text.replaceAll('_', ' ')
  return plain.charAt(0).toUpperCase() + plain.slice(1)
}

const acronyms: Record<string, string> = {
  macd: 'MACD', rsi: 'RSI', adx: 'ADX', atr: 'ATR', ma: 'MA', eia: 'EIA', cftc: 'CFTC', ichimoku: 'Ichimoku', bollinger: 'Bollinger',
}
export function signalName(id: string) {
  const [category, ...rest] = id.split('.')
  const name = rest.join(' ').replaceAll('_', ' ').split(' ').map(word => acronyms[word] ?? word).join(' ')
  const prefix = category === 'technical' ? '' : `${acronyms[category] ?? words(category)} `
  return (prefix + name).replace(/^./, first => first.toUpperCase())
}

export function outcomeName(id: string) {
  return words(id.split('.').slice(1).join(' ')).replace(/^(Return|Positive)$/, name => name === 'Return' ? 'Forward return' : 'Positive return')
}

/** A forward horizon in words, with what a unit of it means. */
export function horizonLabel(horizon: string) {
  const [kind, count] = horizon.split(':')
  if (!count) return horizon.replace(/^(\d+)([hdw])$/, (_, number: string, unit: string) => number + unit.toUpperCase())
  return `${count} ${count === '1' ? kind.slice(0, -1) : kind}`
}
export const timeframeLabel = (timeframe: string) => horizonLabel(timeframe)

export function suggestedHorizons(timeframe: string | null) {
  if (timeframe === '1w') return ['bars:1', 'bars:2', 'bars:4', 'bars:8']
  if (!timeframe || timeframe === '1d') return ['4h', '1d', '3d', '7d', 'sessions:1', 'sessions:3', 'sessions:5', 'sessions:10', 'sessions:20']
  return ['5m', '15m', '30m', '1h', '2h', '4h', '1d', 'bars:1', 'bars:5', 'bars:20', 'sessions:1']
}

export function conditionLabel(config: Pick<ResearchConfig, 'condition' | 'params'>) {
  const values = Object.entries(config.params).map(([key, value]) => `${words(key).toLowerCase()} ${value}`)
  const { condition } = config
  if (condition) values.push(condition.op ? `${condition.op} ${condition.value}` : String(condition.value))
  return values.join(' · ')
}

/** Outcomes that are true or false have shares as means. */
const shares = new Set(['forward.positive', 'forward.exceeds', 'forward.barrier_touch', 'forward.target_touched'])
export const isShare = (outcome: string) => shares.has(outcome)
/** Factor and unit for showing a mean of the outcome. */
export const outcomeScale = (outcome: { id: string; unit: string }) => isShare(outcome.id) ? { factor: 100, unit: '%' } : { factor: 1, unit: outcome.unit }

export function number(value: number | null | undefined, digits = 2, signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  const size = Math.abs(value)
  const text = size.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: size && size < 0.01 && digits < 3 ? 3 : digits })
  return `${value < 0 && Number(text.replaceAll(',', '')) !== 0 ? '−' : signed && value > 0 ? '+' : ''}${text}`
}

export const utc = (at: string | null | undefined) => at ? at.slice(0, 16).replace('T', ' ') : '—'

const warningText: Record<string, string> = {
  no_outcomes: 'No occurrence has a known outcome.',
  insufficient_sample: 'Fewer than 10 independent outcomes. No interval or p-value is shown.',
  small_sample: 'Fewer than 30 independent outcomes. Treat every number here as rough.',
  overlapping: 'Most outcomes overlap in time, so the sample holds much less information than its count suggests.',
  below_baseline_rate: 'The win rate is above 50% but below the unconditional rate of the same market. It is not an edge.',
}
export const warningLabel = (code: string) => warningText[code] ?? words(code)

const reasonText: Record<string, string> = {
  before_price_history: 'before stored prices begin', unresolved: 'horizon not reached yet', gap_or_roll: 'gap or contract roll inside the window',
  market_closed: 'horizon ends while the market is closed', no_executable_price: 'no price to enter at', ambiguous_bar: 'order of prices inside a bar unknown',
  non_positive_price: 'price at or below zero', no_target: 'no target price',
}
export const reasonLabel = (code: string) => reasonText[code] ?? words(code).toLowerCase()

export type Tone = 'positive' | 'negative' | 'neutral'
/** Colour is reserved for differences that survive the correction for repeated tests. */
export function tone(effect: Effect | null | undefined): Tone {
  if (!effect || effect.p_holm == null || effect.p_holm >= 0.05) return 'neutral'
  return effect.value > 0 ? 'positive' : 'negative'
}

export function measured(row: HorizonResult): row is MeasuredHorizon {
  return row.status === 'ok' && Boolean(row.signal && row.baseline)
}

export function binLabel(low: number | null, high: number | null, digits = 2) {
  const text = (value: number) => Number(value.toFixed(digits)).toLocaleString('en-US', { maximumFractionDigits: digits }).replace('-', '−')
  if (low === null) return high === null ? 'All' : `< ${text(high)}`
  return high === null ? `≥ ${text(low)}` : `${text(low)} to ${text(high)}`
}

/** Decimals that tell the edges of the bins apart. */
export function edgeDigits(edges: number[]) {
  const gap = Math.min(...edges.slice(1).map((edge, i) => edge - edges[i]), ...edges.map(Math.abs).filter(Boolean))
  return Number.isFinite(gap) && gap > 0 ? Math.min(6, Math.max(0, 1 - Math.floor(Math.log10(gap)))) : 2
}

// ---------------------------------------------------------------- matrix metrics

export type Metric = {
  id: string; label: string; unit: string; digits: number; center?: number; directional?: boolean
  value: (row: MeasuredHorizon) => number | null | undefined
}
export function matrixMetrics(outcome: ResearchResult['outcome']): Metric[] {
  const { factor, unit } = outcomeScale(outcome)
  const metrics: Metric[] = [
    { id: 'excess', label: 'Excess over baseline', unit, digits: 3, center: 0, value: row => row.excess && row.excess.value * factor },
    { id: 'mean', label: outcome.directional ? 'Average return' : 'Average outcome', unit, digits: 3, ...(outcome.directional ? { center: 0 } : {}),
      value: row => row.signal.mean === undefined ? null : row.signal.mean * factor },
    { id: 'median', label: outcome.directional ? 'Median return' : 'Median outcome', unit, digits: 3, ...(outcome.directional ? { center: 0 } : {}),
      value: row => row.signal.median === undefined ? null : row.signal.median * factor },
    { id: 'win', label: 'Win rate', unit: '%', digits: 1, center: 50, directional: true, value: row => row.signal.positive },
    { id: 'excess_win', label: 'Win rate minus baseline', unit: 'pp', digits: 1, center: 0, directional: true, value: row => row.excess_positive?.value },
    { id: 'n', label: 'Sample size', unit: '', digits: 0, value: row => row.signal.n },
    { id: 'independent', label: 'Independent sample', unit: '', digits: 0, value: row => row.signal.independent },
    { id: 'p', label: 'p-value', unit: '', digits: 3, value: row => row.excess?.p },
    { id: 'p_holm', label: 'p-value, adjusted (Holm)', unit: '', digits: 3, value: row => row.excess?.p_holm },
    { id: 'favorable', label: 'Average favorable excursion', unit: '%', digits: 2, value: row => row.excursions?.favorable?.mean },
    { id: 'adverse', label: 'Average adverse excursion', unit: '%', digits: 2, value: row => row.excursions?.adverse?.mean },
  ]
  return metrics.filter(metric => outcome.directional || !metric.directional)
}

// ---------------------------------------------------------------- export

const quoted = (value: unknown) => {
  const text = value == null ? '' : String(value)
  return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
}

/** One row per instrument, timeframe, horizon and bin. */
export function resultRows(result: ResearchResult) {
  return result.analyses.flatMap(analysis => analysis.horizons.flatMap(row => {
    const parts: (Partial<Comparison> & { low?: number | null; high?: number | null; warnings?: string[] })[] = row.bins ?? [row]
    return parts.map(part => ({
      instrument: analysis.instrument, timeframe: analysis.timeframe, horizon: row.horizon, status: row.status,
      reason: row.reason ?? analysis.reason, price_timeframe: row.price_timeframe, bin_low: part.low, bin_high: part.high,
      n: part.signal?.n, independent_n: part.signal?.independent, mean: part.signal?.mean, median: part.signal?.median, std: part.signal?.std,
      ci95_low: part.signal?.ci95?.[0], ci95_high: part.signal?.ci95?.[1], positive_pct: part.signal?.positive, negative_pct: part.signal?.negative,
      baseline_n: part.baseline?.n, baseline_mean: part.baseline?.mean, baseline_positive_pct: part.baseline?.positive,
      excess: part.excess?.value, excess_ci95_low: part.excess?.ci95?.[0], excess_ci95_high: part.excess?.ci95?.[1],
      p: part.excess?.p, p_holm: part.excess?.p_holm, q_bh: part.excess?.q,
      matched_baseline_mean: part.matched?.mean, matched_excess: part.matched?.excess.value, matched_p: part.matched?.excess.p,
      favorable_mean: row.excursions?.favorable?.mean, adverse_mean: row.excursions?.adverse?.mean, warnings: part.warnings?.join(' '),
    }))
  }))
}

export function resultCsv(result: ResearchResult) {
  const rows = resultRows(result)
  if (!rows.length) return ''
  const head = Object.keys(rows[0]) as (keyof typeof rows[0])[]
  const context = { signal: result.signal.id, outcome: result.outcome.id, side: result.config.side, availability: result.config.availability,
    as_of: result.config.as_of, result_sha256: result.result_sha256 }
  return [[...head, ...Object.keys(context)], ...rows.map(row => [...head.map(key => row[key]), ...Object.values(context)])]
    .map(row => row.map(quoted).join(',')).join('\n') + '\n'
}

// ---------------------------------------------------------------- requests

export type JobState<Result = ResearchResult> = {
  id: string; status: 'queued' | 'running' | 'complete' | 'failed' | 'cancelled'; ahead?: number
  progress?: { done: number; total: number; label: string }; result?: Result; error?: string
}
export const loadCatalog = (signal: AbortSignal) => fetchJson<Catalog>(researchApi, { signal })
export const loadInstruments = (signal: AbortSignal) => fetchJson<ResearchInstrument[]>(`${researchApi}/instruments`, { signal })
export const cancelJob = (id: string) => fetchJson<unknown>(`${researchApi}/jobs/${id}`, { method: 'DELETE' })

const pause = (milliseconds: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  const stop = () => {
    clearTimeout(timer)
    reject(signal.reason as Error)
  }
  const timer = setTimeout(() => {
    signal.removeEventListener('abort', stop)
    resolve()
  }, milliseconds)
  signal.addEventListener('abort', stop, { once: true })
})

/** Display names of the markets with stored bars. */
export function instrumentNames(instruments: ResearchInstrument[] | null | undefined) {
  const known = new Map(instruments?.map(item => [item.id, item.alias ?? item.symbol]))
  return (id: string) => known.get(id) ?? id
}

export type JobRunner<Request, Result> = (request: Request, signal: AbortSignal, onState: (state: JobState<Result>) => void) => Promise<Result | null>

/** Start a study and follow its job. Null after a cancellation. */
export const runResearch: JobRunner<ResearchConfig, ResearchResult> = (config, signal, onState) => followJob('research', config, signal, onState)

export async function followJob<Result>(action: string, request: unknown, signal: AbortSignal, onState: (state: JobState<Result>) => void): Promise<Result | null> {
  const { id } = await postJson<{ id: string }>(`${researchApi}/${action}`, request, { signal })
  let missed = 0
  for (let wait = 250; ; wait = Math.min(1500, wait * 1.3)) {
    let state: JobState<Result>
    try {
      state = await fetchJson<JobState<Result>>(`${researchApi}/jobs/${id}`, { signal })
      missed = 0
    } catch (reason) {
      // The job runs on the server, so a short interruption does not end it.
      if (signal.aborted || ++missed >= 5) throw reason
      await pause(1500, signal)
      continue
    }
    if (state.status === 'complete') return state.result ?? null
    if (state.status === 'cancelled') return null
    if (state.status === 'failed') throw new Error(state.error ?? 'The study failed')
    onState(state)
    await pause(wait, signal)
  }
}

// Gamma / GEX view helpers. Every number comes from /api/options/gamma-* (options/gamma_api.py): this module
// only maps selections to request parameters, labels contracts, merges series by strike / price / date and
// formats. It never computes gamma, exposure, signs, walls or zero levels.
import type {
  DealerHedge, DealerScenarioResult, GammaCompareSeries, GammaContractRow, GammaCoverage, GammaProfilePoint, GammaSeriesPoint, GammaStrikeRow,
  OiGammaUnit
} from '../../shared/types/optionsGamma.ts'
import { fmtCount, fmtUsd } from './optionsFlow.ts'

// Selection -------------------------------------------------------------------------------------
/** Aggregate CL (all futures summed), a rank at the snapshot (1 = front) or an actual contract (IBKR local symbol). */
export type GammaView = { kind: 'aggregate' } | { kind: 'rank'; rank: number } | { kind: 'contract'; contract: string }
export const GAMMA_RANKS = [1, 2, 3, 4, 5, 6] as const

export function rankShort(rank: number | null | undefined) {
  if (rank == null) return 'Expired'
  if (rank === 1) return 'Front'
  const mod100 = rank % 100
  const suffix = mod100 >= 11 && mod100 <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[rank % 10] ?? 'th'
  return `${rank}${suffix}`
}

/** URL form: `all`, `r2`, `c:CLZ6`. Unknown text falls back to the aggregate. */
export function parseGammaView(text: string | null | undefined): GammaView {
  if (!text || text === 'all') return { kind: 'aggregate' }
  const rank = /^r(\d{1,2})$/.exec(text)
  if (rank && Number(rank[1]) >= 1 && Number(rank[1]) <= 12) return { kind: 'rank', rank: Number(rank[1]) }
  const contract = /^c:([A-Za-z0-9]{1,16})$/.exec(text)
  return contract ? { kind: 'contract', contract: contract[1] } : { kind: 'aggregate' }
}

export function gammaViewKey(view: GammaView) {
  return view.kind === 'aggregate' ? 'all' : view.kind === 'rank' ? `r${view.rank}` : `c:${view.contract}`
}

/** The actual contract strike-level panels use: the selected contract, the contract at the selected rank, or
 * (aggregate view, which has no strike axis) the nearest-ranked contract with data. */
export function focusContract(view: GammaView, rows: Pick<GammaContractRow, 'contract' | 'contract_rank' | 'status'>[]) {
  if (view.kind === 'contract') return view.contract
  const ok = rows.filter(row => row.status === 'ok')
  if (view.kind === 'rank') return rows.find(row => row.contract_rank === view.rank)?.contract ?? null
  return [...ok].sort((a, b) => (a.contract_rank ?? 99) - (b.contract_rank ?? 99))[0]?.contract ?? null
}

/** Option expiry selection: `all` or `YYYYMMDD:CLASS` (the class disambiguates LO monthly vs weeklies on one date). */
export type GammaExpiry = { expiry: string; tradingClass: string } | null
export function parseGammaExpiry(text: string | null | undefined): GammaExpiry {
  const match = text ? /^(\d{8}):([A-Za-z0-9]{1,12})$/.exec(text) : null
  return match ? { expiry: match[1], tradingClass: match[2] } : null
}
export const gammaExpiryKey = (expiry: GammaExpiry) => expiry ? `${expiry.expiry}:${expiry.tradingClass}` : 'all'
export const expiryParams = (expiry: GammaExpiry) => expiry ? { expiry: expiry.expiry, class: expiry.tradingClass } : {}

const MONTH_CODES = 'FGHJKMNQUVXZ'
/** CLX6 -> CLX26 using the catalog's contract month; the IBKR symbol when the month is unknown. */
export function displayContract(local: string | null | undefined, months: ReadonlyMap<string, string | null>) {
  if (!local) return '—'
  const month = months.get(local)
  if (!month || !/^\d{6}$/.test(month)) return local
  const root = local.replace(/[FGHJKMNQUVXZ]\d{1,2}$/, '')
  return `${root}${MONTH_CODES[Number(month.slice(4)) - 1] ?? ''}${month.slice(2, 4)}`
}

/** "Front · CLX26". */
export const rankedLabel = (rank: number | null | undefined, local: string | null | undefined, months: ReadonlyMap<string, string | null>) =>
  `${rankShort(rank)} · ${displayContract(local, months)}`

// Scenario labeling -------------------------------------------------------------------------------
export type GammaScenarioId = 'calls_positive_puts_negative' | 'dealers_short_all' | 'dealers_long_all'
export const GAMMA_SCENARIOS: Array<{ value: GammaScenarioId; label: string }> = [
  { value: 'calls_positive_puts_negative', label: 'Calls + / Puts −' },
  { value: 'dealers_short_all', label: 'Dealers short all' },
  { value: 'dealers_long_all', label: 'Dealers long all' }
]
export const DEFAULT_SCENARIO: GammaScenarioId = 'calls_positive_puts_negative'
export const scenarioLabel = (id: string) => GAMMA_SCENARIOS.find(item => item.value === id)?.label ?? id
export const SIGNED_HINT = 'Sign is inferred using the selected positioning scenario. IBKR open interest does not identify dealer positioning.'
/** Panels whose signed figures the API returns under the conventional sign only. */
export const CONVENTION_HINT = `${SIGNED_HINT} This panel always uses the Calls + / Puts − convention; the scenario selector re-signs the price profile and the summary's model value.`

// Comparisons -------------------------------------------------------------------------------------
export type GammaComparePreset = 'prior' | 'previous' | '1w' | '1m'
export type GammaCompareChoice = GammaComparePreset | 'custom'
export const GAMMA_COMPARE_LABELS: Record<string, string> = {
  current: 'Current',
  prior: 'Prior snapshot',
  previous: 'Previous day',
  '1w': '1W',
  '1m': '1M',
  custom: 'Custom'
}

/** `compare` parameter of gamma-compare / gamma-walls: every preset, plus the custom date when one is picked. */
export function compareParam(customDate: string | null | undefined) {
  return ['prior', 'previous', '1w', '1m', ...(customDate ? [customDate] : [])].join(',')
}

/** Series key of the chosen comparison (the API reports a custom date under `custom`); null = custom without a date. */
export function comparisonKey(choice: GammaCompareChoice, customDate: string | null | undefined) {
  return choice === 'custom' ? (customDate ? 'custom' : null) : choice
}

export function findComparison<T extends { key: string }>(series: T[] | undefined, key: string | null) {
  return series && key ? series.find(item => item.key === key) ?? null : null
}

// Strike charts -----------------------------------------------------------------------------------
export type StrikeMode = 'gross' | 'signed' | 'gamma_oi' | 'delta'
export const STRIKE_MODES: Array<{ value: StrikeMode; label: string }> = [
  { value: 'gross', label: 'Gross Gamma' }, { value: 'signed', label: 'Signed GEX Proxy' },
  { value: 'gamma_oi', label: 'Gamma × OI' }, { value: 'delta', label: 'Delta Exposure' }
]
/** gamma-compare field holding the calls + puts measure of each mode. */
export const COMPARE_FIELD: Record<StrikeMode, 'gross_gamma_exposure' | 'signed_gex_proxy' | 'gamma_oi' | 'delta_oi'> = {
  gross: 'gross_gamma_exposure', signed: 'signed_gex_proxy', gamma_oi: 'gamma_oi', delta: 'delta_oi'
}

export type GammaStrikePlotRow = Partial<GammaStrikeRow> & { strike: number; moneyness_pct?: number | null; present: boolean } & Record<string, unknown>

/** Current strike rows plus, per comparison key, that snapshot's mode field as `overlay_<key>`. Strikes present
 * only in a comparison snapshot appear with `present = false` (absence in the current snapshot is not zero). */
export function mergeStrikeRows(strikes: GammaStrikeRow[], series: GammaCompareSeries[], mode: StrikeMode, overlays: readonly string[]) {
  const field = COMPARE_FIELD[mode]
  const rows = new Map<number, GammaStrikePlotRow>()
  for (const row of strikes) rows.set(row.strike, { ...row, present: true })
  for (const item of series) {
    if (!overlays.includes(item.key) || item.status !== 'ok') continue
    for (const point of item.points) {
      const row = rows.get(point.strike) ?? { strike: point.strike, present: false }
      row[`overlay_${item.key}`] = point[field]
      rows.set(point.strike, row)
    }
  }
  return [...rows.values()].sort((a, b) => a.strike - b.strike)
}

export type ChangeField = 'gross_gamma_exposure' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'signed_gex_proxy' | 'gamma_oi' | 'delta_oi' | 'open_interest'
export type GammaChangeRow = { strike: number; presence: 'both' | 'current_only' | 'base_only'; moneyness_pct: number | null } & Record<string, unknown>

/** Per-strike changes of one comparison, with the base and current values beside each change so a tooltip can
 * read "$2M -> $12M". The API leaves changes NULL for strikes on one side only. */
export function changeRows(current: GammaCompareSeries | null, comparison: GammaCompareSeries | null): GammaChangeRow[] {
  if (!comparison?.changes) return []
  const now = new Map((current?.points ?? []).map(point => [point.strike, point]))
  const then = new Map(comparison.points.map(point => [point.strike, point]))
  return comparison.changes.map(change => {
    const row: GammaChangeRow = { ...change, moneyness_pct: now.get(change.strike)?.moneyness_pct ?? null }
    const a = now.get(change.strike), b = then.get(change.strike)
    for (const key of [
      'gross_gamma_exposure',
      'call_gross_gamma_exposure',
      'put_gross_gamma_exposure',
      'signed_gex_proxy',
      'gamma_oi',
      'delta_oi',
      'open_interest'
    ] as ChangeField[]) {
      row[`${key}_now`] = a ? a[key] : null
      row[`${key}_base`] = b ? b[key] : null
    }
    return row
  }).sort((a, b) => a.strike - b.strike)
}

/** Strikes with the largest absolute change of `field` (NULL changes skipped). */
export function topMovers(rows: GammaChangeRow[], field: ChangeField, count = 6) {
  return rows.filter(row => typeof row[`${field}_change`] === 'number')
    .sort((a, b) => Math.abs(b[`${field}_change`] as number) - Math.abs(a[`${field}_change`] as number))
    .slice(0, count)
}

// Price profile -------------------------------------------------------------------------------------
export type ProfileMetric = 'signed_gex' | 'gross_gamma_exposure'
/** Several profiles (current / previous / 1W) on one price axis: one row per grid price, NULL where a curve has
 * no point (each snapshot's grid is centred on its own futures price). */
export function mergeProfiles(curves: Array<{ key: string; points: GammaProfilePoint[] }>, metric: ProfileMetric) {
  const rows = new Map<number, Record<string, number | null>>()
  for (const curve of curves) {
    for (const point of curve.points) {
      const row = rows.get(point.price) ?? { price: point.price }
      row[curve.key] = point[metric]
      rows.set(point.price, row)
    }
  }
  return [...rows.values()].sort((a, b) => (a.price as number) - (b.price as number))
}

// History ---------------------------------------------------------------------------------------------
export type HistoryBasis = 'rolling' | 'contract'
/** gamma-series / gamma-flip-history parameters: a rolling rank (rolls, with markers) or one actual contract. */
export function historyParams(basis: HistoryBasis, rank: number, contract: string | null) {
  if (basis === 'contract') return contract ? { future: contract } : null
  return { rank }
}

/** Chart rows of a gamma series, walls flattened to their strike. */
export function wallRows(points: GammaSeriesPoint[]) {
  return points.map(point => ({
    trading_date: point.trading_date, contract: point.contract, future_price: point.future_price,
    call_wall: point.call_wall?.strike ?? null, put_wall: point.put_wall?.strike ?? null,
    largest_gross_gamma_strike: point.largest_gross_gamma_strike, roll_event: point.roll_event
  }))
}

// Data quality --------------------------------------------------------------------------------------------
export const POOR_COVERAGE = 0.9
export function coverageState(coverage: GammaCoverage | null | undefined) {
  const gamma = coverage?.gamma_coverage ?? null, oi = coverage?.oi_coverage ?? null
  return { gamma, oi, poor: (gamma != null && gamma < POOR_COVERAGE) || (oi != null && oi < POOR_COVERAGE), unknown: gamma == null && oi == null }
}

/** "94.8%" floored, so 99.96% never reads as complete. */
export const fmtCoverage = (value: number | null | undefined) => value == null || !Number.isFinite(value) ? '—' : `${(Math.floor(value * 1000) / 10).toFixed(1)}%`

// Formatting ------------------------------------------------------------------------------------------------
/** USD of delta notional per 1% move. */
export const fmtGex = (value: number | null | undefined, signed = false) => value == null ? '—' : `${fmtUsd(value, signed)} /1%`
/** Futures contracts of delta per +$1/bbl (Γ × OI). */
export const fmtGammaOi = (value: number | null | undefined, signed = false) => value == null || !Number.isFinite(value) ? '—'
  : `${signed && value > 0 ? '+' : ''}${Math.abs(value) >= 100 ? fmtCount(value) : value.toPrecision(3)} Δ/$1`
export const fmtDeltaOi = (value: number | null | undefined, signed = false) => value == null ? '—' : `${fmtCount(value, signed)} fut`

/** Formatter of a strike-chart mode (`signed` adds the + sign for change charts). */
export function modeFormat(mode: StrikeMode, signed = false) {
  if (mode === 'gamma_oi') return (value: number | null) => fmtGammaOi(value, signed)
  if (mode === 'delta') return (value: number | null) => fmtDeltaOi(value, signed)
  return (value: number | null) => fmtGex(value, signed || mode === 'signed')
}

const EXPIRY_KIND_LABELS: Record<string, string> = {
  monthly: 'monthly', weekly_friday: 'Fri weekly', weekly_monday: 'Mon weekly', weekly_tuesday: 'Tue weekly',
  weekly_wednesday: 'Wed weekly', weekly_thursday: 'Thu weekly'
}
/** "2026-11-17 · LO monthly". */
export function optionExpiryLabel(item: { option_expiry: string; trading_class: string; expiry_kind?: string | null }) {
  const day = /^\d{8}$/.test(item.option_expiry) ? `${item.option_expiry.slice(
    0,
    4
  )}-${item.option_expiry.slice(
    4,
    6
  )}-${item.option_expiry.slice(6)}` : item.option_expiry
  const kind = item.expiry_kind ? EXPIRY_KIND_LABELS[item.expiry_kind] ?? item.expiry_kind : null
  return `${day} · ${item.trading_class}${kind ? ` ${kind}` : ''}`
}

/** Split chart lines at contract changes (rolls): `<key>#<segment>` holds the value only within one contract, so a
 * line never joins CLX26 to CLZ26. Returns the rows and the number of segments. */
export function segmentByContract<T extends { contract: string }>(rows: T[], keys: readonly string[]) {
  let segment = -1
  let previous: string | null = null
  const out = rows.map(row => {
    if (row.contract !== previous) {
      segment += 1
      previous = row.contract
    }
    const next: Record<string, unknown> = { ...row }
    for (const key of keys) next[`${key}#${segment}`] = (row as Record<string, unknown>)[key]
    return next as T & Record<string, unknown>
  })
  return { rows: out, segments: segment + 1 }
}

// Open-interest changes (gamma-oi-changes) --------------------------------------------------------
export type OiSide = 'all' | 'calls' | 'puts'
export const OI_SIDES: Array<{
  value: OiSide;
  label: string
}> = [
    {
      value: 'all',
      label: 'All'
    },
    {
      value: 'calls',
      label: 'Calls'
    },
    {
      value: 'puts',
      label: 'Puts'
    }
  ]

/** One `compare` value for gamma-oi-changes from the dashboard's comparison choice; null = custom without a date. */
export function oiCompareParam(choice: GammaCompareChoice, customDate: string | null | undefined) {
  if (choice === 'custom') return customDate || null
  return choice
}

export type OiStrikeBar = {
  strike: number; call_net: number | null; put_net: number | null
  call_up: number | null; call_down: number | null; put_up: number | null; put_down: number | null
}

/** Chart rows: each side's NET change by strike as a magnitude, split by direction (added / removed), so calls can
 * plot above zero and puts below zero purely for separation. The signed net stays in call_net / put_net. */
export function oiStrikeBars(rows: Array<{ strike: number; call_net: number | null; put_net: number | null }>, side: OiSide): OiStrikeBar[] {
  const split = (net: number | null, show: boolean) => !show || net == null ? [null, null] : [net > 0 ? net : 0, net < 0 ? -net : 0]
  return rows.map(row => {
    const [callUp, callDown] = split(row.call_net, side !== 'puts')
    const [putUp, putDown] = split(row.put_net, side !== 'calls')
    return { strike: row.strike, call_net: side === 'puts' ? null : row.call_net, put_net: side === 'calls' ? null : row.put_net,
      call_up: callUp, call_down: callDown, put_up: putUp, put_down: putDown }
  })
}

// Gamma exposure changes of the same contracts (gamma-oi-changes gex_* fields) ---------------------------
export const OI_GAMMA_UNITS: Array<{
  value: OiGammaUnit;
  label: string
}> = [
    {
      value: 'usd_1pct',
      label: 'USD /1%'
    },
    {
      value: 'futures_1usd',
      label: 'Futures /$1'
    }
  ]
export const OI_SORTS: Array<{ value: 'gamma' | 'oi'; label: string }> = [{ value: 'gamma', label: 'Δ Gamma' }, { value: 'oi', label: 'Δ OI' }]
export const OI_GAMMA_STATUS_LABELS: Record<string, string> = {
  gamma_missing: 'no gamma on one side', gamma_source_mismatch: 'gamma computed differently (model vs bid/ask)',
  spec_mismatch: 'contract specification differs', price_missing: 'no futures price', spec_missing: 'no multiplier'
}

/** Gamma exposure in the panel's unit: USD of delta notional per 1% move, or futures contracts of delta per $1/bbl. */
export function fmtOiGex(value: number | null | undefined, unit: OiGammaUnit, signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  if (unit === 'usd_1pct') return fmtGex(value, signed)
  const text = new Intl.NumberFormat('en-US', { maximumFractionDigits: Math.abs(value) >= 100 ? 0 : 1 }).format(value)
  return `${signed && value > 0 ? '+' : ''}${text} fut`
}

export type GammaChangeBar = { strike: number; call_change: number | null; put_change: number | null; signed_change: number | null }

/** Chart rows of the daily gamma change by strike: each side's gross change with its real sign (+ = more gamma on
 * that side, never a direction), and the signed-proxy change (calls − puts) as a line only when both sides show. */
export function gammaChangeBars(rows: Array<{
  strike: number;
  call_gex_change: number | null;
  put_gex_change: number | null;
  signed_gex_change: number | null
}>, side: OiSide): GammaChangeBar[] {
  return rows.map(row => ({
    strike: row.strike,
    call_change: side === 'puts' ? null : row.call_gex_change,
    put_change: side === 'calls' ? null : row.put_gex_change,
    signed_change: side === 'all' ? row.signed_gex_change : null
  }))
}

export const OI_EXPIRY_STATE_LABELS: Record<string, string> = {
  live: 'Live', expired: 'Expired since base', not_in_current: 'Not in current snapshot', no_base: 'No base (new or not collected)'
}

// Dealer gamma scenarios (gamma-dealer-scenarios) ------------------------------------------------------
// Hypothetical only: the API never knows actual dealer inventory. Every number comes from the API.
export const DEALER_SCENARIO_CHOICES = [
  { value: 'A', label: 'Scenario A' },
  { value: 'B', label: 'Scenario B' }
] as const
export const DEALER_REGIME_TEXT: Record<string, { label: string; detail: string; tone: 'positive' | 'negative' | 'neutral' }> = {
  stabilizing: {
    label: 'Stabilizing',
    detail: 'Only if this scenario held: positive net gamma, so hedging would sell rallies and buy dips.',
    tone: 'positive'
  },
  destabilizing: {
    label: 'Destabilizing',
    detail: 'Only if this scenario held: negative net gamma, so hedging would buy rallies and sell dips.',
    tone: 'negative'
  },
  near_neutral: {
    label: 'Near neutral',
    detail: 'Only if this scenario held: net gamma is small against the gross, little hedging pressure either way.',
    tone: 'neutral'
  }
}

const futuresCount = (value: number) => new Intl.NumberFormat('en-US', { maximumFractionDigits: Math.abs(value) >= 100 ? 0 : 1 }).format(Math.abs(value))

/** "+1,234 fut" / "−919 fut": CL futures contracts (1 contract = 1,000 bbl). */
export function fmtFutures(value: number | null | undefined, signed = true) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value < 0 ? '−' : signed && value > 0 ? '+' : ''}${futuresCount(value)} fut`
}

/** "Sell ~919 futures" for a hedge change; "No change" at zero. */
export function hedgeText(hedge: DealerHedge | null | undefined) {
  if (!hedge) return '—'
  if (hedge.action === 'none') return 'No change'
  return `${hedge.action === 'buy' ? 'Buy' : 'Sell'} ~${futuresCount(hedge.hedge_futures)} futures`
}

/** "+$1.00" / "−$1.00". */
export const fmtMove = (move: number) => `${move < 0 ? '−' : '+'}$${Math.abs(move).toFixed(2)}`

/** Chart rows of a scenario's dealer GEX by strike: calls and puts with the scenario's sign, and the net. */
export function dealerStrikeRows(scenario: DealerScenarioResult | null | undefined) {
  return (scenario?.strikes ?? []).map(row => ({
    strike: row.strike, moneyness_pct: row.distance_pct, call_dealer_gex: row.call_dealer_gex, put_dealer_gex: row.put_dealer_gex,
    dealer_gex: row.dealer_gex, dealer_gamma_futures: row.dealer_gamma_futures
  }))
}

export function fmtOiPct(value: number | null | undefined, flag: string | null | undefined) {
  if (flag === 'from_zero') return 'new from 0'
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(1)}%`
}

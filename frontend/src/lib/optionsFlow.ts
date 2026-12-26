// Options Flow view helpers. Every number comes from /api/options/* (docs/options-api.md): this module only
// labels, selects, reshapes and formats. Nothing here derives changes, averages or exposures.
import type {
  OptionsExpiry, OptionsFreshness, OptionsFuture, OptionsResolution, OptionsSmileResponse, OptionsSmilePoint, OptionsSnapshot
} from '../../shared/types/optionsAnalytics'
import { ordinal } from '../../shared/lib/format.ts'
export { ordinal }

/** Options Flow subsections in navigation order. */
export const optionsFlowSections = [
  { slug: 'overview', label: 'Overview' },
  { slug: 'volatility', label: 'Volatility' },
  { slug: 'trading', label: 'Trading' },
  { slug: 'oi-volume', label: 'OI & Volume' },
  { slug: 'gamma', label: 'Gamma' },
  { slug: 'portfolio', label: 'Portfolio' },
  { slug: 'sync', label: 'Data & Sync' }
] as const
export type OptionsFlowSection = (typeof optionsFlowSections)[number]['slug']

/** prior = the snapshot immediately before current (intraday); previous = latest snapshot of the previous trading day. */
export type ComparePreset = 'prior' | 'previous' | '1w' | '1m'
export type CompareChoice = ComparePreset | 'custom'
export const COMPARE_PRESETS: ComparePreset[] = ['prior', 'previous', '1w', '1m']
export const COMPARE_LABELS: Record<string, string> = {
  current: 'Current',
  prior: 'Prior snapshot',
  previous: 'Previous day',
  '1w': '1W',
  '1m': '1M',
  custom: 'Custom'
}

// Project chart tokens (TimeSeriesChart / OptionsVolatility). Calls/puts use cyan vs pink, which stay apart
// under deutan/protan simulation; history lines also differ by width and dash so color is never the only cue.
export const SERIES_STYLE: Record<string, { color: string; width: number; dash?: string }> = {
  current: { color: '#4cc9f0', width: 2.6 },
  prior: { color: '#34d399', width: 1.5, dash: '2 2' },
  previous: { color: '#f5b942', width: 1.7 },
  '1w': { color: '#a78bfa', width: 1.7, dash: '6 4' },
  '1m': { color: '#94a3b8', width: 1.7, dash: '2 4' },
  custom: { color: '#f472b6', width: 1.7, dash: '10 4 2 4' }
}
export const CALL_COLOR = '#4cc9f0'
export const PUT_COLOR = '#f472b6'
export const NEUTRAL_COLOR = '#94a3b8'

const MONTH_CODES = 'FGHJKMNQUVXZ'

/** CLX26 from symbol CL and contract month 202611; falls back to the IBKR local symbol. */
export function contractCode(future: Pick<OptionsFuture, 'symbol' | 'local_symbol' | 'contract_month'>) {
  const month = future.contract_month
  if (!month || !/^\d{6}$/.test(month)) return future.local_symbol
  return `${future.symbol}${MONTH_CODES[Number(month.slice(4)) - 1] ?? ''}${month.slice(2, 4)}`
}

/** "Front · CLX26", "2nd · CLZ26", "Expired · CLV26". */
export function futureLabel(future: OptionsFuture) {
  const position = future.position == null ? 'Expired' : future.position === 1 ? 'Front' : ordinal(future.position)
  return `${position} · ${contractCode(future)}`
}

export const expiryKey = (expiry: Pick<OptionsExpiry, 'trading_class' | 'expiry'>) => `${expiry.trading_class}:${expiry.expiry}`

export function isoDay(yyyymmdd: string) {
  return /^\d{8}$/.test(yyyymmdd) ? `${yyyymmdd.slice(0, 4)}-${yyyymmdd.slice(4, 6)}-${yyyymmdd.slice(6)}` : yyyymmdd
}

export function expiryLabel(expiry: OptionsExpiry) {
  const data = expiry.snapshots ? `${expiry.snapshots} snapshot${expiry.snapshots === 1 ? '' : 's'}` : 'no snapshots yet'
  return `${isoDay(expiry.expiry)} · ${expiry.trading_class}${expiry.monthly ? ' monthly' : ''} · ${expiry.dte}d · ${data}`
}

/** Monthly expiry with data, else the nearest expiry with data that does not expire today (0 DTE wings are
 * extreme), else any with data, else the monthly, else the first listed. */
export function defaultExpiry(expiries: OptionsExpiry[]) {
  const live = expiries.filter(e => !e.expired)
  const withData = live.filter(e => e.snapshots > 0)
  return withData.find(e => e.monthly) ?? withData.find(e => e.dte >= 1) ?? withData[0] ?? live.find(e => e.monthly) ?? live[0] ?? expiries[0] ?? null
}

/** Stable query string (sorted keys, empty values dropped), so identical requests share one cache entry. */
export function optionsUrl(endpoint: string, params: Record<string, string | number | null | undefined>) {
  const query = new URLSearchParams()
  for (const key of Object.keys(params).sort()) {
    const value = params[key]
    if (value != null && value !== '') query.set(key, String(value))
  }
  const text = query.toString()
  return `/api/options/${endpoint}${text ? `?${text}` : ''}`
}

export function utcMinute(iso: string | null | undefined) {
  return iso ? `${iso.slice(0, 16).replace('T', ' ')} UTC` : '—'
}

export function snapshotLabel(snapshot: Pick<OptionsSnapshot, 'trading_date' | 'captured_at'>) {
  return `${snapshot.trading_date} · ${utcMinute(snapshot.captured_at).slice(11)}`
}

export const NO_SNAPSHOT = 'No snapshot available for this period.'

/** What a comparison resolved to, for display. Never hides that a period has no snapshot. */
export function resolutionSummary(resolution: Pick<OptionsResolution, 'status' | 'snapshot' | 'requested_date' | 'requested_at' | 'reason'> | null | undefined) {
  if (!resolution) return { ok: false, text: NO_SNAPSHOT, detail: null as string | null }
  const requested = resolution.requested_date ?? (resolution.requested_at && resolution.requested_at !== 'latest' ? utcMinute(resolution.requested_at) : null)
  if (resolution.status !== 'ok' || !resolution.snapshot) {
    return { ok: false, text: NO_SNAPSHOT, detail: [resolution.reason, requested && `requested ${requested}`].filter(Boolean).join(' · ') || null }
  }
  const resolved = snapshotLabel(resolution.snapshot)
  const shifted = resolution.requested_date && resolution.requested_date !== resolution.snapshot.trading_date
  return { ok: true, text: resolved, detail: shifted ? `requested ${resolution.requested_date}, nearest earlier snapshot used` : null }
}

export type FreshnessNotice = { tone: 'warning' | 'info'; text: string }

function ageText(hours: number) {
  return hours < 1 ? `${Math.round(hours * 60)} min` : hours < 48 ? `${hours.toFixed(1)} h` : `${(hours / 24).toFixed(1)} days`
}

/** Data-age and comparison-availability notices for the filter bar, from the overview `freshness` block.
 * Stale data and a failed last sync are warnings; a comparison that cannot exist yet (only one snapshot of
 * the expiry) is said plainly instead of looking like an empty chart. */
export function freshnessNotices(freshness: OptionsFreshness | null | undefined, comparison: Pick<OptionsResolution, 'status'> | null | undefined, compareLabel: string): FreshnessNotice[] {
  if (!freshness) return []
  const out: FreshnessNotice[] = []
  if (!freshness.latest_captured_at) {
    out.push({ tone: 'warning', text: 'No completed snapshot for this expiry yet.' })
  } else if (freshness.stale && !freshness.replay) {
    const missed = freshness.expected_window ? ` the ${freshness.expected_window.name.replaceAll(
      '_',
      '-'
    )} snapshot due ${utcMinute(freshness.expected_window.start)} is missing` : ''
    out.push({
      tone: 'warning',
      text: `Stale data: latest snapshot ${utcMinute(freshness.latest_captured_at)} is ${ageText(freshness.age_hours ?? 0)} old;${missed}.`
    })
  }
  const attempt = freshness.last_attempt
  if (attempt && attempt.status === 'failed' && attempt.started_at && (!freshness.latest_captured_at || attempt.started_at > freshness.latest_captured_at)) {
    out.push({ tone: 'warning', text: `Last options sync failed (${utcMinute(attempt.started_at)}): ${attempt.error ?? 'unknown error'}` })
  }
  if (freshness.replay) out.push({ tone: 'info', text: `Replaying an earlier snapshot; latest is ${utcMinute(freshness.latest_captured_at)}.` })
  if (comparison && comparison.status !== 'ok') {
    out.push({ tone: 'info', text: freshness.history
      ? `No ${compareLabel} snapshot exists for this expiry: changes against it are unavailable.`
      : `Only ${freshness.snapshots} snapshot${freshness.snapshots === 1 ? '' : 's'} of this expiry so far: no earlier history to compare with until the next scheduled sync.` })
  }
  return out
}

// Formatting -----------------------------------------------------------------------------------
const DASH = '—'
const finite = (value: number | null | undefined): value is number => value != null && Number.isFinite(value)

/** Decimal IV (0.455) as "45.5%". */
export const fmtIv = (value: number | null | undefined, digits = 1) => finite(value) ? `${(value * 100).toFixed(digits)}%` : DASH
/** IV change already in vol points. */
export const fmtVolPoints = (value: number | null | undefined) => finite(value) ? `${value > 0 ? '+' : ''}${value.toFixed(2)} vp` : DASH
/** Decimal IV change (0.012) as "+1.20 vp". */
export const fmtIvChange = (value: number | null | undefined) => finite(value) ? fmtVolPoints(value * 100) : DASH
export const fmtPct = (value: number | null | undefined, digits = 2) => finite(value) ? `${value > 0 ? '+' : ''}${value.toFixed(digits)}%` : DASH
export const fmtPrice = (value: number | null | undefined) => finite(value) ? value.toFixed(2) : DASH
export const fmtRatio = (value: number | null | undefined, digits = 2) => finite(value) ? value.toFixed(digits) : DASH
export const fmtQuote = (value: number | null | undefined) => finite(value) ? Number(value.toFixed(5)).toString() : DASH
export const fmtStrike = (value: number) => fmtQuote(value)

export function fmtCount(value: number | null | undefined, signed = false) {
  if (!finite(value)) return DASH
  const text = Math.abs(value) >= 100_000 ? new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
    : new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }).format(value)
  return signed && value > 0 ? `+${text}` : text
}

export function fmtUsd(value: number | null | undefined, signed = false) {
  if (!finite(value)) return DASH
  if (value !== 0 && Math.abs(value) < 1) return `${value < 0 ? '−' : signed ? '+' : ''}<$1`
  const text = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 }).format(Math.abs(value))
  return `${value < 0 ? '−' : signed && value > 0 ? '+' : ''}$${text}`
}

/** Greeks keep significant digits for tiny wing values instead of rounding to "-0.0000". */
export function fmtGreek(value: number | null | undefined, digits = 4) {
  if (!finite(value)) return DASH
  if (value === 0) return '0'
  return Math.abs(value) < 10 ** -digits ? value.toExponential(2) : value.toFixed(digits)
}
export const fmtShare = (value: number | null | undefined) => finite(value) ? `${(value * 100).toFixed(1)}%` : DASH

// Strike window ---------------------------------------------------------------------------------
export const STRIKE_WINDOWS = [
  { value: '10', label: '±10%' }, { value: '20', label: '±20%' }, { value: '35', label: '±35%' }, { value: 'all', label: 'All' }
] as const
export type StrikeWindow = (typeof STRIKE_WINDOWS)[number]['value']

/** Rows whose strike lies within ±window% of the futures price (all rows when F is unknown). */
export function inStrikeWindow<T extends { strike: number }>(rows: T[], futurePrice: number | null | undefined, window: StrikeWindow) {
  if (window === 'all' || !finite(futurePrice)) return rows
  const band = Number(window) / 100
  return rows.filter(row => row.strike >= futurePrice * (1 - band) && row.strike <= futurePrice * (1 + band))
}

export function strikeBounds(futurePrice: number | null | undefined, window: StrikeWindow) {
  if (window === 'all' || !finite(futurePrice)) return null
  const band = Number(window) / 100
  return { min: futurePrice * (1 - band), max: futurePrice * (1 + band) }
}

// Smile -----------------------------------------------------------------------------------------
export type SmileView = 'otm' | 'calls' | 'puts' | 'both'
export type SmileAxis = 'strike' | 'moneyness'
export type SmilePlotPoint = OptionsSmilePoint & {
  px: number; py: number; seriesKey: string; seriesLabel: string; right: 'C' | 'P' | 'blend'
  tradingDate: string | null; capturedAt: string | null; futurePrice: number | null
}
export type SmileLine = { id: string; seriesKey: string; label: string; right: 'otm' | 'calls' | 'puts'; points: SmilePlotPoint[] }

/** Plot lines for the chosen view. x comes from strike or the server's moneyness_pct, so switching the
 * axis needs no new request. The OTM view reads a mode=otm response; calls/puts/both read mode=both. */
export function smileLines(response: OptionsSmileResponse | null, view: SmileView, axis: SmileAxis, visible: ReadonlySet<string>): SmileLine[] {
  if (!response) return []
  const curves: Array<'otm' | 'calls' | 'puts'> = view === 'otm' ? ['otm'] : view === 'both' ? ['calls', 'puts'] : [view]
  return response.series.filter(series => visible.has(series.key) && series.status === 'ok').flatMap(series => curves.map(curve => ({
    id: `${series.key}:${curve}`,
    seriesKey: series.key,
    label: view === 'both' ? `${series.label} · ${curve === 'calls' ? 'Calls' : 'Puts'}` : series.label,
    right: curve,
    points: (series.curves[curve] ?? []).map(point => ({
      ...point,
      px: axis === 'strike' ? point.strike : point.moneyness_pct,
      py: point.iv * 100,
      seriesKey: series.key,
      seriesLabel: series.label,
      right: curve === 'calls' ? 'C' as const : curve === 'puts' ? 'P' as const : point.source_right ?? 'blend',
      tradingDate: series.snapshot?.trading_date ?? null,
      capturedAt: series.snapshot?.captured_at ?? null,
      futurePrice: series.future_price
    }))
  })))
}

// Tables ----------------------------------------------------------------------------------------
export type SortDirection = 'asc' | 'desc'

/** Sort by a numeric/string field; missing values always last, whatever the direction. */
export function sortRows<T>(rows: T[], key: keyof T, direction: SortDirection) {
  const sign = direction === 'asc' ? 1 : -1
  return [...rows].sort((a, b) => {
    const x = a[key], y = b[key]
    if (x == null && y == null) return 0
    if (x == null) return 1
    if (y == null) return -1
    return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * sign
  })
}

/** Row with the largest value of `key` (ignores missing values). */
export function largestBy<T>(rows: T[], key: keyof T) {
  let best: T | null = null
  for (const row of rows) {
    const value = row[key]
    if (typeof value === 'number' && Number.isFinite(value) && (best == null || value > (best[key] as number))) best = row
  }
  return best
}

// Heatmap ---------------------------------------------------------------------------------------
export const HEATMAP_METRICS = [
  { value: 'oi', label: 'OI', diverging: false },
  { value: 'oi_change', label: 'ΔOI', diverging: true },
  { value: 'volume', label: 'Volume', diverging: false },
  { value: 'volume_spike', label: 'Volume spike', diverging: false },
  { value: 'iv', label: 'IV', diverging: false },
  { value: 'iv_change', label: 'IV change', diverging: true },
  { value: 'gamma_oi', label: 'Gamma OI', diverging: false },
  { value: 'gross_gamma_exposure', label: 'Gross gamma', diverging: false },
  { value: 'signed_gex_proxy', label: 'Signed GEX Proxy', diverging: true }
] as const

/** Display value of a heatmap cell in the response unit. */
export function fmtHeatmapValue(value: number | null | undefined, metric: string, unit: string) {
  if (!finite(value)) return 'No data'
  if (metric === 'iv_change') return fmtIvChange(value)
  if (unit === 'decimal') return fmtIv(value, 2)
  if (metric === 'oi_change') return `${fmtCount(value, true)} contracts`
  if (unit === 'usd_per_1pct') return `${fmtUsd(value, metric === 'signed_gex_proxy')} per 1%`
  if (unit === 'ratio') return `${value.toFixed(2)}× avg`
  if (unit === 'contracts') return `${fmtCount(value)} contracts`
  return `${value.toPrecision(4)}${unit === 'futures_delta_per_usd' ? ' Δ per $1' : ''}`
}

/** Exact heatmap value for tooltips: full precision, no compact notation. */
export function fmtHeatmapExact(value: number | null | undefined, metric: string, unit: string) {
  if (!finite(value)) return 'No data'
  const full = (v: number, digits: number) => new Intl.NumberFormat('en-US', { maximumFractionDigits: digits }).format(v)
  const sign = value > 0 && (metric.endsWith('_change') || metric === 'signed_gex_proxy') ? '+' : ''
  if (metric === 'iv_change') return `${sign}${(value * 100).toFixed(4)} vol pts`
  if (unit === 'decimal') return `${(value * 100).toFixed(4)}%`
  if (unit === 'usd_per_1pct') return `${sign}$${full(value, 2)} per 1%`
  if (unit === 'ratio') return `${value.toFixed(4)}× trailing avg`
  if (unit === 'contracts') return `${sign}${full(value, 2)} contracts`
  if (unit === 'futures_delta_per_usd') return `${full(value, 6)} futures Δ per $1`
  return `${sign}${full(value, 6)}`
}

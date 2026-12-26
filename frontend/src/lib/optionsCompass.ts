import type { TimePoint } from '../../shared/types/data'
import type { CompassRank, CompassRankTier, CompassTenor, CompassTrailPoint, CompassWindow, VolatilityCompass } from '../types/optionsCompass'
import { ordinal } from '../../shared/lib/format.ts'
export { ordinal }

export type CompassYAxis = 'ivRank' | 'ivPercentile'

/** The window shown first: the configured default when it has a point, else the first window that does
 * (e.g. "All history" while 252 sessions are still warming up), else the default. Never invents a point. */
export function initialWindow(tenor: CompassTenor | undefined, preferred: string) {
  if (!tenor) return preferred
  const usable = (w: CompassWindow) => w.current.ivRank != null && w.current.rrPercentile != null
  const pick = tenor.windows.find(w => w.id === preferred)
  if (pick && usable(pick)) return pick.id
  return tenor.windows.find(usable)?.id ?? preferred
}

export function tenorFor(compass: VolatilityCompass, days: number) {
  return compass.tenors.find(t => t.days === days) ?? compass.tenors.find(t => t.days === compass.defaultTenor) ?? compass.tenors[0]
}

export type PlotPoint = CompassTrailPoint & { x: number; y: number; opacity: number; latest: boolean }

/** The last `length` trail observations that have both axes, oldest first, fading with age. Days without a
 * value are skipped (the path joins the neighbouring real observations), never interpolated into a point. */
export function trailPoints(trail: CompassTrailPoint[], length: number, y: CompassYAxis): PlotPoint[] {
  const recent = trail.slice(-length)
  const points = recent.filter(p => p[y] != null && p.rrPercentile != null)
  return points.map((p, i) => ({
    ...p, x: p.rrPercentile as number, y: p[y] as number, latest: i === points.length - 1 && p === recent[recent.length - 1],
    opacity: points.length === 1 ? 1 : 0.2 + 0.8 * (i / (points.length - 1))
  }))
}

/** Chart A rows: daily constant-maturity ATM IV, the window's min/max (drawn only inside the window) and OVX. */
export function ivRows(tenor: CompassTenor, window: CompassWindow | undefined, ovx: Map<string, number | null>): TimePoint[] {
  const start = window?.iv.windowStart ?? null
  const inWindow = (date: string) => start != null && date >= start && window?.iv.min != null
  return tenor.series.map(row => ({
    date: row.date, atm: row.atmIv,
    min: inWindow(row.date) ? window!.iv.min : null, max: inWindow(row.date) ? window!.iv.max : null,
    ovx: ovx.get(row.date) ?? null
  }))
}

/** Chart B rows: daily RR25 (call − put IV) in vol points, plus each wing for the tooltip. */
export function rrRows(tenor: CompassTenor): TimePoint[] {
  return tenor.series.map(row => ({ date: row.date, rr: row.rr, call: row.callIv, put: row.putIv }))
}

export function signed(value: number | null | undefined, digits = 1, unit = '') {
  return value == null || !Number.isFinite(value) ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(digits)}${unit}`
}

/** "19 of 200 daily values · 22 sessions spanned" — why a rank is missing or provisional. */
export function windowNote(rank: CompassWindow['iv']) {
  const coverage = rank.coverage != null ? ` (${Math.round(rank.coverage * 100)}% of sessions)` : ''
  if (rank.status === 'insufficient_history') return `Warming up: ${rank.observations} of ${rank.required} daily values needed${coverage}`
  if (rank.status === 'flat_history') return 'Flat history: no range to rank in'
  if (rank.status === 'no_current_value') return 'No value on the latest date'
  return `${rank.observations} daily values ${rank.start} → ${rank.end}${coverage}${rank.provisional ? ' · provisional (< 252 sessions)' : ''}`
}

const FLAGS: Record<string, string> = {
  degraded_input: 'Degraded input curve', flat_short_end: 'Held flat from a longer expiry', flat_long_end: 'Held flat from a shorter expiry',
  wide_bracket: 'Wide expiry bracket (monthly LO only)', rr_legs_differ: 'RR and ATM use different expiries'
}
export const compassFlag = (flag: string) => FLAGS[flag] ?? flag.replaceAll('_', ' ')

/** Tier of a rank block; derived the same way as compass.rank_tier when an older payload lacks it. */
export function rankTier(rank: CompassRank): CompassRankTier {
  if (rank.tier) return rank.tier
  if (rank.status === 'no_current_value') return 'unavailable'
  if (rank.status !== 'ok' && rank.status !== 'flat_history') return 'insufficient'
  if (rank.provisional) return 'provisional'
  if (!rank.sessions) return 'all_history'
  return rank.sessions > 252 ? 'extended' : 'standard'
}

/** "Oct 13, 2026" from an ISO date (calendar date, no time zone shift). */
export function fmtLongDate(iso: string | null | undefined) {
  if (!iso) return '—'
  return new Date(`${iso.slice(0, 10)}T00:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' })
}

const TIER_NAMES: Record<CompassRankTier, string> = {
  unavailable: 'No rank', insufficient: 'Insufficient data', provisional: 'Provisional rank', all_history: 'All-history rank',
  standard: 'Standard rank', extended: 'Extended rank'
}

/** Compact maturity label of a rank, from the actual observation count and first usable date, e.g.
 * "Provisional rank · 20 observations · Since Oct 13, 2026", plus a tooltip saying what it means. */
export function rankBadge(rank: CompassRank, standardSessions = 252) {
  const tier = rankTier(rank)
  const n = rank.observations
  const obs = `${n} observation${n === 1 ? '' : 's'}`
  const since = rank.start ? ` · Since ${fmtLongDate(rank.start)}` : ''
  const label = tier === 'insufficient' ? `${TIER_NAMES[tier]} · ${n} of ${rank.required} observations${since}`
    : tier === 'unavailable' ? `${TIER_NAMES[tier]} · no value on ${fmtLongDate(rank.end)}`
    : tier === 'standard' || tier === 'extended' ? `${TIER_NAMES[tier]} · ${rank.sessions} sessions · ${obs}`
    : `${TIER_NAMES[tier]} · ${obs}${since}`
  const title = tier === 'insufficient' ? `No rank: ${n} usable daily values, ${rank.required} needed for ${rank.label}. Missing days are never filled.`
    : tier === 'unavailable' ? 'No usable value on the latest date, so nothing is ranked.'
    : tier === 'provisional' ? `Ranked against only ${obs} since ${fmtLongDate(rank.start)} (${rank.sessionsSpanned} CME sessions, fewer than ${standardSessions}). `
      + 'With a short sample every new day can move the rank a lot, and the sample covers one recent market regime, so it is not a mature comparison with CL\'s historical volatility regimes. '
      + `The standard rank uses a ${standardSessions}-session window.`
    : tier === 'all_history' ? `Ranked against all ${obs} since ${fmtLongDate(rank.start)} (${rank.sessionsSpanned} sessions).`
    : `Ranked within the last ${rank.sessions} CME sessions (${obs}, ${rank.coverage != null ? `${Math.round(rank.coverage * 100)}%` : '—'} of sessions).`
  return { tier, label, title, warn: tier === 'provisional' || tier === 'insufficient' || tier === 'unavailable' }
}

export const RR_HELP = 'Positive RR25 means 25-delta calls have higher implied volatility than equivalent puts. RR25 percentile measures how this difference compares with its own history.'
const RR_EQUAL = 0.05 // vol points: |RR25| below this reads as calls and puts priced about the same

/** Absolute skew from the RR25 sign: "+3.3 vol points — calls currently richer". */
export function rrAbsolute(rr: number | null | undefined) {
  if (rr == null || !Number.isFinite(rr)) return null
  const side = Math.abs(rr) < RR_EQUAL ? 'calls and puts priced about the same' : rr > 0 ? 'calls currently richer' : 'puts currently richer'
  return `${signed(rr, 1)} vol points — ${side}`
}

/** Relative skew from the RR25 percentile, worded against the actual RR25 sign so a low percentile with a
 * positive RR25 reads "less call-rich than usual", never "put-skewed". */
export function rrRelative(rr: number | null | undefined, percentile: number | null | undefined) {
  if (percentile == null || !Number.isFinite(percentile)) return null
  const pct = ordinal(percentile)
  if (percentile >= 45 && percentile <= 55) return `${pct} — close to its usual level`
  const higher = percentile > 55
  if (rr == null || !Number.isFinite(rr) || Math.abs(rr) < RR_EQUAL) return `${pct} — relatively more ${higher ? 'call' : 'put'}-skewed than usual`
  if (rr > 0) return `${pct} — ${higher ? 'more' : 'less'} call-rich than usual`
  return `${pct} — ${higher ? 'less' : 'more'} put-rich than usual`
}

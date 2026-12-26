// Options Flow -> Portfolio view helpers: labels and formatting only. Every Greek, normalization and
// total comes from /api/options/portfolio (options/portfolio.py); nothing is recalculated here.
import type { PortfolioPosition, PortfolioQuality, PortfolioSource } from '../types/optionsPortfolio'

export const SOURCE_LABELS: Record<PortfolioSource, string> = { latest: 'Latest Sync', live: 'Live' }

/** "16:02" for today, "Oct 12 16:02" otherwise (viewer's local time). */
export function shortTime(iso: string | null | undefined, now: Date = new Date()) {
  if (!iso) return '—'
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return '—'
  const time = at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
  return at.toDateString() === now.toDateString() ? time : `${at.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}`
}

/** Source column: LIVE · 16:02 / SNAPSHOT · 14:32 / NO DATA / EXPIRED; futures need no Greek data. */
export function sourceBadge(row: PortfolioPosition, now?: Date): { text: string; tone: 'live' | 'snapshot' | 'fallback' | 'none' | 'muted' } {
  if (row.expired) return { text: 'EXPIRED', tone: 'muted' }
  const { data } = row
  if (data.source === 'exact') return {
    text: data.price_from ? `FUT · price ${data.price_from === 'live' ? 'LIVE' : 'SYNC'} ${shortTime(
      data.captured_at,
      now
    )}` : 'FUT · no price',
    tone: 'muted'
  }
  if (data.source === 'live') return { text: `LIVE · ${shortTime(data.captured_at, now)}`, tone: 'live' }
  if (data.source === 'snapshot') return { text: `SNAPSHOT · ${shortTime(data.captured_at, now)}`, tone: data.fallback ? 'fallback' : 'snapshot' }
  return { text: 'NO DATA', tone: 'none' }
}

/** "10/10 latest sync" or "9/10 live · 1 snapshot fallback" (option positions; futures need no Greek data). */
export function qualitySummary(q: PortfolioQuality) {
  if (!q.options) return q.futures ? `${q.futures} futures · no options` : 'No positions'
  const parts = q.source === 'live'
    ? [`${q.live}/${q.options} live`, q.fallback ? `${q.fallback} snapshot fallback` : null]
    : [`${q.snapshot}/${q.options} latest sync`]
  if (q.no_data) parts.push(`${q.no_data} no data`)
  if (q.partial) parts.push(`${q.partial} with incomplete exposure`)
  if (q.expired) parts.push(`${q.expired} expired (excluded)`)
  return parts.filter(Boolean).join(' · ')
}

export function fmtNumber(value: number | null | undefined, digits = 2, signed = true) {
  if (value == null || !Number.isFinite(value)) return '—'
  const clean = Math.abs(value) < 0.5 * 10 ** -digits ? 0 : value
  const text = Math.abs(clean).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  return `${clean < 0 ? '−' : signed && clean > 0 ? '+' : ''}${text}`
}

export function fmtMoney(value: number | null | undefined, digits = 0) {
  if (value == null || !Number.isFinite(value)) return '—'
  const text = fmtNumber(value, digits)
  return text.replace(/^([+−]?)/, '$1$')
}

export function fmtQuantity(value: number) {
  return value > 0 ? `+${value}` : value < 0 ? `−${Math.abs(value)}` : '0'
}

/** Signed integer input: "+2", "-3", "4" -> number; anything else (incl. 0) -> null. */
export function parseQuantity(text: string) {
  const clean = text.trim().replace('−', '-')
  if (!/^[+-]?\d{1,6}$/.test(clean)) return null
  const value = Number(clean)
  return value === 0 ? null : value
}

export function tone(value: number | null | undefined): 'positive' | 'negative' | 'neutral' {
  return value == null || Math.abs(value) < 1e-9 ? 'neutral' : value > 0 ? 'positive' : 'negative'
}

export function isoDay(yyyymmdd: string | null | undefined) {
  return yyyymmdd && /^\d{8}$/.test(yyyymmdd) ? `${yyyymmdd.slice(0, 4)}-${yyyymmdd.slice(4, 6)}-${yyyymmdd.slice(6)}` : yyyymmdd ?? ''
}

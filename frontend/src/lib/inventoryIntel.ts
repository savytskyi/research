import type { BalanceDirection, SeasonalRow, TightnessOutcome } from '../../shared/types/inventoryIntel.ts'
import type { Tone } from './marketPulse.ts'
import { formatOrdinal } from '../../shared/lib/format.ts'

// Presentation helpers for the Inventory Intelligence page. Every statistic comes from /api/inventory-intel.

export const INVENTORY_WINDOWS = [5, 10, 15] as const

export function windowFromSearch(value: string | null): number {
  const n = Number(value)
  return (INVENTORY_WINDOWS as readonly number[]).includes(n) ? n : 5
}

/** ISO date (YYYY-MM-DD) for the point-in-time view, or null for the current view. Future dates are rejected. */
export function asOfFromSearch(value: string | null, today = new Date()): string | null {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value) || Number.isNaN(Date.parse(value))) return null
  return value <= today.toISOString().slice(0, 10) ? value : null
}

const signOf = (x: number, signed: boolean) => x < 0 ? '−' : signed && x > 0 ? '+' : ''

/** kb (thousand barrels) are shown in million barrels; other units as stored. */
export function formatStock(value: number | null | undefined, unit: string, signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (unit === 'kb') return `${signOf(value, signed)}${(abs / 1000).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} mb`
  if (unit === 'million bbl') return `${signOf(value, signed)}${abs.toLocaleString('en-US', { maximumFractionDigits: 0 })} mb`
  if (unit === 'kb/d') return `${signOf(value, signed)}${abs.toLocaleString('en-US', { maximumFractionDigits: 0 })} kb/d`
  if (unit === '%') return `${signOf(value, signed)}${abs.toFixed(1)}${signed ? ' pp' : '%'}`
  return `${signOf(value, signed)}${abs.toLocaleString('en-US', { maximumFractionDigits: 2 })} ${unit}`
}

/** Million-barrel values (WPSR surprise tables). */
export function formatMb(value: number | null | undefined, signed = true) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${signOf(value, signed)}${Math.abs(value).toFixed(2)}`
}

export const ordinal = (p: number | null | undefined) => formatOrdinal(p)

export function signedZ(z: number | null | undefined) {
  if (z == null || !Number.isFinite(z)) return '—'
  const text = Math.abs(z).toFixed(1)
  return `${text === '0.0' ? '' : z > 0 ? '+' : '−'}${text}σ`
}

/** Tightening is the bullish side of the physical balance; colors follow Market Pulse (green/red directional, amber mixed). */
export function directionTone(direction: BalanceDirection | TightnessOutcome): Tone {
  switch (direction) {
    case 'tightening': return 'positive'
    case 'loosening': return 'negative'
    case 'mixed': return 'warning'
    case 'neutral': return 'neutral'
    default: return 'muted'
  }
}

export const OUTCOME_LABEL: Record<TightnessOutcome, string> = {
  tightening: 'Tightening', loosening: 'Loosening', mixed: 'Mixed', neutral: 'Near seasonal norms', unknown: 'Insufficient evidence'
}

/** Range areas take [low, high] pairs; a slot without full history has no band (never a partial one). */
export function chartRows(rows: SeasonalRow[], quantiles: boolean) {
  const pair = (a?: number, b?: number) => a != null && b != null ? [a, b] as [number, number] : null
  return rows.map(row => ({
    ...row,
    range: pair(row.min, row.max),
    outer: quantiles ? pair(row.p10, row.p90) : null,
    inner: quantiles ? pair(row.p25, row.p75) : null
  }))
}

export const SEVERITY_DOT: Record<string, string> = { high: 'bg-negative', medium: 'bg-amber', low: 'bg-slate-500' }

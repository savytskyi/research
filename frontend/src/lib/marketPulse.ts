import type { Catalyst, EvidenceLayer, Implication, PulseFactor, PulseHorizon } from '../../shared/types/marketPulse.ts'

// Presentation helpers for the Market Pulse page. Every statistic and reading comes from /api/market-pulse.

export const HORIZON_OPTIONS: Array<{ value: PulseHorizon; label: string; title: string }> = [
  { value: 'short', label: '1–3 days', title: 'Short term: 1–3 trading days' },
  { value: 'swing', label: '1–6 weeks', title: 'Swing: 1–6 weeks (default)' },
  { value: 'long', label: '3–12 months', title: 'Long term: 3–12 months' }
]

export function horizonFromSearch(value: string | null): PulseHorizon {
  return value === 'short' || value === 'long' ? value : 'swing'
}

export type Tone = 'positive' | 'negative' | 'warning' | 'neutral' | 'muted'

/** Green/red only for directional evidence; amber for conflict, gaps and risk. */
export function implicationTone(value: Implication | PulseFactor['reading']): Tone {
  switch (value) {
    case 'bullish': case 'confirms': return 'positive'
    case 'bearish': case 'contradicts': return 'negative'
    case 'mixed': case 'elevated': case 'unconfirmed': return 'warning'
    case 'unknown': case 'unavailable': case 'unclassified': return 'muted'
    default: return 'neutral'
  }
}

export const TONE_TEXT: Record<Tone, string> = {
  positive: 'text-positive', negative: 'text-negative', warning: 'text-amber', neutral: 'text-slate-300', muted: 'text-muted'
}
export const TONE_CHIP: Record<Tone, string> = {
  positive: 'border-positive/30 bg-positive/10 text-positive',
  negative: 'border-negative/30 bg-negative/10 text-negative',
  warning: 'border-amber/30 bg-amber/10 text-amber',
  neutral: 'border-slate-500/30 bg-slate-500/10 text-slate-300',
  muted: 'border-edge bg-transparent text-muted'
}

export const LAYER_LABEL: Record<EvidenceLayer, string> = { physical: 'Physical', market: 'Market-implied', financial: 'Financial' }

/** "in 2d 4h", "in 3h 05m", "in 12m"; null when no date is known. */
export function countdown(at: string | null, now: number): string | null {
  if (!at) return null
  const ms = Date.parse(at) - now
  if (!Number.isFinite(ms)) return null
  if (ms <= 0) return 'due'
  const minutes = Math.floor(ms / 60_000)
  const days = Math.floor(minutes / 1440), hours = Math.floor((minutes % 1440) / 60), mins = minutes % 60
  if (days >= 1) return `in ${days}d ${hours}h`
  if (hours >= 1) return `in ${hours}h ${String(mins).padStart(2, '0')}m`
  return `in ${mins}m`
}

/** Status line for a catalyst; estimated and rule-based dates are always labelled as such. */
export function catalystWhen(catalyst: Catalyst, now: number) {
  if (catalyst.status === 'overdue') return { text: 'Overdue · not collected', tone: 'warning' as Tone }
  if (catalyst.status === 'awaiting') return { text: 'Due · awaiting collection', tone: 'warning' as Tone }
  if (!catalyst.at) return { text: 'Date unknown', tone: 'muted' as Tone }
  const left = countdown(catalyst.at, now)
  const prefix = catalyst.basis === 'estimated' ? '≈ ' : ''
  return { text: `${prefix}${left ?? ''}`, tone: 'neutral' as Tone }
}

export function catalystDate(catalyst: Catalyst) {
  if (!catalyst.at) return '—'
  const date = new Date(catalyst.at)
  if (catalyst.basis === 'estimated') return `~${date.toISOString().slice(0, 10)}`
  return `${date.toLocaleDateString(
    'en-US',
    {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      timeZone: 'America/New_York'
    }
  )} ${date.toLocaleTimeString(
    'en-US',
    {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: 'America/New_York'
    }
  )} ET`
}

export function signedPercent(value: number | null) {
  if (value == null || !Number.isFinite(value)) return null
  const abs = Math.abs(value)
  return `${value < 0 ? '−' : value > 0 ? '+' : ''}${abs.toFixed(abs >= 10 ? 0 : 1)}%`
}

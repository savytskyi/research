import type { Tone } from './marketPulse.ts'
import type { Check, Group, RatePair, SampleWarning, TestClass, Tier, ValidationGroup } from '../types/signalResearch.ts'

// Presentation helpers for Signal Research. Every number comes from /api/trading-signals research
// endpoints; nothing here computes or re-ranks a result.

export const CLASS_TONE: Record<TestClass, Tone> = { pit: 'neutral', partial: 'neutral', revised: 'warning', insufficient: 'muted' }
export const CLASS_SHORT: Record<TestClass, string> = { pit: 'point in time', partial: 'partial', revised: 'exploratory', insufficient: 'insufficient' }

export const WARNING_LABEL: Record<SampleWarning, string> = {
  none: 'no events', too_few: 'too few to describe', small: 'small sample', adequate: 'adequate sample'
}
export const WARNING_TONE: Record<SampleWarning, Tone> = { none: 'muted', too_few: 'warning', small: 'warning', adequate: 'neutral' }

export const GROUP_LABEL: Record<Group, string> = {
  further_testing: 'Warrants further testing', weak_or_inconsistent: 'Weak or inconsistent evidence', cannot_evaluate: 'Cannot yet be evaluated'
}

// Evidence badges: historical point-in-time, historical exploratory (partial reconstruction or revised data), prospective.
export type EvidenceBadge = Tier | 'prospective'
export const TIER_SHORT: Record<EvidenceBadge, string> = {
  point_in_time: 'point-in-time', exploratory_partial: 'exploratory · partial PIT', exploratory_revised: 'exploratory · revised data',
  insufficient: 'insufficient data', prospective: 'prospective'
}
export const TIER_TONE: Record<EvidenceBadge, Tone> = {
  point_in_time: 'neutral', exploratory_partial: 'warning', exploratory_revised: 'warning', insufficient: 'muted', prospective: 'neutral'
}
export const TIER_HELP: Record<EvidenceBadge, string> = {
  point_in_time: 'Historical, in-sample: every input is a genuine release vintage or an unrevised market close.',
  exploratory_partial: 'Historical, in-sample, exploratory: release timing reconstructed, but values are today\'s vintage or a substitute basis.',
  exploratory_revised: 'Historical, in-sample, exploratory: revised data with unverifiable publication timing.',
  insufficient: 'Not enough usable history.',
  prospective: 'Out-of-sample: live evaluations recorded after the rule was defined.'
}

export const VALIDATION_LABEL: Record<ValidationGroup, string> = {
  further_validation: 'Worth further validation', fragile: 'Fragile', no_evidence: 'No difference from baseline', cannot_evaluate: 'Cannot yet be evaluated'
}
export const VALIDATION_TONE: Record<ValidationGroup, Tone> = {
  further_validation: 'neutral',
  fragile: 'warning',
  no_evidence: 'muted',
  cannot_evaluate: 'muted'
}

/** ✓ passed, ✗ failed, – not applicable (too few clusters for that check). */
export function checkMark(c: Pick<Check, 'passed'> | undefined): string {
  return !c || c.passed == null ? '–' : c.passed ? '✓' : '✗'
}

export function usd(x: number | null | undefined, digits = 2, signed = true): string {
  if (x == null || !Number.isFinite(x)) return '—'
  const sign = x < 0 ? '−' : signed && x > 0 ? '+' : ''
  return `${sign}$${Math.abs(x).toFixed(digits)}`
}

export function qValue(q: number | null | undefined): string {
  return q == null || !Number.isFinite(q) ? '—' : q < 0.001 ? '< 0.001' : q.toFixed(3)
}

const minus = (text: string) => text.replace('-', '−')

export function pct(x: number | null | undefined, digits = 2, signed = true): string {
  if (x == null || !Number.isFinite(x)) return '—'
  return minus(`${signed && x > 0 ? '+' : ''}${x.toFixed(digits)}%`)
}

export function share(x: number | null | undefined): string {
  return x == null || !Number.isFinite(x) ? '—' : `${Math.round(x * 100)}%`
}

export function num(x: number | null | undefined, digits = 1, signed = false): string {
  if (x == null || !Number.isFinite(x)) return '—'
  return minus(`${signed && x > 0 ? '+' : ''}${x.toFixed(digits)}`)
}

export function interval(ci: number[] | null | undefined, format: (x: number) => string): string {
  return ci && ci.length === 2 ? `[${format(ci[0])}, ${format(ci[1])}]` : ''
}

/** True when a 95% interval lies entirely on one side of ``reference``. */
export function excludes(ci: number[] | null | undefined, reference = 0): boolean {
  return !!ci && ci.length === 2 && (ci[0] > reference || ci[1] < reference)
}

export function ratePair(p: RatePair | undefined): string {
  if (!p) return '—'
  return `${share(p.event.rate)} vs ${share(p.baseline.rate)}`
}

/** Bars of two normalized histograms on shared edges, for a small paired-distribution chart. */
export function histogramBars(edges: number[], event: number[], baseline: number[]) {
  const top = Math.max(1e-9, ...event, ...baseline)
  return event.map((e, i) => ({
    low: edges[i],
    high: edges[i + 1],
    event: e,
    baseline: baseline[i] ?? 0,
    eventH: e / top,
    baselineH: (baseline[i] ?? 0) / top
  }))
}

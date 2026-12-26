import {
  measured, number, outcomeScale, reasonLabel, tone, warningLabel, type Comparison, type Effect, type ResearchResult
} from '../../../lib/quantlabResearch.ts'
import { pValue } from '../../../lib/numbers.ts'

const colours = { positive: 'text-positive', negative: 'text-negative', neutral: 'text-foreground' }
export type Scale = { factor: number; unit: string }
export const scaleOf = (result: ResearchResult): Scale => outcomeScale(result.outcome)

export function interval(ci: [number, number] | null | undefined, scale: Scale, digits = 2) {
  return ci ? `${number(ci[0] * scale.factor, digits)} to ${number(ci[1] * scale.factor, digits)}` : '—'
}

/** A difference with its interval. Coloured only when it survives the correction for repeated tests. */
export function EffectValue({ effect, scale }: { effect: Effect | null | undefined; scale: Scale }) {
  if (!effect) return <>—</>
  return <span className={colours[tone(effect)]} title={`95% interval ${interval(effect.ci95, scale, 3)}`}>{number(effect.value * scale.factor, 3, true)}</span>
}

export function PValues({ effect }: { effect: Effect | null | undefined }) {
  return <span title="Adjusted for every comparison in this run, then unadjusted">{pValue(effect?.p_holm)} <span className="text-muted">({pValue(effect?.p)})</span></span>
}

export function Sample({ row }: { row: Comparison }) {
  return <span title="Occurrences with a known outcome, then how many do not overlap">{row.signal.n.toLocaleString('en-US')} <span className="text-muted">/ {row.signal.independent.toLocaleString('en-US')}</span></span>
}

export function Warnings({ codes }: { codes: string[] | undefined }) {
  if (!codes?.length) return null
  return <ul className="space-y-1 text-xs text-amber">{codes.map(code => <li key={code}>{warningLabel(code)}</li>)}</ul>
}

const short: Record<string, string> = {
  insufficient_sample: 'Too few', small_sample: 'Small sample', overlapping: 'Overlapping', below_baseline_rate: 'Below baseline rate', no_outcomes: 'No outcomes',
}
/** The same warnings in a table cell. */
export function Notes({ codes = [] }: { codes?: string[] }) {
  return <span className="text-amber" title={codes.map(warningLabel).join(' ')}>{codes.map(code => short[code] ?? code).join(', ')}</span>
}

export function Missing({ counts }: { counts: Record<string, number> | undefined }) {
  const entries = Object.entries(counts ?? {})
  if (!entries.length) return <>none</>
  return <>{entries.map(([reason, count]) => `${count.toLocaleString('en-US')} ${reasonLabel(reason)}`).join(', ')}</>
}

export { measured }

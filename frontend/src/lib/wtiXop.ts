import type { WtiXopPeriod } from '../types/wtiXop'

/** Signed percent with a true minus sign: +1.2% / −14.7%. */
export const pct = (value: number | null | undefined, digits = 1) =>
  value == null ? '—' : `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(digits)}%`

/** Signed percentage points: −2.0 pp. Rounds to zero without a sign. */
export function pp(value: number | null | undefined, digits = 1) {
  if (value == null) return '—'
  const shown = Number(Math.abs(value).toFixed(digits))
  return `${shown === 0 ? '' : value > 0 ? '+' : '−'}${shown.toFixed(digits)} pp`
}

/** The unadjusted CL1 change differs from the roll-adjusted return only when the front contract changed in the window. */
export function unadjustedNote(period: WtiXopPeriod) {
  const w = period.wti
  if (!w.rolls?.length || w.unadjusted_return_pct == null) return null
  const n = w.rolls.length
  return `CL1 level change ${pct(w.unadjusted_return_pct)} (${w.contract_start} → ${w.contract_end}, ${n} roll${n === 1 ? '' : 's'}): includes the price gap between contracts at each roll, so it is not a holding return.`
}

/** Start dates differ only when one market had no session on the anchor date. */
export function startNote(period: WtiXopPeriod) {
  const w = period.wti.start, x = period.xop.start
  if (!w || !x || w === x) return null
  return `Start sessions differ (WTI ${w}, XOP ${x}): each series starts at its own last session on or before ${period.anchor}.`
}

const STEPS = [0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100]

/** Evenly spaced y ticks (percent) on a round step that cover zero and every plotted value, at most 7 of them. */
export function yTicks(period: WtiXopPeriod): number[] {
  const values = period.points.flatMap(p => [p.wti, p.xop]).filter((v): v is number => v != null)
  const lo = Math.min(0, ...values), hi = Math.max(0, ...values)
  const span = Math.max(hi - lo, 1)
  const step = STEPS.find(s => span / s <= 6) ?? Math.ceil(span / 6 / 100) * 100
  const ticks: number[] = []
  for (let t = Math.floor(lo / step) * step; t <= Math.ceil(hi / step) * step + 1e-9; t += step) ticks.push(Number(t.toFixed(4)))
  return ticks
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** One x tick per calendar month: the first plotted session of each month after the start month. */
export function monthTicks(period: WtiXopPeriod): string[] {
  return period.points.map(p => p.date).filter((d, i, all) => i > 0 && d.slice(0, 7) !== all[i - 1].slice(0, 7))
}

/** "Dec 25" for a month tick, "11-04" for a session tick. */
export const tickLabel = (date: string, monthly: boolean) =>
  monthly ? `${MONTHS[Number(date.slice(5, 7)) - 1]} ${date.slice(2, 4)}` : date.slice(5)

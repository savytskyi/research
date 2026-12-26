import assert from 'node:assert/strict'
import test from 'node:test'
import { monthRange, type MonthSeries } from '../shared/lib/globalTrade.ts'
import { buildRows, NAMED, type ComtradeExport } from '../shared/lib/southAmericaCrude.ts'
import {
  compare, defaultReference, growth, history, momentum, momentumVerdict, narrative, referenceOptions, windows
} from '../src/lib/southAmericaCrudeGrowth.ts'

const series = (values: Record<string, number>): MonthSeries => new Map(Object.entries(values).map(([p, value]) => [p, { value, assessment: 1 }]))
const flat = (start: string, end: string, value: number) => Object.fromEntries(monthRange(start, end).map(p => [p, value]))

/** Seven named exporters at 100·(k+1) kb/d plus Chile at 0, 2024-01..2025-12, with per-test overrides. */
function jodi(overrides: Record<string, Record<string, number | null>> = {}) {
  const out = new Map<string, MonthSeries>()
  const base: Record<string, Record<string, number>> = Object.fromEntries(NAMED.map((c, k) => [c.iso2, flat('2024-01', '2025-12', 100 * (k + 1))]))
  base.CL = flat('2024-01', '2025-12', 0)
  for (const [iso2, values] of Object.entries(overrides)) {
    base[iso2] ??= {}
    for (const [p, v] of Object.entries(values)) {
      if (v == null) delete base[iso2][p]
      else base[iso2][p] = v
    }
  }
  for (const [iso2, values] of Object.entries(base)) out.set(iso2, series(values))
  return out
}
const rowsOf = (overrides: Record<string, Record<string, number | null>> = {}, comtrade = new Map<string, Map<string, ComtradeExport>>()) =>
  buildRows({ jodi: jodi(overrides), comtrade }, '2024-01')
const byIso = (c: NonNullable<ReturnType<typeof compare>>) => Object.fromEntries(c.contributions.map(x => [x.iso2, x.change]))
const sum = (c: NonNullable<ReturnType<typeof compare>>) => c.contributions.reduce((s, x) => s + x.change, 0)

test('windows: MoM, YoY and 3M YoY', () => {
  assert.deepEqual(windows('2025-03', 'MoM'), { current: ['2025-03'], base: ['2025-02'] })
  assert.deepEqual(windows('2025-01', 'MoM'), { current: ['2025-01'], base: ['2024-12'] })
  assert.deepEqual(windows('2025-03', 'YoY'), { current: ['2025-03'], base: ['2024-03'] })
  assert.deepEqual(windows('2025-02', '3M YoY'), { current: ['2024-12', '2025-01', '2025-02'], base: ['2023-12', '2024-01', '2024-02'] })
})

test('MoM and YoY contributions are the month differences; sorted largest positive to largest negative', () => {
  const rows = rowsOf({ BR: { '2025-06': 150, '2025-05': 120, '2024-06': 90 }, VE: { '2025-06': 140 }, GY: { '2025-06': 520, '2024-06': 480 } })
  const mom = compare(rows, '2025-06', 'MoM')!
  // BR 150−120 = +30, VE 140−200 = −60, GY 520−500 = +20, others 0.
  assert.deepEqual(byIso(mom), { BR: 30, GY: 20, CO: 0, EC: 0, AR: 0, PE: 0, OTHERS: 0, VE: -60 })
  assert.deepEqual(mom.contributions.map(x => x.iso2).slice(0, 2), ['BR', 'GY'])
  assert.equal(mom.contributions.at(-1)!.iso2, 'VE')
  assert.equal(mom.total.change, -10)
  const yoy = compare(rows, '2025-06', 'YoY')!
  // BR 150−90 = +60, VE −60, GY 520−480 = +40.
  assert.equal(byIso(yoy).BR, 60)
  assert.equal(byIso(yoy).VE, -60)
  assert.equal(byIso(yoy).GY, 40)
  assert.equal(yoy.total.change, 40)
  assert.equal(yoy.total.change, sum(yoy))
  assert.equal(yoy.namedCompared, 7)
  assert.deepEqual(yoy.excluded, [])
  const br = yoy.contributions.find(x => x.iso2 === 'BR')!
  assert.equal(br.base, 90)
  assert.equal(br.current, 150)
  assert.equal(br.pct, 66.7)
})

test('3M YoY averages three months on each side', () => {
  // Current 2025-04..06 = 130, 160, 190 (mean 160); base 2024-04..06 = 100 (flat) → +60.
  const rows = rowsOf({ BR: { '2025-04': 130, '2025-05': 160, '2025-06': 190 }, CO: { '2024-05': 360 } })
  const c = compare(rows, '2025-06', '3M YoY')!
  assert.equal(byIso(c).BR, 60)
  // CO base mean (300+360+300)/3 = 320, current 300 → −20.
  assert.equal(byIso(c).CO, -20)
  assert.equal(c.total.change, 40)
})

test('a missing month excludes the country (never a zero, never a partial average) and is flagged', () => {
  // VE has not reported 2025-12 (lag); EC has a hole in 2024-12 (gap); GY misses one of the three base months.
  const rows = rowsOf({ VE: { '2025-12': null }, EC: { '2024-12': null }, GY: { '2024-11': null } })
  const yoy = compare(rows, '2025-12', 'YoY')!
  assert.deepEqual(yoy.excluded.map(e => [e.iso2, e.kind, e.missingCurrent, e.missingBase]), [
    ['VE', 'lag', ['2025-12'], []],
    ['EC', 'gap', [], ['2024-12']]
  ])
  assert.ok(!yoy.contributions.some(x => x.iso2 === 'VE' || x.iso2 === 'EC'))
  assert.equal(yoy.namedCompared, 5)
  assert.equal(yoy.total.change, 0, 'missing countries do not read as a decline')
  // Matched totals exclude them on both sides: BR 100 + CO 300 + GY 500 + AR 600 + PE 700 + CL 0.
  assert.equal(yoy.total.base, 2200)
  assert.equal(yoy.total.current, 2200)
  const three = compare(rows, '2025-12', '3M YoY')!
  assert.deepEqual(three.excluded.map(e => e.iso2), ['VE', 'EC', 'GY'])
  assert.deepEqual(three.excluded.find(e => e.iso2 === 'GY')!.missingBase, ['2024-11'])
  assert.ok(narrative(yoy).includes('Venezuela and Ecuador are not included'))
})

test('a placeholder JODI zero is missing, not a collapse to zero', () => {
  const rows = rowsOf({ VE: { '2025-12': 0 } })
  const yoy = compare(rows, '2025-12', 'YoY')!
  assert.ok(yoy.excluded.some(e => e.iso2 === 'VE'))
  assert.equal(yoy.total.change, 0)
})

test('the net change equals the sum of displayed (rounded) contributions', () => {
  const rows = rowsOf({ BR: { '2025-12': 100.4 }, CO: { '2025-12': 300.4 }, EC: { '2025-12': 400.4 }, GY: { '2025-12': 499.6 } })
  const c = compare(rows, '2025-12', 'YoY')!
  // Exact sum is 0.4+0.4+0.4−0.4 = 0.8; displayed contributions 0+0+0−0 → net 0, consistent with the bars.
  assert.equal(c.total.change, sum(c))
  for (const mode of ['MoM', 'YoY', '3M YoY'] as const) {
    for (const ref of monthRange('2025-01', '2025-12')) {
      const x = compare(rowsOf({ BR: { '2025-03': 133.3, '2025-07': 77.7 }, VE: { '2025-05': null } }), ref, mode)!
      assert.equal(x.total.change, sum(x), `${mode} ${ref}`)
    }
  }
})

test('Others is matched member by member', () => {
  // Bolivia reports 2025-12 but not 2024-12: excluded from Others; Chile 0 → 5 counts.
  const rows = rowsOf({ BO: { '2025-12': 40 }, CL: { '2025-12': 5 } })
  const c = compare(rows, '2025-12', 'YoY')!
  const others = c.contributions.find(x => x.iso2 === 'OTHERS')!
  assert.deepEqual(others.members, ['CL'])
  assert.equal(others.change, 5)
  assert.deepEqual(c.othersExcluded, ['BO', 'PY', 'SR', 'UY'])
})

test('a source change between periods is flagged', () => {
  // Colombia: JODI in 2024-12, Comtrade volume in 2025-12 (JODI missing there).
  const comtrade = new Map([['CO', new Map<string, ComtradeExport>([['2025-12', { volume: { value: 9_300_000, unit: 'bbl' }, tonnes: null }]])]])
  const rows = rowsOf({ CO: { '2025-12': null } }, comtrade)
  const co = compare(rows, '2025-12', 'YoY')!.contributions.find(x => x.iso2 === 'CO')!
  assert.equal(co.sourceChange, true)
  assert.deepEqual(co.sources, { current: ['comtrade_volume'], base: ['jodi'] })
  assert.equal(co.change, 0) // 9.3 Mbbl / 31 days = 300 kb/d
})

test('default reference: most named exporters comparable in the newest 12 months, newest on ties', () => {
  // Newest data month 2025-12; VE/EC/GY/AR/PE stop after 2025-09, CO after 2025-10.
  const stop = (from: string) => Object.fromEntries(monthRange(from, '2025-12').map(p => [p, null]))
  const rows = rowsOf({ VE: stop('2025-10'), EC: stop('2025-10'), GY: stop('2025-10'), AR: stop('2025-10'), PE: stop('2025-10'), CO: stop('2025-11') })
  const options = referenceOptions(rows, 'YoY', 12)
  assert.equal(options[0].period, '2025-12')
  assert.equal(options[0].namedCompared, 1)
  assert.equal(options.find(o => o.period === '2025-10')!.namedCompared, 2)
  assert.equal(defaultReference(rows, 'YoY'), '2025-09', 'newest month with all seven')
  const g = growth(rows, 'YoY', '2025-12')!
  assert.deepEqual(g.comparison.excluded.map(e => e.iso2), ['VE', 'CO', 'EC', 'GY', 'AR', 'PE'])
})

test('largest contributors, narrative and acceleration come from the data', () => {
  // YoY: BR +200, GY +100 in 2025-12; VE −150. In 2025-11 the YoY net was +40 (BR only).
  const rows = rowsOf({ BR: { '2025-11': 140, '2025-12': 300 }, GY: { '2025-12': 600 }, VE: { '2025-12': 50 } })
  const g = growth(rows, 'YoY', '2025-12')!
  assert.equal(g.comparison.total.change, 150)
  assert.equal(g.largestPositive!.iso2, 'BR')
  assert.equal(g.largestNegative!.iso2, 'VE')
  assert.equal(g.narrative, 'Brazil and Guyana added export supply, partially offset by lower exports from Venezuela.')
  assert.deepEqual(g.momentum && { prior: g.momentum.prior, current: g.momentum.current, verdict: g.momentum.verdict, ref: g.momentum.priorReference },
    { prior: 40, current: 150, verdict: 'accelerating', ref: '2025-11' })
  // A net decline is described as one.
  const down = growth(rowsOf({ BR: { '2025-12': 20 }, AR: { '2025-12': 630 } }), 'YoY', '2025-12')!
  assert.equal(down.narrative, 'Lower exports from Brazil reduced supply, partially offset by higher exports from Argentina.')
  assert.equal(down.largestPositive!.iso2, 'AR')
  const flatG = growth(rowsOf(), 'YoY', '2025-12')!
  assert.equal(flatG.narrative, 'Matched exports were broadly unchanged (±0 kb/d).')
  assert.equal(flatG.largestPositive, null)
  assert.equal(flatG.largestNegative, null)
})

test('momentum and history stay on the headline country set', () => {
  // GY missing 2025-11: the YoY momentum for 2025-12 drops Guyana and says so; history is blank where GY is missing.
  const rows = rowsOf({ GY: { '2025-11': null, '2025-12': 700 }, BR: { '2025-12': 130, '2025-11': 110 } })
  const head = compare(rows, '2025-12', 'YoY')!
  assert.equal(head.total.change, 230)
  const m = momentum(rows, head)!
  assert.ok(!m.series.includes('GY'))
  assert.equal(m.current, 30)
  assert.equal(m.prior, 10)
  assert.equal(m.verdict, 'accelerating')
  const h = history(rows, head)
  assert.equal(h.length, 12)
  assert.equal(h.find(p => p.reference === '2025-11')!.change, null)
  assert.equal(h.at(-1)!.change, 230)
  assert.equal(h[0].reference, '2025-01')
  // 2024-01 has no 2023 base: 3M YoY / YoY before 2025-01 is not computable at all.
  assert.equal(compare(rows, '2024-06', 'YoY')!.contributions.length, 0)
})

test('momentum verdicts', () => {
  assert.equal(momentumVerdict(120, 50), 'accelerating')
  assert.equal(momentumVerdict(50, 120), 'slowing')
  assert.equal(momentumVerdict(55, 50), 'steady')
  assert.equal(momentumVerdict(-120, -50), 'declines deepening')
  assert.equal(momentumVerdict(-50, -120), 'declines easing')
  assert.equal(momentumVerdict(40, -40), 'turned to growth')
  assert.equal(momentumVerdict(-40, 40), 'turned to decline')
  assert.equal(momentumVerdict(-1, 143), 'slowing', 'an immaterial negative is not a turn')
  assert.equal(momentumVerdict(5, -120), 'accelerating')
})

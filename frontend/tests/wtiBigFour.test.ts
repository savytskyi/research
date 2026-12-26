import assert from 'node:assert/strict'
import { test } from 'node:test'
import { INVENTORY_ENDPOINTS, inventoryParameters } from '../server/research/inventoryIntel.ts'
import { bn, curveSegments, domains, IMPLIED_LABEL, niceDomain, nonPositiveNote, ordinal, otherVariantSign, pct, percentileText, rangeNote, residualAxis, residualSeries, scatterPoints, ticks, usd } from '../src/lib/wtiBigFour.ts'
import type { WtiBigFour, WtiBigFourVariant } from '../shared/types/inventoryIntel.ts'

const point = (month: string, stocks: number, price: number) => ({
  month, price_date: `${month}-28`, price, week_ending: `${month}-21`, released_at: `${month}-26T14:30:00Z`,
  stocks, stocks_kb: stocks * 1e6, lag_days: 7, model: price, residual: 0
})
const variant = (latestStocks: number): WtiBigFourVariant => ({
  id: 'big4_incl_spr', title: 'X', formula: 'A + B', includes_spr: true, available: true,
  model: { a: 5.8, b: -1.2, b_se: 0.1, n: 3, r2: 0.5, r2_log: 0.5, log_residual_sd: 0.2, pct_per_100mb: -11.5, x_min: 1.1, x_max: 1.6,
    outliers: [{ month: '2020-04', price: 18.8, stocks: 1.6, z: -4.3 }], excluded: [] },
  monthly: [point('2020-03', 1.5, 20.5), point('2020-04', 1.6, 18.8), point('2022-06', 1.1, 105.8)],
  latest: { ...point('2026-10', latestStocks, 103.37), in_sample_range: latestStocks >= 1.1 && latestStocks <= 1.6, residual_pct: 0,
    percentile: { value: 66.04, n: 106, lag1_autocorrelation: 0.79, effective_n: 12.3, min_effective_n: 10, meaningful: true, reason: null } },
  curve: [{ stocks: 1.0, price: 100 }, { stocks: 1.6, price: 48 }]
})

test('the endpoint is routed and takes no new parameters', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('wti_big_four'))
  assert.throws(() => inventoryParameters(new URLSearchParams('variant=x')), /Unknown inventory parameter/)
})

test('outliers are flagged on their month and kept on the chart', () => {
  const pts = scatterPoints(variant(1.3))
  assert.equal(pts.length, 3)
  assert.deepEqual(pts.map(p => p.outlier), [false, true, false])
})

test('axis domains cover monthly, latest and curve values in $20 price steps, from zero price', () => {
  const d = domains(variant(1.047))
  assert.deepEqual(d.x, [1.0, 1.6])
  assert.deepEqual(niceDomain([1.047, 1.679611], 0.1), [1.0, 1.7])
  assert.deepEqual(d.y, [0, 120])
  assert.deepEqual(ticks([1.0, 1.3], 0.1), [1, 1.1, 1.2, 1.3])
  assert.deepEqual(niceDomain([-36.98, 50], 20), [-40, 60])
  assert.deepEqual(niceDomain([], 20), [0, 20])
})

test('the latest point outside the fitted range is called an extrapolation', () => {
  assert.equal(rangeNote(variant(1.3)), 'inside the fitted sample range')
  assert.match(rangeNote(variant(1.047))!, /below the sample minimum \(1\.100 bn bbl\).*extrapolation/)
  assert.match(rangeNote(variant(1.7))!, /above the sample maximum/)
  assert.match(rangeNote(variant(1.12))!, /^inside the fitted sample range but near its minimum \(1\.100 bn bbl\)/)
  assert.match(rangeNote(variant(1.58))!, /near its maximum \(1\.600 bn bbl\)/)
})

test('the other SPR definition is named only when its residual has the opposite sign', () => {
  const incl = { ...variant(1.04), latest: { ...variant(1.04).latest!, residual_pct: -6.95 } }
  const ex = { ...variant(0.76), id: 'big4_ex_spr', includes_spr: false, latest: { ...variant(0.76).latest!, residual_pct: 3.88 } }
  const data = { variants: [incl, ex] } as unknown as WtiBigFour
  assert.equal(otherVariantSign(data, incl), 'Excluding SPR the latest residual is +3.9%, the opposite sign: the gap depends on the definition')
  assert.match(otherVariantSign(data, ex)!, /^Including SPR the latest residual is −7\.0%/)
  const same = { variants: [incl, { ...ex, latest: { ...ex.latest, residual_pct: -1 } }] } as unknown as WtiBigFour
  assert.equal(otherVariantSign(same, incl), null)
  const missing = { variants: [incl, { ...ex, available: false, latest: null }] } as unknown as WtiBigFour
  assert.equal(otherVariantSign(missing, incl), null)
})

test('formats prices, stocks and percentages with explicit signs', () => {
  assert.equal(usd(103.37), '$103.37')
  assert.equal(usd(-8.12, true), '−$8.12')
  assert.equal(usd(8.12, true), '+$8.12')
  assert.equal(usd(-36.98), '−$36.98')
  assert.equal(bn(1.047402), '1.047')
  assert.equal(pct(-11.507), '−11.5%')
  assert.equal(usd(null), '—')
})

test('a negative session is reported against the sampled month-end dates', () => {
  const v = variant(1.3)
  const data = (dates: string[]) => ({ price: { non_positive: dates.map(date => ({ date, price: -36.98 })) } }) as unknown as WtiBigFour
  assert.match(nonPositiveNote(data(['2020-04-20']), v), /none is a month-end session/)
  assert.match(nonPositiveNote(data(['2020-04-28']), v), /month-end 2020-04-28 is plotted and left out of the log fit/)
})

test('the curve beyond the fitted stock range is split off as an extrapolation', () => {
  // Latest stocks 1.0 sit below the sample minimum 1.1: the curve from 1.0 to 1.1 is extrapolated, the rest is fitted.
  const { fitted, extrapolated } = curveSegments(variant(1.0))
  const edge = Math.exp(5.8 - 1.2 * 1.1)
  assert.deepEqual(fitted.map(p => p.stocks), [1.1, 1.6])
  assert.equal(fitted[0].price, edge)
  assert.equal(extrapolated.length, 1)
  assert.deepEqual(extrapolated[0].map(p => p.stocks), [1.0, 1.1])
  assert.equal(extrapolated[0].at(-1)!.price, edge)
  // Inside the range there is nothing to split.
  const inside = curveSegments({ ...variant(1.3), curve: [{ stocks: 1.1, price: 80 }, { stocks: 1.6, price: 48 }] })
  assert.deepEqual([inside.fitted.length, inside.extrapolated.length], [2, 0])
})


test('the fitted value is never called fair value', () => {
  assert.equal(IMPLIED_LABEL, 'Historical inventory-implied price')
  assert.doesNotMatch(IMPLIED_LABEL, /fair/i)
})

test('ordinal percentiles', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 11, 12, 13, 21, 22, 66.04, 100, 99.6].map(ordinal),
    ['0th', '1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '22nd', '66th', '100th', '100th'])
})

test('the residual series uses real-time values only and ends with the latest point', () => {
  const v = variant(1.3)
  v.monthly![0] = { ...v.monthly![0], rt_model: null, rt_residual: null, rt_residual_pct: null }  // before the minimum window
  v.monthly![1] = { ...v.monthly![1], model: 1, rt_model: 20, rt_residual: -1.2, rt_residual_pct: -6 }  // in-sample model ignored
  v.monthly![2] = { ...v.monthly![2], rt_model: 100, rt_residual: 5.8, rt_residual_pct: 5.8 }
  v.latest = { ...v.latest!, model: 95.67, residual_pct: 4.15, month: '2026-11', price_date: '2026-11-03' }
  const s = residualSeries(v)
  assert.deepEqual(s.map(p => [p.month, p.pct, p.model, p.latest]),
    [['2020-04', -6, 20, false], ['2022-06', 5.8, 100, false], ['2026-11', 4.15, 95.67, true]])
  // Without any real-time month there is nothing to compare the latest point against.
  const none = variant(1.3)
  assert.deepEqual(residualSeries(none), [])
})

test('the residual axis is symmetric around zero with at most five round ticks', () => {
  const p = (pct: number) => ({ month: 'x', pct, price: 1, model: 1, latest: false, price_date: 'x' })
  assert.deepEqual(residualAxis([p(4), p(-3)]), { domain: [-10, 10], step: 10 })
  assert.deepEqual(residualAxis([p(27.8)]), { domain: [-40, 40], step: 20 })
  assert.deepEqual(residualAxis([p(27.8), p(-62)]), { domain: [-80, 80], step: 40 })
  assert.deepEqual(ticks([-80, 80], 40), [-80, -40, 0, 40, 80])
  assert.deepEqual(residualAxis([]), { domain: [-10, 10], step: 10 })
})

test('the percentile carries its effective sample, or is withheld with the reason', () => {
  const v = { ...variant(1.3), realtime: { min_months: 36, n: 106, start: '2018-01', end: '2026-10', b_min: -2.65, b_max: -0.86 } }
  const shown = percentileText(v)
  assert.equal(shown.value, '66th')
  assert.match(shown.note, /of 106 real-time monthly residuals since 2018-01; only ~12 independent \(ρ 0\.79\), so a coarse rank/)
  const withheld = percentileText({
    ...v,
    latest: {
      ...v.latest!,
      percentile: {
        value: null,
        n: 40,
        lag1_autocorrelation: 0.95,
        effective_n: 1,
        meaningful: false,
    reason: 'about 1 effectively independent months, fewer than 10'
      }
    }
  })
  assert.equal(withheld.value, 'not shown')
  assert.match(withheld.note, /fewer than 10/)
  assert.equal(percentileText({ ...v, latest: null }).value, '—')
})

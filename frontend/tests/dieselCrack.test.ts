import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadPricing } from '../server/markets/pricing.ts'
import { crackValue, historyRows, levelSentence, pickVariant, seasonalRows, timingBadge, toUsdPerBarrel, ordinal, signed } from '../src/lib/dieselCrack.ts'
import type { DieselCrackSummary, DieselCrackVariant } from '../src/types/pricing.ts'

test('unit conversion: gallons to barrels, barrels unchanged, other units rejected', () => {
  assert.equal(toUsdPerBarrel(2.5, 'USD/gallon'), 105)
  assert.equal(toUsdPerBarrel(81.50, 'USD/barrel'), 81.50)
  assert.throws(() => toUsdPerBarrel(800, 'USD/tonne'), /Unsupported/)
  assert.ok(Math.abs(crackValue(3.425, 81.50) - 62.35) < 1e-9)
  assert.ok(Math.abs(crackValue(1, -37.63) - 79.63) < 1e-9)
})

test('timing badges flag differently timed and mixed-month definitions', () => {
  assert.equal(timingBadge({ timing: 'differently_timed' }).caution, true)
  assert.equal(timingBadge({ timing: 'mixed_months_futures' }).caution, true)
  assert.equal(timingBadge({ timing: 'same_month_futures' }).caution, false)
})

test('history rows hide leg prices where the crack is missing; seasonal rows carry the band', () => {
  const rows = historyRows([{ date: '2026-11-03', value: null, reason: 'Missing contract price' }, { date: '2026-11-04', value: 80, product: 175, crude: 95 }])
  assert.deepEqual(rows[0], { date: '2026-11-03', value: null, diesel: null, crude: null })
  assert.deepEqual(rows[1], { date: '2026-11-04', value: 80, diesel: 175, crude: 95 })
  const season = seasonalRows({ reason: null, years: [2021], rows: [
    { week: 1, min: 10, max: 30, median: 20, mean: 20, years: 5, current: 25, previous: null },
    { week: 2, min: null, max: null, median: null, mean: null, years: 2, current: null, previous: 12 }] })
  assert.deepEqual(season[0].range, [10, 30])
  assert.equal(season[0].date, 'W01')
  assert.equal(season[1].range, null)
})

test('level sentence states multiples of the 5Y and 2015–19 medians, or why they are missing', () => {
  const leg = { code: 'X', deliveryMonth: null, price: 1, unit: 'USD/barrel', priceBbl: 1, observed: '2026-11-11' }
  const summary: DieselCrackSummary = { latest: { date: '2026-11-11', value: 84.43, product: leg, crude: leg, roll: false }, sampleCount5y: 1250,
    median5y: 32.71, percentile5y: 92.04, ratioToMedian5y: 2.58, normalMedian: 15.96, normalWindow: ['2015-01-01', '2019-12-31'], ratioToNormal: 5.29 }
  assert.equal(levelSentence(summary), '$84.43/bbl on 2026-11-11 · 2.6× the trailing 5Y median ($32.71), 92nd percentile · 5.3× the 2015–2019 median ($15.96).')
  assert.match(levelSentence({ latest: summary.latest, sampleCount5y: 8, reason5y: '8 observations in the trailing 5 years; 252 required' }), /252 required/)
  assert.equal(ordinal(11.4), '11th')
  assert.equal(ordinal(23), '23rd')
  assert.equal(signed(-0.001), '0.00')
  assert.equal(signed(1.5), '+1.50')
})

test('variant pick prefers the request, then the primary with data', () => {
  const v = (id: string, latestDate: string | null) => ({ id, latestDate }) as DieselCrackVariant
  const variants = [v('spot_brent', null), v('fut_brent_month', '2026-11-12')]
  assert.equal(pickVariant(variants, 'fut_brent_month', 'spot_brent').id, 'fut_brent_month')
  assert.equal(pickVariant(variants, null, 'spot_brent').id, 'fut_brent_month')
  assert.equal(pickVariant([v('spot_brent', '2026-11-11'), ...variants.slice(1)], 'bogus', 'spot_brent').id, 'spot_brent')
})

test('pricing API serves the diesel crack curve with per-variant freshness re-judged', async () => {
  const root = await mkdtemp(join(tmpdir(), 'pricing-'))
  try {
    const directory = join(root, 'data/derived/pricing')
    await mkdir(directory, { recursive: true })
    const payload = { id: 'diesel_crack', variants: [
      { id: 'spot_brent', status: 'current', latestDate: '2000-01-03' },
      { id: 'fut_brent_month', status: 'unavailable', latestDate: null }] }
    const content = JSON.stringify(payload)
    const sha256 = createHash('sha256').update(content).digest('hex')
    const entry = { file: `diesel_crack-${sha256}.json`, sha256 }
    await writeFile(join(directory, entry.file), content)
    await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [], curves: { diesel_crack: entry } }))
    const served = await loadPricing(root, null, 'diesel_crack') as typeof payload
    assert.equal(served.variants[0].status, 'stale')
    assert.equal(served.variants[1].status, 'unavailable')
  } finally { await rm(root, { recursive: true, force: true }) }
})

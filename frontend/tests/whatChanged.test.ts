import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  changeSurprise, dailyMoves, loadWhatChanged, magnitudePercentile, scoreFromZ, tierFor
} from '../server/research/whatChanged.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

test('scores are comparable across statistics and map to fixed tiers', () => {
  assert.ok(Math.abs(scoreFromZ(1.96) - 95) < 0.1)
  assert.equal(scoreFromZ(-2), scoreFromZ(2))
  assert.equal(tierFor(scoreFromZ(2.1)), 'high')
  assert.equal(tierFor(scoreFromZ(1.5)), 'medium')
  assert.equal(tierFor(scoreFromZ(0.9)), 'low')
  assert.equal(tierFor(scoreFromZ(0.5)), null)
  assert.equal(tierFor(null), null)
})

test('change percentiles rank magnitudes with half-weight ties and a minimum sample', () => {
  assert.equal(magnitudePercentile(2, [1, -1, 2, -3], 4), 62.5)
  assert.equal(magnitudePercentile(2, [1, 2, NaN, Infinity], 3), null)
  const points = [
    {
      date: '2026-01-01',
      value: 100
    },
    {
      date: '2026-01-02',
      value: 110
    },
    {
      date: '2026-01-12',
      value: 121
    },
    {
      date: '2026-01-13',
      value: null
    },
    {
      date: '2026-01-14',
      value: 99
    }
  ]
  // Gaps longer than five days never produce a move; nulls are skipped, not zero.
  assert.deepEqual(dailyMoves(points, { percent: true }).map(v => Math.round(v)), [10, -18])
})

/** `count` weekly points ending on `end`. */
function weeklyTo(end: string, count: number, value: (i: number) => number) {
  return weekly(new Date(Date.parse(end) - (count - 1) * 7 * 86_400_000).toISOString().slice(0, 10), count, value)
}

function weekly(start: string, count: number, value: (i: number, date: string) => number) {
  return Array.from({ length: count }, (_, i) => {
    const date = new Date(Date.parse(start) + i * 7 * 86_400_000).toISOString().slice(0, 10)
    return { date, value: value(i, date) }
  })
}

test('weekly surprise standardizes against same-season changes and refuses gaps', () => {
  // Alternating ±1 weekly changes for six years, then a −10 draw.
  const points = weekly('2020-01-03', 320, i => 100 + (i % 2))
  points.push({ date: '2026-02-20', value: 90 })
  const s = changeSurprise(points, { maxGapDays: 400 })!
  assert.equal(s.change, 90 - points.at(-2)!.value!)
  assert.equal(s.basis, 'seasonal')
  assert.ok(s.z! < -8)
  const gap = changeSurprise([...weekly('2020-01-03', 300, () => 1), { date: '2026-06-01', value: 5 }])!
  assert.equal(gap.z, null)
  assert.equal(gap.change, null)
  assert.match(gap.reason!, /Gap/)
  assert.equal(changeSurprise([{ date: '2026-01-01', value: 1 }])!.change, null)
})

test('a roll skips the rollover move and preserves the next same-contract move', () => {
  const history = [
    { date: '2026-10-19', value: 1 },
    { date: '2026-10-20', value: 10, roll: true },
    { date: '2026-10-21', value: 12 }
  ]
  assert.deepEqual(dailyMoves(history), [2])
})

test('weekly comparisons respect explicit missing reports and invalid dates', () => {
  const result = changeSurprise([
    { date: '2024-02-25', value: 100 },
    { date: '2024-03-01', value: null },
    { date: '2024-03-03', value: 120 },
    { date: '2024-04-31', value: 999 }
  ])!
  assert.equal(result.date, '2024-03-03')
  assert.equal(result.change, null)
  assert.equal(result.reason, 'Previous report has no value')
})

test('daily comparison history ends at the baseline and carries rolls through missing prices', () => {
  const history = [
    { date: '2024-02-28', value: 10 },
    { date: '2024-02-29', value: null, roll: true },
    { date: '2024-03-01', value: 30 },
    { date: '2024-03-04', value: 31 },
    { date: '2024-03-05', value: 50 }
  ]
  assert.deepEqual(dailyMoves(history, { end: '2024-03-04' }), [1])
})

test('weekly surprise uses published changes and respects a published null', () => {
  const values = weekly('2024-01-05', 4, i => [10, 11, 12, 14][i]).map((point, i) => ({
    ...point,
    publishedChange: [null, 1, 2, 3][i],
  }))
  const options = { seasonal: false, minTrailing: 2 }
  const result = changeSurprise(values, options)!
  assert.equal(result.change, 3)
  assert.ok(Math.abs(result.z! - 3 / Math.SQRT2) < 1e-12)
  values[3].publishedChange = null
  assert.equal(changeSurprise(values, options)!.change, null)
})

test('weekly surprise leaves a constant fractional history unscored', () => {
  const points = weekly('2024-01-05', 8, i => i === 7 ? 1 : 0.1)
  const result = changeSurprise(points, { seasonal: false, minTrailing: 2 })!
  assert.equal(result.z, null)
  assert.equal(result.reason, 'No historical variation')
})

test('feed ranks, caps stale items, filters the window and degrades without sources', async () => {
  const root = await mkdtemp(join(tmpdir(), 'what-changed-'))
  try {
    const now = new Date('2026-10-14T12:00:00Z')
    const draw = weeklyTo('2026-10-02', 300, i => 400_000 + (i % 2) * 1000)
    draw.push({ date: '2026-10-09', value: draw.at(-1)!.value - 9000 })
    const old = weeklyTo('2026-08-07', 290, i => 13_000 + (i % 2) * 10)
    old.push({ date: '2026-08-14', value: 12_000 })
    const loaders = {
      eia: async (id: string) => {
        if (id === 'us_commercial_crude_stocks_weekly') return { meta: { unit: 'MBBL', availableDate: '2026-10-14' }, points: draw }
        if (id === 'us_crude_production_weekly') return { meta: { unit: 'MBBL/D', availableDate: '2026-08-19' }, points: old }
        throw new Error('not found')
      },
      cot: async () => { throw new Error('no cot') },
      options: async () => { throw new Error('no options') }
    }
    const latest = await loadWhatChanged(root, loaders, { now })
    const crude = latest.items.find(item => item.id === 'eia/us_commercial_crude_stocks_weekly')!
    assert.equal(crude.significance, 'high')
    assert.equal(crude.basis[0].kind, 'change_zscore')
    assert.match(crude.changeLabel, /^−9\.0 mb · .*σ draw$/)
    assert.equal(crude.unit, 'mb')
    assert.equal(crude.change, -9)
    assert.equal(crude.current, crude.previous as number - 9)
    assert.equal(crude.previousDate, '2026-10-02')
    const production = latest.items.find(item => item.id === 'eia/us_crude_production_weekly')!
    assert.equal(production.stale, true)
    assert.equal(production.significance, 'low')  // a large but stale change never ranks above Low
    assert.equal(latest.items[0].id, crude.id)
    assert.equal(latest.sources.find(s => s.id === 'cot_wti')!.status, 'unavailable')
    assert.equal(latest.sources.find(s => s.id === 'cot_brent')!.status, 'unavailable')
    assert.equal(latest.sources.find(s => s.id === 'contracts')!.status, 'unavailable')
    assert.equal(latest.dimensions.length, 10)
    assert.ok(latest.dimensions.every(d => !d.available))
    const today = await loadWhatChanged(root, loaders, { now, window: 'today' })
    assert.deepEqual(today.items.map(item => item.id), [crude.id])
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('assessment change log and v3 object summaries become plain items and strings', async () => {
  const root = await mkdtemp(join(tmpdir(), 'what-changed-assessment-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    await mkdir(directory, { recursive: true })
    const id = 'c'.repeat(64)
    const saved = {
      assessment_id: id, as_of: '2026-10-14', methodology_version: 'test', previous_assessment_id: 'd'.repeat(64),
      dimensions: { inventories: { direction: 'bullish', confidence: 'low', summary: { current_state: 'conflicting evidence', bullish_observations: [] } } },
      changes: [
        { dimension: 'inventories', before: { direction: 'neutral', confidence: 'low' }, after: { direction: 'bullish', confidence: 'low' } },
        {
          dimension: 'supply',
          input: 'x',
          before: {
            direction: 'neutral',
            eligible: true
          },
          after: {
            direction: 'bearish',
            eligible: true,
            title: 'US crude production'
          }
        },
        { dimension: 'demand', input: 'y', before: { direction: 'neutral' }, after: { direction: 'bullish', eligible: false, title: 'Ineligible input' } }
      ]
    }
    await writeFile(join(directory, `${id}.json`), JSON.stringify(saved))
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id }]))
    const none = async () => {
      throw new Error('none')
    }
    const feed = await loadWhatChanged(root, { eia: none, cot: none, options: none }, { now: new Date('2026-10-14T12:00:00Z') })
    const inventories = feed.dimensions.find(d => d.name === 'inventories')!
    assert.equal(inventories.basis, 'conflicting evidence')
    assert.equal(feed.items.find(i => i.dimension === 'inventories')!.significance, 'high')
    assert.equal(feed.items.find(i => i.title === 'US crude production')!.significance, 'medium')
    assert.equal(feed.items.some(i => i.title === 'Ineligible input'), false)
    assert.equal(feed.dimensions.every(d => typeof d.basis === 'string' || d.basis === null), true)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('COT freshness is reported per leg: a newer ICE Brent report never makes the WTI leg read as current', async () => {
  const root = await mkdtemp(join(tmpdir(), 'what-changed-cot-'))
  try {
    const series = (end: string) => weeklyTo(end, 160, i => 100_000 + (i % 3) * 5000).map(p => ({ date: p.date, managedNet: p.value }))
    const loaders = {
      eia: async () => { throw new Error('none') },
      cot: async (id: 'wti' | 'brent') => ({
        meta: { sourceShort: id === 'wti' ? 'CFTC' : 'ICE' },
        points: series(id === 'wti' ? '2026-11-03' : '2026-11-10')
      }),
      options: async () => { throw new Error('none') }
    }
    const feed = await loadWhatChanged(root, loaders, { now: new Date('2026-11-14T12:00:00Z') })
    assert.equal(feed.sources.some(s => s.id === 'cot'), false, 'no combined entry that takes the newer leg')
    const wti = feed.sources.find(s => s.id === 'cot_wti')!, brent = feed.sources.find(s => s.id === 'cot_brent')!
    assert.equal(wti.latest, '2026-11-03')
    assert.match(wti.label, /WTI \(CFTC\)/)
    assert.equal(brent.latest, '2026-11-10')
    assert.match(brent.label, /Brent \(ICE\)/)
    assert.equal(feed.items.find(i => i.id === 'cot/wti')?.currentDate, '2026-11-03')
    assert.equal(feed.items.find(i => i.id === 'cot/brent')?.currentDate, '2026-11-10')
    assert.match(feed.items.find(i => i.id === 'cot/wti')!.explanation, /^Futures-only report of 2026-11-03/)
    // A combined-report series is never mixed into the futures-only items.
    const mixed = await loadWhatChanged(root, { ...loaders, cot: async (id: 'wti' | 'brent') => ({ ...(await loaders.cot(id)),
      meta: { report: id === 'brent' ? 'futures_options_combined' : 'futures_only' } }) }, { now: new Date('2026-11-14T12:00:00Z') })
    assert.equal(mixed.sources.find(s => s.id === 'cot_brent')!.status, 'unavailable')
    assert.equal(mixed.items.some(i => i.id === 'cot/brent'), false)
    assert.equal(mixed.sources.find(s => s.id === 'cot_wti')!.status, 'ok')
  } finally { await rm(root, { recursive: true, force: true }) }
})

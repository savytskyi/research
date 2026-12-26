import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { loadAsianOil, asianFreshness } from '../server/energy/asianOil.ts'
import { asianChartPoints, asianMeasure } from '../src/lib/asianOil.ts'
import type { AsianPoint, AsianSeries } from '../shared/types/asianOil'

test('Asian freshness ages at request time, including invalid and future periods', () => {
  const series = { stale: false, coverage: { last: '2025-08', latest_reported_period: '2025-07' } } as AsianSeries
  assert.equal(asianFreshness(series, Date.parse('2025-08-01')).stale, false)
  assert.equal(asianFreshness(series, Date.parse('2026-03-01')).stale, true)
  assert.equal(asianFreshness({ ...series, coverage: { ...series.coverage, latest_reported_period: null } }).stale, true)
  assert.equal(asianFreshness(series, Date.parse('2025-07-01')).stale, true)
  assert.equal(asianFreshness({ ...series, coverage: { ...series.coverage, latest_reported_period: '2025-13' } }).stale, true)
})

test('Asian histories enforce geography, checksum, safe object paths and fresh failure status', async () => {
  const root = await mkdtemp(join(tmpdir(), 'asian-oil-'))
  try {
    const base = join(root, 'data/clean/asian_oil/prepared')
    await mkdir(join(base, 'objects'), { recursive: true })
    const identity = {
      id: 'jp',
      country: 'JP',
      source: 'METI',
      product: 'crude',
      metric: 'stocks',
      scope: 'meti:stocks',
      unit: 'm3 oil',
      preparation_failed: false
    }
    const history = JSON.stringify({ ...identity, points: [{ period: '2025-07', value: 10 }] })
    const digest = createHash('sha256').update(history).digest('hex')
    const entry = { ...identity, points: [], history_file: `objects/${digest}.json`, history_sha256: digest }
    await writeFile(join(base, entry.history_file), history)
    const index = {
      schema_version: 1,
      series: [
        entry,
        {
          country: 'IN',
          id: 'in',
          source: 'PPAC'
        }
      ],
      combined_periods: [{ country: 'CN' }],
      sources: { meti: {
          source: 'METI',
          status: 'ok'
        } }
    }
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    assert.equal((await loadAsianOil(root, 'jp')).series.length, 1)
    assert.equal((await loadAsianOil(root, 'JP')).combined_periods.length, 0)
    await mkdir(join(root, 'state'))
    await writeFile(
      join(
        root,
        'state/asian_oil.json'
      ),
      JSON.stringify({
        sources: { meti: {
            source: 'METI',
            status: 'error'
          } },
        publication: { status: 'error' }
      })
    )
    const loaded = await loadAsianOil(root, 'JP', 'jp')
    assert.equal(loaded.series[0].points[0].value, 10)
    assert.equal(loaded.series[0].poll_status, 'error')
    assert.equal(loaded.publication?.status, 'error')
    await writeFile(join(base, 'index.json'), JSON.stringify({ ...index, series: [{ ...entry, preparation_failed: true }] }))
    await writeFile(
      join(
        root,
        'state/asian_oil.json'
      ),
      JSON.stringify({
        sources: { meti: {
            source: 'METI',
            status: 'ok'
          } },
        publication: { status: 'partial' }
      })
    )
    const fallback = await loadAsianOil(root, 'JP', 'jp')
    assert.equal(fallback.series[0].poll_status, 'error')
    assert.equal(fallback.sources.meti.status, 'error')
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await assert.rejects(loadAsianOil(root, 'SG'), /Unsupported/)
    await assert.rejects(loadAsianOil(root, 'IN', 'jp'), /unavailable/)
    entry.preparation_failed = true
    await writeFile(join(root, 'state/asian_oil.json'), JSON.stringify({ sources: { meti: { status: 'ok' } } }))
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    assert.equal((await loadAsianOil(root, 'JP', 'jp')).series[0].poll_status, 'error')
    entry.preparation_failed = false
    entry.country = 'IN'
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await assert.rejects(loadAsianOil(root, 'IN', 'jp'), /identity/)
    entry.country = 'JP'
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await writeFile(join(base, entry.history_file), '{}')
    await assert.rejects(loadAsianOil(root, 'JP', 'jp'), /checksum/)
    entry.history_file = '../../state/asian_oil.json'
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await assert.rejects(loadAsianOil(root, 'JP', 'jp'), /unavailable/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('Asian chart inserts missing calendar months and retains reported zero', () => {
  const points = asianChartPoints([{ period: '2024-12', value: 0 }, { period: '2025-02', value: 2 }] as AsianPoint[])
  assert.deepEqual(points.map(p => p.date), ['2024-12-01', '2025-01-01', '2025-02-01'])
  assert.equal(points[0].value, 0)
  assert.equal(points[1].value, null)
})


test('stock measures cannot persist as unsupported demand or refining chart modes', () => {
  assert.equal(asianMeasure('seasonal_deviation', 'stocks'), 'seasonal_deviation')
  assert.equal(asianMeasure('seasonal_deviation', 'consumption'), 'value')
  assert.equal(asianMeasure('seasonal_deviation', 'throughput'), 'value')
  assert.equal(asianMeasure('seasonal_deviation'), 'value')
  assert.equal(asianMeasure('yoy_pct', 'consumption'), 'yoy_pct')
  assert.equal(asianMeasure('mom_pct', 'utilization'), 'utilization_change_pp')
  assert.equal(asianMeasure('utilization_change_pp', 'consumption'), 'value')
})

test('Asian weekly and annual charts retain native cadence and gaps', () => {
  const weekly = asianChartPoints([{ period: '2026-09-19', value: 0, utilization_change_pp: 2 }, { period: '2026-10-03', value: 20 }] as AsianPoint[], 'weekly')
  assert.deepEqual(weekly.map(p => p.date), ['2026-09-19', '2026-09-26', '2026-10-03'])
  assert.equal(weekly[1].value, null)
  assert.equal(weekly[0].utilization_change_pp, 2)
  const annual = asianChartPoints([{ period: '2023', value: 10 }, { period: '2025', value: 20 }] as AsianPoint[], 'annual')
  assert.deepEqual(annual.map(p => p.date), ['2023-01-01', '2024-01-01', '2025-01-01'])
  assert.equal(annual[1].value, null)
})

test('Asian freshness uses actual weekly and annual period ends', () => {
  const weekly = { frequency: 'weekly', coverage: { latest_reported_period: '2026-10-03', latest_reported_end: '2026-10-03' } } as AsianSeries
  assert.equal(asianFreshness(weekly, Date.parse('2026-10-11')).stale, false)
  assert.equal(asianFreshness(weekly, Date.parse('2026-11-11')).stale, true)
  const annual = { frequency: 'annual', coverage: { latest_reported_period: '2025', latest_reported_end: '2025-12-31' } } as AsianSeries
  assert.equal(asianFreshness(annual, Date.parse('2026-10-11')).stale, false)
  assert.equal(asianFreshness({ ...annual, coverage: { ...annual.coverage, latest_reported_end: '2025-02-30' } }).stale, true)
})

test('disabled providers are excluded even when their old histories remain on disk', async () => {
  const root = await mkdtemp(join(tmpdir(), 'asian-disabled-'))
  try {
    const base = join(root, 'data/clean/asian_oil/prepared')
    await mkdir(base, { recursive: true })
    await writeFile(join(base, 'index.json'), JSON.stringify({ schema_version: 1,
      sources: { paj: { source: 'PAJ', enabled: false }, meti: { source: 'METI', enabled: true } },
      series: [{ id: 'paj', country: 'JP', source: 'PAJ', coverage: {} }, { id: 'meti', country: 'JP', source: 'METI', coverage: {} }], combined_periods: [] }))
    const loaded = await loadAsianOil(root, 'JP')
    assert.deepEqual(loaded.series.map(s => s.id), ['meti'])
    await assert.rejects(loadAsianOil(root, 'JP', 'paj'), /unavailable/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

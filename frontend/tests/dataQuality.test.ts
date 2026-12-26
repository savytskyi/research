import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { aggregationLevel, comparability, delayStatus, normalizedValue, qualityOverview } from '../shared/lib/dataQuality.ts'
import { freshness } from '../shared/lib/energyIntegrity.ts'
import { energyQuality } from '../server/energy/energy.ts'
import type { EnergySeries, SeriesQuality } from '../shared/types/energy.ts'
import { publishEnergy } from './energyFixture.ts'

const now = Date.parse('2026-10-25T12:00:00Z')

function series(overrides: Partial<EnergySeries> = {}): EnergySeries {
  return { id: 'a'.repeat(32), source: 'JODI', source_series_id: 'x', country: 'US', region: 'Americas', commodity: 'oil',
    product: 'crude', metric: 'production', frequency: 'monthly', unit: 'kb/d', title: 'Crude production', scope: 'national',
    origin_country: null, destination_country: null, facility: null, stale_after_days: 120, priority: 100, metadata: {},
    first_date: '2020-01-01', last_period: '2026-10-01', observations: 10,
    summary: { latest_date: '2026-10-01', latest_value: 1, previous_change: null, previous_pct: null, yoy_pct: null,
      yoy_basis: '', seasonal_average: null, seasonal_min: null, seasonal_max: null, seasonal_difference: null, seasonal_years: 0 },
    last_success_at: '2026-10-24T06:05:00Z', last_upstream_success_at: '2026-10-24T06:00:00Z', sync_status: 'ok', warning_counts: {},
    ...overrides }
}
const at = (meta: EnergySeries, time = now) => delayStatus(freshness(meta, time), time)
const latest = (date: string) => ({ ...series().summary!, latest_date: date })

test('reporting lag, late publisher and broken sync are separate states', () => {
  assert.equal(at(series()).status, 'current')
  assert.equal(at(series({ summary: latest('2026-08-01') })).status, 'current')          // JODI lag
  const delayed = at(series({ summary: latest('2026-05-01') }))
  assert.deepEqual([delayed.status, delayed.broken], ['source_delayed', false])
  assert.equal(at(series({ summary: latest('2026-05-01'), last_upstream_success_at: null })).status, 'unverified_delay')
  const failed = at(series({ sync_status: 'error' }))
  assert.deepEqual([failed.status, failed.broken], ['sync_failed', true])
  assert.equal(at(series({ last_upstream_success_at: '2026-09-01T00:00:00Z' })).status, 'sync_stale')
  assert.equal(at(series({ summary: null })).status, 'missing')
  assert.equal(at(series({ summary: latest('2027-01-01') })).status, 'invalid')
  assert.equal(at(series({ metadata: { archival: true }, summary: latest('2020-01-01') })).status, 'archival')
})

test('EIA weekly release calendar: awaiting is not stale', () => {
  const weekly = { source: 'EIA', frequency: 'weekly' as const, stale_after_days: 21, summary: latest('2026-10-16') }
  assert.equal(at(series(weekly)).status, 'current')
  assert.equal(at(series({ ...weekly, last_upstream_success_at: '2026-10-28T15:00:00Z' }), Date.parse('2026-10-28T16:00:00Z')).status, 'awaiting_release')
  assert.equal(at(series({ ...weekly, summary: latest('2026-10-09') })).status, 'source_delayed')
})

test('comparability blocks different concepts and incompatible aggregates', () => {
  assert.equal(comparability(series(), series({ source: 'EIA International' })).status, 'comparable')
  assert.match(comparability(series(), series({ product: 'total_liquids' })).reasons[0], /different concepts/)
  assert.match(comparability(series(), series({ metric: 'exports' })).reasons[0], /Different measures/)
  assert.match(comparability(series({ metric: 'consumption' }), series({ metric: 'product_supplied' })).reasons[0], /demand proxy/)
  const europe = series({ country: null, region: 'Europe' })
  assert.equal(aggregationLevel(europe), 'region')
  assert.equal(aggregationLevel(series({ country: null, region: 'OECD Europe' })), 'analytical_region')
  assert.match(comparability(series(), europe).reasons[0], /aggregation levels/)
  assert.match(comparability(europe, { ...europe, source: 'Eurostat' }).reasons[0], /member countries/)
  assert.match(comparability(series(), series({ frequency: 'annual' })).reasons.join(' '), /no resampling/)
})

test('units convert only through published normalization plans', () => {
  const mbd = series({
    unit: 'mb/d',
    provenance: {
      aggregation_level: 'country',
      original_units: ['mb/d'],
      normalization: {
        target_unit: 'kb/d',
        method: 'scale',
        factor: 1000,
        note: null
      },
      latest_source_updated_at: null,
      first_ingested_at: null,
      latest_ingested_at: null,
      revised_periods: 0,
      vintage_records: 0
    }
  })
  const kbd = series({ provenance: { ...mbd.provenance!, normalization: { target_unit: 'kb/d', method: 'identity', factor: 1, note: null } } })
  assert.deepEqual(comparability(kbd, mbd), { status: 'convertible', reasons: ['Both shown in kb/d: kb/d and mb/d normalized'], unit: 'kb/d' })
  // Without a plan a different unit is never assumed convertible.
  assert.equal(comparability(series(), series({ unit: 'mb/d' })).status, 'not_comparable')
  const volume = { target_unit: 'kb/d', method: 'period_days' as const, factor: 1, note: null }
  assert.equal(normalizedValue(2900, volume, '2024-02-01', 'monthly'), 100)
  assert.equal(normalizedValue(2800, volume, '2025-02-01', 'monthly'), 100)
  assert.equal(normalizedValue(36600, volume, '2024-01-01', 'annual'), 100)
  assert.equal(normalizedValue(null, volume, '2024-01-01', 'annual'), null)
  assert.equal(normalizedValue(2, mbd.provenance!.normalization, '2024-01-01', 'monthly'), 2000)
})

const quality = (status: SeriesQuality['status'], findings: SeriesQuality['findings'] = []): SeriesQuality =>
  ({ status, ruleset: 'r', counts: Object.fromEntries(findings.map(f => [f.code, 1])), stored_warnings: {}, revised_periods: 0, large_revisions: 0, findings })

test('quality overview counts freshness classes, failed syncs, findings and coverage', () => {
  const negative = { code: 'negative_value', severity: 'error' as const, period: '2026-01-01', value: -1, detail: 'stocks cannot be negative' }
  const note = { code: 'large_revision', severity: 'info' as const, period: '2025-01-01', value: 1, detail: 'revised' }
  const catalog = {
    published_at: '2026-10-25T00:00:00Z',
    sync_runs: [
      {
        source: 'EIA',
        dataset: 'w',
        status: 'error',
        detail: 'HTTP 500',
        last_success_at: null
      },
      {
        source: 'JODI',
        dataset: 'm',
        status: 'ok',
        detail: null,
        last_success_at: null
      }
    ],
    series: [
      series({ id: '1', quality: quality('error', [negative, note]) }),
      series({ id: '2', source: 'EIA', sync_status: 'error', quality: quality('ok') }),
      series({ id: '3', summary: latest('2026-05-01'), warning_counts: { missing_periods: 2 } }),
      series({ id: '4', source: 'Empty', summary: null }),
    ].map(s => freshness(s, now))
  }
  const result = qualityOverview(catalog, now)
  assert.equal(result.series, 4)
  assert.deepEqual(result.delay, { current: 1, sync_failed: 1, source_delayed: 1, missing: 1 })
  assert.deepEqual(result.quality, { error: 1, ok: 1, unchecked: 2 })
  assert.deepEqual(result.failed_syncs, [{ source: 'EIA', dataset: 'w', status: 'error', detail: 'HTTP 500' }])
  assert.equal(result.issues_total, 1)                    // informational notes are not problems
  assert.equal(result.issues[0].geography, 'US')
  assert.deepEqual(result.coverage, { missing_series: 1, missing_value_series: 0, missing_period_series: 1, sources_without_data: ['Empty'] })
  assert.equal(result.sources[0].source, 'EIA')            // broken syncs sort first
  assert.equal(result.sources.find(s => s.source === 'JODI')!.delayed, 1)
})

test('retired FRED archives are neither missing data nor failed collection', () => {
  const catalog = {
    published_at: '2026-10-25T00:00:00Z',
    sync_runs: [{ source: 'FRED', dataset: 'vix_daily', status: 'error', detail: 'Collection or validation failed', last_success_at: null }],
    series: [series({ id: 'fred', source: 'FRED' }), series({ id: '3', summary: latest('2026-05-01') })].map(s => freshness(s, now))
  }
  const result = qualityOverview(catalog, now)
  assert.equal(result.series, 1)
  assert.deepEqual(result.failed_syncs, [])
  assert.deepEqual(result.coverage.sources_without_data, [])
  assert.equal(result.sources.some(s => s.source === 'FRED'), false)
})

test('quality API reads the published catalog', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'quality-'))
  try {
    publishEnergy(root, [
      { source: 'JODI', name: 'steady', country: 'US', title: 'Steady', points: [['2025-01', 10], ['2025-02', 10.5], ['2025-03', 10.2]] },
      { source: 'JODI', name: 'empty', country: 'DE', title: 'Empty', points: [['2025-01', null]] }],
      { after: "store.record_failure('JODI', 'fixture', 'HTTP 500'); from backend.markets.energy import generation; generation.publish(store, log=lambda *a: None)" })
    const result = await energyQuality(root)
    assert.equal(result.series, 2)
    assert.equal(Object.values(result.quality).reduce((a, b) => a + b, 0), 2)
    assert.ok(result.published_at)
    assert.deepEqual(result.failed_syncs.map(f => [f.source, f.status]), [['JODI', 'error']])
    assert.equal(result.coverage.missing_series, 1)
  } finally { await rm(root, { recursive: true, force: true }) }
})

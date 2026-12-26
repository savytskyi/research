import assert from 'node:assert/strict'
import { test } from 'node:test'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import { UNAVAILABLE, deviationBars, fmtPct, miniRows, observationLine, tableRow } from '../src/lib/regionalCrude.ts'
import type { RegionalCrude, RegionalObserved, RegionalRegion, RegionalStats } from '../shared/types/inventoryIntel.ts'

const stats = (o: Partial<RegionalStats> = {}): RegionalStats => ({
  period: '2026-07-01', period_label: '2026-07', value: 103.8, change: 8.8, previous_period: '2026-06-01', change_reason: null,
  ytd_change: null, ytd_base: null, ytd_reason: 'no end-2025 observation', average: 102.5, deviation: 1.3, deviation_pct: 1.25,
  minimum: 94.4, maximum: 108.7, seasonal_periods: [], seasonal_reason: null, percentile: 66.7, percentile_basis: 'b', percentile_reason: null,
  level_class: 'near', range_position: 'within',
  trend: { periods: 3, change: 4.5, direction: 'building', norm: -1.2, deviation: 5.7, z: 0.79, vs_normal: 'in_line', reason: null }, ...o
})
const observed = (o: Partial<RegionalObserved> = {}, s: Partial<RegionalStats> = {}): RegionalObserved => ({
  available: true, kind: 'observed', label: 'Commercial crude', scope: 'scope', source: 'Eurostat', source_url: null, unit: 'mb', basis: 'tonnes × 7.32',
  frequency: 'monthly', history_start: '2014-01-01', latest: stats(s),
  freshness: { period_end: '2026-07-31', age_days: 109, published: '2026-11-10', published_kind: 'x', lag_days: 102, stale_after_days: 150, stale: false },
  quality: { status: 'caveat', notes: ['2026-08 lacks RO'] },
  chart: { year: 2026, window: 5, slots_without_full_history: 0, rows: [
    { slot: '2026-01-01', label: 'Jan', week: 1, current: 100, current_period: '2026-01-01', previous_year: 98, n: 5, mean: 99, min: 95, max: 104 },
    { slot: '2026-02-01', label: 'Feb', week: 2, current: null, current_period: null, previous_year: 97, n: 4 }] }, ...o
})
const china: RegionalRegion = {
  id: 'china',
  label: 'China',
  benchmark: 'Asian crude',
  relevance: 'r',
  commercial: {
    available: true,
    kind: 'estimated',
    label: 'Implied stock change (estimate)',
    scope: 's',
    source: 'GACC, NBS, JODI',
    unit: 'mb/d',
    volume_unit: 'mb',
    frequency: 'monthly',
    identity: 'i',
    level: { available: false, reason: 'China publishes no crude stock level' },
    latest: {
      period: '2026-08',
      days: 31,
      residual: -0.70,
      residual_mb: -21.7,
      norm: 1.18,
      deviation: -1.88,
      norm_years: [
        2022,
        2023,
        2024,
        2025
      ],
      norm_reason: null,
      direction: 'implied draw',
      ytd_mb: 70.4,
      ytd_through: '2026-08',
      ytd_norm_mb: 207.2,
      ytd_norm_years: [2022, 2023, 2024, 2025],
      ytd_reason: null
    },
    chart: { year: 2026, window: 5, rows: [], min_years: 4, reference_years: [2021, 2022, 2023, 2024, 2025] },
    freshness: { period_end: '2026-08-31', age_days: 78, published: '2026-10-21', published_kind: 'x', lag_days: 51, stale_after_days: 120, stale: false },
    quality: { status: 'estimated', notes: ['Estimate'] },
    gaps: []
  },
  strategic: { available: false, kind: 'unavailable', label: 'Strategic reserve', reason: 'Not published' }
}
const region = (id: RegionalRegion['id'], label: string, commercial: RegionalRegion['commercial']): RegionalRegion =>
  ({ id, label, benchmark: 'b', relevance: 'r', commercial, strategic: { available: false, label: 's', reason: 'none' } })
const data = (regions: RegionalRegion[], common: RegionalCrude['common']['commercial'] = null) => ({
  title: 't', window: 5, unit: 'mb', unit_label: 'million barrels', barrels_per_kl: 6.28981, eu_barrels_per_tonne: 7.32, regions,
  common: { commercial: common, strategic: null }, oecd: { available: false, label: 'OECD', reason: 'x' }, interpretation: [],
  thresholds: { level_low_pct: 20, level_high_pct: 80, directional_z: 1 }, method: [], not_possible: [], today: '2026-11-17',
  as_of: '2026-11-17', point_in_time: false
}) as RegionalCrude

test('endpoint is routed', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('regional_crude'))
})

test('observed row formats values and shows missing YTD as unavailable with the reason', () => {
  const row = tableRow(region('eu', 'EU-27', observed()), 'commercial')
  assert.equal(row.level.text, '103.8 mb')
  assert.equal(row.change.text, '+8.80 mb')
  assert.equal(row.ytd.text, UNAVAILABLE)
  assert.equal(row.ytd.detail, 'no end-2025 observation')
  assert.equal(row.deviation.detail?.startsWith('+1.3% vs 5-yr avg'), true)
  assert.equal(row.observed.text, '2026-07')
  assert.match(row.observed.detail ?? '', /monthly · published 2026-11-10 \(102 d lag\)/)
  assert.equal(row.quality.text, 'caveat')
})

test('stale observations are flagged', () => {
  const s = observed({ freshness: {
      period_end: '2026-07-31',
      age_days: 200,
      published: null,
      published_kind: null,
      lag_days: null,
      stale_after_days: 150,
      stale: true
    } })
  const row = tableRow(region('eu', 'EU-27', s), 'commercial')
  assert.equal(row.quality.text, 'stale (200 d old)')
  assert.equal(row.observed.tone, 'warn')
  assert.deepEqual(observationLine(data([region('eu', 'EU-27', s)]), 'commercial')[0], { label: 'EU-27', period: '2026-07', stale: true, estimated: false })
})

test('China is an estimate: no level, no percentile, implied change labelled', () => {
  const row = tableRow(china, 'commercial')
  assert.equal(row.kind, 'estimated')
  assert.equal(row.level.text, UNAVAILABLE)
  assert.equal(row.percentile.text, UNAVAILABLE)
  assert.equal(row.change.text, '−0.70 mb/d')
  assert.match(row.deviation.detail ?? '', /not a level/)
  assert.equal(row.quality.text, 'estimated')
  assert.equal(tableRow(china, 'strategic').level.detail, 'Not published')
})

test('deviation bars exclude China and unavailable regions, never sum, and use the common month when asked', () => {
  const us = region('us', 'United States', observed({ frequency: 'weekly' }, { deviation_pct: -4.5, period_label: '2026-11-06', level_class: 'below' }))
  const eu = region('eu', 'EU-27', observed())
  const jp = region('japan', 'Japan', { available: false, kind: 'unavailable', label: 'Commercial crude', reason: 'meti.json not stored' })
  const common = { month: '2026-07', rows: [
    {
        id: 'us',
        label: 'United States',
        available: true as const,
        frequency: 'weekly' as const,
        ...stats({
          deviation_pct: -5.7,
          period_label: 'week ending 2026-07-31',
          level_class: 'below'
        })
      },
    { id: 'eu', label: 'EU-27', available: true as const, frequency: 'monthly' as const, ...stats() }
    ] }
  const d = data([us, eu, jp, china], common)
  const latest = deviationBars(d, 'commercial', 'latest')
  assert.deepEqual(latest.bars.map(b => [b.id, b.pct]), [['us', -4.5], ['eu', 1.25]])
  assert.deepEqual(latest.excluded.map(e => e.label), ['Japan', 'China'])
  assert.match(latest.excluded[1].reason, /no observed stock level/)
  const aligned = deviationBars(d, 'commercial', 'common')
  assert.equal(aligned.month, '2026-07')
  assert.deepEqual(aligned.bars.map(b => [b.id, b.pct, b.period]), [['us', -5.7, 'week ending 2026-07-31'], ['eu', 1.25, '2026-07']])
  assert.equal(deviationBars(d, 'strategic', 'common').bars.length, 0)
})

test('mini chart rows keep gaps and draw no band without full history', () => {
  const rows = miniRows(observed().chart.rows)
  assert.deepEqual(rows[0], { label: 'Jan', current: 100, previous: 98, average: 99, range: [95, 104] })
  assert.deepEqual(rows[1], { label: 'Feb', current: null, previous: 97, average: null, range: null })
})

test('percent formatting uses a true minus sign', () => {
  assert.equal(fmtPct(-4.53), '−4.5%')
  assert.equal(fmtPct(null), '—')
})

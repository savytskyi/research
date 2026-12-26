import { test } from 'node:test'
import assert from 'node:assert/strict'
import { amount, buildDrawColor, cellText, chartPoints, heatCap, percentileText, presetYears, rangeLabel, resolveSelection, slotTicks, slotTitle, sortTableRows, tableColumns, tableRows, weekGroups } from '../src/lib/buildDraw.ts'
import { INVENTORY_ENDPOINTS, inventoryParameters, loadInventoryIntel } from '../server/research/inventoryIntel.ts'
import type { BuildDrawDataset, BuildDrawDescriptor, BuildDrawIndex } from '../src/types/buildDraw.ts'

const desc = (id: string, source: BuildDrawDescriptor['source'], geography: string, group: BuildDrawDescriptor['geography_group'], product: string,
  frequency: BuildDrawDescriptor['frequency'], label = id): BuildDrawDescriptor => ({
  id, source, geography, geography_label: label, geography_group: group, within: null, product, frequency, unit: 'mb', unit_label: 'million barrels',
  label, scope: '', source_url: null, freshness: 'eia_weekly', first: '2000-01-07', last: '2026-11-06', observations: 100
})

const index = {
  datasets: [
    desc('eia_us_crude', 'EIA', 'us', 'region', 'crude', 'weekly', 'United States'),
    desc('eia_cushing_crude', 'EIA', 'cushing', 'us_region', 'crude', 'weekly', 'Cushing'),
    desc('eia_us_propane', 'EIA', 'us', 'region', 'propane', 'weekly', 'United States'),
    desc('eurostat_eu27_crude', 'Eurostat', 'eu27', 'region', 'crude', 'monthly', 'EU-27'),
    desc('jodi_reporting_crude', 'JODI', 'jodi_reporting', 'aggregate', 'crude', 'monthly', 'Reporting countries'),
    desc('jodi_JP_crude', 'JODI', 'jodi:JP', 'country', 'crude', 'monthly', 'Japan'),
    desc('jodi_DE_gasoline', 'JODI', 'jodi:DE', 'country', 'gasoline', 'monthly', 'Germany')
  ],
  products: [
    {
      id: 'crude',
      label: 'Crude',
      definition: ''
    },
    {
      id: 'gasoline',
      label: 'Gasoline',
      definition: ''
    },
    {
      id: 'propane',
      label: 'Propane',
      definition: ''
    }
  ],
  geographies: [],
  windows: ['5Y', '10Y'],
  default_window: '5Y',
  gaps: [],
  jodi_unlisted: [],
  rules: { min_year_share: 0.8, band_percentiles: [10, 90], band_min_years: 8, percentile_min_years: 8, pattern_window: 10, pattern_share: 0.7 },
  as_of: ''
} as unknown as BuildDrawIndex

test('selection: only combinations with a stored dataset; invalid choices fall back', () => {
  const r = resolveSelection(index, { frequency: 'weekly', source: 'all', geography: 'us', product: 'crude', metric: 'change' })
  assert.deepEqual(r.datasets.map(d => d.id), ['eia_us_crude'])
  assert.equal(r.sources.find(s => s.value === 'JODI')!.disabled, true)        // no weekly JODI
  assert.equal(r.products.find(p => p.value === 'gasoline')!.disabled, true)   // no weekly US gasoline in this index
  // Japan is monthly only: asking for it at weekly frequency falls back to All, which lists regions, never countries.
  const w = resolveSelection(index, { frequency: 'weekly', source: 'all', geography: 'jodi:JP', product: 'crude', metric: 'change' })
  assert.equal(w.selection.geography, 'all')
  assert.deepEqual(w.datasets.map(d => d.id), ['eia_us_crude', 'eia_cushing_crude'])
  // Monthly, All: EU-27 and the JODI reporting basket side by side, no individual country, nothing summed.
  const m = resolveSelection(index, { frequency: 'monthly', source: 'all', geography: 'all', product: 'crude', metric: 'level' })
  assert.deepEqual(m.datasets.map(d => d.id), ['eurostat_eu27_crude', 'jodi_reporting_crude'])
  assert.deepEqual(m.geographies.map(g => g.value), ['all', 'eu27', 'jodi_reporting', 'jodi:DE', 'jodi:JP'])  // countries sorted by name
  // A product the geography lacks is replaced by the first available one.
  const g = resolveSelection(index, { frequency: 'monthly', source: 'JODI', geography: 'jodi:DE', product: 'crude', metric: 'change' })
  assert.equal(g.selection.product, 'gasoline')
  assert.deepEqual(g.datasets.map(d => d.id), ['jodi_DE_gasoline'])
})

const n = 53
const arr = (f: (i: number) => number | null) => Array.from({ length: n }, (_, i) => f(i))
const ds = {
  ...desc('eia_us_crude', 'EIA', 'us', 'region', 'crude', 'weekly'),
  notes: [],
  change_unit: 'mb/week',
  slots: n,
  current_year: 2026,
  slot_dates: arr(i => i).map(i => {
    const d = new Date(Date.UTC(
      2001,
      0,
      1 + Number(i) * 7
    ))
    return `${[
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec'
    ][d.getUTCMonth()]} ${d.getUTCDate()}`
  }),
  years: [
    { year: 2025, level: arr(i => 400 + i), change: arr(i => i === 3 || i === 52 ? null : 1), ytd: arr(() => null), coverage: 1, periods: 52 },
    { year: 2026, level: arr(i => i < 45 ? 410 + i : null), change: arr(i => i < 45 ? -2 : null), ytd: arr(() => null), coverage: 0.8, periods: 45 }
  ],
  windows: [
    { key: '5Y', size: 5, first: 2021, last: 2025, years_used: [2021, 2022, 2023, 2024, 2025], years_missing: [], min_years: 4, available: true, reason: null,
      change: { mean: arr(i => i === 52 ? null : 0.5), lo: arr(() => null), hi: arr(() => null), n: arr(() => 5) },
      level: { mean: arr(() => 405), lo: arr(() => null), hi: arr(() => null), n: arr(() => 5) },
      ytd: { mean: arr(() => null), n: arr(() => 5) }, deviation: arr(i => i < 45 ? -2.5 : null), ytd_deviation: arr(i => i < 45 ? -2.5 * (i + 1) : null) },
    { key: '10Y', size: 10, first: 2016, last: 2025, years_used: [], years_missing: [], min_years: 8, available: false, reason: 'not enough years' }
  ],
  latest: { period: '2026-11-06', slot: 45, level: 454, change: -2, ytd: null, change_reason: null, windows: {} },
  pattern: { available: false, declared: false, reason: '', months: [], builds: [], draws: [] },
  table: {
    months: [
      { year: 2025, values: Array(12).fill(4), weeks: Array(12).fill(4), status: Array(12).fill('complete'), total: 48, total_status: 'complete' },
      {
        year: 2026,
        values: [
          -8,
          ...Array(9).fill(-9),
          -3,
          null
        ],
        weeks: [
          ...Array(11).fill(4),
          null
        ],
        status: [
          ...Array(10).fill('complete'),
          'provisional',
          null
        ],
        total: -92,
        total_status: 'provisional'
      }
    ],
    stats: { weekly: {}, monthly: {} }, deviation: { weekly: {}, monthly: {} }, month_basis: ''
  },
  gaps: { count: 0, recent: [], in_windows: 0 },
  freshness: { age_days: 12, stale_after_days: 14, stale: false },
  band_percentiles: [10, 90],
  default_window: '5Y',
  as_of: ''
} as unknown as BuildDrawDataset

test('chart points keep gaps as null, drop an empty week 53 and ignore unavailable windows', () => {
  const points = chartPoints(ds, { metric: 'change', averages: ['5Y', '10Y'], band: '5Y', years: [2025, 2026], window: '5Y' })
  assert.equal(points.length, 52)                         // week 53 has nothing to show
  assert.deepEqual(points[0], { slot: 1, label: 'Jan 1', current: -2, y2025: 1, avg_5Y: 0.5, avg_10Y: null, band: null })
  assert.equal(points[3].y2025, null)                     // a missing change is null, never 0
  assert.equal(points[50].current, null)                  // after the latest week
  assert.equal('y2026' in points[0], false)               // the current year is drawn once, as `current`
  const level = chartPoints(ds, { metric: 'level', averages: ['5Y'], band: null, years: [], window: '5Y' })
  assert.equal(level[0].current, 410)
  assert.equal(level[0].avg_5Y, 405)
  const dev = chartPoints(ds, { metric: 'deviation', averages: [], band: null, years: [], window: '5Y' })
  assert.deepEqual([dev[1].deviation, dev[1].ytd_deviation], [-2.5, -5])
  const dev10 = chartPoints(ds, { metric: 'deviation', averages: [], band: null, years: [], window: '10Y' })
  assert.equal(dev10[1].deviation, null)
})

test('week 53 stays when a series has a value there', () => {
  const with53 = { ...ds, years: [{ ...ds.years[0], change: arr(() => 1) }, ds.years[1]] } as BuildDrawDataset
  assert.equal(chartPoints(with53, { metric: 'change', averages: [], band: null, years: [2025], window: '5Y' }).length, 53)
})

test('axis ticks and slot titles', () => {
  const ticks = slotTicks(ds)
  assert.equal(ticks.length, 12)
  assert.equal(ticks[0], 1)
  assert.equal(ticks[1], 6)                                // slot 5 starts Jan 29, slot 6 on Feb 5
  assert.equal(slotTitle(ds, 1), 'Week 1 · ends Jan 1–7')
  assert.equal(slotTitle(ds, 5), 'Week 5 · ends Jan 29–Feb 4')
  assert.equal(slotTitle({ frequency: 'monthly' }, 3), 'Mar')
})

test('formatting', () => {
  assert.equal(amount(4.657, 'mb'), '+4.66 mb')
  assert.equal(amount(-0.001, 'mb'), '0.00 mb')
  assert.equal(amount(-1234.4, 'kt'), '−1,234 kt')
  assert.equal(amount(414.4, 'mb', false), '414.4 mb')
  assert.equal(amount(null, 'mb'), '—')
  assert.equal(percentileText(80), '80th')
  assert.equal(percentileText(1), '1st')
  assert.equal(percentileText(12), '12th')
  assert.equal(rangeLabel({ start: 12, end: 1, months: 2 }), 'Dec–Jan')
  assert.equal(rangeLabel({ start: 10, end: 10, months: 1 }), 'Oct')
  assert.deepEqual(presetYears(ds, 5), [2025])
})

test('relay: build_draw is an inventory endpoint and takes a dataset id', async () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('build_draw'))
  assert.deepEqual(inventoryParameters(new URLSearchParams('dataset=jodi_JP_crude')), { dataset: 'jodi_JP_crude' })
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { datasets: [] } })
  }
  await loadInventoryIntel('/nonexistent-root', 'build_draw', new URLSearchParams('dataset=eia_us_crude'), run)
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.inventory_intel.api', 'build_draw', '{"dataset":"eia_us_crude"}'])
})

test('heat table rows: current year first, window years, weekly vs monthly cells, missing kept', () => {
  const weekly = tableRows(ds, 'weekly', '5Y')
  assert.deepEqual(weekly.map(r => r.year), [2026, 2025])
  assert.deepEqual(weekly[1].cells[3], { value: null, status: null })        // unreported week: blank, not 0
  assert.equal(weekly[0].cells[0].value, -2)
  assert.deepEqual(weekly[0].total, { value: -92, status: 'provisional' })
  assert.equal(tableColumns('weekly', weekly).length, 52)                    // no week-53 values
  const monthly = tableRows(ds, 'monthly', 'all')
  assert.deepEqual(monthly[0].cells[10], { value: -3, status: 'provisional', weeks: 4 })
  assert.deepEqual(monthly[0].cells[11], { value: null, status: null, weeks: null })
  assert.equal(tableColumns('monthly', monthly).length, 12)
  // Sorting by a column keeps the current year on top and sinks missing values.
  const sorted = sortTableRows(
    [
      ...monthly,
      {
        year: 2024,
        cells: Array(12).fill({
          value: null,
          status: null
        }),
        total: {
          value: null,
          status: null
        }
      }
    ],
    {
      key: 0,
      desc: true
    },
    2026
  )
  assert.deepEqual(sorted.map(r => r.year), [2026, 2025, 2024])
})

test('heat table formatting and colour', () => {
  assert.equal(cellText(4.66, 'mb'), '+4.7')
  assert.equal(cellText(-0.04, 'mb'), '0.0')
  assert.equal(cellText(-1234.4, 'kt'), '−1,234')
  assert.equal(cellText(null, 'mb'), '—')
  assert.equal(heatCap([1, -2, 3, null, -10, 4, 5, 6, 7, 8, 9]), 9)          // 90th percentile of |v|
  assert.equal(buildDrawColor(null, 5), 'transparent')
  assert.match(buildDrawColor(3, 5), /^rgba\(55, 211, 154,/)
  assert.match(buildDrawColor(-3, 5), /^rgba\(255, 107, 107,/)
  assert.equal(buildDrawColor(0.1, 5), 'rgba(139, 152, 168, 0.12)')
  assert.equal(buildDrawColor(50, 5), buildDrawColor(5, 5))                   // saturates at the cap
  const groups = weekGroups(ds, 52)
  assert.equal(groups.length, 12)
  assert.equal(groups.reduce((a, g) => a + g.span, 0), 52)
})

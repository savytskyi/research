import assert from 'node:assert/strict'
import { test } from 'node:test'
import { EU_CRUDE_MEMBERS, INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import {
  TWO_YEARS_AGO_COLOR, currentYear, defaultYears, euRows, euStats, formatMb, gapSummary, pickWindow, windowOptions, yearColor, yearStroke
} from '../src/lib/euCrude.ts'
import { CURRENT_COLOR, PREVIOUS_YEAR_COLOR } from '../src/lib/usInventoryDetail.ts'
import type { EuCrude, EuCrudeScope, EuCrudeWindow } from '../shared/types/inventoryIntel.ts'
import { readFileSync } from 'node:fs'
import { monthLabel } from '../shared/lib/format.ts'

const windowRows = (avg: number | null): EuCrudeWindow['rows'] => Array.from({ length: 12 }, (_, i) => ({
  month: i + 1,
  n: avg == null ? 3 : 5,
  missing_years: avg == null ? [
    2020,
    2025
  ] : [],
  average: avg,
  min: avg == null ? null : avg - 10,
  max: avg == null ? null : avg + 10
}))

const scope: EuCrudeScope = {
  id: 'national_territory', label: 'Total on national territory', short: 'All holders', definition: 'd', stk_flow: 'STKCL_NAT', available: true,
  unit: 'mb', history_start: '2014-01', years: [2021, 2022, 2023, 2024, 2025, 2026], missing_years: [],
  rows: Array.from({ length: 12 }, (_, i) => ({ month: i + 1, label: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][i],
    values: { 2024: 420 + i, 2025: 410 + i, ...(i < 7 ? { 2026: 400 + i } : {}) } })),
  windows: {
    5: { window: 5, reference_years: [2021, 2022, 2023, 2024, 2025], required_years: 4, rows: windowRows(426.74), available: true,
      latest: { average: 426.74, minimum: 418.36, maximum: 434.25, n_years: 5, missing_years: [], deviation: -9.19, deviation_pct: -2.153,
        range_position: 'below', percentile: 20, percentile_basis: 'b', percentile_n: 15, percentile_reason: null } },
    10: {
      window: 10,
      reference_years: [
        2016,
        2017,
        2018,
        2019,
        2020,
        2021,
        2022,
        2023,
        2024,
        2025
      ],
      required_years: 8,
      rows: windowRows(null),
      available: false,
      reason: 'not enough'
    },
    15: { window: 15, reference_years: [], required_years: 12, rows: windowRows(null), available: false, reason: '11 of the 15 years 2011–2025 … 12 required' }
  },
  pending: [{ period: '2026-08', reported: 26, missing: ['RO'], missing_names: ['Romania'] }],
  gaps: [{ period: '2025-02', reported: 26, missing: ['HU'], missing_names: ['Hungary'] },
    ...Array.from({ length: 12 }, (_, i) => ({ period: `2020-${String(i + 1).padStart(2, '0')}`, reported: 22, missing: ['CY', 'EE'], missing_names: [] }))],
  next_period: '2026-08',
  latest: { period: '2026-07', value: 417.55, value_kt: 57041.7, provisional: [], previous_period: '2026-06', change: 6.93, change_reason: null,
    year_ago_period: '2025-07', year_change: -0.82, year_change_pct: -0.2 },
  members: []
}
const data = { windows: [5, 10, 15], default_window: 5, dataset: 'nrg_stk_oilm', dataset_updated_at: '2026-11-10T23:00:00+0100',
  retrieved_at: '2026-11-11T04:16:10+00:00', scopes: [scope] } as unknown as EuCrude

test('the endpoint is routed and its snapshot list is the configured EU-27', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('eu_crude'))
  const cfg = JSON.parse(readFileSync(new URL('../../config/inventory_intel.json', import.meta.url), 'utf8'))
  assert.deepEqual([...EU_CRUDE_MEMBERS], cfg.eu_crude.members)
})

test('defaults draw the current year, the previous year and the year before', () => {
  assert.equal(currentYear(scope), 2026)
  assert.deepEqual(defaultYears(scope), [2024, 2025, 2026])
  assert.deepEqual(defaultYears({ ...scope, years: [2025, 2026] }), [2025, 2026])
})

test('rows keep months without a complete EU-27 total null, so the current year stops at the latest month', () => {
  const rows = euRows(scope, scope.windows!['5'], [2024, 2025, 2026])
  assert.equal(rows.length, 12)
  assert.equal(rows[6].y2026, 406)
  assert.equal(rows[7].y2026, null)
  assert.equal(rows[11].y2025, 421)
  assert.deepEqual(rows[0].range, [416.74, 436.74])
  assert.equal(rows[0].average, 426.74)
  const short = euRows(scope, scope.windows!['10'], [2026])
  assert.equal(short[0].average, null)
  assert.equal(short[0].range, null)
  assert.deepEqual(short[0].missingYears, [2020, 2025])
})

test('unavailable windows are disabled with their reason, and the pick falls back to an available one', () => {
  const options = windowOptions(data, scope)
  assert.deepEqual(options.map(o => o.available), [true, false, false])
  assert.match(options[2].title, /12 required/)
  assert.equal(pickWindow(data, scope, 15), 5)
  assert.equal(pickWindow(data, scope, 5), 5)
})

test('stats strip: level, change, deviation in mb and percent, percentile, latest observation, source', () => {
  const stats = euStats(data, scope, scope.windows!['5'])
  const by = Object.fromEntries(stats.map(s => [s.label, s]))
  assert.equal(by['Latest level'].value, '417.6 mb')
  assert.match(by['Latest level'].detail!, /Jul 2026/)
  assert.equal(by['Monthly change'].value, '+6.9 mb')
  assert.equal(by['vs 5-yr avg'].value, '−9.2 mb')
  assert.match(by['vs 5-yr avg'].detail!, /^−2\.2% · avg 426\.7 mb \(2021–2025\)/)
  assert.equal(by['Seasonal percentile'].value, '20th')
  assert.equal(by['Latest observation'].value, 'Jul 2026')
  assert.match(by['Latest observation'].detail!, /Aug 2026: 26 of 27 reported \(missing Romania\)/)
  assert.match(by['Source'].detail!, /dataset updated 2026-11-10 · collected 2026-11-11/)
  const none = euStats(
    data,
    {
      ...scope,
      latest: {
        ...scope.latest!,
        change: null,
        change_reason: '2026-06 is not a complete EU-27 month'
      }
    },
    scope.windows!['10']
  )
  assert.equal(none[1].value, '—')
  assert.match(none[1].detail!, /not a complete/)
  assert.equal(none[2].value, '—')
})

test('colours: current green, previous blue, year before orange, older muted', () => {
  assert.equal(yearColor(2026, 2026, 2014), CURRENT_COLOR)
  assert.equal(yearColor(2025, 2026, 2014), PREVIOUS_YEAR_COLOR)
  assert.equal(yearColor(2024, 2026, 2014), TWO_YEARS_AGO_COLOR)
  assert.notEqual(yearColor(2019, 2026, 2014), TWO_YEARS_AGO_COLOR)
  assert.ok(yearStroke(2026, 2026, 2014).width > yearStroke(2019, 2026, 2014).width)
})

test('formatting and gap summary', () => {
  assert.equal(formatMb(-0.04, true), '−0.0')
  assert.equal(formatMb(null), '—')
  assert.equal(monthLabel('2026-02'), 'Feb 2026')
  assert.deepEqual(gapSummary(scope), ['2025: Feb 2025 (missing HU)', '2020: 12 months (missing CY, EE)'])
})

test('a month with no neighbours is isolated (it gets a dot, a line would draw nothing)', async () => {
  const { isolated } = await import('../src/lib/euCrude.ts')
  const rows = [{ y2025: 410 }, { y2025: null }, { y2025: 419 }, { y2025: 413 }]
  assert.equal(isolated(rows, 'y2025', 0), true)
  assert.equal(isolated(rows, 'y2025', 2), false)
  assert.equal(isolated(rows, 'y2025', 1), false)
})

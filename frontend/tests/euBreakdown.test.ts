import assert from 'node:assert/strict'
import { test } from 'node:test'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import { COMPONENT_COLORS, changeRows, componentStats, readingTitle, readings, seasonalRows } from '../src/lib/euBreakdown.ts'
import type { EuBreakdownComponent, EuCrudeBreakdown } from '../shared/types/inventoryIntel.ts'

const rows = Array.from({ length: 12 }, (_, i) => ({
  month: i + 1,
  label: [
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
  ][i],
  values: { 2025: 320 + i, ...(i < 7 ? { 2026: 318 + i } : {}) }
}))
const emergency = {
  id: 'emergency', role: 'emergency', label: 'EU emergency', short: 's', definition: 'd', stk_flow: 'STKCL_EUE_NAT', available: true,
  eurostat_label: 'Closing stock - EU emergency - national territory', questionnaire: 'MOS Table 5b, category EU-a', age_months: 4, stale: false,
  history_start: '2014-01', years: [2024, 2025, 2026], rows,
  windows: { 5: { window: 5, reference_years: [2021, 2022, 2023, 2024, 2025], required_years: 4, available: true,
    rows: Array.from({ length: 12 }, (_, i) => ({ month: i + 1, n: 5, missing_years: [], average: 330, min: 320, max: 340 })),
    latest: { average: 334.9, minimum: 326.5, maximum: 340.5, n_years: 5, missing_years: [], deviation: -10.8, deviation_pct: -3.2,
      range_position: 'below', percentile: 0, percentile_basis: 'b', percentile_n: 15, percentile_reason: null } } },
  pending: [{ period: '2026-08', reported: 26, missing: ['RO'], missing_names: ['Romania'] }], gaps: [],
  latest: { period: '2026-07', value: 324.1, value_kt: 44279, provisional: [], previous_period: '2026-06', change: 0.67, change_reason: null,
    year_ago_period: '2025-07', year_change: -2.4, year_change_pct: -0.7, ytd_period: '2025-12', ytd_change: 8.96, ytd_reason: null },
  members: []
} as unknown as EuBreakdownComponent
const commercial = { ...emergency, id: 'commercial', role: 'commercial', label: 'Commercial', stk_flow: 'STKCL_EUE_NAT_CEO_DIR', questionnaire: 'MOS Table 5c',
  latest: { ...emergency.latest!, ytd_period: null, ytd_change: null, ytd_reason: '2025-12 is not a complete EU-27 month' } } as EuBreakdownComponent
const data = {
  window: 5, dataset_updated_at: '2026-11-10T23:00:00+0100', components: [commercial, emergency],
  changes: [{ period: '2026-07', previous: '2026-06', commercial: 8.8, emergency: 0.7, total: 6.9, non_eu: 0.4, unreconciled: -3.0 }],
  interpretations: [{ available: false, kind: 'ytd', reason: 'no year-to-date reading' },
    { available: true, kind: 'monthly', headline: 'Commercial build; emergency stocks stable', text: 't', caveats: [] }]
} as unknown as EuCrudeBreakdown

test('the breakdown endpoint is routed', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('eu_crude_breakdown'))
})

test('component stats show level, m/m, YTD, seasonal deviation, latest observation and source', () => {
  const s = componentStats(data, emergency)
  assert.deepEqual(s.map(x => x.label), ['Level', 'Month on month', 'Year to date', 'vs 5-yr avg', 'Latest', 'Source'])
  assert.equal(s[0].value, '324.1 mb')
  assert.equal(s[2].value, '+9.0 mb')
  assert.equal(s[2].detail, 'since end Dec 2025')
  assert.equal(s[3].value, '−10.8 mb')
  assert.match(s[3].detail!, /below 2021–2025 range/)
  assert.equal(s[4].value, 'Jul 2026')
  assert.equal(s[4].detail, 'Aug 2026: 26/27 reported')
  assert.equal(s[5].value, 'Eurostat')
  assert.match(s[5].detail!, /^STKCL_EUE_NAT · MOS Table 5b/)
})

test('a missing YTD keeps its reason, and stale data is flagged', () => {
  assert.equal(componentStats(data, commercial)[2].value, '—')
  assert.match(componentStats(data, commercial)[2].detail!, /not a complete/)
  const stale = { ...emergency, stale: true, age_months: 8 } as EuBreakdownComponent
  assert.equal(componentStats(data, stale)[4].detail, 'stale: 8 months old')
  assert.deepEqual(componentStats(data, { ...emergency, available: false, latest: undefined } as EuBreakdownComponent), [])
})

test('seasonal rows draw the current and previous year against the window', () => {
  const s = seasonalRows(data, emergency)
  assert.equal(s.year, 2026)
  assert.deepEqual(s.years, [2025, 2026])
  assert.equal(s.rows[6].y2026, 324)
  assert.equal(s.rows[7].y2026, null)
  assert.equal(s.rows[0].average, 330)
})

test('change rows keep the API periods; readings put the latest month first', () => {
  const r = changeRows(data.changes)
  assert.equal(r[0].label, 'Jul ’26')
  assert.equal(r[0].unreconciled, -3.0)
  assert.deepEqual(readings(data).map(x => x.kind), ['monthly', 'ytd'])
  assert.equal(readingTitle(readings(data)[1]), 'Year to date')
  assert.notEqual(COMPONENT_COLORS.commercial, COMPONENT_COLORS.emergency)
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import { basketText, cellText, compatibility, defaultSelection, displayUnit, formatLevel, memberPosition, positionText, positionTone, summaryLines, tableHead, tableRows, toggleSelection } from '../src/lib/regionalProducts.ts'
import { chartScale, historySelection, legendEntries, withRange } from '../src/lib/usInventoryDetail.ts'
import type { RegionalProductPanel, RegionalProductRegion, RegionalSummaryMember, RegionalWeeklySummary } from '../shared/types/inventoryIntel.ts'

const panel = (over: Partial<RegionalProductPanel> = {}, seasonal: Partial<NonNullable<RegionalProductPanel['seasonal']>> = {}): RegionalProductPanel => ({
  id: 'us_distillate', group: 'regional', title: 'Distillate fuel oil', unit: 'kb', formula: 'WDISTUS1', note: null, includes_spr: false, components: [],
  region: 'us', category: 'diesel_gasoil', category_label: 'Diesel / gasoil', definition: 'EIA WDISTUS1', series_id: 'WDISTUS1', sources: ['eia_weekly'],
  unit_label: 'thousand barrels', frequency: 'weekly', available: true, years: [2021, 2022, 2023, 2024, 2025, 2026],
  average_years: [2021, 2022, 2023, 2024, 2025], reference: { years: [2021, 2022, 2023, 2024, 2025], percentile_basis: 'x', neighbour_weeks: 2 },
  latest: { period: '2026-11-06', released_at: '2026-11-12T15:30:00Z', value: 103300, previous_period: '2026-10-30', change: 4100, average: 112800,
    deviation: -9500, deviation_pct: -8.4, average_reason: null, percentile: 0, percentile_basis: 'same week', percentile_reason: null },
  seasonal: {
    range_low: 106300,
    range_high: 124500,
    distance_to_low: -3000,
    distance_to_high: -21200,
    range_position: 'below',
    range_position_pct: -16.5,
    same_week: [
      {
        year: 2025,
        period: '2025-11-07',
        value: 110900,
        change: -600,
        difference: -7600
      },
      {
        year: 2024,
        period: null,
        value: null,
        change: null,
        difference: null
      }
    ],
    all_years_percentile: 0,
    all_years_n: 20,
    all_years_first: 2006,
    ...seasonal
  },
  ...over
})

const region = (panels: RegionalProductPanel[]): RegionalProductRegion => ({
  id: 'us', name: 'United States', status: 'collected', frequency: 'weekly', unit: 'kb', unit_label: 'thousand barrels', scope: 's',
  source: { publisher: 'EIA', product: 'WPSR', url: 'u', release: 'r', licence: 'l', access: 'a' }, panels
})

test('the endpoint is routed', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('regional_products'))
})

test('levels stay in their own unit: barrels as mb, tonnes as kt, never converted', () => {
  assert.equal(formatLevel(103300, 'kb'), '103.3 mb')
  assert.equal(formatLevel(-3000, 'kb', true), '−3.0 mb')
  assert.equal(formatLevel(4100, 'kb', true), '+4.1 mb')
  assert.equal(formatLevel(1234, 'kt'), '1,234 kt')
  assert.equal(formatLevel(-56, 'kt', true), '−56 kt')
  assert.equal(formatLevel(null, 'kb'), '—')
  assert.equal(displayUnit('kt'), 'thousand metric tonnes')
})

test('compatibility: same category, frequency and unit compare fully', () => {
  assert.deepEqual(compatibility({ category: 'gasoline', frequency: 'weekly', unit: 'kb' }, { category: 'gasoline', frequency: 'weekly', unit: 'kb' }),
    { levels: true, seasonalPosition: true, reasons: [] })
})

test('compatibility: barrels vs tonnes compare by seasonal position only', () => {
  const c = compatibility({ category: 'diesel_gasoil', frequency: 'weekly', unit: 'kb' }, { category: 'diesel_gasoil', frequency: 'weekly', unit: 'kt' })
  assert.equal(c.levels, false)
  assert.equal(c.seasonalPosition, true)
  assert.match(c.reasons[0], /no conversion/)
})

test('compatibility: broad aggregates, other categories and monthly data never compare', () => {
  for (const [a, b] of [['gasoline', 'light_distillates'], ['jet', 'middle_distillates'], ['diesel_gasoil', 'jet']]) {
    const c = compatibility({ category: a, frequency: 'weekly', unit: 'kb' }, { category: b, frequency: 'weekly', unit: 'kb' })
    assert.deepEqual([c.levels, c.seasonalPosition], [false, false], `${a} vs ${b}`)
  }
  const m = compatibility({ category: 'crude', frequency: 'weekly', unit: 'kb' }, { category: 'crude', frequency: 'monthly', unit: 'kb' })
  assert.deepEqual([m.levels, m.seasonalPosition], [false, false])
})

test('regional panels draw the range band and the previous year like the ranged US groups', () => {
  const p = panel()
  assert.equal(withRange(p), true)
  assert.equal(historySelection(p, 'last5').band, true)
})

test('position against the five-year range of the aligned week', () => {
  assert.equal(positionText(panel()), 'below the 5-yr low by 3.0 mb')
  assert.equal(positionTone(panel()), 'low')
  const above = panel({}, { range_position: 'above', distance_to_high: 2500, range_position_pct: 113 })
  assert.equal(positionText(above), 'above the 5-yr high by 2.5 mb')
  assert.equal(positionTone(above), 'high')
  const inside = panel({}, { range_position: 'within', range_position_pct: 42.4 })
  assert.match(positionText(inside), /inside the 5-yr range \(42%/)
  assert.equal(positionText(panel({}, { range_position: null })), 'no five-year range')
})

test('table rows: level, change, range, distances, percentiles and the same week in earlier years', () => {
  assert.deepEqual(tableHead('2021–2025').slice(2, 4), ['2021–2025 low', '2021–2025 high'])
  const [row] = tableRows([panel()])
  assert.deepEqual(row.cells.map(c => c.value), ['103.3 mb', '+4.1 mb', '106.3 mb', '124.5 mb', '−3.0 mb', '−21.2 mb', 'below', '0th', '0th'])
  assert.equal(row.tone, 'low')
  assert.deepEqual(row.sameWeek.map(w => [w.year, w.value]), [[2025, '110.9 mb'], [2024, '—']])
  assert.match(row.sameWeek[0].title, /w\/w that year −0\.6 mb; latest minus 2025: −7\.6 mb/)
  assert.match(row.sameWeek[1].title, /no 2024 week ending aligned/)
})

test('an unavailable panel keeps its reason instead of numbers', () => {
  const [row] = tableRows([panel({ available: false, reason: 'WRESTUS1 is stored in mb, the region reports kb', latest: undefined, seasonal: undefined })])
  assert.equal(row.cells.length, 1)
  assert.match(row.cells[0].value, /Unavailable: WRESTUS1 is stored in mb/)
})

test('side-by-side selection keeps config order and never empties', () => {
  const r = region([panel({ id: 'a' }), panel({ id: 'b', available: false }), panel({ id: 'c' })])
  assert.deepEqual(defaultSelection(r), ['a', 'c'])
  assert.deepEqual(toggleSelection(r, ['c'], 'a'), ['a', 'c'])
  assert.deepEqual(toggleSelection(r, ['a', 'c'], 'a'), ['c'])
  assert.deepEqual(toggleSelection(r, ['c'], 'c'), ['c'])
})

test('comparison cells explain gaps rather than substituting data', () => {
  assert.equal(cellText({ region: 'us', status: 'available', panel: 'us_distillate' }, panel()).value, '0th · below')
  assert.equal(cellText({ region: 'singapore', status: 'not_comparable', reason: 'Singapore reports only Middle distillates' }).value, 'not comparable')
  assert.equal(cellText({ region: 'ara', status: 'not_collected' }).value, 'not collected')
  assert.equal(cellText({ region: 'ara', status: 'not_reported' }).value, 'not reported')
})

const member = (over: Partial<RegionalSummaryMember> = {}): RegionalSummaryMember => ({
  region: 'us', name: 'United States', panel: 'us_distillate', series_id: 'WDISTUS1', unit: 'kb', week_basis: 'Week ending Friday',
  period: '2026-11-06', previous_period: '2026-10-30', released_at: null, level: 103330, change: 4071, change_pct: 4.1,
  year_change: -7579, year_change_pct: -6.8, year_ago_period: '2025-11-07', percentile: 0, percentile_reason: null,
  range_position: 'below', range_position_pct: -16.5, stale: false, age_days: 10, warnings: [], ...over
})

const summary = (members: RegionalSummaryMember[], basket: RegionalWeeklySummary['rows'][number]['basket']): RegionalWeeklySummary => ({
  kind: 'tracked_hub_basket', note: 'never global', week_tolerance_days: 3, collected: ['us', 'china'],
  not_collected: [{ region: 'ara', name: 'ARA' }],
  rows: [{ category: 'diesel_gasoil', label: 'Diesel / gasoil', members, missing: [{ region: 'ara', name: 'ARA', reason: 'licence' }], basket }]
})

test('weekly summary keeps each region in its own unit; bars use the unit-free w/w %', () => {
  const china = member({ region: 'china', name: 'China (survey)', unit: 'kt', level: 11137, change: 386.7, change_pct: 3.6, year_change: -1678.6,
    year_change_pct: -13.1, percentile: null, percentile_reason: 'needs five prior years', range_position: null, range_position_pct: null })
  const [line] = summaryLines(summary([member(), china], { available: false, reasons: ['units differ (kb vs kt); barrels and tonnes are never converted'] }))
  assert.deepEqual(line.members.map(m => [m.level, m.change, m.changePct]), [['103.3 mb', '+4.1 mb', '+4.10%'], ['11,137 kt', '+387 kt', '+3.60%']])
  assert.equal(line.members[0].bar, 1)
  assert.ok(Math.abs(line.members[1].bar! - 3.6 / 4.1) < 1e-9)
  assert.deepEqual(line.members.map(m => m.direction), ['build', 'build'])
  assert.equal(line.members[1].position, 'no 5-yr range')
  assert.equal(line.members[1].positionTitle, 'needs five prior years')
  assert.equal(line.members[0].position, '0th · below')
  assert.equal(line.members[1].yearChange, '−1,679 kt (−13.1%)')
  assert.equal(line.basket, 'No basket total: units differ (kb vs kt); barrels and tonnes are never converted')
  assert.equal(line.basketAvailable, false)
  assert.equal(line.missing, 'ARA')
})

test('a valid basket says it is a tracked-hub basket, not global', () => {
  assert.equal(basketText({
    available: true,
    unit: 'kb',
    regions: [
      'china',
      'us'
    ],
    level: 11600,
    change: 300,
    label: 'Tracked-hub basket of 2 collected regions; not global inventories'
  }),
    'Tracked-hub basket of 2 collected regions; not global inventories: +0.3 mb w/w to 11.6 mb (china + us)')
})

test('draws, missing changes and stale weeks are marked', () => {
  const [line] = summaryLines(summary([member({ change: -2000, change_pct: -2 }), member({ region: 'x', change: null, change_pct: null, stale: true })],
    { available: false, reasons: ['stale: x'] }))
  assert.deepEqual(line.members.map(m => [m.direction, m.bar, m.stale]), [['draw', -1, false], ['unknown', null, true]])
  assert.equal(memberPosition(member({ range_position: 'within', range_position_pct: 42.4, percentile: 55 })).value, '55th · 42% of range')
})

test('thousand-tonne panels keep a kt axis; barrel panels read as million barrels', () => {
  assert.equal(chartScale(panel({ unit: 'kt' })), 1)
  assert.equal(chartScale(panel()), 1000)
})

test('a panel without five prior years says so in the matrix and the legend', () => {
  const short = panel({ latest: { ...panel().latest!, percentile: null, percentile_reason: 'history starts 2023-10-19' } },
    { range_position: null, range_low: null, range_high: null })
  assert.deepEqual(cellText({ region: 'china', status: 'available', panel: 'us_distillate' }, short),
    { value: 'no 5-yr range', title: 'history starts 2023-10-19', tone: 'muted' })
  const rows = [{
    slot: '2026-11-12',
    week: 46,
    label: 'Nov 12',
    values: { 2026: 1 },
    periods: { 2026: '2026-11-12' },
    average: null,
    average_min: null,
    average_max: null,
    edge: false
  }]
  const chart = panel({ rows, years: [2023, 2024, 2025, 2026] })
  const kinds = legendEntries(chart, historySelection(chart, 'last5')).map(e => e.kind)
  assert.ok(kinds.includes('no_reference'))
  assert.ok(!kinds.includes('average') && !kinds.includes('range'))
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import {
  BIG_FOUR_COLORS, CURRENT_COLOR, PREVIOUS_YEAR_COLOR, chartScale, detailRows, formatKb, formatMbFromKb, historicalShade, latestRow, latestStats, monthName,
  monthTicks, totalPetroleumStats, weekAxis, yearColor, withRange, MIDDLE_DISTILLATE_IDS, comparisonRows, latestRange, equalSpanDomains,
  DEFAULT_HISTORY, HISTORY_PRESETS, MANY_YEARS, historySelection, isHistoryPreset, legendEntries, lineStyle, referenceLabel, type HistoryPreset
} from '../src/lib/usInventoryDetail.ts'
import type { UsDetailChart } from '../shared/types/inventoryIntel.ts'

const chart = (group: UsDetailChart['group'], years: number[]): UsDetailChart => ({
  id: 'x', group, title: 'X', unit: 'kb', formula: 'A', note: null, includes_spr: false, components: [], available: true, years,
  average_years: [2021, 2022, 2023, 2024, 2025],
  rows: [
    {
      slot: '2026-01-30',
      week: 5,
      label: 'Jan 30',
      edge: false,
      values: {
        2025: 1000,
        2026: 2000
      },
      periods: {
        2025: '2025-01-31',
        2026: '2026-01-30'
      },
      average: 1500
    },
    { slot: '2026-02-06', week: 6, label: 'Feb 06', edge: false, values: { 2026: 2100 }, periods: { 2026: '2026-02-06' }, average: null },
    { slot: '2026-02-13', week: 7, label: 'Feb 13', edge: false, values: { 2025: 1200 }, periods: { 2025: '2025-02-14' }, average: 1600 },
    { slot: '2027-01-01', week: 53, label: 'year end', edge: true, values: { 2021: 900 }, periods: { 2021: '2021-12-31' }, average: null }
  ]
})

test('the endpoint is routed', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('us_detail'))
})

test('rows keep missing weeks null so lines break, and scale kb to mb', () => {
  const rows = detailRows(chart('seasonal', [2025, 2026]), 1000)
  assert.equal(rows[0].y2025, 1)
  assert.equal(rows[1].y2025, null)
  assert.equal(rows[1].average, null)
  assert.equal(rows[2].y2026, null)
  assert.equal(detailRows(chart('big_four', [2025, 2026]))[0].y2026, 2000)
})

test('the latest-week marker is the current year\'s last observed week, not the end of the axis', () => {
  const rows = detailRows(chart('seasonal', [2025, 2026]))
  assert.equal(latestRow(rows, 2026)?.slot, '2026-02-06')
})

test('month ticks are the first regular week of each month', () => {
  const rows = detailRows(chart('seasonal', [2025, 2026]))
  assert.deepEqual(monthTicks(rows), ['2026-01-30', '2026-02-06'])
  assert.equal(monthName('2026-02-06'), 'Feb')
})

test('current year is dark green; Big Four years by offset; month charts on a muted ramp', () => {
  const big = chart('big_four', [2022, 2023, 2024, 2025, 2026])
  assert.equal(yearColor(big, 2026), CURRENT_COLOR)
  assert.equal(yearColor(big, 2025), BIG_FOUR_COLORS[0])
  assert.equal(yearColor(big, 2022), BIG_FOUR_COLORS[3])
  const month = chart('seasonal', [2010, 2018, 2025, 2026])
  assert.equal(yearColor(month, 2010), '#3a4656')
  assert.equal(yearColor(month, 2025), '#9fb3c8')
  assert.equal(historicalShade(2018, 2010, 2025).length, 7)
})

test('formats thousand and million barrels', () => {
  assert.equal(formatKb(764846), '764,846')
  assert.equal(formatKb(127, true), '+127')
  assert.equal(formatMbFromKb(1212556), '1,212.6')
  assert.equal(formatMbFromKb(-3006, true), '−3.0')
  assert.equal(formatMbFromKb(null), '—')
})

const total = (latest: Partial<NonNullable<UsDetailChart['latest']>> = {}): UsDetailChart => ({
  ...chart('total_petroleum', [2010, 2024, 2025, 2026]), id: 'petroleum_incl_spr', includes_spr: true, formula: 'WTTSTUS1',
  rows: [{ slot: '2026-10-30', week: 44, label: 'Oct 30', edge: false, values: { 2025: 1_500_000, 2026: 1_486_558 },
    periods: { 2025: '2025-10-31', 2026: '2026-10-30' }, average: 1_560_000, average_min: 1_520_000, average_max: 1_610_000 }],
  latest: { period: '2026-10-30', released_at: '2026-11-04T15:30:00Z', value: 1_486_558, previous_period: '2026-10-23', change: -8_581,
    average: 1_560_000, deviation: -73_442, deviation_pct: -4.7, average_reason: null, percentile: 0, percentile_basis: 'b', percentile_reason: null,
    year_ago_period: '2025-10-31', year_ago_value: 1_500_000, year_change: -13_442, year_change_pct: -0.896, year_change_reason: null, ...latest }
})

test('total petroleum: week-of-year axis in million barrels; Big Four stays kb; month charts stay month axis', () => {
  assert.equal(weekAxis(total()), true)
  assert.equal(chartScale(total()), 1000)
  assert.equal(weekAxis(chart('big_four', [2026])), true)
  assert.equal(chartScale(chart('big_four', [2026])), 1)
  assert.equal(weekAxis(chart('seasonal', [2026])), false)
  const [row] = detailRows(total(), chartScale(total()))
  assert.equal(row.y2026, 1486.558)
  assert.deepEqual(row.range, [1520, 1610])
  assert.equal(row.average, 1560)
})

test('total petroleum: five-year range is null when the API has no full five years', () => {
  const c = total()
  c.rows![0].average_min = null
  assert.equal(detailRows(c, 1000)[0].range, null)
  assert.equal(detailRows(chart('seasonal', [2025, 2026]))[0].range, null)  // older payloads without the range
})

test('total petroleum: current green, previous year blue, older years muted', () => {
  const c = total()
  assert.equal(yearColor(c, 2026), CURRENT_COLOR)
  assert.equal(yearColor(c, 2025), PREVIOUS_YEAR_COLOR)
  assert.equal(yearColor(c, 2010), '#3a4656')
  assert.equal(yearColor(c, 2024), '#9fb3c8')
})

test('total petroleum stats: current, weekly, year-on-year and five-year percentile in mb', () => {
  const stats = totalPetroleumStats(total())
  assert.deepEqual(stats.map(s => s.label), ['Current', 'Weekly change', 'Year on year', '5-yr percentile'])
  assert.deepEqual(stats.map(s => s.value), ['1,486.6 mb', '−8.6 mb', '−13.4 mb', '0th'])
  assert.match(stats[0].detail!, /week ending 2026-10-30 · released 04 Nov 2026/)
  assert.equal(stats[2].detail, '−0.9% vs 2025-10-31')
  assert.match(stats[3].detail!, /2021–2025 · −73.4 mb vs avg/)
})

test('total petroleum stats: missing values show a dash and the reason, never zero', () => {
  const stats = totalPetroleumStats(total({ change: null, year_change: null, year_change_pct: null, year_ago_period: null,
    year_change_reason: 'no 2025 week ending within 3 days of 2025-10-30', percentile: null, percentile_reason: '12 same-season observations; 20 required' }))
  assert.deepEqual(stats.map(s => s.value), ['1,486.6 mb', '—', '—', '—'])
  assert.equal(stats[1].detail, 'No observation for the exact prior week')
  assert.equal(stats[2].detail, 'no 2025 week ending within 3 days of 2025-10-30')
  assert.equal(stats[3].detail, '12 same-season observations; 20 required')
  assert.deepEqual(totalPetroleumStats({ ...total(), latest: undefined }), [])
})

const middle = (id: string, kb: number, latest: Partial<NonNullable<UsDetailChart['latest']>> = {}): UsDetailChart => ({
  ...chart('middle_distillates', [2010, 2025, 2026]), id, formula: id === 'jet' ? 'WKJSTUS1' : id === 'distillate' ? 'WDISTUS1' : 'WDISTUS1 + WKJSTUS1',
  rows: [
    {
      slot: '2026-10-23',
      week: 43,
      label: 'Oct 23',
      edge: false,
      values: {
        2025: kb + 500,
        2026: kb + 400
      },
      periods: {
        2025: '2025-10-24',
        2026: '2026-10-23'
      },
      average: kb + 2000,
      average_min: kb - 1000,
      average_max: kb + 9000
    },
    {
      slot: '2026-10-30',
      week: 44,
      label: 'Oct 30',
      edge: false,
      values: {
        2010: kb + 30_000,
        2025: kb,
        2026: kb
      },
      periods: {
        2010: '2010-10-29',
        2025: '2025-10-31',
        2026: '2026-10-30'
      },
      average: kb + 1000,
      average_min: kb - 2000,
      average_max: kb + 8000
    }
  ],
  latest: { period: '2026-10-30', released_at: '2026-11-04T15:30:00Z', value: kb, previous_period: '2026-10-23', change: -435, average: kb + 1000,
    deviation: -1000, deviation_pct: -2.4, average_reason: null, percentile: 64, percentile_basis: 'b', percentile_reason: null,
    year_ago_period: '2025-10-31', year_ago_value: kb - 85, year_change: 85, year_change_pct: 0.2, year_change_reason: null, ...latest }
})

test('middle distillates: month axis in million barrels with the range band and previous year highlighted', () => {
  const c = middle('jet', 41_782)
  assert.equal(weekAxis(c), false)
  assert.equal(chartScale(c), 1000)
  assert.equal(withRange(c), true)
  assert.equal(withRange(chart('seasonal', [2026])), false)
  assert.equal(yearColor(c, 2025), PREVIOUS_YEAR_COLOR)
  assert.deepEqual(detailRows(c, 1000)[1].range, [39.782, 49.782])
  assert.deepEqual([...MIDDLE_DISTILLATE_IDS], ['jet', 'distillate', 'distillate_jet'])
})

test('middle distillates: comparison rows read the latest week, in mb, with the range of that week', () => {
  assert.deepEqual(latestRange(middle('jet', 41_782)), [39_782, 49_782])
  const rows = comparisonRows([
    middle(
      'jet',
      41_782
    ),
    middle(
      'distillate',
      99_259,
      {
        change: -3_565,
        year_change: -12_287,
        year_change_pct: -11.0,
        percentile: 0
      }
    ),
    middle('distillate_jet', 141_041, { change: -4_000, year_change: -12_202, year_change_pct: -8.0, percentile: 0 })
  ])
  assert.deepEqual(rows.map(r => r.label), ['Kerosene-type jet fuel', 'Distillate fuel oil', 'Distillate + jet fuel'])
  assert.deepEqual(rows.map(r => r.level.value), ['41.8', '99.3', '141.0'])
  assert.deepEqual(rows.map(r => r.change.value), ['−0.4', '−3.6', '−4.0'])
  assert.deepEqual(rows.map(r => r.yearChange.value), ['+0.1 (+0.2%)', '−12.3 (−11.0%)', '−12.2 (−8.0%)'])
  assert.deepEqual(rows.map(r => r.percentile.value), ['64th', '0th', '0th'])
  assert.equal(rows[0].range.value, '39.8 – 49.8')
  assert.equal(rows[0].yearChange.title, 'vs 2025-10-31')
})

test('middle distillates: missing values show a dash with the reason', () => {
  const [row] = comparisonRows([middle('jet', 41_782, {
    change: null,
    year_change: null,
    year_change_pct: null,
    year_change_reason: 'no 2025 week ending within 3 days',
    deviation: null,
    deviation_pct: null,
    average_reason: 'needs 5 years',
    percentile: null,
    percentile_reason: 'too few'
  })])
  assert.deepEqual([row.change.value, row.yearChange.value, row.deviation.value, row.percentile.value], ['—', '—', '—', '—'])
  assert.deepEqual([row.yearChange.title, row.deviation.title, row.percentile.title], ['no 2025 week ending within 3 days', 'needs 5 years', 'too few'])
  const noRange = middle('jet', 41_782)
  noRange.rows![1].average_max = null
  assert.equal(comparisonRows([noRange])[0].range.value, '—')
  assert.deepEqual(comparisonRows([{ ...noRange, available: false, latest: undefined }]), [])
})

test('middle distillates: equal scale gives every chart the same y span, containing all its data', () => {
  const ids = ['jet', 'distillate', 'distillate_jet'] as const
  const charts = [middle('jet', 41_782), middle('distillate', 99_259), middle('distillate_jet', 141_041)]
  const axes = equalSpanDomains(Object.fromEntries(charts.map(c => [c.id, detailRows(c, 1000)])))
  const widths = ids.map(id => axes[id].domain[1] - axes[id].domain[0])
  assert.equal(new Set(widths).size, 1)
  for (const c of charts) {
    const [lo, hi] = axes[c.id].domain
    for (const r of detailRows(c, 1000)) {
      for (const v of [
        r.y2026,
        r.y2025,
        r.y2010,
        r.average,
        ...(r.range ?? [])
      ]) if (typeof v === 'number') assert.ok(
        v >= lo && v <= hi,
        `${c.id} ${v} in ${lo}–${hi}`
      )
    }
    assert.ok(axes[c.id].ticks.every(t => t >= lo && t <= hi && t % 10 === 0))
  }
  assert.ok(ids.every(id => axes[id].domain[0] >= 0), 'no axis below zero stocks')
  // A wide shared span (distillate history 95–180 mb) would centre jet's ~41 mb below zero: the axis starts at 0 instead.
  const row = (v: number) => ({ slot: 's', week: 1, label: 'l', edge: false, average: null, range: null, periods: {}, y2026: v }) as const
  const wide = equalSpanDomains({ jet: [row(33), row(50)], distillate: [row(95), row(180)] })
  assert.equal(wide.jet.domain[0], 0)
  assert.equal(wide.jet.domain[1] - wide.jet.domain[0], wide.distillate.domain[1] - wide.distillate.domain[0])
  assert.ok(wide.jet.domain[1] >= 50 && wide.distillate.domain[0] <= 95 && wide.distillate.domain[1] >= 180)
  assert.deepEqual(equalSpanDomains({}), {})
})

// ------------------------------------------------------------------------------------------------ history overlays

/** A chart with stored years `years` (current = last), one row per slot; the week-53 edge row holds 2021-12-31. */
const historyChart = (group: UsDetailChart['group'], years: number[]): UsDetailChart => {
  const values = (base: number) => Object.fromEntries(years.map(y => [y, base + (y - 2000) * 10]))
  const periods = (mmdd: string) => Object.fromEntries(years.map(y => [y, `${y}-${mmdd}`]))
  return {
    id: group, group, title: 'H', unit: 'kb', formula: 'A', note: null, includes_spr: false, components: [], available: true, years,
    average_years: [2021, 2022, 2023, 2024, 2025],
    reference: { years: [2021, 2022, 2023, 2024, 2025], percentile_basis: 'same week +/- 2 weeks in each of the prior 5 years', neighbour_weeks: 2 },
    rows: [
      {
        slot: '2026-01-02',
        week: 1,
        label: 'Jan 02',
        edge: false,
        values: values(1000),
        periods: periods('01-02'),
        average: 1230,
        average_min: 1210,
        average_max: 1250
      },
      {
        slot: '2026-01-09',
        week: 2,
        label: 'Jan 09',
        edge: false,
        values: values(1100),
        periods: periods('01-09'),
        average: 1330,
        average_min: 1310,
        average_max: 1350
      },
      {
        slot: '2027-01-01',
        week: 53,
        label: 'year end',
        edge: true,
        values: {
          2021: 900,
          1992: 500
        },
        periods: {
          2021: '2021-12-31',
          1992: '1992-12-31'
        },
        average: null
      }
    ],
    latest: {
      period: '2026-01-09',
      released_at: null,
      value: 1360,
      previous_period: '2026-01-02',
      change: 100,
      average: 1330,
      deviation: 30,
      deviation_pct: 2.3,
      average_reason: null,
      percentile: 75,
      percentile_basis: 'same week +/- 2 weeks in each of the prior 5 years',
      percentile_reason: null
    }
  }
}
const range = (a: number, b: number) => Array.from({ length: b - a + 1 }, (_, i) => a + i)

test('history presets pick calendar-year windows back from the current year', () => {
  const c = historyChart('seasonal', range(1990, 2026))
  assert.deepEqual(historySelection(c, 'last5').prior, [2021, 2022, 2023, 2024, 2025])
  assert.deepEqual(historySelection(c, 'last10').prior, range(2016, 2025))
  assert.deepEqual(historySelection(c, 'all').prior, range(1990, 2025))
  assert.deepEqual(historySelection(c, 'range').prior, [])
  for (const p of HISTORY_PRESETS.map(p => p.id)) {
    const sel = historySelection(c, p)
    assert.equal(sel.current, 2026)
    assert.equal(sel.shown.at(-1), 2026, 'the current year is always drawn')
    assert.deepEqual(sel.missing, [])
  }
  assert.equal(DEFAULT_HISTORY, 'last5')
  assert.ok(isHistoryPreset('last10') && !isHistoryPreset('last3') && !isHistoryPreset(null))
})

test('a year with no data is reported, never replaced by an older year', () => {
  const c = historyChart('seasonal', range(2010, 2026).filter(y => y !== 2023 && y !== 2018))
  const five = historySelection(c, 'last5')
  assert.deepEqual(five.prior, [2021, 2022, 2024, 2025])
  assert.deepEqual(five.missing, [2023])
  const ten = historySelection(c, 'last10')
  assert.deepEqual(ten.missing, [2018, 2023])
  assert.ok(!ten.prior.includes(2015), 'the window does not slide back to fill the gap')
  assert.deepEqual(historySelection(c, 'all').missing, [2018, 2023])
  // A series younger than the window: the years before its first stored year are reported as missing.
  const young = historyChart('seasonal', [2023, 2024, 2025, 2026])
  assert.deepEqual(historySelection(young, 'last5').prior, [2023, 2024, 2025])
  assert.deepEqual(historySelection(young, 'last5').missing, [2021, 2022])
  assert.deepEqual(historySelection(young, 'all').missing, [])
  const entries = legendEntries(c, five)
  assert.deepEqual(entries.find(e => e.kind === 'missing'), { kind: 'missing', years: [2023] })
})

test('the reference band follows the preset or the group, never the drawn years', () => {
  const seasonal = historyChart('seasonal', range(2000, 2026))
  const total = historyChart('total_petroleum', range(2000, 2026))
  assert.equal(historySelection(seasonal, 'range').band, true)
  assert.equal(historySelection(seasonal, 'last5').band, false)
  assert.equal(historySelection(total, 'last10').band, true)
  for (const p of HISTORY_PRESETS.map(p => p.id)) {
    const entries = legendEntries(total, historySelection(total, p))
    // Average and range always name the fixed reference window, whichever years are drawn.
    assert.deepEqual(entries.find(e => e.kind === 'average'), { kind: 'average', years: [2021, 2022, 2023, 2024, 2025] })
    assert.deepEqual(entries.find(e => e.kind === 'range'), { kind: 'range', years: [2021, 2022, 2023, 2024, 2025] })
  }
  assert.equal(referenceLabel(total), '2021–2025')
})

test('percentile, average and range come from the payload, identical under every preset', () => {
  const c = historyChart('total_petroleum', range(1990, 2026))
  const before = JSON.stringify(c)
  const stats = totalPetroleumStats(c)
  const rows = detailRows(c, 1000)
  for (const p of HISTORY_PRESETS.map(p => p.id) as HistoryPreset[]) {
    historySelection(c, p)
    legendEntries(c, historySelection(c, p))
    assert.deepEqual(totalPetroleumStats(c), stats)
    assert.deepEqual(detailRows(c, 1000).map(r => [r.average, r.range]), rows.map(r => [r.average, r.range]))
  }
  assert.equal(JSON.stringify(c), before, 'selection never mutates the chart')
  assert.equal(stats[3].value, '75th')
})

test('rows and week 53 are the same under every preset; only the drawn keys change', () => {
  const c = historyChart('big_four', range(1990, 2026))
  const rows = detailRows(c)
  assert.deepEqual(rows.map(r => [r.slot, r.week, r.edge]), [['2026-01-02', 1, false], ['2026-01-09', 2, false], ['2027-01-01', 53, true]])
  const end = rows.at(-1)!
  // 2021's 53rd week (31 Dec) is drawn at week 53 when 2021 is in the window, and simply not drawn otherwise.
  assert.ok(historySelection(c, 'last5').shown.includes(2021))
  assert.equal(end.y2021, 900)
  assert.ok(!historySelection(c, 'range').shown.includes(2021))
  assert.ok(historySelection(c, 'all').shown.includes(1992))
  assert.equal(end.y1992, 500)
  assert.equal(end.y2026, null, 'the current year never borrows another year\'s 53rd week')
  assert.equal(end.average, null)
})

test('the current year stays prominent; history thins out as more years are drawn', () => {
  const c = historyChart('seasonal', range(1982, 2026))
  for (const p of HISTORY_PRESETS.map(p => p.id) as HistoryPreset[]) {
    const sel = historySelection(c, p)
    const cur = lineStyle(c, 2026, sel)
    assert.deepEqual([cur.color, cur.opacity], [CURRENT_COLOR, 1])
    for (const y of sel.prior) {
      const s = lineStyle(c, y, sel)
      assert.ok(s.width < cur.width && s.opacity < 1, `${p} ${y}`)
      assert.notEqual(s.color, CURRENT_COLOR)
    }
  }
  const all = historySelection(c, 'all')
  assert.ok(lineStyle(c, 2000, all).width < lineStyle(c, 2000, historySelection(c, 'last10')).width + 1e-9)
  assert.ok(lineStyle(c, 1990, all).opacity <= 0.5)
  // The ramp spans the drawn years only: the oldest drawn year is the darkest shade in every view.
  assert.equal(lineStyle(c, 2021, historySelection(c, 'last5')).color, '#3a4656')
  assert.equal(lineStyle(c, 1982, all).color, '#3a4656')
})

test('Big Four keeps distinct dashed colours for up to five prior years, then switches to the muted ramp', () => {
  const c = historyChart('big_four', range(1990, 2026))
  const five = historySelection(c, 'last5')
  const colours = five.prior.map(y => lineStyle(c, y, five).color)
  assert.equal(new Set(colours).size, 5)
  assert.ok(five.prior.every(y => lineStyle(c, y, five).dash === '5 3'))
  assert.equal(yearColor(c, 2025, five.shown), BIG_FOUR_COLORS[0])
  const ten = historySelection(c, 'last10')
  assert.ok(ten.prior.every(y => !lineStyle(c, y, ten).dash))
  assert.ok(ten.prior.every(y => !(BIG_FOUR_COLORS as readonly string[]).includes(lineStyle(c, y, ten).color)))
})

test('the legend lists few years individually and collapses many into one ramp entry', () => {
  const c = historyChart('total_petroleum', range(1990, 2026))
  const five = legendEntries(c, historySelection(c, 'last5'))
  assert.deepEqual(five.filter(e => e.kind === 'year').map(e => e.kind === 'year' && e.year), [2021, 2022, 2023, 2024, 2025, 2026])
  const all = legendEntries(c, historySelection(c, 'all'))
  assert.ok(all.length <= 6, `legend has ${all.length} entries`)
  const ramp = all.find(e => e.kind === 'ramp')
  assert.ok(ramp && ramp.kind === 'ramp')
  assert.deepEqual([ramp.from, ramp.to, ramp.count], [1990, 2024, 35])
  // The highlighted previous year and the current year keep their own entries.
  assert.deepEqual(all.filter(e => e.kind === 'year').map(e => e.kind === 'year' && e.year), [2025, 2026])
  assert.ok(historySelection(c, 'last10').prior.length > MANY_YEARS)
  assert.ok(legendEntries(c, historySelection(c, 'last10')).some(e => e.kind === 'ramp'))
  const bare = legendEntries(c, historySelection(c, 'range'))
  assert.deepEqual(bare.map(e => e.kind), ['year', 'average', 'range'])
})

test('equal mb scale spans only the drawn years', () => {
  const c = historyChart('middle_distillates', range(1982, 2026))
  const rows = detailRows(c, 1)
  const narrow = equalSpanDomains({ m: rows }, 10, { m: historySelection(c, 'last5').shown })
  const wide = equalSpanDomains({ m: rows }, 10, { m: historySelection(c, 'all').shown })
  assert.ok(narrow.m.domain[0] > 820, `hidden 1982 (820) or 1992 (500) widened the axis: ${narrow.m.domain}`)
  assert.ok(wide.m.domain[0] <= 500, 'the 1992 week-53 value is inside the all-years axis')
})

test('reshaping weekly history reads each value a fixed number of times', () => {
  const reads = (years: number[]) => {
    let count = 0
    const values = (week: number) => new Proxy(Object.fromEntries(years.map(y => [y, y + week])), {
      get(target, key) {
        count++
        return Reflect.get(target, key)
      },
    })
    const rows = Array.from({ length: 54 }, (_, i) => ({ slot: `w${i}`, week: i + 1, label: '', edge: false, average: 1, average_min: 0, average_max: 2,
      values: values(i), periods: Object.fromEntries(years.map(y => [y, `${y}-01-01`])) }))
    const c: UsDetailChart = { ...historyChart('seasonal', years), rows }
    assert.equal(detailRows(c, 1000).length, 54)
    for (const p of HISTORY_PRESETS.map(p => p.id) as HistoryPreset[]) legendEntries(c, historySelection(c, p))
    return count
  }
  assert.equal(reads(range(1981, 2026)), 2 * reads(range(2004, 2026)), 'twice the years cost twice the reads')
})

const withLatest = (overrides: Partial<NonNullable<UsDetailChart['latest']>>): UsDetailChart => ({
  ...chart('big_four', [2022, 2023, 2024, 2025, 2026]),
  rows: [{ slot: '2026-10-30', week: 44, label: 'Oct 30', edge: false, values: { 2026: 1041943 }, periods: { 2026: '2026-10-30' }, average: 1227492.4 }],
  latest: { period: '2026-10-30', released_at: '2026-11-04T15:30:00Z', value: 1041943, previous_period: '2026-10-23', change: -5486,
    average: 1227492.4, deviation: -185549.4, deviation_pct: -15.116, average_reason: null, percentile: 0,
    percentile_basis: 'same week +/- 2 weeks in each of the prior 5 years (2021–2025)', percentile_reason: null,
    percentile_years: [2021, 2022, 2023, 2024, 2025], percentile_n: 25, percentile_min: 1143000, percentile_max: 1340000, ...overrides }
})

test('latest Big Four observation: level in kb, week of year, change, average gap and percentile vs prior five years', () => {
  const [level, change, average, pct] = latestStats(withLatest({}))
  assert.deepEqual(level, { label: 'Latest · week 44', value: '1,041,943 kb', detail: 'week ending 2026-10-30 · released 04 Nov 2026' })
  assert.deepEqual(change, { label: 'Week on week', value: '−5,486 kb', detail: 'vs 2026-10-23' })
  assert.equal(average.label, 'vs 5-yr avg 2021–2025')
  assert.equal(average.value, '−185,549 kb')
  assert.equal(average.detail, '−15.1% · average 1,227,492 kb')
  assert.equal(pct.label, 'Percentile vs 2021–2025')
  assert.equal(pct.value, '0th')
  assert.equal(pct.detail, 'Below all 25 same-season weeks: a 5-year low (prior low 1,143,000 kb)')
})

test('latest percentile inside, above and without a range', () => {
  assert.equal(latestStats(withLatest({ value: 1200000, percentile: 60 }))[3].detail, '25 same-season weeks, range 1,143,000 kb – 1,340,000 kb')
  assert.match(latestStats(withLatest({ value: 1400000, percentile: 100 }))[3].detail ?? '', /^Above all 25 .*5-year high/)
  const missing = latestStats(withLatest({ percentile: null, percentile_reason: '18 same-season observations; 20 required', change: null }))
  assert.equal(missing[3].value, '—')
  assert.equal(missing[3].detail, '18 same-season observations; 20 required')
  assert.equal(missing[1].detail, 'No observation for the exact prior week')
  assert.deepEqual(latestStats({ ...withLatest({}), latest: undefined }), [])
})

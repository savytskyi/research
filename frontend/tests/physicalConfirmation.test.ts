import assert from 'node:assert/strict'
import { test } from 'node:test'
import { confirmationRows, confirmationView, DEFAULT_CONFIRMATION_MODE, knownRows, stockChanges } from '../src/lib/physicalConfirmation.ts'
import type { StructureRow } from '../src/lib/wtiStructure.ts'
import type { JodiVintagePoint } from '../shared/types/inventoryIntel.ts'
import type { GlobalBalanceMonth, SteoReleasePoint } from '../shared/types/marketPulse.ts'

// Daily rows as wtiStructure.structureRows publishes them; monthly inputs as globalBalanceFromSteo and the jodi_basket totals.
const day = (date: string, spot: number | null, listedSpread: number | null = 0.5): StructureRow => ({
  date, spot, cl1: spot, cl1Contract: 'CLZ26', archivalSpread: null, listedSpread, legs: ['CLZ26', 'CLF27'], roll: false,
  missing: listedSpread == null ? 'no_observation' : null
})
const month = (period: string, balance: number, status: GlobalBalanceMonth['status'] = 'historical'): GlobalBalanceMonth =>
  ({ period, days: 30, balance, volume: balance * 30, production: null, consumption: null, status })

const daily = [
  day('2026-07-01', 70), day('2026-07-14', 71), day('2026-07-15', 72), day('2026-07-31', 73),
  // August has no session after the 13th: its marker falls back to the month's last session.
  day('2026-08-03', 74, null), day('2026-08-13', 75, null),
  // September has no session at all.
  day('2026-10-01', 76), day('2026-10-16', 77), day('2026-10-20', null)
]

test('stock changes difference consecutive months only', () => {
  const changes = stockChanges([
    {
      period: '2026-08',
      value: 1010
    },
    {
      period: '2026-06',
      value: 1000
    },
    {
      period: '2026-07',
      value: 990
    },
    {
      period: '2026-10',
      value: 1020
    }
  ])
  assert.deepEqual(changes, [{ period: '2026-07', change: -10, value: 990, previous: 1000 }, { period: '2026-08', change: 20, value: 1010, previous: 990 }])
})

test('each monthly observation lands on one marker row; nothing is spread over the month', () => {
  const balance = [month('2026-07', 0.4), month('2026-08', -0.2), month('2026-09', 0.1, 'estimate_forecast'), month('2026-10', 0.3, 'estimate_forecast')]
  const view = confirmationRows(daily, balance, stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }]), 6)
  const marked = (key: 'balanceHistorical' | 'balanceForecast' | 'stockChange') => view.rows.filter(r => r[key] != null).map(r => [r.date, r[key]])
  assert.deepEqual(marked('balanceHistorical'), [['2026-07-15', 0.4], ['2026-08-13', -0.2]])
  // September has no session, so an empty marker row is inserted on the 15th; October's marker is the first session ≥ the 15th.
  assert.deepEqual(marked('balanceForecast'), [['2026-09-15', 0.1], ['2026-10-16', 0.3]])
  assert.deepEqual(marked('stockChange'), [['2026-07-15', -10]])
  const inserted = view.rows.find(r => r.date === '2026-09-15')!
  assert.equal(inserted.inserted, true)
  assert.equal(inserted.spot, null)
  assert.equal(inserted.missing, 'no_observation')
  // Every daily row survives unchanged, in date order.
  assert.deepEqual(view.rows.filter(r => !r.inserted).map(r => r.date), daily.map(r => r.date))
  assert.deepEqual(view.rows.map(r => r.date), [...view.rows.map(r => r.date)].sort())
})

test('missing values stay null and missing months are reported as gaps', () => {
  const view = confirmationRows(daily, [month('2026-07', 0.4)], stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }]), 6)
  const row = (date: string) => view.rows.find(r => r.date === date)!
  assert.equal(row('2026-10-20').spot, null)
  assert.equal(row('2026-08-03').listedSpread, null)
  // A month without an observation inserts no row and carries no value.
  assert.equal(view.rows.some(r => r.month === '2026-09'), false)
  assert.deepEqual(view.balanceGaps, [{ period: '2026-08', x1: '2026-08-03', x2: '2026-08-13' }, { period: '2026-10', x1: '2026-10-01', x2: '2026-10-20' }])
  assert.deepEqual(view.stockGaps.map(g => g.period), ['2026-08', '2026-10'])
  assert.ok(view.rows.every(r => r.balanceForecast == null))
})

test('the date range trims daily rows and monthly markers together', () => {
  const view = confirmationRows(daily, [month('2026-07', 0.4), month('2026-10', 0.3)], [], 1)
  assert.equal(view.start, '2026-09-20')
  assert.deepEqual(view.rows.map(r => r.date), ['2026-10-01', '2026-10-16', '2026-10-20'])
  assert.deepEqual(view.rows.filter(r => r.balanceHistorical != null).map(r => r.date), ['2026-10-16'])
  assert.deepEqual(confirmationRows([], [month('2026-07', 0.4)], [], 12).rows, [])
})

// Point-in-time view: STEO release points as loadBalanceReleases publishes them.
const release = (vintage: string, released: string | null, period: string, balance: number): SteoReleasePoint => ({ vintage, released, period, balance })

test('reference-month view keeps monthly values in the month they describe, with no release attached', () => {
  const view = confirmationRows(daily, [month('2026-08', -0.2)], stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }]), 6)
  // A July stock change published months later still sits in July: this view is descriptive, not point-in-time.
  assert.deepEqual(view.rows.filter(r => r.stockChange != null).map(r => r.month), ['2026-07'])
  assert.deepEqual(view.rows.filter(r => r.balanceHistorical != null).map(r => r.month), ['2026-08'])
  assert.ok(view.rows.every(r => r.release === null))
})

test('known view places each STEO release on the first session on or after its release date', () => {
  // The 2026-08 release (11 Aug) reports July; the 2026-10 release (6 Oct) reports September.
  const known = knownRows(daily, [release('2026-08', '2026-08-11', '2026-07', -0.46), release('2026-10', '2026-10-06', '2026-09', -2.94)], 6)
  const marked = known.rows.filter(r => r.balanceHistorical != null).map(r => [r.date, r.balanceHistorical, r.release?.vintage])
  assert.deepEqual(marked, [['2026-08-13', -0.46, '2026-08'], ['2026-10-16', -2.94, '2026-10']])
  // Nothing is filled between releases and no JODI value appears in this view.
  assert.equal(known.rows.filter(r => r.balanceHistorical != null).length, 2)
  assert.ok(known.rows.every(r => r.stockChange == null && r.balanceForecast == null))
})

test('known view never shows a value before it was public', () => {
  const releases = [release('2026-07', '2026-07-07', '2026-06', 0.1), release('2026-08', '2026-08-11', '2026-07', 0.2),
    release('2026-09', '2026-09-09', '2026-08', 0.3), release('2026-11', '2026-11-10', '2026-10', 0.4)]
  const known = knownRows(daily, releases, 6)
  for (const row of known.rows) if (row.release) assert.ok(row.date >= row.release.released!, `${row.release.vintage} drawn on ${row.date}`)
  // A release after the last session (the future relative to the chart) is not drawn.
  assert.equal(known.rows.some(r => r.release?.vintage === '2026-11'), false)
  // A release in a month without sessions waits for the next session, never an earlier one.
  const sept = known.rows.find(r => r.release?.vintage === '2026-09')!
  assert.deepEqual([sept.date, sept.inserted, sept.spot], ['2026-10-01', false, 76])
  // With no session left before the window end, an empty row is inserted on the release date itself.
  const late = knownRows(daily, [release('2026-10', '2026-10-25', '2026-09', 0.5)], 6, '2026-10-28').rows.find(r => r.release)!
  assert.deepEqual([late.date, late.inserted, late.spot], ['2026-10-25', true, null])
  // Viewing the chart as of an earlier end drops releases published after it.
  const earlier = knownRows(daily, releases, 6, '2026-08-10')
  assert.deepEqual(earlier.releases.map(r => r.vintage), ['2026-07'])
  assert.ok(earlier.rows.every(r => r.date <= '2026-08-10'))
})

test('known view omits releases without a recorded release date', () => {
  const known = knownRows(daily, [release('2026-08', null, '2026-07', 0.2), release('2026-10', '2026-10-06', '2026-09', 0.3)], 6)
  assert.deepEqual(known.undated.map(r => r.vintage), ['2026-08'])
  assert.deepEqual(known.rows.filter(r => r.release).map(r => r.release!.vintage), ['2026-10'])
  assert.deepEqual(knownRows([], [release('2026-10', '2026-10-06', '2026-09', 0.3)], 12).rows, [])
})

test('the default view shows only values public on their row date (no look-ahead)', () => {
  // The newest release (2026-10, out 6 Oct) revised every month; the reference view would put its July value on 15 Jul.
  const balance = {
    months: [month('2026-07', 9.9), month('2026-08', 9.9), month('2026-09', 9.9)],
    releases: [release('2026-08', '2026-08-11', '2026-07', -0.46), release('2026-10', '2026-10-06', '2026-09', -2.94)]
  }
  const stocks = stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }])
  const view = confirmationView(DEFAULT_CONFIRMATION_MODE, daily, balance, stocks, 6)
  assert.equal(DEFAULT_CONFIRMATION_MODE, 'known')
  const plotted = view.rows.filter(r => r.balanceHistorical != null || r.balanceForecast != null)
  assert.deepEqual(plotted.map(r => [r.date, r.balanceHistorical, r.release?.vintage]), [['2026-08-13', -0.46, '2026-08'], ['2026-10-16', -2.94, '2026-10']])
  for (const row of plotted) assert.ok(row.release?.released && row.date >= row.release.released, `${row.date} shows an unreleased value`)
  // The latest vintage's revised history (9.9) never appears, nor does undated JODI.
  assert.ok(view.rows.every(r => r.balanceHistorical !== 9.9 && r.stockChange == null))
  assert.deepEqual([view.balanceGaps, view.stockGaps], [[], []])
  // The descriptive reference view is still available on request.
  assert.deepEqual(confirmationView('reference', daily, balance, stocks, 6).rows.filter(r => r.stockChange != null).map(r => r.date), ['2026-07-15'])
})


// Point-in-time JODI: verified vintages as jodi/vintages.py publishes them (crude basket from one captured file set).
const vintage = (available: string, period: string, change: number, countries = 47, previous = 1800): JodiVintagePoint => ({
  id: `jodi-${available}`, status: 'verified', available_at: `${available}T00:00:00+00:00`, available, evidence: 'web_archive',
  server_dated_files: [], release: null, server_last_modified: null, period, change, value: previous + change, previous, start: '2020-12',
  countries: Array.from({ length: countries }, (_, i) => `C${i}`), warnings: [], revisions: null
})

test('JODI vintages appear only on or after their availability date, never at their reference month', () => {
  // The July basket (reference month 2026-07) was first proven public in October; it is drawn there, not on 15 Jul.
  const known = knownRows(daily, [], 6, undefined, [vintage('2026-08-14', '2026-06', -57.8), vintage('2026-10-17', '2026-07', 56.2)])
  const marked = known.rows.filter(r => r.stockChange != null).map(r => [r.date, r.stockChange, r.stockVintage?.period])
  assert.deepEqual(marked, [['2026-10-01', -57.8, '2026-06'], ['2026-10-20', 56.2, '2026-07']])
  for (const row of known.rows) if (row.stockVintage) assert.ok(row.date >= row.stockVintage.available, `${row.stockVintage.period} drawn on ${row.date}`)
  assert.ok(known.rows.every(r => r.stockChange == null || r.month !== r.stockVintage?.period))
  // A vintage after the chart end is not drawn; nothing is carried forward between vintages.
  const earlier = knownRows(daily, [], 6, '2026-10-16', [vintage('2026-08-14', '2026-06', -57.8), vintage('2026-10-17', '2026-07', 56.2)])
  assert.deepEqual(earlier.vintages.map(v => v.period), ['2026-06'])
  assert.equal(earlier.rows.filter(r => r.stockChange != null).length, 1)
  // With no session left in the window, an empty row is inserted on the availability date itself.
  const late = knownRows(daily, [], 6, '2026-10-28', [vintage('2026-10-25', '2026-07', 56.2)]).rows.find(r => r.stockVintage)!
  assert.deepEqual([late.date, late.inserted, late.spot], ['2026-10-25', true, null])
})

test('a later JODI revision never overwrites the value an earlier vintage published', () => {
  // October revises June (1758.2 → 1759.8) while publishing July; September's June change stays as published.
  const sep = vintage('2026-08-14', '2026-06', -57.8, 47, 1816.0), oct = vintage('2026-10-17', '2026-07', 56.2, 47, 1759.8)
  const rows = knownRows(daily, [], 6, undefined, [oct, sep]).rows.filter(r => r.stockVintage)
  assert.deepEqual(rows.map(r => [r.stockVintage!.id, r.stockChange, r.stockVintage!.previous]),
    [[sep.id, -57.8, 1816.0], [oct.id, 56.2, 1759.8]])
  // Each vintage keeps its own country set: a country submitting later is in October's basket only.
  const grown = vintage('2026-10-17', '2026-07', 56.2, 48)
  assert.deepEqual(knownRows(daily, [], 6, undefined, [sep, grown]).vintages.map(v => v.countries.length), [47, 48])
})

test('strict view excludes today\'s revised JODI basket and anything not verified', () => {
  const stocks = stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }, { period: '2026-08', value: 995 }])
  const unverified = { ...vintage('2026-08-14', '2026-06', 1), status: 'estimated_unverified' } as unknown as JodiVintagePoint
  const view = confirmationView(DEFAULT_CONFIRMATION_MODE, daily, null, stocks, 6, [unverified, vintage('2026-10-17', '2026-07', 56.2)])
  assert.deepEqual(view.rows.filter(r => r.stockChange != null).map(r => [r.date, r.stockChange]), [['2026-10-20', 56.2]])
  // The revised basket's changes (-10, +5) never appear, and with no vintages the stock chart is simply empty.
  assert.ok(view.rows.every(r => r.stockChange !== -10 && r.stockChange !== 5))
  assert.ok(confirmationView('known', daily, null, stocks, 6).rows.every(r => r.stockChange == null))
})

test('reference-month view is unchanged by JODI vintages', () => {
  const balance = { months: [month('2026-07', 0.4)], releases: [release('2026-08', '2026-08-11', '2026-07', -0.46)] }
  const stocks = stockChanges([{ period: '2026-06', value: 1000 }, { period: '2026-07', value: 990 }])
  const without = confirmationView('reference', daily, balance, stocks, 6)
  const withVintages = confirmationView('reference', daily, balance, stocks, 6, [vintage('2026-10-17', '2026-07', 56.2)])
  assert.deepEqual(withVintages.rows, without.rows)
  assert.deepEqual([withVintages.balanceGaps, withVintages.stockGaps], [without.balanceGaps, without.stockGaps])
  assert.ok(withVintages.rows.every(r => r.stockVintage === null))
})

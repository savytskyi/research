import assert from 'node:assert/strict'
import { test } from 'node:test'
import { londonTime, newYorkTime, releaseCalendars, releaseStatus } from '../shared/lib/releaseSchedule.ts'
import { buildPositioning } from '../src/lib/specPositioning.ts'
import { buildOilRigs } from '../src/lib/oilRigs.ts'
import { loadReleaseCalendars } from '../server/operations/dataSources.ts'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { freshness } from '../server/energy/energy.ts'
import type { EnergySeries } from '../shared/types/energy.ts'

test('EIA WPSR: next week is due Wednesday 10:30 New York time, overdue Thursday afternoon', () => {
  // Week ending Fri 2026-10-02 -> next week ending 2026-10-09, released Wed 2026-10-14 (EDT).
  const latest = '2026-10-02'
  assert.equal(releaseStatus('eia_wpsr', latest, Date.parse('2026-10-14T14:29:00Z'))!.state, 'current')
  const due = releaseStatus('eia_wpsr', latest, Date.parse('2026-10-14T14:30:00Z'))!
  assert.equal(due.state, 'awaiting')
  assert.equal(due.nextObservation, '2026-10-09')
  assert.equal(due.expectedAt, '2026-10-14T14:30:00.000Z')
  assert.equal(releaseStatus('eia_wpsr', latest, Date.parse('2026-10-15T17:00:00Z'))!.state, 'overdue')
})

test('EIA gas storage (WNGSR): due Thursday 10:30 New York time, not with the Wednesday WPSR', () => {
  // Week ending Fri 2026-11-27 -> week ending 2026-12-04, released Thu 2026-12-10 10:30 EST (15:30 UTC).
  assert.equal(releaseStatus('eia_wngsr', '2026-11-27', Date.parse('2026-12-10T09:00:00Z'))!.state, 'current')
  const due = releaseStatus('eia_wngsr', '2026-11-27', Date.parse('2026-12-10T15:30:00Z'))!
  assert.deepEqual([due.state, due.nextObservation, due.expectedAt], ['awaiting', '2026-12-04', '2026-12-10T15:30:00.000Z'])
  assert.equal(releaseStatus('eia_wngsr', '2026-11-27', Date.parse('2026-12-11T18:00:00Z'))!.state, 'overdue')
  const calendars = releaseCalendars({
    eia_weekly: { publication: { last_expected: '2026-12-09T15:30:00Z' } },
    eia_gas_weekly: { publication: { last_expected: '2026-11-25T17:00:00Z', next_expected: '2026-12-03T15:30:00Z' } }
  })
  const thanksgiving = releaseStatus('eia_wngsr', '2026-11-13', Date.parse('2026-11-25T17:01:00Z'), calendars.eia_wngsr)!
  assert.deepEqual([thanksgiving.basis, thanksgiving.state, thanksgiving.expectedAt], ['calendar', 'awaiting', '2026-11-25T17:00:00.000Z'])
  assert.notDeepEqual(calendars.eia_wngsr, calendars.eia_wpsr)
  assert.equal(releaseStatus('eia_wpsr', '2026-11-27', Date.parse('2026-12-10T09:00:00Z'))!.state, 'awaiting')
})

test('release times follow New York daylight saving', () => {
  assert.equal(new Date(newYorkTime(Date.UTC(2026, 6, 1), 10, 30)).toISOString(), '2026-07-01T14:30:00.000Z')
  assert.equal(new Date(newYorkTime(Date.UTC(2026, 11, 16), 10, 30)).toISOString(), '2026-12-16T15:30:00.000Z')
  // Week ending Fri 2026-12-04 -> released Wed 2026-12-16 at 15:30 UTC (EST).
  assert.equal(releaseStatus('eia_wpsr', '2026-12-04', 0)!.expectedAt, '2026-12-16T15:30:00.000Z')
})

test('COT: Tuesday positions are due Friday 15:30 ET and overdue after a Monday holiday release', () => {
  const latest = '2026-09-29'
  const status = releaseStatus('cftc_cot', latest, Date.parse('2026-10-09T19:30:00Z'))!
  assert.equal(status.nextObservation, '2026-10-06')
  assert.equal(status.state, 'awaiting')
  assert.equal(releaseStatus('cftc_cot', latest, Date.parse('2026-10-12T21:00:00Z'))!.state, 'overdue')
})

test('CFTC year-end freshness stays current on the 2027 observed New Year holiday', () => {
  const holiday = Date.parse('2027-12-31T20:30:00Z')
  const status = releaseStatus('cftc_cot', '2027-12-27', holiday)!
  assert.equal(status.nextObservation, '2027-12-29')
  assert.equal(status.expectedAt, '2028-01-03T20:30:00.000Z')
  assert.equal(status.state, 'current')
})

test('ICE COT: Friday 18:30 London (before the CFTC report), following UK daylight saving', () => {
  // 9 Oct 2026 is BST (18:30 London = 17:30 UTC); 13 Nov 2026 is GMT (18:30 UTC).
  assert.equal(new Date(londonTime(Date.UTC(2026, 9, 9), 18, 30)).toISOString(), '2026-10-09T17:30:00.000Z')
  assert.equal(releaseStatus('ice_cot', '2026-09-29', Date.parse('2026-10-09T17:29:00Z'))!.state, 'current')
  assert.equal(releaseStatus('ice_cot', '2026-09-29', Date.parse('2026-10-09T17:30:00Z'))!.state, 'awaiting')
  assert.match(releaseStatus('ice_cot', '2026-09-29', 0)!.rule, /18:30 London.*not delayed by U\.S\. holidays/)
})

test('Veterans Day 2026: the CFTC report moves to Monday, ICE Brent is still due Friday 13 Nov', () => {
  // Backend calendars as /api/data-sources/freshness serves them from config/data_sources.json.
  const cftc = releaseStatus('cftc_cot', '2026-11-03', Date.parse('2026-11-13T21:00:00Z'),
    { last_expected: '2026-11-06T20:30:00+00:00', next_expected: '2026-11-16T20:30:00+00:00' })!
  assert.equal(cftc.expectedAt, '2026-11-16T20:30:00.000Z')
  assert.equal(cftc.state, 'current')
  const ice = releaseStatus('ice_cot', '2026-11-03', Date.parse('2026-11-13T21:00:00Z'),
    { last_expected: '2026-11-06T18:30:00+00:00', next_expected: '2026-11-13T18:30:00+00:00' })!
  assert.equal(ice.expectedAt, '2026-11-13T18:30:00.000Z')
  assert.equal(ice.nextObservation, '2026-11-10')
  assert.equal(ice.state, 'awaiting', 'Nov 10 ICE report is due; not "next release Nov 16"')
  // Once Nov 10 is collected the next ICE report is the ordinary Friday 20 Nov.
  assert.equal(releaseStatus('ice_cot', '2026-11-10', Date.parse('2026-11-16T12:00:00Z'))!.expectedAt, '2026-11-20T18:30:00.000Z')
})

test('GACC skips January, which China Customs releases combined with February', () => {
  const status = releaseStatus('gacc_monthly', '2026-12-01', 0)!
  assert.equal(status.nextObservation, '2027-02-01')
  assert.equal(status.expectedAt, '2027-03-25T00:00:00.000Z')
})

test('JODI: month M is due around the 20th two months after it', () => {
  const status = releaseStatus('jodi_monthly', '2026-08-01', Date.parse('2026-11-21T00:00:00Z'))!
  assert.equal(status.nextObservation, '2026-09-01')
  assert.equal(status.state, 'awaiting')
})

test('energy freshness uses the release calendar for scheduled sources', () => {
  const meta = { source: 'EIA', frequency: 'weekly', stale_after_days: 21, summary: { latest_date: '2026-10-02' } } as EnergySeries
  // 13 days old: inside the 21-day threshold, but the next release is overdue.
  const overdue = freshness(meta, Date.parse('2026-10-15T17:00:00Z'))
  assert.equal(overdue.freshness_status, 'stale')
  assert.equal(overdue.release_state, 'overdue')
  const awaiting = freshness(meta, Date.parse('2026-10-14T15:00:00Z'))
  assert.equal(awaiting.freshness_status, 'fresh')
  assert.equal(awaiting.release_state, 'awaiting')
  // Unscheduled sources keep the fixed threshold.
  const other = freshness({ ...meta, source: 'Eurostat' }, Date.parse('2026-10-15T17:00:00Z'))
  assert.equal(other.freshness_status, 'fresh')
  assert.equal(other.release_state, undefined)
})

// Backend calendars as orchestration/freshness.py publishes them on 2026-11-12 (Veterans Day, Wed 2026-11-11).
const COT_CALENDAR = { last_expected: '2026-11-06T20:30:00+00:00', next_expected: '2026-11-16T20:30:00+00:00' }
const EIA_CALENDAR = { last_expected: '2026-11-04T15:30:00+00:00', next_expected: '2026-11-12T16:00:00+00:00' }

test('holiday: the Veterans Day COT report is expected Monday from the backend calendar, not Friday', () => {
  const friday = Date.parse('2026-11-13T21:00:00Z')  // past the plain Friday 15:30 ET rule
  const status = releaseStatus('cftc_cot', '2026-11-03', friday, COT_CALENDAR)!
  assert.equal(status.nextObservation, '2026-11-10')  // the period covered, not a release date
  assert.equal(status.expectedAt, '2026-11-16T20:30:00.000Z')
  assert.equal(status.basis, 'calendar')
  assert.equal(status.state, 'current')
  // The grace period moves with the release: not overdue on the plain rule's Thursday deadline.
  assert.equal(releaseStatus('cftc_cot', '2026-11-03', Date.parse('2026-11-19T21:00:00Z'), COT_CALENDAR)!.state, 'awaiting')
  assert.equal(releaseStatus('cftc_cot', '2026-11-03', Date.parse('2026-11-19T22:00:00Z'), COT_CALENDAR)!.state, 'overdue')
  // Without a calendar the plain rule is the labelled fallback.
  const plain = releaseStatus('cftc_cot', '2026-11-03', friday)!
  assert.equal(plain.expectedAt, '2026-11-13T20:30:00.000Z')
  assert.equal(plain.basis, 'rule')
})

test('holiday: the EIA WPSR after Veterans Day is expected Thursday 11:00 ET', () => {
  const thursdayMorning = Date.parse('2026-11-12T12:00:00Z')
  const status = releaseStatus('eia_wpsr', '2026-10-30', thursdayMorning, EIA_CALENDAR)!
  assert.equal(status.expectedAt, '2026-11-12T16:00:00.000Z')
  assert.equal(status.state, 'current')
  assert.equal(releaseStatus('eia_wpsr', '2026-10-30', thursdayMorning)!.state, 'awaiting', 'plain Wednesday rule')
})

test('a backend instant for another week is never borrowed', () => {
  // Data two weeks behind: the calendar's instants belong to later releases, so the rule date stands (overdue).
  const status = releaseStatus('cftc_cot', '2026-10-20', Date.parse('2026-11-12T12:00:00Z'), COT_CALENDAR)!
  assert.equal(status.expectedAt, '2026-10-30T19:30:00.000Z')
  assert.equal(status.basis, 'rule')
  assert.equal(status.state, 'overdue')
  // Approximate calendars are not aligned.
  assert.equal(releaseStatus('mysteel_weekly', '2026-11-05', 0, { next_expected: '2026-11-12T08:00:00Z' })!.basis, 'rule')
})

test('energy freshness: an EIA weekly series is not stale before the holiday-delayed release', () => {
  const meta = { source: 'EIA', frequency: 'weekly', stale_after_days: 21, summary: { latest_date: '2026-10-30' } } as EnergySeries
  const thursdayAfternoon = Date.parse('2026-11-12T18:10:00Z')  // past the plain rule's Thursday 13:00 ET deadline
  assert.equal(freshness(meta, thursdayAfternoon).freshness_status, 'stale')
  const aligned = freshness(meta, thursdayAfternoon, { eia_wpsr: EIA_CALENDAR })
  assert.equal(aligned.freshness_status, 'fresh')
  assert.equal(aligned.release_state, 'awaiting')
  assert.equal(aligned.next_release_expected_at, '2026-11-12T16:00:00.000Z')
})

test('COT positioning and rig notes use the backend calendar', () => {
  const now = Date.parse('2026-11-13T21:00:00Z')
  const points = ['2026-10-27', '2026-11-03'].map(date => ({ date, managedNet: 100, openInterest: 1000 }))
  const positioning = buildPositioning([{ id: 'nymex_wti', contractUnit: '(CONTRACTS OF 1,000 BARRELS)', points }], { wti: [], brent: [] },
    { now, start: '2026-01-01', calendars: { cftc_cot: COT_CALENDAR } })
  const status = positioning.coverage.find(c => c.id === 'nymex_wti')!.status!
  assert.equal(status.state, 'current')
  assert.equal(status.expectedAt, '2026-11-16T20:30:00.000Z')
  const rigs = buildOilRigs([{ date: '2026-11-06', oil: 410 }], Date.parse('2026-11-13T17:00:00Z'), '2026-01-01',
    { last_expected: '2026-11-06T18:00:00+00:00', next_expected: '2026-11-13T18:00:00+00:00' })
  assert.equal(rigs.status?.expectedAt, '2026-11-13T18:00:00.000Z')
  assert.equal(rigs.status?.basis, 'calendar')
})

test('calendars are read from the source report by schedule, without rebuilding it', async () => {
  assert.deepEqual(releaseCalendars({ cftc_cot: { publication: COT_CALENDAR }, ibkr_futures: { publication: null } }), { cftc_cot: COT_CALENDAR })
  const root = await mkdtemp(join(tmpdir(), 'calendars-'))
  assert.deepEqual(await loadReleaseCalendars(root), {}, 'no report: plain rule fallback')
  await mkdir(join(root, 'reports'))
  await writeFile(join(root, 'reports/source_status.json'), JSON.stringify({ sources: [
    { id: 'cftc_cot', freshness: { publication: COT_CALENDAR } }, { id: 'eia_weekly', freshness: { publication: EIA_CALENDAR } }] }))
  const calendars = await loadReleaseCalendars(root)
  assert.equal(calendars.cftc_cot?.next_expected, '2026-11-16T20:30:00+00:00')
  assert.equal(calendars.eia_wpsr?.next_expected, '2026-11-12T16:00:00+00:00')
})

test('WNGSR freshness uses exact reference-week overrides for consecutive holiday releases', () => {
  const calendar = {
    last_expected: '2025-12-29T17:00:00Z',
    next_expected: '2025-12-31T17:00:00Z',
    reference_overrides: {
      '2025-12-19': '2025-12-29T12:00:00-05:00',
      '2025-12-26': '2025-12-31T12:00:00-05:00',
    },
  }
  const monday = Date.parse(calendar.last_expected)
  const wednesday = Date.parse(calendar.next_expected)
  const storage = {
    source: 'EIA', source_series_id: 'NW2_EPG0_SWO_R48_BCF', frequency: 'weekly',
    stale_after_days: 21, summary: { latest_date: '2025-12-19' },
  } as EnergySeries
  assert.equal(freshness(storage, wednesday - 1, { eia_wngsr: calendar }).release_state, 'current')
  assert.equal(freshness(storage, wednesday, { eia_wngsr: calendar }).release_state, 'awaiting')
  assert.equal(releaseStatus('eia_wngsr', '2025-12-12', monday - 1, calendar)!.state, 'current')
  assert.equal(releaseStatus('eia_wngsr', '2025-12-12', monday, calendar)!.state, 'awaiting')
  assert.equal(releaseStatus('eia_wngsr', '2025-12-19', wednesday - 1, calendar)!.state, 'current')
  assert.equal(releaseStatus('eia_wngsr', '2025-12-19', wednesday, calendar)!.state, 'awaiting')
})

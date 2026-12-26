import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  addDays, classifyWarning, DAY, hormuzArea, outcomesOf, statedDate, transitFreshness, transitSummary, vesselEvents, vesselName, weekStart, weeklyCounts,
  windowMean, type NgaWarning, type TransitRow
} from '../shared/lib/hormuz.ts'

// Warning texts are verbatim HYDROPAC broadcasts from the committed NGA ledger (Aug–Oct 2026).
let seq = 0
const warning = (published_at: string, area_text: string, category: string, text: string, status: NgaWarning['status'] = 'cancelled', coordinates: Array<[number, number]> = [[
  56.4,
  26.4
]]): NgaWarning =>
  ({ record_id: `r${++seq}`, warning_identifier: `HYDROPAC ${seq}/26`, published_at, area_text, category, text, coordinates, status })

const CAPE_DAO = [
  warning(
    '2026-09-24T03:05:00Z',
    'STRAIT OF HORMUZ',
    'MARINE CASUALTY',
    '240305Z SEP 26 HYDROPAC 2766/26. STRAIT OF HORMUZ. OMAN. M/V CAPE DAO SUFFERED A SECURITY INCIDENT AND ANCHORED IN 26-24.60N 056-25.10E.'
  ),
  warning(
    '2026-09-24T21:07:00Z',
    'STRAIT OF HORMUZ',
    'MARINE CASUALTY',
    '1. M/V CAPE DAO SUFFERED A SECURITY INCIDENT, DISABLED AND ADRIFT IN 26-23.40N 056-34.40E.'
  ),
  warning(
    '2026-10-13T15:32:00Z',
    'GULF OF OMAN',
    'DANGEROUS WRECK',
    '131532Z OCT 26 HYDROPAC 2970/26. GULF OF OMAN. OMAN. M/V CAPE DAO SANK IN 24-44.20N 056-47.70E.',
    'cancelled',
    [[
      56.79,
      24.74
    ]]
  )
]

test('area comes from the NGA heading, narrowest first', () => {
  assert.equal(hormuzArea('ARABIAN SEA, GULF OF OMAN, STRAIT OF HORMUZ'), 'Strait of Hormuz')
  assert.equal(hormuzArea('GULF OF OMAN'), 'Gulf of Oman')
  assert.equal(hormuzArea('PERSIAN GULF'), 'Persian Gulf')
  assert.equal(hormuzArea('ARABIAN SEA'), null)
  assert.equal(hormuzArea('RED SEA'), null)
})

test('vessel names are taken from the casualty wording', () => {
  assert.equal(vesselName('M/V CAPE DAO SUFFERED A SECURITY INCIDENT'), 'CAPE DAO')
  assert.equal(vesselName('VESSEL SIDAR SUFFERED A SECURITY INCIDENT AND ANCHORED'), 'SIDAR')
  assert.equal(vesselName('VESSEL MINOAN DIGNITY ON FIRE AND ANCHORED'), 'MINOAN DIGNITY')
  assert.equal(vesselName('BARGE DREAM 1 SANK IN 29-14.06N 048-41.22E.'), 'DREAM 1')
  assert.equal(vesselName('M/V PETRO DOLPHIN   ADRIFT IN VICINITY OF 24-18.36N'), 'PETRO DOLPHIN')
  assert.equal(vesselName('VESSEL SUFFERED A SECURITY INCIDENT AND SANK IN 26-19.95N 056-16.82E.'), null)
  assert.equal(vesselName('LIFEBOAT REPORTED ADRIFT IN 27-46.90N 050-36.00E.'), null)
})

test('warnings are classed from wording, and navigation warnings are not attacks', () => {
  const cls = (category: string, text: string) => classifyWarning({ category, text })
  assert.equal(cls('MARINE CASUALTY', 'M/V BURGAN SUFFERED A SECURITY INCIDENT AND ANCHORED'), 'security')
  assert.equal(cls('VESSEL ABANDONED', 'VESSEL SENEGAL PROSPERITY SUFFERED A SECURITY INCIDENT AND ANCHORED'), 'security')
  assert.equal(cls('MARINE CASUALTY', 'M/V EL GAIA ON FIRE, ADRIFT AND SPILLING OIL IN 26-26.50N'), 'casualty')
  assert.equal(cls('DANGEROUS WRECK', 'BARGE DREAM 1 SANK IN 29-14.06N'), 'casualty')
  assert.equal(cls('MINE', 'MINE REPORTED IN 26-24.58N 056-20.67E.'), 'security_warning')
  assert.equal(cls('GPS JAMMING', 'GPS, GNSS, AND AIS INTERFERENCE REPORTED'), 'security_warning')
  assert.equal(cls('HAZARDOUS OPERATIONS', 'HAZARDOUS OPERATIONS, MISSILE FIRING 0300Z TO 0900Z DAILY'), 'security_warning')
  assert.equal(cls('CONTAINER', 'CONTAINERS ADRIFT IN 26-16.80N 056-08.60E.'), 'hazard')
  assert.equal(cls('DERELICT VESSEL', 'LIFEBOAT REPORTED ADRIFT IN 27-46.90N'), 'hazard')
  assert.equal(cls('CANCEL MSG', 'CANCEL HYDROPAC 2446/26 SECURITY INCIDENT AND THIS MSG.'), 'routine')
  assert.equal(cls('UNDERWATER OPERATIONS', 'UNDERWATER OPERATIONS IN PROGRESS UNTIL 17 OCT BY M/V SEAWAY EAGLE'), 'routine')
  assert.equal(cls('SURVEY OPERATIONS', 'SURVEY OPERATIONS 10 AUG UNTIL FURTHER NOTICE BY M/V VISION 2'), 'routine')
})

test('outcomes and stated occurrence dates', () => {
  assert.deepEqual(outcomesOf('M/V AL DASMA SUFFERED A SECURITY INCIDENT, IS ON FIRE AND ADRIFT'), ['fire', 'disabled'])
  assert.deepEqual(outcomesOf('VESSEL SIDAR SUFFERED A SECURITY INCIDENT AND ANCHORED', 'VESSEL ABANDONED'), ['abandoned', 'anchored'])
  assert.deepEqual(outcomesOf('M/V GHANA PROSPERITY SUFFERED A SECURITY INCIDENT'), [])
  assert.equal(statedDate('ADRIFT IN 24-30.36N 057-27.11E ON 12 OCT. VESSELS ARE ADVISED', '2026-10-16T01:45:00Z'), '2026-10-12')
  assert.equal(statedDate('ANCHORED ON 30 DEC.', '2027-01-02T00:00:00Z'), '2026-12-30')
  assert.equal(statedDate('ON 31 FEB.', '2026-03-02T00:00:00Z'), null)
})

test('one event per vessel across areas; worst outcome; unnamed vessels stay separate', () => {
  const events = vesselEvents([
    ...CAPE_DAO,
    warning('2026-10-29T14:52:00Z', 'STRAIT OF HORMUZ', 'MARINE CASUALTY', 'VESSEL SUFFERED A SECURITY INCIDENT AND SANK IN 26-19.95N 056-16.82E.', 'active'),
    warning('2026-10-28T00:00:00Z', 'STRAIT OF HORMUZ', 'MARINE CASUALTY', 'VESSEL SUFFERED A SECURITY INCIDENT AND ANCHORED IN 26-10N 056-10E.'),
    warning('2026-09-13T15:59:00Z', 'STRAIT OF HORMUZ', 'MARINE CASUALTY', 'M/V EL GAIA ON FIRE, ADRIFT AND SPILLING OIL IN 26-26.50N 056-30.10E.'),
    warning('2026-10-14T00:00:00Z', 'STRAIT OF HORMUZ', 'CONTAINER', 'CONTAINERS ADRIFT IN 26-16.80N 056-08.60E.'),
    warning('2026-10-01T00:00:00Z', 'RED SEA', 'MARINE CASUALTY', 'M/V FAR AWAY SUFFERED A SECURITY INCIDENT AND ANCHORED')
  ])
  assert.equal(events.length, 4)
  const cape = events.find(e => e.vessel === 'CAPE DAO')!
  assert.equal(cape.notices.length, 3)
  assert.equal(cape.area, 'Strait of Hormuz')
  assert.equal(cape.outcome, 'sank')
  assert.equal(cape.security, true)
  assert.deepEqual(cape.positions, [[56.4, 26.4], [56.4, 26.4], [56.79, 24.74]])
  const gaia = events.find(e => e.vessel === 'EL GAIA')!
  assert.equal(gaia.security, false)
  assert.equal(gaia.spill, true)
  const unnamed = events.filter(e => e.vessel == null)
  assert.equal(unnamed.length, 2)
  assert.equal(unnamed.find(e => e.outcome === 'sank')!.active, true)
  assert.equal(events[0].firstNotice, '2026-10-29T14:52:00Z')
})

test('weekly counts split damage, no damage, casualty and navigation warnings; pre-collection weeks are flagged', () => {
  const warnings = [
    ...CAPE_DAO,
    warning('2026-09-23T10:00:00Z', 'STRAIT OF HORMUZ', 'MARINE CASUALTY', 'M/V TREND SUFFERED A SECURITY INCIDENT AND ANCHORED'),
    warning('2026-09-22T10:00:00Z', 'STRAIT OF HORMUZ', 'MARINE CASUALTY', 'M/V EL GAIA ON FIRE, ADRIFT'),
    warning('2026-09-25T10:00:00Z', 'STRAIT OF HORMUZ', 'MINE', 'MINE REPORTED IN 26-24.58N 056-20.67E.')
  ]
  const rows = weeklyCounts(vesselEvents(warnings), warnings, '2026-10-29', 6, '2026-10-18T06:25:42+00:00')
  assert.equal(rows.length, 6)
  assert.equal(rows.at(-1)!.week, '2026-10-26')
  const week = rows.find(r => r.week === '2026-09-21')!
  assert.deepEqual({ ...week }, { week: '2026-09-21', securityDamage: 1, securityOther: 1, casualty: 1, warnings: 1, retained: true })
  // Cape Dao's later wreck notice belongs to its first-notice week, not 13 Oct.
  assert.equal(rows.find(r => r.week === '2026-10-12')!.securityDamage, 0)
  assert.equal(rows.find(r => r.week === '2026-10-12')!.retained, false)
  assert.equal(weekStart('2026-10-25'), '2026-10-19')
})

const row = (date: string, values: Partial<TransitRow> = {}): TransitRow => ({
  date,
  observed: true,
  provisional: false,
  revised: false,
  n_tanker: 40,
  n_container: 10,
  n_dry_bulk: 5,
  n_general_cargo: 5,
  n_roro: 1,
  n_total: 61,
  capacity_tanker: 2e6,
  n_tanker_7d: 40,
  n_tanker_30d: 40,
  n_total_7d: 61,
  n_total_30d: 61,
  capacity_tanker_7d: 2e6,
  n_tanker_7d_yoy_pct: null,
  ...values
})

test('transit summary: preceding periods, pre-disruption baseline and year-ago reference', () => {
  const start = '2026-03-01'
  const rows: TransitRow[] = []
  for (let d = addDays(start, -365); d <= '2026-10-18'; d = addDays(d, 1)) {
    rows.push(d < start ? row(d) : row(
      d,
      {
        n_tanker: 1,
        n_total: 4,
        capacity_tanker: 1e4,
        n_tanker_7d: d >= '2026-10-12' ? 0.5 : 1,
        n_tanker_30d: 1,
        n_total_7d: 4,
        capacity_tanker_7d: 1e4,
        n_tanker_7d_yoy_pct: -98.75
      }
    ))
  }
  const s = transitSummary(rows, start)!
  assert.equal(s.latest.date, '2026-10-18')
  assert.equal(s.baseline!.from, '2025-03-01')
  const near = (a: number | null, b: number) => assert.ok(a != null && Math.abs(a - b) < 1e-9, `${a} ≉ ${b}`)
  near(s.tankerBaseline.reference, 40)
  near(s.tankerBaseline.pct, (0.5 / 40 - 1) * 100)
  assert.equal(s.tanker7d.reference, 1)
  assert.equal(s.tanker7d.pct, -50)
  near(s.tankerYoy.reference, 40)
  near(s.capacityBaseline.reference, 2e6)
  // A missing day inside the baseline year leaves the baseline empty instead of averaging a partial year.
  const gapped = rows.map(r => r.date === '2025-06-01' ? { ...r, observed: false, n_tanker: null } : r)
  assert.equal(transitSummary(gapped, start)!.tankerBaseline.reference, null)
  assert.equal(transitSummary([], start), null)
  assert.equal(transitSummary(rows, null)!.baseline, null)
})

test('duplicate NGA notices count once; repeated mentions of one vessel stay one event', () => {
  const [first, second, wreck] = CAPE_DAO
  // The same record delivered twice (overlapping snapshots) and a re-broadcast mentioning the vessel again.
  const events = vesselEvents([first, { ...first }, second, second, wreck])
  assert.equal(events.length, 1)
  assert.equal(events[0].notices.length, 3)
  const weeks = weeklyCounts(events, [first, first, second, wreck], '2026-10-29', 6, null)
  assert.equal(weeks.reduce((n, w) => n + w.securityDamage + w.securityOther + w.casualty, 0), 1)
})

test('missing PortWatch days are gaps, published zeros are counts', () => {
  const rows = ['2026-10-12', '2026-10-13', '2026-10-14', '2026-10-15', '2026-10-16', '2026-10-17', '2026-10-18']
    .map(d => row(d, { n_tanker: d === '2026-10-17' ? 0 : 1, n_total: d === '2026-10-17' ? 0 : 3 }))
  // A published zero is an observation: the 7-day mean includes it.
  assert.equal(windowMean(rows, 'n_tanker', '2026-10-12', '2026-10-18'), 6 / 7)
  // A day with no PortWatch row is not zero: the window is incomplete and the mean is withheld.
  const gapped = rows.map(r => r.date === '2026-10-15' ? { ...r, observed: false, n_tanker: null, n_total: null } : r)
  assert.equal(windowMean(gapped, 'n_tanker', '2026-10-12', '2026-10-18'), null)
  const fresh = transitFreshness({
    rows: gapped,
    lastDate: '2026-10-18',
    lastSuccessAt: '2026-10-20T06:00:00Z',
    sourceUpdatedAt: '2026-10-20T05:00:00Z',
    provisionalDays: 14,
    freshnessDays: 14
  },
    Date.parse('2026-10-21T00:00:00Z'))
  assert.deepEqual(fresh.missingDays, ['2026-10-15'])
  assert.deepEqual(fresh.allZeroDays, ['2026-10-17'])
})

test('provisional window and revised days are reported, not altered', () => {
  const rows: TransitRow[] = []
  for (let d = '2026-09-20'; d <= '2026-10-18'; d = addDays(
    d,
    1
  )) rows.push(row(
    d,
    {
      provisional: d >= '2026-10-05',
      revised: d === '2026-10-10' || d === '2026-10-11'
    }
  ))
  const fresh = transitFreshness(
    {
      rows,
      lastDate: '2026-10-18',
      lastSuccessAt: '2026-10-20T06:00:00Z',
      sourceUpdatedAt: '',
      provisionalDays: 14,
      freshnessDays: 14
    },
    Date.parse('2026-10-21T00:00:00Z')
  )
  assert.equal(fresh.provisionalFrom, '2026-10-05')
  assert.equal(fresh.revisedDays, 2)
  // Provisional values are used exactly as published.
  assert.equal(transitSummary(rows, null)!.latest.n_tanker, 40)
})

test('source publication lag is distinguished from collector lag', () => {
  const rows = [row('2026-10-18')]
  const base = { rows, lastDate: '2026-10-18', sourceUpdatedAt: '2026-10-20T10:51:40Z', provisionalDays: 14, freshnessDays: 14 }
  // Fetched two days after the newest day, checked soon after: current.
  const current = transitFreshness({ ...base, lastSuccessAt: '2026-10-20T12:00:00Z' }, Date.parse('2026-10-22T00:00:00Z'))
  assert.equal(current.state, 'current')
  assert.equal(current.sourceLagDays, 2)
  assert.equal(current.collectorAgeDays, 1)
  // Our last fetch is older than a weekly cycle: the collector is behind, whatever upstream has.
  const behind = transitFreshness({ ...base, lastSuccessAt: '2026-10-20T12:00:00Z' }, Date.parse('2026-10-20T12:00:00Z') + 9 * DAY)
  assert.equal(behind.state, 'collector_stale')
  // Fetched yesterday, but PortWatch's newest day was already 20 days old: upstream lag.
  const lag = transitFreshness({ ...base, lastSuccessAt: '2026-11-06T12:00:00Z' }, Date.parse('2026-11-07T00:00:00Z'))
  assert.equal(lag.state, 'source_lag')
  assert.equal(lag.sourceLagDays, 19)
  assert.equal(transitFreshness({ ...base, lastSuccessAt: '' }, Date.parse('2026-10-22T00:00:00Z')).state, 'collector_stale')
})

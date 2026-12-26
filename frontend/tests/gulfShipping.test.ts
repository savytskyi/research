import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  addDays, baselineMean, baselineWindows, buildEntity, calendar, disjointUnion, GROUP, incrementalRows, monthlyMeans, normalizedRows, partnerPanel,
  collectionIssue, collectorUpdatedAt, flagFor, GAP_SUFFIX, HORMUZ, METRIC_LABEL, pctOfNormal, portGroups, qualityFlags, reading, rolling7, saudiCrossCheck, splitAtGap, strictSum, summaryView,
  type DailyRow, type GulfShippingResponse, type PortMeta, type SaudiCrossCheck, type ShippingEntity, type ShippingMetric
} from '../shared/lib/gulfShipping.ts'
import { freshnessSummary } from '../src/lib/sourceFreshness.ts'

const days = (from: string, values: Array<number | null>, field = 'v'): DailyRow[] =>
  values.map((v, i) => ({ date: addDays(from, i), observed: v != null, provisional: false, values: { [field]: v } }))

// PortWatch disruption rows as committed on 2026-11-10 (event names, start dates, monitored chokepoints verbatim).
const EVENTS = [
  { event_type: 'OT', event_name: 'HORMUZ-26', from_at: '2026-03-01T00:00:00', monitored_chokepoints: 'chokepoint6' },
  { event_type: 'OT', event_name: 'RED SEA TENSIONS', from_at: '2023-12-16T00:00:00', monitored_chokepoints: 'chokepoint4;chokepoint1;chokepoint7' },
  { event_type: 'OT', event_name: 'RESTRICTIONS PANAMA CANAL', from_at: '2023-11-03T00:00:00', monitored_chokepoints: 'chokepoint2' },
  { event_type: 'TC', event_name: 'STORM', from_at: '2026-05-01T00:00:00', monitored_chokepoints: 'chokepoint6' }
]

test('baseline windows are the 365 days before PortWatch’s own Hormuz and Red Sea events', () => {
  const [hormuz, redSea] = baselineWindows(EVENTS)
  assert.deepEqual(
    { ...hormuz },
    {
      id: 'pre_hormuz',
      label: 'Pre-Hormuz year',
      event: 'HORMUZ-26',
      eventStart: '2026-03-01',
      from: '2025-03-01',
      to: '2026-02-28'
    }
  )
  assert.equal(redSea.event, 'RED SEA TENSIONS')
  assert.deepEqual([redSea.from, redSea.to], ['2022-12-16', '2023-12-15'])
  assert.deepEqual(baselineWindows([]), [])
})

test('calendar inserts missing days as unobserved, never zero', () => {
  const rows = calendar([days('2026-01-01', [5])[0], days('2026-01-04', [7])[0]])
  assert.deepEqual(
    rows.map(r => [
      r.date,
      r.observed,
      r.values.v ?? null
    ]),
    [
      [
        '2026-01-01',
        true,
        5
      ],
      [
        '2026-01-02',
        false,
        null
      ],
      [
        '2026-01-03',
        false,
        null
      ],
      [
        '2026-01-04',
        true,
        7
      ]
    ]
  )
})

test('7-day mean needs all seven days; a published zero counts, a missing day blanks it', () => {
  const rows = days('2026-01-01', [1, 2, 3, 4, 5, 6, 7, 0, null, 3])
  const m = rolling7(rows, 'v')
  assert.equal(m[5], null)
  assert.equal(m[6], 4)
  assert.equal(m[7], (2 + 3 + 4 + 5 + 6 + 7 + 0) / 7)
  assert.deepEqual(m.slice(8), [null, null])
})

test('strict group sums blank a day when any reporting member is missing it', () => {
  const a = days('2026-01-01', [1, 2, 3])
  const b = days('2026-01-01', [10, null, 30])
  const late = days('2026-01-02', [100, 100]) // starts reporting on day 2: not expected on day 1
  const sum = strictSum([a, b, late], ['v'])
  assert.deepEqual(sum.map(r => [r.date, r.values.v, r.reporting, r.expected]), [
    ['2026-01-01', 11, 2, 2], ['2026-01-02', null, 2, 3], ['2026-01-03', 133, 3, 3]
  ])
  assert.equal(sum[1].observed, false)
})

test('baseline mean requires 90% coverage of the window', () => {
  const full = days('2025-01-01', Array.from({ length: 10 }, (_, i) => i + 1))
  assert.deepEqual(baselineMean(full, 'v', '2025-01-01', '2025-01-10'), { mean: 5.5, days: 10, expected: 10 })
  const gappy = days('2025-01-01', [1, 2, null, 4, 5, 6, 7, 8, 9, 10])
  assert.equal(baselineMean(gappy, 'v', '2025-01-01', '2025-01-10')?.days, 9)
  const thin = days('2025-01-01', [1, null, null, 4, 5, 6, 7, 8, 9, 10])
  assert.equal(baselineMean(thin, 'v', '2025-01-01', '2025-01-10'), null)
  assert.equal(pctOfNormal(2, { mean: 0, days: 10, expected: 10 }), null)
  assert.equal(pctOfNormal(null, { mean: 4, days: 10, expected: 10 }), null)
})

/** 380 days at 40/day ending the day before the event, then 28 days at 2/day with a missing day. */
function hormuzLike() {
  const windows = baselineWindows(EVENTS).filter(w => w.id === 'pre_hormuz')
  const before = Array.from({ length: 380 }, () => 40)
  const after = Array.from({ length: 28 }, (_, i) => i === 10 ? null : 2)
  const rows = days(addDays('2026-03-01', -380), [...before, ...after], 'n_tanker')
  return buildEntity(
    {
      id: 'chokepoint6',
      label: 'Strait of Hormuz',
      kind: 'chokepoint',
      note: '',
      members: []
    },
    rows,
    { tanker: 'n_tanker' },
    windows,
    '2026-01-01'
  )
}

test('readings: latest 7-day mean, % of normal and change vs the week before', () => {
  const e = hormuzLike()
  assert.equal(e.lastDate, '2026-03-28')
  assert.equal(e.baselines.pre_hormuz?.tanker?.mean, 40)
  const r = reading(e, 'tanker', 'pre_hormuz')!
  assert.equal(r.date, '2026-03-28')
  assert.equal(r.mean7, 2)
  assert.equal(r.pct, 5)
  assert.equal(r.daily, 2)
  // 7 days earlier (21 Mar): window 15–21 Mar, after the missing 11 Mar, so a complete 2/day.
  assert.equal(r.prior7, 2)
  assert.equal(r.change, 0)
  assert.equal(r.pctChangePp, 0)
  assert.equal(r.thin, false)
  assert.equal(reading(e, 'tanker', 'pre_red_sea')?.pct, null) // no such window supplied
})

test('the day after a missing day has no 7-day mean for a week; reading falls back to the last complete one', () => {
  const rows = days('2026-01-01', [...Array.from({ length: 14 }, () => 3), null])
  const e = buildEntity({ id: 'x', label: 'x', kind: 'ports', note: '', members: [] }, rows, { calls: 'v' }, [], '2026-01-01')
  const r = reading(e, 'calls', 'pre_hormuz')!
  assert.equal(r.date, '2026-01-14')
  assert.equal(r.baseline, null)
  assert.equal(r.pct, null)
  assert.equal(r.prior7, 3)
})

test('normalized chart rows: one column per entity, % of its own baseline, provisional flagged', () => {
  const e = hormuzLike()
  const rows = normalizedRows([e], 'tanker', 'pre_hormuz', '2026-02-27')
  assert.equal(rows[0].date, '2026-02-27')
  assert.equal(rows[0].chokepoint6, 100)
  const mar28 = rows.find(r => r.date === '2026-03-28')!
  assert.equal(mar28.chokepoint6, 5)
  // 7-day means that include the missing 11 Mar are blank, never 0%.
  assert.equal(rows.find(r => r.date === '2026-03-14')!.chokepoint6, null)
  assert.equal(normalizedRows([e], 'calls', 'pre_hormuz', '2026-01-01').length, 0)
})

test('thin baselines are flagged so a single vessel does not read as a recovery', () => {
  const rows = days(addDays('2026-03-01', -365), [...Array.from({ length: 365 }, (_, i) => i % 8 === 0 ? 1 : 0), 1, 1, 1, 1, 1, 1, 1], 'v')
  const windows = baselineWindows(EVENTS).filter(w => w.id === 'pre_hormuz')
  const e = buildEntity({ id: 'irn', label: 'Iran', kind: 'ports', note: '', members: [] }, rows, { calls: 'v' }, windows, '2026-01-01')
  const r = reading(e, 'calls', 'pre_hormuz')!
  assert.ok(r.thin)
  assert.ok(r.pct! > 700)
})

test('daily values are kept only for the recent tail; 7-day means for the whole range', () => {
  const e = hormuzLike()
  const first = e.points[0]
  assert.equal(first.date, '2026-01-01')
  assert.equal('tanker' in first, false)
  assert.equal(first.tanker_7d, 40)
  assert.equal(e.points.at(-1)!.tanker, 2)
})

test('port groups follow the configured role and region; Yanbu and Fujairah are separate bypass outlets', () => {
  const p = (entity_id: string, iso3: string, role: string, region_id: string, entity_name = entity_id): PortMeta => ({
    entity_id,
    entity_name,
    iso3,
    role,
    region_id
  })
  const ports = [
    p('port1091', 'SAU', 'crude_export', 'persian_gulf', 'Ras Tanura'), p('port526', 'SAU', 'crude_export', 'persian_gulf', 'Juaymah'),
    p('port24', 'SAU', 'mixed', 'persian_gulf', 'Jubail'), p('port570', 'SAU', 'crude_export', 'red_sea', 'Yanbu (King Fahd Port)'),
    p('port1408', 'SAU', 'mixed', 'red_sea', 'Yanbu (Yanbu city)'), p('port743', 'KWT', 'crude_export', 'persian_gulf'),
    p('port2164', 'IRN', 'crude_export', 'persian_gulf', 'Kharg Island'), p('port362', 'ARE', 'product_hub', 'gulf_of_oman', 'Fujairah'),
    p('port2130', 'EGY', 'crude_export', 'red_sea', 'Ras Gharib')
  ]
  const groups = portGroups(ports)
  const ids = (id: string) => groups.find(g => g.id === id)?.members.map(m => m.entity_id)
  assert.deepEqual(ids('gulf_export'), ['port1091', 'port526', 'port743', 'port2164'])
  assert.deepEqual(ids('gulf_export:SAU'), ['port1091', 'port526'])
  assert.deepEqual(ids('saudi_red_sea'), ['port570', 'port1408'])
  assert.deepEqual(ids('uae_fujairah'), ['port362'])
  assert.match(groups.find(g => g.id === 'gulf_export:IRN')!.note, /AIS-dark/)
  assert.match(groups.find(g => g.id === 'gulf_export')!.note, /AIS-dark/)
  // Combined = Gulf crude terminals + Yanbu only: no Fujairah, no mixed Gulf port, no Egyptian/Sudanese Red Sea terminal.
  assert.deepEqual(ids(GROUP.combined), ['port1091', 'port526', 'port743', 'port2164', 'port570', 'port1408'])
})

test('combined groups refuse overlapping terminals instead of double counting', () => {
  const p = (entity_id: string): PortMeta => ({ entity_id, entity_name: entity_id, iso3: 'SAU', role: 'crude_export', region_id: 'persian_gulf' })
  assert.throws(() => disjointUnion([p('a'), p('b')], [p('b')]), /Overlapping terminal groups: b/)
  assert.deepEqual(disjointUnion([p('a')], []), [])
})

test('incremental activity is the 7-day mean minus normal, blank where the mean is blank', () => {
  const e = hormuzLike()
  const r = reading(e, 'tanker', 'pre_hormuz')!
  assert.equal(r.incremental, -38)
  const rows = incrementalRows([e], 'tanker', 'pre_hormuz', '2026-02-27')
  assert.equal(rows[0].chokepoint6, 0)
  assert.equal(rows.find(x => x.date === '2026-03-28')!.chokepoint6, -38)
  assert.equal(rows.find(x => x.date === '2026-03-14')!.chokepoint6, null)
})

test('coverage counts missing days against the dataset last date, so a member that stopped publishing shows', () => {
  const rows = days('2026-01-01', [...Array.from({ length: 40 }, () => 3), null, 3])
  const e = buildEntity({ id: 'x', label: 'x', kind: 'ports', note: '', members: [] }, rows, { calls: 'v' }, [], '2026-01-01', addDays('2026-01-01', 44))
  assert.equal(e.lastDate, addDays('2026-01-01', 41))
  assert.equal(e.coverage.missing30, 4) // one gap inside the series + three days after its last observation
})

test('a port is silent only when all vessel classes stay near zero for weeks (28-day rate under 15% of normal)', () => {
  const windows = baselineWindows(EVENTS).filter(w => w.id === 'pre_hormuz')
  const before = Array.from({ length: 365 }, () => 4)
  const mk = (after: number[]) => buildEntity({ id: 'y', label: 'Yanbu', kind: 'ports', note: '', members: [] },
    days(addDays('2026-03-01', -365), [...before, ...after], 'all'), { all_calls: 'all' }, windows, '2026-01-01')
  const silent = mk([...Array.from({ length: 30 }, () => 4), ...Array.from({ length: 60 }, () => 0)])
  assert.equal(silent.coverage.silentSince, addDays('2026-03-01', 30))
  const brief = mk([...Array.from({ length: 80 }, () => 4), ...Array.from({ length: 10 }, () => 0)])
  assert.equal(brief.coverage.silentSince, null)
  const quiet = mk(Array.from({ length: 90 }, (_, i) => i % 3 === 0 ? 2 : 1))
  assert.equal(quiet.coverage.silentSince, null)
})

test('monthly means are strict: one unobserved day blanks the month', () => {
  const rows = days('2026-01-01', [...Array.from({ length: 31 }, () => 10), ...Array.from({ length: 28 }, (_, i) => i === 3 ? null : 5)])
  const m = monthlyMeans(rows, 'v')
  assert.equal(m.get('2026-01'), 10)
  assert.equal(m.get('2026-02'), null)
  assert.equal(monthlyMeans(days('2026-03-01', [1, 2]), 'v').get('2026-03'), null) // partial month
})

test('partner panel keeps reporters present in every month and drops members of a reported aggregate', () => {
  const pair = (cp: string, period: string, t: number, withinAggregate: string | null = null) => ({ dir: 'out', cp, period, importer: { t }, withinAggregate })
  const pairs = [
    pair('JP', '2026-01', 10), pair('JP', '2026-02', 20), pair('EU27_2020', '2026-01', 5), pair('EU27_2020', '2026-02', 6),
    pair('ES', '2026-01', 1, 'EU27_2020'), pair('ES', '2026-02', 1, 'EU27_2020'), pair('IN', '2026-01', 7),
    { dir: 'in', cp: 'CN', period: '2026-01', importer: { t: 99 }, withinAggregate: null }
  ]
  const p = partnerPanel(pairs, ['2026-01', '2026-02'])
  assert.deepEqual(p.panel, ['EU27_2020', 'JP'])
  assert.deepEqual([...p.totals], [['2026-01', 15], ['2026-02', 26]])
})

test('Saudi cross-check: PortWatch near zero while JODI holds up is an AIS gap, not a confirmed stop', () => {
  const months = ['2025-03', '2025-04', '2025-05', '2025-06', '2025-07', '2025-08', '2025-09', '2025-10', '2025-11', '2025-12', '2026-01', '2026-02']
  const base = (v: number) => new Map<string, number | null>(months.map(k => [k, v]))
  const window = { from: '2025-03-01', to: '2026-02-28' }
  const gulf = base(500), yanbu = base(100), jodi = new Map(months.map(k => [k, 6000]))
  gulf.set('2026-08', 20)
  yanbu.set('2026-08', 4)
  jodi.set('2026-08', 4400)
  gulf.set('2026-09', 30)
  yanbu.set('2026-09', null) // a gap day in Yanbu: no PortWatch month
  const gap = saudiCrossCheck({ saudiGulf: gulf, yanbu, jodi, partner: null, window, since: '2025-03' })
  assert.equal(gap.status, 'ais_gap_suspected')
  assert.equal(gap.basisMonth, '2026-08')
  assert.equal(gap.months.find(m => m.month === '2026-08')!.pwPct, 4)
  assert.equal(gap.months.find(m => m.month === '2026-09')!.pwPct, null)
  assert.match(gap.detail, /not a confirmed stop/)
  jodi.set('2026-08', 600) // official exports collapsed too: PortWatch agrees
  assert.equal(saudiCrossCheck({ saudiGulf: gulf, yanbu, jodi, partner: null, window, since: '2025-03' }).status, 'consistent')
  assert.equal(saudiCrossCheck({ saudiGulf: gulf, yanbu, jodi, partner: null, window: null, since: '2025-03' }).status, 'insufficient')
})

// ---------------------------------------------------------------------------------------------------------------
// Final review (2026-11-14): Yanbu gap propagation, "Updated" from the collector, page/summary parity

const member = (id: string) => ({ id, name: id })
const entity = (id: string, members: string[], points: ShippingEntity['points'] = [], silentSince: string | null = null, metrics: ShippingMetric[] = ['calls']): ShippingEntity => ({
  id,
  label: id,
  kind: 'ports',
  note: '',
  members: members.map(member),
  metrics,
  baselines: {},
  lastDate: points.at(-1)?.date ?? '',
  coverage: { missing30: 0, silentSince },
  points
})
const gapCheck = { status: 'ais_gap_suspected', basisMonth: '2026-08', detail: 'JODI 68%', months: [], panel: [], window: null } as SaudiCrossCheck

test('the Yanbu AIS-gap flag reaches every group containing Yanbu (Combined), and nothing else', () => {
  const ports = [
    entity(GROUP.gulf, ['rt', 'ju']), entity(GROUP.yanbu, ['y1', 'y2'], [], '2026-07-23'), entity(GROUP.fujairah, ['fj']),
    entity(GROUP.combined, ['rt', 'ju', 'y1', 'y2']), entity('partial', ['y1'])
  ]
  const flags = qualityFlags(ports, gapCheck)
  assert.deepEqual(flags.map(f => [f.entityId, f.since, f.inherited]), [[GROUP.yanbu, '2026-07-23', false], [GROUP.combined, '2026-07-23', true]])
  assert.match(flags[1].detail, /may be understated/)
  assert.equal(flagFor(flags, GROUP.combined, '2026-07-22'), null)
  assert.equal(flagFor(flags, GROUP.combined, '2026-11-06')?.inherited, true)
  // No gap verdict, no flags; no silence date falls back to the basis month.
  assert.deepEqual(qualityFlags(ports, { ...gapCheck, status: 'consistent' }), [])
  assert.equal(qualityFlags([entity(GROUP.yanbu, ['y1'])], gapCheck)[0].since, '2026-08-01')
})

test('dashed gap split keeps published values and joins the two segments at one point', () => {
  const rows = [{ date: '2026-07-21', c: 90 }, { date: '2026-07-22', c: 80 }, { date: '2026-07-23', c: 30 }, { date: '2026-07-24', c: null }]
  const out = splitAtGap(rows, ['c'], '2026-07-23')
  assert.deepEqual(out.map(r => [r.c, (r as Record<string, unknown>)[`c${GAP_SUFFIX}`]]), [[90, null], [80, 80], [null, 30], [null, null]])
  assert.equal(splitAtGap(rows, ['c'], null), rows)
  assert.equal(splitAtGap(rows, ['c'], '2026-12-01'), rows)
})

const response = (ports: ShippingEntity[], flags = qualityFlags(ports, gapCheck)): GulfShippingResponse => ({
  loadedAt: '', error: null, attribution: '', windows: [], provisionalDays: 14, freshnessDays: 14,
  datasets: { chokepoints: { lastDate: '2026-11-08', lastSuccessAt: '2026-11-10T15:18:53+00:00', sourceUpdatedAt: '2026-11-10T11:17:02+00:00' },
    ports: { lastDate: '2026-11-06', lastSuccessAt: '2026-11-10T15:18:08+00:00', sourceUpdatedAt: '2026-11-10T11:36:30+00:00' } },
  chokepoints: [], ports, crossCheck: gapCheck, crossCheckError: null, flags
})

test('"Updated" is the PortWatch collector success time, omitted when unknown, never the source edit time', () => {
  const data = response([])
  assert.equal(collectorUpdatedAt(data), '2026-11-10T15:18:08+00:00')
  assert.equal(collectorUpdatedAt({ ...data, datasets: { ...data.datasets, ports: { ...data.datasets.ports, lastSuccessAt: '' } } }), '')
  const source = { last_updated: null, data_through: '2026-11-06', publication: null } as unknown as Parameters<typeof freshnessSummary>[0]
  const now = Date.parse('2026-11-14T12:00:00Z')
  assert.match(freshnessSummary(source, now, '2026-11-10T15:18:08+00:00'), /^Updated: \d+ ?d/)
  assert.ok(!/Updated/.test(freshnessSummary(source, now, '')))
  assert.match(freshnessSummary(source, now), /^Updated: Unknown/) // other pages unchanged
})

test('a failed PortWatch collection is reported as stale data with missing (not zero) newer days', () => {
  const ports = response([]).datasets.ports
  assert.equal(collectionIssue(ports), null) // status unknown (older generation)
  assert.equal(collectionIssue({ ...ports, status: 'ok' }), null)
  assert.equal(collectionIssue({ ...ports, status: 'partial' }), null) // window collected, full reconcile deferred
  assert.equal(collectionIssue({ ...ports, status: 'failed', lastAttemptAt: '2026-11-17T18:00:57+00:00' }),
    'latest PortWatch collection failed on 2026-11-17; data through 2026-11-06, newer days not collected yet (missing, not zero)')
  assert.deepEqual(
    summaryView({
      ...response([]),
      datasets: {
        ...response([]).datasets,
        ports: {
          ...ports,
          status: 'failed'
        }
      }
    }).datasets.ports.status,
    'failed'
  )
})

test('Market Pulse summary gives the same readings, baselines, groups and flags as the full page', () => {
  // 120 days of a combined group whose last 30 days have no 7-day mean (missing recent days).
  const pts = Array.from({ length: 120 }, (_, i) => {
    const date = addDays('2026-07-01', i)
    return { date, provisional: i > 105, calls: 5 + (i % 7), calls_7d: i < 90 ? 5 + (i % 11) / 2 : null, loading_7d: i < 100 ? 1000 + i : null }
  })
  const base = { mean: 10, days: 365, expected: 365 }
  const mk = (id: string, members: string[], silent: string | null = null) => ({
    ...entity(
      id,
      members,
      pts,
      silent,
      [
        'calls',
        'loading'
      ]
    ),
    baselines: { pre_hormuz: {
        calls: base,
        loading: {
          ...base,
          mean: 2000
        }
      } }
  })
  const full = response([mk(GROUP.gulf, ['rt']), mk(GROUP.yanbu, ['y1'], '2026-07-23'), mk(GROUP.combined, ['rt', 'y1'])])
  const summary = summaryView(full)
  assert.ok(summary.ports[0].points.length < full.ports[0].points.length)
  for (const e of full.ports) {
    const s = summary.ports.find(x => x.id === e.id)!
    assert.deepEqual(s.members, e.members)
    assert.deepEqual(s.baselines, e.baselines)
    assert.deepEqual(s.coverage, e.coverage)
    for (const m of e.metrics) assert.deepEqual(reading(s, m, 'pre_hormuz'), reading(e, m, 'pre_hormuz'), `${e.id} ${m}`)
  }
  assert.deepEqual(summary.flags, full.flags)
  assert.deepEqual(summary.windows, full.windows)
  assert.deepEqual(summary.datasets, full.datasets)
})

// ---------------------------------------------------------------------------------------------------------------
// AIS coverage (2026-11-16): Hormuz AIS-visible transits are qualified, never read as a physical flow percentage

const hormuzAt = (tanker7d: number) => ({
  ...entity(HORMUZ, [HORMUZ], [{ date: '2026-11-08', provisional: false, tanker: 1, tanker_7d: tanker7d }], null, ['tanker']),
  kind: 'chokepoint' as const, baselines: { pre_hormuz: { tanker: { mean: 48, days: 365, expected: 365 } } }
})
const hormuzWindows = baselineWindows(EVENTS)

test('Hormuz far below normal carries an AIS-undercoverage flag; values and Yanbu flags unchanged', () => {
  const ports = [entity(GROUP.yanbu, ['y1'], [], '2026-07-23'), entity(GROUP.combined, ['rt', 'y1'])]
  const hormuz = hormuzAt(1)
  const flags = qualityFlags(ports, gapCheck, [hormuz], hormuzWindows)
  assert.deepEqual(flags.map(f => [f.entityId, f.kind, f.since]), [
    [
      HORMUZ,
      'ais_undercoverage_suspected',
      '2026-03-01'
    ],
    [
      GROUP.yanbu,
      'ais_gap_suspected',
      '2026-07-23'
    ],
    [
      GROUP.combined,
      'ais_gap_suspected',
      '2026-07-23'
    ]
  ])
  const f = flags[0]
  assert.match(f.detail, /2\.1% of pre-disruption normal/)
  assert.match(f.detail, /not an equivalent reduction in physical oil flows and not a confirmed closure/)
  assert.match(f.detail, /no corrected volume/)
  assert.ok(!/barrel|mb\/d|kb\/d/.test(f.detail))
  // The reading itself is untouched: still 2.1% of normal, as published.
  assert.equal(reading(hormuz, 'tanker', 'pre_hormuz')?.pct?.toFixed(1), '2.1')
  // Charts dash only the Yanbu gap: a kind filter keeps the Hormuz flag out of the dashed-line lookup.
  assert.equal(flagFor(flags, HORMUZ, undefined, 'ais_gap_suspected'), null)
  assert.equal(flagFor(flags, HORMUZ, '2026-11-08', 'ais_undercoverage_suspected'), f)
  assert.deepEqual(qualityFlags(ports, gapCheck), flags.slice(1)) // callers without chokepoints are unchanged
})

test('no Hormuz flag near normal or without a pre-Hormuz baseline', () => {
  assert.deepEqual(qualityFlags([], null, [hormuzAt(30)], hormuzWindows), []) // 62.5% of normal
  assert.deepEqual(qualityFlags([], null, [hormuzAt(1)], []), [])
  assert.deepEqual(qualityFlags([], null, [{ ...hormuzAt(1), baselines: {} }], hormuzWindows), [])
})

test('the Hormuz flag reaches the Market Pulse summary and the headline label says AIS-visible', () => {
  const full = { ...response([]), chokepoints: [hormuzAt(1)], flags: qualityFlags([], null, [hormuzAt(1)], hormuzWindows) }
  assert.deepEqual(summaryView(full).flags, full.flags)
  assert.equal(METRIC_LABEL.tanker, 'AIS-visible tanker transits (both directions)')
})

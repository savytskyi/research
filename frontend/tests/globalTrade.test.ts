import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  basketHistory, basketMembers, changePercentile, changes, counterpartHistory, identifiedTotal, inRange, mirrorCoverage,
  monthlyVolumeToKbd, monthRange, netSeries, pairRows, rangeStart, referenceMonth, reportingStatus, seasonalYears, shiftPeriod, suspectZero,
  touchesSuspectZero,
  type MonthSeries
} from '../shared/lib/globalTrade.ts'
import { indexJodiFlow, loadGlobalTrade, metricOverview, METRICS, orientPairs, relevanceGroup } from '../server/trade/globalTrade.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const series = (values: Record<string, number>): MonthSeries => new Map(Object.entries(values).map(([period, value]) => [period, { value, assessment: 1 }]))
const months = (start: string, values: number[]) => Object.fromEntries(values.map((value, k) => [shiftPeriod(start, k), value]))

test('periods shift across years and ranges are inclusive', () => {
  assert.equal(shiftPeriod('2026-01', -1), '2025-12')
  assert.equal(shiftPeriod('2025-12', 13), '2027-01')
  assert.deepEqual(monthRange('2025-11', '2026-02'), ['2025-11', '2025-12', '2026-01', '2026-02'])
  assert.deepEqual(monthRange('2026-02', '2026-01'), [])
  assert.equal(rangeStart('2026-08', '1Y'), '2025-09')
  assert.equal(rangeStart('2026-08', 'ALL'), null)
  assert.deepEqual(inRange([{ period: '2024-01' }, { period: '2025-09' }, { period: '2026-08' }], '1Y').map(r => r.period), ['2025-09', '2026-08'])
})

test('unit normalization: volume to kb/d, never from mass', () => {
  // 31 days of 1,000,000 bbl is 32.258 kb/d; a cubic metre is 6.2898 bbl exactly by definition.
  assert.ok(Math.abs(monthlyVolumeToKbd(1_000_000, 'bbl', '2026-01')! - 32.258) < 0.001)
  assert.ok(Math.abs(monthlyVolumeToKbd(1_000_000, 'm3', '2026-02')! - 1_000_000 * 6.289810770432105 / 28 / 1000) < 1e-9)
  assert.equal(monthlyVolumeToKbd(5, 'tonnes', '2026-01'), null)
})

test('changes need every input month; 3M compares two complete three-month averages; pct needs a positive base', () => {
  const data = series(months('2025-01', [100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200, 210, 220]))
  const get = (p: string) => data.get(p)?.value ?? null
  const result = changes(get, '2026-01')
  assert.equal(result.d1, 10)
  assert.equal(result.d3, (210 + 200 + 220) / 3 - (190 + 180 + 170) / 3)
  assert.equal(result.d12, 120)
  assert.equal(result.d12Pct, 120)
  data.delete('2025-09')
  assert.equal(changes(get, '2026-01').d3, null)
  const zero = series({ '2025-01': 0, '2026-01': 5 })
  assert.equal(changes(p => zero.get(p)?.value ?? null, '2026-01').d12Pct, null)
})

test('percentile of a change against the country history needs 36 earlier changes', () => {
  const flat = Array.from({ length: 60 }, (_, k) => 100 + (k % 2))
  const data = series(months('2021-01', [...flat, 200]))
  const get = (p: string) => data.get(p)?.value ?? null
  const last = shiftPeriod('2021-01', 60)
  assert.equal(changePercentile(get, last, 1), 100)
  const short = series(months('2025-01', [100, 101, 102, 200]))
  assert.equal(changePercentile(p => short.get(p)?.value ?? null, '2025-04', 1), null)
})

test('a zero after a large series is a suspect placeholder; zeros in a small or zero series are not', () => {
  const venezuela = series({
    ...months(
      '2024-01',
      Array.from(
        { length: 12 },
        () => 600
      )
    ),
    ...months(
      '2025-01',
      Array.from(
        { length: 12 },
        () => 0
      )
    ),
    '2026-01': 855
  })
  const get = (p: string) => venezuela.get(p)?.value ?? null
  assert.equal(suspectZero(get, '2025-07'), true)
  assert.equal(touchesSuspectZero(get, '2026-01'), true)
  const small = series(months('2024-01', [...Array.from({ length: 12 }, () => 10), 0]))
  assert.equal(suspectZero(p => small.get(p)?.value ?? null, '2025-01'), false)
  const never = series(months('2024-01', Array.from({ length: 13 }, () => 0)))
  assert.equal(suspectZero(p => never.get(p)?.value ?? null, '2025-01'), false)
})

test('ranking month skips an early-reporter month but not a slow drift', () => {
  const counts = new Map([['2026-04', 60], ['2026-05', 59], ['2026-06', 58], ['2026-07', 58], ['2026-08', 47]])
  assert.equal(referenceMonth(counts, '2026-08'), '2026-07')
  assert.equal(referenceMonth(new Map([['2026-07', 10], ['2026-08', 10]]), '2026-08'), '2026-08')
  assert.equal(reportingStatus('2026-07', '2026-07'), 'current')
  assert.equal(reportingStatus('2026-04', '2026-07'), 'lagging')
  assert.equal(reportingStatus('2026-03', '2026-07'), 'stale')
  assert.equal(reportingStatus(null, '2026-07'), 'none')
})

test('basket: only full reporters, and no month is partially summed', () => {
  const all = new Map([
    ['AA', series(months('2026-01', [1, 2, 3]))],
    ['BB', series(months('2026-01', [10, 20, 30]))],
    ['CC', series({ '2026-01': 100, '2026-03': 300 })]
  ])
  assert.deepEqual(basketMembers(all, '2026-03', 3), ['AA', 'BB'])
  assert.deepEqual(basketHistory(all, ['AA', 'BB'], '2026-01', '2026-03').map(p => p.value), [11, 22, 33])
  assert.deepEqual(basketHistory(all, ['AA', 'CC'], '2026-01', '2026-03').map(p => p.value), [101, null, 303])
})

test('metric overview ranks only countries with the month and lists the rest with their last report', () => {
  const data = new Map([
    ['US', series(months('2025-01', Array.from({ length: 19 }, (_, k) => 6000 + k)))],
    ['CN', series(months('2025-01', Array.from({ length: 19 }, (_, k) => 11000 + k * 10)))],
    ['IN', series(months('2025-01', Array.from({ length: 15 }, () => 5000)))],
    ['FR', series(months('2025-01', Array.from({ length: 19 }, () => 1000)))]
  ])
  // A newer month only CN has reported must not become the ranking month.
  data.get('CN')!.set('2026-08', { value: 12000, assessment: 3 })
  const overview = metricOverview(METRICS.crude_imports, data, code => code)
  assert.equal(overview.month, '2026-07')
  assert.deepEqual(overview.rows.map(r => r.code), ['CN', 'US', 'FR'])
  const india = overview.notRanked.find(r => r.code === 'IN')!
  assert.equal(india.status, 'stale')
  assert.equal(india.lastPeriod, '2026-03')
  assert.ok(overview.coverage.scopeMissing.some(r => r.code === 'IN'))
  assert.ok(!overview.rows.some(r => r.code === 'IN'))
  const newest = metricOverview(METRICS.crude_imports, data, code => code, '2026-08')
  assert.deepEqual(newest.rows.map(r => r.code), ['CN'])
  assert.equal(newest.rows[0].assessment, 3)
})

test('China refinery intake carries the calculated-not-measured note', () => {
  const data = new Map([['CN', series(months('2020-01', Array.from({ length: 80 }, (_, k) => 14000 + (k % 3) * 10)))]])
  const group = relevanceGroup('refinery_intake', 'Refinery', 'refinery_intake', ['CN', 'IN'], data, code => code)
  assert.match(group.rows[0].note!, /Calculated/)
  assert.deepEqual(group.gaps.map(g => [g.code, g.status]), [['IN', 'none']])
})

test('Atlantic highlights only flag increases and group changes count only members with both months', () => {
  const base = Array.from({ length: 72 }, (_, k) => 1000 + (k % 2) * 5)
  const data = new Map([
    ['BR', series(months('2020-01', [...base, 1800]))],
    ['NO', series(months('2020-01', [...base, 400]))],
    ['GY', series({ [shiftPeriod('2020-01', 72)]: 900 })]
  ])
  const group = relevanceGroup('atlantic_crude_exports', 'Atlantic', 'crude_exports', ['BR', 'NO', 'GY'], data, code => code, true)
  assert.deepEqual(group.rows.filter(r => r.large).map(r => r.code), ['BR'])
  assert.equal(group.highlights.length, 1)
  assert.match(group.highlights[0], /^BR: 1,800 kb\/d/)
  assert.equal(group.aggregate.d1Members, 2)
  assert.equal(group.aggregate.d1, 1800 - 1005 + 400 - 1005)
})

// Canonical pair rows as trade_mirror/bilateral.py publishes them (COLUMNS order).
const COLUMNS = [
  'exporter',
  'importer',
  'period',
  'importer_source',
  'importer_t',
  'importer_estimated',
  'importer_basis',
  'exporter_source',
  'exporter_t',
  'exporter_estimated',
  'exporter_basis',
  'preferred_basis',
  'subsumed_in_exporter_view',
  'subsumed_in_importer_view'
]
type Side = [string, number] | null
const pair = (exporter: string, importer: string, period: string, imp: Side, exp: Side, subsumed: [string | null, string | null] = [null, null]) =>
  [
    exporter,
    importer,
    period,
    imp?.[0] ?? null,
    imp?.[1] ?? null,
    imp ? false : null,
    imp ? 'origin' : null,
    exp?.[0] ?? null,
    exp?.[1] ?? null,
    exp ? false : null,
    exp ? 'destination' : null,
    imp ? 'importer' : 'exporter',
    ...subsumed
  ]

test('a placeholder zero never becomes a highlight or enters the group change', () => {
  const base = Array.from({ length: 72 }, (_, k) => 1000 + (k % 2) * 5)
  const data = new Map([
    ['VE', series(months('2020-01', [...base.slice(0, 60), ...Array.from({ length: 12 }, () => 0), 855]))],
    ['NO', series(months('2020-01', [...base, 1000]))]
  ])
  const group = relevanceGroup('atlantic_crude_exports', 'Atlantic', 'crude_exports', ['VE', 'NO'], data, code => code, true)
  const ve = group.rows.find(r => r.code === 'VE')!
  assert.equal(ve.zeroFlag, true)
  assert.equal(ve.large, false)
  assert.deepEqual(group.suspectZeros, [{ code: 'VE', name: 'VE' }])
  assert.equal(group.aggregate.d12Members, 1)
  assert.equal(group.highlights.length, 0)
})

test('canonical pairs are oriented around a country; mirror reports sit side by side and EU members are not counted twice', () => {
  const rows = orientPairs(COLUMNS, [
    pair('SA', 'JP', '2026-01', ['Japan Customs', 1000], ['UN Comtrade', 950]),
    pair('SA', 'KR', '2026-01', null, ['UN Comtrade', 400]),
    pair('SA', 'EU27_2020', '2026-01', ['Comext', 700], null),
    pair('SA', 'NL', '2026-01', ['UN Comtrade', 200], null, ['EU27_2020', null]),
    pair('SA', 'IN', '2026-01', ['India TradeStat', 50], null),
    pair('US', 'SA', '2026-01', ['UN Comtrade', 5], null),
    pair('IQ', 'JP', '2026-01', ['Japan Customs', 70], null)
  ], 'SA')
  assert.equal(rows.filter(r => r.dir === 'out').length, 5)
  const table = pairRows(rows, 'out', '2026-01')
  const japan = table.find(r => r.cp === 'JP')!
  assert.equal(japan.used, 1000)
  assert.equal(japan.usedBasis, 'importer')
  assert.equal(japan.importer!.reporter, 'JP')
  assert.ok(Math.abs(japan.gapPct! - (50 / 950 * 100)) < 1e-9)
  assert.equal(table.find(r => r.cp === 'KR')!.usedBasis, 'exporter')
  assert.equal(table.find(r => r.cp === 'NL')!.withinAggregate, 'EU27_2020')
  // 1000 (JP, importer) + 400 (KR, mirror) + 700 (EU27) + 50 (IN); NL is inside EU27; JP's exporter figure is not added.
  assert.deepEqual(identifiedTotal(table), { value: 2150, counterparts: 4 })
  assert.equal(identifiedTotal(pairRows(rows, 'out', '2026-01', 'exporter')).value, 1350)
  assert.deepEqual(mirrorCoverage(rows, 'out'), [{ period: '2026-01', both: 1, importerOnly: 3, exporterOnly: 1 }])
  assert.deepEqual(pairRows(rows, 'in', '2026-01').map(r => [r.cp, r.used]), [['US', 5]])
})

test('counterpart history keeps months without reports as null', () => {
  const rows = orientPairs(
    COLUMNS,
    [
      pair(
        'SA',
        'JP',
        '2026-01',
        [
          'Japan Customs',
          1000
        ],
        null
      ),
      pair(
        'SA',
        'JP',
        '2026-03',
        [
          'Japan Customs',
          1100
        ],
        null
      )
    ],
    'SA'
  )
  const history = counterpartHistory(rows, 'out', 'preferred')
  assert.deepEqual(history.counterparts, ['JP'])
  assert.deepEqual(history.rows.map(r => r.JP), [1000, null, 1100])
})

test('seasonal, YoY and net helpers keep gaps', () => {
  const points = [{ period: '2025-01', value: 10 }, { period: '2025-02', value: null }, { period: '2026-01', value: 15 }, { period: '2026-02', value: 12 }]
  const seasonal = seasonalYears(points)
  assert.deepEqual(seasonal.years, [2026, 2025])
  assert.equal(seasonal.rows[1]['2025'], null)
  const net = netSeries(
    [
      {
        period: '2026-01',
        value: 10
      },
      {
        period: '2026-02',
        value: 8
      }
    ],
    [
      {
        period: '2026-01',
        value: 3
      },
      {
        period: '2026-02',
        value: null
      }
    ]
  )
  assert.deepEqual(net.map(p => p.value), [7, null])
})

const HEADER = 'REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE,SOURCE_YEAR_FILE'

test('JODI flow index keeps KBD numeric observations only', () => {
  const index = indexJodiFlow(
    [
      HEADER,
      'US,2026-01,CRUDEOIL,TOTIMPSB,KBD,6000,1,2026',
      'US,2026-02,CRUDEOIL,TOTIMPSB,KBD,,3,2026',
      'US,2026-01,CRUDEOIL,TOTIMPSB,KBBL,9,1,2026',
      'US,2026-01,CRUDEOIL,TOTEXPSB,KBD,4000,1,2026',
      ''
    ].join('\n'),
    'CRUDEOIL',
    'TOTIMPSB'
  )
  assert.deepEqual([...index.get('US')!], [['2026-01', { value: 6000, assessment: 1 }]])
})

test('API views read stored files: overview, country, relevance and bilateral with checksum verification', async () => {
  const root = await mkdtemp(join(tmpdir(), 'global-trade-'))
  await mkdir(join(root, 'data', 'clean', 'jodi'), { recursive: true })
  await mkdir(join(root, 'config'), { recursive: true })
  await mkdir(join(root, 'state'), { recursive: true })
  await writeFile(join(root, 'config', 'countries.json'), JSON.stringify({ countries: [
    { iso2: 'US', display_name: 'United States', region: 'Americas', subregion: 'Northern America' },
    { iso2: 'JP', display_name: 'Japan', region: 'Asia', subregion: 'Eastern Asia' },
    { iso2: 'SA', display_name: 'Saudi Arabia', region: 'Asia', subregion: 'Western Asia' }
  ] }))
  await writeFile(
    join(
      root,
      'state',
      'jodi_primary_manifest.json'
    ),
    JSON.stringify({ files: { 2026: {
          checked_at_utc: '2026-10-18T05:40:24+00:00',
          last_modified: 'x'
        } } })
  )
  const rows = (product: string, flowCode: string, countries: Record<string, number>) => Object.entries(countries).flatMap(([code, base]) =>
    monthRange('2020-01', '2026-07').map((period, k) => `${code},${period},${product},${flowCode},KBD,${base + k},1,${period.slice(0, 4)}`))
  for (const key of ['crude_production', 'crude_imports', 'crude_exports', 'refinery_intake'] as const) {
    const spec = METRICS[key]
    await writeFile(join(root, 'data', 'clean', 'jodi', spec.file), [HEADER, ...rows(spec.product, spec.flow, { US: 1000, JP: 2000, SA: 3000 }), ''].join('\n'))
  }
  await writeFile(
    join(
      root,
      'data',
      'clean',
      'jodi',
      'product_trade_kbd.csv'
    ),
    [
      HEADER,
      ...rows(
        'TOTPRODS',
        'TOTIMPSB',
        {
          US: 100,
          JP: 200
        }
      ),
      ...rows(
        'TOTPRODS',
        'TOTEXPSB',
        { US: 300 }
      ),
      ''
    ].join('\n')
  )
  const overview = await loadGlobalTrade(
    root,
    'overview',
    new URLSearchParams()
  ) as Awaited<ReturnType<typeof loadGlobalTrade>> & { metrics: Record<string, {
      month: string;
      rows: unknown[];
      basket: { members: unknown[] }
    }> }
  assert.equal(overview.metrics.crude_imports.month, '2026-07')
  assert.equal(overview.metrics.crude_imports.rows.length, 3)
  assert.equal(overview.metrics.product_exports.basket.members.length, 1)
  const country = await loadGlobalTrade(
    root,
    'country',
    new URLSearchParams({ country: 'jp' })
  ) as { series: Record<string, {
      lastPeriod: string;
      referenceMonth: string
    }> }
  assert.equal(country.series.crude_imports.lastPeriod, '2026-07')
  assert.equal(country.series.product_exports.lastPeriod, null)
  await assert.rejects(loadGlobalTrade(root, 'country', new URLSearchParams({ country: 'ZZ' })), /No JODI trade data/)
  const relevance = await loadGlobalTrade(
    root,
    'relevance',
    new URLSearchParams()
  ) as {
    groups: Array<{
      key: string;
      members: string[]
    }>;
    bilateralLimits: string[]
  }
  assert.deepEqual(relevance.groups.find(g => g.key === 'asian_crude_imports')!.members, ['JP'])
  assert.match(relevance.bilateralLimits[0], /unavailable/)

  // The canonical pairs published by trade_mirror/build.py: one crude shard, plus a tampered refined shard.
  const base = join(root, 'data', 'derived', 'trade_mirror')
  await mkdir(join(base, 'bilateral'), { recursive: true })
  const publish = async (product: string, body: Record<string, unknown>, tamper = false) => {
    const content = JSON.stringify({
      schema_version: 1,
      method_version: 1,
      product,
      unit: 'tonnes',
      notes: ['canonical'],
      columns: COLUMNS,
      total_columns: [
        'reporter',
        'flow',
        'period',
        'source',
        't'
      ],
      duplicates_dropped: [],
      ...body
    })
    const sha256 = createHash('sha256').update(content).digest('hex')
    const file = `bilateral/${product}-${sha256.slice(0, 20)}.json`
    await writeFile(join(base, file), tamper ? content + ' ' : content)
    return {
      product,
      file,
      sha256,
      fingerprint: 'f',
      pairs: 1,
      first_period: '2026-01',
      last_period: '2026-01',
      sources: [{
        source: 'Japan Customs',
        first_period: '2026-01',
        last_period: '2026-01',
        reporters: 1
      }]
    }
  }
  const crude = await publish('crude', {
    sources: [{
      source: 'Japan Customs',
      measures: ['quantity2'],
      first_period: '2026-01',
      last_period: '2026-01',
      reporters: 1,
      partner_bases: [{
        text: 'country of origin',
        rows: 1,
        basis: 'origin'
      }]
    }],
    pairs: [pair('SA', 'JP', '2026-01', ['Japan Customs', 10_000], null)],
    totals: [['JP', 'imports', '2026-01', 'Japan Customs', 50_000]]
  })
  const fuel = await publish('fuel_oil', { sources: [], pairs: [], totals: [] }, true)
  await writeFile(join(base, 'index.json'), JSON.stringify({
    schema_version: 1,
    method_version: 1,
    published_at: '2026-10-25T00:00:00Z',
    priority_exporters: ['SA'],
    source_precedence: [],
    aggregate_markets: { EU27_2020: [] },
    exporters: [{
      exporter: 'SA',
      name: 'Saudi Arabia',
      file: 'exporters/SA-x.json',
      sha256: 'x',
      records: 1,
      mirror: { latest: null },
      direct: { jodi_last_numeric: '2026-07' },
      blind_spots: { unobserved_reference_importers: [] }
    }],
    bilateral: {
      method_version: 1,
      unit: 'tonnes',
      notes: [],
      products: [
        crude,
        fuel
      ],
      excluded: [{
        source: 'Census',
        reporter: 'US',
        product: 'crude',
        flow: 'imports',
        measure: 'GEN_QY1_MO',
        unit: 'bbl',
        reason: 'not a mass unit'
      }]
    }
  }))
  const bilateral = await loadGlobalTrade(
    root,
    'bilateral',
    new URLSearchParams({
      country: 'SA',
      product: 'crude'
    })
  ) as {
    pairs: Array<{
      dir: string;
      cp: string;
      importer: { t: number } | null
    }>;
    meta: {
      notes: string[];
      mirror: { exporter: string } | null
    };
    reportedTotals: unknown[]
  }
  assert.deepEqual(bilateral.pairs.map(o => [o.dir, o.cp, o.importer?.t]), [['out', 'JP', 10_000]])
  assert.equal(bilateral.meta.mirror?.exporter, 'SA')
  assert.ok(bilateral.meta.notes.some(note => /Census US imports \(bbl\)/.test(note)))
  assert.equal(bilateral.reportedTotals.length, 0)
  const japan = await loadGlobalTrade(
    root,
    'bilateral',
    new URLSearchParams({
      country: 'JP',
      product: 'crude'
    })
  ) as {
    reportedTotals: Array<{
      dir: string;
      t: number
    }>;
    meta: { mirror: unknown }
  }
  assert.deepEqual(japan.reportedTotals.map(t => [t.dir, t.t]), [['in', 50_000]])
  assert.equal(japan.meta.mirror, null)
  await assert.rejects(loadGlobalTrade(root, 'bilateral', new URLSearchParams({ country: 'SA', product: 'fuel_oil' })), /checksum mismatch/)
  const limits = await loadGlobalTrade(root, 'relevance', new URLSearchParams()) as { bilateralLimits: string[] }
  assert.ok(limits.bilateralLimits.some(line => /^Japan Customs/.test(line)))
  await assert.rejects(loadGlobalTrade(root, 'bilateral', new URLSearchParams({ country: 'SA', product: 'nope' })), /not found/)
})

import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, rm, copyFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { energyCatalog, energyHistory } from '../server/energy/energy.ts'
import { availableRanges, rangePoints, withGaps } from '../src/lib/energy.ts'
import { publishEnergy } from './energyFixture.ts'

test('history gaps are null markers; ranges respect frequency and available history', () => {
  const points = [{ date: '2020-01-01', value: 1 }, { date: '2026-01-01', value: 3 }]
  assert.deepEqual(withGaps(points, 'annual'), [points[0], { date: '2021-01-01', value: null }, points[1]])
  assert.deepEqual(availableRanges(points, 'annual'), ['10Y', '20Y', '30Y', 'MAX'])
  assert.deepEqual(availableRanges([{ date: '2026-01-01', value: 1 }], 'hourly'), ['MAX'])
  assert.deepEqual(rangePoints(points, '1Y'), [points[1]])
  assert.equal(withGaps([{ date: '2024-02-29', value: 1 }, { date: '2024-03-01', value: 2 }], 'daily').length, 2)
  assert.equal(withGaps([{ date: '2026-01-01T00:00:00+00:00', value: 1 }, { date: '2026-01-01T02:00:00+00:00', value: 2 }], 'hourly')[1].value, null)
})

test('energy API handles absent catalog, published generations, freshness, corruption and unsafe IDs', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'energy-api-'))
  try {
    await mkdir(resolve(root, 'config'), { recursive: true })
    await copyFile(new URL('../../config/countries.json', import.meta.url), resolve(root, 'config/countries.json'))
    const empty = await energyCatalog(root)
    assert.equal(empty.series.length, 0)
    assert.ok(empty.countries.some(c => c.iso2 === 'US'))
    const { ids } = publishEnergy(root, [{ source: 'JODI', name: 'old', country: 'US', title: 'Old', points: [['2000-01', 1]] }])
    const id = ids.Old
    const history = await energyHistory(root, id)
    assert.equal(history.meta.stale, true)
    assert.deepEqual(history.points.map(p => p.value), [1])
    assert.equal(history.meta.generation, 1)
    assert.deepEqual((await energyHistory(root, id, true)).points, [{ date: '2000-01-01', value: 1 }])
    await assert.rejects(energyHistory(root, '../../.env'), /not found/)
    await assert.rejects(energyHistory(root, 'b'.repeat(32)), /not found/)
    // Observations that no longer reproduce the generation's recorded fingerprint are refused, never served.
    publishEnergy(root, [], { publish: false, python: "store.db.execute('UPDATE observation_revisions SET value = 99')" })
    await assert.rejects(energyHistory(root, id), /do not reproduce/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('range availability uses exact calendar boundaries, including February', () => {
  assert.ok(availableRanges([{ date: '2025-02-01', value: 1 }, { date: '2025-03-01', value: 2 }], 'daily').includes('1M'))
  assert.ok(availableRanges([{ date: '2025-01-01', value: 1 }, { date: '2026-01-01', value: 2 }], 'monthly').includes('1Y'))
  assert.deepEqual(
    rangePoints(
      [
        {
          date: '2025-02-27',
          value: 1
        },
        {
          date: '2025-02-28',
          value: 2
        },
        {
          date: '2025-03-31',
          value: 3
        }
      ],
      '1M'
    ).map(p => p.value),
    [
      2,
      3
    ]
  )
})

test('future and malformed observations cannot be marked fresh; missing is distinct from stale', async () => {
  const { freshness } = await import('../server/energy/energy.ts')
  const meta = { stale_after_days: 21, summary: { latest_date: '2030-01-01' } } as Parameters<typeof freshness>[0]
  const now = Date.parse('2026-10-05')
  assert.equal(freshness(meta, now).freshness_status, 'future')
  assert.equal(freshness(meta, now).stale, true)
  assert.equal(freshness({ ...meta, summary: { ...meta.summary!, latest_date: 'invalid' } }, now).freshness_status, 'invalid')
  assert.equal(freshness({ ...meta, summary: null }, now).freshness_status, 'missing')
  assert.equal(freshness({ ...meta, summary: { ...meta.summary!, latest_date: '2026-10-04' } }, now).freshness_status, 'fresh')
})

test('country activity and trade links do not attribute another country’s datasets', async () => {
  const { existingViews } = await import('../src/lib/energy.ts')
  assert.deepEqual(existingViews('activity', 'CA'), [])
  assert.deepEqual(existingViews('trade', 'US'), [])
  assert.equal(existingViews('activity', 'US')[0].to, '/rigs/oil')
  assert.equal(existingViews('activity', 'SA')[0].to, '/physical')
  assert.equal(existingViews('trade', 'CN')[0].to, '/china-trade')
  assert.equal(existingViews('inventories', 'CN')[0].to, '/china-products')
})

test('country trade rows and bilateral histories come from the published generation', async () => {
  const { energyTradeCountry, energyBrowserCatalog } = await import('../server/energy/energy.ts')
  const root = await mkdtemp(resolve(tmpdir(), 'energy-shards-'))
  try {
    const { ids } = publishEnergy(root, [{ source: 'UN Comtrade', dataset: 'US', name: 'crude/imports/CA', country: 'US', metric: 'imports',
      unit: 'kg', origin_country: 'CA', scope: 'bilateral', title: 'Imports from Canada', points: [['2024-01', 0], ['2024-02', 5]] }])
    const id = ids['Imports from Canada']
    assert.equal((await energyCatalog(root)).series.length, 0)                 // bilateral pairs stay out of the catalog
    assert.equal((await energyTradeCountry(root, 'US'))[0].id, id)
    assert.deepEqual((await energyTradeCountry(root, 'US', '2024-01-01'))[0].trade_points?.map(p => p.value), [0])
    assert.deepEqual((await energyTradeCountry(root, 'US', '2024-03-01'))[0].trade_points, [])
    assert.equal((await energyHistory(root, id)).points[0].value, 0)
    assert.deepEqual(Object.keys((await energyBrowserCatalog(root, undefined, 'trade')).trade_shards || {}), ['US'])
    await assert.rejects(energyTradeCountry(root, '../'), /Invalid country/)
    await assert.rejects(energyTradeCountry(root, 'US', '2024-13-01'), /Invalid trade period/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('standard ranges never mix annual and monthly controls', () => {
  assert.deepEqual(availableRanges([], 'daily'), ['1M','3M','6M','1Y','3Y','5Y','MAX'])
  assert.deepEqual(availableRanges([], 'weekly'), ['3M','6M','1Y','3Y','5Y','10Y','MAX'])
  assert.deepEqual(availableRanges([], 'monthly'), ['1Y','3Y','5Y','10Y','MAX'])
})

test('research merges preserve nulls and frequency gaps; percentiles require coverage', async () => {
  const { mergeHistory, percentile5y, cohort } = await import('../src/lib/research.ts')
  const meta = {
    id:'one',
    frequency:'monthly',
    source:'JODI',
    commodity:'oil',
    product:'crude',
    scope:'national',
    unit:'kb/d'
  } as import('../shared/types/energy.ts').EnergySeries
  const history = { meta, warnings:[], points:[{date:'2020-01-01',value:0},{date:'2020-03-01',value:5}] }
  assert.deepEqual(mergeHistory([history]).map(p => p.one), [0,null,5])
  assert.equal(percentile5y(history), null)
  assert.notEqual(cohort(meta), cohort({...meta, unit:'kb'}))
  assert.notEqual(cohort(meta), cohort({...meta, frequency:'annual'}))
})

test('derived net imports require matching definitions and preserve missing periods', async () => {
  const { netHistory } = await import('../src/lib/research.ts')
  const meta = {
    id:'imports',
    country:'US',
    source:'JODI',
    frequency:'monthly',
    commodity:'oil',
    product:'crude',
    unit:'kb/d',
    scope:'national',
    metric:'imports',
    summary:null
  } as import('../shared/types/energy.ts').EnergySeries
  const imports = {meta,points:[{date:'2025-01-01',value:10},{date:'2025-02-01',value:0}],warnings:[]}
  const exports = {meta:{...meta,id:'exports',metric:'exports'},points:[{date:'2025-01-01',value:4}],warnings:[]}
  assert.deepEqual(netHistory([imports,exports])?.points.map(p=>p.value),[6,null])
  assert.equal(netHistory([imports,{...exports,meta:{...exports.meta,unit:'kt'}}]),null)
  assert.equal(netHistory([imports,{...exports,meta:{...exports.meta,source:'EIA'}}]),null)
})

test('Eurostat balances retain SIEC product boundaries and separate stock scopes', async () => {
  const { balanceCohort } = await import('../src/lib/research.ts')
  const meta = {
    source:'Eurostat',
    metadata:{dataset:'nrg_cb_oilm'},
    product:'gasoline',
    unit:'kt',
    frequency:'monthly',
    scope:'eurostat:IMP:O4652'
  } as import('../shared/types/energy.ts').EnergySeries
  assert.equal(balanceCohort(meta), balanceCohort({...meta,scope:'eurostat:EXP:O4652'}))
  assert.notEqual(balanceCohort(meta), balanceCohort({...meta,scope:'eurostat:EXP:O4652XR5210B'}))
  assert.notEqual(balanceCohort(meta), balanceCohort({...meta,scope:'eurostat:STKCL_NAT:O4652'}))
})

test('country catalog limits browser payload without deleting source metadata from history', async () => {
  const { energyBrowserCatalog } = await import('../server/energy/energy.ts')
  const root = await mkdtemp(resolve(tmpdir(), 'energy-country-index-'))
  try {
    const { ids } = publishEnergy(root, [
      { source: 'JODI', name: 'us', country: 'US', title: 'US crude', metadata: { native: { raw: true }, definition: 'kept' }, points: [['2025-01', 1]] },
      { source: 'JODI', name: 'de', country: 'DE', title: 'DE crude', points: [['2025-01', 2]] }])
    const result = await energyBrowserCatalog(root, 'USA')
    assert.equal(result.series.length, 1)
    assert.equal(result.series[0].metadata.definition, 'kept')
    assert.equal(result.series[0].metadata.native, undefined)
    assert.equal(result.series[0].file, undefined)
    assert.equal(result.series[0].sha256, undefined)
    assert.deepEqual((await energyCatalog(root)).series.find(s => s.id === ids['US crude'])!.metadata.native, { raw: true })
    assert.deepEqual((await energyHistory(root, ids['US crude'])).meta.metadata.native, { raw: true })
    await assert.rejects(energyBrowserCatalog(root, 'invalid'), /Country not found/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('prepared overview API returns metadata index and only selected cohort-period rows', async () => {
  const { energyOverviewIndex, energyOverviewRows } = await import('../server/energy/energy.ts')
  const root = await mkdtemp(resolve(tmpdir(), 'energy-overview-'))
  try {
    publishEnergy(root, [{ source: 'JODI', name: 'us', country: 'US', title: 'US crude production', points: [['2024-01', 10], ['2025-01', 12]] }])
    const overview = await energyOverviewIndex(root)
    const group = overview.groups.find(g => g.metric === 'production')!
    assert.equal(group.count, 1)
    assert.equal('file' in group, false)
    const rows = await energyOverviewRows(root, group.key, '2025-01-01')
    assert.deepEqual(rows.rows.map(row => [row.value, row.growth, typeof row.revision_id]), [[12, 20, 'number']])
    assert.deepEqual((await energyOverviewRows(root, group.key, '2025-02-01')).rows, [])
    await assert.rejects(energyOverviewRows(root, 'f'.repeat(32), '2025-01-01'), /cohort not found/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('page catalog API serves only the requested prepared category, with sync status from the generation', async () => {
  const { energyBrowserCatalog } = await import('../server/energy/energy.ts')
  const root = await mkdtemp(resolve(tmpdir(), 'energy-view-'))
  try {
    publishEnergy(root, [
      {
        source: 'JODI',
        dataset: 'world',
        name: 'prod',
        country: 'US',
        title: 'Crude production',
        metadata: { native: { private: true } },
        points: [[
          '2025-01',
          1
        ]]
      },
      { source: 'JODI', dataset: 'world', name: 'stocks', country: 'US', metric: 'stocks', title: 'Crude stocks', points: [['2025-01', 2]] }
    ],
      { after: "store.record_failure('JODI', 'world', 'upstream down'); from backend.markets.energy import generation; generation.publish(store, log=lambda *a: None)" })
    const data = await energyBrowserCatalog(root, undefined, 'production')
    assert.deepEqual(data.series.map(s => s.title), ['Crude production'])
    assert.equal(data.series[0].sync_status, 'error')                           // the latest run at the generation
    assert.ok(data.series[0].last_success_at)
    assert.equal(data.series[0].metadata.native, undefined)
    assert.equal(data.series[0].file, undefined)
    assert.equal(data.country_counts, undefined)
    assert.ok(data.available_countries?.includes('US'))
    assert.equal((await energyBrowserCatalog(root, 'USA', 'production')).series[0].country, 'US')
    assert.deepEqual((await energyBrowserCatalog(root, 'USA', 'production')).country_sections?.US.includes('inventories'), true)
    assert.equal((await energyBrowserCatalog(root, undefined, 'countries')).country_counts?.US, 2)
    await assert.rejects(energyBrowserCatalog(root, undefined, 'nonsense'), /not found/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('Products section includes detailed Eurostat petroleum products without crude or double-counted totals', async () => {
  const { sectionMatches } = await import('../src/lib/research.ts')
  const match = (product: string, commodity = 'oil') => sectionMatches({ product, commodity, metric: 'consumption' } as never, 'products')
  for (const product of ['gasoline', 'naphtha', 'refinery_gas', 'other_kerosene', 'blended_biodiesel', 'petroleum_coke', 'other_products']) {
    assert.equal(match(product), true, `${product} should appear in product details`)
  }
  for (const product of ['crude', 'crude_and_feedstocks', 'total_oil', 'total_petroleum_products']) {
    assert.equal(match(product), false, `${product} is not a product detail`)
  }
  assert.equal(match('naphtha', 'gas'), false)
})

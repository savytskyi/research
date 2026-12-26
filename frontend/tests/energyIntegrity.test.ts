import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { publishEnergy } from './energyFixture.ts'
import { energyCatalog, energyBrowserCatalog, energyOverviewIndex, energyOverviewRows, energyTradeCountry } from '../server/energy/energy.ts'
import { netHistory } from '../src/lib/research.ts'
import { priorYear, fiveYearCutoff } from '../shared/lib/energyIntegrity.ts'
import { hasTradeData, partnerPeriod, valueAt } from '../src/lib/trade.ts'
import type { EnergyHistory, EnergySeries, EnergyCatalog } from '../shared/types/energy.ts'

const now = Date.parse('2025-07-15')
function history(metric: string, points: EnergyHistory['points'], overrides: Partial<EnergySeries> = {}): EnergyHistory {
  const last = points.filter(p => p.value != null).at(-1)
  return { meta: { id:metric, source:'JODI', source_series_id:metric, country:'US', region:'North America',
    commodity:'oil', product:'crude', metric, frequency:'monthly', unit:'kb/d', scope:'national',
    origin_country:null, destination_country:null, facility:null, title:metric, priority:100,
    stale_after_days:60, metadata:{}, first_date:points[0]?.date || '', last_period:points.at(-1)?.date || '',
    observations:points.length, summary:last ? { latest_date:last.date, latest_value:last.value!, previous_change:null,
      previous_pct:null, yoy_pct:null, yoy_basis:'same calendar period last year', seasonal_average:null,
      seasonal_min:null, seasonal_max:null, seasonal_difference:null, seasonal_years:0 } : null,
    last_success_at:'2025-07-01', last_upstream_success_at:'2025-06-30', sync_status:'ok', warning_counts:{}, ...overrides }, points, warnings:[] }
}

test('net imports reflect stale/failed exports, common availability, both timestamps and warnings', () => {
  const imports = history('imports', [{date:'2025-01-01',value:10},{date:'2025-07-01',value:20}])
  const exports = history(
    'exports',
    [{
      date:'2025-01-01',
      value:4
    }],
    {
      sync_status:'error',
      last_success_at:'2025-02-01',
      last_upstream_success_at:'2025-01-31',
      warning_counts:{missing_periods:1}
    }
  )
  exports.warnings = [{period:'2025-02-01',code:'missing_periods',detail:'Source gap'}]
  const result = netHistory([imports,exports],now)!
  assert.deepEqual(result.points.map(p=>p.value),[6,null])
  assert.equal(result.meta.summary?.latest_date,'2025-01-01')
  assert.equal(result.meta.freshness_status,'stale')
  assert.equal(result.meta.sync_status,'partial')
  assert.equal(result.meta.last_success_at,'2025-02-01')
  assert.equal(result.meta.last_upstream_success_at,'2025-01-31')
  assert.equal(result.meta.derived_inputs?.[1].sync_status,'error')
  assert.equal(result.meta.derived_inputs?.[1].latest_date,'2025-01-01')
  assert.equal(result.meta.warning_counts.missing_periods,1)
  assert.match(result.warnings[0].detail,/Exports/)
  assert.equal(result.meta.observations,2)
  assert.equal(netHistory([imports,{...exports,meta:{...exports.meta,last_upstream_success_at:null}}],now)?.meta.last_upstream_success_at,null)
})

test('net imports require common numeric observations; reported zero remains zero', () => {
  const imports=history('imports',[{date:'2025-06-01',value:0}])
  const exports=history('exports',[{date:'2025-07-01',value:0}])
  const missing=netHistory([imports,exports],now)!
  assert.equal(missing.meta.summary,null)
  assert.equal(missing.meta.freshness_status,'missing')
  assert.deepEqual(missing.points.map(p=>p.value),[null,null])
  assert.equal(netHistory([imports,history('exports',imports.points)],now)?.meta.summary?.latest_value,0)
})

test('net imports compute eligible percentile from net observations, not input percentile', () => {
  const points=Array.from({length:61},(_,i)=>({date:new Date(Date.UTC(2020, i, 1)).toISOString().slice(0,10),value:10}))
  const result=netHistory([history('imports',points),history('exports',points.map(p=>({...p,value:4})))],now)!
  assert.equal(result.meta.summary?.percentile_5y,50)
})

test('YoY exact-date rules reject leap-day substitution and retain 52-week comparison', () => {
  assert.equal(priorYear('2024-02-29','daily'),null)
  assert.equal(priorYear('2024-03-01','daily'),'2023-03-01')
  assert.equal(priorYear('2024-02-29','weekly'),'2023-03-02')
  assert.equal(fiveYearCutoff('2024-02-29'),'2019-02-28')
  const p=[{date:'2023-03-01',value:10},{date:'2024-02-29',value:20}]
  assert.equal(
    netHistory(
      [
        history(
          'imports',
          p,
          {frequency:'daily'}
        ),
        history(
          'exports',
          p.map(p=>({
            ...p,
            value:0
          })),
          {frequency:'daily'}
        )
      ],
      now
    )?.meta.summary?.yoy_pct,
    null
  )
})

async function fixture() {
  return { root: await mkdtemp(resolve(tmpdir(), 'energy-integrity-')) }
}

const FAILED_PUBLICATION = `
from unittest.mock import patch
from backend.markets.energy import generation
try:
    with patch.object(generation, 'health_rows', side_effect=OSError('interrupted before the switch')):
        generation.publish(store, log=lambda *a: None)
except OSError:
    pass
`

test('only the atomic generation switch changes overview, country and prepared pages', async () => {
  const { root } = await fixture()
  try {
    const imports = (value: number) => [{
      source: 'JODI',
      name: 'us',
      country: 'US',
      metric: 'imports',
      title: 'US crude imports',
      points: [[
        '2025-01',
        value
      ]] as Array<[string, number]>
    }]
    publishEnergy(root, imports(1))
    const read = async () => {
      const group = (await energyOverviewIndex(root)).groups.find(g => g.metric === 'imports')!
      return [(await energyCatalog(root)).generation, (await energyBrowserCatalog(root, 'US', 'trade')).series[0].summary?.latest_value,
        (await energyOverviewRows(root, group.key, '2025-01-01')).rows[0].value, (await energyCatalog(root)).series[0].summary?.latest_value]
    }
    assert.deepEqual(await read(), [1, 1, 1, 1])
    // A new revision whose publication fails after writing its rows must not activate anything.
    publishEnergy(root, imports(2), { publish: false, after: FAILED_PUBLICATION })
    assert.deepEqual(await read(), [1, 1, 1, 1])
    publishEnergy(root, imports(2))
    assert.deepEqual(await read(), [3, 2, 2, 2])          // generation 2 failed; 3 is the next published one
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('bilateral-only country can open explorer and rank stored periods outside the tail', async () => {
  const { root } = await fixture()
  try {
    const { ids } = publishEnergy(root, [{ source: 'UN Comtrade', dataset: 'US', name: 'crude/imports/CA', country: 'US', metric: 'imports', unit: 'kg',
      origin_country: 'CA', scope: 'bilateral', title: 'Imports from Canada', points: [['2025-01', 0], ['2025-02', null], ['2025-03', 3], ['2025-04', 4]] }])
    const catalog = await energyBrowserCatalog(root, undefined, 'trade')
    assert.equal(hasTradeData(catalog, 'US'), true)
    assert.equal(hasTradeData(catalog, 'CN'), false)
    const rows = await energyTradeCountry(root, 'US')
    assert.equal(rows[0].id, ids['Imports from Canada'])
    assert.equal(partnerPeriod(undefined, rows), '2025-04-01')
    assert.equal(partnerPeriod({ ...rows[0], last_period: '2025-01-01' }, rows), '2025-01-01')
    assert.deepEqual(valueAt((await energyTradeCountry(root, 'US', '2025-01-01'))[0].trade_points!, '2025-01-01'), { value: 0, status: 'Reported zero' })
    assert.equal(valueAt((await energyTradeCountry(root, 'US', '2025-02-01'))[0].trade_points!, '2025-02-01').status, 'Missing value')
    assert.equal(valueAt((await energyTradeCountry(root, 'US', '2024-01-01'))[0].trade_points!, '2024-01-01').value, null)
    await assert.rejects(energyTradeCountry(root, 'US', '2025-99-01'), /Invalid trade period/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('country sections reject unrelated refinery capacity and unsupported annual sources', async () => {
  const { sectionMatches, hasNumericData } = await import('../src/lib/research.ts')
  const meta=history('capacity',[{date:'2025-01-01',value:0}],{commodity:'electricity',product:'solar',source:'World Bank',frequency:'annual'}).meta
  assert.equal(sectionMatches(meta,'refining'),false)
  assert.equal(sectionMatches(meta,'long-term'),false)
  assert.equal(hasNumericData(meta),true)
  assert.equal(hasNumericData({...meta,summary:null}),false)
  assert.equal(sectionMatches({...meta,source:'Energy Institute'},'long-term'),true)
})

test('Eurostat headlines admit national balance definitions, preserve units, exclude ownership variants', async () => {
  const { headlineEligible, countryHeadlines } = await import('../src/lib/headlines.ts')
  const base=history(
    'imports',
    [{
      date:'2025-01-01',
      value:20
    }],
    {
      source:'Eurostat',
      unit:'kt',
      scope:'eurostat:IMP:O4100_TOT',
      metadata:{dataset:'nrg_cb_oilm'}
    }
  ).meta
  assert.equal(headlineEligible(base),true)
  assert.equal(headlineEligible({...base,unit:'kb/d'}),false)
  assert.equal(headlineEligible({...base,metric:'consumption',product:'total_petroleum_products',scope:'eurostat:GID_OBS:O4600'}),true)
  assert.equal(headlineEligible({...base,metric:'stocks',scope:'eurostat:STKCL_EUE:O4100_TOT',metadata:{dataset:'nrg_stk_oilm'}}),false)
  assert.equal(countryHeadlines([base,{...base,id:'other'}]).length,1)
  assert.equal(countryHeadlines([base])[0].unit,'kt')
})

test('source health distinguishes stale feeds, failed cached data and missing ALSI/Comtrade', async () => {
  const { assessFeed, sourceHealthRows } = await import('../shared/lib/sourceHealth.ts')
  assert.equal(assessFeed({status:'ok',numeric_records:2,latest_observation:'2025-01-01',stale_after_days:7},now).freshness_status,'stale')
  assert.equal(assessFeed({status:'ok',numeric_records:2,latest_observation:'2020-01-01',stale_after_days:null},now).freshness_status,'fresh')
  const rows=sourceHealthRows(
    {
      series:[],
      sync_runs:[],
      source_health:{
        'UN Comtrade':{
          status:'error',
          detail:'failed'
        },
        GIE:{status:'partial'}
      }
    } as unknown as EnergyCatalog,
    {'shipping':{
        status:'error',
        numeric_records:3,
        records:3,
        latest_observation:'2025-01-01',
        stale_after_days:7
      }},
    now
  )
  assert.match(rows.find(r=>r.source==='UN Comtrade')!.status,/error.*missing coverage/)
  assert.match(rows.find(r=>r.source==='GIE ALSI')!.status,/partial.*missing coverage/)
  assert.match(rows.find(r=>r.source==='shipping')!.status,/stale data.*cached fallback/)
  assert.equal(rows.some(r=>r.source==='FRED'),false)
  const retired=sourceHealthRows({series:[],source_health:{},
    sync_runs:[{source:'FRED',dataset:'vix_daily',status:'error',detail:'Collection or validation failed'}]} as unknown as EnergyCatalog,{},now)
  const fred=retired.find(r=>r.source==='FRED')!
  assert.equal(fred.warning,false)
  assert.match(fred.status,/^retired · archive retained/)
  assert.doesNotMatch(`${fred.status} ${fred.detail}`,/failed|cached fallback/)
})

test('page requests use country rows and comparisons load only the selected definition', async () => {
  const { energyComparison } = await import('../server/energy/energy.ts')
  const { root } = await fixture()
  try {
    const { ids } = publishEnergy(root, [
      { source: 'World Bank', name: 'EG.USE', country: 'AL', metric: 'consumption', frequency: 'annual', title: 'Albania use', points: [['2024', 1]] },
      { source: 'World Bank', name: 'EG.USE', country: 'MT', metric: 'consumption', frequency: 'annual', title: 'Malta use', points: [['2024', 2]] },
      {
        source: 'World Bank',
        name: 'EG.OTHER',
        country: 'AL',
        product: 'gasoline',
        metric: 'consumption',
        frequency: 'annual',
        title: 'Albania other',
        points: [[
          '2024',
          3
        ]]
      }
    ])
    const page = await energyBrowserCatalog(root, 'AL', 'macro')
    assert.deepEqual(page.series.map(s => s.country), ['AL', 'AL'])
    assert.ok(page.country_sections?.AL.includes('macro'))
    assert.deepEqual((await energyBrowserCatalog(root, 'AL', 'long-term')).series, [])
    assert.deepEqual((await energyComparison(root, ids['Albania use'])).map(s => s.country).sort(), ['AL', 'MT'])
    assert.deepEqual((await energyComparison(root, ids['Albania other'])).map(s => s.title), ['Albania other'])
    assert.deepEqual(await energyComparison(root, 'c'.repeat(32)), [])
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('shared freshness applies release calendars while retaining missing and invalid states', async () => {
  const { freshness } = await import('../shared/lib/energyIntegrity.ts')
  const meta = history('production', [{ date: '2026-10-02', value: 10 }], { source: 'EIA', frequency: 'weekly', stale_after_days: 1 }).meta
  const beforeRelease = freshness(meta, Date.parse('2026-10-06T12:00:00Z'))
  assert.equal(beforeRelease.freshness_status, 'fresh')
  assert.equal(beforeRelease.release_state, 'current')
  assert.equal(freshness(meta, Date.parse('2026-10-16T12:00:00Z')).freshness_status, 'stale')
  assert.equal(freshness({ ...meta, summary: null }, now).freshness_status, 'missing')
  assert.equal(freshness({ ...meta, summary: { ...meta.summary!, latest_date: 'invalid' } }, now).freshness_status, 'invalid')
})

test('country headlines retain each national gas metric and exclude pipeline and missing data', async () => {
  const { countryHeadlines } = await import('../src/lib/headlines.ts')
  const rows = [
    'production',
    'consumption',
    'storage'
  ].map(metric => history(
    metric,
    [{
      date: '2025-06-01',
      value: 10
    }],
    {
      commodity: 'gas',
      product: 'natural_gas'
    }
  ).meta)
  const pipeline = { ...rows[0], id: 'pipeline', source: 'ENTSOG', priority: 999 }
  const missing = { ...rows[1], id: 'missing', summary: null, priority: 999 }
  assert.deepEqual(countryHeadlines([...rows, pipeline, missing]).map(s => s.id), ['production', 'consumption', 'storage'])
})

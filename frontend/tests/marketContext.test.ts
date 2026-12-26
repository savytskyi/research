import test from 'node:test'
import assert from 'node:assert/strict'
import { marketContext, selectContext } from '../server/research/marketContext.ts'
import type { MarketContextData } from '../shared/types/marketContext.ts'

test('context rejects unknown views and handles absent synchronization', async () => {
  assert.equal((await marketContext('/tmp/no-context-fixture', 'macro', null)).prepared_at, null)
  await assert.rejects(marketContext('/tmp/no-context-fixture', '../weather', null))
})
test('US proxies and forecasts remain scoped and separate', () => {
  const data = {
    schema_version: 1,
    series: [
      {
        id:'tsa',
        views:[
          'aviation',
          'consumption'
        ]
      },
      {
        id:'vmt',
        views:[
          'consumption',
          'macro'
        ]
      }
    ],
    outlooks:[{horizon:'6-10'}],
    revisions:[]
  } as unknown as MarketContextData
  assert.deepEqual(selectContext(data,'aviation',null).series.map(s=>s.id),['tsa'])
  assert.deepEqual(selectContext(data,'consumption','US').series.map(s=>s.id),['tsa','vmt'])
  assert.equal(selectContext(data,'aviation',null).outlooks.length,0)
  assert.equal(selectContext(data,'weather',null).outlooks.length,1)
  assert.equal(selectContext(data,'weather','IN').outlooks.length,0)
  assert.equal(selectContext(data,'consumption','IN').series.length,0)
})

test('revision research follows the selected country for existing weather, flights and demand', () => {
  const records = ['US','FR','IN'].flatMap(country=>[
    {country,commodity:'weather',source:'NOAA Weather',metric:'temperature'},
    {country,commodity:'aviation',source:'Eurostat airports',metric:'flights'},
    {country,commodity:'oil',source:'JODI',metric:'consumption'},
  ])
  const data = {series:[],outlooks:[],revisions:records} as unknown as MarketContextData
  for (const view of ['weather','aviation','consumption']) {
    assert.deepEqual(selectContext(data,view,'FR').revisions.map(r=>r.country),['FR'])
    assert.deepEqual(selectContext(data,view,'IN').revisions.map(r=>r.country),['IN'])
  }
  assert.equal(selectContext(data,'weather',null).revisions.length,3)
})

test('prepared schema failures are explicit and fresh failure state overrides retained values', async () => {
  const {mkdtemp,mkdir,writeFile,rm} = await import('node:fs/promises')
  const {tmpdir} = await import('node:os')
  const {join} = await import('node:path')
  const root=await mkdtemp(join(tmpdir(),'context-review-'))
  try {
    await mkdir(join(root,'data/clean/market_context'),{recursive:true})
    await mkdir(join(root,'state'))
    const path=join(root,'data/clean/market_context/prepared.json')
    await writeFile(path,JSON.stringify({schema_version:1,series:null,outlooks:[],revisions:[],methodology:''}))
    await assert.rejects(marketContext(root,'macro',null),/Invalid context schema/)
    const now=new Date().toISOString()
    const data={
      schema_version:1,
      prepared_at:now,
      methodology:'test',
      series:[{
        id:'oil_gas_relative_price',
        title:'ratio',
        kind:'market_context',
        source:'Derived from FRED',
        unit:'MMBtu/bbl',
        frequency:'daily',
        views:['macro'],
        points:[] as {
          date:string;
          value:number
        }[],
        latest:null,
        status:'ok',
        stale_after_days:10,
        checked_at:now
      }],
      outlooks:[],
      revisions:[]
    }
    await writeFile(path,JSON.stringify(data))
    // FRED DCOILWTICO is frozen: its health no longer gates the ratio; the canonical EIA RWTC health does.
    await writeFile(
      join(
        root,
        'state/fred_sync.json'
      ),
      JSON.stringify({sources:{
          wti_daily:{
            status:'frozen',
            checked_at:now
          },
          henry_hub_daily:{
            status:'ok',
            checked_at:now
          }
        }})
    )
    await writeFile(join(root,'state/pricing_health.json'),JSON.stringify({status:'ok',lastCollection:{finishedAt:now,failures:[]}}))
    assert.equal((await marketContext(root,'macro',null)).series[0].status,'ok')
    await writeFile(
      join(
        root,
        'state/pricing_health.json'
      ),
      JSON.stringify({
        status:'partial',
        lastCollection:{
          finishedAt:now,
          failures:[{
            series:'pricing_wti_spot',
            error:'outage'
          }]
        }
      })
    )
    assert.equal((await marketContext(root,'macro',null)).series[0].status,'error')
    data.series[0].points=[{date:'2026-02-30',value:1}]
    await writeFile(path,JSON.stringify(data))
    await assert.rejects(marketContext(root,'macro',null),/Invalid context observation/)
  } finally {await rm(root,{recursive:true,force:true})}
})

test('CPC becomes stale after missed daily issues even before validity ends', async () => {
  const {mkdtemp,mkdir,writeFile,rm} = await import('node:fs/promises')
  const {tmpdir} = await import('node:os')
  const {join} = await import('node:path')
  const root=await mkdtemp(join(tmpdir(),'outlook-review-'))
  try {
    await mkdir(join(root,'data/clean/market_context'),{recursive:true})
    const now=Date.now(), iso=(n:number)=>new Date(now+n*86400000).toISOString().slice(0,10)
    await writeFile(
      join(
        root,
        'data/clean/market_context/prepared.json'
      ),
      JSON.stringify({
        schema_version:1,
        prepared_at:new Date(now).toISOString(),
        methodology:'test',
        series:[],
        revisions:[],
        outlooks:[{
          horizon:'6-10',
          status:'ok',
          publication_date:iso(-4),
          valid_start:iso(2),
          valid_end:iso(6),
          checked_at:new Date(now).toISOString()
        }]
      })
    )
    assert.equal((await marketContext(root,'weather',null)).outlooks[0].stale,true)
  } finally {await rm(root,{recursive:true,force:true})}
})

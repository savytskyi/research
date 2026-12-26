import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm, copyFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { weatherCatalog, weatherHistory, weatherStorms } from '../server/energy/weather.ts'
import { comparisonCandidates, comparisonPoints, stormCategory, weatherRanges } from '../src/lib/weather.ts'
import { rangePoints } from '../src/lib/energy.ts'
import type { EnergySeries } from '../shared/types/energy.ts'

test('weather ranges preserve normals and comparison does not interpolate native dates', () => {
  assert.deepEqual(weatherRanges, ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX'])
  const points = [{ date: '2024-01-01', value: 1, normal: 2 }, { date: '2024-02-15', value: 3, normal: 4 }]
  assert.deepEqual(rangePoints(points, '1M'), [points[1]])
  assert.equal(rangePoints(points, '1M')[0].normal, 4)
  assert.deepEqual(comparisonPoints(points, '2024-01-05', '2024-03-01'), [points[1]])
})

test('comparison filters keep demand/storage distinct from price and production', () => {
  const s = (product: string, metric: string, commodity = 'oil') => ({ product, metric, commodity, title: product } as EnergySeries)
  const series = [
    s(
      'diesel_gasoil',
      'product_supplied'
    ),
    s(
      'diesel_gasoil',
      'stocks'
    ),
    s(
      'gasoline',
      'consumption'
    ),
    s(
      'natural_gas',
      'storage',
      'gas'
    ),
    s(
      'natural_gas',
      'production',
      'gas'
    )
  ]
  assert.deepEqual(comparisonCandidates(series, 'heating'), [series[0]])
  assert.deepEqual(comparisonCandidates(series, 'gas'), [series[3]])
  assert.deepEqual(comparisonCandidates(series, 'distillate'), [series[1]])
  assert.deepEqual(comparisonCandidates(series, 'gasoline'), [series[2]])
  assert.equal(stormCategory(64), 'Hurricane force · category 1')
  assert.equal(stormCategory(137), 'Hurricane force · category 5')
  assert.equal(stormCategory(null), 'Intensity unavailable')
})

test('weather API exposes absent history honestly, validates paths, and surfaces failed refresh', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'weather-api-'))
  try {
    await mkdir(resolve(root, 'config'))
    await copyFile(new URL('../../config/weather_regions.json', import.meta.url), resolve(root, 'config/weather_regions.json'))
    assert.equal((await weatherCatalog(root)).status, 'not_synced')
    assert.equal(await weatherHistory(root, 'us'), null)
    assert.equal((await weatherStorms(root)).points.length, 0)
    await assert.rejects(weatherHistory(root, '../../.env'))
    await assert.rejects(weatherHistory(root, 'unknown'))
    await mkdir(resolve(root, 'data/clean/weather'), { recursive: true })
    await mkdir(resolve(root, 'state'))
    await writeFile(
      resolve(
        root,
        'state/weather_sync.json'
      ),
      JSON.stringify({
        status: 'error',
        regions: { us: {
            status: 'error',
            detail: 'offline'
          } },
        storms: null
      })
    )
    await writeFile(resolve(root, 'data/clean/weather/us.json'), JSON.stringify({ schema_version: 1, region: { id: 'us' }, points: [] }))
    assert.equal((await weatherHistory(root, 'us'))?.health?.detail, 'offline')
    await writeFile(resolve(root, 'data/clean/weather/us.json'), JSON.stringify({ schema_version: 1, region: { id: 'japan' }, points: [] }))
    await assert.rejects(weatherHistory(root, 'us'))
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('comparison chart uses weather start/end without manufacturing observations', async () => {
  const { comparisonChartPoints } = await import('../src/lib/weather.ts')
  assert.deepEqual(comparisonChartPoints([{ date: '2024-01-05', value: 3 }], '2024-01-01', '2024-01-31'), [
    { date: '2024-01-01', value: null }, { date: '2024-01-05', value: 3 }, { date: '2024-01-31', value: null }
  ])
  assert.deepEqual(comparisonChartPoints([], '2024-01-01', '2024-01-31'), [])
})

test('interrupted weather sync cannot expose previous OK health', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'weather-running-'))
  try {
    await mkdir(resolve(root, 'config'))
    await mkdir(resolve(root, 'state'))
    await copyFile(new URL('../../config/weather_regions.json', import.meta.url), resolve(root, 'config/weather_regions.json'))
    await writeFile(
      resolve(
        root,
        'state/weather_sync.json'
      ),
      JSON.stringify({
        status: 'running',
        regions: { us: { status: 'ok' } },
        storms: { status: 'ok' }
      })
    )
    const catalog = await weatherCatalog(root)
    assert.equal(catalog.health.us.status, 'running')
    assert.equal(catalog.storms?.status, 'running')
    assert.equal((await weatherStorms(root)).health?.status, 'running')
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('annual comparisons require a complete calendar year', async () => {
  const { comparisonChartPoints } = await import('../src/lib/weather.ts')
  const points = [{ date: '2025-01-01', value: 20 }, { date: '2026-01-01', value: 30 }]
  assert.deepEqual(comparisonChartPoints(points, '2025-07-01', '2026-10-10', 'annual'), [])
  assert.deepEqual(comparisonChartPoints(points, '2025-01-01', '2025-12-31', 'annual'), [points[0], {date:'2025-12-31',value:null}])
})

test('weighted API returns a selected history and keeps all histories out of the catalog', async () => {
  const { weatherWeighted, weatherGasStorage } = await import('../server/energy/weather.ts')
  const root = await mkdtemp(resolve(tmpdir(), 'weather-weighted-'))
  try {
    await mkdir(resolve(root, 'config'))
    await mkdir(resolve(root, 'state'))
    await mkdir(resolve(root, 'data/clean/weather'), {recursive:true})
    await copyFile(new URL('../../config/weather_regions.json', import.meta.url), resolve(root, 'config/weather_regions.json'))
    const index = {id:'Population/CONUS/hdd',name:'Lower 48',points:[{date:'2026-10-08',value:2,normal:3}]}
    await writeFile(
      resolve(
        root,
        'data/clean/weather/cpc.json'
      ),
      JSON.stringify({
        indices:[index],
        normal_years:[
          1991,
          2020
        ],
        normal_method:'derived',
        source_url:'https://ftp.cpc.ncep.noaa.gov/'
      })
    )
    await writeFile(resolve(root, 'state/weather_sync.json'), JSON.stringify({status:'error',regions:{cpc:{status:'error',detail:'offline'}},storms:null}))
    const catalog = await weatherCatalog(root)
    assert.ok(catalog.regions.some(r=>r.id==='china-east-cadb'))
    assert.equal(catalog.regions.filter(r=>r.country==='CN')[0].id,'china-east-cadb')
    assert.equal('points' in catalog.weighted![0],false)
    const history = await weatherWeighted(root, index.id)
    assert.deepEqual(history?.points,index.points)
    assert.equal(history?.health?.detail,'offline')
    assert.equal(await weatherWeighted(root,'missing'),null)
    assert.equal(await weatherGasStorage(root),null)
    await writeFile(resolve(root, 'data/clean/weather/gas_storage.json'), JSON.stringify({points:[],source_health:{status:'error',detail:'EIA outage'}}))
    await writeFile(resolve(root, 'state/weather_sync.json'), JSON.stringify({status:'ok',regions:{gas_storage:{status:'ok'}},storms:null}))
    assert.equal(await weatherGasStorage(root),null)
  } finally { await rm(root, {recursive:true,force:true}) }
})

test('forecast comparison joins exact dates, converts units, and preserves gaps', async () => {
  const { forecastChartPoints } = await import('../src/lib/weather.ts')
  const forecast = { temperature: 52, hdd: 13, cdd: 0 }
  const daily = ['2026-12-11', '2026-12-12', '2026-12-13'].map(date => ({
    date, valid_from: date, valid_through: date, values: forecast, normal: forecast, prior: null
  }))
  const observed = {
    config: { base_c: (65 - 32) / 1.8 },
    points: [
      { date: '2026-12-10', temperature: 20, hdd: 3, station_count: 7 },
      { date: '2026-12-11', temperature: 10, hdd: 8, station_count: 5 },
      { date: '2026-12-13', temperature: null, hdd: null, station_count: 2 }
    ]
  } as import('../shared/types/weather.ts').WeatherHistory
  const temperatures = forecastChartPoints(daily, observed, 'temperature')
  assert.deepEqual(temperatures.map(point => point.observed), [50, null, null])
  assert.deepEqual(temperatures.map(point => point.difference), [2, null, null])
  assert.equal(temperatures[0].observationStations, 5)
  assert.equal(forecastChartPoints(daily, observed, 'hdd')[0].observed, 14.4)
  assert.equal(forecastChartPoints(daily, { ...observed, config: { ...observed.config, base_c: 15 } }, 'hdd')[0].observed, null)
})

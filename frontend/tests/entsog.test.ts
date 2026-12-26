import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement, type ComponentType } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { pipelineSeries, pipelineRelation } from '../src/lib/entsog.ts'
import { availableRanges, rangePoints, withGaps } from '../src/lib/energy.ts'
import type { EnergySeries } from '../shared/types/energy.ts'
import { loadComponent } from './loadComponent.ts'

const item = (id: string, level: string, origin: string | null, destination: string | null, indicator = 'Physical Flow') => ({
  id,
  source: 'ENTSOG',
  country: destination,
  origin_country: origin,
  destination_country: destination,
  metadata: {
    level,
    name: id,
    indicator
  }
}) as EnergySeries

test('country gas pages include exports as well as imports and exclude aggregate duplication', () => {
  const records = [
    item(
      'import',
      'point',
      'NO',
      'BE'
    ),
    item(
      'export',
      'point',
      'BE',
      'GB'
    ),
    item(
      'aggregate',
      'corridor',
      null,
      null
    ),
    item(
      'unrelated',
      'point',
      'FR',
      'ES'
    ),
    item(
      'nomination',
      'point',
      'BE',
      'GB',
      'Nomination'
    )
  ]
  assert.deepEqual(pipelineSeries(records, 'BE').map(s => s.id), ['export', 'import'])
  assert.equal(pipelineRelation(records[0], 'BE'), 'Imports')
  assert.equal(pipelineRelation(records[1], 'BE'), 'Exports')
  assert.deepEqual(pipelineSeries(records).map(s => s.id), ['aggregate'])
  assert.equal(pipelineSeries(records, undefined, 'points').length, 3)
  assert.equal(pipelineRelation(item('lng', 'point', null, 'BE'), 'BE'), 'LNG → grid')
})

test('flow chart offers every requested range and preserves missing gas days', () => {
  const points = [{ date: '2020-01-01', value: 1 }, { date: '2026-09-01', value: 0 }, { date: '2026-09-03', value: 2 }]
  assert.deepEqual(availableRanges(points, 'daily'), ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX'])
  assert.equal(rangePoints(points, '5Y').length, 2)
  assert.equal(rangePoints(points, 'MAX').length, 3)
  assert.deepEqual(withGaps(rangePoints(points, '1M'), 'daily'), [points[1], { date: '2026-09-02', value: null }, points[2]])
})

test('country overview shares backend summaries and excludes points and corridors from totals', async () => {
  const { countryGasSeries, countryGasPartners } = await import('../src/lib/entsog.ts')
  const total = item('total', 'country', null, null)
  total.country = 'NO'
  total.pipeline_summary = { date: '2024-01-01', current: null, average_7d: null, average_30d: null, yoy_pct: null, coverage_pct: 50 }
  const partner = item('partner', 'partner', 'NO', 'DE')
  const point = item('point', 'point', 'NO', 'DE')
  assert.deepEqual(countryGasSeries([total, partner, point], 'NO'), [total])
  assert.deepEqual(countryGasPartners([total, partner, point], 'NO'), [partner])
  assert.equal(countryGasSeries([total], 'NO')[0].pipeline_summary?.current, null)
})

test('geographic scope changes break chart lines while retaining the original measurement', async () => {
  const { flowCoverageBreaks } = await import('../src/lib/entsog.ts')
  const points = [
    {
      date: '2022-09-30',
      value: 10,
      metadata: { coverage_signature: 'west' }
    },
    {
      date: '2022-10-01',
      value: 20,
      metadata: { coverage_signature: 'west-and-dk' }
    }
  ]
  assert.deepEqual(flowCoverageBreaks(points), [points[0], { date: '2022-10-01', value: null }, points[1]])
  assert.equal(points[1].value, 20)
})

test('reconciled Norway partner directions use backend values and preserve current gaps', async () => {
  const { countryGasPartners } = await import('../src/lib/entsog.ts')
  const de = item('NO-DE', 'partner', 'NO', 'DE')
  const nl = item('NO-NL', 'partner', 'NO', 'NL')
  de.pipeline_summary = { date: '2026-10-09', current: null, average_7d: null, average_30d: null, yoy_pct: null,
    last_complete: { date: '2026-10-08', value: 100 } }
  nl.pipeline_summary = { date: '2026-10-09', current: 20, average_7d: null, average_30d: null, yoy_pct: null }
  const partners = countryGasPartners([de, nl, item('duplicate-meter', 'point', 'NO', 'DE')], 'NO')
  assert.deepEqual(partners.map(s => s.id), ['NO-NL', 'NO-DE'])
  assert.equal(partners[1].pipeline_summary?.current, null)
  assert.equal(partners[1].pipeline_summary?.last_complete?.date, '2026-10-08')
})

test('an uncollected flow is labelled and never shows the older catalog value as current', async t => {
  const { EnergyPipeline } = await loadComponent<{ EnergyPipeline: ComponentType<{ catalog: object }> }>(t, '/src/components/EnergyPipeline.tsx')
  const flow = item('NO-DE', 'corridor', 'NO', 'DE')
  flow.sync_status = 'ok'
  flow.summary = { latest_date: '2025-01-01', latest_value: 987654 } as EnergySeries['summary']
  flow.pipeline_summary = { date: '2026-10-09', current: null, average_7d: null, average_30d: null, yoy_pct: null, collection_status: 'not_collected' }
  const row = (series: EnergySeries) => renderToStaticMarkup(createElement(MemoryRouter, null,
    createElement(EnergyPipeline, { catalog: { series: [series] } }))).match(/<tbody>.*?<\/tbody>/)![0]
  assert.match(row(flow), /Not yet collected/)
  assert.doesNotMatch(row(flow), /987,654|2025-01-01/)
  const reported = row({ ...flow, pipeline_summary: { ...flow.pipeline_summary, current: 12.34, collection_status: undefined } })
  assert.match(reported, /12\.3.*Reported/)
})

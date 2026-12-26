import assert from 'node:assert/strict'
import test from 'node:test'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadEiOilTrade } from '../server/trade/eiOilTrade.ts'

const SNAPSHOT = {
  schema_version: 1,
  source: 'Energy Institute',
  source_url: 'https://www.energyinst.org/statistical-review/resources-and-data-downloads',
  edition: 2026,
  frequency: 'annual',
  raw_sha256: 'ec12',
  areas: {
    us: { label: 'US', kind: 'country', country: 'US' },
    canada: { label: 'Canada', kind: 'country', country: 'CA' },
    europe: { label: 'Europe', kind: 'region' }
  },
  products: { crude_and_products: 'all', crude_and_condensate: 'crude', refined_products: 'products' },
  datasets: {
    movements: { sheet: 'Oil trade movements' },
    area_trade: { sheet: 'Oil - Trade movements in 24-25' },
    inter_area: {
      sheet: 'Oil - Inter-area movements',
      year: 2025
    }
  },
  common_notes: 'Intra-area movements are excluded.',
  limitations: ['Regional values are never allocated to member countries.'],
  reconciled_cells: 104,
  records: [
    {
      dataset: 'movements',
      flow: 'imports',
      area: 'us',
      year: 1980,
      product: 'crude_and_products',
      unit: 'kb/d',
      value: 6735,
      raw_value: 6735,
      source_label: 'US'
    },
    {
      dataset: 'movements',
      flow: 'imports',
      area: 'europe',
      year: 1980,
      product: 'crude_and_products',
      unit: 'kb/d',
      value: 12244,
      raw_value: 12244,
      source_label: 'Europe '
    },
    {
      dataset: 'inter_area',
      origin: 'canada',
      destination: 'us',
      year: 2025,
      product: 'crude_and_condensate',
      unit: 'Mt',
      value: 194.7,
      raw_value: 194.7,
      source_label: 'Canada'
    },
    {
      dataset: 'inter_area',
      origin: 'us',
      destination: 'us',
      year: 2025,
      product: 'crude_and_condensate',
      unit: 'Mt',
      value: null,
      raw_value: 0,
      source_label: 'US',
      intra_area_excluded: true
    }
  ]
}

async function root() {
  const dir = await mkdtemp(join(tmpdir(), 'ei-oil-trade-'))
  await mkdir(join(dir, 'data', 'clean', 'energy_institute'), { recursive: true })
  await mkdir(join(dir, 'state'), { recursive: true })
  await writeFile(join(dir, 'data', 'clean', 'energy_institute', 'oil_trade.json'), JSON.stringify(SNAPSHOT))
  await writeFile(join(dir, 'state', 'energy_institute.json'), JSON.stringify({ processed_at: '2026-10-30T00:00:00+00:00' }))
  return dir
}

test('serves the snapshot with metadata and filters records exactly', async () => {
  const dir = await root()
  const all = await loadEiOilTrade(dir, new URLSearchParams())
  assert.equal(all.meta.edition, 2026)
  assert.equal(all.meta.totalRecords, 4)
  assert.equal(all.meta.processedAt, '2026-10-30T00:00:00+00:00')
  assert.equal(all.records.length, 4)
  const matrix = await loadEiOilTrade(dir, new URLSearchParams({ dataset: 'inter_area', destination: 'us' }))
  assert.deepEqual(matrix.records.map((record) => record.origin), ['canada', 'us'])
  assert.equal(matrix.records[1].value, null)
  const europe = await loadEiOilTrade(dir, new URLSearchParams({ area: 'europe', year: '1980' }))
  assert.deepEqual(europe.records.map((record) => record.value), [12244])
})

test('unknown filter values and missing data are not-found errors, never empty results', async () => {
  const dir = await root()
  await assert.rejects(loadEiOilTrade(dir, new URLSearchParams({ area: 'germany' })), /area not found: germany/)
  await assert.rejects(loadEiOilTrade(dir, new URLSearchParams({ year: '1979' })), /year not found/)
  await assert.rejects(loadEiOilTrade(await mkdtemp(join(tmpdir(), 'ei-empty-')), new URLSearchParams()), /not found/)
})

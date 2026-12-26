import assert from 'node:assert/strict'
import test from 'node:test'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { indexProductTrade, loadJodiProductTrade, monthRange, productBreakdown, productTradeCountries, productTradeSeries } from '../server/trade/jodiProductTrade.ts'
import { deriveTrade, latestReported, seasonalPosition, seasonalTrade } from '../src/lib/jodiProductTrade.ts'
import type { ProductTradePoint } from '../shared/types/jodiProductTrade.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const HEADER = 'REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE,SOURCE_YEAR_FILE'
const row = (area: string, period: string, product: string, flow: string, value: string, unit = 'KBD', assessment = '1') =>
  `${area},${period},${product},${flow},${unit},${value},${assessment},${period.slice(0, 4)}`

const FIXTURE = [
  HEADER,
  row('US', '2025-01', 'TOTPRODS', 'TOTIMPSB', '100'),
  row('US', '2025-01', 'TOTPRODS', 'TOTEXPSB', '300'),
  row('US', '2025-01', 'TOTPRODS', 'TOTIMPSB', '9999', 'KBBL'),
  // A reported "-" and a blank are not observations.
  row('US', '2025-02', 'TOTPRODS', 'TOTIMPSB', '-', 'KBD', '3'),
  row('US', '2025-02', 'TOTPRODS', 'TOTEXPSB', '310'),
  row('US', '2025-03', 'TOTPRODS', 'TOTIMPSB', '0', 'KBD', '2'),
  row('US', '2025-03', 'TOTPRODS', 'TOTEXPSB', ''),
  // Groups deliberately do not add up to the reported total; the total must stay 100/300.
  row('US', '2025-01', 'GASDIES', 'TOTIMPSB', '40'),
  row('US', '2025-01', 'GASDIES', 'TOTEXPSB', '200'),
  row('US', '2025-01', 'KEROSENE', 'TOTIMPSB', '30'),
  row('US', '2025-01', 'JETKERO', 'TOTIMPSB', '25'),
  row('FR', '2025-04', 'TOTPRODS', 'TOTIMPSB', '50'),
  row('NE', '2025-01', 'TOTPRODS', 'TOTIMPSB', '-'),
  ''
].join('\n')

test('series keep missing months null, zero as zero, and never sum product groups into the total', () => {
  const index = indexProductTrade(FIXTURE)
  assert.equal(index.firstPeriod, '2025-01')
  assert.equal(index.lastPeriod, '2025-04')
  const us = productTradeSeries(index, 'US', 'TOTPRODS')
  assert.deepEqual(us.map((point) => point.period), ['2025-01', '2025-02', '2025-03', '2025-04'])
  assert.deepEqual(us.map((point) => point.imports), [100, null, 0, null])
  assert.deepEqual(us.map((point) => point.exports), [300, 310, null, null])
  // Net needs both flows; a missing side never becomes zero.
  assert.deepEqual(us.map((point) => point.net), [-200, null, null, null])
  assert.equal(us[2].importsAssessment, 2)
  const breakdown = productBreakdown(index, 'US', '2025-01')
  assert.deepEqual(
    breakdown.find((item) => item.code === 'TOTPRODS'),
    {
      code: 'TOTPRODS',
      name: 'Total products',
      role: 'total',
      imports: 100,
      exports: 300,
      net: -200
    }
  )
  assert.equal(breakdown.find((item) => item.code === 'JETKERO')?.role, 'of-which')
  assert.equal(breakdown.find((item) => item.code === 'LPG')?.imports, null)
})

test('countries list every reporter with numeric data and nothing else', () => {
  const countries = productTradeCountries(indexProductTrade(FIXTURE), { US: 'United States', FR: 'France' })
  assert.deepEqual(countries.map((item) => item.code), ['FR', 'US'])
  const us = countries.find((item) => item.code === 'US')!
  assert.equal(us.firstPeriod, '2025-01')
  assert.equal(us.lastPeriod, '2025-03')
  assert.equal(us.reportedMonths, 3)
  assert.deepEqual(us.products, ['TOTPRODS', 'KEROSENE', 'JETKERO', 'GASDIES'])
})

test('monthRange crosses year ends', () => {
  assert.deepEqual(monthRange('2024-11', '2025-02'), ['2024-11', '2024-12', '2025-01', '2025-02'])
})

function points(values: Array<[string, number | null, number | null]>): ProductTradePoint[] {
  return values.map(([period, imports, exports]) => ({
    date: `${period}-01`, period, imports, exports,
    net: imports != null && exports != null ? imports - exports : null,
    importsAssessment: null, exportsAssessment: null
  }))
}

test('3-month average needs three reported months and YoY matches the calendar month', () => {
  const months = monthRange('2024-01', '2025-03')
  const input = points(months.map((period, i) => [period, period === '2024-02' ? null : 10 + i, 5]))
  const derived = deriveTrade(input)
  const at = (period: string) => derived.find((point) => point.period === period)!
  assert.equal(at('2024-03').importsAvg3, null)
  assert.equal(at('2024-04').importsAvg3, null)
  assert.equal(at('2024-05').importsAvg3, (12 + 13 + 14) / 3)
  assert.equal(at('2025-01').importsYoy, 12)
  assert.equal(at('2025-01').importsYoyPct, 120)
  assert.equal(at('2025-02').importsYoy, null)
  assert.equal(at('2025-01').netYoy, 12)
  assert.equal(at('2025-01').netYoyPct, null)
  // A gap removed from the input must not shift the YoY base by one row.
  const gapped = deriveTrade(input.filter((point) => point.period !== '2024-06'))
  assert.equal(gapped.find((point) => point.period === '2025-03')!.importsYoy, 12)
})

test('YoY percentage is withheld on a zero base', () => {
  const derived = deriveTrade(points([
    [
      '2024-01',
      0,
      0
    ],
    ...monthRange(
      '2024-02',
      '2024-12'
    ).map((p): [string, null, null] => [
      p,
      null,
      null
    ]),
    [
      '2025-01',
      5,
      0
    ]
  ]))
  assert.equal(derived.at(-1)!.importsYoy, 5)
  assert.equal(derived.at(-1)!.importsYoyPct, null)
})

test('seasonal range needs all five prior years for a month', () => {
  const months = monthRange('2020-01', '2025-02')
  const input = points(months.map((period) => {
    const year = Number(period.slice(0, 4))
    const month = Number(period.slice(5))
    return [period, month === 2 && year === 2021 ? null : year * 10 + month, 0]
  }))
  const rows = seasonalTrade(input, 'imports', 2025)
  assert.equal(rows.length, 12)
  assert.equal(rows[0].current, 20251)
  assert.equal(rows[0].previous, 20241)
  assert.equal(rows[0].average, (20201 + 20211 + 20221 + 20231 + 20241) / 5)
  assert.equal(rows[0].minimum, 20201)
  assert.equal(rows[0].maximum, 20241)
  assert.equal(rows[1].average, null)
  assert.equal(rows[2].current, null)
  const position = seasonalPosition(input, 'imports')!
  assert.equal(position.period, '2025-02')
  assert.equal(position.average, null)
  assert.equal(latestReported(input, 'imports')?.period, '2025-02')
})

test('the endpoint reports source, units, reporting month and collector freshness', async () => {
  const root = await mkdtemp(join(tmpdir(), 'jodi-product-trade-'))
  await mkdir(join(root, 'data', 'clean', 'jodi'), { recursive: true })
  await mkdir(join(root, 'config'))
  await mkdir(join(root, 'state'))
  await writeFile(join(root, 'data', 'clean', 'jodi', 'product_trade_kbd.csv'), FIXTURE)
  await writeFile(join(root, 'config', 'countries.json'), JSON.stringify({ countries: [{ iso2: 'US', display_name: 'United States' }] }))
  await writeFile(join(root, 'state', 'jodi_secondary_manifest.json'), JSON.stringify({ files: {
    2024: { checked_at_utc: '2026-01-01T00:00:00+00:00', last_modified: 'old' },
    2025: { checked_at_utc: '2026-10-24T04:34:19+00:00', last_modified: 'Wed, 21 Oct 2026 15:10:32 GMT' }
  } }))
  const response = await loadJodiProductTrade(root, new URLSearchParams('country=us'))
  assert.equal(response.meta.selectedCountry, 'US')
  assert.equal(response.meta.product, 'TOTPRODS')
  assert.equal(response.meta.unit, 'KBD')
  assert.equal(response.meta.sourceCode, 'TOTPRODS / TOTIMPSB, TOTEXPSB')
  assert.equal(response.meta.latestReportedPeriod, '2025-03')
  assert.equal(response.meta.datasetLastPeriod, '2025-04')
  assert.equal(response.meta.availableDate, '2026-10-24T04:34:19+00:00')
  assert.equal(response.meta.sourceLastModified, 'Wed, 21 Oct 2026 15:10:32 GMT')
  assert.equal(response.breakdown?.period, '2025-03')
  assert.equal(response.countries.find((item) => item.code === 'FR')?.name, 'FR')
  const kerosene = await loadJodiProductTrade(root, new URLSearchParams('country=US&product=KEROSENE'))
  assert.deepEqual(kerosene.points.map((point) => point.imports), [30, null, null, null])
  // With no kerosene reported recently, the breakdown still follows the country's own latest month.
  assert.equal(kerosene.breakdown?.period, '2025-01')
  await assert.rejects(loadJodiProductTrade(root, new URLSearchParams('country=US&product=CRUDEOIL')), /not found/)
  await assert.rejects(loadJodiProductTrade(root, new URLSearchParams('country=NE')), /not found/)
})

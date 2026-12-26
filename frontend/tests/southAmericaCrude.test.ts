import assert from 'node:assert/strict'
import test from 'node:test'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { monthRange, shiftPeriod, type MonthSeries } from '../shared/lib/globalTrade.ts'
import {
  ALL_MEMBERS, BARRELS_PER_TONNE, buildRows, comtradeCandidate, inRange, NAMED, OTHERS, selectValue, summarize, totalChange,
  type ComtradeExport, type Inputs
} from '../shared/lib/southAmericaCrude.ts'
import { comtradeExports, loadSouthAmericaCrude } from '../server/trade/southAmericaCrude.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const series = (values: Record<string, number>): MonthSeries => new Map(Object.entries(values).map(([p, value]) => [p, { value, assessment: 1 }]))
const flat = (start: string, end: string, value: number) => Object.fromEntries(monthRange(start, end).map(p => [p, value]))
const close = (a: number | null | undefined, b: number, eps = 1e-6) => assert.ok(a != null && Math.abs(a - b) < eps, `${a} != ${b}`)

/** Every named exporter and Chile reporting a constant JODI value over the span. */
function fullJodi(start: string, end: string): Map<string, MonthSeries> {
  return new Map([...NAMED.map((c, k) => [c.iso2, series(flat(start, end, 100 * (k + 1)))] as [string, MonthSeries]), ['CL', series(flat(start, end, 0))]])
}

test('Comtrade volume converts over calendar days; mass uses the JODI factor; Guyana is excluded', () => {
  // 3,100,000 bbl in a 31-day month is 100 kb/d; 28-day February: 2,800,000 bbl is 100 kb/d.
  close(comtradeCandidate('CO', '2026-01', { volume: { value: 3_100_000, unit: 'bbl' }, tonnes: 1 })!.kbd, 100)
  close(comtradeCandidate('CO', '2026-02', { volume: { value: 2_800_000, unit: 'bbl' }, tonnes: null })!.kbd, 100)
  // 1 m³ = 6.2898107704 bbl: 31,000 m³ in 31 days is 6.2898 kb/d.
  close(comtradeCandidate('EC', '2026-03', { volume: { value: 31_000, unit: 'm3' }, tonnes: null })!.kbd, 6.289810770432105)
  const mass = comtradeCandidate('BR', '2024-04', { volume: null, tonnes: 3_000_000 })!
  assert.equal(mass.source, 'comtrade_mass')
  close(mass.kbd, 3_000_000 * 7.18 / 30 / 1000)
  assert.equal(comtradeCandidate('PE', '2024-04', { volume: null, tonnes: 1000 }), null, 'Peru has no constant factor')
  assert.equal(comtradeCandidate('GY', '2024-04', { volume: { value: 1, unit: 'bbl' }, tonnes: 1 }), null)
  assert.equal(BARRELS_PER_TONNE.PE, undefined)
})

test('JODI wins over Comtrade; a JODI placeholder zero falls through and is never a value', () => {
  const comtrade = new Map<string, ComtradeExport>([['2026-01', { volume: { value: 3_100_000, unit: 'bbl' }, tonnes: null }]])
  assert.deepEqual(selectValue('CO', '2026-01', series({ '2026-01': 55 }), comtrade), { kbd: 55, source: 'jodi', skippedZero: false })
  assert.equal(selectValue('CO', '2026-01', undefined, comtrade)?.source, 'comtrade_volume')
  const placeholder = series({ ...flat('2024-01', '2025-12', 700), '2026-01': 0 })
  assert.equal(selectValue('VE', '2026-01', placeholder, undefined), null)
  // A zero in a small series is a real zero.
  assert.equal(selectValue('PE', '2026-01', series({ ...flat('2024-01', '2025-12', 10), '2026-01': 0 }), undefined)?.kbd, 0)
})

test('the total is the exact sum of all segments, only for complete months; missing is never zero', () => {
  const jodi = fullJodi('2024-01', '2025-12')
  jodi.get('GY')!.delete('2025-06') // a historical gap
  for (const p of ['2025-11', '2025-12']) jodi.get('PE')!.delete(p) // a reporting lag
  const rows = buildRows({ jodi, comtrade: new Map() }, '2024-01')
  assert.equal(rows.length, 24)
  for (const row of rows) {
    const segments = Object.values(row.values).reduce((sum, cell) => sum + (cell?.kbd ?? 0), 0)
    close(row.reportedSum, segments, 1e-3)
    if (row.complete) close(row.total, segments, 1e-3)
    else assert.equal(row.total, null)
  }
  const june = rows.find(r => r.period === '2025-06')!
  assert.deepEqual(june.missing, [{ iso2: 'GY', kind: 'gap' }])
  assert.equal(june.values.GY, null)
  assert.deepEqual(rows.at(-1)!.missing, [{ iso2: 'PE', kind: 'lag' }])
  assert.deepEqual(rows[0].othersReported, ['CL'])
  assert.deepEqual(rows[0].othersMissing, OTHERS.members.map(m => m.iso2).filter(c => c !== 'CL'))
  // Complete-month total: 100+200+…+700 = 2800 kb/d.
  close(rows[0].total, 2800)
})

test('MoM and YoY need both months complete; a missing country never produces a decline', () => {
  const jodi = fullJodi('2024-01', '2025-12')
  jodi.get('VE')!.delete('2025-11')
  const rows = buildRows({ jodi, comtrade: new Map() }, '2024-01')
  assert.equal(totalChange(rows, '2025-11', 1), null)
  assert.equal(totalChange(rows, '2025-12', 1), null, 'previous month incomplete')
  assert.deepEqual(totalChange(rows, '2025-12', 12), { from: '2024-12', value: 0, pct: 0 })
  const summary = summarize(rows)
  assert.equal(summary.latestComplete?.period, '2025-12')
  assert.equal(summary.latestComplete?.mom, null)
  assert.equal(summary.completeMonths, 23)
  assert.equal(summary.countries.find(c => c.iso2 === 'VE')!.reported, 23)
})

test('ranges keep the newest 3/5/10 years', () => {
  const rows = monthRange('2013-01', '2026-08').map(period => ({ period }))
  assert.equal(inRange(rows, '3Y')[0].period, shiftPeriod('2026-08', -35))
  assert.equal(inRange(rows, '10Y').length, 120)
  assert.equal(inRange(rows, 'ALL').length, rows.length)
})

const row = (extra: Record<string, unknown>) => ({
  flowCode: 'X',
  partnerCode: 0,
  partner2Code: 0,
  cmdCode: '270900',
  customsCode: 'C00',
  motCode: 0,
  ...extra
})

test('Comtrade parser: exports to World only, native volume first, zero volume beside weight is unfilled', () => {
  const parsed = comtradeExports({ periods: {
    202601: { rows: [
          row({
            qtyUnitCode: 8,
            qty: 1e9,
            altQtyUnitCode: 12,
            altQty: 1_000_000,
            netWgt: 1e9
          }),
          row({
            flowCode: 'M',
            qtyUnitCode: 19,
            qty: 5
          }),
          row({
            partnerCode: 842,
            altQtyUnitCode: 19,
            altQty: 9
          })
        ] },
    202602: { rows: [row({ qtyUnitCode: 8, qty: 2e9, altQtyUnitCode: -1, altQty: 0, netWgt: 2e9 })] },
    202603: { rows: [row({ qtyUnitCode: 8, qty: 2e9, altQtyUnitCode: 12, altQty: 0, netWgt: 2e9 })] },
    202604: { rows: [row({ flowCode: 'M', netWgt: 5 })] },
    202605: { rows: [row({ netWgt: 1 }), row({ netWgt: 2 })] }
  } })
  assert.deepEqual(parsed.get('2026-01'), { volume: { value: 1_000_000, unit: 'm3' }, tonnes: 1_000_000 })
  assert.deepEqual(parsed.get('2026-02'), { volume: null, tonnes: 2_000_000 })
  assert.deepEqual(parsed.get('2026-03'), { volume: null, tonnes: 2_000_000 })
  assert.equal(parsed.has('2026-04'), false, 'imports only')
  assert.equal(parsed.has('2026-05'), false, 'conflicting rows')
})

test('loader reads JODI KBD and Comtrade snapshots from a root, without touching anything else', async () => {
  const root = await mkdtemp(join(tmpdir(), 'sa-crude-'))
  await mkdir(join(root, 'data', 'clean', 'jodi'), { recursive: true })
  await mkdir(join(root, 'data', 'clean', 'comtrade'), { recursive: true })
  const header = 'REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE,SOURCE_YEAR_FILE'
  const lines = [header]
  for (const c of NAMED) if (c.iso2 !== 'CO') lines.push(`${c.iso2},2026-01,CRUDEOIL,TOTEXPSB,KBD,100,1,2026`)
  lines.push('CO,2026-01,CRUDEOIL,TOTEXPSB,KBD,,3,2026', 'TT,2026-01,CRUDEOIL,TOTEXPSB,KBD,50,1,2026')
  await writeFile(join(root, 'data', 'clean', 'jodi', 'crude_exports_kbd.csv'), lines.join('\n') + '\n')
  await writeFile(
    join(
      root,
      'data',
      'clean',
      'comtrade',
      'CO.json'
    ),
    JSON.stringify({ periods: { 202601: { rows: [row({
            qtyUnitCode: 19,
            qty: 6_200_000,
            netWgt: 1
          })] } } })
  )
  const result = await loadSouthAmericaCrude(root)
  assert.equal(result.seaborne, false)
  assert.equal(result.title, 'South American Crude Oil Exports')
  assert.equal(result.rows.length, 157) // 2013-01 .. 2026-01
  const jan = result.rows.at(-1)!
  assert.deepEqual(jan.values.CO, { kbd: 200, source: 'comtrade_volume' })
  assert.equal(jan.total, 800)
  assert.equal(jan.values.OTHERS, null, 'Trinidad and Tobago is not a member')
  assert.ok(!ALL_MEMBERS.includes('TT'))
  assert.equal(result.rows[0].complete, false)
})

test('series colours are distinct and Others is last', () => {
  const colors = [...NAMED, OTHERS].map(c => c.color)
  assert.equal(new Set(colors).size, colors.length)
  assert.deepEqual(NAMED.map(c => c.iso2), ['BR', 'VE', 'CO', 'EC', 'GY', 'AR', 'PE'])
  const inputs: Inputs = { jodi: new Map(), comtrade: new Map() }
  assert.deepEqual(buildRows(inputs), [])
})

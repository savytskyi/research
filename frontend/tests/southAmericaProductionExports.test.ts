import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { monthRange, type MonthSeries } from '../shared/lib/globalTrade.ts'
import {
  buildCountry, chartRows, COUNTRIES, fixedRatio, isYoy, lastPeriod, ratioDetail, selectProduction, summarizeCountry,
  type CountryInputs, type ExportSource
} from '../shared/lib/southAmericaProductionExports.ts'
import { loadSouthAmericaProductionExports } from '../server/trade/southAmericaProductionExports.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const series = (values: Record<string, number>): MonthSeries => new Map(Object.entries(values).map(([p, value]) => [p, { value, assessment: 1 }]))
const flat = (start: string, end: string, value: number) => Object.fromEntries(monthRange(start, end).map(p => [p, value]))
const exportsOf = (values: Record<string, number>, source: ExportSource = 'jodi') => new Map(Object.entries(values).map(([p, kbd]) => [p, { kbd, source }]))
const BR = COUNTRIES[0]

test('production: JODI first, EIA only where JODI is missing; placeholder zeros fall through, genuine zeros stay', () => {
  const eia = new Map([['2026-01', 990], ['2026-02', 995]])
  assert.deepEqual(selectProduction('2026-01', series({ '2026-01': 1000 }), eia), { kbd: 1000, source: 'jodi' })
  assert.deepEqual(selectProduction('2026-02', series({ '2026-01': 1000 }), eia), { kbd: 995, source: 'eia' })
  assert.equal(selectProduction('2026-03', series({ '2026-01': 1000 }), eia), null, 'missing stays missing, never zero')
  // A JODI zero after years of ~1 mb/d is a placeholder; Guyana's zero before first oil is real.
  const placeholder = series({ ...flat('2024-01', '2025-12', 1000), '2026-01': 0 })
  assert.deepEqual(selectProduction('2026-01', placeholder, eia), { kbd: 990, source: 'eia' })
  assert.deepEqual(selectProduction('2016-01', series(flat('2013-01', '2016-01', 0)), undefined), { kbd: 0, source: 'jodi' })
})

test('YoY uses the same calendar month a year earlier; comparisons use the latest common month only', () => {
  const inputs: CountryInputs = {
    jodiProduction: series({ ...flat('2025-01', '2026-07', 4000), '2025-07': 3958.839, '2026-07': 4498.419 }),
    // Exports run two months past production (Comtrade); those months must not be compared with older production.
    exports: new Map([
      ...exportsOf({
        ...flat(
          '2025-01',
          '2026-07',
          2000
        ),
        '2025-07': 1979.581,
        '2026-07': 1771.581
      }),
      ...exportsOf(
        {
          '2026-08': 1969,
          '2026-09': 2883
        },
        'comtrade_volume'
      )
    ]),
    crossCheck: new Map([['2025-07', 3958.829], ['2026-07', 4498.423]])
  }
  const rows = buildCountry(inputs, '2025-01', lastPeriod([inputs])!)
  assert.equal(rows.at(-1)!.period, '2026-09')
  const s = summarizeCountry(BR, rows)
  assert.equal(s.common!.period, '2026-07')
  assert.equal(s.latestExports!.period, '2026-09')
  assert.equal(s.latestProduction!.period, '2026-07')
  assert.equal(s.datesDiffer, true)
  const p = s.common!.productionYoy, x = s.common!.exportsYoy
  assert.ok(isYoy(p) && isYoy(x))
  assert.equal(p.from, '2025-07')
  assert.equal(x.from, '2025-07')
  assert.equal(p.value, 539.58)
  assert.equal(x.value, -208)
  assert.equal(p.pct, 13.63)
  assert.equal(s.common!.exportMinusProduction, -747.58)
  assert.equal(s.common!.ratio!.value, 0.394)
  assert.equal(s.common!.ratio!.comparable, true)
  assert.ok(s.flags.some(f => f.includes('Exports are reported to 2026-09; production only to 2026-07')))
})

test('missing and placeholder base months yield a reason, not a number; the last full comparison is reported', () => {
  const inputs: CountryInputs = {
    jodiProduction: series(flat('2024-01', '2026-08', 1100)),
    exports: exportsOf({ ...flat('2024-01', '2025-01', 500), ...flat('2026-04', '2026-08', 900) }),
    exportPlaceholders: new Set(monthRange('2025-07', '2026-03'))
  }
  const s = summarizeCountry(COUNTRIES[2], buildCountry(inputs, '2024-01', '2026-08'))
  assert.equal(s.common!.period, '2026-08')
  assert.ok(isYoy(s.common!.productionYoy))
  assert.deepEqual(s.common!.exportsYoy, { reason: '2025-08 export value is a JODI placeholder zero' })
  assert.equal(s.common!.exportMinusProduction, null)
  assert.equal(s.lastFullComparison, '2025-01')
  const april = summarizeCountry(COUNTRIES[2], buildCountry({ ...inputs, exportPlaceholders: new Set() }, '2024-01', '2026-04'))
  assert.deepEqual(april.common!.exportsYoy, { reason: 'no export value for 2025-04' })
})

test('ratio: never capped, flagged above 1, comparable only when both inputs are JODI, null without production', () => {
  const row = (production: { kbd: number; source: 'jodi' | 'eia' } | null, exported: { kbd: number; source: ExportSource } | null) =>
    buildCountry(
      {
        jodiProduction: production?.source === 'jodi' ? series({ '2026-01': production.kbd }) : undefined,
        eiaProduction: production?.source === 'eia' ? new Map([[
          '2026-01',
          production.kbd
        ]]) : undefined,
        exports: exported ? new Map([[
          '2026-01',
          exported
        ]]) : new Map()
      },
      '2026-01',
      '2026-01'
    )[0]
  const above = ratioDetail(row({ kbd: 630, source: 'eia' }, { kbd: 869.9, source: 'jodi' }))!
  assert.equal(above.value, 1.381)
  assert.equal(above.comparable, false)
  assert.match(above.flag!, /exceed production/)
  assert.match(above.flag!, /Different sources/)
  const ok = ratioDetail(row({ kbd: 1000, source: 'jodi' }, { kbd: 500, source: 'jodi' }))!
  assert.deepEqual(ok, { value: 0.5, comparable: true, flag: null })
  assert.equal(ratioDetail(row({ kbd: 0, source: 'jodi' }, { kbd: 0, source: 'jodi' })), null)
  assert.equal(ratioDetail(row(null, { kbd: 10, source: 'jodi' })), null)
})

test('a constant export/production ratio is flagged as derived exports (Guyana JODI 0.98)', () => {
  const production = flat('2025-01', '2026-03', 0)
  monthRange('2025-01', '2026-03').forEach((p, k) => {
    production[p] = 850 + 7.3 * k
  })
  const exportsValues = Object.fromEntries(Object.entries(production).map(([p, v]) => [p, v * 0.98]))
  const s = summarizeCountry(COUNTRIES[1], buildCountry({ jodiProduction: series(production), exports: exportsOf(exportsValues) }, '2025-01', '2026-03'))
  assert.deepEqual(s.fixedRatio, { value: 0.98, months: 15, window: 15 })
  assert.ok(s.flags.some(f => f.includes('look estimated from production')))
  // Independent measurements (Brazil-like scatter) are not flagged.
  const scattered = Object.fromEntries(Object.entries(production).map(([p, v], k) => [p, v * (0.4 + 0.037 * k)]))
  assert.equal(fixedRatio(buildCountry({ jodiProduction: series(production), exports: exportsOf(scattered) }, '2025-01', '2026-03')), null)
})

test('a large gap between production YoY and the independent cross-check YoY is flagged', () => {
  const inputs: CountryInputs = {
    jodiProduction: series({ '2025-06': 889.4, '2026-06': 949.9 }),
    exports: exportsOf({ '2025-06': 871.6, '2026-06': 964.2 }),
    crossCheck: new Map([['2025-06', 645], ['2026-06', 869]])
  }
  const s = summarizeCountry(COUNTRIES[1], buildCountry(inputs, '2025-06', '2026-06'))
  const cross = s.common!.crossCheck!.yoy
  assert.ok(isYoy(cross))
  assert.equal(cross.value, 224)
  assert.ok(s.flags.some(f => f.startsWith('Production YoY is uncertain: +61 kb/d')))
})

test('chart rows: JODI solid, fallback dashed, segments joined at the boundary, gaps kept', () => {
  const rows = buildCountry(
    {
      jodiProduction: series({
        '2022-11': 3000,
        '2022-12': 3100,
        '2025-01': 3400
      }),
      eiaProduction: new Map([
        [
          '2023-01',
          3200
        ],
        [
          '2023-02',
          3250
        ]
      ]),
      exports: new Map()
    },
    '2022-11',
    '2023-03'
  )
  const data = chartRows(rows)
  assert.deepEqual(data.map(d => [d.period, d.prod, d.prodAlt]), [
    ['2022-11', 3, null], ['2022-12', 3.1, 3.1], ['2023-01', null, 3.2], ['2023-02', null, 3.25], ['2023-03', null, null]
  ])
  assert.ok(data.every(d => d.exp == null && d.expAlt == null))
})

test('server: builds three countries from stored JODI, verified EIA series and OPEC vintages', async () => {
  const root = await mkdtemp(join(tmpdir(), 'sa-prod-'))
  const jodiDir = join(root, 'data', 'clean', 'jodi')
  await mkdir(jodiDir, { recursive: true })
  const header = 'REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE,SOURCE_YEAR_FILE'
  await writeFile(join(jodiDir, 'crude_production_kbd.csv'), [header,
    'BR,2025-03,CRUDEOIL,INDPROD,KBD,3600,1,2025', 'BR,2026-03,CRUDEOIL,INDPROD,KBD,4200,1,2026',
    'GY,2026-03,CRUDEOIL,INDPROD,KBD,,3,2026', 'VE,2025-03,CRUDEOIL,INDPROD,KBD,1048,1,2025', 'VE,2026-03,CRUDEOIL,INDPROD,KBD,1095,1,2026'].join('\n') + '\n')
  await writeFile(join(jodiDir, 'crude_exports_kbd.csv'), [header,
    'BR,2025-03,CRUDEOIL,TOTEXPSB,KBD,1300,1,2025', 'BR,2026-03,CRUDEOIL,TOTEXPSB,KBD,2300,1,2026',
    'GY,2025-03,CRUDEOIL,TOTEXPSB,KBD,600,1,2025', 'GY,2026-03,CRUDEOIL,TOTEXPSB,KBD,880,1,2026'].join('\n') + '\n')
  // EIA: catalog + checksum-verified series (Guyana's production gap is filled from EIA).
  const generation = 'a'.repeat(32)
  const eiaDir = join(root, 'data', 'derived', 'eia_international')
  await mkdir(join(eiaDir, 'generations', generation, 'series'), { recursive: true })
  const catalogSeries = []
  for (const [code, points] of [
    [
      'BRA',
      {
        '2025-03': 3601,
        '2026-03': 4199
      }
    ],
    [
      'GUY',
      {
        '2025-03': 650,
        '2026-03': 914
      }
    ],
    [
      'VEN',
      { '2026-03': 1060 }
    ]
  ] as const) {
    const id = `monthly_57_1_${code}`
    const body = JSON.stringify({ meta: { id }, points: Object.entries(points).map(([p, value]) => ({ date: `${p}-01`, value })) })
    await writeFile(join(eiaDir, 'generations', generation, 'series', `${id}.json`), body)
    catalogSeries.push({ id, sha256: createHash('sha256').update(body).digest('hex') })
  }
  await writeFile(join(eiaDir, 'catalog.json'), JSON.stringify({ generation, series: catalogSeries, comparisons: [], health: {} }))
  // OPEC: one verified vintage with Venezuela secondary sources.
  const opecDir = join(root, 'data', 'derived', 'opec')
  await mkdir(opecDir, { recursive: true })
  const report = JSON.stringify({ production: [
    { basis: 'secondary', country: 'Venezuela', quantity: 'crude_production', period: '2025-03', value: 933 },
    { basis: 'secondary', country: 'Venezuela', quantity: 'crude_production', period: '2026-03', value: 988 },
    { basis: 'direct', country: 'Venezuela', quantity: 'crude_production', period: '2026-03', value: 1095 }] })
  const sha = createHash('sha256').update(report).digest('hex')
  await writeFile(join(opecDir, `2026-06-${sha}.json`), report)
  await writeFile(
    join(
      opecDir,
      'index.json'
    ),
    JSON.stringify({
      vintages: [{
        vintage: '2026-06',
        file: `2026-06-${sha}.json`,
        sha256: sha
      }],
      poll_status: 'ok',
      failures: []
    })
  )

  const result = await loadSouthAmericaProductionExports(root)
  assert.deepEqual(result.countries.map(c => c.iso2), ['BR', 'GY', 'VE'])
  const [br, gy, ve] = result.countries
  assert.equal(br.rows[0].period, '2013-01')
  assert.equal(br.common!.period, '2026-03')
  assert.ok(isYoy(br.common!.productionYoy) && br.common!.productionYoy.value === 600)
  assert.ok(isYoy(br.common!.exportsYoy) && br.common!.exportsYoy.value === 1000)
  assert.equal(br.common!.exportMinusProduction, 400)
  assert.equal(br.common!.crossCheck!.kbd, 4199)
  assert.deepEqual(gy.common!.production, { kbd: 914, source: 'eia' })
  assert.equal(gy.common!.ratio!.comparable, false)
  assert.equal(gy.common!.crossCheck!.kbd, 914)
  assert.equal(ve.common, null, 'Venezuela has production but no export value in the fixture')
  assert.equal(ve.latestProduction!.kbd, 1095)
  assert.equal(ve.rows.find(r => r.period === '2026-03')!.crossCheck, 988, 'OPEC secondary sources, not direct communication')
  assert.ok(result.inputs.some(i => i.name.includes('OPEC') && i.newestPeriod === '2026-03'))
})

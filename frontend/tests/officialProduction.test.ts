import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { loadOfficialProduction } from '../server/energy/officialProduction.ts'

test('official production filters country, verifies history shard and rejects unsupported geography', async () => {
  const root = await mkdtemp(join(tmpdir(), 'official-production-'))
  try {
    const base = join(root, 'data/clean/official_production/prepared')
    await mkdir(join(base, 'history'), { recursive: true })
    const history = JSON.stringify({ source_series_id: 'CA/crude/national', country: 'CA', points: [{ period: '2024-01', value: 3 }] })
    const digest = createHash('sha256').update(history).digest('hex')
    const entry = { source_series_id: 'CA/crude/national', country: 'CA', points: [], history_file: `history/${digest}.json`, history_sha256: digest }
    await writeFile(join(base, entry.history_file), history)
    await writeFile(
      join(
        base,
        'production.json'
      ),
      JSON.stringify({
        schema_version: 1,
        series: [
          entry,
          { country: 'NO' }
        ],
        jodi: [
          { country: 'CA' },
          { country: 'NO' }
        ],
        forecasts: [{ country: 'CA' }],
        contributions: [{ country: 'NO' }]
      })
    )
    const country = await loadOfficialProduction(root, 'CA')
    assert.equal(country.series.length, 1)
    assert.equal(country.jodi.length, 1)
    assert.equal(country.contributions.length, 0)
    await mkdir(join(root, 'state'), { recursive: true })
    await writeFile(
      join(
        root,
        'state/official_production.json'
      ),
      JSON.stringify({
        files: { ca: {
            source: 'Statistics Canada',
            status: 'failed'
          } },
        publication: {
          status: 'failed',
          error: 'checksum failure'
        }
      })
    )
    const health = await loadOfficialProduction(root, 'CA')
    assert.equal(health.publication?.status, 'failed')
    const loaded = await loadOfficialProduction(root, 'CA', entry.source_series_id)
    assert.equal(loaded.series[0].points[0].value, 3)
    await assert.rejects(loadOfficialProduction(root, 'US'), /Unsupported/)
    await assert.rejects(loadOfficialProduction(root, 'NO', entry.source_series_id), /unavailable/)
    await writeFile(join(base, entry.history_file), '{}')
    await assert.rejects(loadOfficialProduction(root, 'CA', entry.source_series_id), /checksum/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('growth comparison requires every country and chart inserts missing calendar months', async () => {
  const { commonGrowthPeriod, productionChartPoints } = await import('../src/lib/officialProduction.ts')
  const rows = [{ country: 'CA', period: '2025-01', growth_kbd: 1 }, { country: 'BR', period: '2025-01', growth_kbd: 1 }]
  assert.equal(commonGrowthPeriod(rows), null)
  rows.push({ country: 'NO', period: '2025-01', growth_kbd: 1 })
  assert.equal(commonGrowthPeriod(rows), '2025-01')
  const point = { period: '2024-01', value: 1, mom: null, yoy: null, mom_pct: null, yoy_pct: null, ma3: null, ma12: null, contributors: 1 }
  const chart = productionChartPoints([point, { ...point, period: '2024-03' }])
  assert.deepEqual(chart.map(p => p.date), ['2024-01-01', '2024-02-01', '2024-03-01'])
  assert.equal(chart[1].value, null)
})

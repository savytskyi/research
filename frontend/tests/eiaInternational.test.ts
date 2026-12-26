import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { loadEiaInternational } from '../server/energy/eiaInternational.ts'

test('international snapshot pins generation, checks hashes and rejects unsafe identifiers', async () => {
  const root = await mkdtemp(join(tmpdir(), 'ies-'))
  try {
    const generation = 'a'.repeat(32), id = 'monthly_57_1_SAU'
    const base = join(root, 'data/derived/eia_international'), snapshot = join(base, 'generations', generation)
    await mkdir(join(snapshot, 'series'), { recursive: true })
    const body = JSON.stringify({ points: [{ date: '2025-01-01', value: 100 }] })
    const catalog = { generation, series: [{ id, sha256: createHash('sha256').update(body).digest('hex') }], comparisons: [], health: {} }
    await writeFile(join(base, 'catalog.json'), JSON.stringify(catalog))
    await writeFile(join(snapshot, 'catalog.json'), JSON.stringify(catalog))
    await writeFile(join(snapshot, 'series', `${id}.json`), body)
    assert.equal((await loadEiaInternational(root, id, generation)).points[0].value, 100)
    await assert.rejects(loadEiaInternational(root, '../../secret'), /Invalid/)
    await assert.rejects(loadEiaInternational(root, id, '../bad'), /Invalid/)
    await assert.rejects(loadEiaInternational(root, 'monthly_57_1_RUS', generation), /not found/)
    await writeFile(join(snapshot, 'catalog.json'), JSON.stringify({ ...catalog, series: [{ id }] }))
    await assert.rejects(loadEiaInternational(root, id, generation), /Missing.*checksum/)
    await writeFile(join(snapshot, 'catalog.json'), JSON.stringify(catalog))
    await writeFile(join(snapshot, 'series', `${id}.json`), '{}')
    await assert.rejects(loadEiaInternational(root, id, generation), /checksum/)
    await mkdir(join(root, 'state'))
    await writeFile(join(root, 'state/eia_international.json'), JSON.stringify({ monthly_production: { status: 'error' } }))
    assert.equal((await loadEiaInternational(root)).health.monthly_production.status, 'error')
  } finally { await rm(root, { recursive: true, force: true }) }
})

import { comparisonGaps } from '../src/lib/eiaInternational.ts'
test('source comparisons break at missing common months and preserve calendar year rollover', () => {
  const points = comparisonGaps([
    {
      date: '2024-12-01',
      eia: 100,
      other: 90
    },
    {
      date: '2025-01-01',
      eia: 101,
      other: 91
    },
    {
      date: '2025-03-01',
      eia: 103,
      other: 93
    }
  ])
  assert.deepEqual(points[2], { date: '2025-02-01', eia: null, other: null })
  assert.equal(points.length, 4)
})

import { currentFreshness } from '../server/energy/eiaInternational.ts'
test('cached freshness advances independently of synchronization and handles future/missing dates', () => {
  const meta = { frequency: 'monthly', last_numeric_period: '2026-06-01' }
  assert.equal(currentFreshness(meta, new Date('2026-10-12')).reporting_delay_days, 104)
  assert.equal(currentFreshness(meta, new Date('2026-10-12')).freshness, 'fresh')
  assert.equal(currentFreshness(meta, new Date('2027-01-01')).freshness, 'stale')
  assert.equal(currentFreshness(meta, new Date('2026-01-01')).freshness, 'future')
  assert.equal(currentFreshness({ frequency: 'annual', last_numeric_period: '2024-01-01' }, new Date('2026-10-12')).reporting_delay_days, 650)
  assert.equal(currentFreshness({ last_numeric_period: null }).freshness, 'missing')
})
test('live collector success cannot hide a prepared checksum failure', async () => {
  const root = await mkdtemp(join(tmpdir(), 'ies-health-'))
  try {
    const base = join(root, 'data/derived/eia_international')
    await mkdir(base, { recursive: true })
    await mkdir(join(root, 'state'))
    await writeFile(
      join(
        base,
        'catalog.json'
      ),
      JSON.stringify({
        series: [{
          frequency: 'monthly',
          last_numeric_period: '2026-06-01'
        }],
        comparisons: [],
        health: { monthly_production: {
            status: 'error',
            error: 'checksum mismatch'
          } }
      })
    )
    await writeFile(join(root, 'state/eia_international.json'), JSON.stringify({ monthly_production: { status: 'ok' } }))
    const result = await loadEiaInternational(root, undefined, undefined, new Date('2027-01-01'))
    assert.equal(result.health.monthly_production.status, 'error')
    assert.equal(result.health.monthly_production.error, 'checksum mismatch')
    assert.equal(result.series[0].freshness, 'stale')
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('malformed collector state leaves verified presentation available with an error', async () => {
  const root = await mkdtemp(join(tmpdir(), 'ies-state-'))
  try {
    const base = join(root, 'data/derived/eia_international')
    await mkdir(base, { recursive: true })
    await mkdir(join(root, 'state'))
    await writeFile(join(base, 'catalog.json'), JSON.stringify({ series: [], comparisons: [], health: {} }))
    await writeFile(join(root, 'state/eia_international.json'), '{bad')
    const result = await loadEiaInternational(root)
    assert.equal(result.health.collector_state.status, 'error')
    assert.deepEqual(result.series, [])
  } finally { await rm(root, { recursive: true, force: true }) }
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, readFile, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { createHash } from 'node:crypto'
import { loadShipping } from '../server/trade/shipping.ts'

test('Shipping API distinguishes absent history, verifies snapshots and strips raw evidence', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'shipping-api-'))
  try {
    await mkdir(resolve(root, 'config'), { recursive: true })
    for (const name of ['gfw_shipping.json', 'gfw_shipping_regions.json']) {
      await writeFile(resolve(root, 'config', name), await readFile(new URL(`../../config/${name}`, import.meta.url)))
    }
    const empty = await loadShipping(root, 'hormuz')
    assert.equal(empty.regions.length, 18)
    assert.equal(empty.points.length, 0)
    assert.match(empty.error!, /No regional history/)
    await assert.rejects(() => loadShipping(root, '../bad'), /not found/)
    const folder = 'data/clean/gfw_shipping/versions/test'
    await mkdir(resolve(root, folder), { recursive: true })
    const rows = [{ record_id: 'r1', revision_id: 'v1', region_id: 'hormuz', region_sha256: 'h1',
      timestamp: '2026-09-30T00:00:00Z', vessel_type: 'unknown', vessels: [], native: { privateRaw: true }, raw_receipt: { raw_path: '/raw' } }]
    const files: Record<string, { path: string; sha256: string }> = {}
    for (const [name, value] of [['revisions', rows], ['daily', [{ region_id: 'hormuz', region_sha256: 'h1', date: '2026-09-30', value: null }]]] as const) {
      const content = JSON.stringify(value)
      const path = `${folder}/${name}.json`
      await writeFile(resolve(root, path), content)
      files[name] = { path, sha256: createHash('sha256').update(content).digest('hex') }
    }
    const manifest = { schema_version: 1, computed_at: '2026-10-08', config: { history_start: '2025-09-01' }, scopes: {}, files }
    const pointer = resolve(root, 'data/clean/gfw_shipping/current.json')
    await writeFile(pointer, JSON.stringify(manifest))
    const result = await loadShipping(root, 'hormuz')
    assert.equal(result.error, null)
    assert.equal(result.points[0].value, null)
    assert.equal(result.observation_count, 1)
    assert.equal('native' in result.observations[0], false)
    assert.equal('raw_receipt' in result.observations[0], false)
    manifest.files.daily.sha256 = 'incorrect'
    await writeFile(pointer, JSON.stringify(manifest))
    const broken = await loadShipping(root, 'hormuz')
    assert.match(broken.error!, /integrity/)
    assert.equal(broken.points.length, 0)
    assert.equal(broken.observations.length, 0)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('prepared shipping shards avoid ledger reads, bound history, preserve unknowns and surface failed scopes', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'shipping-prepared-'))
  try {
    await mkdir(resolve(root, 'config'), { recursive: true })
    for (const name of [
      'gfw_shipping.json',
      'gfw_shipping_regions.json'
    ]) await writeFile(
      resolve(
        root,
        'config',
        name
      ),
      await readFile(new URL(`../../config/${name}`, import.meta.url))
    )
    const folder = 'data/clean/gfw_shipping/versions/prepared'
    await mkdir(resolve(root, folder), { recursive: true })
    const value = {
      points: [{ date: '2020-01-01', value: null }, { date: '2026-10-05', value: null, observed_vessel_count: 23, unknown_vessel_count: 23 }],
      observations: [],
      observation_count: 23,
      coverage: {
        region_id: 'hormuz',
        latest_observation: '2020-01-01',
        freshness_threshold_days: 7,
        freshness: 'current',
        products: [{
          product: 'ais_presence',
          status: 'partial'
        }]
      }
    }
    const content = JSON.stringify(value)
    const path = `${folder}/hormuz.frontend.json`
    await writeFile(resolve(root, path), content)
    const entry = { path, sha256: createHash('sha256').update(content).digest('hex') }
    const manifest = {
      schema_version: 1,
      computed_at: '2026-10-10',
      config: { history_start: '2012-01-01' },
      scopes: {},
      files: {},
      frontend: { hormuz: entry }
    }
    await writeFile(resolve(root, 'data/clean/gfw_shipping/current.json'), JSON.stringify(manifest))
    await mkdir(resolve(root, 'state'), { recursive: true })
    await writeFile(
      resolve(
        root,
        'state/gfw_shipping_failures.json'
      ),
      JSON.stringify({ f: {
          region_id: 'hormuz',
          product: 'ais_presence',
          detail: 'HTTP 429'
        } })
    )
    const result = await loadShipping(root, 'hormuz', 30)
    assert.equal(result.error, null)
    assert.equal(result.points.length, 1)
    assert.equal(result.points[0].value, null)
    assert.equal(result.points[0].observed_vessel_count, 23)
    assert.equal(result.coverage?.freshness, 'stale')
    assert.equal(result.coverage?.products[0].status, 'failed')
    assert.equal((await loadShipping(root, 'hormuz', 0)).points.length, 2)
    entry.sha256 = 'broken'
    await writeFile(resolve(root, 'data/clean/gfw_shipping/current.json'), JSON.stringify(manifest))
    assert.match((await loadShipping(root, 'hormuz')).error!, /integrity/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

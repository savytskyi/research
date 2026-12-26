import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadEiaPetroleum } from '../server/energy/eiaPetroleum.ts'

test('petroleum API missing catalog has explicit empty coverage', async () => {
  const root = await mkdtemp(join(tmpdir(), 'eia-petroleum-'))
  try {
    const catalog = await loadEiaPetroleum(root)
    assert.equal(catalog.generated_at, null)
    assert.deepEqual(catalog.series, [])
  } finally { await rm(root, { recursive: true, force: true }) }
})
test('petroleum API preserves null observations, releases and source status', async () => {
  const root = await mkdtemp(join(tmpdir(), 'eia-petroleum-'))
  try {
    const base = join(root, 'data/derived/eia_petroleum/series')
    await mkdir(base, { recursive: true })
    const payload = {
      meta: {
        frequency: 'monthly',
        publication_status: 'monthly_revisable'
      },
      points: [{
        date: '2025-01-01',
        value: null,
        release_date: null
      }]
    }
    await writeFile(join(base, 'MCRFPTX2.json'), JSON.stringify(payload))
    await writeFile(join(root, 'data/derived/eia_petroleum/catalog.json'), JSON.stringify({ series: [{ id: 'MCRFPTX2' }] }))
    assert.deepEqual(await loadEiaPetroleum(root, 'MCRFPTX2'), payload)
    await assert.rejects(loadEiaPetroleum(root, '../../.env'), /Invalid/)
    await assert.rejects(loadEiaPetroleum(root, '%2e%2e'), /Invalid/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('petroleum API pins generations and restricts histories to catalog IDs', async () => {
  const root = await mkdtemp(join(tmpdir(), 'eia-petroleum-'))
  try {
    const base = join(root, 'data/derived/eia_petroleum')
    const generation = 'a'.repeat(32)
    const archive = join(base, 'generations', generation)
    await mkdir(join(archive, 'series'), { recursive: true })
    const catalog = { generation, series: [{ id: 'old' }], health: {} }
    await writeFile(join(archive, 'catalog.json'), JSON.stringify(catalog))
    await writeFile(join(archive, 'series/old.json'), JSON.stringify({ points: [{ value: 12 }] }))
    await writeFile(join(base, 'catalog.json'), JSON.stringify({ series: [] }))
    assert.deepEqual(await loadEiaPetroleum(root, 'old', generation), { points: [{ value: 12 }] })
    await assert.rejects(loadEiaPetroleum(root, 'old'), /not found/)
    await assert.rejects(loadEiaPetroleum(root, 'orphan', generation), /not found/)
    await assert.rejects(loadEiaPetroleum(root, 'old', '../escape'), /Invalid/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('petroleum API exposes current synchronization errors over cached catalog health', async () => {
  const root = await mkdtemp(join(tmpdir(), 'eia-petroleum-'))
  try {
    const base = join(root, 'data/derived/eia_petroleum')
    await mkdir(base, { recursive: true })
    await mkdir(join(root, 'state'))
    await writeFile(join(base, 'catalog.json'), JSON.stringify({ series: [], health: { eia_company: { status: 'ok' } } }))
    await writeFile(join(root, 'state/eia_company.json'), JSON.stringify({ status: 'error', error: 'outage' }))
    const catalog = await loadEiaPetroleum(root)
    assert.equal(catalog.health.eia_company.status, 'error')
    assert.equal(catalog.health.eia_company.error, 'outage')
  } finally { await rm(root, { recursive: true, force: true }) }
})

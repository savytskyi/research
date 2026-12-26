import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadPetroleumTrade } from '../server/trade/petroleumTrade.ts'

test('detailed trade uses prepared shards, checks integrity, and refuses unknown selections and paths', async () => {
  const root = await mkdtemp(join(tmpdir(), 'petroleum-trade-'))
  try {
    const base = join(root, 'data/derived/petroleum_trade')
    await mkdir(join(base, 'slices'), { recursive: true })
    const content = JSON.stringify({ schema_version: 1, rows: [{ period: '2024-01', value: 0 }] })
    const sha256 = createHash('sha256').update(content).digest('hex')
    const id = '01234567890123456789'
    const entry = { id, file: `slices/${id}-${sha256.slice(0, 20)}.json`, sha256 }
    const index = { schema_version: 1, slices: [entry] }
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await writeFile(join(base, entry.file), content)
    assert.deepEqual(await loadPetroleumTrade(root, null), index)
    assert.deepEqual(await loadPetroleumTrade(root, id), JSON.parse(content))
    await assert.rejects(loadPetroleumTrade(root, '../../.env'), /unavailable/)
    await writeFile(join(base, entry.file), '{}')
    await assert.rejects(loadPetroleumTrade(root, id), /checksum mismatch/)
    entry.file = '../../../.env'
    await writeFile(join(base, 'index.json'), JSON.stringify(index))
    await assert.rejects(loadPetroleumTrade(root, id), /Invalid detailed trade shard path/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('detailed trade rejects unsupported prepared schemas', async () => {
  const root = await mkdtemp(join(tmpdir(), 'petroleum-trade-'))
  try {
    const base = join(root, 'data/derived/petroleum_trade')
    await mkdir(base, { recursive: true })
    await writeFile(join(base, 'index.json'), JSON.stringify({ schema_version: 99, slices: [] }))
    await assert.rejects(loadPetroleumTrade(root, null), /Unsupported/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('trade health preserves collected sources and overlays newer Comtrade failures', async () => {
  const root = await mkdtemp(join(tmpdir(), 'petroleum-health-'))
  try {
    const base = join(root, 'data/derived/petroleum_trade')
    await mkdir(base, { recursive: true })
    await mkdir(join(root, 'state'), { recursive: true })
    await writeFile(
      join(
        base,
        'index.json'
      ),
      JSON.stringify({
        schema_version: 1,
        slices: [],
        health: { sources: { 'UN Comtrade': {
              status: 'ok',
              detail: 'published history'
            } } }
      })
    )
    await writeFile(join(root, 'state/petroleum_trade_health.json'), JSON.stringify({ sources: { Comext: { status: 'ok', detail: 'complete' } } }))
    let index = await loadPetroleumTrade(root, null)
    assert.equal(index.health.sources['UN Comtrade'].status, 'ok')
    assert.equal(index.health.sources.Comext.status, 'ok')
    await writeFile(join(root, 'state/comtrade_sync.json'), JSON.stringify({ status: 'error', detail: 'HTTP 403; snapshots retained' }))
    index = await loadPetroleumTrade(root, null)
    assert.equal(index.health.sources['UN Comtrade'].status, 'error')
    assert.equal(index.health.sources.Comext.status, 'ok')
  } finally { await rm(root, { recursive: true, force: true }) }
})

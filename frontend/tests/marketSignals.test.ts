import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadMarketSignals, MarketSignalsApiError } from '../server/research/marketSignals.ts'

import type { PythonRunner } from '../server/infra/pythonCli.ts'
import { commitMarker } from '../server/storage/storagePaths.ts'

const q = (query: string) => new URLSearchParams(query)

async function rejectsWith(promise: Promise<unknown>, status: number, pattern: RegExp) {
  await assert.rejects(promise, (error: unknown) => {
    assert.ok(error instanceof MarketSignalsApiError, String(error))
    assert.equal(error.status, status)
    assert.match(error.message, pattern)
    return true
  })
}

test('market signals API layer validates requests, relays Python errors and caches responses', async () => {
  const root = await mkdtemp(join(tmpdir(), 'market-signals-api-'))
  const calls: string[][] = []
  const runner = (stdout: string): PythonRunner => async args => {
    calls.push(args)
    return stdout
  }
  try {
    await rejectsWith(loadMarketSignals(root, 'secrets', q(''), runner('{}')), 404, /endpoint not found/)
    await rejectsWith(loadMarketSignals(root, 'ranked', q('limt=5'), runner('{}')), 400, /Unknown market signals parameter: limt/)
    await rejectsWith(loadMarketSignals(root, 'ranked', q('limit=5&limit=6'), runner('{}')), 400, /Repeated/)
    assert.equal(calls.length, 0)

    const ok = runner(JSON.stringify({ ok: true, data: { total: 0, items: [] } }))
    assert.deepEqual(await loadMarketSignals(root, 'ranked', q('limit=5&min_tier=high'), ok), { total: 0, items: [] })
    assert.deepEqual(calls[0], ['-m', 'backend.analytics.market_signals.api', 'ranked', JSON.stringify({ limit: '5', min_tier: 'high' })])
    await loadMarketSignals(root, 'ranked', q('min_tier=high&limit=5'), ok)  // same request, other order: cached
    assert.equal(calls.length, 1)

    const lockDirectory = join(root, 'state', 'storage', 'locks')
    await mkdir(lockDirectory, { recursive: true })
    await writeFile(await commitMarker(root, 'research'), 'published signals')
    const updated = runner(JSON.stringify({ ok: true, data: { total: 1, items: [] } }))
    assert.deepEqual(await loadMarketSignals(root, 'ranked', q('limit=5&min_tier=high'), updated), { total: 1, items: [] })
    assert.equal(calls.length, 2)

    await rejectsWith(loadMarketSignals(root, 'signal', q('id=x'),
      runner(JSON.stringify({ ok: false, status: 404, error: 'signal not found: x' }))), 404, /signal not found/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

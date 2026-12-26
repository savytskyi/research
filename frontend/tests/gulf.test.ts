import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { applyGulfFreshness, gulfDisruptions } from '../server/trade/gulf.ts'
import type { GulfSnapshot } from '../shared/types/gulf.ts'
const now = Date.parse('2024-09-17T20:00:00Z')
const snapshot = () => ({
  schema_version: 1,
  events: [],
  reports: [],
  sources: { bsee: {
      status: 'ok',
      checked_at: '2024-09-17T19:00:00Z'
    } },
  latest_report: {
    published_date: '2024-09-17',
    survey_at: '2024-09-17T16:30:00Z',
    final_report: false
  },
  current_estimated_oil_bpd: 100
} as unknown as GulfSnapshot)
test('freshness expires at request time, final and failed sources never imply zero', () => {
  assert.equal(applyGulfFreshness(snapshot(), now).current_estimated_oil_bpd, 100)
  assert.equal(applyGulfFreshness(snapshot(), now + 3 * 86400000).current_estimated_oil_bpd, null)
  const final = snapshot()
  final.latest_report!.final_report = true
  assert.equal(applyGulfFreshness(final, now).current_estimated_oil_bpd, null)
  const failed = snapshot()
  failed.sources.bsee.status = 'error'
  assert.equal(applyGulfFreshness(failed, now).current_estimated_oil_bpd, null)
  failed.sources.bsee.status = 'running'
  assert.equal(applyGulfFreshness(failed, now).current_estimated_oil_bpd, null)
  const stale = snapshot()
  stale.sources.bsee.checked_at = '2024-09-15T00:00:00Z'
  assert.equal(applyGulfFreshness(stale, now).sources.bsee.status, 'stale')
  assert.equal(applyGulfFreshness(stale, now).current_estimated_oil_bpd, null)
  const zero = snapshot()
  zero.current_estimated_oil_bpd = 0
  assert.equal(applyGulfFreshness(zero, now).current_estimated_oil_bpd, 0)
})
test('API missing snapshot is null and malformed data is rejected', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'gulf-api-'))
  try {
    assert.equal(await gulfDisruptions(root), null)
    await mkdir(resolve(root, 'data/clean/gulf'), { recursive: true })
    await writeFile(resolve(root, 'data/clean/gulf/disruptions.json'), JSON.stringify({ schema_version: 2 }))
    await assert.rejects(gulfDisruptions(root), /Invalid Gulf/)
  } finally { await rm(root, { recursive: true, force: true }) }
})
test('future source checks and failed newsroom discovery suppress current estimates', () => {
  const data = snapshot()
  data.sources.bsee.checked_at = '2024-09-18T00:00:00Z'
  assert.equal(applyGulfFreshness(data, now).current_estimated_oil_bpd, null)
  data.sources.bsee.checked_at = '2024-09-17T19:00:00Z'
  data.sources.bsee_newsroom = { status: 'error', checked_at: '2024-09-17T19:00:00Z' }
  assert.equal(applyGulfFreshness(data, now).current_estimated_oil_bpd, null)
})
test('API overlays interrupted health and suppresses mixed snapshot generations', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'gulf-health-'))
  try {
    await mkdir(resolve(root,'data/clean/gulf'),{ recursive:true })
    await mkdir(resolve(root,'state'))
    const data = snapshot()
    data.fetched_at = new Date().toISOString()
    data.latest_report!.survey_at = data.fetched_at
    data.sources.bsee.checked_at = data.fetched_at
    await writeFile(resolve(root,'data/clean/gulf/disruptions.json'),JSON.stringify(data))
    await writeFile(resolve(root,'state/gulf_sync.json'),JSON.stringify({ sources: { bsee:{ status:'running',checked_at:data.fetched_at } } }))
    assert.equal((await gulfDisruptions(root))!.current_estimated_oil_bpd,null)
    await writeFile(resolve(root,'state/gulf_sync.json'),JSON.stringify({ snapshot_fetched_at:'different-generation',sources:data.sources }))
    assert.equal((await gulfDisruptions(root))!.current_estimated_oil_bpd,null)
  } finally { await rm(root,{ recursive:true,force:true }) }
})

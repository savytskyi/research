import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { loadSyncProgress, loadSyncStatus } from '../server/operations/syncState.ts'

test('sync state tolerates missing files and isolates damaged progress from other tiers', async t => {
  const root = await mkdtemp(join(tmpdir(), 'research-sync-state-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  assert.deepEqual(await loadSyncStatus(root), { status: null, qualityFailures: [], qualityReportAt: null })
  assert.deepEqual((await loadSyncProgress(root)).runs, [])

  const state = join(root, 'state')
  await mkdir(state)
  const progress = { description: '', focused: false, started_at: '', updated_at: '', finished_at: null, steps: [] }
  await Promise.all([
    writeFile(join(state, 'sync_progress_fast.json'), JSON.stringify({ ...progress, tier: 'fast', pid: process.pid })),
    writeFile(join(state, 'sync_progress_slow.json'), JSON.stringify({ ...progress, tier: 'slow', pid: 0 })),
    writeFile(join(state, 'sync_progress_daily.json'), '{')
  ])
  const runs = (await loadSyncProgress(root)).runs.map(({ tier, alive }) => [tier, alive]).sort()
  assert.deepEqual(runs, [['fast', true], ['slow', false]])
})

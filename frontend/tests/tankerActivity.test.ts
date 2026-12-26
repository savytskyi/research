import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadTankerActivity } from '../server/trade/tankerActivity.ts'
import { createHash } from 'node:crypto'

test('missing pilot generation is explicit; corrupt generations fail', async () => {
  const root = await mkdtemp(join(tmpdir(), 'tanker-activity-'))
  try {
    const missing = await loadTankerActivity(root)
    assert.equal(missing.collection_status, 'not_processed')
    assert.deepEqual(missing.events, [])
    const folder = join(root, 'data/derived/tanker_activity')
    await mkdir(folder, { recursive: true })
    await writeFile(join(folder, 'current.json'), '{')
    await assert.rejects(loadTankerActivity(root))
    await writeFile(join(folder, 'current.json'), JSON.stringify({ methodology_id: 'wrong', experimental: true }))
    await assert.rejects(loadTankerActivity(root), /Unsupported/)
    const revision = 'a'.repeat(64)
    const sample = { methodology_id: 'ais_activity_v1', experimental: true, regions: [{ tanker_presence: null }],
      positions: [], events: [], visits: [], reception_log: [], rejected: [] }
    const raw = JSON.stringify(sample)
    await mkdir(join(folder, 'versions'))
    await writeFile(join(folder, 'versions', revision + '.json'), raw)
    const manifest = { methodology_id: 'ais_activity_v1', experimental: true, revision_id: revision,
      history_path: `data/derived/tanker_activity/versions/${revision}.json`, history_sha256: createHash('sha256').update(raw).digest('hex') }
    await writeFile(join(folder, 'current.json'), JSON.stringify(manifest))
    assert.equal((await loadTankerActivity(root)).regions[0].tanker_presence, null)
    await writeFile(join(folder, 'versions', revision + '.json'), raw + ' ')
    await assert.rejects(loadTankerActivity(root), /checksum/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

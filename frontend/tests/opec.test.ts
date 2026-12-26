import { createHash } from 'node:crypto'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadOpec } from '../server/energy/opec.ts'

test('OPEC validates manifest paths, checksums and current failed health', async () => {
  const root = await mkdtemp(join(tmpdir(), 'opec-test-'))
  try {
    const dir = join(root, 'data/derived/opec')
    await mkdir(dir, { recursive: true })
    const content = JSON.stringify({ production: [{ value: 100 }] })
    const sha256 = createHash('sha256').update(content).digest('hex')
    const file = `2026-08-${sha256}.json`
    await writeFile(join(dir, 'index.json'), JSON.stringify({ poll_status: 'ok', failures: [], vintages: [{ vintage: '2026-08', file, sha256 }], editions: [{ vintage: '2026-08', file: 'internal' }] }))
    await writeFile(join(dir, file), content)
    assert.equal((await loadOpec(root, '2026-08') as { production: Array<{ value: number }> }).production[0].value, 100)
    await assert.rejects(loadOpec(root, '../../.env'), /not found/)
    await mkdir(join(root, 'state'), { recursive: true })
    await writeFile(join(root, 'state/opec_health.json'), JSON.stringify({ poll_status: 'failed', failures: [{ error: 'layout changed' }] }))
    const index = await loadOpec(root) as { poll_status: string; editions?: unknown }
    assert.equal(index.poll_status, 'failed')
    assert.equal(index.editions, undefined)
    await writeFile(join(dir, file), content + ' ')
    await assert.rejects(loadOpec(root, '2026-08'), /checksum/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('OPEC permission-required preparation remains accessible with no reports', async () => {
  const root = await mkdtemp(join(tmpdir(), 'opec-empty-test-'))
  try {
    const dir = join(root, 'data/derived/opec')
    await mkdir(dir, { recursive: true })
    await writeFile(join(dir, 'index.json'), JSON.stringify({ poll_status: 'permission_required', vintages: [], failures: [] }))
    assert.equal((await loadOpec(root) as { poll_status: string }).poll_status, 'permission_required')
    await assert.rejects(loadOpec(root, '2026-08'), /not found/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

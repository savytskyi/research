import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

type Index = { vintages: Array<{ vintage: string; file: string; sha256: string }>; poll_status: string; failures: unknown[]; editions?: unknown }

export async function loadOpec(root: string, vintage: string | null = null) {
  const directory = resolve(root, 'data/derived/opec')
  let index: Index
  try {
    index = JSON.parse(await readFile(resolve(directory, 'index.json'), 'utf8')) as Index
    if (!Array.isArray(index.vintages)) throw new Error('Invalid OPEC index')
  } catch {
    throw new Error('OPEC preparation unavailable. Run python -m backend.collectors.opec.sync and inspect state/opec_health.json.')
  }
  if (vintage === null) {
    try {
      const health = JSON.parse(await readFile(resolve(root, 'state/opec_health.json'), 'utf8')) as Partial<Index>
      if (health.poll_status === 'failed' || health.poll_status === 'partial') {
        index.poll_status = health.poll_status
        index.failures = health.failures || []
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
        index.poll_status = 'failed'
        index.failures = [{ error: 'OPEC health report unreadable' }]
      }
    }
    delete index.editions
    return index
  }
  const item = index.vintages.find(row => row.vintage === vintage)
  if (!item || !/^\d{4}-\d{2}-[a-f0-9]{64}\.json$/.test(item.file)) throw new Error('OPEC vintage not found')
  const content = await readFile(resolve(directory, item.file))
  if (createHash('sha256').update(content).digest('hex') !== item.sha256 || !item.file.endsWith(`-${item.sha256}.json`)) throw new Error('OPEC prepared checksum failed')
  return JSON.parse(content.toString('utf8')) as unknown
}

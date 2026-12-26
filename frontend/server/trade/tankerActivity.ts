import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { createHash } from 'node:crypto'

export async function loadTankerActivity(root: string) {
  try {
    const manifest = JSON.parse(await readFile(resolve(root, 'data/derived/tanker_activity/current.json'), 'utf8'))
    if (manifest.methodology_id !== 'ais_activity_v1' || manifest.experimental !== true) throw new Error('Unsupported AIS activity generation')
    if (!/^[a-f0-9]{64}$/.test(manifest.revision_id) || manifest.history_path !== `data/derived/tanker_activity/versions/${manifest.revision_id}.json`) throw new Error('Invalid AIS history path')
    let raw: Buffer
    try {
      raw = await readFile(resolve(root, manifest.history_path))
    } catch {
      throw new Error('AIS history generation missing')
    }
    if (createHash('sha256').update(raw).digest('hex') !== manifest.history_sha256) throw new Error('AIS history checksum mismatch')
    const data = JSON.parse(raw.toString('utf8'))
    if (data.methodology_id !== manifest.methodology_id || data.experimental !== true) throw new Error('Unsupported AIS activity generation')
    return { ...data, ...manifest, position_count: data.positions.length, event_count: data.events.length,
      rejected_count: data.rejected.length, positions: data.positions.slice(-1000), events: data.events.slice(-1000),
      visits: data.visits.slice(-1000), reception_log: data.reception_log.slice(-100), rejected: data.rejected.slice(0, 100) }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {
      experimental: true, collection_status: 'not_processed', regions: [], events: [], visits: [], positions: [],
      limitations: ['No processed pilot observations. Run python -m scripts.sync_all. Missing data cannot establish zero activity.']
    }
    throw error
  }
}

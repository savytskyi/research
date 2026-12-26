import { readCheckedFile } from '../storage/checkedFile.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { readFile, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { BilateralShard, TradeMirrorExporter, TradeMirrorIndex } from '../../shared/types/tradeMirror'

// Crude mirror flows and canonical bilateral pairs. This module is the only reader of
// data/derived/trade_mirror; /api/energy/trade-mirror and /api/global-trade/bilateral both go through it.

let indexCache: { stamp: string; index: TradeMirrorIndex } | null = null

export async function readTradeMirrorIndex(root: string, signal?: AbortSignal): Promise<TradeMirrorIndex> {
  const path = resolve(root, 'data/derived/trade_mirror/index.json')
  const info = await stat(path)
  const stamp = `${path}|${info.mtimeMs}/${info.size}`
  if (indexCache?.stamp === stamp) return indexCache.index
  const index = JSON.parse(await readFile(path, { encoding: 'utf8', signal })) as TradeMirrorIndex
  if (index.schema_version !== 1 || !Array.isArray(index.exporters)) throw new Error('Unsupported trade mirror index')
  indexCache = { stamp, index }
  return index
}

async function verified(root: string, file: string, sha256: string, signal?: AbortSignal) {
  const content = await readCheckedFile(resolve(root, 'data/derived/trade_mirror', file), sha256, 'Trade mirror checksum mismatch', signal)
  return JSON.parse(content.toString('utf8'))
}

// Shards are content-addressed, so a checksum identifies one immutable file; keep the three most recently used.
const shardCache = createReadCache<BilateralShard>({ maxEntries: 3 })

/** One product's canonical pairs, checksum-verified against the catalog; null when the product has none. */
export async function readBilateralShard(root: string, index: TradeMirrorIndex, product: string, signal?: AbortSignal): Promise<BilateralShard | null> {
  const entry = index.bilateral?.products.find(item => item.product === product)
  if (!entry) return null
  if (!/^bilateral\/[a-z0-9_]+-[a-f0-9]{20}\.json$/.test(entry.file)) throw new Error('Invalid bilateral shard path')
  const key = `${root}|${entry.sha256}`
  return shardCache(key, async shared => {
    const shard = await verified(root, entry.file, entry.sha256, shared) as BilateralShard
    if (shard.schema_version !== 1 || shard.product !== product) throw new Error('Bilateral shard does not match its catalog entry')
    return shard
  }, signal)
}

// Crude mirror flows: catalog without an exporter, one checksum-verified exporter shard with one.
export async function loadTradeMirror(root: string, exporter: string | null, signal?: AbortSignal): Promise<TradeMirrorIndex | TradeMirrorExporter> {
  const index = await readTradeMirrorIndex(root, signal)
  if (!exporter) return index
  // "not found" maps to HTTP 404 in the data API.
  const entry = /^[A-Z]{2}$/.test(exporter) ? index.exporters.find(e => e.exporter === exporter) : undefined
  if (!entry) throw new Error('Trade mirror exporter not found')
  if (!/^exporters\/[A-Z]{2}-[a-f0-9]{20}\.json$/.test(entry.file)) throw new Error('Invalid trade mirror shard path')
  const shard = await verified(root, entry.file, entry.sha256, signal) as TradeMirrorExporter
  if (shard.schema_version !== 1 || shard.exporter !== exporter) throw new Error('Trade mirror shard does not match its catalog entry')
  return shard
}

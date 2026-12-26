import { createReadCache } from '../../shared/lib/readCache.ts'
import { createHash } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { mkdir, readFile, rename, unlink, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'

/**
 * Last-known-good Market Pulse summary (stale-while-revalidate).
 *
 * `fresh(horizon)` computes a new summary. Concurrent callers for the same horizon share one computation, so a
 * burst of page loads never starts duplicate engine work. A computation that completes is kept as that horizon's
 * last-known-good summary, in memory and on disk (atomic replace), so a cold server can show it at once.
 *
 * `cached(horizon)` returns the last-known-good summary exactly as it was computed, never relabelled: its own
 * `generatedAt` is the computation time, and every source date inside it is what that computation saw. It is
 * returned only for the same horizon and the same pulse code version (`version`, a hash of the summary's source
 * files), so a summary built by other rules or for another horizon is never shown. It also reports whether a fresh
 * computation is running and whether the latest one failed, so the page can say so.
 */

export const PULSE_CACHE_SCHEMA = 1

export type PulseCacheEntry<T> = { schema: number; version: string; horizon: string; computedAt: string; storedAt: string; pulse: T }
export type CachedPulse<T> = {
  pulse: T | null
  /** Computation time of `pulse` (its own generatedAt); null without one. */
  computedAt: string | null
  /** A fresh computation for this horizon is running now. */
  refreshing: boolean
  /** The latest fresh computation for this horizon failed (and when); the last-known-good summary stays. */
  lastError: { at: string; message: string } | null
  version: string
}

type Options<T extends { generatedAt: string; horizon: string }> = {
  /** Directory of the persisted summaries (one JSON file per horizon). */
  dir: string
  version: string
  compute: (horizon: string, signal: AbortSignal) => Promise<T>
  /** Whether a computed summary may become last-known-good (e.g. its saved assessment loaded). */
  complete: (pulse: T) => boolean
  now?: () => Date
}

export function createPulseCache<T extends { generatedAt: string; horizon: string }>(options: Options<T>) {
  const now = options.now ?? (() => new Date())
  const memory = new Map<string, PulseCacheEntry<T>>()
  const inflight = createReadCache<T>({ ttlMs: 0, maxEntries: 0 })
  const errors = new Map<string, { at: string; message: string }>()
  const path = (horizon: string) => resolve(options.dir, `${horizon}.json`)

  const valid = (entry: unknown, horizon: string): entry is PulseCacheEntry<T> => {
    const e = entry as PulseCacheEntry<T> | null
    return !!e && e.schema === PULSE_CACHE_SCHEMA && e.version === options.version && e.horizon === horizon
      && !!e.pulse && e.pulse.horizon === horizon && e.pulse.generatedAt === e.computedAt
      && !Number.isNaN(Date.parse(e.computedAt))
  }

  async function readStored(horizon: string): Promise<PulseCacheEntry<T> | null> {
    const held = memory.get(horizon)
    if (held) return held
    try {
      const entry = JSON.parse(await readFile(path(horizon), 'utf8')) as unknown
      if (!valid(entry, horizon)) return null
      // Another computation may have stored a newer entry while the file was read.
      const latest = memory.get(horizon)
      if (latest && latest.computedAt >= entry.computedAt) return latest
      memory.set(horizon, entry)
      return entry
    } catch {
      return null  // missing, partial or unreadable: no last-known-good summary
    }
  }

  async function store(horizon: string, pulse: T) {
    const previous = memory.get(horizon)
    if (previous && previous.computedAt >= pulse.generatedAt) return  // never replace a newer summary
    const entry: PulseCacheEntry<T> = { schema: PULSE_CACHE_SCHEMA, version: options.version, horizon,
      computedAt: pulse.generatedAt, storedAt: now().toISOString(), pulse }
    memory.set(horizon, entry)
    const target = path(horizon)
    const tmp = `${target}.${process.pid}.${Math.random().toString(36).slice(2)}.tmp`
    try {
      await mkdir(dirname(target), { recursive: true })
      await writeFile(tmp, JSON.stringify(entry), 'utf8')
      await rename(tmp, target)  // atomic: readers see the old or the new file, never a partial one
    } catch {
      await unlink(tmp).catch(() => undefined)  // memory still holds it; the next success retries the file
    }
  }

  function fresh(horizon: string, signal?: AbortSignal): Promise<T> {
    return inflight(horizon, async shared => {
      try {
        const pulse = await options.compute(horizon, shared)
        shared.throwIfAborted()
        errors.delete(horizon)
        if (options.complete(pulse)) await store(horizon, pulse)
        return pulse
      } catch (error) {
        shared.throwIfAborted()
        errors.set(horizon, { at: now().toISOString(), message: error instanceof Error ? error.message : String(error) })
        throw error
      }
    }, signal)
  }

  async function cached(horizon: string): Promise<CachedPulse<T>> {
    const entry = await readStored(horizon)
    return { pulse: entry?.pulse ?? null, computedAt: entry?.computedAt ?? null, refreshing: inflight.isPending(horizon),
      lastError: errors.get(horizon) ?? null, version: options.version }
  }

  return { fresh, cached, refreshing: (horizon: string) => inflight.isPending(horizon) }
}

/**
 * Version of the summary rules: SHA-256 over `entry` and every file it imports by relative path (transitively, within
 * `root`). Any change to how a summary is computed therefore retires every stored last-known-good summary.
 */
export function sourceVersion(entry: string, root: string) {
  const hash = createHash('sha256')
  const seen = new Set<string>()
  const queue = [resolve(entry)]
  while (queue.length) {
    const file = queue.shift()!
    if (seen.has(file)) continue
    seen.add(file)
    let text: string
    try {
      text = readFileSync(file, 'utf8')
    } catch {
      continue
    }
    hash.update(file.slice(root.length)).update('\0').update(text).update('\0')
    for (const match of text.matchAll(/(?:from|import)\s*\(?\s*['"](\.{1,2}\/[^'"]+)['"]/g)) {
      const base = resolve(dirname(file), match[1])
      const candidates = [base, `${base}.ts`, `${base}.tsx`, resolve(base, 'index.ts')]
      const found = candidates.find(candidate => candidate.startsWith(root) && /\.tsx?$/.test(candidate) && existsSync(candidate))
      if (found) queue.push(found)
    }
  }
  return hash.digest('hex').slice(0, 16)
}

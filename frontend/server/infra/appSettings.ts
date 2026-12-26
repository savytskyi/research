/** Reads settings saved in the dashboard. backend/common/app_settings.py owns the file and its precedence rules. */
import { readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { settingsKey, unseal } from './sealed.ts'

type Entry = { value?: string; sealed?: string; cleared?: true }
let cache: { path: string; stamp: string; values: Record<string, Entry> } | undefined

function entries(root: string): Record<string, Entry> {
  const path = resolve(root, 'state/app_settings.json')
  let stamp: string
  try {
    const { mtimeMs, ino, size } = statSync(path)
    stamp = `${mtimeMs}:${ino}:${size}`
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {}
    throw error
  }
  if (cache?.path === path && cache.stamp === stamp) return cache.values
  const data = JSON.parse(readFileSync(path, 'utf8')) as { version?: number; values?: Record<string, Entry> }
  if (data.version !== 1 || !data.values || typeof data.values !== 'object') throw new Error('Invalid settings')
  cache = { path, stamp, values: data.values }
  return data.values
}

/** The saved value, '' for a cleared one, or undefined when the environment applies. */
export function savedSetting(root: string, name: string): string | undefined {
  try {
    const saved = entries(root)
    if (!Object.hasOwn(saved, name)) return undefined
    const entry = saved[name]
    return entry.sealed === undefined ? entry.value ?? '' : unseal(settingsKey(root), name, entry.sealed)
  } catch {
    // Unreadable settings switch a feature off. They never revive a value from the environment.
    console.error(`[settings] state/app_settings.json is unreadable; ${name} is treated as empty`)
    return ''
  }
}

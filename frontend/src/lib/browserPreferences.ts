/** Preferences are read from browser storage and saved to it and to the server (server/operations/uiPreferences.ts). */
import { fetchJson, postJson } from './http.ts'

const PATH = '/api/preferences'
const SYNCED = 'preferences.synced'
const KEPT = 'preferences.before-sync'
const UNSENT = 'preferences.unsent'
// Browser storage is shared by every application on the same host, so only known names are sent.
const PREFIXES = ['appearance.', 'navigation.', 'charts.', 'equities.', 'options.', 'options-portfolio-', 'energy-', 'energy.',
  'market-depth.', 'sr-', 'regional-products:', 'us-inventory-detail:']

const pending: Record<string, string> = {}
let timer: ReturnType<typeof setTimeout> | undefined

const unsent = (storage: Storage) => JSON.parse(storage.getItem(UNSENT) ?? '[]') as string[]

async function flush() {
  timer = undefined
  const changes = { ...pending }
  try {
    await postJson(PATH, changes, { keepalive: JSON.stringify(changes).length < 60_000 })
    for (const [key, value] of Object.entries(changes)) if (pending[key] === value) delete pending[key]
    localStorage.setItem(UNSENT, JSON.stringify(Object.keys(pending)))
  } catch {
    // Browser storage has the value and its name is in UNSENT: the next change or page load sends it.
  }
}

/** Save one preference. Throws like localStorage.setItem when browser storage is unavailable. */
export function storePreference(key: string, value: string) {
  localStorage.setItem(key, value)
  if (import.meta.env?.MODE === 'demo' || typeof window === 'undefined') return
  pending[key] = value
  localStorage.setItem(UNSENT, JSON.stringify(Object.keys(pending)))
  clearTimeout(timer)
  timer = setTimeout(() => void flush(), 400)
}

/** Merge server preferences into `storage`. Returns the browser's values the server does not have yet. */
export function mergePreferences(storage: Storage, server: Record<string, string>, known: (key: string) => boolean) {
  const first = storage.getItem(SYNCED) === null
  const newer = new Set(unsent(storage))
  const missing: Record<string, string> = {}
  const kept: Record<string, string> = {}
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index)!
    if (!known(key)) continue
    const value = storage.getItem(key)!
    if (!Object.hasOwn(server, key) || newer.has(key)) missing[key] = value
    else if (first && server[key] !== value) kept[key] = value
  }
  // Another browser saved these first. Keep this browser's own values once, so nothing is lost.
  if (Object.keys(kept).length) storage.setItem(KEPT, JSON.stringify(kept))
  for (const [key, value] of Object.entries(server)) if (known(key) && !newer.has(key)) storage.setItem(key, value)
  storage.setItem(SYNCED, '1')
  return missing
}

export async function syncPreferences() {
  if (import.meta.env?.MODE === 'demo') return
  const server = await fetchJson<Record<string, string>>(PATH, { signal: AbortSignal.timeout(1500) })
  const missing = mergePreferences(localStorage, server, key => PREFIXES.some(prefix => key.startsWith(prefix)))
  if (Object.keys(missing).length) await postJson(PATH, missing)
  localStorage.removeItem(UNSENT)
}

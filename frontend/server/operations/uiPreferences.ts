/** Dashboard preferences kept on the server, so another browser or a restored installation has them too. */
import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import type { Route } from '../routes/types.ts'

const MAX_TOTAL = 2 * 1024 * 1024
const MAX_KEYS = 1000

export function readPreferences(root: string): Record<string, string> {
  try {
    return JSON.parse(readFileSync(resolve(root, 'state/ui_preferences.json'), 'utf8')).values ?? {}
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {}
    throw new HttpRequestError('Saved dashboard preferences are unreadable', 503, { cause: error })
  }
}

export function savePreferences(root: string, changes: Record<string, unknown>) {
  const values = readPreferences(root)
  for (const [key, value] of Object.entries(changes)) {
    if (!/^[\w.:/-]{1,200}$/.test(key) || typeof value !== 'string') throw new HttpRequestError('Invalid preference', 400)
    Object.defineProperty(values, key, { value, enumerable: true, configurable: true, writable: true })
  }
  const text = JSON.stringify({ version: 1, values }, null, 2)
  if (text.length > MAX_TOTAL || Object.keys(values).length > MAX_KEYS) throw new HttpRequestError('Too many saved preferences', 413)
  const directory = resolve(root, 'state')
  mkdirSync(directory, { recursive: true })
  const temporary = resolve(directory, `.ui_preferences.${randomUUID()}`)
  try {
    writeFileSync(temporary, text, { mode: 0o600, flag: 'wx' })
    renameSync(temporary, resolve(directory, 'ui_preferences.json'))
  } finally { rmSync(temporary, { force: true }) }
}

export const uiPreferenceRoute = (root: string): Route => ({
  path: '/api/preferences', methods: ['GET', 'POST'],
  handle: async ({ req, method, ok }) => {
    if (method === 'POST') savePreferences(root, await readJsonBody(req, MAX_TOTAL))
    return ok(method === 'POST' ? { saved: true } : readPreferences(root))
  },
})

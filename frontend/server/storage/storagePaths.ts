/**
 * Cache fingerprints use the same resolved storage settings as Python readers
 * and writers. The routes command reads configuration without opening databases.
 */
import { resolve } from 'node:path'
import { checkoutRoot } from '../checkoutRoot.ts'
import { pythonCli } from '../infra/pythonCli.ts'

type StorageLayout = {
  databases: Record<string, string>
  lock_dir: string
  routes: Record<string, string>
  path_routes: Record<string, string>
}

const readLayout = pythonCli('Storage layout', { maxBuffer: 1024 * 1024, timeout: 10_000, env: storageReadEnvironment })
const layouts = new Map<string, Promise<StorageLayout>>()

/** Like Python's storage.for_root, resolve settings once per process and application root. */
export function storageLayout(root: string): Promise<StorageLayout> {
  const key = resolve(root)
  let layout = layouts.get(key)
  if (!layout) {
    layout = readLayout(['-m', 'backend.storage', 'routes', '--root', key], checkoutRoot)
      .then(stdout => JSON.parse(stdout) as StorageLayout)
      .catch(error => {
        layouts.delete(key)
        throw error
      })
    layouts.set(key, layout)
  }
  return layout
}

export async function commitMarker(root: string, name: string): Promise<string> {
  const layout = await storageLayout(root)
  return resolve(layout.lock_dir, `${name}.data.commit`)
}

/** With no names, watch every configured database, including databases added by a replacement layout. */
export async function databaseInputs(root: string, ...names: string[]): Promise<string[]> {
  const layout = await storageLayout(root)
  return (names.length ? [...new Set(names)] : Object.keys(layout.databases)).flatMap(name => {
    const file = layout.databases[name]
    return file ? [resolve(layout.lock_dir, `${name}.data.commit`), file] : []
  })
}

/** Bound storage waits for interactive reads. Collectors retain their own wait budget. */
export function storageReadEnvironment() {
  return { ...process.env, SR_STORAGE_LOCK_TIMEOUT: process.env.SR_WEB_STORAGE_LOCK_TIMEOUT || '8' }
}

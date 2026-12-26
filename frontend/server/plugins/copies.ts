import { existsSync, lstatSync, readFileSync, realpathSync, type Dirent } from 'node:fs'
import { lstat, readdir, rename, rm, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { CopyReport } from '../../shared/plugins.ts'
import { setting } from '../infra/env.ts'
import { startPython } from '../infra/pythonCli.ts'

// An upgrade gives the new release a copy of the data and leaves the directory of the old release as a recovery copy.
// `restored-*` directories come from backend/portability/restore.py.
const generation = /^(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|restored-\d{14})$/
const trashPrefix = '.trash-'
const manifestName = '.recovery-copy.json'

type Files = Record<string, [bytes: number, sha256: string]>
export type Inspect = (path: string, signal?: AbortSignal) => Promise<{ files: Files; problems: string[] }>
export type CopyOptions = {
  root: string
  id: string
  active?: string
  /** Generations replaced by upgrades, oldest first. Copies outside this list are older than all of them. */
  retired: string[]
  keep: number
  inspect: Inspect
  signal?: AbortSignal
  /** Also write manifests for copies made before manifests existed. */
  verifyOld?: boolean
  /** Report what would happen without changing anything. */
  dryRun?: boolean
}

export function copiesToKeep(checkout: string) {
  const value = Number(setting(checkout, 'SR_PLUGIN_RECOVERY_COPIES') || 3)
  return Number.isSafeInteger(value) && value >= 1 ? value : 3
}

export function inspectWith(checkout: string): Inspect {
  return async (path, signal) => {
    const { failure, stdout } = await startPython(checkout, ['-m', 'backend.portability.plugin_copies', path],
      { lowPriority: true, signal, maxBuffer: 64 * 1024 * 1024 }).result
    signal?.throwIfAborted()
    if (failure) throw new Error('Recovery copies could not be checked')
    return JSON.parse(stdout)
  }
}

/** A real directory directly below `parent`, reached without links. */
function isOwnDirectory(parent: string, name: string) {
  const path = resolve(parent, name)
  return existsSync(path) && lstatSync(path).isDirectory() && realpathSync(path) === path
}

async function diskUsage(path: string) {
  const entries = await readdir(path, { recursive: true, withFileTypes: true })
  const sizes = await Promise.all(entries.map(async entry => (await lstat(resolve(entry.parentPath, entry.name))).blocks * 512))
  return sizes.reduce((sum, size) => sum + size, 0)
}

function readFiles(path: string): Files | undefined {
  try {
    const file = resolve(path, manifestName)
    if (!lstatSync(file).isFile()) return undefined
    const { version, files } = JSON.parse(readFileSync(file, 'utf8'))
    return version === 1 && files && typeof files === 'object' ? files : undefined
  } catch { return undefined }
}

function sameFiles(a: Files, b: Files) {
  const names = Object.keys(a)
  return names.length === Object.keys(b).length
    && names.every(name => Object.hasOwn(b, name) && a[name][0] === b[name][0] && a[name][1] === b[name][1])
}

/** Newest first. Registry order does not depend on clocks. Older copies only have their creation time. */
async function newestFirst(directory: string, names: string[], retired: string[]) {
  const born = new Map(await Promise.all(names.map(async name =>
    [name, (await lstat(resolve(directory, name))).birthtimeMs] as const)))
  return names.sort((a, b) => retired.indexOf(b) - retired.indexOf(a) || born.get(b)! - born.get(a)! || a.localeCompare(b))
}

/** Records and verifies recovery copies, then removes verified ones beyond the newest `keep`.
 *  The caller holds the plugin storage lock and runs no other operation on this plugin's data. */
export async function tidyCopies(options: CopyOptions): Promise<CopyReport> {
  const { root, id, active, retired, keep, inspect, signal, verifyOld, dryRun } = options
  const report: CopyReport = { copies: 0, bytes: 0, recorded: 0, unrecognised: [], removed: [], freedBytes: 0, notes: [] }
  const directory = resolve(root, 'data', id)
  if (!existsSync(directory)) return report
  if (!isOwnDirectory(resolve(root, 'data'), id)) throw new Error('Plugin data directory is not a plain directory')

  const entries = (await readdir(directory, { withFileTypes: true })).filter(entry => entry.name !== active)
  const isCopy = (entry: Dirent) => entry.isDirectory() && generation.test(entry.name)
  const isTrash = (entry: Dirent) => entry.isDirectory() && entry.name.startsWith(trashPrefix)
    && generation.test(entry.name.slice(trashPrefix.length))
  report.unrecognised = entries.filter(entry => !isCopy(entry) && !isTrash(entry)).map(entry => entry.name).sort()
  for (const { name } of entries.filter(isTrash)) {
    if (dryRun) report.notes.push(`${name} is an interrupted removal that will be finished`)
    else await rm(resolve(directory, name), { recursive: true, force: true })
  }

  const names = await newestFirst(directory, entries.filter(isCopy).map(entry => entry.name), retired)
  const sizes = new Map<string, number>()
  const manifests = new Map<string, Files>()
  const checked = new Set<string>()
  for (const name of names) {
    const path = resolve(directory, name)
    sizes.set(name, await diskUsage(path))
    const files = readFiles(path)
    if (files) {
      manifests.set(name, files)
    } else if (verifyOld || retired.includes(name)) {
      const found = await inspect(path, signal)
      if (found.problems.length) {
        report.notes.push(`${name} failed verification: ${found.problems.slice(0, 3).join(', ')}`)
        continue
      }
      if (!dryRun) {
        const file = resolve(path, manifestName)
        await writeFile(`${file}.tmp`, JSON.stringify({ version: 1, files: found.files }), { mode: 0o600, flush: true })
        await rename(`${file}.tmp`, file)
      }
      manifests.set(name, found.files)
      checked.add(name)
    }
  }

  const surplus = manifests.size > keep ? await findSurplus() : []
  for (const name of surplus) {
    signal?.throwIfAborted()
    if (!dryRun) {
      if (!isOwnDirectory(directory, name)) throw new Error('A recovery copy changed during cleanup')
      const trash = resolve(directory, trashPrefix + name)
      await rename(resolve(directory, name), trash)
      await rm(trash, { recursive: true, force: true })
    }
    report.removed.push(name)
    report.freedBytes += sizes.get(name)!
  }
  report.copies = names.length - surplus.length
  report.recorded = manifests.size - surplus.length
  report.bytes = [...sizes.values()].reduce((sum, size) => sum + size, 0) - report.freedBytes
  return report

  async function verified(name: string) {
    const files = manifests.get(name)
    if (!files) return false
    if (checked.has(name)) return true
    const found = await inspect(resolve(directory, name), signal)
    if (!found.problems.length && sameFiles(files, found.files)) return true
    report.notes.push(`${name} no longer matches its manifest`)
    return false
  }

  async function findSurplus() {
    if (!active || !isOwnDirectory(directory, active)) {
      report.notes.push('Nothing was removed because the active data directory is missing')
      return []
    }
    if (!await verified(names[0])) {
      report.notes.push('Nothing was removed because the newest recovery copy is not verified')
      return []
    }
    const valid = [names[0]]
    for (const name of names.slice(1)) if (await verified(name)) valid.push(name)
    return valid.slice(keep).reverse()
  }
}

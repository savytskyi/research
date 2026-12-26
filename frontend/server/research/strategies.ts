import { readFile, rm } from 'node:fs/promises'
import { resolve } from 'node:path'
import { promisify } from 'node:util'
import { gunzip } from 'node:zlib'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { isObject, jsonFolder, namesIn, validName } from './jsonFolder.ts'

type Version = { version: number; saved_at: string; strategy: Record<string, unknown> }
export type SavedStrategy = { id: string; name: string; created_at: string; updated_at: string; versions: Version[] }

const RUN = /^[0-9a-f]{32}$/
const MAX_VERSIONS = 100
const unzip = promisify(gunzip)

function definition(value: unknown) {
  if (!isObject(value) || typeof value.instrument !== 'string' || !(isObject(value.long) || isObject(value.short))) {
    throw new HttpRequestError('Invalid strategy', 400)
  }
  return value
}

/** Strategies of this installation. Saving a changed one adds a version and keeps the earlier ones. */
export function savedStrategies(root: string) {
  const items = jsonFolder<SavedStrategy>(resolve(root, 'reports/quantlab/strategies'), 'Strategy not found', 500)
  return {
    list: items.list,
    remove: items.remove,
    async create(body: Record<string, unknown>) {
      const strategy = definition(body.strategy)
      return items.create({ name: validName(body.name), versions: [{ version: 1, saved_at: new Date().toISOString(), strategy }] })
    },
    async update(id: string, body: Record<string, unknown>) {
      const item = await items.read(id)
      const now = new Date().toISOString()
      const next = { ...item, updated_at: now, ...(body.name === undefined ? {} : { name: validName(body.name) }) }
      if (body.strategy !== undefined) {
        const strategy = definition(body.strategy)
        const latest = item.versions.at(-1)
        if (JSON.stringify(latest?.strategy) !== JSON.stringify(strategy)) {
          if (item.versions.length >= MAX_VERSIONS) throw new HttpRequestError('This strategy has too many versions. Duplicate it to continue.', 409)
          next.versions = [...item.versions, { version: (latest?.version ?? 0) + 1, saved_at: now, strategy }]
        }
      }
      return items.write(next)
    },
  }
}

/** Completed runs written by backend/analytics/quantlab/strategies/store.py. */
export function backtestRuns(root: string) {
  const folder = resolve(root, 'reports/quantlab/backtests')
  const file = (id: string, suffix: string) => {
    if (!RUN.test(id)) throw new HttpRequestError('Backtest not found', 404)
    return resolve(folder, id + suffix)
  }
  return {
    async list() {
      const names = await namesIn(folder, '.json', RUN)
      const rows = await Promise.all(names.map(async id =>
        JSON.parse(await readFile(file(id, '.json'), 'utf8')) as { created_at: string }).map(row => row.catch(() => null)))
      return rows.filter(row => row !== null).sort((a, b) => b.created_at.localeCompare(a.created_at))
    },
    async load(id: string) {
      try {
        return JSON.parse((await unzip(await readFile(file(id, '.json.gz')))).toString('utf8')) as unknown
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') throw new HttpRequestError('Backtest not found', 404)
        throw error
      }
    },
    async remove(id: string) {
      // The summary goes first, so an interrupted deletion never lists a run without its result.
      await rm(file(id, '.json')).catch((error: NodeJS.ErrnoException) => {
        throw error.code === 'ENOENT' ? new HttpRequestError('Backtest not found', 404) : error
      })
      await rm(file(id, '.json.gz'), { force: true })
      return { deleted: id }
    },
  }
}

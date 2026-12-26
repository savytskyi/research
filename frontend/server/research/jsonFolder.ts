import { randomUUID } from 'node:crypto'
import { mkdir, readdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { HttpRequestError } from '../infra/httpRequest.ts'

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const absent = (error: unknown) => (error as NodeJS.ErrnoException).code === 'ENOENT'

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function validName(value: unknown) {
  const name = typeof value === 'string' ? value.trim() : ''
  if (!name || name.length > 120) throw new HttpRequestError('Use a name of 1 to 120 characters', 400)
  return name
}

/** Names of the files in a folder that end with `suffix`, without it. */
export async function namesIn(folder: string, suffix: string, valid: RegExp) {
  try {
    return (await readdir(folder)).filter(name => name.endsWith(suffix)).map(name => name.slice(0, -suffix.length)).filter(name => valid.test(name))
  } catch (error) {
    if (absent(error)) return []
    throw error
  }
}

/** Private user documents as one small JSON file each, replaced atomically. */
export function jsonFolder<T extends { id: string; updated_at: string }>(folder: string, missing: string, limit: number) {
  const file = (id: string) => {
    if (!ID.test(id)) throw new HttpRequestError(missing, 404)
    return resolve(folder, `${id}.json`)
  }
  const ids = () => namesIn(folder, '.json', ID)

  async function read(id: string): Promise<T> {
    try {
      return JSON.parse(await readFile(file(id), 'utf8')) as T
    } catch (error) {
      if (absent(error)) throw new HttpRequestError(missing, 404)
      throw error
    }
  }

  async function write(item: T) {
    await mkdir(folder, { recursive: true })
    const temporary = resolve(folder, `.${item.id}.${randomUUID()}.tmp`)
    try {
      await writeFile(temporary, JSON.stringify(item, null, 2), { mode: 0o600, flag: 'wx' })
      await rename(temporary, file(item.id))
    } finally {
      await rm(temporary, { force: true })
    }
    return item
  }

  return {
    read, write,
    async list() {
      const items = await Promise.all((await ids()).map(id => read(id).catch(() => null)))
      return items.filter(item => item !== null).sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    },
    async create(item: Omit<T, 'id' | 'created_at' | 'updated_at'>) {
      if ((await ids()).length >= limit) throw new HttpRequestError(`Delete saved items first. The limit is ${limit}.`, 409)
      const now = new Date().toISOString()
      return write({ id: randomUUID(), ...item, created_at: now, updated_at: now } as unknown as T)
    },
    async remove(id: string) {
      await read(id)
      await rm(file(id))
      return { deleted: id }
    },
  }
}

import { randomUUID } from 'node:crypto'
import { createReadStream, createWriteStream } from 'node:fs'
import { mkdir, readdir, rm, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import { Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import type { AdminAccess } from '../infra/admin.ts'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import { pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import type { Route } from '../routes/types.ts'

const PATH = '/api/portability'
const MAX_UPLOAD = 64 * 1024 * 1024
const run = pythonCli('', {
  maxBuffer: 32 * 1024 * 1024, timeout: 600_000, error: message => new HttpRequestError(message.slice(0, 2000), 409),
})

/** The request, which can contain a passphrase, goes through stdin. */
async function call(root: string, runner: PythonRunner, action: string, params: Record<string, unknown> = {}, signal?: AbortSignal) {
  return JSON.parse(await runner(['-m', 'backend.portability', 'api'], root, JSON.stringify({ action, params }), signal))
}

/** Reads without credentials or file contents. Every other operation needs an administrator. */
const open = new Set(['job', 'settings'])
const admin = new Set(['save', 'clear', 'reset', 'passphrase', 'start', 'preview', 'adopt-preview', 'validate', 'resume'])

/** Operations that release credentials, or replace settings and data, need the password again. */
function sensitive(action: string, params: Record<string, unknown>) {
  return action === 'passphrase' || (action === 'start' && (params.kind === 'restore' || params.kind === 'adopt' || Boolean(params.credentials)))
}

export function portabilityRoutes(root: string, access: Pick<AdminAccess, 'require'>, runner: PythonRunner = run): Route[] {
  const uploads = resolve(root, 'state/portability/uploads')
  return [
    {
      path: PATH, methods: ['GET', 'POST'],
      handle: async ({ req, method, url, ok, signal }) => {
        if (method === 'GET') return ok(await call(root, runner, 'overview', { sizes: url.searchParams.get('sizes') === '1' }, signal))
        const { action, params = {} } = await readJsonBody(req, 64 * 1024)
        if (typeof action !== 'string' || !(open.has(action) || admin.has(action)) || typeof params !== 'object' || params === null || Array.isArray(params)) {
          throw new HttpRequestError('Unknown operation', 400)
        }
        if (!open.has(action)) access.require(req, { recent: sensitive(action, params as Record<string, unknown>) })
        return ok(await call(root, runner, action, params as Record<string, unknown>))
      },
    },
    {
      path: `${PATH}/upload`, method: 'POST',
      handle: async ({ req, ok }) => {
        access.require(req)
        if (req.headers['content-type'] !== 'application/zip') {
          req.resume()
          throw new HttpRequestError('Choose a configuration backup (.zip)', 415)
        }
        await mkdir(uploads, { recursive: true, mode: 0o700 })
        for (const name of await readdir(uploads)) {
          const file = resolve(uploads, name)
          if (Date.now() - (await stat(file)).mtimeMs > 86_400_000) await rm(file, { force: true })
        }
        const file = resolve(uploads, `${randomUUID()}.zip`)
        let size = 0
        const limit = new Transform({
          transform(chunk: Buffer, _, done) {
            size += chunk.length
            done(size > MAX_UPLOAD ? new HttpRequestError('The file is too large for a configuration backup', 413) : null, chunk)
          },
        })
        try {
          await pipeline(req, limit, createWriteStream(file, { mode: 0o600, flags: 'wx' }))
        } catch (error) {
          await rm(file, { force: true })
          throw error
        }
        return ok({ path: file })
      },
    },
    {
      path: `${PATH}/download`, method: 'GET',
      handle: async ({ req, url, res }) => {
        access.require(req, { recent: true })
        const name = url.searchParams.get('name') ?? ''
        if (!/^research-config-[0-9TZ]+\.zip$/.test(name)) throw new HttpRequestError('Backup not found', 404)
        const { directory } = await call(root, runner, 'destination') as { directory: string }
        const file = resolve(directory, name)
        const info = await stat(file).catch(() => undefined)
        if (!info?.isFile()) throw new HttpRequestError('Backup not found', 404)
        res.writeHead(200, {
          'Content-Type': 'application/zip', 'Content-Length': info.size, 'Cache-Control': 'no-store',
          'Content-Disposition': `attachment; filename="${name}"`, 'X-Content-Type-Options': 'nosniff',
        })
        await pipeline(createReadStream(file), res)
      },
    },
  ]
}

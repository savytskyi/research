import { spawn } from 'node:child_process'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import { parsePythonResponse, python, pythonCli } from '../infra/pythonCli.ts'
import type { Route } from './types.ts'

const moduleName = 'backend.markets.options.scan_web'
const metadata = pythonCli('Options scan setup', { timeout: 20_000, maxBuffer: 2 * 1024 * 1024,
  error: () => new HttpRequestError('Options scan setup is unavailable.', 503) })

export function optionsScanRoutes(root: string, prefix: string): Route[] {
  let active: { id: string; stop: () => void; cancelling: boolean } | undefined
  return [
    { path: prefix + 'scan-setup', response: 'gzip', handle: async ({ ok, signal }) => {
      ok(parsePythonResponse(await metadata(['-m', moduleName, 'metadata'], root, undefined, signal),
        HttpRequestError, 'Invalid Options scan setup response.'))
    } },
    { path: prefix + 'scan-cancel', method: 'POST', handle: async ({ req, ok }) => {
      const { id } = await readJsonBody(req)
      if (active && active.id === id && !active.cancelling) {
        active.cancelling = true
        active.stop()
      }
      ok({ cancelled: true })
    } },
    { path: prefix + 'scan', method: 'POST', handle: async ({ req, res }) => {
      const { id, kind, preset } = await readJsonBody(req, 512 * 1024)
      if (typeof id !== 'string' || !/^[a-zA-Z0-9-]{16,80}$/.test(id) ||
          (kind !== 'strategy' && kind !== 'margin') || !preset || typeof preset !== 'object') {
        throw new HttpRequestError('Invalid Options scan request.', 400)
      }
      if (active) throw new HttpRequestError('An Options scan is already running. Try again when it finishes.', 409)
      if (res.destroyed) return

      const worker = spawn(python(root), ['-m', moduleName], { cwd: root, stdio: ['pipe', 'pipe', 'ignore'] })
      let killTimer: ReturnType<typeof setTimeout> | undefined
      const stop = () => {
        worker.kill('SIGTERM')
        killTimer ??= setTimeout(() => worker.kill('SIGKILL'), 5_000)
      }
      const job = { id, stop, cancelling: false }
      active = job
      const lifetime = setTimeout(stop, 90 * 60_000)
      res.once('close', stop)
      res.setHeader('Content-Type', 'application/x-ndjson; charset=utf-8')
      res.setHeader('Cache-Control', 'no-store')
      res.setHeader('X-Accel-Buffering', 'no')
      res.flushHeaders()
      worker.stdin.on('error', () => undefined)
      worker.on('error', () => undefined)
      worker.stdout.pipe(res, { end: false })
      worker.stdin.end(JSON.stringify({ kind, preset }))
      await new Promise<void>(resolve => worker.once('close', code => {
        active = undefined
        clearTimeout(lifetime)
        clearTimeout(killTimer)
        res.off('close', stop)
        if (!res.destroyed) {
          const terminal = job.cancelling
            ? { type: 'end', status: 'cancelled' }
            : { type: 'error', error: 'The Options scan worker stopped unexpectedly.' }
          res.end(code === 0 ? undefined : '\n' + JSON.stringify(terminal) + '\n')
        }
        resolve()
      }))
    } }
  ]
}

import { createReadCache } from '../../shared/lib/readCache.ts'
import { startPython } from '../infra/pythonCli.ts'

type Response = { ok: true; data: unknown } | { ok: false; status: number; error: string }
const active = createReadCache<Response>({ ttlMs: 0, maxEntries: 0 })
let running = 0

type Action = 'study' | 'save' | 'list' | 'load' | 'replay' | 'coverage' | 'rerun'

export async function quantLab(
  root: string, search: URLSearchParams, action: Action = 'study', body?: Record<string, unknown>, signal?: AbortSignal,
) {
  const params = body ? Object.entries(body) : [...search]
  if (params.length > 20 || (!body && new Set(search.keys()).size !== params.length)
    || params.some(([key, value]) => key.length > 32 || typeof value !== 'string' || value.length > 80)) {
    return { status: 400, data: { error: 'Invalid QuantLab query' } }
  }
  const query = JSON.stringify(Object.fromEntries(params.sort(([a], [b]) => a.localeCompare(b))))
  const key = JSON.stringify([root, action, query])
  const response = await active(key, shared => run(root, query, action, shared),
    action === 'save' || action === 'rerun' ? undefined : signal)
  return response.ok ? { status: 200, data: response.data } : { status: response.status, data: { error: response.error } }
}


async function run(root: string, query: string, action: Action, signal: AbortSignal): Promise<Response> {
  if (running >= 2) return { ok: false, status: 503, error: 'Studies are busy. Try again shortly.' }
  running++
  try {
    signal.throwIfAborted()
    const { child, result } = startPython(root, ['-m', 'backend.analytics.quantlab.api', query, action], {
      timeout: 150_000, maxBuffer: 32 * 1024 * 1024,
      killSignal: action === 'save' || action === 'rerun' ? 'SIGTERM' : 'SIGKILL',
      env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1', SR_STORAGE_LOCK_TIMEOUT: '30' },
    })
    const abort = () => child.kill('SIGKILL')
    signal.addEventListener('abort', abort, { once: true })
    child.stdin?.on('error', () => undefined)
    child.stdin?.end()
    const { failure, stdout, stderr } = await result
    signal.removeEventListener('abort', abort)
    signal.throwIfAborted()
    if (failure?.killed) return { ok: false, status: 504, error: 'The historical data query timed out. Try again shortly.' }
    if (failure) {
      if (stderr.includes('LockTimeout:')) return { ok: false, status: 503, error: 'Historical storage is busy. Try again shortly.' }
      throw new Error('QuantLab could not read historical data')
    }
    try {
      return JSON.parse(stdout)
    } catch {
      throw new Error('Invalid QuantLab response')
    }
  } finally {
    running--
  }
}

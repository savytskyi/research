import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { promisify } from 'node:util'
import { gunzip } from 'node:zlib'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { parsePythonResponse, pythonCli, startPython } from '../infra/pythonCli.ts'

export type ResearchExtension = { id: string; path: string }
type Progress = { done: number; total: number; label: string }
type Status = 'queued' | 'running' | 'complete' | 'failed' | 'cancelled'
type Job = { id: string; action: string; status: Status; progress?: Progress; result?: unknown; error?: string }
type Work = { job: Job; args: string[]; input?: string; stop?: () => void }

const MODULE = ['-m', 'backend.analytics.quantlab.signals']
const RETAINED = 20
const JOB_TIMEOUT = 30 * 60_000
const INSTRUMENT = /^[A-Za-z0-9][\w.:/@-]{0,79}$/
const RESULT = /^[0-9a-f]{64}$/
const INHERITED = /^(?:PATH|HOME|LANG|LC_\w+|TMPDIR|PYTHON\w*|SR_STORAGE_\w+|SR_DEPTH_ARCHIVE_ROOT|SR_LOG_DIR|SR_TEST_MODE)$/
const unzip = promisify(gunzip)

/** Plugin modules run in this process, so it receives no provider credentials from the web service. */
function environment(): NodeJS.ProcessEnv {
  return {
    ...Object.fromEntries(Object.entries(process.env).filter(([key]) => INHERITED.test(key))),
    OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1', SR_STORAGE_LOCK_TIMEOUT: '30', PYTHONDONTWRITEBYTECODE: '1',
  }
}

function command(action: string, body: Record<string, unknown>): { args: string[]; input?: string } {
  if (action === 'run') return { args: ['run', '-', '--save'], input: JSON.stringify(body) }
  if (action === 'backtest') return { args: ['backtest', '-'], input: JSON.stringify(body) }
  if (action === 'research') return { args: ['research', '-'], input: JSON.stringify(body) }
  if (action === 'current') return { args: ['current', '-'], input: JSON.stringify(body) }
  if (action !== 'coverage') throw new HttpRequestError('Unknown signal research action', 404)
  const { instruments = [], from = '2010-01-01', availability = 'strict' } = body
  if (!Array.isArray(instruments) || instruments.length > 16
    || instruments.some(item => typeof item !== 'string' || !INSTRUMENT.test(item))
    || typeof from !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(from)
    || !['strict', 'reconstructed'].includes(String(availability))) {
    throw new HttpRequestError('Invalid coverage request', 400)
  }
  return { args: ['coverage', '--from', from, '--availability', String(availability), ...instruments] }
}

/** The last complete progress line of a stderr chunk. Other lines are diagnostics. */
export function progressLine(text: string): Progress | undefined {
  for (const line of text.split('\n').reverse()) {
    if (!line.startsWith('{"progress"')) continue
    try {
      return (JSON.parse(line) as { progress: Progress }).progress
    } catch { /* A chunk can end inside a line. */ }
  }
}

/** Catalogs and price windows are short reads. Studies are background jobs, one at a time and at low priority. */
export function signalResearch(root: string, extensions: () => ResearchExtension[], maxQueued = 8) {
  const jobs = new Map<string, Job>()
  const queue: Work[] = []
  let current: Work | undefined
  const base = () => [...MODULE, ...extensions().flatMap(({ id, path }) => ['--extension', `${id}=${path}`])]
  const read = pythonCli('Signal research', { maxBuffer: 8 * 1024 * 1024, timeout: 60_000, env: environment })
  const lists = createReadCache<unknown>({ ttlMs: 10 * 60_000, maxEntries: 1 })
  const parse = (text: string) => parsePythonResponse(text, HttpRequestError, 'Invalid signal research response')
  const find = (id: string) => {
    const job = jobs.get(id)
    if (!job) throw new HttpRequestError('Signal research job not found', 404)
    return job
  }

  async function work() {
    if (current) return
    const next = queue.shift()
    if (!next) return
    current = next
    const { job, args, input } = next
    job.status = 'running'
    try {
      const { child, result } = startPython(root, [...base(), ...args], {
        timeout: JOB_TIMEOUT, maxBuffer: 32 * 1024 * 1024, killSignal: 'SIGKILL', env: environment(), lowPriority: true,
      })
      next.stop = () => child.kill('SIGTERM')
      child.stderr?.on('data', (chunk: string) => {
        job.progress = progressLine(chunk) ?? job.progress
      })
      child.stdin?.on('error', () => undefined)
      child.stdin?.end(input)
      const { failure, stdout } = await result
      if (isCancelled(job)) return
      if (failure) throw new HttpRequestError(failure.killed ? 'The study exceeded its time limit' : 'The study failed', 500)
      job.result = parse(stdout)
      job.status = 'complete'
    } catch (error) {
      if (isCancelled(job)) return
      job.status = 'failed'
      job.error = error instanceof HttpRequestError ? error.message : 'The study failed'
    } finally {
      current = undefined
      void work()
    }
  }

  return {
    async catalog(signal?: AbortSignal) {
      return parse(await read([...base(), 'catalog'], root, undefined, signal))
    },
    instruments(signal?: AbortSignal) {
      return lists('instruments', async shared => parse(await read([...MODULE, 'instruments'], root, undefined, shared)), signal)
    },
    async bars(body: Record<string, unknown>, signal?: AbortSignal) {
      return parse(await read([...MODULE, 'bars', '-'], root, JSON.stringify(body), signal))
    },
    /** Every occurrence of a cached result as CSV. */
    async occurrences(key: string) {
      if (!RESULT.test(key)) throw new HttpRequestError('Research result not found', 404)
      try {
        return await unzip(await readFile(resolve(root, 'state/quantlab_cache/research', `${key}.csv.gz`)))
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') throw new HttpRequestError('This result has expired. Run the research again.', 404)
        throw error
      }
    },
    start(action: string, body: Record<string, unknown>) {
      const next = command(action, body)
      const same = [current, ...queue].find(item => item && !isCancelled(item.job) && item.job.action === action
        && item.input === next.input && item.args.join('\n') === next.args.join('\n'))
      if (same) return { id: same.job.id, status: same.job.status }
      if (queue.length >= maxQueued) throw new HttpRequestError('Signal research is busy. Try again shortly.', 503)
      for (const [id, job] of jobs) {
        if (jobs.size < RETAINED) break
        if (job.status !== 'queued' && job.status !== 'running') jobs.delete(id)
      }
      const job: Job = { id: randomUUID(), action, status: 'queued' }
      jobs.set(job.id, job)
      queue.push({ job, ...next })
      void work()
      return { id: job.id, status: job.status }
    },
    job(id: string) {
      const job = find(id)
      const ahead = queue.findIndex(item => item.job === job)
      return ahead < 0 ? job : { ...job, ahead: ahead + (current ? 1 : 0) }
    },
    cancel(id: string) {
      const job = find(id)
      if (job.status === 'queued' || job.status === 'running') {
        job.status = 'cancelled'
        const waiting = queue.findIndex(item => item.job === job)
        if (waiting >= 0) queue.splice(waiting, 1)
        else if (current?.job === job) current.stop?.()
      }
      return { id, status: job.status }
    },
  }
}

/** A cancellation can arrive while the study runs, which the control flow above cannot show. */
function isCancelled(job: Job) {
  return job.status === 'cancelled'
}

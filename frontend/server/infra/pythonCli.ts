import { execFile, type ExecFileException, type ExecFileOptions } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { HttpRequestError } from './httpRequest.ts'

export type PythonRunner = (args: string[], cwd: string, input?: string, signal?: AbortSignal) => Promise<string>

export function python(root: string) {
  const local = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  return process.env.PYTHON || (existsSync(local) ? local : 'python3')
}

type ProcessOptions = Pick<ExecFileOptions, 'timeout' | 'maxBuffer' | 'env' | 'killSignal' | 'signal'> & {
  lowPriority?: boolean
}

type ProcessResult = { failure: ExecFileException | null; stdout: string; stderr: string }

/** Start a buffered command. Callers with dedicated deadlines retain the child handle. */
export function startPython(cwd: string, args: string[], { lowPriority, ...options }: ProcessOptions) {
  const executable = python(cwd)
  const [command, argv] = lowPriority && process.platform !== 'win32'
    ? ['/usr/bin/nice', ['-n', '10', executable, ...args]] as const
    : [executable, args] as const
  let finish!: (value: ProcessResult) => void
  const result = new Promise<ProcessResult>(resolve => {
    finish = resolve
  })
  const child = execFile(command, argv, { ...options, cwd, encoding: 'utf8' }, (failure, stdout, stderr) => {
    finish({ failure, stdout, stderr })
  })
  return { child, result }
}

type CliOptions = {
  maxBuffer: number
  timeout: number | ((args: string[]) => number)
  env?: () => NodeJS.ProcessEnv
  /** Wraps the failure message, e.g. in an HttpRequestError subclass. */
  error?: (message: string) => Error
}

// Request fan-out can start several analytics commands per page. Bound their combined load on the web host.
const MAX_ACTIVE_READS = 8
const MAX_QUEUED_READS = 64
const readQueue = new Set<() => void>()
let activeReads = 0

function releaseReadSlot() {
  activeReads--
  readQueue.values().next().value?.()
}

function acquireReadSlot(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted()
    const grant = () => {
      readQueue.delete(grant)
      signal.removeEventListener('abort', abort)
      activeReads++
      resolve()
    }
    const abort = () => {
      readQueue.delete(grant)
      reject(signal.reason)
    }
    if (activeReads < MAX_ACTIVE_READS) return grant()
    if (readQueue.size >= MAX_QUEUED_READS) return reject(new HttpRequestError('Analytics reads are busy. Try again shortly.', 503))
    readQueue.add(grant)
    signal.addEventListener('abort', abort, { once: true })
  })
}

/** A PythonRunner that starts one Python process per call. A failure carries the last stderr line (the Python
 *  exception), prefixed with "<label> failed: " when a label is given. */
export function pythonCli(label: string, { maxBuffer, timeout, env, error = message => new Error(message) }: CliOptions): PythonRunner {
  async function run(args: string[], cwd: string, input: string | undefined, signal: AbortSignal | undefined, limit: number) {
    signal?.throwIfAborted()
    const { child, result } = startPython(cwd, args, {
      maxBuffer, timeout: signal ? 0 : limit, env: env?.(), killSignal: signal ? 'SIGKILL' : 'SIGTERM',
    })
    let killTimer: NodeJS.Timeout | undefined
    let timedOut = false
    const stop = () => {
      if (killTimer) return
      child.kill('SIGTERM')
      killTimer = setTimeout(() => child.kill('SIGKILL'), 2_000)
      killTimer.unref()
    }
    // Wait for execFile to reap the child before settling an aborted read.
    signal?.addEventListener('abort', stop, { once: true })
    const deadline = signal && limit > 0 ? setTimeout(() => {
      timedOut = true
      stop()
    }, limit) : undefined
    child.stdin?.on('error', () => undefined)
    child.stdin?.end(input)
    const { failure, stdout, stderr } = await result
    clearTimeout(deadline)
    clearTimeout(killTimer)
    signal?.removeEventListener('abort', stop)
    signal?.throwIfAborted()
    if (!failure && !timedOut) return stdout
    const detail = timedOut ? `Read exceeded ${limit} ms` : stderr.trim().split('\n').at(-1) || failure?.message || 'Read failed'
    throw error(label ? `${label} failed: ${detail}` : detail)
  }
  return async (args, cwd, input, signal) => {
    const limit = typeof timeout === 'function' ? timeout(args) : timeout
    if (!signal) return run(args, cwd, input, signal, limit)
    const started = Date.now()
    const wait = limit > 0 ? AbortSignal.any([signal, AbortSignal.timeout(limit)]) : signal
    try {
      await acquireReadSlot(wait)
    } catch (reason) {
      signal.throwIfAborted()
      if (wait.aborted) throw new HttpRequestError('Analytics read timed out in the queue. Try again shortly.', 503)
      throw reason
    }
    try {
      return await run(args, cwd, input, signal, limit > 0 ? Math.max(1, limit - (Date.now() - started)) : limit)
    } finally {
      releaseReadSlot()
    }
  }
}

/** Common envelope used by analytics CLI adapters. Legacy raw responses stay with their callers. */
export function parsePythonResponse(stdout: string, ErrorType: typeof HttpRequestError, invalidMessage: string): unknown {
  let response
  try {
    response = JSON.parse(stdout)
  } catch {
    throw new ErrorType(invalidMessage, 500)
  }
  return unwrapPythonResponse(response, ErrorType, invalidMessage)
}

type Envelope = { ok?: unknown; data?: unknown; error?: unknown; status?: unknown } | null

export function unwrapPythonResponse(value: unknown, ErrorType: typeof HttpRequestError, invalidMessage: string): unknown {
  const response = value as Envelope
  if (response?.ok === true && Object.hasOwn(response, 'data')) return response.data
  if (response?.ok === false && typeof response.error === 'string' &&
      typeof response.status === 'number' && Number.isInteger(response.status) && response.status >= 400 && response.status <= 599) {
    throw new ErrorType(response.error, response.status)
  }
  throw new ErrorType(invalidMessage, 500)
}

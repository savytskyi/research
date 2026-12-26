import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createInterface } from 'node:readline'
import { HttpRequestError } from './httpRequest.ts'
import { python } from './pythonCli.ts'

type WorkerOptions = {
  cwd: string; args: string[]; timeout: number; idle?: number; env?: NodeJS.ProcessEnv
  /** Let a short read finish after its caller leaves, instead of stopping a child that is slow to start. */
  keepOnAbort?: boolean
}

type Answer = { id: number; ok: boolean; result?: unknown; error?: string; kind?: string }
type Job = { id: number; line: string; resolve: (value: unknown) => void; reject: (error: unknown) => void; cleanup: () => void }
type Pipe = NodeJS.ReadableStream & { ref(): void; unref(): void }
const MAX_WAITING = 64

export class PythonWorkerError extends Error {
  readonly kind: string | undefined
  constructor(message: string, kind?: string) {
    super(message)
    this.kind = kind
  }
}

/** A single in-flight read per child. A stopped child is reaped before its replacement starts. */
export class PythonWorker {
  private child: ChildProcessWithoutNullStreams | null = null
  private active: Job | undefined
  private waiting = new Set<Job>()
  private idleTimer?: NodeJS.Timeout
  private stopping = false
  private nextId = 0

  private readonly options: WorkerOptions

  constructor(options: WorkerOptions) { this.options = options }

  request<T>(op: string, args: Record<string, unknown> = {}, signal?: AbortSignal): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      signal?.throwIfAborted()
      if (this.waiting.size >= MAX_WAITING) return reject(new PythonWorkerError('Python read queue is full'))
      const id = ++this.nextId
      const line = JSON.stringify({ id, op, args }) + '\n'
      const cancel = (reason: unknown) => {
        job.cleanup()
        this.waiting.delete(job)
        if (this.active === job) {
          this.active = undefined
          this.terminate()
        }
        reject(reason)
      }
      const abort = () => {
        if (this.options.keepOnAbort && this.active === job) return reject(signal?.reason)
        cancel(signal?.reason)
      }
      const timer = setTimeout(() => {
        cancel(new PythonWorkerError(`Python read ${op} exceeded ${this.options.timeout} ms`))
      }, this.options.timeout)
      const job: Job = { id, line, resolve: resolve as Job['resolve'], reject, cleanup: () => {
        clearTimeout(timer)
        signal?.removeEventListener('abort', abort)
      } }
      signal?.addEventListener('abort', abort, { once: true })
      this.waiting.add(job)
      this.pump()
    })
  }

  private pump() {
    if (this.active || this.stopping) return
    const job = this.waiting.values().next().value
    if (!job) {
      if (this.child) {
        this.child.unref()
        for (const pipe of [this.child.stdin, this.child.stdout, this.child.stderr]) (pipe as unknown as Pipe).unref()
        if (this.options.idle) {
          this.idleTimer = setTimeout(() => this.terminate(true), this.options.idle)
          this.idleTimer.unref()
        }
      }
      return
    }
    clearTimeout(this.idleTimer)
    this.waiting.delete(job)
    this.active = job
    const child = this.child ?? this.start()
    child.ref()
    for (const pipe of [child.stdin, child.stdout, child.stderr]) (pipe as unknown as Pipe).ref()
    child.stdin.write(job.line)
  }

  private start() {
    const { cwd, args, env } = this.options
    const child = spawn(python(cwd), args, { cwd, env, stdio: ['pipe', 'pipe', 'pipe'] })
    this.child = child
    const stdoutRl = createInterface({ input: child.stdout, crlfDelay: Infinity })
    stdoutRl.on('line', line => {
      const job = this.active
      if (this.stopping || !job) return
      let answer: Answer
      // Energy's legacy streamed catalog can emit an unfinished line before its error envelope.
      try {
        answer = JSON.parse(line)
      } catch {
        return
      }
      if (answer?.id !== job.id || typeof answer.ok !== 'boolean') return
      job.cleanup()
      this.active = undefined
      if (answer.ok) job.resolve(answer.result)
      else {
        const error = new PythonWorkerError(answer.error || 'Python read failed', answer.kind)
        job.reject(answer.kind === 'busy'
          ? new HttpRequestError('Research storage is busy. Try again shortly.', 503, { cause: error })
          : error)
      }
      this.pump()
    })
    // Worker diagnostics stay on stderr and are never forwarded to API callers.
    const stderrRl = createInterface({ input: child.stderr, crlfDelay: Infinity })
    stderrRl.on('line', line => console.warn(line))
    child.on('error', () => undefined)
    child.stdin.on('error', () => undefined)
    child.once('close', (code, signal) => {
      stdoutRl.close()
      stderrRl.close()
      this.child = null
      this.stopping = false
      clearTimeout(this.idleTimer)
      if (this.active) {
        this.active.cleanup()
        this.active.reject(new PythonWorkerError(`Python read worker exited (${signal ?? code ?? 'spawn failure'})`))
        this.active = undefined
      }
      this.pump()
    })
    return child
  }

  private terminate(idle = false) {
    const child = this.child
    if (!child || this.stopping) return
    this.stopping = true
    child.stdin.end()
    if (!idle) child.kill('SIGTERM')
    const kill = setTimeout(() => child.kill('SIGKILL'), 2_000)
    kill.unref()
    child.once('close', () => clearTimeout(kill))
  }

  stop() {
    if (this.active) this.waiting.add(this.active)
    this.active = undefined
    for (const job of this.waiting) {
      job.cleanup()
      job.reject(new PythonWorkerError('Python read worker stopped'))
    }
    this.waiting.clear()
    clearTimeout(this.idleTimer)
    this.terminate()
  }
}

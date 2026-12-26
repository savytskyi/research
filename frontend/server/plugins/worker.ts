import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { basename, isAbsolute } from 'node:path'
import { publicArtifact } from './manifest.ts'
import type { PluginCapability, PluginManifest } from '../../shared/plugins.ts'

export type CoreServices = {
  request: (capability: PluginCapability, params: unknown) => Promise<unknown>
  subscribe: (instrument: string, send: (snapshot: unknown) => void) => () => void
}
type Pending = { resolve: (value: unknown) => void; reject: (error: Error) => void; timer: NodeJS.Timeout; cleanup?: () => void }
const maxInputFrame = 2 * 1024 * 1024
const maxOutputFrame = 8 * 1024 * 1024

export class PluginWorker {
  private child: ChildProcessWithoutNullStreams
  private pending = new Map<number, Pending>()
  private sequence = 0
  private subscriptions = new Map<string, () => void>()
  private buffer = Buffer.alloc(0)
  private closed: Promise<void>
  private stopping = false
  private shutdownMs: number
  error?: string

  constructor(root: string, data: string, manifest: PluginManifest, settings: Record<string, string>, core: CoreServices, python?: string) {
    if (manifest.backend.runtime === 'python3' && python && !isAbsolute(python)) {
      throw new Error('SR_PLUGIN_PYTHON must be an absolute interpreter path')
    }
    this.shutdownMs = manifest.backend.shutdownSeconds === undefined ? 1500 : manifest.backend.shutdownSeconds * 1000
    const executable = manifest.backend.runtime === 'node' ? process.execPath : python || 'python3'
    this.child = spawn(executable, [publicArtifact(root, manifest.backend.entry)], {
      cwd: root, detached: true,
      env: { PATH: process.env.PATH ?? '/usr/bin:/bin', HOME: data, TMPDIR: data, LANG: 'C.UTF-8', PYTHONUNBUFFERED: '1' },
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    // Plugin stderr may contain credentials. Expose bounded failure codes through diagnostics instead.
    this.child.stderr.resume()
    this.closed = new Promise(resolve => this.child.once('close', (code, signal) => {
      this.fail(`Plugin process exited (${code ?? signal ?? 'unknown'})`)
      resolve()
    }))
    this.child.once('error', () => this.fail(`Could not start ${basename(executable)}`))
    this.child.stdin.on('error', () => this.fail('Plugin connection closed'))
    this.child.stdout.on('data', (chunk: Buffer) => {
      this.buffer = Buffer.concat([this.buffer, chunk])
      while (this.buffer.length) {
        const end = this.buffer.indexOf(10)
        if ((end < 0 ? this.buffer.length : end) > maxOutputFrame) return this.fail('Plugin output exceeded the frame limit')
        if (end < 0) break
        const frame = this.buffer.subarray(0, end)
        this.buffer = this.buffer.subarray(end + 1)
        try {
          const message = JSON.parse(frame.toString('utf8'))
          if (typeof message.call === 'string' && Number.isSafeInteger(message.id)) {
            const capability = message.call as PluginCapability
            if (!manifest.capabilities.includes(capability)) {
              this.write({ reply: message.id, ok: false })
              continue
            }
            void Promise.resolve().then(() => capability === 'market.crypto-subscribe'
              ? this.subscribe(core, message.params) : core.request(capability, message.params))
              .then(result => this.write({ reply: message.id, ok: true, result }))
              .catch(() => this.write({ reply: message.id, ok: false }))
            continue
          }
          const pending = this.pending.get(message.id)
          if (!pending || typeof message.ok !== 'boolean') return this.fail('Invalid plugin response')
          this.pending.delete(message.id)
          clearTimeout(pending.timer)
          pending.cleanup?.()
          if (message.ok) pending.resolve(message.result)
          else pending.reject(new Error('Plugin rejected the request'))
        } catch {
          return this.fail('Invalid plugin protocol frame')
        }
      }
    })
    this.ready = this.request('hello', {
      apiVersion: manifest.apiVersion, dataVersion: manifest.dataVersion, dataDirectory: data, settings,
    }).then(result => {
      if ((result as { apiVersion?: number } | null)?.apiVersion !== manifest.apiVersion) throw new Error('Plugin protocol mismatch')
    })
    void this.ready.catch(() => {})
  }

  readonly ready: Promise<void>

  private subscribe(core: CoreServices, params: { instrument?: string; enabled?: boolean } | null) {
    const { instrument, enabled } = params ?? {}
    if (typeof instrument !== 'string' || !instrument || instrument.length > 160 || typeof enabled !== 'boolean') {
      throw new Error('Invalid snapshot subscription')
    }
    const existing = this.subscriptions.get(instrument)
    if (!enabled) {
      existing?.()
      this.subscriptions.delete(instrument)
    } else if (!existing) {
      if (this.subscriptions.size >= 8) throw new Error('Subscription limit reached')
      const stop = core.subscribe(instrument, snapshot => {
        if (this.child.stdin.writableLength === 0) this.write({ event: 'market.crypto-snapshot', instrument, snapshot })
      })
      this.subscriptions.set(instrument, stop)
    }
    return {}
  }

  private clearSubscriptions() {
    for (const stop of this.subscriptions.values()) stop()
    this.subscriptions.clear()
  }

  private write(frame: object) {
    if (this.stopping || this.error) return
    const text = JSON.stringify(frame)
    if (Buffer.byteLength(text) > maxInputFrame || this.child.stdin.writableLength > maxInputFrame) {
      this.fail('Plugin input exceeded the frame limit')
      return
    }
    this.child.stdin.write(text + '\n')
  }

  private fail(message: string) {
    this.clearSubscriptions()
    if (!this.error) this.error = message
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer)
      pending.cleanup?.()
      pending.reject(new Error(this.error))
    }
    this.pending.clear()
    this.kill('SIGKILL')
  }

  private kill(signal: NodeJS.Signals) {
    if (!this.child.pid) return
    try {
      process.kill(-this.child.pid, signal)
    } catch {
      // The process group already exited.
    }
  }

  request(method: string, params: unknown, timeout = 10_000, signal?: AbortSignal) {
    if (signal?.aborted) return Promise.reject(signal.reason)
    if (this.error || this.stopping || this.pending.size >= 24) return Promise.reject(new Error('Plugin worker unavailable'))
    const id = ++this.sequence
    return new Promise<unknown>((resolve, reject) => {
      const cancel = () => {
        this.write({ method: 'cancel', params: { id } })
        reject(signal?.reason)
      }
      signal?.addEventListener('abort', cancel, { once: true })
      const pending: Pending = { resolve, reject, cleanup: () => signal?.removeEventListener('abort', cancel), timer: setTimeout(() => {
        const message = `Plugin ${method} timed out`
        if (method !== 'request' && method !== 'health') {
          this.fail(message)
          return
        }
        if (signal) this.write({ method: 'cancel', params: { id } })
        reject(new Error(message))
        // Keep the response ID until the overdue reply arrives or the worker must be recovered.
        // The delay can also be our own: after a stall of this process, timers run before waiting replies are read.
        // Another in-flight request or scheduled job can still complete during this interval.
        pending.timer = setTimeout(() => this.fail(`Plugin ${method} did not recover after timing out`), timeout)
      }, timeout) }
      this.pending.set(id, pending)
      this.write({ id, method, params })
    })
  }

  async stop() {
    this.stopping = true
    this.clearSubscriptions()
    this.child.stdin.end()
    this.kill('SIGTERM')
    const timer = setTimeout(() => this.kill('SIGKILL'), this.shutdownMs)
    try {
      await this.closed
    } finally {
      clearTimeout(timer)
    }
  }
}

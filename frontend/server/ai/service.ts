/** Starts the AI Research process (backend/research_ai/service.py) on first use and forwards requests to its private socket. */
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { request, type IncomingMessage, type ServerResponse } from 'node:http'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { setting } from '../infra/env.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { python } from '../infra/pythonCli.ts'

const START_MS = 30_000
const MAX_BODY = 256 * 1024
const REQUEST_HEADERS = ['accept', 'content-type', 'mcp-protocol-version', 'mcp-method', 'mcp-name', 'mcp-session-id', 'last-event-id'] as const
const RESPONSE_HEADERS = ['content-type', 'cache-control', 'www-authenticate', 'mcp-session-id', 'allow'] as const

type Command = (socket: string) => { file: string; args: string[] }

export class AiService {
  private readonly root: string
  private readonly command: Command
  private child: ChildProcess | undefined
  private starting: Promise<string> | undefined
  private folder: string | undefined

  constructor(root: string, command?: Command) {
    this.root = root
    this.command = command ?? (socket => ({ file: python(root), args: ['-m', 'backend.research_ai', 'serve', '--socket', socket] }))
  }

  private start(coreUrl: string) {
    this.starting ??= this.launch(coreUrl).catch(error => {
      this.stop()
      throw error
    })
    return this.starting
  }

  private async launch(coreUrl: string) {
    // mkdtemp makes the folder readable by this account only. The system folder keeps the socket path short.
    this.folder ??= mkdtempSync(join(tmpdir(), 'sr-ai-'))
    const socket = join(this.folder, 's')
    const { file, args } = this.command(socket)
    const child = spawn(file, args, {
      cwd: resolve(this.root), env: { ...process.env, SR_AI_CORE_URL: coreUrl }, stdio: ['ignore', 'ignore', 'inherit'],
    })
    this.child = child
    let failed = false
    child.once('error', () => {
      failed = true
    })
    child.once('close', () => {
      failed = true
      // It also exits by itself when idle. The next request starts it again.
      if (this.child === child) {
        this.child = undefined
        this.starting = undefined
      }
    })
    for (const deadline = Date.now() + START_MS; Date.now() < deadline && !failed;) {
      if (await reachable(socket)) return socket
      await delay(100)
    }
    child.kill()
    throw new HttpRequestError('AI Research could not start. Check that its Python packages are installed (docs/ai-research.md).', 503)
  }

  async forward(req: IncomingMessage, res: ServerResponse, path: string, signal: AbortSignal, headers: Record<string, string> = {}) {
    const body = await readBody(req)
    const socketPath = await this.start(coreUrl(this.root, req.socket.localPort))
    signal.throwIfAborted()
    const outgoing: Record<string, string | number> = { host: '127.0.0.1', ...headers }
    for (const name of REQUEST_HEADERS) if (typeof req.headers[name] === 'string') outgoing[name] = req.headers[name]
    if (body.length) outgoing['content-length'] = body.length
    await new Promise<void>((done, fail) => {
      const upstream = request({ socketPath, path, method: req.method, headers: outgoing, signal }, answer => {
        for (const name of RESPONSE_HEADERS) {
          const value = answer.headers[name]
          if (value !== undefined) res.setHeader(name, value)
        }
        res.setHeader('Cache-Control', 'no-store')
        res.setHeader('X-Content-Type-Options', 'nosniff')
        res.writeHead(answer.statusCode ?? 502)
        res.flushHeaders()
        answer.pipe(res)
        answer.once('error', fail)
        answer.once('end', done)
      })
      upstream.once('error', error => fail(signal.aborted ? error : new HttpRequestError('AI Research is not available', 503, { cause: error })))
      upstream.end(body)
    })
  }

  stop() {
    this.child?.kill()
    this.child = undefined
    this.starting = undefined
    if (this.folder) rmSync(this.folder, { recursive: true, force: true })
    this.folder = undefined
  }
}

/** This web server, as the AI process reaches it. */
function coreUrl(root: string, port = 5310) {
  const host = setting(root, 'SR_WEB_HOST')?.trim() || '127.0.0.1'
  const local = ['::', '0.0.0.0', 'localhost'].includes(host) ? '127.0.0.1' : host
  return `http://${local.includes(':') ? `[${local}]` : local}:${port}`
}

function reachable(socketPath: string) {
  return new Promise<boolean>(done => {
    const probe = request({ socketPath, path: '/tools', timeout: 5_000 }, answer => {
      answer.resume()
      done(true)
    })
    probe.once('timeout', () => probe.destroy())
    probe.once('error', () => done(false))
    probe.end()
  })
}

async function readBody(req: IncomingMessage) {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false }) as AsyncIterable<Buffer>) {
    size += chunk.length
    if (size > MAX_BODY) {
      req.resume()
      throw new HttpRequestError('Request is too large', 413)
    }
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}

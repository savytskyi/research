import { createReadStream } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { isIP } from 'node:net'
import { dirname, extname, resolve, sep } from 'node:path'
import { pipeline } from 'node:stream/promises'
import { fileURLToPath } from 'node:url'
import { isPrivateAddress, readDotEnv } from './infra/env.ts'
import { createLocalApi } from './localApi.ts'

declare const __SERVER_BUILD_REVISION__: string | null

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const repo = resolve(frontend, '..')
const config: Record<string, string> = Object.assign({}, ...['.env', '.env.local', '.env.production', '.env.production.local']
  .map(file => readDotEnv(resolve(repo, file))))
const webSetting = (key: string) => process.env[key] ?? config[key]
const base = (webSetting('SR_WEB_BASE') || '/').replace(/\/?$/, '/')
if (!/^\/(?:[\w-]+\/)*$/.test(base)) throw new Error('SR_WEB_BASE must be an absolute URL path')
const host = webSetting('SR_WEB_HOST') || '127.0.0.1'
const allowedHosts = (webSetting('SR_WEB_ALLOWED_HOSTS') || '').toLowerCase().split(',').map(value => value.trim()).filter(Boolean)
const dist = resolve(frontend, 'dist')
let distRootPromise: Promise<string> | null = null
const resolvedDistRoot = () => (distRootPromise ??= realpath(dist).catch(error => {
  distRootPromise = null
  throw error
}))

function allowedHost(header: string | undefined) {
  if (!header || !/^(?:\[[a-f\d:.]+\]|[\w.-]+)(?::\d+)?$/i.test(header)) return false
  const name = header.toLowerCase().replace(/:\d+$/, '').replace(/^\[|\]$/g, '')
  return isIP(name) || name === 'localhost' || name.endsWith('.localhost') || name === host ||
    allowedHosts.some(value => name === value || (value.startsWith('.') && (name.endsWith(value) || name === value.slice(1))))
}

const types: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.json': 'application/json', '.wasm': 'application/wasm', '.woff2': 'font/woff2', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.ico': 'image/x-icon', '.txt': 'text/plain; charset=utf-8', '.md': 'text/plain; charset=utf-8'
}

async function staticFiles(req: IncomingMessage, res: ServerResponse) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.writeHead(404).end()
    return
  }
  const { pathname: path, search } = new URL(req.url ?? '/', 'http://localhost')
  if (base !== '/' && (path === '/' || path === base.slice(0, -1))) {
    res.writeHead(302, { Location: base + search }).end()
    return
  }
  if (!path.startsWith(base)) {
    res.writeHead(404).end()
    return
  }
  const relative = decodeURIComponent(path.slice(base.length))
  if (relative.split('/').some(part => part.startsWith('.')) || /[\\\0]/.test(relative)) {
    res.writeHead(404).end()
    return
  }
  const root = await resolvedDistRoot()
  const find = async (target: string) => {
    const file = await realpath(resolve(root, target)).catch(() => null)
    if (!file?.startsWith(root + sep)) return null
    const info = await stat(file)
    return info.isFile() ? { file, size: info.size } : null
  }
  let asset = relative ? await find(relative) : null
  const accept = req.headers.accept
  const pluginPage = /^plugins\/[a-z][a-z0-9.-]+\/[a-z][a-z0-9-]+\/?$/.test(relative)
  if (!asset && (!extname(relative) || pluginPage) && (!accept || /(?:text\/html|\*\/\*)/.test(accept))) asset = await find('index.html')
  if (!asset) {
    res.writeHead(404).end()
    return
  }
  res.writeHead(200, {
    'Content-Type': types[extname(asset.file)] ?? 'application/octet-stream',
    'Content-Length': asset.size,
    'X-Content-Type-Options': 'nosniff',
    // Another page could frame the dashboard and trick the operator into clicking its controls.
    'Content-Security-Policy': "frame-ancestors 'none'",
    'X-Frame-Options': 'DENY',
    'Cache-Control': asset.file.startsWith(resolve(root, 'assets') + sep) ? 'public, max-age=31536000, immutable' : 'no-cache'
  })
  if (req.method === 'HEAD') res.end()
  else await pipeline(createReadStream(asset.file), res)
}

function fail(res: ServerResponse, error: unknown) {
  if (res.destroyed) return
  if (res.headersSent) {
    res.destroy()
    return
  }
  res.writeHead(error instanceof URIError ? 400 : 500).end()
}

const api = createLocalApi(frontend, base, 'preview', __SERVER_BUILD_REVISION__)
const server = createServer((req, res) => {
  // The dashboard is a trusted-network application. Never trust a forwarded address.
  if (!isPrivateAddress(req.socket.remoteAddress) || !allowedHost(req.headers.host)) {
    res.writeHead(403).end()
    return
  }
  void api.handle(req, res, () => {
    void staticFiles(req, res).catch(error => fail(res, error))
  })
    .catch(error => fail(res, error))
})
const stop = api.start()
server.once('close', stop)
for (const signal of ['SIGINT', 'SIGTERM'] as const) {
  process.once(signal, () => {
    server.close()
    // Close SSE and disconnected clients when launchd stops the web process.
    server.closeAllConnections()
  })
}
server.listen(5310, host, () => console.log(`Research web listening on ${host}:5310${base}`))

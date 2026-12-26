// Standalone, loopback-only origin. No dashboard imports, dotenv, worker or provider access.
import { createHash } from 'node:crypto'
import { lstatSync, readFileSync, realpathSync } from 'node:fs'
import { createServer } from 'node:http'
import { extname, resolve } from 'node:path'

const types: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.wasm': 'application/wasm', '.woff2': 'font/woff2'
}

export function demoServer(directory: string) {
  const root = realpathSync(directory)
  const manifest = JSON.parse(readFileSync(resolve(root, 'demo-manifest.json'), 'utf8'))
  const assets = new Map<string, Buffer>()
  for (const [name, digest] of Object.entries(manifest)) {
    const file = resolve(root, name)
    if (!/^(?:demo\.html|assets\/[\w-]+\.(?:js|css|wasm|woff2)|licenses\/(?:[\w.-]+\/)*[\w.-]+)$/.test(name) ||
        name.split('/').some(part => part.startsWith('.')) || realpathSync(file) !== file || !lstatSync(file).isFile()) {
      throw new Error('Invalid demo asset')
    }
    const bytes = readFileSync(file)
    if (createHash('sha256').update(bytes).digest('hex') !== digest) throw new Error('Demo asset mismatch')
    assets.set('/' + name, bytes)
  }
  if (!assets.has('/demo.html')) throw new Error('Missing demo entry')

  // Only exact build outputs are reachable. Never resolve a request path on disk or fall back to an API.
  const server = createServer({ headersTimeout: 10_000, requestTimeout: 15_000 }, (req, res) => {
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    res.setHeader('Referrer-Policy', 'no-referrer')
    res.setHeader('Content-Security-Policy', "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    if ((req.method !== 'GET' && req.method !== 'HEAD') || req.headers['transfer-encoding'] ||
        Number(req.headers['content-length'] ?? 0) !== 0) {
      res.writeHead(405, { Connection: 'close' }).end()
      return
    }
    const path = req.url === '/' ? '/demo.html' : req.url ?? ''
    const bytes = assets.get(path)
    if (!bytes) {
      res.writeHead(404).end()
      return
    }
    res.writeHead(200, {
      'Content-Type': path.startsWith('/licenses/') ? 'text/plain; charset=utf-8' : types[extname(path)],
      'Content-Length': bytes.length
    })
    res.end(req.method === 'HEAD' ? undefined : bytes)
  })
  server.maxConnections = 128
  server.maxRequestsPerSocket = 100
  return server
}

if (import.meta.main) {
  demoServer(resolve(import.meta.dirname, '../dist-demo')).listen(5311, '127.0.0.1')
}

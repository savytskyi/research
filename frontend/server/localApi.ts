import { gzip } from 'node:zlib'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { resolve } from 'node:path'
import type { Plugin } from 'vite'

import { aiRoutes, MCP_PATH } from './ai/routes.ts'
import { pluginRoutes } from './plugins/routes.ts'
import { cryptoFeed } from './markets/crypto'
import { startScheduler } from './operations/dataSources'
import { stopDepthWorkers } from './markets/crypto'
import { stopDatasetWorkers } from './storage/datasets'
import { stopEnergyWorkers } from './energy/energyDb'
import { isPrivateAddress } from './infra/env'
import { checkoutHead, readCheckoutHead } from './infra/buildRevision'
import { HEALTH_PATH, cachedSourceStatus, health } from './operations/health'
import { HttpRequestError, isCrossOrigin, isCrossSiteRead } from './infra/httpRequest'
import { errorSummary } from './infra/errorSummary'
import { isNotCollected, NotPublishedError } from './infra/notPublished'
import { applicationRoutes, legacyDataset } from './routes/application'
import { adminAccess } from './infra/admin'
import { portabilityRoutes } from './operations/portability'
import { uiPreferenceRoute } from './operations/uiPreferences'
import { energyRoutes } from './routes/energy'
import { marketRoutes } from './routes/markets'
import { researchRoutes } from './routes/research'
import { saxoAuthRoutes } from './routes/saxoAuth'
import { stopOptionsResearchWorkers } from './routes/optionsResearch'
import { matchesRoute, routeMethodError, type Route } from './routes/types'
import { loadCatalog } from './catalog/catalogData'

// The browser may keep a tagged response, and asks before each use.
const REVALIDATE = 'private, no-cache'
const apiStarted = new WeakMap<ServerResponse, number>()
const elapsed = (started: number) => (performance.now() - started).toFixed(1)

function send(res: ServerResponse, status: number, body: unknown, published?: Buffer) {
  if (res.destroyed) return
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Cache-Control', status !== 200 ? 'no-store' : res.getHeader('ETag') ? REVALIDATE
    : res.getHeader('X-Energy-Response') ? 'private, max-age=30' : 'no-store')
  const started = performance.now()
  const handler = (started - (apiStarted.get(res) ?? started)).toFixed(1)
  const payload = published ?? JSON.stringify(body)
  const json = elapsed(started)
  const finish = (data: string | Buffer, compression?: string) => {
    if (res.destroyed) return
    res.setHeader('Server-Timing', `handler;dur=${handler}, json;dur=${json}${compression ? `, gzip;dur=${compression}` : ''}`)
    res.end(data)
  }
  if (res.getHeader('Content-Encoding') === 'gzip') {
    if (payload.length < 1024) {
      res.removeHeader('Content-Encoding')
    } else {
      const queued = performance.now()
      gzip(payload, (error, compressed) => {
        if (error && !res.destroyed) res.removeHeader('Content-Encoding')
        finish(error ? payload : compressed, elapsed(queued))
      })
      return
    }
  }
  finish(payload)
}

function sendNotModified(res: ServerResponse, tag: string) {
  res.removeHeader('Content-Encoding')
  res.writeHead(304, { ETag: tag, 'Cache-Control': REVALIDATE }).end()
}

function setResponseHeaders(req: IncomingMessage, res: ServerResponse, route: Route | undefined, path: string) {
  const policy = typeof route?.response === 'function' ? route.response(path) : route?.response
  if (!policy) return
  if (policy === 'private') res.setHeader('X-Energy-Response', '1')
  res.setHeader('Vary', 'Accept-Encoding')
  const acceptsGzip = (req.headers['accept-encoding'] || '').split(',').some(part => {
    const [coding, ...parameters] = part.trim().toLowerCase().split(';')
    const quality = parameters.find(parameter => parameter.trim().startsWith('q='))?.trim().slice(2)
    return coding === 'gzip' && Number(quality ?? 1) > 0
  })
  if (acceptsGzip) res.setHeader('Content-Encoding', 'gzip')
}

export function createLocalApi(frontendRoot: string, base: string, mode: 'dev' | 'preview', bundleRevision?: string | null) {
  const repoRoot = resolve(frontendRoot, '..')
  const crypto = cryptoFeed(repoRoot)
  const access = adminAccess(repoRoot)
  const plugins = pluginRoutes(repoRoot, crypto, access)
  const ai = aiRoutes(repoRoot, access)
  const loadedHead = bundleRevision === undefined ? checkoutHead(repoRoot) : bundleRevision
  cachedSourceStatus(repoRoot)
  const routes: Route[] = [
    {
      path: HEALTH_PATH,
      handle: async ({ reply }) => {
        const checkout = await readCheckoutHead(repoRoot)
        const report = health(repoRoot, mode, undefined, undefined, loadedHead, cachedSourceStatus(repoRoot), bundleRevision !== undefined, checkout)
        return reply(report.serving ? 200 : 503, report)
      }
    },
    plugins.route,
    ...ai.routes,
    ...marketRoutes(repoRoot, crypto),
    ...energyRoutes(repoRoot),
    ...researchRoutes(repoRoot, frontendRoot, plugins.researchExtensions),
    ...applicationRoutes(repoRoot),
    access.route,
    ...portabilityRoutes(repoRoot, access),
    uiPreferenceRoute(repoRoot),
    ...saxoAuthRoutes(repoRoot, base, access),
  ]
  return {
    async handle(req: IncomingMessage, res: ServerResponse, next: () => void) {
      let url: URL
      try {
        url = new URL(req.url ?? '/', 'http://localhost')
      } catch {
        return send(res, 400, { error: 'Invalid request URL' })
      }
      // Accept the app base path and the unprefixed local API.
      if (url.pathname.startsWith(`${base}api/`)) url.pathname = url.pathname.slice(base.length - 1)
      if (url.pathname === base.slice(0, -1) + MCP_PATH) url.pathname = MCP_PATH
      if (!url.pathname.startsWith('/api/') && url.pathname !== MCP_PATH) return next()
      // Vite preview and dev share this middleware with the private production server.
      if (!isPrivateAddress(req.socket.remoteAddress)) {
        req.resume()
        return send(res, 403, { error: 'Private network required' })
      }
      apiStarted.set(res, performance.now())
      const method = req.method ?? 'GET'
      const route = routes.find(candidate => matchesRoute(candidate, url.pathname))
      if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && isCrossOrigin(req.headers)) {
        req.resume()
        return send(res, 403, { error: 'Cross-origin API writes are forbidden' })
      }
      // The browser hides the answer from the other site, but the work would still be done here.
      if (isCrossSiteRead(req.headers)) return send(res, 403, { error: 'Cross-site API requests are forbidden' })

      const controller = new AbortController()
      const disconnect = () => {
        if (!res.writableFinished) controller.abort()
      }
      res.once('close', disconnect)
      if (res.destroyed) disconnect()

      try {
        controller.signal.throwIfAborted()
        const methodError = routeMethodError(route, method)
        if (methodError) return send(res, 405, { error: methodError })
        setResponseHeaders(req, res, route, url.pathname)
        if (!route?.handle) return send(res, 200, await legacyDataset(url, controller.signal))

        const suffix = 'prefix' in route ? url.pathname.slice(route.prefix.length) : ''
        const reply = (status: number, body: unknown) => send(res, status, body)
        await route.handle({
          req, res, url, method, suffix, signal: controller.signal, reply, ok: body => reply(200, body),
          publishedJson: body => send(res, 200, undefined, body), notModified: tag => sendNotModified(res, tag)
        })
      } catch (error) {
        if (res.destroyed || res.headersSent) return void res.destroy()
        const message = error instanceof Error ? error.message : 'Unknown data error'
        if (error instanceof NotPublishedError) return send(res, 503, { error: message, not_published: true })
        const status = error instanceof HttpRequestError ? error.status : message.includes('not found') ? 404 : 500
        // Initial synchronization: an input not collected yet is pending (503 not_published), not a server error.
        if (status === 500 && isNotCollected(error)) {
          return send(res, 503, { error: 'Data has not been published yet', not_published: true })
        }
        if (status === 500) {
          // The response stays generic. The server log keeps the cause.
          console.error(`[local-api] 500 ${method} ${url.pathname} (${errorSummary(error)})`)
          return send(res, 500, { error: 'The API could not complete the request' })
        }
        return send(res, status, { error: error instanceof HttpRequestError ? message : 'Resource not found' })
      } finally {
        res.off('close', disconnect)
      }
    },
    start() {
      // Every page needs the navigation list and its first read opens databases: read it before the first visit.
      loadCatalog().catch(() => undefined)
      const stopScheduler = startScheduler(repoRoot)
      const stopCrypto = crypto.start()
      const stopPlugins = plugins.start()
      return () => {
        ai.stop()
        const pluginsStopped = stopPlugins()
        stopScheduler()
        stopCrypto()
        stopEnergyWorkers()
        stopDatasetWorkers()
        stopOptionsResearchWorkers()
        stopDepthWorkers()
        // A new server over the same plugin storage cannot start before this one releases it.
        return pluginsStopped
      }
    }
  }
}

export function localApi(frontendRoot: string, base: string): Plugin {
  return {
    name: 'local-collector-data-api',
    configureServer(server) {
      const api = createLocalApi(frontendRoot, base, 'dev')
      server.middlewares.use(api.handle)
      if (server.httpServer) server.httpServer.once('close', api.start())
    },
    configurePreviewServer(server) {
      const api = createLocalApi(frontendRoot, base, 'preview')
      server.middlewares.use(api.handle)
      server.httpServer.once('close', api.start())
    }
  }
}
